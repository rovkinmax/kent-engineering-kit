from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
import os
import re
from typing import Any
import tomllib

from .model import SpecError, validate_execution_target


DELIVERY_PROFILES = {"lite", "standard", "team", "release"}
SMOKE_POLICIES = {"disabled", "conditional", "required"}
WRITER_SESSION_POLICIES = {"continuous", "fresh_per_slice"}
CODER_SELECTION_POLICIES = {"disabled", "complexity"}
PR_MERGE_STRATEGIES = {"auto", "merge", "squash", "rebase"}
BRANCH_IDENTITY_POLICIES = {"task", "jira", "github_issue"}
DELIVERY_RELIABILITY_POLICIES = {"v1"}
CONTEXT_MANIFEST_KEYS = {"plan", "implement", "review", "smoke", "delivery"}
_RETIRED_KIT_ANDROID_ADAPTERS = frozenset({
    "android_apk_install", "android_tools", "mobile_resource_lock", "resource_lease",
})
PACKAGE_PUBLISH_TOPOLOGY = "manual-package-publish-after-main"
PROJECT_MEMORY_COMMANDS = {
    "project_memory": ".kent/scripts/workflow-project-memory",
    "project_memory_core": ".kent/scripts/workflow_project_memory.py",
}
PROJECT_MEMORY_COMMAND_VERSIONS = {
    "project_memory": "1.0.0",
    "project_memory_core": "1.0.0",
}
KIT_RUNTIME_COMMAND = "kit_runtime_loader"
KIT_RUNTIME_COMMAND_PATH = ".kent/scripts/workflow_kit_runtime.py"
KIT_RUNTIME_COMMAND_VERSION = "1.0.0"
KIT_RUNTIME_SOURCE_BINDING_COMMAND = "kit_runtime_source_binding"
KIT_RUNTIME_SOURCE_BINDING_PATH = ".kent/scripts/workflow_sdk_source_binding.py"
KIT_RUNTIME_COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
KIT_RUNTIME_REF_PATTERN = re.compile(
    r"^refs/(?:remotes|tags)/[A-Za-z0-9._/-]+$"
)
PROJECT_MEMORY_KEY_PATTERN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
)
SCHEMA4_ONLY_ROOT_KEYS = {
    "kit_managed_commands",
    "command_versions",
    "ci_archive_reader_sources",
    "release",
}
MAX_CI_ARCHIVE_READER_SOURCES = 64
RELEASE_FIELDS = {
    "topology_kind",
    "adoption_mode",
    "spec_path",
    "builder_path",
    "snapshot_path",
}
RELEASE_SOURCE_CONTRACTS = {
    "git-release-builder": ("managed-in-place",),
    "git-release-metadata": ("metadata-only",),
    "git-release-builder-or-metadata": ("managed-in-place", "metadata-only"),
}
LEGACY_RELEASE_TOPOLOGY_ALIASES = {
    "appsome-release-publication": "git-release-builder",
    "puber-release": "git-release-builder",
    "sdk-merged-main-publication": "git-release-builder-or-metadata",
    "slack-reader-release": "git-release-builder",
}
WORK_KIND_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
SEMVER_PATTERN = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
RUNTIME_CONTRACT_VERSION = "2.2.0"
PREVIOUS_RUNTIME_CONTRACT_VERSION = "2.1.0"
LEGACY_RUNTIME_CONTRACT_VERSION = "2.0.0"
VERIFY_COMMAND_VERSION = "2.0.0"
CHECKPOINT_VERSION = "1.2.0"
PREVIOUS_CHECKPOINT_VERSION = "1.1.0"
PREPARE_CI_VERSION = "3.1.0"
PREVIOUS_PREPARE_CI_VERSION = "3.0.0"
LEGACY_PREPARE_CI_VERSION = "2.0.0"
JANITOR_VERSION = "3.1.0"
PREVIOUS_JANITOR_VERSION = "3.0.0"
LEGACY_JANITOR_VERSION = "2.0.0"
WAIT_CI_VERSION = "4.1.0"
PREVIOUS_WAIT_CI_VERSION = "4.0.0"
LEGACY_WAIT_CI_VERSION = "3.0.0"
WAIT_PR_VERSION = "4.1.0"
PREVIOUS_WAIT_PR_VERSION = "4.0.0"
LEGACY_WAIT_PR_VERSION = "3.0.0"
GITHUB_OBSERVATION_VERSION = "1.1.0"
PREVIOUS_GITHUB_OBSERVATION_VERSION = "1.0.0"
RUNTIME_EVIDENCE_VERSION = "2.1.0"
SUPPORTED_RUNTIME_CONTRACT_VERSIONS = {
    LEGACY_RUNTIME_CONTRACT_VERSION,
    PREVIOUS_RUNTIME_CONTRACT_VERSION,
    RUNTIME_CONTRACT_VERSION,
}
SUPPORTED_PREPARE_CI_VERSIONS = {
    LEGACY_PREPARE_CI_VERSION,
    PREVIOUS_PREPARE_CI_VERSION,
    PREPARE_CI_VERSION,
}
RUNTIME_CONTRACT_COMMANDS = {
    "runtime_contracts",
    "verify",
    "evidence",
}
OBSERVATION_COMMAND = "github_observation"
MONITORING_COMMANDS = {
    "wait_ci",
    "wait_pr",
    OBSERVATION_COMMAND,
}
ROLE_PROMPT_DIRECTORIES = (
    Path(".kent/subagents"),
    Path(".kent/agents"),
)
ROLE_EXECUTION_FIELD_PATTERN = re.compile(
    r"^\s*(model|tools)\s*:",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class WorkKind:
    key: str
    description: str
    plan: str
    implement: str


@dataclass(frozen=True)
class ReleaseProfile:
    topology_kind: str
    adoption_mode: str
    spec_path: str
    builder_path: str
    snapshot_path: str


@dataclass(frozen=True)
class ProjectMemoryProfile:
    root: str | None
    project_key: str
    project_uid: str
    mode: str


@dataclass(frozen=True)
class KitRuntimeProfile:
    schema_version: int
    root: str
    commit: str
    publication_ref: str


def kit_runtime_profile(value: Any) -> KitRuntimeProfile:
    label = "kit_runtime"
    if not isinstance(value, dict) or set(value) != {
        "schema_version", "root", "commit", "publication_ref",
    }:
        raise SpecError(
            f"{label} must contain exactly schema_version, root, commit, "
            "and publication_ref"
        )
    schema_version = value["schema_version"]
    root = value["root"]
    commit = value["commit"]
    publication_ref = value["publication_ref"]
    if type(schema_version) is not int or schema_version != 1:
        raise SpecError(f"{label}.schema_version must be 1")
    if (
        not isinstance(root, str)
        or not root
        or "\x00" in root
        or not Path(root).is_absolute()
        or str(Path(root)) != root
        or ".." in Path(root).parts
    ):
        raise SpecError(f"{label}.root must be a canonical absolute path")
    if (
        not isinstance(commit, str)
        or KIT_RUNTIME_COMMIT_PATTERN.fullmatch(commit) is None
    ):
        raise SpecError(f"{label}.commit must be a full lowercase Git commit")
    if (
        not isinstance(publication_ref, str)
        or KIT_RUNTIME_REF_PATTERN.fullmatch(publication_ref) is None
        or publication_ref.endswith("/HEAD")
        or any(part in {"", ".", ".."} for part in publication_ref.split("/"))
        or publication_ref.endswith(".lock")
    ):
        raise SpecError(
            f"{label}.publication_ref must be a full remote-tracking or tag ref"
        )
    return KitRuntimeProfile(
        schema_version=schema_version,
        root=root,
        commit=commit,
        publication_ref=publication_ref,
    )


def parse_ci_archive_reader_sources(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > MAX_CI_ARCHIVE_READER_SOURCES:
        raise SpecError(
            "ci_archive_reader_sources must be a bounded array of project-relative paths"
        )
    paths = []
    total_bytes = 0
    for index, item in enumerate(value):
        label = f"ci_archive_reader_sources[{index}]"
        if (
            not isinstance(item, str)
            or not item
            or "\x00" in item
            or "\\" in item
            or item.startswith("/")
            or PureWindowsPath(item).is_absolute()
            or any(part in {"", ".", ".."} for part in item.split("/"))
            or PurePosixPath(item).as_posix() != item
            or any(character in item for character in "*?[]")
        ):
            raise SpecError(f"{label} is not a normalized project-relative path")
        try:
            size = len(item.encode("utf-8"))
        except UnicodeEncodeError as error:
            raise SpecError(f"{label} is not valid UTF-8") from error
        if size > 4096:
            raise SpecError(f"{label} exceeds its path byte limit")
        total_bytes += size
        if total_bytes > MAX_CI_ARCHIVE_READER_SOURCES * 4096:
            raise SpecError("ci_archive_reader_sources exceeds its byte limit")
        paths.append(item)
    if len(paths) != len(set(paths)):
        raise SpecError("ci_archive_reader_sources must be unique")
    return tuple(paths)


@dataclass(frozen=True)
class ProjectProfile:
    project_root: Path
    schema_version: int
    minimum_kent_version: str
    project_name: str
    workflow_prefix: str
    delivery_profile: str
    platforms: tuple[str, ...]
    required_adapters: tuple[str, ...]
    kit_managed_adapters: tuple[str, ...]
    source_control: str
    issue_tracker: str
    release_topology: str | None
    kit_managed_commands: tuple[str, ...]
    command_versions: dict[str, str]
    ci_archive_reader_sources: tuple[str, ...]
    release: ReleaseProfile | None
    project_memory: ProjectMemoryProfile | None
    kit_runtime: KitRuntimeProfile | None
    execution_default: str
    execution_overrides: dict[str, str]
    policies: dict[str, str]
    capabilities: dict[str, bool]
    commands: dict[str, str]
    procedures: dict[str, str]
    context_manifests: dict[str, str]
    work_kinds: dict[str, WorkKind]
    adapters: dict[str, str]
    roles: dict[str, str]
    native_release: bool = False

    @classmethod
    def load(cls, project_root: Path, *, check_files: bool = True) -> "ProjectProfile":
        root = project_root.expanduser().resolve()
        profile_path = root / ".kent" / "workflow-profile.toml"
        if not profile_path.is_file():
            raise SpecError(f"project profile not found: {profile_path}")

        try:
            contents = profile_path.read_text()
        except OSError as error:
            raise SpecError(f"cannot load project profile {profile_path}: {error}") from error
        return cls.from_toml(root, contents, source=str(profile_path), check_files=check_files)

    @classmethod
    def from_toml(
        cls,
        project_root: Path,
        contents: str,
        *,
        source: str = "project profile",
        check_files: bool = True,
    ) -> "ProjectProfile":
        root = project_root.expanduser().resolve()
        try:
            raw = tomllib.loads(contents)
        except tomllib.TOMLDecodeError as error:
            raise SpecError(f"cannot load project profile {source}: {error}") from error
        schema_version = require_int(raw, "schema_version")
        if schema_version not in {3, 4}:
            raise SpecError(
                f"unsupported profile schema {schema_version}; expected 3 or 4"
            )
        native_release = False
        if schema_version == 3:
            schema4_fields = sorted(SCHEMA4_ONLY_ROOT_KEYS & set(raw))
            if schema4_fields:
                raise SpecError(
                    "profile schema 3 does not support root keys: "
                    f"{schema4_fields}"
                )
            release_topology: str | None = require_string(
                raw,
                "release_topology",
            )
            kit_managed_commands: tuple[str, ...] = ()
            command_versions: dict[str, str] = {}
            release: ReleaseProfile | None = None
        else:
            if "release_topology" in raw:
                raise SpecError(
                    "profile schema 4 does not support release_topology"
                )
            release_topology = None
            kit_managed_commands = tuple(
                require_string_list(raw, "kit_managed_commands")
            )
            command_versions = string_table(
                require_table(raw, "command_versions"),
                "command_versions",
            )
            release_table = require_table(raw, "release")
            if "source" in release_table:
                if release_table != {"source": "native"}:
                    raise SpecError(
                        'native release must declare only release.source = "native"'
                    )
                native_release = True
                release = None
            else:
                release = release_profile(release_table)
        execution = require_table(raw, "execution")
        project_memory = (
            project_memory_profile(raw["project_memory"])
            if "project_memory" in raw
            else None
        )
        selected_kit_runtime = (
            kit_runtime_profile(raw["kit_runtime"])
            if "kit_runtime" in raw
            else None
        )
        capabilities = bool_table(
            require_table(raw, "capabilities"),
            "capabilities",
        )
        profile = cls(
            project_root=root,
            schema_version=schema_version,
            minimum_kent_version=require_string(raw, "minimum_kent_version"),
            project_name=require_string(raw, "project_name"),
            workflow_prefix=require_string(raw, "workflow_prefix"),
            delivery_profile=require_string(raw, "delivery_profile"),
            platforms=tuple(require_string_list(raw, "platforms")),
            required_adapters=tuple(
                require_string_list(raw, "required_adapters")
            ),
            kit_managed_adapters=tuple(
                require_string_list(raw, "kit_managed_adapters")
            ),
            source_control=require_string(raw, "source_control"),
            issue_tracker=require_string(raw, "issue_tracker"),
            release_topology=release_topology,
            kit_managed_commands=kit_managed_commands,
            command_versions=command_versions,
            ci_archive_reader_sources=parse_ci_archive_reader_sources(
                raw.get("ci_archive_reader_sources", [])
            ),
            release=release,
            project_memory=project_memory,
            kit_runtime=selected_kit_runtime,
            execution_default=require_string(execution, "default_target"),
            execution_overrides=string_table(
                execution.get("overrides", {}),
                "execution.overrides",
            ),
            policies=string_table(require_table(raw, "policies"), "policies"),
            capabilities=capabilities,
            commands=string_table(require_table(raw, "commands"), "commands"),
            procedures=string_table(raw.get("procedures", {}), "procedures"),
            context_manifests=string_table(
                require_table(raw, "context_manifests"),
                "context_manifests",
            ),
            work_kinds=work_kind_table(require_table(raw, "work_kinds")),
            adapters=string_table(raw.get("adapters", {}), "adapters"),
            roles=string_table(require_table(raw, "roles"), "roles"),
            native_release=native_release,
        )
        profile.validate(check_files=check_files)
        return profile

    def validate_current_adapter_ownership(self) -> None:
        """Admission for current sync/generation; historical profile readers still parse old bindings."""
        retired = sorted(_RETIRED_KIT_ANDROID_ADAPTERS.intersection(self.kit_managed_adapters))
        if retired:
            raise SpecError(
                "retired Kit-managed Android adapters in kit_managed_adapters: "
                f"{', '.join(retired)}; select project-owned adapters or remove "
                "obsolete mappings through the project procedure"
            )

    def validate(self, *, check_files: bool = True) -> None:
        if self.schema_version not in {3, 4}:
            raise SpecError(
                f"unsupported profile schema {self.schema_version}; expected 3 or 4"
            )
        if type(self.native_release) is not bool:
            raise SpecError("native_release must be a boolean")
        if self.native_release and (
            self.schema_version != 4 or self.release is not None
        ):
            raise SpecError("native release requires schema 4 and no Git release profile")
        parse_ci_archive_reader_sources(list(self.ci_archive_reader_sources))
        self.validate_kit_runtime()
        if self.schema_version == 4:
            self.validate_schema4(check_files=check_files)
        minimum_version = self.minimum_version_tuple()
        if minimum_version < (2, 6, 1):
            raise SpecError(
                "profile minimum_kent_version must be 2.6.1 or newer"
            )
        if self.delivery_profile not in DELIVERY_PROFILES:
            raise SpecError(
                f"unsupported delivery_profile {self.delivery_profile!r}"
            )
        delivery_reliability = self.policies.get("delivery_reliability")
        if delivery_reliability is not None:
            if delivery_reliability not in DELIVERY_RELIABILITY_POLICIES:
                raise SpecError(
                    "unsupported policies.delivery_reliability "
                    f"{delivery_reliability!r}; expected one of "
                    f"{sorted(DELIVERY_RELIABILITY_POLICIES)}"
                )
        configured_memory_commands = {
            key: self.command(key) for key in PROJECT_MEMORY_COMMANDS
        }
        has_memory_command = any(configured_memory_commands.values())
        if self.project_memory is not None and self.project_memory.root is not None:
            memory_store = (
                Path(self.project_memory.root)
                / self.project_memory.project_key
            )
            if memory_store == self.project_root or memory_store.is_relative_to(
                self.project_root
            ):
                raise SpecError(
                    "project_memory storage must be outside the project checkout"
                )
        if self.project_memory is not None or has_memory_command:
            for key, expected_path in PROJECT_MEMORY_COMMANDS.items():
                if configured_memory_commands[key] != expected_path:
                    raise SpecError(
                        "project_memory source commands must use the exact "
                        f"sibling closure; {key} must be {expected_path!r}"
                    )
            if self.schema_version == 4:
                missing = set(PROJECT_MEMORY_COMMANDS) - set(
                    self.kit_managed_commands
                )
                if missing:
                    raise SpecError(
                        "schema 4 project_memory requires both sibling "
                        f"commands to be toolkit-managed: {sorted(missing)}"
                    )
                for key, expected_version in (
                    PROJECT_MEMORY_COMMAND_VERSIONS.items()
                ):
                    actual_version = self.command_versions.get(key)
                    if actual_version != expected_version:
                        raise SpecError(
                            f"command_versions.{key} must be "
                            f"{expected_version!r} for the project_memory "
                            "source closure"
                        )
        if not self.platforms:
            raise SpecError("profile must declare at least one platform")
        validate_execution_target(self.execution_default)
        for target in self.execution_overrides.values():
            validate_execution_target(target)

        smoke_policy = self.smoke_policy()
        if smoke_policy not in SMOKE_POLICIES:
            raise SpecError(
                f"unsupported policies.smoke {smoke_policy!r}; expected one of "
                f"{sorted(SMOKE_POLICIES)}"
            )
        writer_session_policy = self.writer_session_policy()
        if writer_session_policy not in WRITER_SESSION_POLICIES:
            raise SpecError(
                "unsupported policies.writer_sessions "
                f"{writer_session_policy!r}; expected one of "
                f"{sorted(WRITER_SESSION_POLICIES)}"
            )
        coder_selection_policy = self.coder_selection_policy()
        if coder_selection_policy not in CODER_SELECTION_POLICIES:
            raise SpecError(
                "unsupported policies.coder_selection "
                f"{coder_selection_policy!r}; expected one of "
                f"{sorted(CODER_SELECTION_POLICIES)}"
            )
        if (
            coder_selection_policy == "complexity"
            and writer_session_policy != "continuous"
        ):
            raise SpecError(
                "policies.coder_selection = 'complexity' requires "
                "policies.writer_sessions = 'continuous'"
            )
        pr_merge_strategy = self.pr_merge_strategy()
        if pr_merge_strategy not in PR_MERGE_STRATEGIES:
            raise SpecError(
                "unsupported policies.pr_merge_strategy "
                f"{pr_merge_strategy!r}; expected one of "
                f"{sorted(PR_MERGE_STRATEGIES)}"
            )
        branch_identity_policy = self.branch_identity_policy()
        if branch_identity_policy not in BRANCH_IDENTITY_POLICIES:
            raise SpecError(
                "unsupported policies.branch_identity "
                f"{branch_identity_policy!r}; expected one of "
                f"{sorted(BRANCH_IDENTITY_POLICIES)}"
            )
        if branch_identity_policy == "jira" and self.issue_tracker != "jira":
            raise SpecError(
                "policies.branch_identity = 'jira' requires "
                "issue_tracker = 'jira'"
            )
        if (
            branch_identity_policy == "github_issue"
            and self.source_control != "github"
        ):
            raise SpecError(
                "policies.branch_identity = 'github_issue' requires "
                "source_control = 'github'"
            )
        if "device_smoke" in self.capabilities:
            raise SpecError(
                "capabilities.device_smoke was removed in profile schema 3; "
                "use policies.smoke"
            )
        if len(set(self.required_adapters)) != len(self.required_adapters):
            raise SpecError("required_adapters must not contain duplicates")
        if len(set(self.kit_managed_adapters)) != len(
            self.kit_managed_adapters
        ):
            raise SpecError("kit_managed_adapters must not contain duplicates")
        unmanaged_requirements = set(self.kit_managed_adapters) - set(
            self.required_adapters
        )
        if unmanaged_requirements:
            raise SpecError(
                "kit_managed_adapters must be required adapters: "
                f"{sorted(unmanaged_requirements)}"
            )
        for adapter_key in self.required_adapters:
            configured_path = self.adapter(adapter_key)
            if not configured_path:
                raise SpecError(
                    f"required adapter {adapter_key!r} is missing from adapters"
                )
            if not check_files:
                continue
            adapter_path = self.resolve_project_path(
                configured_path,
                f"adapters.{adapter_key}",
            )
            if not adapter_path.is_file():
                raise SpecError(
                    f"required adapter not found: {adapter_path}"
                )
            if not os.access(adapter_path, os.X_OK):
                raise SpecError(
                    f"required adapter is not executable by the current user: "
                    f"{adapter_path}"
                )

        for capability in (
            "managed_worktrees",
            "pull_requests",
            "ci_monitoring",
            "standards_review",
            "compliance_review",
            "spec_review",
        ):
            if capability not in self.capabilities:
                raise SpecError(f"missing capability {capability!r}")

        if not self.command("dispatch"):
            raise SpecError("profile command 'dispatch' is required")
        if not self.command("verify"):
            raise SpecError("profile command 'verify' is required")
        if not self.command("checkpoint"):
            raise SpecError("profile command 'checkpoint' is required")
        if not self.command("evidence"):
            raise SpecError("profile command 'evidence' is required")
        for command_key in (
            "plan_contract",
            "plan_contract_accept",
            "plan_contract_continue",
            "plan_contract_verify",
            "plan_contract_fix_continue",
        ):
            if not self.command(command_key):
                raise SpecError(
                    f"profile command {command_key!r} is required"
                )
        if branch_identity_policy != "task" and not self.command("branch_identity"):
            raise SpecError(
                "profile command 'branch_identity' is required when "
                "policies.branch_identity is not 'task'"
            )
        if self.capability("managed_worktrees") and not self.command("janitor"):
            raise SpecError(
                "profile command 'janitor' is required for managed worktrees"
            )
        if self.capability("pull_requests"):
            if self.source_control != "github":
                raise SpecError(
                    "generated pull-request waiting currently requires "
                    "source_control = 'github'"
                )
            if not self.command("wait_pr"):
                raise SpecError(
                    "profile command 'wait_pr' is required for pull requests"
                )
        if self.capability("ci_monitoring") and not self.command("wait_ci"):
            raise SpecError(
                "profile command 'wait_ci' is required for CI monitoring"
            )
        if self.package_publish_after_main():
            if not self.capability("pull_requests"):
                raise SpecError(
                    f"release_topology {PACKAGE_PUBLISH_TOPOLOGY!r} "
                    "requires pull_requests"
                )
            if not self.procedure("publish"):
                raise SpecError(
                    f"release_topology {PACKAGE_PUBLISH_TOPOLOGY!r} "
                    "requires procedures.publish"
                )
            if check_files:
                publish_path = self.resolve_project_path(
                    self.procedure("publish"),
                    "procedures.publish",
                )
                if not publish_path.is_file():
                    raise SpecError(
                        f"publish procedure not found: {publish_path}"
                    )

        manifest_keys = set(self.context_manifests)
        if manifest_keys != CONTEXT_MANIFEST_KEYS:
            missing = sorted(CONTEXT_MANIFEST_KEYS - manifest_keys)
            unknown = sorted(manifest_keys - CONTEXT_MANIFEST_KEYS)
            raise SpecError(
                "context_manifests must declare exactly "
                f"{sorted(CONTEXT_MANIFEST_KEYS)}; missing={missing}, "
                f"unknown={unknown}"
            )
        if check_files:
            for key in sorted(CONTEXT_MANIFEST_KEYS):
                manifest_path = self.resolve_project_path(
                    self.context_manifest(key),
                    f"context_manifests.{key}",
                )
                if not manifest_path.is_file():
                    raise SpecError(
                        f"context manifest not found: {manifest_path}"
                    )

        if not self.work_kinds:
            raise SpecError("profile must declare at least one work kind")
        for key, work_kind in self.work_kinds.items():
            if key != work_kind.key:
                raise SpecError(
                    f"work kind mapping key {key!r} does not match "
                    f"{work_kind.key!r}"
                )
            if not check_files:
                continue
            for stage, configured_path in (
                ("plan", work_kind.plan),
                ("implement", work_kind.implement),
            ):
                procedure_path = self.resolve_project_path(
                    configured_path,
                    f"work_kinds.{key}.{stage}",
                )
                if not procedure_path.is_file():
                    raise SpecError(
                        f"work kind procedure not found: {procedure_path}"
                    )

        required_roles = {
            "fix",
            "implementation",
            "orchestrator",
            "release",
        }
        if smoke_policy != "disabled":
            required_roles.add("qa")
        if self.capability("pull_requests"):
            required_roles.add("ci")
        if self.capability("standards_review"):
            required_roles.add("standards_review")
        if (
            self.capability("pull_requests")
            and self.capability("compliance_review")
        ):
            required_roles.add("compliance")
        if self.capability("spec_review"):
            required_roles.add("spec_review")
        if self.package_publish_after_main():
            required_roles.add("package_release")
        if not any(
            self.optional_role(role)
            for role in ("plan_review", "spec_review", "researcher")
        ):
            raise SpecError(
                "project profile requires at least one Plan Review role "
                "among plan_review, spec_review, and researcher"
            )
        for role in sorted(required_roles):
            self.role(role)

        if self.capability("ci_monitoring") and not self.capability("pull_requests"):
            raise SpecError("ci_monitoring requires pull_requests")
        if check_files:
            validate_project_role_prompts(self.project_root)

    def validate_schema4(self, *, check_files: bool) -> None:
        if len(set(self.kit_managed_commands)) != len(
            self.kit_managed_commands
        ):
            raise SpecError("kit_managed_commands must not contain duplicates")

        managed_commands = set(self.kit_managed_commands)
        for key in sorted(managed_commands):
            if not self.command(key):
                raise SpecError(
                    f"kit managed command {key!r} must have a non-empty "
                    "path in commands"
                )
        version_keys = set(self.command_versions)
        if version_keys != managed_commands:
            missing = sorted(managed_commands - version_keys)
            extra = sorted(version_keys - managed_commands)
            raise SpecError(
                "command_versions must match kit_managed_commands exactly: "
                f"missing={missing}, extra={extra}"
            )
        for key, version in sorted(self.command_versions.items()):
            if SEMVER_PATTERN.fullmatch(version) is None:
                raise SpecError(
                    f"command_versions.{key} must use numeric "
                    "major.minor.patch format"
                )
        if self.kit_runtime is not None:
            if self.schema_version != 4:
                raise SpecError("kit_runtime binding requires profile schema 4")
            if KIT_RUNTIME_COMMAND not in managed_commands:
                raise SpecError(
                    "kit_runtime binding requires the managed "
                    "'kit_runtime_loader' command"
                )
            if (
                self.command_versions.get(KIT_RUNTIME_COMMAND)
                != KIT_RUNTIME_COMMAND_VERSION
            ):
                raise SpecError(
                    "kit_runtime_loader requires command version 1.0.0"
                )

        runtime_keys = set(self.kit_managed_commands) & (
            RUNTIME_CONTRACT_COMMANDS | MONITORING_COMMANDS | {"janitor"}
        )
        runtime_version = self.command_versions.get("runtime_contracts")
        if "prepare_ci" in managed_commands and (
            self.command_versions.get("prepare_ci")
            not in SUPPORTED_PREPARE_CI_VERSIONS
        ):
            raise SpecError("prepare_ci adoption has an unsupported command version")
        runtime_versions = {
            key for key, value in self.command_versions.items()
            if key in runtime_keys and value in SUPPORTED_RUNTIME_CONTRACT_VERSIONS
        }
        v2_adoption = "runtime_contracts" in runtime_keys
        if "prepare_ci" in managed_commands and not v2_adoption:
            raise SpecError(
                "prepare_ci adoption requires runtime-contract v2 support"
            )
        if v2_adoption:
            if runtime_version not in SUPPORTED_RUNTIME_CONTRACT_VERSIONS:
                raise SpecError(
                    "runtime_contracts adoption requires a supported runtime "
                    "contract command version"
                )
            current_family = runtime_version == RUNTIME_CONTRACT_VERSION
            previous_family = (
                runtime_version == PREVIOUS_RUNTIME_CONTRACT_VERSION
            )
            expected = set(RUNTIME_CONTRACT_COMMANDS)
            if self.capabilities.get("managed_worktrees", False):
                expected.add("janitor")
            if self.capabilities.get("pull_requests", False):
                expected.add("wait_pr")
                expected.add(OBSERVATION_COMMAND)
            if self.capabilities.get("ci_monitoring", False):
                expected.add("wait_ci")
            if runtime_keys != expected:
                raise SpecError(
                    "runtime-contract v2 kit_managed_commands must contain the "
                    "exact conditional runtime subset "
                    f"{sorted(expected)!r}"
                )
            expected_versions = {
                "runtime_contracts": runtime_version,
                "verify": VERIFY_COMMAND_VERSION,
                "evidence": (
                    RUNTIME_EVIDENCE_VERSION
                    if current_family or previous_family
                    else LEGACY_RUNTIME_CONTRACT_VERSION
                ),
                "janitor": (
                    JANITOR_VERSION if current_family else
                    PREVIOUS_JANITOR_VERSION if previous_family else
                    LEGACY_JANITOR_VERSION
                ),
                "wait_ci": (
                    WAIT_CI_VERSION if current_family else
                    PREVIOUS_WAIT_CI_VERSION if previous_family else
                    LEGACY_WAIT_CI_VERSION
                ),
                "wait_pr": (
                    WAIT_PR_VERSION if current_family else
                    PREVIOUS_WAIT_PR_VERSION if previous_family else
                    LEGACY_WAIT_PR_VERSION
                ),
                OBSERVATION_COMMAND: (
                    GITHUB_OBSERVATION_VERSION
                    if current_family
                    else PREVIOUS_GITHUB_OBSERVATION_VERSION
                ),
            }
            if "prepare_ci" in managed_commands:
                expected_versions["prepare_ci"] = (
                    PREPARE_CI_VERSION if current_family else
                    PREVIOUS_PREPARE_CI_VERSION if previous_family else
                    LEGACY_PREPARE_CI_VERSION
                )
            if "checkpoint" in managed_commands:
                expected_versions["checkpoint"] = (
                    CHECKPOINT_VERSION if current_family else
                    PREVIOUS_CHECKPOINT_VERSION if previous_family else
                    "1.0.0"
                )
            for key in sorted(expected):
                if self.command_versions.get(key) != expected_versions[key]:
                    raise SpecError(
                        "runtime-contract v2 managed command "
                        f"{key!r} requires version "
                        f"{expected_versions[key]!r}"
                    )
            if "checkpoint" in managed_commands and self.command_versions.get(
                "checkpoint"
            ) != expected_versions["checkpoint"]:
                raise SpecError(
                    "runtime-contract v2 managed command 'checkpoint' "
                    f"requires version {expected_versions['checkpoint']!r}"
                )
            support_parent = Path(self.command("runtime_contracts")).parent
            for key in sorted(expected):
                if Path(self.command(key)).parent != support_parent:
                    raise SpecError(
                        "runtime-contract v2 managed command paths must share "
                        "the runtime_contracts parent directory"
                    )
        elif runtime_versions or runtime_keys:
            if runtime_versions:
                raise SpecError(
                    "runtime-contract command versions require runtime_contracts adoption"
                )
            if "runtime_contracts" in self.command_versions:
                raise SpecError(
                    "runtime_contracts must be managed to adopt runtime contracts"
                )
            if OBSERVATION_COMMAND in self.command_versions:
                raise SpecError(
                    "github_observation must be managed to adopt the "
                    "GitHub observation contract"
                )

        release = self.release
        if release is None:
            if not self.native_release:
                raise SpecError("profile schema 4 requires a release table")
        else:
            validate_release_adoption(release)

        targets: dict[str, str] = {}
        for table_name, table in (
            ("adapters", self.adapters),
            ("commands", self.commands),
        ):
            for key, path in sorted(table.items()):
                if not path:
                    continue
                normalized = validate_normalized_project_path(
                    path,
                    f"{table_name}.{key}",
                )
                previous = targets.get(normalized)
                if previous is not None:
                    raise SpecError(
                        f"{table_name}.{key} aliases {previous}; "
                        "adapter and command targets must be unique"
                    )
                targets[normalized] = f"{table_name}.{key}"

        if release is None:
            return

        validate_normalized_project_path(
            release.spec_path,
            "release.spec_path",
        )
        if release.builder_path:
            validate_normalized_project_path(
                release.builder_path,
                "release.builder_path",
            )
        validate_normalized_project_path(
            release.snapshot_path,
            "release.snapshot_path",
        )
        if not check_files:
            return
        for field, configured_path in (
            ("spec_path", release.spec_path),
            ("builder_path", release.builder_path),
            ("snapshot_path", release.snapshot_path),
        ):
            if not configured_path:
                continue
            path = self.resolve_project_path(
                configured_path,
                f"release.{field}",
            )
            if not path.is_file():
                raise SpecError(
                    f"release {field.replace('_', ' ')} not found: {path}"
                )

    def execution_target(self, workflow_kind: str) -> str:
        return self.execution_overrides.get(workflow_kind, self.execution_default)

    def minimum_version_tuple(self) -> tuple[int, int, int]:
        match = SEMVER_PATTERN.fullmatch(self.minimum_kent_version)
        if match is None:
            raise SpecError(
                "minimum_kent_version must use numeric major.minor.patch format"
            )
        return tuple(int(part) for part in match.groups())

    def capability(self, key: str) -> bool:
        try:
            return self.capabilities[key]
        except KeyError as error:
            raise SpecError(f"unknown capability {key!r}") from error

    def smoke_policy(self) -> str:
        policy = self.policies.get("smoke", "").strip()
        if not policy:
            raise SpecError("profile policy 'smoke' is required")
        return policy

    def writer_session_policy(self) -> str:
        return self.policies.get("writer_sessions", "continuous").strip()

    def coder_selection_policy(self) -> str:
        return self.policies.get("coder_selection", "disabled").strip()

    def pr_merge_strategy(self) -> str:
        return self.policies.get("pr_merge_strategy", "auto").strip()

    def branch_identity_policy(self) -> str:
        return self.policies.get("branch_identity", "task").strip()

    def delivery_reliability_policy(self) -> str:
        return self.policies.get("delivery_reliability", "").strip()

    def package_publish_after_main(self) -> bool:
        return (
            self.schema_version == 3
            and self.release_topology == PACKAGE_PUBLISH_TOPOLOGY
        )

    def runtime_contracts_v2(self) -> bool:
        return (
            self.schema_version == 4
            and "runtime_contracts" in self.kit_managed_commands
            and self.command_versions.get("runtime_contracts")
            in SUPPORTED_RUNTIME_CONTRACT_VERSIONS
        )

    def source_ci_contract(self) -> bool:
        """Whether this profile opted into source-derived CI preparation."""
        return (
            self.schema_version == 4
            and "prepare_ci" in self.kit_managed_commands
            and self.command_versions.get("prepare_ci")
            in SUPPORTED_PREPARE_CI_VERSIONS
        )

    def runtime_contracts_v2_1(self) -> bool:
        return (
            self.runtime_contracts_v2()
            and self.command_versions.get("runtime_contracts")
            in {
                PREVIOUS_RUNTIME_CONTRACT_VERSION,
                RUNTIME_CONTRACT_VERSION,
            }
        )

    def source_ci_contract_v3(self) -> bool:
        return (
            self.source_ci_contract()
            and self.command_versions.get("prepare_ci")
            in {PREVIOUS_PREPARE_CI_VERSION, PREPARE_CI_VERSION}
        )

    def runtime_contracts_v2_2(self) -> bool:
        return (
            self.runtime_contracts_v2()
            and self.command_versions.get("runtime_contracts")
            == RUNTIME_CONTRACT_VERSION
        )

    def command(self, key: str) -> str:
        return self.commands.get(key, "").strip()

    def validate_kit_runtime(self) -> None:
        if self.kit_runtime is None:
            if self.command(KIT_RUNTIME_SOURCE_BINDING_COMMAND):
                raise SpecError(
                    "kit_runtime_source_binding requires a kit_runtime binding"
                )
            return
        if self.schema_version != 4:
            raise SpecError("kit_runtime binding requires profile schema 4")
        if self.command(KIT_RUNTIME_COMMAND) != KIT_RUNTIME_COMMAND_PATH:
            raise SpecError(
                "kit_runtime binding requires commands.kit_runtime_loader to be "
                f"{KIT_RUNTIME_COMMAND_PATH!r}"
            )
        source_binding_command = self.command(KIT_RUNTIME_SOURCE_BINDING_COMMAND)
        if source_binding_command not in ("", KIT_RUNTIME_SOURCE_BINDING_PATH):
            raise SpecError(
                "kit_runtime_source_binding must use the fixed project adapter "
                f"path {KIT_RUNTIME_SOURCE_BINDING_PATH!r}"
            )

    def procedure(self, key: str) -> str:
        return self.procedures.get(key, "").strip()

    def context_manifest(self, key: str) -> str:
        manifest = self.context_manifests.get(key, "").strip()
        if not manifest:
            raise SpecError(f"profile context manifest {key!r} is required")
        return manifest

    def work_kind(self, key: str) -> WorkKind:
        try:
            return self.work_kinds[key]
        except KeyError as error:
            raise SpecError(f"unsupported work kind {key!r}") from error

    def adapter(self, key: str) -> str:
        return self.adapters.get(key, "").strip()

    def resolve_project_path(self, configured_path: str, label: str) -> Path:
        relative = Path(configured_path)
        if relative.is_absolute():
            raise SpecError(f"{label} must be project-relative")

        lexical = self.project_root
        for part in relative.parts:
            if part in ("", "."):
                continue
            lexical /= part
            if lexical.is_symlink():
                raise SpecError(f"{label} must not contain symlinks")

        resolved = lexical.resolve()
        if not resolved.is_relative_to(self.project_root):
            raise SpecError(f"{label} escapes the project root")
        return resolved

    def role(self, key: str) -> str:
        role = self.roles.get(key, "").strip()
        if not role:
            raise SpecError(f"profile role {key!r} is required")
        return role

    def optional_role(self, key: str) -> str:
        return self.roles.get(key, "").strip()

    def workflow_name(
        self,
        workflow_kind: str,
        version: int | None = None,
        label: str = "",
    ) -> str:
        if workflow_kind == "smoke-lab":
            if version is not None:
                raise SpecError("smoke-lab workflow names are not versioned")
            normalized_label = " ".join(label.split())
            suffix = f" {normalized_label}" if normalized_label else ""
            return f"{self.workflow_prefix} Engineering Smoke Lab{suffix}"
        if label.strip():
            raise SpecError("labels are supported only for smoke-lab workflows")
        if version is None or version <= 0:
            raise SpecError("workflow version must be positive")
        display = {
            "delivery": "Engineering Delivery",
            "canary": "Engineering Canary",
        }.get(workflow_kind)
        if display is None:
            raise SpecError(f"unsupported workflow kind {workflow_kind!r}")
        return f"{self.workflow_prefix} {display} v{version}"


def require_table(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key)
    if not isinstance(value, dict):
        raise SpecError(f"{key} must be a TOML table")
    return value


def require_string(raw: dict[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SpecError(f"{key} must be a non-empty string")
    return value.strip()


def require_int(raw: dict[str, Any], key: str) -> int:
    value = raw.get(key)
    if not isinstance(value, int):
        raise SpecError(f"{key} must be an integer")
    return value


def require_string_list(raw: dict[str, Any], key: str) -> list[str]:
    value = raw.get(key)
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise SpecError(f"{key} must be a non-empty string array")
    return [item.strip() for item in value]


def string_table(raw: Any, label: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise SpecError(f"{label} must be a TOML table")
    result: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(value, str):
            raise SpecError(f"{label}.{key} must be a string")
        result[key] = value.strip()
    return result


def release_profile(raw: Any) -> ReleaseProfile:
    if not isinstance(raw, dict):
        raise SpecError("release must be a TOML table")
    missing_fields = RELEASE_FIELDS - set(raw)
    unknown_fields = set(raw) - RELEASE_FIELDS
    if missing_fields or unknown_fields:
        raise SpecError(
            "release must declare exactly "
            f"{sorted(RELEASE_FIELDS)}; missing={sorted(missing_fields)}, "
            f"unknown={sorted(unknown_fields)}"
        )
    return ReleaseProfile(
        topology_kind=require_string(raw, "topology_kind"),
        adoption_mode=require_string(raw, "adoption_mode"),
        spec_path=require_string(raw, "spec_path"),
        builder_path=optional_string(raw, "builder_path"),
        snapshot_path=require_string(raw, "snapshot_path"),
    )


def validate_release_adoption(release: ReleaseProfile) -> None:
    contract = LEGACY_RELEASE_TOPOLOGY_ALIASES.get(release.topology_kind, release.topology_kind)
    accepted_adoptions = RELEASE_SOURCE_CONTRACTS.get(contract)
    if accepted_adoptions is None:
        raise SpecError(f"unsupported release.topology_kind {release.topology_kind!r}")
    if release.adoption_mode not in accepted_adoptions:
        if len(accepted_adoptions) == 1:
            raise SpecError(
                f"release.topology_kind {release.topology_kind!r} "
                f"requires adoption_mode {accepted_adoptions[0]!r}"
            )
        raise SpecError(
            f"release.topology_kind {release.topology_kind!r} "
            f"requires adoption_mode one of {accepted_adoptions!r}"
        )
    if release.adoption_mode == "managed-in-place" and not release.builder_path:
        raise SpecError("release.builder_path is required for managed-in-place")
    if release.adoption_mode == "metadata-only" and release.builder_path:
        raise SpecError("release.builder_path must be empty for metadata-only")


def project_memory_profile(raw: Any) -> ProjectMemoryProfile:
    if not isinstance(raw, dict):
        raise SpecError("project_memory must be a TOML table")
    expected_fields = {"project_key", "project_uid", "mode"}
    missing_fields = expected_fields - set(raw)
    unknown_fields = set(raw) - (expected_fields | {"root"})
    if missing_fields or unknown_fields:
        raise SpecError(
            "project_memory must declare exactly "
            f"{sorted(expected_fields)} with optional root; missing={sorted(missing_fields)}, "
            f"unknown={sorted(unknown_fields)}"
        )
    root = strict_identifier(raw, "root") if "root" in raw else None
    if root is not None:
        validate_absolute_memory_root(root)
    project_key = strict_memory_key(raw, "project_key")
    project_uid = strict_memory_key(raw, "project_uid")
    mode = strict_identifier(raw, "mode")
    if mode != "r2":
        raise SpecError("project_memory.mode must be 'r2'")
    return ProjectMemoryProfile(
        root=root,
        project_key=project_key,
        project_uid=project_uid,
        mode=mode,
    )


def strict_identifier(raw: dict[str, Any], key: str) -> str:
    value = raw.get(key)
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or "\x00" in value
    ):
        raise SpecError(f"project_memory.{key} must be a non-empty exact string")
    return value


def strict_memory_key(raw: dict[str, Any], key: str) -> str:
    value = strict_identifier(raw, key)
    if (
        not PROJECT_MEMORY_KEY_PATTERN.fullmatch(value)
        or value in {".", ".."}
    ):
        raise SpecError(
            f"project_memory.{key} must be a traversal-free memory key"
        )
    return value


def validate_absolute_memory_root(value: str) -> None:
    if any(ord(character) < 32 for character in value):
        raise SpecError(
            "project_memory.root must be a normalized absolute path"
        )
    posix = PurePosixPath(value)
    if posix.is_absolute():
        if (
            posix.as_posix() != value
            or "\\" in value
            or any(part in {".", ".."} for part in posix.parts)
            or posix == PurePosixPath("/")
        ):
            raise SpecError(
                "project_memory.root must be a normalized absolute path"
            )
        return
    windows = PureWindowsPath(value)
    if windows.is_absolute():
        if (
            str(windows) != value
            or any(part in {".", ".."} for part in windows.parts)
            or windows == PureWindowsPath(windows.anchor)
        ):
            raise SpecError(
                "project_memory.root must be a normalized absolute path"
            )
        return
    raise SpecError("project_memory.root must be an absolute path")


def optional_string(raw: dict[str, Any], key: str) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        raise SpecError(f"{key} must be a string")
    return value.strip()


def validate_normalized_project_path(path: str, label: str) -> str:
    relative = PurePosixPath(path)
    if (
        not path
        or relative.is_absolute()
        or "\\" in path
        or relative.as_posix() != path
        or any(part in {"", ".", ".."} for part in relative.parts)
    ):
        raise SpecError(
            f"{label} must be a normalized project-relative path: {path!r}"
        )
    return relative.as_posix()


def bool_table(raw: Any, label: str) -> dict[str, bool]:
    if not isinstance(raw, dict):
        raise SpecError(f"{label} must be a TOML table")
    result: dict[str, bool] = {}
    for key, value in raw.items():
        if not isinstance(value, bool):
            raise SpecError(f"{label}.{key} must be a boolean")
        result[key] = value
    return result


def work_kind_table(raw: Any) -> dict[str, WorkKind]:
    if not isinstance(raw, dict):
        raise SpecError("work_kinds must be a TOML table")
    result: dict[str, WorkKind] = {}
    for key, value in raw.items():
        if not WORK_KIND_KEY_PATTERN.fullmatch(key):
            raise SpecError(
                f"work kind key {key!r} is not a stable model key"
            )
        if not isinstance(value, dict):
            raise SpecError(f"work_kinds.{key} must be a TOML table")
        unknown_fields = set(value) - {"description", "plan", "implement"}
        if unknown_fields:
            raise SpecError(
                f"work_kinds.{key} has unsupported fields "
                f"{sorted(unknown_fields)}"
            )
        result[key] = WorkKind(
            key=key,
            description=require_string(
                value,
                "description",
            ),
            plan=require_string(value, "plan"),
            implement=require_string(value, "implement"),
        )
    return result


def validate_project_role_prompts(project_root: Path) -> None:
    root = project_root.expanduser().resolve()
    for relative_directory in ROLE_PROMPT_DIRECTORIES:
        directory = root / relative_directory
        if not directory.is_dir():
            continue
        for prompt_path in sorted(directory.rglob("*.md")):
            try:
                lines = prompt_path.read_text().splitlines()
            except (OSError, UnicodeError) as error:
                raise SpecError(
                    f"cannot read role prompt {prompt_path}: {error}"
                ) from error
            if not lines or lines[0].strip() != "---":
                continue
            for line_number, line in enumerate(lines[1:], start=2):
                if line.strip() == "---":
                    break
                if ROLE_EXECUTION_FIELD_PATTERN.match(line):
                    relative_path = prompt_path.relative_to(root)
                    raise SpecError(
                        f"{relative_path}:{line_number}: role prompts must not "
                        "declare model or tools; configure execution policy in "
                        ".kent/config.toml or the global Kent config"
                    )
