"""Borrowed-device custody API; managed identity is verified by the lease client.

Import this module from a byte-qualified android-tools bundle. Call check() before
device boundaries and during waits. begin_remote_execution() persists one exclusive
uncertainty marker before dispatch; only positive caller-owned remote termination
verification authorizes confirm_remote_stopped(). Context/host exit never does.
The managed owner honors the marker at its release boundary. The marker is not
allocator quarantine. Legacy owners retain their existing release semantics.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import secrets
import json
import math
import os
from pathlib import Path
import pwd
import plistlib
import re
import selectors
import stat
import subprocess
import sys
import time
from typing import Any, Iterator, Mapping
import uuid


def _qualified_transport_host():
    host = os.uname()
    if (host.sysname, host.machine) != ("Darwin", "arm64"):
        return False
    with open("/System/Library/CoreServices/SystemVersion.plist", "rb") as stream:
        return plistlib.load(stream).get("ProductBuildVersion") == "26A434"


def private_transport_argv(argv, *, port: int):
    if type(port) is not int or not 1024 <= port <= 65535 or port == 5037:
        raise ValueError("invalid private transport")
    if not _qualified_transport_host():
        raise ValueError("unsupported private transport host")
    policy = ('(version 1)(allow default)(deny network*)(deny iokit-open)(deny mach-lookup)'
              f'(allow network-outbound (remote tcp4 "localhost:{port}"))')
    return ("/usr/bin/sandbox-exec", "-p", policy, *argv)

BUNDLE_PROTOCOL = 1
CUSTODY_API_VERSION = 1
CUSTODY_MARKER_PROTOCOL = 1
MARKER_LOCK_TIMEOUT_SECONDS = 10.0
LIMIT = 262144
MARKER = "command-stop-uncertain.json"
REASON_CODES = frozenset({
    "native_runner_drain_unconfirmed", "remote_stop_unconfirmed",
    "host_interrupted", "remote_execution_uncertain",
})
MARKER_REASONS = REASON_CODES | frozenset({"wait_timeout", "signal_error"})
PARENT_STATES = frozenset({"not_started", "pending", "confirmed", "unconfirmed"})
STATUS_PHASES = frozenset({"preparing", "acquiring", "active", "stopped", "failed", "finished"})


class Error(ValueError):
    """Categorical, nonsecret custody rejection."""


def private(path: Path, directory: bool = False) -> None:
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))):
        raise Error("private_binding_required")


def read_private(path: Path) -> dict[str, Any]:
    private(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077):
            raise Error("private_binding_required")
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise Error("binding_too_large")
    try:
        value = json.loads(data)
    except (ValueError, UnicodeError):
        raise Error("invalid_binding") from None
    if not isinstance(value, dict):
        raise Error("invalid_binding")
    return value


@dataclass(frozen=True)
class LeaseConfig:
    """Public, validated schema-1 resource-lease configuration."""

    executable: str
    pool: str
    runs_directory: str
    profiles: tuple[tuple[str, str], ...]

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> LeaseConfig:
        if (not isinstance(value, Mapping) or set(value) != {
                "schema", "executable", "pool", "runs_directory", "profiles",
        } or type(value["schema"]) is not int or value["schema"] != 1):
            raise Error("invalid_lease_configuration")
        for key in ("executable", "pool", "runs_directory"):
            if not isinstance(value[key], str) or not Path(value[key]).is_absolute():
                raise Error("invalid_lease_configuration")
        profiles = value["profiles"]
        if (not isinstance(profiles, dict) or not profiles
                or any(not isinstance(k, str) or not isinstance(v, str) or not k or not v
                       for k, v in profiles.items())):
            raise Error("invalid_lease_configuration")
        return cls(value["executable"], value["pool"], value["runs_directory"],
                   tuple(sorted(profiles.items())))

    def as_mapping(self) -> dict[str, Any]:
        return {"schema": 1, "executable": self.executable, "pool": self.pool,
                "runs_directory": self.runs_directory, "profiles": dict(self.profiles)}


def load_lease_config(path: Path) -> LeaseConfig:
    """Read the lease section of an owner-private android-tools JSON config."""
    return LeaseConfig.from_mapping(read_private(path).get("lease"))


def inspect_lease(command: list[str], *, timeout: float = 10.0,
                  env: dict[str, str] | None = None, cwd: str | None = None) -> dict[str, Any]:
    options = {"env": env, "stdin": subprocess.DEVNULL} if env is not None else {}
    if cwd is not None:
        options["cwd"] = cwd
    child = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options)
    output = {child.stdout: bytearray(), child.stderr: bytearray()}
    deadline = time.monotonic() + timeout
    try:
        with selectors.DefaultSelector() as selector:
            for stream in output:
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_READ)
            while selector.get_map() or child.poll() is None:
                if time.monotonic() >= deadline:
                    raise Error("lease_inspection_timeout")
                for key, _ in selector.select(0.1):
                    data = os.read(key.fd, 65536)
                    if not data:
                        selector.unregister(key.fileobj)
                    else:
                        output[key.fileobj].extend(data)
                        if sum(map(len, output.values())) > LIMIT:
                            raise Error("lease_inspection_output_limit")
        if child.wait() != 0:
            raise Error("lease_inspection_failed")
        try:
            value = json.loads(output[child.stdout])
        except (ValueError, UnicodeError):
            raise Error("lease_inspection_failed") from None
        if not isinstance(value, dict):
            raise Error("lease_inspection_failed")
        return value
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=1)
        for stream in output:
            stream.close()


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@contextmanager
def _run_lock(run: Path) -> Iterator[int]:
    """Serialize cooperative marker mutations without adding owner-run files."""
    private(run, directory=True)
    fd = os.open(run, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        deadline = time.monotonic() + MARKER_LOCK_TIMEOUT_SECONDS
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Error("marker_lock_timeout") from None
                time.sleep(min(0.05, remaining))
        info = run.lstat()
        if (info.st_dev, info.st_ino) != (os.fstat(fd).st_dev, os.fstat(fd).st_ino):
            raise Error("lease_binding_invalid")
        yield fd
    finally:
        os.close(fd)


def _marker_snapshot(path: Path) -> tuple[tuple[int, ...], bytes]:
    private(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        data = stream.read(LIMIT + 1)
        after = os.fstat(stream.fileno())
    if (len(data) > LIMIT or _identity(before) != _identity(after)
            or _identity(after) != _identity(path.lstat())):
        raise Error("uncertainty_marker_changed")
    return _identity(after), data


def _canonical_uuid(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return False
    return parsed.version == 4 and str(parsed) == value


def _owner_binding(run: Path, config: LeaseConfig | None = None) -> dict[str, Any]:
    private(run, directory=True)
    binding = read_private(run / "binding.json")
    lease_config = binding.get("config")
    profile = binding.get("profile")
    owner_binding = binding.get("binding")
    standalone = binding.get("standalone")
    try:
        parsed = LeaseConfig.from_mapping(lease_config)
    except (Error, TypeError):
        raise Error("lease_binding_invalid") from None
    required = {"schema", "config", "profile", "custody_marker_protocol",
                "capability", "owner", "binding"}
    schema = 1
    if "standalone" in binding:
        schema = 3
        required.add("standalone")
        expected = {
            "attempt", "project", "workspace", "checkout", "intent", "session",
            "caller_session",
        }
        if (not isinstance(standalone, dict) or set(standalone) != expected
                or not _canonical_uuid(standalone.get("attempt"))
                or standalone["attempt"] != run.name
                or not isinstance(standalone.get("project"), str)
                or not standalone["project"].startswith("project-")
                or not _canonical_uuid(standalone["project"][8:])
                or not isinstance(standalone.get("intent"), str)
                or not standalone["intent"]
                or any(not isinstance(standalone.get(key), str)
                       or not Path(standalone[key]).is_absolute()
                       or str(Path(standalone[key])) != standalone[key]
                       for key in ("workspace", "checkout"))
                or standalone["workspace"] == standalone["checkout"]
                or not _canonical_uuid(standalone.get("session"))
                or not _canonical_uuid(standalone.get("caller_session"))
                or standalone["session"] == standalone["caller_session"]
                or owner_binding is not None):
            raise Error("lease_binding_invalid")
    if "android_runtime" in binding:
        if standalone is None:
            schema = 2
        required.add("android_runtime")
        runtime = binding["android_runtime"]
        if ((owner_binding is None and standalone is None) or not isinstance(runtime, dict)
                or set(runtime) != {"checkout", "settings"}
                or not isinstance(runtime["checkout"], str)
                or not Path(runtime["checkout"]).is_absolute()
                or not isinstance(runtime["settings"], dict)):
            raise Error("lease_binding_invalid")
    if (set(binding) != required
            or type(binding.get("schema")) is not int or binding.get("schema") != schema
            or type(binding.get("custody_marker_protocol")) is not int
            or binding["custody_marker_protocol"] != CUSTODY_MARKER_PROTOCOL
            or not isinstance(profile, str)
            or dict(parsed.profiles).get(profile) != binding.get("capability")
            or not isinstance(binding.get("owner"), str) or not binding["owner"]
            or standalone is not None and (
                profile != standalone["intent"]
                or binding["owner"] != f"standalone:{run.name}"
                or "android_runtime" in binding
                and binding["android_runtime"]["checkout"] != standalone["checkout"]
            )
            or owner_binding is not None and (
                not isinstance(owner_binding, dict)
                or set(owner_binding) != {"project", "task", "session"}
                or any(not isinstance(owner_binding[key], str) or not owner_binding[key]
                       for key in ("project", "task", "session")))
            or run.parent != Path(parsed.runs_directory)
            or config is not None and parsed != config):
        raise Error("lease_binding_invalid")
    return binding


def _owner_status(run: Path) -> dict[str, Any]:
    status = read_private(run / "status.json")
    updated_at = status.get("updated_at")
    required = {"phase", "updated_at", "custody_marker_protocol",
                "parent_command_stop", "external_stop_unconfirmed",
                "command_stop", "run_directory", "lease", "error"}
    if (set(status) != required
            or status.get("phase") not in STATUS_PHASES
            or type(status.get("custody_marker_protocol")) is not int
            or status["custody_marker_protocol"] != CUSTODY_MARKER_PROTOCOL
            or status.get("parent_command_stop") not in PARENT_STATES
            or type(status.get("external_stop_unconfirmed")) is not bool
            or status.get("command_stop") not in {"not_started", "confirmed", "unconfirmed"}
            or status.get("run_directory") != str(run)
            or status.get("lease") is not None and not isinstance(status["lease"], dict)
            or status.get("error") is not None and not isinstance(status["error"], str)):
        raise Error("owner_stop_status_required")
    if (type(updated_at) not in (int, float) or not math.isfinite(updated_at)
            or updated_at < 0):
        raise Error("lease_binding_invalid")
    return status


def _marker_value(run: Path) -> tuple[tuple[int, ...], bytes, dict[str, Any]] | None:
    path = run / MARKER
    if not (path.exists() or path.is_symlink()):
        return None
    identity, data = _marker_snapshot(path)
    try:
        value = json.loads(data)
    except (ValueError, UnicodeError):
        raise Error("uncertainty_marker_changed") from None
    if (not isinstance(value, dict) or set(value) != {"schema", "reason", "operation"}
            or type(value.get("schema")) is not int or value["schema"] != 1
            or value.get("reason") not in MARKER_REASONS
            or not isinstance(value.get("operation"), str)
            or not re.fullmatch(r"[0-9a-f]{32}", value["operation"])):
        raise Error("uncertainty_marker_changed")
    return identity, data, value


def _aggregate(parent_stop: str, external: bool, marker_present: bool) -> str:
    if parent_stop in {"pending", "unconfirmed"} or external or marker_present:
        return "unconfirmed"
    return "not_started" if parent_stop == "not_started" else "confirmed"


def _write_owner_status(run: Path, directory_fd: int, *, external_uncertain=False) -> dict[str, Any]:
    status = _owner_status(run)
    marker = _marker_value(run)
    external = status["external_stop_unconfirmed"] or external_uncertain
    phase = status["phase"]
    error = status.get("error")
    if external_uncertain:
        phase = "failed"
        message = "external command outcome is uncertain"
        if error is None:
            error = message
        elif message not in error:
            error = f"{message}; {error}"
    command_stop = _aggregate(status["parent_command_stop"], external, marker is not None)
    if command_stop == "unconfirmed" and phase == "finished":
        phase = "failed"
        message = "external command outcome is uncertain"
        if error is None:
            error = message
        elif message not in error:
            error = f"{message}; {error}"
    value = {**status, "phase": phase,
             "external_stop_unconfirmed": external,
             "command_stop": command_stop, "error": error}
    data = (json.dumps(value, sort_keys=True, allow_nan=False) + "\n").encode()
    if len(data) > LIMIT:
        raise Error("owner_stop_status_too_large")
    path = run / "status.json"
    temporary = run / f".status.json-{uuid.uuid4().hex}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        os.fsync(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)
    return value


def _record_external_uncertainty(run: Path, reason_code: str,
                                 expected_marker: tuple[tuple[int, ...], bytes] | None = None) -> None:
    if not isinstance(reason_code, str) or reason_code not in REASON_CODES:
        raise Error("invalid_uncertainty_reason")
    with _run_lock(run) as directory_fd:
        _owner_binding(run)
        marker = _marker_value(run)
        if expected_marker is not None and (
                marker is None or marker[:2] != expected_marker):
            raise Error("uncertainty_marker_changed")
        _write_owner_status(run, directory_fd, external_uncertain=True)


def _create_marker(run: Path, directory_fd: int, reason: str) -> tuple[tuple[int, ...], bytes]:
    if not isinstance(reason, str) or reason not in REASON_CODES:
        raise Error("invalid_uncertainty_reason")
    payload = (json.dumps({"schema": 1, "reason": reason, "operation": uuid.uuid4().hex},
                          sort_keys=True) + "\n").encode()
    path = run / MARKER
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        raise Error("lease_binding_invalid") from None
    with os.fdopen(fd, "w+b") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
        stream.seek(0)
        if stream.read(LIMIT + 1) != payload:
            raise Error("uncertainty_marker_unconfirmed")
        created = _identity(os.fstat(stream.fileno()))
    os.fsync(directory_fd)
    snapshot = _marker_snapshot(path)
    if snapshot != (created, payload):
        raise Error("uncertainty_marker_changed")
    return snapshot


@contextmanager
def _controller_guard(run: Path) -> Iterator[None]:
    path = run / "controller-state.lock"
    private(path)
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        deadline = time.monotonic() + MARKER_LOCK_TIMEOUT_SECONDS
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Error("controller_admission_timeout") from None
                time.sleep(0.05)
        current = path.lstat()
        if ((info.st_dev, info.st_ino) != (current.st_dev, current.st_ino)
                or stat.S_ISLNK(current.st_mode)):
            raise Error("controller_admission_unavailable")
        yield
    finally:
        os.close(fd)


def _controller_is_live(run: Path) -> bool:
    path = run / "controller.lock"
    private(path)
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


@contextmanager
def _standalone_dispatch_admission(run: Path, binding: dict[str, Any],
                                   grant: str | None) -> Iterator[None]:
    standalone = binding.get("standalone")
    if (not isinstance(standalone, dict) or not isinstance(grant, str)
            or re.fullmatch(r"[A-Za-z0-9_-]{43}", grant) is None):
        raise Error("controller_admission_unavailable")
    with _controller_guard(run):
        controller = read_private(run / "controller.json")
        required = {
            "schema", "phase", "grant_sha256", "attempt", "project", "workspace",
            "checkout", "intent", "session", "stop_requested", "admission",
        }
        admission = controller.get("admission")
        digest = hashlib.sha256(grant.encode("ascii")).hexdigest()
        if (set(controller) != required or type(controller.get("schema")) is not int
                or controller["schema"] != 1 or controller.get("phase") != "claimed"
                or not isinstance(controller.get("grant_sha256"), str)
                or not secrets.compare_digest(controller["grant_sha256"], digest)
                or controller.get("attempt") != standalone.get("attempt")
                or controller.get("project") != standalone.get("project")
                or controller.get("workspace") != standalone.get("workspace")
                or controller.get("checkout") != standalone.get("checkout")
                or controller.get("intent") != standalone.get("intent")
                or controller.get("session") != standalone.get("session")
                or controller.get("stop_requested") is not False
                or admission is not None and (
                    not isinstance(admission, dict)
                    or set(admission) != {"operation", "nonce"}
                    or admission.get("operation") not in {"acquire", "renew"}
                    or not isinstance(admission.get("nonce"), str)
                    or re.fullmatch(r"[0-9a-f]{32}", admission["nonce"]) is None)
                or not _controller_is_live(run)):
            raise Error("controller_admission_unavailable")
        yield


class DeviceCustody:
    """A borrow of the existing owner, with no acquire/renew/release effects."""

    def __init__(self, lease_config: LeaseConfig | Mapping[str, Any], serial: str, *,
                 managed: tuple[Path, dict[str, Any], tuple[str, int]] | None = None,
                 standalone_grant: str | None = None):
        config = lease_config.as_mapping() if isinstance(lease_config, LeaseConfig) else lease_config
        self.config = LeaseConfig.from_mapping(config)
        if not isinstance(serial, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", serial):
            raise Error("device_serial_required")
        self.serial = serial
        self.run = managed[0] if managed is not None else Path(
            os.environ.get("RESOURCE_LEASE_RUN_DIRECTORY", ""))
        if not self.run.is_absolute():
            raise Error("owned_run_required")
        self._marker: tuple[tuple[int, ...], bytes] | None = None
        self._binding = managed[1] if managed is not None else None
        self._managed_identity = managed[2] if managed is not None else None
        self._standalone_grant = standalone_grant
        self._lease_identity: tuple[Any, ...] | None = None
        self._directory_identity: tuple[int, int] | None = None
        self._closed = False

    def __enter__(self) -> DeviceCustody:
        self.check()
        return self

    def __exit__(self, *exc: object) -> None:
        # Host/context exit is not evidence that remote execution stopped.
        self._closed = True

    def _local(self, *, allow_external_uncertainty: bool = False):
        if self._closed:
            raise Error("custody_closed")
        private(self.run, directory=True)
        info = self.run.lstat()
        directory_identity = (info.st_dev, info.st_ino)
        binding = _owner_binding(self.run, self.config)
        if (binding["schema"] in {2, 3}) != (self._managed_identity is not None):
            raise Error("managed_attempt_required")
        state = _owner_status(self.run)
        private(self.run / "receipt.json")
        updated_at = state.get("updated_at")
        if (type(updated_at) not in (int, float) or not math.isfinite(updated_at)
                or not 0 <= time.monotonic() - updated_at <= 30):
            raise Error("lease_binding_invalid")
        if (state.get("parent_command_stop") == "unconfirmed"
                or state.get("external_stop_unconfirmed") and not allow_external_uncertainty
                or state.get("parent_command_stop") == "pending"
                and state.get("phase") != "active"
                and not (allow_external_uncertainty
                         and state.get("external_stop_unconfirmed")
                         and state.get("phase") == "failed")):
            raise Error("parent_command_stop_unconfirmed")
        marker = _marker_value(self.run)
        if ((marker is None and self._marker is not None)
                or (marker is not None and (
                    self._marker is None or marker[:2] != self._marker))):
            raise Error("uncertainty_marker_changed" if self._marker else "lease_binding_invalid")
        if ((state.get("phase") != "active"
             and not (allow_external_uncertainty
                      and state.get("external_stop_unconfirmed")
                      and state.get("phase") == "failed"))
                or any((self.run / name).exists() or (self.run / name).is_symlink()
                       for name in ("finish.json", "stop-renewal.json"))
                or self._binding is not None and binding != self._binding
                or self._directory_identity is not None
                and directory_identity != self._directory_identity):
            raise Error("lease_binding_invalid")
        lock_path = self.run / "helper.lock"
        private(lock_path)
        fd = os.open(lock_path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise Error("lease_owner_not_running")
        finally:
            os.close(fd)
        return binding, state, marker, directory_identity

    def _inspect(self, binding):
        options = {}
        if self._managed_identity is not None:
            options = {"cwd": "/", "env": _allocator_environment(_account_home())}
        return inspect_lease([
            self.config.executable, "--root", self.config.pool, "inspect", "--owner",
            binding["owner"], "--lease", str(self.run / "receipt.json"),
        ], **options)

    def _verify_lease(self, current, binding, state, *, elapsed=0):
        prior = state.get("lease")
        if not isinstance(prior, dict):
            raise Error("lease_binding_invalid")
        endpoint = current.get("endpoint")
        remaining = current.get("expires_in")
        identity = tuple(current.get(key) for key in ("id", "generation", "slot"))
        if (current.get("state") != "active" or current.get("quarantined") is not False
                or current.get("service_available") is not True
                or current.get("owner") != binding["owner"]
                or current.get("capability") != binding["capability"]
                or not isinstance(endpoint, dict) or endpoint.get("adb_serial") != self.serial
                or type(remaining) not in (int, float) or not math.isfinite(remaining)
                or remaining <= elapsed
                or any(current.get(key) != prior.get(key) for key in ("id", "generation", "slot"))
                or any(current.get(key) is None for key in ("id", "generation", "slot"))
                or self._managed_identity is not None and identity[:2] != self._managed_identity
                or self._lease_identity is not None and identity != self._lease_identity):
            raise Error("lease_lost_or_foreign")
        return identity

    def _check(self, *, allow_external_uncertainty: bool = False) -> dict[str, Any]:
        binding, state, marker, directory_identity = self._local(
            allow_external_uncertainty=allow_external_uncertainty,
        )
        current = self._inspect(binding)
        identity = self._verify_lease(current, binding, state)
        latest_binding = _owner_binding(self.run, self.config)
        latest_state = _owner_status(self.run)
        if latest_binding != binding or latest_state != state:
            raise Error("lease_binding_invalid")
        latest_marker = _marker_value(self.run)
        if (latest_state.get("parent_command_stop") == "unconfirmed"
                or latest_state.get("external_stop_unconfirmed") and not allow_external_uncertainty
                or latest_state.get("parent_command_stop") == "pending"
                and latest_state.get("phase") != "active"
                and not (allow_external_uncertainty
                         and latest_state.get("external_stop_unconfirmed")
                         and latest_state.get("phase") == "failed")
                or latest_marker != marker
                or any((self.run / name).exists() or (self.run / name).is_symlink()
                       for name in ("finish.json", "stop-renewal.json"))):
            raise Error("parent_command_stop_unconfirmed")
        self._binding = binding
        self._lease_identity = identity
        self._directory_identity = directory_identity
        return current

    @contextmanager
    def _verified_managed(self, *, allow_external_uncertainty: bool = False):
        # The helper also needs this lock to publish its renewal heartbeat.
        # Pool I/O must not occupy it, and a newer heartbeat is not a new owner.
        with _run_lock(self.run):
            before = self._local(allow_external_uncertainty=allow_external_uncertainty)
        # Budget from process start: output can have been buffered before
        # inspect exited, even when its reply reports positive remaining TTL.
        inspection_started = time.monotonic()
        current = self._inspect(before[0])
        with _run_lock(self.run) as fd:
            binding, state, marker, directory = self._local(
                allow_external_uncertainty=allow_external_uncertainty,
            )
            if (binding, marker, directory) != (before[0], before[2], before[3]):
                raise Error("lease_binding_invalid")
            identity = self._verify_lease(
                current, binding, state, elapsed=time.monotonic() - inspection_started,
            )
            self._binding = binding
            self._lease_identity = identity
            self._directory_identity = directory
            yield fd, current

    def check(self) -> dict[str, Any]:
        if self._managed_identity is not None:
            with self._verified_managed() as (_, current):
                return current
        with _run_lock(self.run):
            return self._check()

    def _publish_marker(self, fd: int, reason: str) -> None:
        if self._marker is not None:
            raise Error("remote_execution_already_started")
        marker = self.run / MARKER
        if marker.exists() or marker.is_symlink():
            raise Error("uncertainty_marker_changed")
        self._marker = _create_marker(self.run, fd, reason)
        _write_owner_status(self.run, fd)

    def _begin_remote_execution(self, reason: str) -> None:
        if self._managed_identity is not None:
            with self._verified_managed() as (fd, _):
                if self._binding is not None and self._binding["schema"] == 3:
                    with _standalone_dispatch_admission(
                            self.run, self._binding, self._standalone_grant):
                        self._publish_marker(fd, reason)
                else:
                    self._publish_marker(fd, reason)
            self.check()
            return
        with _run_lock(self.run) as fd:
            self._check()
            self._publish_marker(fd, reason)
            self._check()

    def begin_remote_execution(self) -> None:
        """Durably publish the uncertainty marker before caller dispatch."""
        self._begin_remote_execution("remote_stop_unconfirmed")

    def confirm_remote_stopped(self) -> None:
        """Remove only this live context's unchanged marker after positive proof."""
        if self._managed_identity is not None:
            with self._verified_managed(allow_external_uncertainty=True) as (fd, _):
                self._clear_marker(fd)
            return
        with _run_lock(self.run) as fd:
            if self._closed:
                raise Error("custody_closed")
            if self._marker is None:
                raise Error("remote_execution_not_started")
            self._check(allow_external_uncertainty=True)
            self._clear_marker(fd)

    def _clear_marker(self, fd: int) -> None:
        if self._marker is None:
            raise Error("remote_execution_not_started")
        if _marker_snapshot(self.run / MARKER) != self._marker:
            raise Error("uncertainty_marker_changed")
        (self.run / MARKER).unlink()
        os.fsync(fd)
        self._marker = None
        _write_owner_status(self.run, fd)

    def handoff_uncertain(self, reason_code: str) -> None:
        """Persist a sticky negative independently of owner lease liveness."""
        if not isinstance(reason_code, str) or reason_code not in REASON_CODES:
            raise Error("invalid_uncertainty_reason")
        _record_external_uncertainty(self.run, reason_code, self._marker)


