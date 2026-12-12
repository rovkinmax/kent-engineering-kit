from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import test_project_memory as fixtures


KIT = Path(__file__).resolve().parents[1]
CLI = KIT / "scripts/kent-memory"
NATIVE_UUID = "594b5179-2800-43f2-a538-1b103689c4b1"
FOREIGN_UUID = "12623877-6a8d-47f9-8361-03943ac54f14"
HISTORICAL_ID = f"project-{NATIVE_UUID}"
TASK_ID = "task-native"
SHORT_ID = "OSM-130"
WORKSPACE_ID = "workspace-test"

# Keep the native control-plane trust seam at the OS boundary: use the actual
# qualification/recheck and subprocess runner, substitute fixture listener and
# process observations, and run only the disposable Kent executable.
MOCK_LOCAL_SERVICE = """
import os, runpy, sys
from pathlib import Path
from unittest.mock import patch

script = Path(sys.argv.pop(1))
sys.path.insert(0, str(script.parents[1]))
from workflowkit import operations

def status(kent, _workspace, environment):
    return {
        "endpoint": "http://127.0.0.1:30001",
        "health_status": "ok", "health_pid": 123,
        "command": [str(kent), "serve", "--persistence-root", environment["KENT_PERSISTENCE_ROOT"]],
    }

with patch.object(operations, "_native_comments_status", status), \\
        patch.object(operations, "_native_process_evidence", return_value={"pid": 123}), \\
        patch.object(operations, "_native_listener_evidence", return_value={"pid": 123}):
    runpy.run_path(str(script), run_name="__main__")
"""


