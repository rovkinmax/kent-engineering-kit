from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import selectors
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "adapters/ordinary-r2/profile_source.py"
INSTALLER = ROOT / "scripts/install-ordinary-r2"
NATIVE_UUID = "c6a85a71-6d87-49b9-bf61-3af87806499c"
STORAGE_PROJECT = f"project-{NATIVE_UUID}"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import test_project_memory as _test_project_memory
from workflowkit.project_memory import Conflict, ProjectMemory

loader = importlib.machinery.SourceFileLoader("ordinary_r2_profile_source", str(SOURCE))
spec = importlib.util.spec_from_loader(loader.name, loader)
profile_source = importlib.util.module_from_spec(spec)
loader.exec_module(profile_source)


def built_facade():
    installer = runpy.run_path(str(INSTALLER))
    outputs, _inputs = installer["build_files"](ROOT)
    module = types.ModuleType("ordinary_r2_facade_fixture")
    module.__file__ = str(ROOT / "adapters/ordinary-r2/runtime/kent-project-memory")
    exec(compile(outputs["bin/kent-project-memory"], module.__file__, "exec"),
         module.__dict__)
    return module


class NativeReadTests(unittest.TestCase):
    def setUp(self):
        self.facade = built_facade()

    def read(self, code):
        with patch.object(self.facade.shutil, "which", return_value=sys.executable), \
                patch.object(tempfile, "TemporaryFile", side_effect=AssertionError("read wrote a tempfile")):
            return self.facade.native_read(["-I", "-B", "-S", "-c", code], Path.cwd())

    def test_inherited_input_and_exact_pipe_limit(self):
        info = os.fstat(0)
        identity = info.st_dev, info.st_ino, info.st_mode
        head = b"\0\xc3\xa9\n"
        code = (
            "import os,stat,sys\n"
            "assert stat.S_ISFIFO(os.fstat(1).st_mode)\n"
            "info=os.fstat(0)\n"
            f"assert (info.st_dev,info.st_ino,info.st_mode)=={identity!r}\n"
            f"sys.stdout.buffer.write({head!r}+b'x'*{1024 * 1024 - len(head)})\n"
        )
        self.assertEqual(self.read(code), head + b"x" * (1024 * 1024 - len(head)))

    def test_overflow_and_nonzero_are_never_success(self):
        with self.assertRaisesRegex(ValueError, "native readback exceeds limit"):
            self.read("import os\nwhile True: os.write(1,b'x'*65536)\n")
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            self.read("import sys; print('plausible-output'); sys.exit(7)")
        self.assertEqual(failure.exception.returncode, 7)

    def test_timeout_before_output_and_after_eof(self):
        for source in ("import time; time.sleep(10)",
                       "import os,time; os.write(1,b'plausible-output'); os.close(1); time.sleep(10)"):
            with self.subTest(source=source), patch.object(self.facade, "NATIVE_READ_TIMEOUT", 0.3, create=True):
                with self.assertRaises(subprocess.TimeoutExpired):
                    self.read(source)

    def test_failed_registration_reaps_child(self):
        processes = []
        popen = subprocess.Popen

        def spawn(*args, **kwargs):
            child = popen(*args, **kwargs)
            processes.append(child)
            return child

        class UnavailableSelector(selectors.DefaultSelector):
            def register(self, *args, **kwargs):
                raise OSError("fixture registration failure")

        with patch.object(subprocess, "Popen", side_effect=spawn), \
                patch.object(selectors, "DefaultSelector", UnavailableSelector):
            with self.assertRaisesRegex(OSError, "fixture registration failure"):
                self.read("import time; time.sleep(10)")
        self.assertEqual(len(processes), 1)
        self.assertLess(processes[0].returncode, 0)


class ProfileSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.primary = {}
        self.settings = {}
        self.memory = self.root / "R2"
        self.memory.mkdir(mode=0o700)
        self.records = {}
        self.reads = []
        self.records_by_slug = {}
        for slug, project_key, project_uid in (
            ("kit", "kent-engineering-kit", "kit-uid"),
            ("appsome", "appsome", "appsome-uid"),
        ):
            primary = self.root / f"primary-{slug}"
            settings = self.root / f"settings-{slug}"
            primary.mkdir()
            (settings / ".kent").mkdir(parents=True)
            self.primary[slug] = primary
            self.settings[slug] = settings
            self.records_by_slug[slug] = self.enrollment(
                slug, project_key, project_uid, primary, settings,
            )

    def enrollment(self, slug, project_key, project_uid, primary, settings):
        project_id = f"project-{slug}"
        workspace_id = f"workspace-{slug}"
        binding_sha = hashlib.sha256(f"binding-{slug}".encode()).hexdigest()
        memory = {
            "root": str(self.memory),
            "project_key": project_key,
            "project_uid": project_uid,
            "legacy_task_ids": [f"legacy-{slug}"],
        }
        enrollment = {
            "schema": profile_source.ENROLLMENT_SCHEMA,
            "project_id": project_id,
            "primary_workspace_id": workspace_id,
            "primary_root": str(primary),
            "settings_root": str(settings),
            "v2_binding_sha256": binding_sha,
        }
        raw_enrollment = json.dumps(
            enrollment, sort_keys=True, separators=(",", ":"),
        ).encode()
        profile = (
            "[project_memory]\n"
            f'root = "{self.memory}"\n'
            f'project_key = "{project_key}"\n'
            f'project_uid = "{project_uid}"\n'
            'mode = "r2"\n\n'
            '[commands]\n'
            'plan_contract_accept = ".kent/scripts/accept-plan"\n'
        ).encode()
        enrollment_path = (
            self.home / ".kent/ordinary-r2/enrollments" / f"{project_id}.json"
        )
        profile_path = settings / ".kent/workflow-profile.toml"
        self.records[enrollment_path] = raw_enrollment
        self.records[profile_path] = profile
        return project_id, workspace_id, binding_sha, memory, raw_enrollment

    def reader(self, _core, path, *, private, maximum):
        self.reads.append((path, private, maximum))
        raw = self.records[path]
        if len(raw) > maximum:
            raise ValueError("fixture record too large")
        return raw

    def resolve(self, slug):
        project_id, workspace_id, binding_sha, memory, _raw = self.records_by_slug[slug]
        return profile_source.read_bound_profile(
            project_id, self.primary[slug], workspace_id, binding_sha, memory,
            reader=self.reader, home=self.home,
        )

    def test_shared_root_resolves_to_distinct_project_and_task_namespaces(self):
        kit = self.resolve("kit")
        appsome = self.resolve("appsome")
        self.assertEqual(kit["config"]["root"], appsome["config"]["root"])
        self.assertEqual(kit["config"]["project_key"], "kent-engineering-kit")
        self.assertEqual(appsome["config"]["project_key"], "appsome")
        self.assertEqual(kit["config"]["project_uid"], "kit-uid")
        self.assertEqual(appsome["config"]["project_uid"], "appsome-uid")
        self.assertEqual(kit["settings_root"], str(self.settings["kit"]))
        self.assertEqual(appsome["settings_root"], str(self.settings["appsome"]))
        self.assertEqual(kit["profile"]["commands"]["plan_contract_accept"],
                         ".kent/scripts/accept-plan")

        stores = []
        for result, slug, key, uid in (
            (kit, "kit", "kent-engineering-kit", "kit-uid"),
            (appsome, "appsome", "appsome", "appsome-uid"),
        ):
            self.assertEqual(result["config"]["project_key"], key)
            store = ProjectMemory.initialize(
                Path(result["config"]["root"]), key, uid,
            )
            task_key = f"task-{slug}"
            store.initialize_task(task_key, f"uid-{slug}", [])
            first = store.publish(
                f"tasks/{task_key}/plan", None, "before\n",
                operation_id=f"first-{slug}",
            )
            second = store.publish(
                f"tasks/{task_key}/plan", first.token, "after\n",
                operation_id=f"second-{slug}",
            )
            with self.assertRaises(Conflict):
                store.publish(
                    f"tasks/{task_key}/plan", first.token, "stale\n",
                    operation_id=f"stale-{slug}",
                )
            self.assertEqual(first.path.read_text(), "before\n")
            self.assertEqual(second.path.read_text(), "after\n")
            self.assertEqual(store.read(f"tasks/{task_key}/plan").token, second.token)
            stores.append((store, task_key, second.token))

        self.assertNotEqual(stores[0][0].project_uid, stores[1][0].project_uid)
        self.assertEqual(stores[0][0].read(f"tasks/{stores[0][1]}/plan").token,
                         stores[0][2])
        self.assertEqual(stores[1][0].read(f"tasks/{stores[1][1]}/plan").token,
                         stores[1][2])

    def test_wrong_native_identity_or_historical_binding_fails_before_profile_read(self):
        enrollment_path = self.home / ".kent/ordinary-r2/enrollments/project-kit.json"
        raw = self.records[enrollment_path]
        expected = self.records_by_slug["kit"]
        for project_id, primary, workspace, binding in (
            ("project-appsome", self.primary["kit"], "workspace-kit", expected[2]),
            ("project-kit", self.primary["appsome"], "workspace-kit", expected[2]),
            ("project-kit", self.primary["kit"], "workspace-appsome", expected[2]),
            ("project-kit", self.primary["kit"], "workspace-kit", "0" * 64),
        ):
            self.records[enrollment_path] = raw
            self.reads.clear()
            with self.assertRaises(ValueError):
                profile_source.read_bound_profile(
                    project_id, primary, workspace, binding, expected[3],
                    reader=self.reader, home=self.home,
                )
            self.assertEqual(len(self.reads), 1)

    def test_swapped_profile_namespace_and_invalid_enrollment_are_rejected(self):
        project_id, workspace_id, binding_sha, memory, _raw = (
            self.records_by_slug["kit"]
        )
        enrollment_path = self.home / ".kent/ordinary-r2/enrollments/project-kit.json"
        profile_path = self.settings["kit"] / ".kent/workflow-profile.toml"
        original = self.records[profile_path]
        self.records[profile_path] = original.replace(b"kit-uid", b"appsome-uid")
        with self.assertRaisesRegex(ValueError, "differs from installation"):
            profile_source.read_bound_profile(
                project_id, self.primary["kit"], workspace_id, binding_sha, memory,
                reader=self.reader, home=self.home,
            )

        self.records[profile_path] = original
        self.records[enrollment_path] = (
            b'{"schema":"ordinary-r2-enrollment-v1","schema":"ordinary-r2-enrollment-v1"}'
        )
        with self.assertRaisesRegex(ValueError, "enrollment"):
            profile_source.read_bound_profile(
                project_id, self.primary["kit"], workspace_id, binding_sha, memory,
                reader=self.reader, home=self.home,
            )

    def test_profile_roots_must_be_canonical_and_disjoint(self):
        enrollment_path = self.home / ".kent/ordinary-r2/enrollments/project-kit.json"
        profile_path = self.settings["kit"] / ".kent/workflow-profile.toml"
        (self.primary["kit"] / "nested").mkdir()
        raw = self.records[enrollment_path]
        enrollment = json.loads(raw)
        for settings_root in (
            str(self.primary["kit"]),
            str(self.primary["kit"] / "nested"),
            str(self.settings["appsome"] / ".." / "settings-kit"),
        ):
            changed = {**enrollment, "settings_root": settings_root}
            self.records[enrollment_path] = json.dumps(changed).encode()
            with self.assertRaises(ValueError):
                profile_source.read_bound_profile(
                    "project-kit", self.primary["kit"], "workspace-kit",
                    hashlib.sha256(b"binding-kit").hexdigest(),
                    self.records_by_slug["kit"][3], reader=self.reader, home=self.home,
                )
        self.records[enrollment_path] = raw
        self.assertIn(profile_path, self.records)

    def test_composed_resolve_mcp_uses_enrolled_receipt_profile_and_fails_closed(self):
        facade = built_facade()
        facade_dir = self.root / "composed-facade"
        facade_dir.mkdir(mode=0o700)
        facade.__file__ = str(facade_dir / "kent-project-memory")
        profile_source_copy = facade_dir / "profile_source.py"
        profile_source_copy.write_bytes(SOURCE.read_bytes())
        profile_source_copy.chmod(0o600)

        enrollment_dir = self.home / ".kent/ordinary-r2/enrollments"
        enrollment_dir.mkdir(mode=0o700, parents=True)
        enrollment_dir.chmod(0o700)
        core = sys.modules[ProjectMemory.__module__]
        launcher = ".kent/adapters/mcp/renamed-design-provider"

        def write_profile(slug, *, write_enrollment=True, write_profile_file=True, before_projection=None):
            project_id, workspace_id, binding_sha, memory, enrollment_raw = (
                self.records_by_slug[slug]
            )
            enrollment_path = enrollment_dir / f"{project_id}.json"
            if write_enrollment:
                enrollment_path.write_bytes(enrollment_raw)
                enrollment_path.chmod(0o600)
            profile_path = self.settings[slug] / ".kent/workflow-profile.toml"
            profile_raw = self.records[profile_path]
            if slug == "appsome":
                profile_raw += (
                    f'\n[mcp_servers]\n"figma-api" = "{launcher}"\n'
                    f'\n[adapters]\nfigma_api_server = "{launcher}"\n'
                ).encode()
            else:
                profile_raw += f'\n[adapters]\nfigma_api_server = "{launcher}"\n'.encode()
            if write_profile_file:
                profile_path.write_bytes(profile_raw)
                profile_path.chmod(0o600)
            config = {key: memory[key] for key in ("root", "project_key", "project_uid")}
            config["mode"] = "r2"
            facade.PREADMISSION = {
                "mode": "r2", "project_id": project_id,
                "primary_root": str(self.primary[slug]),
                "primary_workspace_id": workspace_id,
                "binding_sha256": binding_sha,
                "config": config,
                "settings_root": str(self.settings[slug]),
                "enrollment_sha256": hashlib.sha256(enrollment_raw).hexdigest(),
                "receipt": {"project_memory": memory},
            }
            request = {
                "schema": "r2-mcp-request-v1", "operation": "resolve-mcp",
                "workspace_path": str(self.primary[slug]),
            }

            def resolve_native(_core, _request):
                if before_projection is not None:
                    before_projection(enrollment_path, enrollment_raw, profile_raw)
                return object(), "fixture-task", {
                    "path": str(self.root / "task.json"), "sha256": "d" * 64,
                }

            with patch.dict(facade.__dict__, {"resolve_native": resolve_native}):
                result = facade.dispatch(core, request)
            return result, enrollment_path, enrollment_raw, profile_path, profile_raw

        with patch.dict(os.environ, {"HOME": str(self.home)}):
            appsome, enrollment_path, enrollment_raw, profile_path, profile_raw = (
                write_profile("appsome")
            )
            self.assertEqual(appsome["settings_mcp_servers"], {"figma-api": launcher})
            self.assertEqual(appsome["settings_root"], str(self.settings["appsome"]))
            self.assertNotIn("profile", appsome)

            kit, _, _, _, _ = write_profile("kit")
            self.assertEqual(kit["settings_mcp_servers"], {})

            alternate_settings = self.root / "alternate-settings"
            (alternate_settings / ".kent").mkdir(mode=0o700, parents=True)

            def switch_enrollment(path, raw, profile):
                alternate_profile = alternate_settings / ".kent/workflow-profile.toml"
                alternate_profile.write_bytes(profile.replace(
                    launcher.encode(), b".kent/adapters/mcp/other-design-provider",
                ))
                alternate_profile.chmod(0o600)
                path.write_text(json.dumps({**json.loads(raw), "settings_root": str(alternate_settings)}))

            with self.assertRaisesRegex(ValueError, "external storage configuration changed after admission"):
                write_profile("appsome", before_projection=switch_enrollment)
            write_profile("appsome")

            changed_enrollment = json.loads(enrollment_raw)
            changed_enrollment["v2_binding_sha256"] = "f" * 64
            enrollment_path.write_text(json.dumps(changed_enrollment))
            enrollment_path.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "enrollment identity differs"):
                write_profile("appsome", write_enrollment=False,
                              write_profile_file=False)

            write_profile("appsome")
            profile_path.write_text(profile_raw.decode().replace(
                launcher, ".kent/adapters/mcp/../../outside",
            ))
            profile_path.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "invalid project MCP server declaration"):
                write_profile("appsome", write_enrollment=False,
                              write_profile_file=False)

            write_profile("appsome")
            profile_path.write_text(profile_raw.decode().replace(
                'project_uid = "appsome-uid"', 'project_uid = "foreign-uid"',
            ))
            profile_path.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "differs from installation"):
                write_profile("appsome", write_enrollment=False,
                              write_profile_file=False)