def borrow_device(lease_config: LeaseConfig | Mapping[str, Any], serial: str) -> DeviceCustody:
    return DeviceCustody(lease_config, serial)


def _trusted_managed_path(path: Path, *, executable=False):
    if path.resolve(strict=True) != path:
        raise Error("unsafe_managed_path")
    for component in (path, *path.parents):
        info = component.lstat()
        predicate = stat.S_ISREG if executable and component == path else stat.S_ISDIR
        if (info.st_uid not in {0, os.getuid()} or info.st_mode & 0o022
                or not predicate(info.st_mode)):
            raise Error("unsafe_managed_path")
    if executable and not os.access(path, os.X_OK):
        raise Error("unsafe_managed_path")


def clean_provider_argv(executable):
    """Use the already selected facade interpreter for the reviewed stdlib zipapp."""
    executable = Path(executable)
    with executable.open("rb") as source:
        if (source.readline(512) != b"#!/usr/bin/env python3\n"
                or source.read(4) != b"PK\x03\x04" or sys.version_info < (3, 11)):
            raise Error("clean_provider_interpreter_unqualified")
    python = Path(sys.executable).resolve(strict=True)
    return [str(python), "-I", "-S", "-B", str(executable)]


def _clean_command_view(executable, receipt, sdk, inherited):
    """Return only the pinned private transport after owned-command readback."""
    private(receipt)
    proof = inherited.get("RESOURCE_LEASE_ANDROID_COMMAND", "")
    if (not receipt.is_absolute() or receipt.resolve(strict=True) != receipt
            or inherited.get("RESOURCE_LEASE_ANDROID_RECEIPT") != str(receipt)
            or not re.fullmatch("[0-9a-f]{64}", proof)):
        raise Error("clean_command_mismatch")
    view = inspect_lease(
        [*clean_provider_argv(executable), "android", "inspect", "--owned-command", "--lease", str(receipt)],
        env={**_allocator_environment(_account_home()), "RESOURCE_LEASE_ANDROID_COMMAND": proof},
        cwd="/",
    )
    endpoint = view.get("endpoint")
    if not isinstance(endpoint, dict):
        raise Error("clean_command_mismatch")
    serial = endpoint.get("adb_serial")
    socket = endpoint.get("adb_server_socket")
    identity = (view.get("id"), view.get("generation"), serial)
    port = re.fullmatch(r"tcp:127\.0\.0\.1:([1-9][0-9]{0,4})", str(socket))
    if (view.get("state") != "active" or view.get("cleanup_pending") is not False
            or type(identity[1]) is not int or identity[1] <= 0
            or not re.fullmatch("[0-9a-f]{32}", str(identity[0]))
            or not re.fullmatch(r"emulator-[0-9]+", str(serial))
            or not port or not 1024 <= int(port[1]) <= 65535 or port[1] == "5037"
            or inherited.get("ANDROID_SERIAL") != serial
            or inherited.get("ANDROID_ADB_SERVER_PORT") != port[1]
            or inherited.get("ADB_SERVER_SOCKET") != socket
            or any(inherited.get(k) != str(sdk) for k in ("ANDROID_HOME", "ANDROID_SDK_ROOT"))
            or os.pathsep in str(sdk)):
        raise Error("clean_command_mismatch")
    return identity, {"PATH": str(sdk / "platform-tools") + ":/usr/bin:/bin",
            "ANDROID_SERIAL": serial, "ANDROID_HOME": str(sdk), "ANDROID_SDK_ROOT": str(sdk),
            "ADB_SERVER_SOCKET": socket, "ANDROID_ADB_SERVER_PORT": port[1],
            "ADB_USB": "0", "ADB_EMU": "0", "ADB_MDNS": "0", "ADB_REJECT_KILL_SERVER": "1"}


