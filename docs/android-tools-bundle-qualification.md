# Clean Android lease qualification

## Release selection

The [latest stable Android tools release](https://github.com/OsomePteLtd/android-tools/releases/latest)
is resolved during an explicit, separately qualified producer install or update.
Record the selected release, asset and digest and keep that receipt for rollback.
Kit has no Android tools release version setting. Adapter sync and command
dispatch use local paths without resolving releases.

Enroll the stable `android_tools` adapter key with a project-owned executable
delegate. Keep the key in the required adapter list and path mapping, and omit it
from `kit_managed_adapters`. The project owns selection and activation of the
matched runtime, including any retained native routes.

## Clean native transport boundary

The clean facade wraps the selector dump, Mobile version check and literal action
with the same custody transport builder. On the scoped arm64 host build 26A434,
only the verified private IPv4 ADB endpoint is allowed. After the original leader exits,
group settlement is observation-only. A failed claim check, uncertain drain or
failed child is not a closed scope. Source tests do not qualify production
descendants or enable the clean lane.

`bundle qualify-clean-lease` verifies the selected installation and its
transport prerequisites without a provider invocation or device command.
It fails closed on a missing or mismatched owner. It does not check the
current native Task/Step or establish that the production process chain
has been qualified. Settings owns those checks and its independently
selected native policy, including whether a fresh effect is allowed.
Legacy `bundle qualify` does not qualify clean Android execution.

The selected `--config` is the private `android-tools-clean.json` sibling
of the canonical clean installation's launcher. It uses `schema: android-tools-clean-lease-v1`,
`source_root`, `records_directory`, `timeout_seconds`, `output_limit_bytes`,
`retention` (`max_bytes`, `max_age_seconds`), `mobile_native` (`executable`,
`version`, `sha256`), `resource_lease` (`executable`, `sha256`, `config`,
`config_sha256`), and `android_sdk` (`root`, `adb_sha256`). Unknown keys fail.
Byte verification uses canonical files; the SDK digest covers `platform-tools/adb`
and the provider pin covers the exact complete reviewed zipapp.
No legacy lease/profile, delegation token or ADB endpoint belongs in this file.
The clean records directory is fixed to
`~/.local/state/appsome-android-task-evidence`, using the operating-system
account home rather than an environment override. It must remain distinct
from the legacy `~/.local/state/android-tools` tree. Path validation does not
create directories; the normal evidence store owns its existing safe creation
after the parent directory is provisioned.

The frozen provider zipapp uses `#!/usr/bin/env python3`. For clean owned
inspection only, the facade uses its own canonical Python (3.11 or newer)
with `-I -S -B` and the exact archive, independent of `PATH`. Host
qualification must pin the absolute facade interpreter and its installed
runtime, and launch the facade with that interpreter; upgrading or moving
it requires requalification. The Settings supervisor must select that same
interpreter for its own zipapp calls. Do not add Homebrew or a venv to the
inspection PATH. This clean caller requires the qualified zipapp and rejects
wheel console scripts. The existing legacy provider behavior is unchanged.

Set `KIT_TEST_MCP_DEVICES_BINARY` to the local pinned Darwin binary to run
the optional fake-SDK checks in the producer's `tests/test_android_tools.py`.
The process-group
check demonstrates inheritance for the observed key operation with a
synthetic nested child. Group absence alone does not prove that a process
which starts a different session has exited, or that a guest-side command
drained after transport failure. Qualify the exact real chain separately.
Settings calls `--config CONFIG device ACTION --arguments JSON` with an
explicit `device_serial`, under its original `android exec`. A qualifying
adapter rechecks `inspect --owned-command` and the original receipt ID,
generation, serial and private socket before dispatch and closure. It
writes `B` before the first native process, and `C` only after runner
settlement and fresh ownership readback. Unknown drain, loss or exception
leaves the scope incomplete.

The public direct Smoke command remains `android-tools --config CONFIG
device ACTION --arguments JSON`. With no provider claim fields the qualified
clean launcher must authenticate a private adjacent `android-tools-clean-direct.json`
(`schema=android-tools-clean-direct-v1`, normalized config `fingerprint`,
and `config`, `controller`, `python` each containing `path` and `sha256`).
The installation owner provisions the descriptor under the operating
system account's canonical private clean installation. The launcher
does not select it from argv, environment or config. It replaces its
process with the pinned Python and Settings controller, passing the
original JSON argument unchanged without a shell. Any provider claim
field selects borrowed mode only; an incomplete claim is refused.

Settings reads the same descriptor and verifies the launcher and its
siblings. After independently pinning the launcher bytes, Settings calls
its read-only `qualify_clean_pair(config_path, expected_controller=…)`
with the exact running Settings script as `expected_controller`. The
helper returns `owner`, `configuration` and `bundle`; the latter is the
usual launcher/sibling qualification, including `installation_id`.
Settings compares the returned pins with its distinct selected policy
and owns the current Step, candidate, scenario, original receipt and
one-intent checks. A provider-owned command is not native Task authority,
and this owner-private setup is not a defense against arbitrary same-UID
interference.

Clean actions are limited to input, key, swipe, tap and exact visible/gone
predicates. Known-safe labels must come from the reviewed scenario. Full
tree, capture, fuzzy selectors and generic launch are unavailable. Scoped
observations read only the original Stage package and single window from
the stock guest XML on the fixed non-PTY pipe;
no sdcard/temp file, `ui-dump`, screenshot or log read is a fallback.
An unexpected diagnostic, bad frame, timeout or unconfirmed guest chain
does not settle the scope. Only match count/visibility and, where explicitly
distinguishable for a unique resource-ID field, focus and coarse field state
leave the parser. These do not prove the account or authentication. Selector
tap rechecks the owned endpoint before its single coordinate action.
Normal guest Android logging may contain stock UI text; do not collect it.
The actual admitted guest images, the native caller, scope drain and actual
R2 export remain separate activation gates.

The device reply contains `invocation_id`, not `attempt_id` or a manifest
path. Clean evidence export is owned by the Settings `smoke-export --task
TASK --invocation UUID` path. It passes the exact local manifest digest,
ordinary workflow binding, and—only for retained repair—the journal-attested
attachment digest to the pinned launcher's internal `clean_evidence_export`
entry. The public clean `android-tools ... evidence export` command is disabled
before it opens a record. A clean export does not use ADB, a receipt or `exec`,
and does not establish that an interrupted operation passed.

# Android tools bundle qualification

`android-tools bundle qualify` is a bounded, read-only description of the
installed launcher and the coherent sibling bundle it loaded. It requires no
configuration, device, lease, Task, or provider. It creates no invocation
record and writes no local evidence.

The invocation accepts no options or operands:

```sh
android-tools bundle qualify
```

Success writes exactly one JSON object:

```json
{
  "schema": "android-tools-bundle-qualification-v1",
  "installation_id": "<sha256>",
  "contracts": {
    "custody_api": 1,
    "custody_marker": 1,
    "device_launch": 1,
    "native_result": 1,
    "run_manifest": "android-tools-run-v1"
  },
  "custody": {
    "path": "/absolute/path/android_tools_custody.py",
    "size_bytes": 23503,
    "sha256": "<sha256>"
  }
}
```

`size_bytes` is the actual qualified file size, not a fixed compatibility
value. The object has no arbitrary capability registry, provider inventory,
configuration, or invocation-specific data. Unsupported options and operations
fail with a bounded categorical error and a nonzero exit status; they never
emit a success descriptor.

The existing loader reads each bounded sibling as an owned, regular,
non-symlink file, rejects group/world-writable bytes, and checks descriptor and
path identity plus size, mode, modification time, and change time around the
read. It verifies the existing exact bundle hashes and protocol/API contracts,
then executes those same verified in-memory bytes. Qualification returns
custody metadata from that loader read and additionally requires custody API
1 and marker protocol 1.

`installation_id` is SHA-256 over UTF-8 canonical JSON with sorted keys and
compact separators:

```json
{
  "launcher_sha256": "<actual launcher sha256>",
  "bundle_sha256s": {
    "android_tools_custody.py": "<verified sha256>",
    "android_tools_evidence.py": "<verified sha256>",
    "android_tools_native.py": "<verified sha256>"
  }
}
```

This identifier describes the bytes read for this invocation. It is not a
signature, self-authentication, trust root, semantic version, or accepted-set
check. Consumers must validate the canonical trusted entrypoint, fixed
contracts, and actual dependencies they use. The facade's existing bundle
integrity checks remain in force for every operation.

The fixed contracts mean:

- `custody_api` 1 and `custody_marker` 1 preserve the documented public custody
  operations and uncertainty marker protocol.
- `device_launch` 1 preserves launch transport/effect separation and
  owner-intent assurance; it does not independently attest the launched
  package.
- `native_result` 1 preserves transport/effect and unknown-outcome semantics.
- `run_manifest` identifies the existing `android-tools-run-v1` manifest.

Changes to these meanings require a new reviewed contract version. Compatible
changes to unrelated facade, native, evidence, or provider implementation
bytes do not change these fixed contracts. The owner remains responsible for
maintaining the published meanings and regression tests.

## Workflow evidence export

The generic workflow evidence interface accepts the ordinary-R2 binding
fields plus a `native_task_id` supplied in the existing private
`--binding-file`. The
launcher passes that object unchanged to the evidence module. Binding
production remains the caller's responsibility: use the native Task ID from
the current Kent-assigned Workflow metadata; do not infer it from an R2 task
key or UID, or from an injected environment variable. The installed ordinary
R2 helper validates the inherited Session against this locator on every
resolve, attachment read, and attachment write. An absent or mismatched
locator blocks export.

Workflow exports use only the exact private helper
`~/.kent/ordinary-r2/bin/kent-project-memory`; arbitrary aliases, symlinks,
and same-named helpers are rejected. The native Task ID is included in the
private local binding digest, but not in the exported evidence envelope or R2
Task identity.

Legacy/unmarked workflow exports retain their existing write and recovery
behavior. The generic exporter rejects a marked clean record before an R2
write, including when a legacy configuration points at the clean records tree.
Only the launcher's fixed internal clean export entry accepts clean records:
they carry `context.custody = "task-clean-lease-v1"` in both the started and
finished records, contain no artifacts, and must match the exact locked
manifest digest.

A first clean export appends its durable intent to the existing per-run export
journal before its single attachment write. It reports success only after
exact attachment readback. After any durable intent, retry and retained repair
are read-only: missing or ambiguous readback never authorizes another write.
Retained repair additionally requires the exact attachment digest already
attested in that original journal. Clean responses contain only the invocation,
manifest and verified attachment digests. Export and recovery never repeat an
Android/device action.

Updating the launcher and any sibling changes the bundle's
`installation_id` and qualification output. Appsome consumers that retain
immutable `qualification_raw` therefore need a separately authorized,
owner-led installation or rollback procedure: first settle every active or
prepared context that may depend on the outgoing qualification; switch the
launcher and its siblings as a bundle; and, for rollback, restore the
captured old bundle and verify the exact old qualification bytes. Historical
qualification records remain immutable. Source changes and source approval
alone do not authorize installation, activation, or a Kent restart.