class OrdinaryFacadeTests(unittest.TestCase):
    def test_standalone_and_janitor_require_exact_native_binding(self):
        facade = built_facade()
        workspace = Path("/synthetic/root")
        workspace_id = "workspace-current"
        project = NATIVE_UUID
        source = {"workspace_id": workspace_id, "root_path": str(workspace), "is_primary": True}
        task = {"summary": {"id": "task-qualified"}, "source_workspace": source,
                "project": {"default_workspace_id": workspace_id}}
        standalone = {"schema": "r2-mcp-request-v1", "operation": "resolve-mcp",
                      "workspace_path": str(workspace), "standalone_binding": {
                          "project_path": "/synthetic/R2/project", "project_uid": "project-uid",
                          "task_key": "task-key", "task_uid": "task-uid", "task_binding_sha256": "b" * 64,
                      }}
        janitor = {"schema": "r2-workflow-request-v1", "operation": "resolve-janitor",
                   "workspace_path": str(workspace),
                   "native_context": {"task_id": "task-qualified", "node_id": "janitor-node"}}
        exact = Mock(return_value={"mode": "r2", "project_id": project,
                                   "receipt": {"project_memory": {"legacy_task_ids": []}}})
        alternate = Mock(side_effect=AssertionError("unrelated routes may not select an alternate namespace"))
        with patch.dict(os.environ, {}, clear=True), patch.dict(facade.__dict__, {
                "canonical_root": Path, "git_root": Path,
                "native_workspace_catalog": lambda _path: (project, workspace, workspace_id),
                "native_task_context": lambda *_args: (task, janitor["native_context"], None),
                "storage_project_id": alternate, "installation_records": exact, "confirm_source_binding": Mock(),
        }):
            for interface, request in (("mcp", standalone), ("workflow", janitor)):
                binding = facade.preflight_source_admission(interface, request)
                self.assertEqual(binding["project_id"], project)
                exact.assert_called_with(project, workspace, workspace_id)
        alternate.assert_not_called()

    def test_machine_catalog_and_historical_storage_binding_are_distinct(self):
        facade = built_facade()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            binding_root = root / ".kent/project-memory-bindings"
            binding_root.mkdir(parents=True)
            workspace = root / "source"
            workspace.mkdir()
            row = {"workspace_id": "workspace-old", "root_path": str(workspace), "is_default": True}
            reply = {"project_id": NATIVE_UUID, "offset": 0, "workspaces": [row]}
            native_json = Mock(return_value=reply)
            with patch.object(Path, "home", return_value=root), patch.object(facade, "native_json", native_json):
                with self.assertRaisesRegex(ValueError, "missing or ambiguous"):
                    facade.storage_project_id(NATIVE_UUID)
                binding = binding_root / f"{STORAGE_PROJECT}.json"
                binding.write_bytes(b"unchanged historical binding")
                for project in (NATIVE_UUID, STORAGE_PROJECT):
                    reply["project_id"] = project
                    self.assertEqual(facade.native_workspace_catalog(workspace), (project, workspace, "workspace-old"))
                    self.assertEqual(facade.storage_project_id(project), STORAGE_PROJECT)
                    reply["next_offset"] = 1
                    with self.assertRaisesRegex(ValueError, "invalid continuation"):
                        facade.native_workspace_catalog(workspace)
                    del reply["next_offset"]
                self.assertEqual(binding.read_bytes(), b"unchanged historical binding")
                native_json.assert_called_with(
                    ["project", "workspaces", "--project", str(workspace), "--offset", "0", "--limit", "100", "--json"],
                    workspace,
                )
                (binding_root / f"{NATIVE_UUID}.json").touch()
                with self.assertRaisesRegex(ValueError, "missing or ambiguous"):
                    facade.storage_project_id(NATIVE_UUID)
                reply["workspaces"] = [row, dict(row)]
                with self.assertRaisesRegex(ValueError, "ambiguous"):
                    facade.native_workspace_catalog(workspace)
                reply["workspaces"] = [row]
                reply["project_id"] = "project-not-a-uuid"
                with self.assertRaises(ValueError):
                    facade.native_workspace_catalog(workspace)

    def test_machine_catalog_follows_exact_continuation_and_rejects_cross_page_ambiguity(self):
        facade = built_facade()
        root = Path("/fixture")
        primary = {"workspace_id": "workspace-primary", "root_path": str(root), "is_default": True}
        entries = [{"workspace_id": f"workspace-child-{i}", "root_path": str(root / str(i)), "is_default": False}
                   for i in range(100)]
        first = {"project_id": NATIVE_UUID, "offset": 0, "workspaces": entries, "next_offset": 100}
        second = {"project_id": NATIVE_UUID, "offset": 100, "workspaces": [primary]}
        read = Mock(side_effect=(first, second))
        with patch.object(facade, "native_json", read):
            self.assertEqual(facade.native_workspace_catalog(root), (NATIVE_UUID, root, "workspace-primary"))
        self.assertEqual([call.args[0][5] for call in read.call_args_list], ["0", "100"])
        for invalid in (
            {**second, "offset": 99},
            {**second, "project_id": STORAGE_PROJECT},
            {**second, "workspaces": [primary, entries[0]]},
            {**second, "workspaces": [{**primary, "is_default": False}]},
        ):
            with patch.object(facade, "native_json", side_effect=(first, invalid)), self.assertRaises(ValueError):
                facade.native_workspace_catalog(root)
        first_with_primary = {**first, "workspaces": [primary, *entries[1:]]}
        empty = {**second, "workspaces": []}
        with patch.object(facade, "native_json", side_effect=(first_with_primary, empty)), \
                self.assertRaisesRegex(ValueError, "incomplete"):
            facade.native_workspace_catalog(root)

    def test_session_workspace_is_checked_before_standalone_project_selection(self):
        facade = built_facade()
        workspace = Path("/synthetic/ordinary-r2-project-b")
        request = {
            "schema": "r2-mcp-request-v1",
            "operation": "resolve-mcp",
            "workspace_path": str(workspace),
            "standalone_binding": {
                "project_path": "/synthetic/R2/project-b",
                "project_uid": "project-b",
                "task_key": "standalone-b",
                "task_uid": "task-b",
                "task_binding_sha256": "b" * 64,
            },
        }

        def foreign_session(*_args, **_kwargs):
            raise ValueError("native Session workspace differs")

        project_lookup = Mock(side_effect=AssertionError(
            "project identity was selected before Session ownership"))
        with patch.dict(os.environ, {"KENT_SESSION_ID": "session-a"}, clear=True), \
                patch.dict(facade.__dict__, {
                    "canonical_root": lambda _path: workspace,
                    "git_root": lambda _path: workspace,
                    "native_worktree_task_hint": foreign_session,
                    "native_project_id": project_lookup,
                }):
            with self.assertRaisesRegex(ValueError, "Session workspace differs"):
                facade.preflight_source_admission("mcp", request)
        project_lookup.assert_not_called()

        no_worktree_status = {
            "problems": [],
            "target": {
                "worktree": None,
                "workspace_availability": "available",
                "workspace_id": "workspace-a",
                "workspace_root": "/synthetic/ordinary-r2-project-a",
                "effective_workdir": "/synthetic/ordinary-r2-project-a",
            },
            "worktree": {
                "recorded_root": "/synthetic/ordinary-r2-project-a",
                "observed_root": "/synthetic/ordinary-r2-project-a",
            },
        }
        with patch.dict(facade.__dict__, {
                "canonical_root": lambda value: Path(value),
                "native_json": lambda *_args: no_worktree_status,
        }):
            with self.assertRaisesRegex(ValueError, "Session workspace differs"):
                facade.native_worktree_task_hint(
                    workspace, "session-a", strict_workspace=True,
                )

    def test_resolve_task_and_legacy_mcp_preserve_authenticated_settings_root(self):
        facade = built_facade()
        external = "/synthetic/settings/appsome"
        facade.PREADMISSION = {"mode": "legacy", "settings_root": external}
        workflow_request = {
            "schema": "r2-workflow-request-v1",
            "operation": "resolve-task",
            "workspace_path": "/synthetic/appsome",
        }
        core = sys.modules[ProjectMemory.__module__]
        with patch.dict(facade.__dict__, {
                "resolve_native": lambda *_args, **_kwargs: (None, None, None)}):
            self.assertEqual(
                facade.workflow_dispatch(core, workflow_request),
                {"mode": "legacy", "binding_ref": None, "settings_root": external},
            )
        class Store:
            project_uid = "project-a"
            path = Path("/synthetic/R2/appsome")

            @staticmethod
            def _task(_task):
                return {"task_uid": "task-a"}

        facade.PREADMISSION = {
            "mode": "r2", "settings_root": external,
            "config": {"project_key": "appsome"},
        }
        with patch.dict(facade.__dict__, {
                "resolve_native": lambda *_args, **_kwargs: (
                    Store(), "task-a", {"path": "/synthetic/task.json",
                                        "sha256": "e" * 64})}):
            resolved = facade.workflow_dispatch(core, workflow_request)
        self.assertEqual(resolved["settings_root"], external)
        self.assertEqual(resolved["settings_project_key"], "appsome")

        mcp_request = {
            "schema": "r2-mcp-request-v1",
            "operation": "resolve-mcp",
            "workspace_path": "/synthetic/appsome",
        }
        self.assertEqual(
            facade.legacy_response("mcp", mcp_request),
            {"mode": "legacy", "binding_ref": None, "settings_root": external,
             "settings_project_key": "appsome"},
        )

    def test_acceptance_authority_does_not_follow_mutable_profile_selector(self):
        facade = built_facade()
        core = sys.modules[ProjectMemory.__module__]
        primary = Path("/synthetic/appsome")
        workspace = primary / "worktree"
        task = {
            "summary": {"id": "task-a", "workflow_id": "workflow-a"},
            "source_workspace": {
                "root_path": str(primary),
                "is_primary": True,
                "workspace_id": "workspace-a",
            },
            "project": {"default_workspace_id": "workspace-a"},
            "worktree_path": str(workspace),
        }
        request = {
            "workspace_path": str(workspace),
            "native_context": {"task_id": "task-a", "node_id": "accept-node"},
        }
        config = {
            "root": "/synthetic/R2",
            "project_key": "appsome",
            "project_uid": "project-a",
            "mode": "r2",
        }
        facade.PREADMISSION = {
            "mode": "r2",
            "standalone": False,
            "project_id": "project-a",
            "workspace": str(workspace),
            "primary_root": str(primary),
            "task_id": "task-a",
            "primary_workspace_id": "workspace-a",
            "config": config,
            "settings_root": "/synthetic/settings/appsome",
            "enrollment_sha256": "c" * 64,
            "binding_sha256": "d" * 64,
            "receipt": {"project_memory": config},
        }
        profile_selector = ".kent/scripts/unrelated-current-script"
        bound_profile = Mock(return_value={
            "config": config,
            "settings_root": facade.PREADMISSION["settings_root"],
            "enrollment_sha256": facade.PREADMISSION["enrollment_sha256"],
            "profile": {"commands": {"plan_contract_accept": profile_selector}},
        })
        graph_path = [profile_selector]

        def native_read(arguments, _workspace):
            if arguments[0] == "project":
                return b"project-a\n"
            return json.dumps({
                "workflow_id": "workflow-a",
                "graph": {"nodes": [{
                    "id": "accept-node",
                    "kind": "script",
                    "script_path": graph_path[0],
                }]},
            }).encode()

        overrides = {
            "git_root": lambda value: Path(value),
            "native_workspace_catalog": lambda _path: (
                "project-a", primary, "workspace-a"),
            "storage_project_id": lambda _project: "project-a",
            "native_task_context": lambda _request, _workspace, _project: (
                task, request["native_context"], None),
            "native_read": native_read,
            "assert_preadmission": lambda *_args, **_kwargs: None,
            "confirm_source_binding": lambda *_args, **_kwargs: None,
            "bound_profile": bound_profile,
        }
        with patch.dict(os.environ, {}, clear=True), \
                patch.dict(facade.__dict__, overrides):
            with self.assertRaisesRegex(ValueError, "does not own acceptance"):
                facade.require_acceptance_script(core, request)
            graph_path[0] = ".kent/scripts/workflow-plan-contract-accept"
            facade.require_acceptance_script(core, request)
        self.assertEqual(bound_profile.call_count, 3)


