
require "json"
require "yaml"

class StrictHash < Hash
  def []=(key, value)
    raise "json_duplicate_key" if key?(key)
    super
  end
end

def reject(node, depth = 0)
  raise "yaml_depth" if depth > 64
  return unless node
  if node.is_a?(Psych::Nodes::Alias)
    raise "yaml_alias"
  end
  if node.is_a?(Psych::Nodes::Mapping)
    keys = []
    node.children.each_slice(2) do |key, value|
      if key.is_a?(Psych::Nodes::Scalar)
        raise "yaml_duplicate_key" if keys.include?(key.value)
        keys << key.value
      end
      raise "yaml_key" unless key.is_a?(Psych::Nodes::Scalar)
      reject(key, depth + 1)
      reject(value, depth + 1)
    end
  elsif node.respond_to?(:children)
    children = node.children
    children.each { |child| reject(child, depth + 1) } if children.respond_to?(:each)
  end
end

def string_value(value, fallback = "")
  return fallback if value.nil?
  return value if value.is_a?(String)
  raise "string_required"
end

def string_list(value)
  return [] if value.nil?
  value = [value] unless value.is_a?(Array)
  raise "string_list" unless value.all? { |item| item.is_a?(String) }
  raise "duplicate_value" unless value.uniq == value
  value.sort
end

def mapping(value)
  return {} if value.nil?
  raise "mapping_required" unless value.is_a?(Hash)
  raise "mapping_key" unless value.keys.all? { |key| key.is_a?(String) }
  value
end

def boolean(value, fallback = false)
  return fallback if value.nil?
  raise "boolean_required" unless value == true || value == false
  value
end

def condition(value)
  return value.to_s if value == true || value == false
  string_value(value)
end

def permissions(value)
  # Broad shorthand cannot be represented without binding a GitHub permission
  # catalog; fail closed instead of pretending it is an empty/read-only map.
  mapping(value)
end

def defaults(value)
  run = mapping(mapping(value)["run"])
  raise "defaults_key" unless (run.keys - ["shell", "working-directory"]).empty?
  run
end

def service(value)
  value = {"image" => value} if value.is_a?(String)
  value = mapping(value)
  raise "service_key" unless (value.keys - ["image", "env", "ports", "options"]).empty?
  {
    "image" => string_value(value["image"]),
    "environment" => scalar_map(value["env"]),
    "ports" => string_list(value["ports"]),
    "options" => string_value(value["options"])
  }
end

def event_record(name, config)
  config = mapping(config)
  raise "event_key" unless (config.keys - [
    "branches", "branches-ignore", "tags", "tags-ignore", "paths",
    "paths-ignore", "types", "inputs"
  ]).empty?
  inputs = mapping(config["inputs"]).sort.map do |input_name, raw|
    input = mapping(raw)
    raise "input_key" unless (input.keys - [
      "type", "required", "default", "description", "options"
    ]).empty?
    {
      "name" => input_name, "type" => string_value(input["type"], "string"),
      "required" => boolean(input["required"]),
      "default_present" => input.key?("default")
    }.merge(input.key?("default") ? {"default" => input["default"]} : {})
  end
  {
    "name" => name.to_s,
    "branches" => string_list(config["branches"]),
    "branches_ignore" => string_list(config["branches-ignore"]),
    "tags" => string_list(config["tags"]),
    "tags_ignore" => string_list(config["tags-ignore"]),
    "paths" => string_list(config["paths"]),
    "paths_ignore" => string_list(config["paths-ignore"]),
    "types" => string_list(config["types"]),
    "dispatch_inputs" => inputs
  }
end

def scalar_map(value)
  value = mapping(value)
  raise "scalar_map" unless value.values.all? do |v|
    v.is_a?(String) || v.is_a?(Integer) || v == true || v == false
  end
  value
end

def secret_refs(value)
  if value.is_a?(String)
    value.scan(
      /(?:\$\{\{\s*)?secrets\.([A-Za-z_][A-Za-z0-9_-]*)(?:\s*\}\})?/
    ).flatten
  elsif value.is_a?(Hash)
    value.flat_map { |key, item| secret_refs(key) + secret_refs(item) }
  elsif value.is_a?(Array)
    value.flat_map { |item| secret_refs(item) }
  else
    []
  end.uniq.sort
end

raw = STDIN.read
value =
  if ARGV.fetch(0) == "json"
    JSON.parse(raw, object_class: StrictHash)
  else
    stream = Psych.parse_stream(raw)
    raise "yaml_documents" unless stream.children.length == 1
    stream.children.each { |document| reject(document.root) }
    Psych.safe_load(raw, aliases: false)
  end
raise "workflow_object" unless value.is_a?(Hash)
jobs = value.fetch("jobs")
raise "jobs_object" unless jobs.is_a?(Hash)
rows = []
workflow_permissions = permissions(value["permissions"])
workflow_environment = scalar_map(value["env"])
workflow_defaults = defaults(value["defaults"])
raise "ambiguous_on" if value.key?("on") && value.key?(true)
trigger_value = value.key?("on") ? value["on"] : value[true]
workflow_events =
  if trigger_value.is_a?(String)
    [event_record(trigger_value, {})]
  elsif trigger_value.is_a?(Array)
    trigger_value.map { |item| event_record(item, {}) }
  elsif trigger_value.is_a?(Hash)
    trigger_value.map { |event, config| event_record(event, config) }
  else
    raise "workflow_events"
  end