def inspect_clean_command(executable, receipt, expected, sdk, inherited):
    identity, env = _clean_command_view(executable, receipt, sdk, inherited)
    if identity != expected:
        raise Error("clean_command_mismatch")
    return env


NATIVE_DIRECT_FIELDS = (
    "APPSOME_DIRECT_SESSION", "APPSOME_DIRECT_STEP", "APPSOME_DIRECT_OPERATION",
)


def standalone_receipt(receipt, home):
    root = home / ".local/state/resource-lease/standalone-receipts"
    if receipt.parent != root:
        return False
    if root.resolve(strict=True) != root or receipt.resolve(strict=True) != receipt:
        raise Error("clean_command_mismatch")
    private(root, directory=True)
    private(receipt)
    if receipt.lstat().st_nlink != 1:
        raise Error("clean_command_mismatch")
    return True


class CleanCommand:
    """One foreground invocation under the provider's already-claimed command."""

    def __init__(self, config, serial, inherited):
        self.executable = Path(config["resource_lease"]["executable"])
        self.sdk = Path(config["android_sdk"]["root"])
        self.receipt = Path(inherited["RESOURCE_LEASE_ANDROID_RECEIPT"])
        self.inherited = dict(inherited)
        token = inherited["RESOURCE_LEASE_ANDROID_UNSAFE_FD"]
        if not re.fullmatch("[1-9][0-9]{0,8}", token):
            raise Error("invalid_clean_scope")
        self.fd = int(token)
        if self.fd <= 2 or not stat.S_ISFIFO(os.fstat(self.fd).st_mode):
            raise Error("invalid_clean_scope")
        self.identity, self.environment = self._observe()
        if self.identity[0] != read_private(self.receipt).get("id") or self.identity[2] != serial:
            raise Error("clean_command_mismatch")
        self.state = "ready"

    def _observe(self):
        return _clean_command_view(self.executable, self.receipt, self.sdk, self.inherited)

    def check(self):
        try:
            if self.state == "lost" or self._observe() != (self.identity, self.environment):
                raise Error("clean_command_mismatch")
        except BaseException:
            self.state = "lost"
            raise
        return dict(zip(("id", "generation", "device_serial"), self.identity))

    def begin_remote_execution(self):
        self.check()
        if self.state != "ready" or os.write(self.fd, b"B") != 1:
            raise Error("invalid_clean_scope")
        self.state = "open"

    def confirm_remote_stopped(self):
        self.check()
        if self.state != "open" or os.write(self.fd, b"C") != 1:
            raise Error("invalid_clean_scope")
        self.state = "closed"

    def handoff_uncertain(self, reason_code):
        # An incomplete B already fences this lease; do not append further bytes.
        self.state = "lost"