class InstallerTests(unittest.TestCase):
    FILES = {
        "bin/kent-mcp-call": (
            "adapters/mcp/kent-mcp-call", "31f4eb569b12d250dc64ffad5d9ed054563e9123dfe045feaabd3fab7af8a355", "0700",
        ),
        "bin/kent-mcp-list": (
            "adapters/mcp/kent-mcp-list", "0c7ad406ce1350c5de30de5f67d4db94d3098dd372e5884cf41ee42f913a4f02", "0700",
        ),
        "bin/kent-project-memory": (
            "adapters/ordinary-r2/kent-project-memory",
            "b6aedf252e834e8baefd8c68dbf1c0eb21c8e6e8df2fa4b10c9eef2454350d17", "0700",
        ),
        "bin/mcp-common.sh": (
            "adapters/ordinary-r2/mcp-common.sh",
            "9824f41d81bff705a70613992ba32e455f5c1932df1f797296eb3e37d0432d9f", "0600",
        ),
        "bin/profile_source.py": (
            "adapters/ordinary-r2/profile_source.py",
            "6c9d5404ab23037664847809ea825dc6607a6c9970edf0e0bee453238a29f5bc", "0600",
        ),
    }

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.kent = self.root / ".kent"
        self.kent.mkdir(mode=0o700)
        self.destination = self.kent / "ordinary-r2"
        self.installer = runpy.run_path(str(INSTALLER))["main"].__globals__

    def fixture_cli(self, *options, isolated_path=False):
        env = {**os.environ, "HOME": str(self.root)}
        if isolated_path:
            env["PATH"] = str(self.root / "empty-tools")
        return subprocess.run(
            [sys.executable, str(INSTALLER), *options],
            env=env, text=True, capture_output=True, check=False,
        )

    def test_direct_manifest_and_apply_without_external_tools(self):
        first = self.fixture_cli(isolated_path=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(self.fixture_cli("--manifest", isolated_path=True).stdout, first.stdout)
        manifest = json.loads(first.stdout)
        self.assertEqual(manifest["schema"], "ordinary-r2-install-manifest-v1")
        self.assertFalse(manifest["installed"])
        self.assertEqual(manifest["source_inputs"], {
            source: sha for source, sha, _ in self.FILES.values()
        })
        self.assertEqual(manifest["files"], [
            {"path": relative, "sha256": sha, "mode": mode}
            for relative, (_, sha, mode) in sorted(self.FILES.items())
        ])
        self.assertEqual(manifest["entrypoints"], {
            "workflow": str(self.destination / "bin/kent-project-memory"),
            "mcp_call": str(self.destination / "bin/kent-mcp-call"),
            "mcp_list": str(self.destination / "bin/kent-mcp-list"),
        })
        self.assertEqual(manifest["enrollment_directory"], str(self.destination / "enrollments"))
        self.assertTrue(manifest["enrollment_required"])
        check = self.fixture_cli("--check", isolated_path=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertEqual(json.loads(check.stdout), {
            **{key: value for key, value in manifest.items() if key != "installed"}, "verified": True,
        })
        self.assertEqual(list(self.kent.iterdir()), [])
        applied = self.fixture_cli("--apply", isolated_path=True)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(json.loads(applied.stdout), {**manifest, "installed": True})
        for relative, (_, sha, mode) in self.FILES.items():
            path = self.destination / relative
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), sha)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), int(mode, 8))

    def test_existing_historical_runtime_preserves_enrollment_and_public_state(self):
        fixture_bin = self.destination / "bin"
        fixture_bin.mkdir(parents=True, mode=0o700)
        self.destination.chmod(0o700)
        for relative, (source, sha, mode) in self.FILES.items():
            raw = (ROOT / source).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), sha)
            path = self.destination / relative
            path.write_bytes(raw)
            path.chmod(int(mode, 8))
        self.assertEqual({item.name for item in fixture_bin.iterdir()}, {
            Path(item).name for item in self.FILES
        })
        enrollments = self.destination / "enrollments"
        enrollments.mkdir(mode=0o700)
        enrollment = enrollments / "existing.json"
        enrollment.write_bytes(b"existing enrollment")
        enrollment.chmod(0o600)
        public = self.kent / "bin"
        public.mkdir()
        (public / "kent-project-memory").symlink_to("public-facade")
        before = {path: path.lstat() for path in [
            enrollment, fixture_bin, enrollments, public, public / "kent-project-memory",
            *(self.destination / relative for relative in self.FILES),
        ]}
        result = self.fixture_cli("--apply", isolated_path=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["installed"])
        self.assertEqual({path: path.lstat().st_ino for path in before}, {
            path: info.st_ino for path, info in before.items()
        })
        self.assertEqual(enrollment.read_bytes(), b"existing enrollment")
        self.assertEqual(os.readlink(public / "kent-project-memory"), "public-facade")

    def test_each_source_drift_returns_no_installation_success(self):
        fixture = self.root / "fixture-source"
        fixture_installer = fixture / "scripts/install-ordinary-r2"
        fixture_installer.parent.mkdir(parents=True)
        fixture_installer.write_bytes(INSTALLER.read_bytes())
        paths = []
        for source, _, _ in self.FILES.values():
            path = fixture / source
            path.parent.mkdir(parents=True, exist_ok=True)
            raw = (ROOT / source).read_bytes()
            path.write_bytes(raw)
            path.chmod(0o600)
            paths.append((path, raw))

        # Both inputs that used to be transformed now participate directly
        # in the same fail-closed source check as the three shared inputs.
        for path, raw in paths:
            for kind in ("drift", "unsafe mode", "symlink", "hardlink", "missing"):
                with self.subTest(path=path.relative_to(fixture), kind=kind):
                    other = self.root / "source-target"
                    other.write_bytes(raw)
                    if kind == "drift":
                        path.write_bytes(raw + b"\n")
                    elif kind == "unsafe mode":
                        path.chmod(0o622)
                    else:
                        path.unlink()
                        if kind == "symlink":
                            path.symlink_to(other)
                        elif kind == "hardlink":
                            os.link(other, path)
                    result = subprocess.run(
                        [sys.executable, str(fixture_installer), "--apply"],
                        env={**os.environ, "HOME": str(self.root)},
                        text=True, capture_output=True, check=False,
                    )
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertEqual(result.stdout, "")
                    self.assertIn("source input" if kind != "drift" else "source preimage", result.stderr)
                    self.assertEqual(list(self.kent.iterdir()), [])
                    path.unlink(missing_ok=True)
                    other.unlink()
                    path.write_bytes(raw)
                    path.chmod(0o600)

    def test_final_fsync_failure_preserves_published_children(self):
        real_sync = os.fsync
        foreign = {
            self.destination / "enrollments/external.json": b"enrolled by another owner",
            self.destination / "bin/external": b"not installer-owned",
        }
        inodes = {}

        def fail_at_destination(fd):
            if self.destination.is_dir() and os.path.samestat(os.fstat(fd), self.destination.stat()):
                for path, body in foreign.items():
                    path.write_bytes(body)
                    inodes[path] = path.stat().st_ino
                raise OSError("fixture final fsync failure")
            real_sync(fd)

        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(os, "fsync", side_effect=fail_at_destination),
            patch.object(Path, "home", return_value=self.root),
            patch.object(sys, "argv", [str(INSTALLER), "--apply"]),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            self.assertEqual(self.installer["main"](), 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("fixture final fsync failure; inspect retained installation state", stderr.getvalue())
        for path, body in foreign.items():
            self.assertEqual(path.read_bytes(), body)
            self.assertEqual(path.stat().st_ino, inodes[path])

    def test_stage_fsync_failure_preserves_stage_and_creates_no_destination(self):
        outputs, _ = self.installer["build_files"](ROOT)

        def fail_stage_sync(_fd):
            stage, = self.kent.iterdir()
            (stage / "enrollments/foreign").write_bytes(b"preserve")
            raise OSError("fixture stage fsync failure")

        with patch.object(os, "fsync", side_effect=fail_stage_sync):
            with self.assertRaisesRegex(ValueError, "fixture stage fsync failure; inspect retained installation state"):
                self.installer["install"](self.destination, outputs)
        self.assertFalse(self.destination.exists())
        stage, = self.kent.iterdir()
        self.assertEqual((stage / "enrollments/foreign").read_bytes(), b"preserve")

    def test_stage_write_failure_leaves_destination_absent(self):
        outputs, _ = self.installer["build_files"](ROOT)
        real_open = os.open

        def fail_output_open(path, flags, mode=0o777, *, dir_fd=None):
            if flags & os.O_WRONLY and path == "kent-mcp-call":
                raise OSError("fixture write failure")
            return real_open(path, flags, mode, dir_fd=dir_fd)

        with patch.object(os, "open", side_effect=fail_output_open):
            with self.assertRaisesRegex(ValueError, "fixture write failure; inspect retained installation state"):
                self.installer["install"](self.destination, outputs)
        self.assertFalse(self.destination.exists())
        stage, = self.kent.iterdir()
        self.assertEqual((stage / "bin/kent-project-memory").read_bytes(), outputs["bin/kent-project-memory"])

    def test_mkdir_contender_keeps_its_destination_and_enrollment(self):
        outputs, _ = self.installer["build_files"](ROOT)
        real_mkdir = os.mkdir
        foreign = self.destination / "enrollments/external.json"

        def mkdir_with_contender(path, mode=0o777, *, dir_fd=None):
            if path == self.destination.name:
                real_mkdir(self.destination, 0o700)
                real_mkdir(foreign.parent, 0o700)
                foreign.write_bytes(b"another installer")
            return real_mkdir(path, mode, dir_fd=dir_fd)

        with patch.object(os, "mkdir", side_effect=mkdir_with_contender):
            with self.assertRaisesRegex(ValueError, "destination appeared during installation"):
                self.installer["install"](self.destination, outputs)
        self.assertEqual(list(self.destination.iterdir()), [foreign.parent])
        self.assertEqual(foreign.read_bytes(), b"another installer")

    def test_each_promotion_failure_preserves_published_and_staged_data(self):
        for slot in ("bin", "enrollments"):
            with self.subTest(slot=slot):
                with tempfile.TemporaryDirectory(dir=self.kent) as fixture:
                    destination = Path(fixture) / self.destination.name
                    outputs, _ = self.installer["build_files"](ROOT)
                    promote = self.installer["exclusive_rename"]()

                    def fail_promotion(entry, stage_fd, target_fd):
                        if entry == slot:
                            stage, = destination.parent.glob(".ordinary-r2-stage-*")
                            (stage / entry / "foreign").write_bytes(b"staged content")
                            raise OSError(f"fixture {entry} promotion failure")
                        promote(entry, stage_fd, target_fd)

                    with patch.dict(self.installer, {"exclusive_rename": lambda: fail_promotion}):
                        with self.assertRaisesRegex(ValueError, f"fixture {slot} promotion failure"):
                            self.installer["install"](destination, outputs)
                    stage, = destination.parent.glob(".ordinary-r2-stage-*")
                    self.assertEqual((stage / slot / "foreign").read_bytes(), b"staged content")
                    expected_entries = {"bin"} if slot == "enrollments" else set()
                    self.assertEqual({path.name for path in destination.iterdir()}, expected_entries)
                    inventory = {path.relative_to(destination) for path in destination.rglob("*")}
                    with self.assertRaisesRegex(ValueError, "unknown entries"):
                        self.installer["install"](destination, outputs)
                    self.assertEqual({path.relative_to(destination) for path in destination.rglob("*")}, inventory)

    def test_swapped_reservation_preserves_foreign_inode_after_each_promotion_check(self):
        for slot in ("bin", "enrollments"):
            with self.subTest(slot=slot):
                with tempfile.TemporaryDirectory(dir=self.kent) as fixture:
                    destination = Path(fixture) / self.destination.name
                    displaced = destination.with_name("displaced-reservation")
                    outputs, _ = self.installer["build_files"](ROOT)
                    promote = self.installer["exclusive_rename"]()
                    foreign_inode = None

                    def swap_reservation(entry, stage_fd, target_fd):
                        nonlocal foreign_inode
                        if entry == slot:
                            destination.rename(displaced)
                            destination.mkdir(mode=0o700)
                            foreign_inode = destination.stat().st_ino
                            (destination / "sentinel").write_bytes(b"preserve")
                        promote(entry, stage_fd, target_fd)

                    with patch.dict(self.installer, {"exclusive_rename": lambda: swap_reservation}):
                        with self.assertRaisesRegex(ValueError, "directory changed"):
                            self.installer["install"](destination, outputs)
                    self.assertEqual(destination.stat().st_ino, foreign_inode)
                    self.assertEqual(list(destination.iterdir()), [destination / "sentinel"])
                    self.assertEqual((destination / "sentinel").read_bytes(), b"preserve")

    def test_empty_foreign_target_slot_is_not_replaced(self):
        for slot in ("bin", "enrollments"):
            with self.subTest(slot=slot):
                with tempfile.TemporaryDirectory(dir=self.kent) as fixture:
                    destination = Path(fixture) / self.destination.name
                    occupied = destination / slot
                    outputs, _ = self.installer["build_files"](ROOT)
                    promote = self.installer["exclusive_rename"]()
                    foreign_inode = None

                    def add_foreign_slot(entry, stage_fd, target_fd):
                        nonlocal foreign_inode
                        if entry == slot:
                            occupied.mkdir(mode=0o700)
                            foreign_inode = occupied.stat().st_ino
                        promote(entry, stage_fd, target_fd)

                    with patch.dict(self.installer, {"exclusive_rename": lambda: add_foreign_slot}):
                        with self.assertRaises(ValueError) as failure:
                            self.installer["install"](destination, outputs)
                    self.assertIsInstance(failure.exception.__cause__, FileExistsError)
                    self.assertEqual(occupied.stat().st_ino, foreign_inode)
                    self.assertEqual(list(occupied.iterdir()), [])

    def test_installs_idempotently_only_in_disposable_home_and_refuses_drift(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve() / "home"
            home.mkdir(mode=0o700)
            kent = home / ".kent"
            kent.mkdir(mode=0o700)
            env = {**os.environ, "HOME": str(home)}

            checked = subprocess.run(
                [sys.executable, str(INSTALLER), "--check"],
                env=env, text=True, capture_output=True, check=False,
            )
            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertTrue(json.loads(checked.stdout)["verified"])
            self.assertFalse((kent / "ordinary-r2").exists())

            first = subprocess.run(
                [sys.executable, str(INSTALLER), "--apply"],
                env=env, text=True, capture_output=True, check=False,
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            manifest = json.loads(first.stdout)
            destination = kent / "ordinary-r2"
            self.assertEqual(destination.stat().st_mode & 0o777, 0o700)
            self.assertEqual(sorted(path.name for path in (destination / "bin").iterdir()),
                             ["kent-mcp-call", "kent-mcp-list",
                              "kent-project-memory", "mcp-common.sh", "profile_source.py"])
            self.assertEqual(list((destination / "enrollments").iterdir()), [])
            self.assertFalse((kent / "bin").exists())
            self.assertEqual(manifest["effects"], {
                "public_aliases_changed": False,
                "primary_workspaces_changed": False,
                "project_profiles_changed": False,
                "r2_data_changed": False,
            })

            second = subprocess.run(
                [sys.executable, str(INSTALLER), "--apply"],
                env=env, text=True, capture_output=True, check=False,
            )
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(json.loads(second.stdout)["files"], manifest["files"])

            target = destination / "bin/kent-project-memory"
            original = target.read_bytes()
            target.write_bytes(original + b"\n# unexpected local change\n")
            refused = subprocess.run(
                [sys.executable, str(INSTALLER), "--apply"],
                env=env, text=True, capture_output=True, check=False,
            )
            self.assertEqual(refused.returncode, 2)
            self.assertIn("destination differs", refused.stderr)
            self.assertEqual(target.read_bytes(), original + b"\n# unexpected local change\n")


class OrdinaryMcpWireTests(unittest.TestCase):
    COMMON = ROOT / "adapters/ordinary-r2/mcp-common.sh"
    INVOCATION = "b29333a1-a7d5-41ad-9be3-038a17fa4d96"
    OWNER = "a" * 64

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        fixture = Path(directory.name)
        self.reply = fixture / "reply"
        self.helper = fixture / "fixture-adapter"
        self.helper.write_text(
            "#!/bin/sh\n"
            "IFS= read -r request || exit 2\n"
            'cat "$MCP_WIRE_REPLY"\n'
            'exit "$MCP_WIRE_EXIT"\n'
        )
        self.helper.chmod(0o700)

    def wire(self, reply, *, begin=False, helper_status=0):
        self.reply.write_bytes(reply)
        setup = """
source "$1"
fixture_adapter="$2"
mcp_memory_adapter() { printf '%s\\n' "$fixture_adapter"; }
"""
        if begin:
            operation = """
mcp_workspace_path=/fixture
mcp_binding_ref_json=''
mcp_standalone_binding_json=''
mcp_begin_invocation "$3" "$4" '{}' || exit $?
printf '%s\\n' "$mcp_owner_token"
"""
        else:
            operation = """mcp_memory_send_request '{}'"""
        return subprocess.run(
            ["bash", "-c", setup + operation, "_", str(self.COMMON), str(self.helper), self.INVOCATION, "d" * 64],
            env={**os.environ, "MCP_WIRE_REPLY": str(self.reply), "MCP_WIRE_EXIT": str(helper_status)},
            capture_output=True, timeout=15,
        )

    @staticmethod
    def response(**result):
        return json.dumps({"schema": "r2-mcp-response-v1", "result": result}, separators=(",", ":")).encode()

    def test_raw_response_boundary(self):
        valid = self.response(state="unknown")
        maximum = valid + b" " * (65536 - len(valid))
        for label, reply, status in (
            ("ordinary", valid, 0),
            ("exact limit", maximum, 0),
            ("exact limit plus LF", maximum + b"\n", 0),
            ("extra whitespace", maximum + b" \n", 2),
            ("extra newline", maximum + b"\n\n", 2),
            ("NUL", b"\0" + valid, 2),
            ("invalid UTF-8", self.response(value="x").replace(b'"x"', b'"\xff"'), 2),
            ("stream", valid + b"\n" + valid, 2),
            ("trailing primitive", valid + b"\n1", 2),
            ("duplicate key", valid.replace(b'"state"', b'"state":"finished","state"'), 2),
            ("overflowing exponent", self.response(value="x").replace(b'"x"', b"1e999"), 2),
        ):
            with self.subTest(label=label):
                result = self.wire(reply)
                self.assertEqual(result.returncode, status, result.stderr)
                if status == 0:
                    self.assertEqual(json.loads(result.stdout), {"schema": "r2-mcp-response-v1",
                                                                "result": {"state": "unknown"}})
                else:
                    self.assertEqual(result.stdout, b"")
                    self.assertIn(b"mcp_project_memory_invalid_response:", result.stderr)
                    self.assertNotIn(b"1e999", result.stderr)

        failed = self.wire(valid, helper_status=7)
        self.assertEqual(failed.returncode, 7)
        self.assertEqual(failed.stdout, b"")

    def test_begin_requires_one_unambiguous_state_and_owner(self):
        started = self.response(state="started", owner_token=self.OWNER)
        unknown = self.response(state="unknown")
        finished = self.response(state="finished")
        for label, reply, status in (
            ("started", started, 0),
            ("finished", finished, 4),
            ("unknown", unknown, 5),
            ("several results", unknown + b"\n" + finished, 2),
            ("duplicate grant", started + b"\n" + started, 2),
            ("missing owner", self.response(state="started"), 2),
            ("spurious owner", self.response(state="unknown", owner_token=self.OWNER), 2),
            ("unrecognized state", self.response(state="invalid"), 2),
        ):
            with self.subTest(label=label):
                result = self.wire(reply, begin=True)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual(result.stdout, self.OWNER.encode() + b"\n" if status == 0 else b"")
                if status:
                    self.assertIn(b"read-invocation " + self.INVOCATION.encode(), result.stderr)


class OrdinaryMcpContextTests(unittest.TestCase):
    INVOCATION = OrdinaryMcpWireTests.INVOCATION
    OWNER = OrdinaryMcpWireTests.OWNER

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fixture = Path(directory.name).resolve()
        self.home = self.fixture / "home"
        self.workspace = self.fixture / "workspace"
        self.bin = self.home / ".kent/bin"
        self.runtime = self.fixture / "runtime"
        for path in (self.bin, self.workspace, self.runtime):
            path.mkdir(parents=True)
        self.call = self.runtime / "kent-mcp-call"
        self.call.write_bytes((ROOT / "adapters/mcp/kent-mcp-call").read_bytes())
        self.call.chmod(0o700)
        self.list = self.runtime / "kent-mcp-list"
        self.list.write_bytes((ROOT / "adapters/mcp/kent-mcp-list").read_bytes())
        self.list.chmod(0o700)
        (self.runtime / "mcp-common.sh").write_bytes(OrdinaryMcpWireTests.COMMON.read_bytes())
        self.policy_a, self.launcher_a, self.context_a = self.settings("a", "read-only")
        self.policy_b, self.launcher_b, self.context_b = self.settings("b", "blocked")
        self.executable(self.bin / "mcporter", 'printf "%s\\n" "$@" >"$FIXTURE/transport"\n'
                        'echo call >>"$FIXTURE/transport-count"\n'
                        'echo fixture-private-output\n')
        helper = self.home / ".kent/ordinary-r2/bin/kent-project-memory"
        helper.parent.mkdir(parents=True)
        helper.write_text(f"""#!{sys.executable}
import json
import os
from pathlib import Path
import sys

root = Path(os.environ["FIXTURE"])
request = json.loads(sys.stdin.buffer.readline())
operation = request["operation"]
trace = root / "trace"
past = [json.loads(line) for line in trace.read_text().splitlines()] if trace.exists() else []
with trace.open("a") as output:
    print(json.dumps(request), file=output)
if operation == "resolve-mcp":
    number = 1 + sum(row["operation"] == operation for row in past)
    event = f"resolve-{{number}}"
    result = json.loads((root / (event if number == 1 else "resolve-2")).read_text())
elif operation == "begin-invocation":
    event = "begin"
    result = {{"state": "started", "owner_token": {self.OWNER!r}}}
elif operation == "finish-invocation":
    event = "finish"
    result = {{"state": "finished"}}
else:
    raise SystemExit(9)
change = root / (event + "-change")
if change.is_file():
    with Path(change.read_text()).open("a") as target:
        target.write("\\n# Updated fixture\\n")
create = root / (event + "-create")
if create.is_file():
    target = Path(create.read_text())
    target.write_text("#!/bin/sh\\necho blocked\\n")
    target.chmod(0o700)
if (root / (event + "-bad")).is_file():
    print("fixture-private-malformed-reply")
else:
    print(json.dumps({{"schema": "r2-mcp-response-v1", "result": result}}))
if (root / (event + "-exit")).is_file():
    raise SystemExit(7)
""")
        helper.chmod(0o700)

    @staticmethod
    def executable(path, body):
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o700)

    def settings(self, label, result):
        settings = self.fixture / label
        mcp = settings / ".kent/adapters/mcp"
        mcp.mkdir(parents=True)
        policy, launcher = mcp / "policy", mcp / "custom"
        self.executable(policy, f'echo {label} >>"$FIXTURE/policy-runs"\necho {result}\n')
        self.executable(launcher, "exit 0\n")
        context = {"mode": "r2", "binding_ref": {
            "path": "/fixture/task.json", "sha256": "b" * 64,
        }, "settings_root": str(settings), "settings_project_key": "appsome",
            "settings_mcp_servers": {"custom": ".kent/adapters/mcp/custom"}}
        return policy, launcher, context

    def invoke(self, first, second, *args, target="custom.inspect", ledger=True, listing=False,
               output=("--quiet",), **environ):
        for index, context in enumerate([first, second], start=1):
            (self.fixture / f"resolve-{index}").write_text(json.dumps(context))
        for name in ("trace", "transport", "transport-count", "policy-runs"):
            (self.fixture / name).unlink(missing_ok=True)
        env = {**os.environ, "HOME": str(self.home), "PATH": f"{self.bin}:{os.environ['PATH']}",
               "FIXTURE": str(self.fixture), **environ}
        env.pop("KENT_TASK_ID", None)
        if "--save-raw" in args or listing:
            output = ()
        invocation = ["--invocation-id", self.INVOCATION] if ledger else []
        return subprocess.run(
            [str(self.list if listing else self.call), target, *output, *invocation, *args],
            cwd=self.workspace, env=env, capture_output=True, timeout=20,
        )

    def requests(self):
        return [json.loads(line) for line in (self.fixture / "trace").read_text().splitlines()]

    def assert_operations(self, *operations):
        self.assertEqual([row["operation"] for row in self.requests()], list(operations))

    def assert_no_transport(self):
        self.assertFalse((self.fixture / "transport").exists())
        self.assertFalse((self.workspace / "build/mcp-cache").exists())
        self.assertFalse((self.workspace / ".todo").exists())

    def assert_single_transport(self):
        self.assertEqual((self.fixture / "transport-count").read_text(), "call\n")

    def test_one_context_selects_policy_and_transport(self):
        drift = self.invoke(self.context_a, self.context_b, "--save-raw")
        self.assert_operations("resolve-mcp", "resolve-mcp")
        self.assertEqual(drift.returncode, 2, drift.stderr)
        self.assertEqual(drift.stdout, b"")
        self.assertIn(b"mcp_authorization_changed:", drift.stderr)
        self.assertEqual((self.fixture / "policy-runs").read_text(), "a\n")
        self.assert_no_transport()

        allowed = self.invoke(self.context_a, self.context_a)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertEqual(allowed.stdout, b"")
        self.assert_operations("resolve-mcp", "resolve-mcp", "begin-invocation", "finish-invocation")
        self.assertEqual((self.fixture / "policy-runs").read_text(), "a\n")
        self.assertIn(str(self.launcher_a), (self.fixture / "transport").read_text().splitlines())
        self.assert_single_transport()

        denied = self.invoke(self.context_b, self.context_b)
        self.assertEqual(denied.returncode, 2, denied.stderr)
        self.assertIn(b"mcp_policy_blocked:", denied.stderr)
        self.assert_operations("resolve-mcp")
        self.assert_no_transport()

    def test_authenticated_projection_compares_canonical_values(self):
        matching = {**self.context_a, "settings_mcp_servers": {
            **self.context_a["settings_mcp_servers"], "other": ".kent/adapters/mcp/other",
        }}
        reordered = {**matching, "binding_ref": dict(reversed(list(matching["binding_ref"].items()))),
                     "settings_mcp_servers": dict(reversed(list(matching["settings_mcp_servers"].items())))}
        result = self.invoke(matching, reordered, "--task-locator", "fixture-native-task")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_single_transport()
        self.assertTrue(all(row["task_locator"] == "fixture-native-task" for row in self.requests()))
        for label, changed in (
            ("mode", {**matching, "mode": "legacy"}),
            ("binding", {**matching, "binding_ref": {**matching["binding_ref"], "sha256": "c" * 64}}),
            ("key", {**matching, "settings_project_key": "another-project"}),
            ("declaration omitted", {k: v for k, v in matching.items() if k != "settings_mcp_servers"}),
            ("declaration changed", {**matching, "settings_mcp_servers": {}}),
        ):
            with self.subTest(label=label):
                result = self.invoke(matching, changed)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, b"")
                self.assertIn(b"mcp_authorization_changed:", result.stderr)
                self.assert_operations("resolve-mcp", "resolve-mcp")
                self.assert_no_transport()

    def test_changed_local_inputs_fail_before_ledger_start(self):
        config = self.fixture / "explicit-config.json"
        for path in (self.policy_a, self.launcher_a, config, self.bin / "mcporter"):
            with self.subTest(path=path.name):
                config.write_text("{}")
                (self.fixture / "resolve-2-change").write_text(str(path))
                result = self.invoke(self.context_a, self.context_a, MCP_CONFIG_PATH=str(config))
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, b"")
                self.assertIn(b"mcp_authorization_changed:", result.stderr)
                self.assert_operations("resolve-mcp", "resolve-mcp")
                self.assertEqual((self.fixture / "policy-runs").read_text(), "a\n")
                self.assert_no_transport()

    def test_post_begin_drift_settles_against_original_binding_and_owner(self):
        (self.fixture / "begin-change").write_text(str(self.launcher_a))
        for uncertain in (False, True):
            with self.subTest(uncertain=uncertain):
                if uncertain:
                    (self.fixture / "finish-bad").touch()
                result = self.invoke(self.context_a, self.context_a, "--save-raw")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, b"")
                self.assertIn(b"mcp_authorization_changed:", result.stderr)
                self.assertNotIn(self.OWNER.encode(), result.stderr)
                self.assertNotIn(b"fixture-private", result.stderr)
                self.assertEqual(b"read-invocation " + self.INVOCATION.encode() in result.stderr, uncertain)
                self.assert_operations("resolve-mcp", "resolve-mcp", "begin-invocation", "finish-invocation")
                finished = self.requests()[-1]
                self.assertEqual(finished["binding_ref"], self.context_a["binding_ref"])
                self.assertEqual(finished["invocation_id"], self.INVOCATION)
                self.assertEqual(finished["owner_token"], self.OWNER)
                self.assertEqual(finished["exit_code"], 2)
                self.assertEqual(finished["error_code"], "mcp_authorization_changed")
                self.assertIsNone(finished["object_sha256"])
                self.assert_no_transport()

    def test_uncertain_finish_after_transport_retains_invocation_for_reconciliation(self):
        for failure in ("finish-bad", "finish-exit"):
            marker = self.fixture / failure
            marker.touch()
            for kind, output in (("safe", ("--digest-output",)), ("raw", ()), ("list", ())):
                with self.subTest(failure=failure, kind=kind):
                    listing = kind == "list"
                    result = self.invoke(self.context_a, self.context_a, listing=listing, output=output,
                                         target="custom" if listing else "custom.inspect")
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertEqual(result.stdout, b"")
                    self.assert_single_transport()
                    self.assert_operations(*(["resolve-mcp"] * (1 if listing else 2)),
                                           "begin-invocation", "finish-invocation")
                    self.assertIn(b"read-invocation " + self.INVOCATION.encode(), result.stderr)
                    self.assertIn(b"do not replay", result.stderr)
                    self.assertNotIn(self.OWNER.encode(), result.stderr)
                    self.assertNotIn(b"fixture-private", result.stderr)
            marker.unlink()

    def test_policy_resolution_and_classification_fail_closed(self):
        for label, contents, mode, diagnostic in (
            ("missing required", None, 0, b"mcp_policy_hook_failed:"),
            ("non-executable required", "echo read-only\n", 0o600, b"mcp_policy_hook_failed:"),
            ("execution failure", "echo fixture-private >&2; exit 7\n", 0o700, b"mcp_policy_hook_failed:"),
            ("unknown result", "echo fixture-private\n", 0o700, b"mcp_policy_invalid:"),
            ("NUL in result", "printf 'read-\\000only\\n'\n", 0o700, b"mcp_policy_invalid:"),
            ("policy changes itself", 'echo "#" >>"$0"; echo read-only\n', 0o700,
             b"mcp_authorization_changed:"),
        ):
            with self.subTest(label=label):
                if contents is None:
                    self.policy_a.unlink()
                else:
                    self.executable(self.policy_a, contents)
                    self.policy_a.chmod(mode)
                result = self.invoke(self.context_a, self.context_a)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, b"")
                self.assertIn(diagnostic, result.stderr)
                self.assertNotIn(b"fixture-private", result.stderr)
                self.assert_operations("resolve-mcp")
                self.assert_no_transport()
        for index in (1, 2):
            with self.subTest(malformed_resolution=index):
                malformed = self.fixture / f"resolve-{index}-bad"
                malformed.touch()
                self.executable(self.policy_a, "echo read-only\n")
                result = self.invoke(self.context_a, self.context_a)
                malformed.unlink()
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, b"")
                self.assertNotIn(b"fixture-private", result.stderr)
                self.assert_operations(*(["resolve-mcp"] * index))
                self.assert_no_transport()

    def test_optional_absence_and_empty_required_policy_inherit(self):
        kit = {**self.context_a, "settings_root": str(self.fixture / "kit"),
               "settings_project_key": "kent-engineering-kit", "settings_mcp_servers": {}}
        candidate = self.workspace / ".kent/adapters/mcp/policy"
        candidate.parent.mkdir(parents=True)
        self.executable(self.policy_a, "exit 0\n")
        for context in (kit, self.context_a):
            with self.subTest(project=context["settings_project_key"]):
                result = self.invoke(context, context, target="figma.get_fixture")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assert_single_transport()
        (self.fixture / "resolve-2-create").write_text(str(candidate))
        result = self.invoke(kit, kit, target="figma.get_fixture")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(b"mcp_authorization_changed:", result.stderr)
        self.assert_operations("resolve-mcp", "resolve-mcp")
        self.assert_no_transport()

    def test_legacy_dispatch_also_confirms_context(self):
        legacy = {"mode": "legacy"}
        stable = self.invoke(legacy, legacy, target="figma.get_fixture", ledger=False)
        self.assertEqual(stable.returncode, 0, stable.stderr)
        self.assert_operations("resolve-mcp", "resolve-mcp")
        self.assert_single_transport()
        drift = self.invoke(legacy, self.context_a, target="figma.get_fixture", ledger=False)
        self.assertEqual(drift.returncode, 2, drift.stderr)
        self.assertIn(b"mcp_authorization_changed:", drift.stderr)
        self.assert_operations("resolve-mcp", "resolve-mcp")
        self.assert_no_transport()

    def test_required_appsome_inherit_uses_mobile_policy_and_exact_target(self):
        self.executable(self.policy_a, 'echo a >>"$FIXTURE/policy-runs"\necho inherit\n')
        config = self.fixture / "mobile-config.json"
        config.write_text("{}")
        for action, approval, status in (("tree", (), 0), ("tap_text", (), 2),
                                         ("tap_text", ("--allow-mutate",), 0)):
            with self.subTest(action=action, approval=approval):
                result = self.invoke(self.context_a, self.context_a, "platform=android",
                                     "deviceId=fixture-serial", f"action={action}", *approval,
                                     target="mobile.ui", MCPORTER_CONFIG=str(config))
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual(result.stdout, b"")
                self.assertNotIn(b"fixture-private", result.stderr)
                self.assertEqual((self.fixture / "policy-runs").read_text(), "a\n")
                if status:
                    self.assertIn(b"mutating_mcp_requires_allow:", result.stderr)
                    self.assert_operations("resolve-mcp")
                    self.assert_no_transport()
                else:
                    self.assert_single_transport()
                    self.assertEqual((self.fixture / "transport").read_text().splitlines(), [
                        "--config", str(config), "--root", str(self.workspace), "call", "mobile.ui",
                        "platform=android", "deviceId=fixture-serial", f"action={action}",
                    ])


class KitWorkflowEntryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = _test_project_memory.ProjectMemoryTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def qualified_entry(self, project_key, project_uid):
        fixture = self.fixture
        _installed, primary, native_environment = fixture.native_adapter_fixture()
        memory = {
            "root": str(fixture.root),
            "project_key": project_key,
            "project_uid": project_uid,
            "legacy_task_ids": [],
        }
        fixture.receipt["project_memory"] = memory
        fixture.receipt["project_id"] = STORAGE_PROJECT
        fixture.pin_adapter_receipt()
        fixture.installation_binding["project_id"] = STORAGE_PROJECT
        fixture.installation_binding_path = fixture.installation_binding_path.with_name(f"{STORAGE_PROJECT}.json")
        fixture.write_adapter_binding()

        install = subprocess.run(
            [sys.executable, str(INSTALLER), "--apply"],
            env={**os.environ, "HOME": str(fixture.home)},
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(install.returncode, 0, install.stderr)
        sidecar = fixture.home / ".kent/ordinary-r2/bin/kent-project-memory"
        settings = fixture.root.parent / "external-settings"
        (settings / ".kent").mkdir(parents=True)
        profile_path = settings / ".kent/workflow-profile.toml"
        profile_path.write_text(
            "[project_memory]\n"
            f'root = "{fixture.root}"\n'
            f'project_key = "{project_key}"\n'
            f'project_uid = "{project_uid}"\n'
            'mode = "r2"\n\n'
            "[commands]\n"
            'plan_contract_accept = ".kent/scripts/workflow-plan-contract-accept"\n'
        )
        enrollment_directory = sidecar.parent.parent / "enrollments"
        binding_sha = hashlib.sha256(fixture.installation_binding_path.read_bytes()).hexdigest()
        enrollment = {
            "schema": profile_source.ENROLLMENT_SCHEMA,
            "project_id": STORAGE_PROJECT,
            "primary_workspace_id": "workspace-test",
            "primary_root": str(primary),
            "settings_root": str(settings),
            "v2_binding_sha256": binding_sha,
        }
        enrollment_path = enrollment_directory / f"{STORAGE_PROJECT}.json"
        enrollment_path.write_text(json.dumps(enrollment, sort_keys=True, separators=(",", ":")))
        enrollment_path.chmod(0o600)

        original_kent = fixture.bin / "kent"
        delegated_kent = fixture.bin / "kent-fixture"
        delegated_kent.write_text(original_kent.read_text())
        delegated_kent.chmod(0o700)
        original_kent.write_text(
            f"#!{sys.executable}\n"
            "import json, os, subprocess, sys\n"
            f"delegated = {str(delegated_kent)!r}\n"
            f"primary = {str(primary)!r}\n"
            f"project = {STORAGE_PROJECT!r} if os.environ.get('NATIVE_PREFIX') else {NATIVE_UUID!r}\n"
            "args = sys.argv[1:]\n"
            "if args == ['project', 'workspaces', '--project', primary, "
            "'--offset', '0', '--limit', '100', '--json']:\n"
            "    print(json.dumps({'project_id':project,'offset':0,"
            "      'workspaces':[{'workspace_id':'workspace-test',"
            "      'root_path':primary,'is_default':True}]}))\n"
            "else:\n"
            "    old_args = ['project-test' if arg == project else arg for arg in args]\n"
            "    result = subprocess.run([sys.executable, delegated, *old_args], capture_output=True, text=True)\n"
            "    sys.stdout.write(result.stdout.replace('project-test', project))\n"
            "    sys.stderr.write(result.stderr)\n"
            "    raise SystemExit(result.returncode)\n"
        )
        original_kent.chmod(0o700)

        # The native primary profile is deliberately irrelevant to ordinary
        # storage selection after the private enrollment binds external settings.
        primary_profile = primary / ".kent/workflow-profile.toml"
        primary_profile.write_text("[product]\nordinary_memory = false\n")
        store = ProjectMemory.initialize(
            fixture.root, memory["project_key"], memory["project_uid"],
        )
        env = {**native_environment, "HOME": str(fixture.home)}
        return sidecar, primary, profile_path, store, env

    def test_actual_kit_workflow_entry_uses_external_profile_and_protected_cas(self):
        sidecar, primary, profile_path, store, native_environment = self.qualified_entry(
            "kent-engineering-kit", "bd9ed394-c5df-4eff-9363-6e0616a54f9a",
        )

        def call(operation, *, native=False, environment=None, **fields):
            request = {
                "schema": "r2-workflow-request-v1",
                "operation": operation,
                "workspace_path": str(primary),
                **fields,
            }
            env = native_environment.copy()
            if native:
                env.pop("KENT_TASK_ID", None)
                env.pop("KENT_SESSION_ID", None)
                request["native_context"] = {
                    "task_id": "task-native",
                    "node_id": "node-accept",
                }
            if environment is not None:
                env.update(environment)
            return subprocess.run(
                [sys.executable, str(sidecar), "workflow"],
                input=json.dumps(request), text=True, capture_output=True,
                cwd=primary, env=env, timeout=120,
            )

        wrong_profile = profile_path.read_text().replace(
            'project_uid = "bd9ed394-c5df-4eff-9363-6e0616a54f9a"',
            'project_uid = "519462bf-a544-4a83-a9aa-0f3265bc42c8"',
        )
        profile_path.write_text(wrong_profile)
        refused = call("initialize-task")
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertFalse((store.path / "tasks/OSM-130").exists())

        profile_path.write_text(wrong_profile.replace(
            'project_uid = "519462bf-a544-4a83-a9aa-0f3265bc42c8"',
            'project_uid = "bd9ed394-c5df-4eff-9363-6e0616a54f9a"',
        ))
        initialized = call("initialize-task")
        self.assertEqual(initialized.returncode, 0, initialized.stderr)
        self.assertNotIn("settings_root", json.loads(initialized.stdout)["result"])
        task_binding = store.path / "tasks/OSM-130/task.json"
        task_bytes = task_binding.read_bytes()
        self.assertEqual(json.loads(task_bytes)["external_refs"][0]["project_id"], STORAGE_PROJECT)
        bare = call("resolve-task")
        prefixed = call("resolve-task", environment={"NATIVE_PREFIX": "1"})
        self.assertEqual((bare.returncode, prefixed.returncode), (0, 0), bare.stderr + prefixed.stderr)
        self.assertEqual(json.loads(bare.stdout), json.loads(prefixed.stdout))
        self.assertEqual(json.loads(bare.stdout)["result"]["settings_root"], str(profile_path.parent.parent))
        self.assertEqual(task_binding.read_bytes(), task_bytes)

        first = call(
            "publish", document_key="tasks/OSM-130/plan",
            expected_revision=None, content="R0\n", operation_id="kit-r0",
            provenance=[],
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        r0 = json.loads(first.stdout)["result"]
        second = call(
            "publish", document_key="tasks/OSM-130/plan",
            expected_revision=r0["token"], content="R1\n", operation_id="kit-r1",
            provenance=[],
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        r1 = json.loads(second.stdout)["result"]
        stale = call(
            "publish", document_key="tasks/OSM-130/plan",
            expected_revision=r0["token"], content="stale\n", operation_id="kit-stale",
            provenance=[],
        )
        self.assertEqual(stale.returncode, 2)
        self.assertEqual(Path(r0["path"]).read_text(), "R0\n")
        self.assertEqual(Path(r1["path"]).read_text(), "R1\n")
        head = call("read", document_key="tasks/OSM-130/plan")
        self.assertEqual(head.returncode, 0, head.stderr)
        self.assertEqual(json.loads(head.stdout)["result"], r1)

        profile = profile_path.read_text()
        profile_path.write_text(profile.replace(
            ".kent/scripts/workflow-plan-contract-accept",
            ".kent/scripts/unrelated-script",
        ))
        mutable_selector = call(
            "accept-plan", native=True,
            expected_revision=r1["token"], expected_accepted=None,
            metadata={
                "work_kind": "feature", "authority_refs": ["original:user:1"],
                "plan_kind": "markdown",
            },
        )
        self.assertEqual(mutable_selector.returncode, 0, mutable_selector.stderr)
        self.assertIsNotNone(store.accepted_head("OSM-130"))
        profile_path.write_text(profile)

        control = self.fixture.store.publish(
            "knowledge/control", None, "unrelated project remains\n",
            operation_id="control",
        )
        self.assertEqual(self.fixture.store.read("knowledge/control").token, control.token)

    def test_actual_installed_facade_binds_call_and_list_to_appsome_settings(self):
        sidecar, primary, profile, store, env = self.qualified_entry("appsome", "project-a")
        init = subprocess.run(
            [str(sidecar), "workflow"], cwd=primary, env=env,
            input=json.dumps({
                "schema": "r2-workflow-request-v1", "operation": "initialize-task", "workspace_path": str(primary),
            }),
            text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(init.returncode, 0, init.stderr + init.stdout)
        settings_root = profile.parent.parent
        launcher_relative = ".kent/adapters/mcp/design-provider"
        launcher = settings_root / launcher_relative
        launcher.parent.mkdir(parents=True)
        launcher.write_text("#!/bin/sh\nexit 0\n")
        launcher.chmod(0o700)
        policy = launcher.with_name("policy")
        policy.write_text("#!/bin/sh\necho read-only\n")
        policy.chmod(0o700)
        workspace_policy = primary / ".kent/adapters/mcp/policy"
        workspace_policy.parent.mkdir(parents=True)
        workspace_policy.write_text("#!/bin/sh\necho read-only\n")
        workspace_policy.chmod(0o700)
        decoy = workspace_policy.parent / "figma-api-server.sh"
        decoy.write_text("#!/bin/sh\nexit 0\n")
        decoy.chmod(0o700)

        args_log = self.fixture.home / "mcporter-arguments"
        fake_transport = self.fixture.bin / "mcporter"
        fake_transport.write_text(
            f"#!{sys.executable}\n"
            "from pathlib import Path\n"
            "import json, sys\n"
            f"with Path({str(args_log)!r}).open('a') as stream:\n"
            "    stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "print('{\"result\":\"fixture-response\"}')\n"
        )
        fake_transport.chmod(0o700)
        original_profile = profile.read_text()

        def invoke(command, *args):
            invocation = store.new_invocation("OSM-130")["invocation_id"]
            result = subprocess.run(
                [str(sidecar.with_name(command)), *args, "--invocation-id", invocation],
                cwd=primary, env=env, text=True, capture_output=True, timeout=60,
            )
            return result, invocation

        profile.write_text(original_profile + f'\n[mcp_servers]\n"figma-api" = "{launcher_relative}"\n')
        called, call_id = invoke("kent-mcp-call", "figma-api.inspect", "credential=fixture-private", "--quiet")
        self.assertEqual((called.returncode, called.stdout), (0, ""), called.stderr)
        call_receipt = store.read_invocation("OSM-130", call_id)
        self.assertEqual(call_receipt["state"], "finished")
        self.assertNotIn("fixture-private", json.dumps(call_receipt))
        self.assertNotIn("fixture-response", json.dumps(call_receipt))

        profile.write_text(original_profile + f'\n[adapters]\nfigma_api_server = "{launcher_relative}"\n')
        listed, list_id = invoke("kent-mcp-list", "figma-api", "--schema")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(json.loads(listed.stdout), {"result": "fixture-response"})
        self.assertEqual(store.read_invocation("OSM-130", list_id)["state"], "finished")
        logs = [json.loads(line) for line in args_log.read_text().splitlines()]
        self.assertEqual([line[:3] for line in logs], [
            ["call", "--stdio", str(launcher)], ["list", "--stdio", str(launcher)],
        ])

        policy.unlink()
        blocked, _ = invoke("kent-mcp-call", "figma-api.inspect", "--quiet")
        self.assertEqual((blocked.returncode, blocked.stdout), (2, ""), blocked.stderr)
        self.assertIn("mcp_policy_hook_failed", blocked.stderr)
        profile.write_text(original_profile)
        refused, _ = invoke("kent-mcp-list", "figma-api", "--schema")
        self.assertEqual((refused.returncode, refused.stdout), (2, ""), refused.stderr)
        self.assertIn("authoritative Appsome Figma launcher missing", refused.stderr)
        self.assertEqual(len(args_log.read_text().splitlines()), 2)


if __name__ == "__main__":
    unittest.main()