selected = JSON.parse(ARGV.fetch(2))
if selected
  raise "missing_job" unless (selected - jobs.keys).empty?
  jobs = jobs.select { |key, _| selected.include?(key) }
end
jobs.each do |key, job|
  raise "job_key" unless key.is_a?(String) && key.match?(/\A[A-Za-z0-9_.-]+\z/)
  raise "job_object" unless job.is_a?(Hash)
  name = job["name"] || key
  raise "job_name" unless name.is_a?(String) && !name.strip.empty?
  raise "job_expression" if name.include?("${{") || key.include?("${{")
  strategy = mapping(job["strategy"])
  matrix = strategy["matrix"]
  raise "unsupported_matrix" unless matrix.nil? || matrix == {}
  needs = string_list(job["needs"])
  if selected && !job.key?("permissions") && !value.key?("permissions")
    # Repository default token permissions are not immutable source policy.
    raise "unknown_default_permissions"
  end
  effective_permissions = job.key?("permissions") ?
    permissions(job["permissions"]) : workflow_permissions
  job_environment = scalar_map(job["env"])
  effective_environment = workflow_environment.merge(job_environment)
  job_defaults = defaults(job["defaults"])
  effective_defaults = workflow_defaults.merge(job_defaults)
  effective_defaults_run = {
    "shell" => string_value(effective_defaults["shell"]),
    "working_directory" => string_value(
      effective_defaults["working-directory"]
    )
  }
  steps = job["steps"]
  raise "job_steps" unless steps.is_a?(Array) && !steps.empty?
  normalized_steps = steps.map do |step|
    raise "step_object" unless step.is_a?(Hash)
    uses = step["uses"]
    run = step["run"]
    raise "step_kind" unless uses.is_a?(String) ^ run.is_a?(String)
    step_environment = scalar_map(step["env"])
    effective_step_environment = effective_environment.merge(step_environment)
    run_step = run.is_a?(String)
    normalized = {
      "kind" => (run_step ? "run" : "uses"),
      "name" => string_value(step["name"]),
      "condition" => condition(step["if"]),
      "continue_on_error" => boolean(step["continue-on-error"]),
      "uses" => uses.is_a?(String) ? uses : "",
      "with" => scalar_map(step["with"]),
      "run" => run_step ? run : "",
      "effective_shell" => (
        if run_step
          string_value(
            step["shell"] || effective_defaults["shell"]
          )
        else
          ""
        end
      ),
      "effective_working_directory" => (
        if run_step
          string_value(
            step["working-directory"] ||
            effective_defaults["working-directory"]
          )
        else
          ""
        end
      ),
      "effective_environment" => effective_step_environment
    }
    normalized.merge("secret_refs" => secret_refs(normalized))
  end
  checkouts = normalized_steps.select do |step|
    step["kind"] == "uses" && step["uses"].start_with?("actions/checkout@")
  end
  checkout_persist_credentials = checkouts.any? do |checkout|
    if checkout["with"].key?("persist-credentials")
      v = checkout["with"]["persist-credentials"]
      raise "checkout_credentials" unless [true, false, "true", "false"].include?(v)
      v == true || v == "true"
    else
      true
    end
  end
  runner_environment_asserted = normalized_steps.any? do |step|
    step["kind"] == "run" && step["condition"].empty? &&
      !step["continue_on_error"] &&
      ["", "bash", "sh"].include?(step["effective_shell"]) &&
      [
        'test "$RUNNER_ENVIRONMENT" = github-hosted',
        'test "${RUNNER_ENVIRONMENT:-github-hosted}" = github-hosted'
      ].include?(step["run"].strip)
  end
  environment = job["environment"]
  # An environment object is not the empty environment. The current normalized
  # contract has only a name, so reject richer objects rather than discard them.
  raise "github_environment_object" unless environment.nil? || environment.is_a?(String)
  observed_job = {
    "job_key" => key,
    "job_display_name" => name,
    "condition" => condition(job["if"]),
    "needs" => needs,
    "matrix" => (matrix || {}),
    "continue_on_error" => boolean(job["continue-on-error"]),
    "runs_on" => string_value(job["runs-on"]),
    "effective_defaults_run" => effective_defaults_run,
    "effective_permissions" => effective_permissions,
    "effective_environment" => effective_environment,
    "services" => mapping(job["services"]).transform_values { |v| service(v) },
    "container" => job.key?("container") ? service(job["container"]) : nil,
    "github_environment" => string_value(environment),
    "checkout_persist_credentials" => checkout_persist_credentials,
    "runner_environment_asserted" => runner_environment_asserted,
    "steps" => normalized_steps
  }
  rows << observed_job.merge("secret_refs" => secret_refs(observed_job))
end
name = value["name"] || File.basename(ARGV.fetch(1), File.extname(ARGV.fetch(1)))
raise "workflow_name" unless name.is_a?(String) && !name.strip.empty?
raise "workflow_name" if name.include?("${{") || (selected && !value.key?("name"))
puts JSON.generate({
  "schema" => "normalized_github_workflow_source_v1",
  "workflow_path" => ARGV.fetch(1),
  "workflow_display_name" => name,
  "workflow_name" => name,
  "jobs" => rows.sort_by { |row| row["job_key"] },
  "permissions" => workflow_permissions,
  "environment" => workflow_environment,
  "defaults_run" => {
    "shell" => string_value(workflow_defaults["shell"]),
    "working_directory" => string_value(workflow_defaults["working-directory"])
  },
  "events" => workflow_events
})