def _managed_client(launcher: Path, home: Path) -> Path:
    installation = home / ".kent/tools/android"
    client = installation / "resource-lease-client"
    if (launcher != installation / "android-tools"
            or any(os.path.lexists(parent / ".git") for parent in client.parents)):
        raise Error("managed_installation_required")
    _trusted_managed_path(launcher, executable=True)
    _trusted_managed_path(client, executable=True)
    return client


def _account_home() -> Path:
    return Path(pwd.getpwuid(os.getuid()).pw_dir).resolve(strict=True)


def _allocator_environment(home: Path) -> dict[str, str]:
    return {"HOME": str(home), "PATH": "/usr/bin:/bin"}


def _device_environment(home: Path, sdk: Path) -> dict[str, str]:
    adb = sdk / "platform-tools/adb"
    if os.pathsep in str(adb.parent):
        raise Error("invalid_managed_sdk_path")
    _trusted_managed_path(adb, executable=True)
    if any(os.path.lexists(parent / ".git") for parent in adb.parents):
        raise Error("managed_sdk_in_checkout")
    return {
        **_allocator_environment(home),
        "PATH": f"{adb.parent}:/usr/bin:/bin",
        "ANDROID_HOME": str(sdk),
        "ANDROID_SDK_ROOT": str(sdk),
        "ADB_SERVER_SOCKET": "tcp:127.0.0.1:5037",
    }