class KentMemoryTests(unittest.TestCase):
    def prepare(self, *, external=False, legacy=False, adopted=True, foreign=False):
        f = self.f = fixtures.ProjectMemoryTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.adapter_fixture(seed_standalone=False, legacy_task_ids=("task-native",) if legacy else ())
        f.native_task.update(current_nodes=[], current_scripts=[], live_sessions=[],
                             worktree_path=str(f.project / "nonexistent-former-worktree"))
        f.native_task["summary"]["state"] = "interrupted"
        f._write_adapter_fake_kent()
        database = f.kent_home / "db/main.sqlite3"
        database.parent.mkdir()
        database.touch(mode=0o600)
        if adopted:
            f.store.initialize_task("OSM-130", "task-native-uid", [{
                "namespace": "kent", "project_id": "project-test",
                "task_id": "task-foreign" if foreign else "task-native",
            }])
        self.env = {"HOME": str(f.home), "PATH": str(f.bin) + os.pathsep + os.environ["PATH"]}
        if external:
            result = subprocess.run(
                [sys.executable, str(KIT / "scripts/install-ordinary-r2"), "--apply"],
                env=self.env, capture_output=True, check=True,
            )
            self.sidecar = Path(json.loads(result.stdout)["destination"])
            external_settings = f.home / "external-settings"
            profile = external_settings / ".kent/workflow-profile.toml"
            profile.parent.mkdir(parents=True)
            primary = f.project / ".kent/workflow-profile.toml"
            primary.rename(profile)
            self.enrollment = self.sidecar / "enrollments/project-test.json"
            self.enrollment.write_text(json.dumps({
                "schema": "ordinary-r2-enrollment-v1", "project_id": "project-test",
                "primary_workspace_id": "workspace-test", "primary_root": str(f.project),
                "settings_root": str(external_settings),
                "v2_binding_sha256": hashlib.sha256(f.installation_binding_path.read_bytes()).hexdigest(),
            }))
            self.enrollment.chmod(0o600)
        self.native_cli()
        return f.store

    def native_cli(self, *, version=b"2.14.0\n", version_exit=0, version_timeout=False):
        """Place a disposable version handler in front of the existing fixture CLI."""
        f = self.f
        f._write_adapter_fake_kent()
        kent = f.bin / "kent"
        shebang, body = kent.read_text().split("\n", 1)
        modern = ""
        trace = ""
        if hasattr(self, "inventory"):
            inventory = Path(f.temp.name) / "project-inventory.json"
            inventory.write_bytes(self.inventory)
            trace = f"""\
with open({str(f.native_command_log)!r}, 'a', encoding='utf-8') as output:
    output.write(json.dumps(args) + '\\n')
"""
            lookup = self.project_lookup
            foreign = {
                **f.native_task, "summary": {
                    **f.native_task["summary"], "project_id": FOREIGN_UUID, "id": "task-foreign",
                },
            }
            modern = f"""
if args[:2] == ['project', 'list']:
    if args != ['project', 'list', '--json']:
        sys.exit(97)
    from pathlib import Path
    sys.stdout.buffer.write(Path({str(inventory)!r}).read_bytes())
    sys.exit(0)
if args[:2] == ['project', 'workspaces']:
    if args[2:5] != ['--project', {NATIVE_UUID!r}, '--offset'] or args[6:] != ['--limit', '100', '--json']:
        sys.exit(97)
    sys.stdout.buffer.write({self.workspace_pages!r}[int(args[5])])
    sys.exit(0)
if args[:2] == ['project', {str(f.project)!r}]:
    if args[2:] not in (['--json'], ['--project', {NATIVE_UUID!r}, '--json']):
        sys.exit(97)
    sys.stdout.buffer.write({lookup!r} if args[2:] == ['--json'] else {self.primary_lookup!r})
    sys.exit(0)
if len(args) == 6 and args[:2] == ['task', 'show']:
    if args[3:] != ['--project', {NATIVE_UUID!r}, '--json']:
        sys.exit(97)
    if args[2] not in ({TASK_ID!r}, {SHORT_ID!r}, 'task-foreign'):
        sys.exit(1)
    if {self.mutate_on_task!r}:
        from pathlib import Path
        destination = Path({self.mutate_on_task!r})
        destination.write_bytes(b'{{}}')
        destination.chmod(0o600)
    print(json.dumps({foreign!r} if args[2] == 'task-foreign' else {f.native_task!r}))
    sys.exit(0)
"""
        kent.write_text(shebang + f"""
import json, sys
args = sys.argv[1:]
if args == ['--version']:
    with open({str(f.native_command_log)!r}, 'a', encoding='utf-8') as output:
        output.write(json.dumps(args) + '\\n')
    sys.stdout.buffer.write({version!r})
    sys.stdout.buffer.flush()
    if {version_timeout!r}:
        import time
        time.sleep(10)
    sys.exit({version_exit!r})
{trace}
{modern}
""" + body)

    def prepare_modern(self, *, external=False, historical=False, adopted=True, legacy=False):
        store = self.prepare(external=external, adopted=False, legacy=legacy)
        f = self.f
        selected = HISTORICAL_ID if historical else NATIVE_UUID
        f.receipt["project_id"] = selected
        f.pin_adapter_receipt()
        f.installation_binding["project_id"] = selected
        current_binding = f.installation_binding_path
        f.installation_binding_path = current_binding.with_name(f"{selected}.json")
        current_binding.unlink()
        f.write_adapter_binding()
        if external:
            enrollment = json.loads(self.enrollment.read_bytes())
            enrollment.update(project_id=selected,
                              v2_binding_sha256=hashlib.sha256(f.installation_binding_path.read_bytes()).hexdigest())
            self.enrollment.unlink()
            self.enrollment = self.enrollment.with_name(f"{selected}.json")
            self.enrollment.write_text(json.dumps(enrollment))
            self.enrollment.chmod(0o600)
        if adopted:
            f.store.initialize_task(SHORT_ID, "task-native-uid", [
                {"namespace": "kent", "project_id": selected, "task_id": TASK_ID},
            ])
        f.native_task["summary"].update(project_id=NATIVE_UUID, source_workspace_id=WORKSPACE_ID, done=True)
        f.native_task["project"]["project_key"] = "OSM"
        self.primary_row = {
            "workspace_id": WORKSPACE_ID, "display_name": "Fixture", "root_path": str(f.project), "is_default": True,
        }
        self.projects = [
            {"project_id": NATIVE_UUID, "project_key": "OSM", "display_name": "Fixture", "root_path": str(f.project)},
            {"project_id": FOREIGN_UUID, "project_key": "EXT", "display_name": "Another",
             "root_path": str(f.kit)},
        ]
        self.inventory = json.dumps(self.projects).encode()
        self.project_lookup = self.primary_lookup = json.dumps(
            {"project_id": NATIVE_UUID, "project_key": "OSM"},
        ).encode()
        self.workspace_pages = {0: self.page(0, [self.primary_row])}
        self.mutate_on_task = ""
        self.native_cli(version=b"2.15.0\n")
        return store

    def page(self, offset, rows, **fields):
        return json.dumps({"project_id": NATIVE_UUID, "offset": offset, "workspaces": rows, **fields}).encode()

    def calls(self):
        log = self.f.native_command_log
        if not log.exists():
            return []
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        log.unlink()
        return calls

    def call(self, *args, body=b"", cwd=None):
        return subprocess.run(
            [sys.executable, "-I", "-B", "-c", MOCK_LOCAL_SERVICE, str(CLI), *args],
            env=self.env, cwd=cwd or self.f.project, input=body, capture_output=True, timeout=30,
        )

    def success(self, *args, **kwargs):
        result = self.call(*args, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def refused(self, expected, *args, **kwargs):
        result = self.call(*args, **kwargs)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertIn(expected, result.stderr)

    def round_trip(self, *, external):
        store = self.prepare(external=external)
        # The existing machine UI cannot perform these calls. Keep both machine
        # executables intact and make the ownerless baseline deterministic.
        machine = self.sidecar / "bin/kent-project-memory" if external else self.f.bin / "kent-project-memory"
        rejected = subprocess.run(
            [machine, "read", "notes"], env=self.env, cwd=self.f.project, capture_output=True, timeout=30,
        )
        self.assertEqual((rejected.returncode, rejected.stderr), (2, b"project-memory: invalid-memory-request\n"))

        text = "Facts — café\r\n".encode()
        revision = self.success("write", "notes", body=text).strip().decode()
        self.assertEqual(store.read("knowledge/notes").token, revision)
        self.assertEqual(self.success("read", "notes", cwd=self.f.project / ".kent"), text)
        self.assertEqual(json.loads(self.success("read", "--project", "Fixture", "notes", "--json",
                                                cwd=Path("/"))),
                         {"revision": revision, "content": text.decode()})

        self.env.update(KENT_TASK_ID="task-different", KENT_SESSION_ID="session-different",
                        KENT_STEP_ID="step-different")
        token = self.success("write", "--task", "OSM-130", "notes", body=b"First\n").strip().decode()
        self.assertEqual(store.read("tasks/OSM-130/notes").token, token)
        self.refused(b"revision conflict", "write", "--task", "OSM-130", "notes", body=b"Blind")
        self.success("write", "--task", "OSM-130", "notes", "--if-revision", token, body=b"Next\n")
        self.refused(b"revision conflict", "write", "--task", "OSM-130", "notes",
                     "--if-revision", token, body=b"Stale")
        self.assertEqual(self.success("read", "--task", "task-native", "notes"), b"Next\n")
        self.assertEqual(self.success("read", "notes"), text)

        data = b"\x00\xffcleanup inventory\n"
        digest = store.put_attachment("OSM-130", data).sha256
        command = ("attachment", "--project", "project-test", "--task", "OSM-130", digest)
        self.assertEqual(self.success(*command, cwd=self.f.home), data)
        store.read_attachment("OSM-130", digest)
        attachment = store.path / "tasks/OSM-130/artifacts/attachments/objects" / digest
        attachment.write_bytes(b"different data")
        self.refused(b"digest mismatch", *command, cwd=self.f.home)
        self.refused(b"invalid revision digest", *command[:-1], "../object")
        native = [json.loads(line) for line in self.f.native_command_log.read_text().splitlines()]
        self.assertTrue(all(call[0] in {"--version", "task", "project"} for call in native))
        self.assertTrue(all(call[:2] == ["task", "show"] for call in native if call[0] == "task"))

    def test_inline_round_trip(self):
        self.round_trip(external=False)

    def test_external_round_trip(self):
        self.round_trip(external=True)

    def modern_round_trip(self, *, external, historical):
        store = self.prepare_modern(external=external, historical=historical)
        text = "Historical — café\r\n"
        revision = store.publish("knowledge/notes", None, text)
        store.publish(f"tasks/{SHORT_ID}/notes", None, text)
        data = b"\x00\xffterminal attachment\r\n"
        digest = store.put_attachment(SHORT_ID, data).sha256
        self.assertEqual(self.success("read", "notes", cwd=self.f.project / ".kent"), text.encode())
        for selector in (NATIVE_UUID, "OSM", "Fixture"):
            self.assertEqual(json.loads(self.success("read", "--project", selector, "notes", "--json", cwd=Path("/"))),
                             {"revision": revision.token, "content": text})
        self.assertEqual(self.success("read", "--task", TASK_ID, "notes"), text.encode())
        self.assertEqual(self.success("attachment", "--project", NATIVE_UUID, "--task", SHORT_ID, digest), data)
        command = ("attachment", "--project", HISTORICAL_ID, "--task", TASK_ID, digest)
        if historical:
            self.assertEqual(self.success(*command, cwd=Path("/")), data)
        else:
            self.refused(b"storage binding", *command)
        self.assertNotIn(["project", "list"], self.calls())
        self.refused(b"project not resolved", "write", "--project", HISTORICAL_ID, "new", body=b"Blocked")
        self.assertEqual(self.calls(), [["project", "list"]])
        self.assertFalse((store.path / "knowledge/new").exists())
        obj = store.path / "tasks" / SHORT_ID / "artifacts/attachments/objects" / digest
        obj.write_bytes(b"other bytes")
        self.refused(b"digest mismatch", "attachment", "--task", SHORT_ID, digest)

    def test_modern_inline_bare(self):
        self.modern_round_trip(external=False, historical=False)

    def test_modern_inline_historical(self):
        self.modern_round_trip(external=False, historical=True)

    def test_modern_external_bare(self):
        self.modern_round_trip(external=True, historical=False)

    def test_modern_external_historical(self):
        self.modern_round_trip(external=True, historical=True)

    def test_version_dispatch_is_closed_and_runs_before_project_metadata(self):
        store = self.prepare()
        store.publish("knowledge/notes", None, "Legacy")
        digest = store.put_attachment(SHORT_ID, b"Legacy bytes").sha256
        commands = (("read", "--project", "Fixture", "notes"),
                    ("attachment", "--project", "Fixture", "--task", SHORT_ID, digest))
        for minor in (10, 11, 12, 13, 14):
            self.native_cli(version=f"2.{minor}.0\n".encode())
            for args, expected in zip(commands, (b"Legacy", b"Legacy bytes")):
                with self.subTest(minor=minor, command=args[0]):
                    self.assertEqual(self.success(*args), expected)
                    calls = self.calls()
                    self.assertEqual(calls[:2], [["--version"], ["project", "list"]])
                    self.assertNotIn(["project", "list", "--json"], calls)
        for version in (b"2.16.0\n", b"2.9.0\n", b"2.15.1\n", b"2.15.0-rc.1\n", b"2.15.0\r\n",
                        b" 2.15.0\n", b"2.15.0", b"2.15.0\n2.14.0\n", b"2.15.\xff\n", b"",
                        b"2.15.0\n" + b"x" * 1024):
            self.native_cli(version=version)
            for args in commands:
                with self.subTest(version=version[:24], command=args[0]):
                    self.refused(b"unsupported Kent CLI version", *args)
                    self.assertEqual(self.calls(), [["--version"]])
        for args in commands:
            self.native_cli(version=b"2.15.0\n", version_exit=23)
            self.refused(b"qualified local storage or native readback is unavailable", *args)
            self.assertEqual(self.calls(), [["--version"]])
            self.native_cli(version=b"2.15.0\n", version_timeout=True)
            self.refused(b"internal command timed out", *args)
            self.assertEqual(self.calls(), [["--version"]])
        self.native_cli(version=b"unknown\n")
        self.success("write", "other", body=b"Existing write")
        self.assertNotIn(["--version"], self.calls())

    def test_modern_project_selector_collisions(self):
        store = self.prepare_modern(historical=True)
        store.publish("knowledge/notes", None, "Private fixture")
        a, b = self.projects
        for selector, rows, error in (
            (NATIVE_UUID, [dict(b, display_name=NATIVE_UUID)], b"unknown native project UUID"),
            (HISTORICAL_ID, [dict(b, display_name=HISTORICAL_ID)], b"unknown native project UUID"),
            ("OSM", [a, dict(b, display_name="OSM")], b"use its full UUID"),
            ("Fixture", [a, dict(b, display_name="Fixture")], b"use its full UUID"),
            (NATIVE_UUID.upper(), [dict(b, display_name=NATIVE_UUID.upper())], b"canonical Project UUID"),
            (NATIVE_UUID[:13], [dict(b, display_name=NATIVE_UUID[:13])], b"canonical Project UUID"),
        ):
            self.inventory = json.dumps(rows).encode()
            self.native_cli(version=b"2.15.0\n")
            for command, extra in (("read", ("notes",)), ("attachment", ("--task", SHORT_ID, "a" * 64))):
                with self.subTest(selector=selector, command=command):
                    self.refused(error, command, "--project", selector, *extra)
                    expected = [["--version"]]
                    if b"canonical Project UUID" != error:
                        expected.append(["project", "list", "--json"])
                    self.assertEqual(self.calls(), expected)
        for selector, rows in (
            (NATIVE_UUID, [a, dict(b, display_name=NATIVE_UUID)]),
            (HISTORICAL_ID, [a, dict(b, display_name=HISTORICAL_ID)]),
            ("OSM", [dict(a, display_name="OSM"), b]),
            ("DEADBEEF", [dict(a, project_key="DEADBEEF"), b]),
        ):
            self.inventory = json.dumps(rows).encode()
            previous_lookup = self.primary_lookup
            if selector == "DEADBEEF":
                self.primary_lookup = json.dumps({"project_id": NATIVE_UUID, "project_key": selector}).encode()
            self.native_cli(version=b"2.15.0\n")
            self.assertEqual(self.success("read", "--project", selector, "notes"), b"Private fixture")
            self.primary_lookup = previous_lookup

    def test_modern_metadata_refusal_never_retries_with_tsv(self):
        self.prepare_modern()
        for invalid in (b"{", b'{"x":1,"x":2}', b"[] " + b" " * (1024 * 1024),
                        json.dumps(self.projects * 129).encode(),
                        json.dumps([dict(self.projects[0], project_key="invalid")]).encode()):
            self.inventory = invalid
            self.native_cli(version=b"2.15.0\n")
            for command, extra in (("read", ("notes",)), ("attachment", ("--task", SHORT_ID, "a" * 64))):
                with self.subTest(metadata=invalid[:32], command=command):
                    result = self.call(command, "--project", "Fixture", *extra)
                    self.assertEqual((result.returncode, result.stdout), (2, b""), result.stderr)
                    self.assertEqual(self.calls(), [["--version"], ["project", "list", "--json"]])

    def test_modern_workspace_catalog_and_confirmation(self):
        store = self.prepare_modern()
        store.publish("knowledge/notes", None, "From second page")
        first = [
            {"workspace_id": f"workspace-{i}", "display_name": f"Workspace {i}",
             "root_path": str(self.f.project / f"checkout-{i}"), "is_default": False}
            for i in range(100)
        ]
        second = self.page(100, [self.primary_row])
        self.workspace_pages = {0: self.page(0, first, next_offset=100), 100: second}
        self.native_cli(version=b"2.15.0\n")
        self.assertEqual(self.success("read", "notes"), b"From second page")
        self.assertIn(["project", "workspaces", "--project", NATIVE_UUID, "--offset", "100", "--limit", "100", "--json"],
                      self.calls())
        for first_page, second_page in (
            (self.page(0, first, next_offset=2), second),
            (self.page(0, first, next_offset=100), self.page(100, [])),
            (self.page(0, first, next_offset=100), self.page(100, [self.primary_row, first[0]])),
            (self.page(0, first, next_offset=100), self.page(100, [self.primary_row, dict(
                self.primary_row, workspace_id="workspace-foreign", root_path=str(self.f.kit),
            )])),
            (self.page(0, [dict(self.primary_row, is_default=1)]), second),
        ):
            self.workspace_pages = {0: first_page, 100: second_page}
            self.native_cli(version=b"2.15.0\n")
            self.refused(b"native workspace", "read", "notes")
        self.workspace_pages = {0: self.page(0, [self.primary_row])}
        self.primary_lookup = json.dumps({"project_id": NATIVE_UUID, "project_key": "EXT"}).encode()
        self.native_cli(version=b"2.15.0\n")
        self.refused(b"primary Project identity changed", "read", "notes")

    def test_modern_preserves_physical_git_root_before_kent_path_normalization(self):
        store = self.prepare_modern(historical=True)
        store.publish("knowledge/notes", None, "Only the registered sibling may read this")
        for suffix in (" ", "\t", "\r", "\n", "\u00a0"):
            physical_root = self.f.project.with_name(self.f.project.name + suffix)
            subprocess.run(["git", "init", "-q", str(physical_root)], capture_output=True, check=True)
            git = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], cwd=physical_root)
            self.assertEqual(git, os.fsencode(physical_root) + b"\n")
            with self.subTest(suffix=suffix):
                self.refused(b"Kent CLI would change the Project path", "read", "notes", cwd=physical_root)
                self.assertEqual(self.calls(), [["--version"]])
        self.assertEqual(self.success("read", "notes"), b"Only the registered sibling may read this")

    def test_modern_refuses_unaddressable_default_before_kent_path_confirmation(self):
        self.prepare_modern()
        physical_root = self.f.project.with_name(self.f.project.name + " ")
        subprocess.run(["git", "init", "-q", str(physical_root)], capture_output=True, check=True)
        self.workspace_pages = {0: self.page(0, [dict(self.primary_row, root_path=str(physical_root))])}
        self.native_cli(version=b"2.15.0\n")
        self.refused(b"Kent CLI would change the Project path", "read", "--project", NATIVE_UUID, "notes")
        self.assertEqual(self.calls(), [
            ["--version"], ["project", "list", "--json"],
            ["project", "workspaces", "--project", NATIVE_UUID, "--offset", "0", "--limit", "100", "--json"],
        ])

    def test_modern_task_records_and_storage_recheck(self):
        store = self.prepare_modern(external=True, historical=True)
        f = self.f
        digest = store.put_attachment(SHORT_ID, b"Historical").sha256
        args = ("attachment", "--task", SHORT_ID, digest)
        self.refused(b"workspace differs", "attachment", "--task", "task-foreign", digest)
        for section, field, drift in (
            ("summary", "source_workspace_id", "workspace-foreign"),
            ("project", "project_key", "EXT"),
            ("source_workspace", "workspace_id", "workspace-foreign"),
            ("source_workspace", "is_primary", 1),
            ("project", "default_workspace_id", "workspace-foreign"),
        ):
            before = f.native_task[section][field]
            f.native_task[section][field] = drift
            self.native_cli(version=b"2.15.0\n")
            self.refused(b"workspace differs", *args)
            f.native_task[section][field] = before
        alternate = f.installation_binding_path.with_name(f"{NATIVE_UUID}.json")
        alternate.symlink_to(f.installation_binding_path)
        self.native_cli(version=b"2.15.0\n")
        self.refused(b"unsafe ordinary R2", *args)
        alternate.unlink()
        f.installation_binding_path.chmod(0o644)
        self.refused(b"unsafe ordinary R2", *args)
        f.installation_binding_path.chmod(0o600)
        self.mutate_on_task = str(alternate)
        self.native_cli(version=b"2.15.0\n")
        self.refused(b"ambiguous storage binding", *args)
        alternate.unlink()
        self.mutate_on_task = str(self.enrollment)
        self.native_cli(version=b"2.15.0\n")
        self.refused(b"enrollment schema differs", *args)

    def test_modern_distinguishes_fixed_legacy_and_missing_adoption(self):
        self.prepare_modern(legacy=True, adopted=False)
        args = ("read", "--task", SHORT_ID, "notes")
        self.refused(b"fixed legacy", *args)
        self.f.receipt["project_memory"]["legacy_task_ids"] = []
        self.f.pin_adapter_receipt()
        self.f.write_adapter_binding()
        self.refused(b"no adopted R2 binding", *args)
        self.f.store.initialize_task(SHORT_ID, "task-native-uid", [
            {"namespace": "kent", "project_id": HISTORICAL_ID, "task_id": TASK_ID},
        ])
        self.refused(b"identity differs", *args)

    def test_plan_and_operational_state_remain_owned_by_the_workflow(self):
        store = self.prepare()
        task = "OSM-130"
        plan = store.publish(f"tasks/{task}/plan", None, "Reviewed")
        accepted = store.accept_plan(task, plan.token, None, {
            "work_kind": "implementation", "authority_refs": ["decision:fixture"],
        })
        inventory = store.put_attachment(task, b"Inventory")
        pending = store.new_invocation(task)["invocation_id"]
        store.begin_invocation(task, pending, "a" * 64)
        self.assertEqual(self.success("read", "--task", task, "plan"), b"Reviewed")
        for name in ("plan", "PLAN", "accepted-head.json", "accepted", "task.json", "artifacts", "intake.json"):
            self.refused(b"workflow-owned", "write", "--task", task, name, "--if-revision", plan.token, body=b"Other")
        for name in ("../notes", "artifacts/attachments/objects", "artifacts/mcp/calls/" + pending):
            self.refused(b"invalid memory key", "write", "--task", task, name, body=b"Other")
        self.assertEqual(store.read(f"tasks/{task}/plan"), plan)
        self.assertEqual(store.accepted_head(task), accepted.token)
        self.assertEqual(store.read_attachment(task, inventory.sha256), b"Inventory")
        self.assertEqual(store.read_invocation(task, pending)["state"], "unknown")

    def test_legacy_never_falls_back_even_with_existing_r2_task_data(self):
        store = self.prepare(legacy=True)
        self.refused(b"fixed legacy", "write", "--task", "OSM-130", "notes", body=b"Other")
        self.assertFalse((store.path / "tasks/OSM-130/notes").exists())
        self.success("write", "notes", body=b"R2 knowledge remains available")

    def test_unadopted_task_does_not_get_initialized(self):
        store = self.prepare(adopted=False)
        self.refused(b"no adopted R2 binding", "write", "--task", "OSM-130", "notes", body=b"Other")
        self.assertFalse((store.path / "tasks/OSM-130").exists())

    def test_wrong_project_task_and_foreign_binding_fail_closed(self):
        self.prepare(foreign=True)
        self.refused(b"project not uniquely registered", "read", "--project", "unknown", "notes")
        self.refused(b"Task not found", "read", "--task", "OSM-999", "notes")
        self.refused(b"identity differs", "write", "--task", "OSM-130", "notes", body=b"Other")

    def test_invalid_enrollment_cannot_switch_to_inline(self):
        store = self.prepare(external=True)
        settings = json.loads(self.enrollment.read_bytes())["settings_root"]
        (Path(settings) / ".kent/workflow-profile.toml").rename(self.f.project / ".kent/workflow-profile.toml")
        self.enrollment.write_bytes(b"{}")
        self.refused(b"enrollment schema differs", "write", "notes", body=b"Other")
        self.assertFalse((store.path / "knowledge/notes").exists())

    def test_unsafe_content_is_not_read_or_replaced(self):
        store = self.prepare()
        rev = store.publish("knowledge/notes", None, "Original")
        target = self.f.home / "outside"
        target.write_text("Outside")
        rev.path.unlink()
        rev.path.symlink_to(target)
        self.refused(b"unsafe memory file", "read", "notes")
        self.refused(b"unsafe memory file", "write", "notes", "--if-revision", rev.token, body=b"Other")
        self.assertEqual(target.read_text(), "Outside")

    def test_server_overrides_never_reach_storage_or_make_native_requests(self):
        store = self.prepare()
        for key, value in (("KENT_SERVER_HOST", "example.invalid"), ("KENT_SERVER_PORT", "32222")):
            self.env[key] = value
            self.refused(b"unset Kent server overrides", "write", "notes", body=b"Other")
            del self.env[key]
        self.assertFalse((store.path / "knowledge/notes").exists())
        self.assertFalse(self.f.native_command_log.exists())

    def test_default_selection_uses_physical_checkout_not_git_overrides(self):
        store = self.prepare()
        self.env.update(GIT_DIR=str(self.f.kit / ".git"), GIT_WORK_TREE=str(self.f.kit))
        self.success("write", "notes", body=b"Selected from physical checkout")
        self.assertEqual(store.read("knowledge/notes").path.read_bytes(), b"Selected from physical checkout")

    def test_targeted_install_leaves_existing_files_untouched(self):
        self.prepare()
        initial = sorted(self.f.bin.iterdir())

        def install(**overrides):
            return subprocess.run([str(KIT / "scripts/install"), "memory"],
                                  env={**self.env, **overrides}, capture_output=True, timeout=30)

        alternative = self.f.home / "other"
        self.assertNotEqual(install(KENT_PERSISTENCE_ROOT=str(alternative)).returncode, 0)
        self.assertFalse(alternative.exists())
        result = install()
        self.assertEqual(result.returncode, 0, result.stderr)
        link = self.f.bin / "kent-memory"
        self.assertEqual(link.readlink(), CLI)
        self.assertEqual(install().returncode, 0)
        self.assertEqual(install(KENT_PERSISTENCE_ROOT="").returncode, 0)
        self.assertEqual(sorted(item for item in self.f.bin.iterdir() if item != link), initial)
        help_result = subprocess.run([link, "--help"], env=self.env, capture_output=True, timeout=30)
        self.assertEqual(help_result.returncode, 0, help_result.stderr)

        link.unlink()
        link.symlink_to(self.f.bin / "kent-project-memory")
        refused = install()
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(link.readlink(), self.f.bin / "kent-project-memory")

        link.unlink()
        link.write_bytes(CLI.read_bytes())
        self.assertNotEqual(install().returncode, 0)
        self.assertFalse(link.is_symlink())
        self.assertEqual(link.read_bytes(), CLI.read_bytes())
        self.assertFalse(link.with_suffix(".pre-kent-engineering-kit").exists())

        other_bin = self.f.home / "other-bin"
        other_bin.mkdir()
        self.f.bin.rename(self.f.home / "original-bin")
        self.f.bin.symlink_to(other_bin)
        self.assertNotEqual(install().returncode, 0)
        self.assertEqual(list(other_bin.iterdir()), [])

    def test_existing_global_install_with_custom_root_does_not_require_home(self):
        self.prepare()
        persistence = self.f.home / "custom"
        result = subprocess.run(
            [str(KIT / "scripts/install")],
            env={"KENT_PERSISTENCE_ROOT": str(persistence), "PATH": self.env["PATH"]},
            capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((persistence / "bin/kent-project-memory").is_symlink())
        self.assertFalse((persistence / "bin/kent-memory").is_symlink())

    def test_existing_global_install_does_not_activate_ordinary_alias(self):
        self.prepare()
        home = self.f.home / "fresh"
        home.mkdir()
        binaries = home / ".kent/bin"
        result = subprocess.run(
            [str(KIT / "scripts/install")],
            env={**self.env, "HOME": str(home), "KENT_PERSISTENCE_ROOT": ""},
            capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((binaries / "kent-project-memory").is_symlink())
        self.assertTrue((binaries / "kent-mcp-list").is_symlink())
        self.assertFalse((binaries / "kent-memory").is_symlink())