def _split_attempt_ref(reference: str) -> tuple[str, str | None]:
    try:
        bare = uuid.UUID(reference)
    except (ValueError, TypeError, AttributeError):
        bare = None
    if bare is not None and bare.version == 4 and str(bare) == reference:
        return reference, None
    match = re.fullmatch(r"([0-9a-f-]{36})\.([A-Za-z0-9_-]{43})", reference)
    if match is None:
        raise Error("invalid_managed_identity")
    attempt, grant = match.groups()
    if str(uuid.UUID(attempt)) != attempt or uuid.UUID(attempt).version != 4:
        raise Error("invalid_managed_identity")
    return attempt, grant


def managed_device(attempt_ref: str, launcher: Path) -> tuple[dict[str, Any], DeviceCustody, dict[str, str]]:
    attempt, grant = _split_attempt_ref(attempt_ref)
    session = os.environ.get("KENT_SESSION_ID", "")
    for selector in (attempt, session):
        try:
            value = uuid.UUID(selector)
        except ValueError:
            raise Error("invalid_managed_identity") from None
        if value.version != 4 or str(value) != selector:
            raise Error("invalid_managed_identity")
    home = _account_home()
    client = _managed_client(launcher, home)
    root = home / ".config/kent/android-tools/managed-runs"
    _trusted_managed_path(root)
    private(root, directory=True)
    if read_private(root / ".managed-only") != {"schema": 1}:
        raise Error("invalid_managed_run_root")
    status = inspect_lease(
        [sys.executable, "-I", "-B", str(client), "status", "--attempt", attempt_ref],
        timeout=30.0, env={**_allocator_environment(home), "KENT_SESSION_ID": session},
    )
    lease, endpoint = status.get("lease"), status.get("endpoint")
    if (set(status) != {"attempt", "phase", "lease", "endpoint"}
            or status["attempt"] != attempt or status["phase"] != "active"
            or not isinstance(lease, dict) or set(lease) != {"id", "generation", "state", "owner"}
            or lease["state"] != "active" or not isinstance(lease["id"], str)
            or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", lease["id"])
            or type(lease["generation"]) is not int or lease["generation"] < 1
            or not isinstance(endpoint, dict) or set(endpoint) != {"adb_serial"}):
        raise Error("invalid_managed_lease_observation")
    run = root / attempt
    binding = _owner_binding(run)
    if (binding["schema"] not in {2, 3} or binding["owner"] != lease["owner"]
            or binding["schema"] == 3 and grant is None
            or binding["schema"] == 2 and grant is not None
            or (binding["schema"] == 3
                and binding["standalone"]["session"] != session)
            or (binding["schema"] == 2
                and binding["binding"]["session"] != session)):
        raise Error("managed_android_binding_unavailable")
    runtime = binding["android_runtime"]
    checkout = Path(runtime["checkout"]).resolve(strict=True)
    if (str(checkout) != runtime["checkout"]
            or binding["schema"] == 3 and Path.cwd().resolve() != checkout
            or binding["schema"] == 2 and not Path.cwd().is_relative_to(checkout)):
        raise Error("managed_android_checkout_mismatch")
    settings = dict(runtime["settings"])
    _trusted_managed_path(Path(settings["providers"]["mobile-native"]["executable"]),
                          executable=True)
    records = Path(settings["records_directory"])
    _trusted_managed_path(records)
    private(records, directory=True)
    sdk_root = settings.pop("android_sdk_root", None)
    if not isinstance(sdk_root, str) or not Path(sdk_root).is_absolute():
        raise Error("managed_sdk_unavailable")
    environment = _device_environment(home, Path(sdk_root))
    config = {**settings, "source_root": str(checkout), "lease": binding["config"]}
    custody = DeviceCustody(binding["config"], endpoint["adb_serial"],
                            managed=(run, binding, (lease["id"], lease["generation"])),
                            standalone_grant=grant)
    return config, custody, environment


def handoff_uncertain(reason_code: str) -> None:
    """Persist an external negative without requiring a live lease or helper."""
    if not isinstance(reason_code, str) or reason_code not in REASON_CODES:
        raise Error("invalid_uncertainty_reason")
    run = Path(os.environ.get("RESOURCE_LEASE_RUN_DIRECTORY", ""))
    if not run.is_absolute():
        raise Error("owned_run_required")
    _record_external_uncertainty(run, reason_code)
