from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from tests.test_workflowkit import (
    create_work_kind_procedures,
    load_generator,
    schema4_profile_contents,
)
from workflowkit.profile import ProjectProfile


ROOT = Path(__file__).resolve().parents[1]
PROFILE = ".kent/workflow-profile.toml"
ANDROID = ".kent/adapters/android/android-tools"
AUDIT = ".kent/adapters/mobile/mobile-evidence-audit.sh"
JIRA = ".kent/adapters/jira/jira-api.sh"
SENTRY = ".kent/adapters/sentry/sentry-issues.sh"
LEGACY_PATHS = {
    "android_apk_install": ".kent/adapters/mobile/android-apk-install-preserve",
    "android_tools": ANDROID,
    "mobile_resource_lock": ".kent/adapters/mobile/emulator-resource-lock.sh",
    "resource_lease": ".kent/adapters/mobile/resource-lease-client",
}
SIBLINGS = (
    "android-tools.project-owned",
    "android_tools_custody.py",
    "android_tools_evidence.py",
    "android_tools_native.py",
)
LAUNCHER = b"#!/bin/sh\nexit 0\n"
REFUSAL = "retired Kit-managed Android adapter"


def put_file(root, relative, content=LAUNCHER, *, mode=0o751):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    path.chmod(mode)
    return path


def snapshot(root):
    entries = {}
    for path in root.rglob("*"):
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            content = os.readlink(path)
        elif stat.S_ISREG(mode):
            content = path.read_bytes()
        else:
            content = None
        entries[path.relative_to(root)] = (mode, content)
    return entries


class AdapterProfileFixture(unittest.TestCase):
    def fixture(self, schema, adapters, managed, *, commands=None, optional=()):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        create_work_kind_procedures(root)
        contents = (
            schema4_profile_contents()
            if schema == 4
            else (ROOT / "contracts/project-profile.example.toml").read_text()
        )
        required = [key for key in adapters if key not in optional]
        contents = contents.replace(
            "required_adapters = []", f"required_adapters = {json.dumps(required)}", 1,
        ).replace(
            "kit_managed_adapters = []", f"kit_managed_adapters = {json.dumps(managed)}", 1,
        )
        for key, relative in (commands or {}).items():
            if key == "dispatch":
                contents = contents.replace(
                    'dispatch = ".kent/scripts/workflow-verification-dispatch"',
                    f'dispatch = "{relative}"',
                    1,
                )
            else:
                contents = contents.replace("[commands]\n", f'[commands]\n{key} = "{relative}"\n', 1)
        contents += "\n[adapters]\n" + "".join(f'{key} = "{path}"\n' for key, path in adapters.items())
        (root / PROFILE).write_text(contents)
        # The schema-4 sync validator treats every other command as project-owned.
        if schema == 4:
            for key, relative in tomllib.loads(contents)["commands"].items():
                if relative and key != "dispatch" and key not in (commands or {}):
                    put_file(root, relative)
        return root

    def run_sync(self, root, update):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "scripts/sync-project-adapters"),
             "--project", str(root), *(["--update"] if update else [])],
            capture_output=True, text=True, check=False, timeout=15,
        )

    def assert_refused(self, root, update, error):
        before = snapshot(root)
        result = self.run_sync(root, update)
        self.assertEqual(snapshot(root), before)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(error, result.stderr)
        self.assertEqual(result.stdout, "")
        return result.stderr


class AndroidAdapterSyncTests(AdapterProfileFixture):
    def test_retired_managed_adapter_is_refused_before_any_write(self):
        for schema in (3, 4):
            for key, path in LEGACY_PATHS.items():
                for exists in (False, True):
                    for update in (False, True):
                        with self.subTest(schema=schema, key=key, exists=exists, update=update):
                            root = self.fixture(
                                schema, {key: path, "jira_api": JIRA, "sentry_issues": SENTRY},
                                [key, "jira_api", "sentry_issues"],
                            )
                            put_file(root, JIRA, (ROOT / "templates/project/jira-api.sh").read_bytes())
                            if exists:
                                put_file(root, path)
                                if key == "android_tools":
                                    marker = f"sha256:{hashlib.sha256(LAUNCHER).hexdigest()}\n".encode()
                                    put_file(root, f"{path}.project-owned", marker, mode=0o600)
                            stderr = self.assert_refused(root, update, REFUSAL)
                            self.assertIn(key, stderr)

    def test_retired_diagnostic_lists_all_keys_before_template_drift(self):
        root = self.fixture(
            4, {"jira_api": JIRA, **LEGACY_PATHS}, ["jira_api", *reversed(LEGACY_PATHS)],
        )
        put_file(root, JIRA, b"existing owner bytes\n")
        for update in (False, True):
            stderr = self.assert_refused(root, update, REFUSAL)
            offsets = [stderr.index(key) for key in sorted(LEGACY_PATHS)]
            self.assertEqual(offsets, sorted(offsets))
            self.assertIn("kit_managed_adapters", stderr)
            self.assertIn("project-owned", stderr)

    def test_owned_executables_preserved_during_upgrade_and_resync(self):
        for schema in (3, 4):
            for keep_siblings in (False, True):
                with self.subTest(schema=schema, keep_siblings=keep_siblings):
                    root = self.fixture(
                        schema, {**LEGACY_PATHS, "mobile_evidence_audit": AUDIT},
                        [*LEGACY_PATHS, "mobile_evidence_audit"],
                    )
                    for path in LEGACY_PATHS.values():
                        put_file(root, path)
                    put_file(root, ".kent/runtime/retained/receipt.json", b'{"fixture":true}', mode=0o600)
                    if keep_siblings:
                        for name in SIBLINGS[:-1]:
                            put_file(root, (root / ANDROID).with_name(name), b"retained bytes\n", mode=0o600)
                        (root / ANDROID).with_name(SIBLINGS[-1]).symlink_to("retired-local-reader")
                    for update in (False, True):
                        self.assert_refused(root, update, REFUSAL)
                    profile_path = root / PROFILE
                    contents = profile_path.read_text().splitlines(keepends=True)
                    profile_path.write_text("".join(
                        'kit_managed_adapters = ["mobile_evidence_audit"]\n'
                        if line.startswith("kit_managed_adapters = ") else
                        line.replace('"android_apk_install", ', "", 1)
                        if line.startswith("required_adapters = ") else line
                        for line in contents
                    ))
                    old_paths = {
                        path: data for path, data in snapshot(root).items()
                        if path.parts[:2] in {(".kent", "adapters"), (".kent", "runtime")}
                    }
                    for update, status in ((False, "created"), (True, "unchanged"), (False, "unchanged")):
                        result = self.run_sync(root, update)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        statuses = {item["adapter"]: item["status"] for item in json.loads(result.stdout)["adapters"]}
                        self.assertEqual(statuses, {
                            **dict.fromkeys(LEGACY_PATHS, "project-owned"),
                            "mobile_evidence_audit": status,
                        })
                        after = snapshot(root)
                        self.assertEqual({path: after[path] for path in old_paths}, old_paths)
                        self.assertEqual((root / AUDIT).read_bytes(),
                                         (ROOT / "templates/project/mobile-evidence-audit.sh").read_bytes())

    def test_declared_adapter_collisions(self):
        for schema, owned, managed in (
            (3, ANDROID, ANDROID),
            (3, ANDROID, ".kent/adapters//android/./android-tools"),
            (4, ANDROID, ANDROID),
            (3, ANDROID, ANDROID.upper()),
            (4, ANDROID, ANDROID.upper()),
            (3, ANDROID + "-\u00e9", ANDROID + "-e\u0301"),
            (4, ANDROID + "-\u00e9", ANDROID + "-e\u0301"),
        ):
            for update in (False, True):
                with self.subTest(schema=schema, managed=managed, update=update):
                    root = self.fixture(schema, {"android_tools": owned, "jira_api": managed}, ["jira_api"])
                    put_file(root, owned)
                    stderr = self.assert_refused(root, update, "aliases" if schema == 4 and owned == managed
                                                  else "target collision")
                    for key in ("android_tools", "jira_api"):
                        self.assertIn(key, stderr)

    def test_managed_targets_cannot_create_or_overwrite_reserved_siblings(self):
        for schema in (3, 4):
            for name in SIBLINGS:
                for exists in (False, True):
                    for update in (False, True):
                        with self.subTest(schema=schema, name=name, exists=exists, update=update):
                            sibling = str(Path(ANDROID).with_name(name))
                            root = self.fixture(schema, {"android_tools": ANDROID, "jira_api": sibling}, ["jira_api"])
                            put_file(root, ANDROID)
                            if exists:
                                put_file(root, sibling, b"retained bytes\n", mode=0o600)
                            self.assertIn(name, self.assert_refused(root, update, "target collision"))

    def test_managed_parent_component_refused_before_existing_or_new_final_target(self):
        sibling = Path(ANDROID).with_name("android_tools_native.py")
        final = sibling.with_name("unrelated")
        for exists in (False, True):
            for update in (False, True):
                with self.subTest(exists=exists, update=update):
                    root = self.fixture(
                        3, {"android_tools": ANDROID, "jira_api": str(sibling / ".." / final.name)}, ["jira_api"],
                    )
                    put_file(root, ANDROID)
                    if exists:
                        put_file(root, final, b"existing bytes\n", mode=0o640)
                    self.assert_refused(root, update, "..")
                    self.assertFalse((root / sibling).exists())

    def test_managed_command_cannot_override_project_owned_adapter(self):
        for schema, commands in (
            (3, {"branch_identity": ANDROID}),
            (4, {"dispatch": ANDROID.upper()}),
        ):
            for update in (False, True):
                with self.subTest(schema=schema, update=update):
                    root = self.fixture(schema, {"android_tools": ANDROID}, [], commands=commands)
                    put_file(root, ANDROID)
                    stderr = self.assert_refused(root, update, "target collision")
                    self.assertIn(next(iter(commands)), stderr)
                    self.assertIn("android_tools", stderr)

    def test_optional_project_owned_path_is_reserved(self):
        keys = {"android_apk_install": LEGACY_PATHS["android_apk_install"], "jira_api": JIRA}
        for schema in (3, 4):
            with self.subTest(schema=schema):
                keys["jira_api"] = keys["android_apk_install"].upper()
                root = self.fixture(schema, keys, ["jira_api"], optional=("android_apk_install",))
                put_file(root, keys["android_apk_install"])
                self.assertIn("android_apk_install", self.assert_refused(root, True, "target collision"))

    def test_already_matching_managed_hard_link_leaves_owner_mode_intact(self):
        for schema in (3, 4):
            for update in (False, True):
                with self.subTest(schema=schema, update=update):
                    root = self.fixture(schema, {"android_tools": ANDROID, "jira_api": JIRA}, ["jira_api"])
                    owned = put_file(root, ANDROID, (ROOT / "templates/project/jira-api.sh").read_bytes())
                    (root / JIRA).parent.mkdir(parents=True)
                    os.link(owned, root / JIRA)
                    self.assert_refused(root, update, "hard link")

    def test_prospective_write_collisions_and_profile_reservation(self):
        for adapters in (
            {"jira_api": JIRA, "sentry_issues": JIRA},
            {"jira_api": JIRA, "sentry_issues": f"{JIRA}/child"},
            {"jira_api": PROFILE},
        ):
            for update in (False, True):
                with self.subTest(adapters=adapters, update=update):
                    root = self.fixture(3, adapters, list(adapters))
                    self.assert_refused(root, update, "target collision")

    def test_schema3_read_only_aliases_and_ordinary_writes(self):
        root = self.fixture(
            3, {"android_tools": ANDROID, "another_owned": ANDROID, "jira_api": JIRA}, ["jira_api"],
        )
        owned = put_file(root, ANDROID)
        result = self.run_sync(root, False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(owned.read_bytes(), LAUNCHER)
        self.assertEqual(stat.S_IMODE(owned.stat().st_mode), 0o751)
        self.assertEqual((root / JIRA).read_bytes(), (ROOT / "templates/project/jira-api.sh").read_bytes())


class AndroidWorkflowAdmissionTests(AdapterProfileFixture):
    kinds = ("delivery", "canary", "smoke-lab")

    def generator_fixture(self, schema, *, exists):
        path = LEGACY_PATHS["resource_lease"]
        root = self.fixture(schema, {"resource_lease": path}, ["resource_lease"])
        commands = tomllib.loads((root / PROFILE).read_text())["commands"]
        for relative in filter(None, commands.values()):
            put_file(root, relative)
        if schema == 4:
            for relative in (
                ".kent/release/spec.toml", ".kent/release/build.sh", ".kent/release/snapshot.toml",
            ):
                put_file(root, relative)
        if exists:
            put_file(root, path)
        return root

    def generate(self, generator, root, kind, *flags):
        args = ["generate-workflow", "--project", str(root), "--kind", kind]
        if kind != "smoke-lab":
            args.extend(("--version", "1"))
        with patch.object(sys, "argv", [*args, *flags]), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(generator.main(), 0)
        return json.loads(output.getvalue())

    def test_retired_profiles_stop_generation_before_builder_or_native_client(self):
        generator = load_generator()
        for schema in (3, 4):
            for exists in (True, False):
                root = self.generator_fixture(schema, exists=exists)
                before = snapshot(root)
                for kind in self.kinds:
                    for flags in ((), ("--apply", "--set-default")):
                        with self.subTest(schema=schema, exists=exists, kind=kind, flags=flags):
                            with (
                                patch.object(generator, "build_delivery_workflow",
                                             side_effect=AssertionError("delivery builder")),
                                patch.object(generator, "build_canary_workflow",
                                             side_effect=AssertionError("canary builder")),
                                patch.object(generator, "build_smoke_lab_workflow",
                                             side_effect=AssertionError("smoke lab builder")),
                                patch.object(generator, "KentClient", side_effect=AssertionError("native client")),
                                self.assertRaisesRegex(generator.SpecError, f"{REFUSAL}.*resource_lease"),
                            ):
                                self.generate(generator, root, kind, *flags)
                            self.assertEqual(snapshot(root), before)

    def test_accepted_projection_and_apply_preserve_existing_contract(self):
        generator = load_generator()
        builders = {
            "delivery": generator.build_delivery_workflow,
            "canary": generator.build_canary_workflow,
            "smoke-lab": generator.build_smoke_lab_workflow,
        }
        for schema in (3, 4):
            root = self.generator_fixture(schema, exists=True)
            historical = ProjectProfile.load(root)
            self.assertEqual(historical.kit_managed_adapters, ("resource_lease",))
            profile_path = root / PROFILE
            profile_path.write_text(
                profile_path.read_text().replace('kit_managed_adapters = ["resource_lease"]',
                                                 "kit_managed_adapters = []", 1)
            )
            for kind, builder in builders.items():
                with self.subTest(schema=schema, kind=kind):
                    expected = builder(historical, *(() if kind == "smoke-lab" else (1,)))
                    expected_json = json.loads(json.dumps(generator.spec_as_json(expected)))
                    self.assertEqual(self.generate(generator, root, kind), expected_json)
                    with patch.object(generator, "KentClient") as client:
                        instance = client.return_value
                        instance.project_workspace = root
                        definition = {"workflow": {"id": "example-id", "name": expected.name}}
                        instance.apply.return_value = definition
                        result = self.generate(generator, root, kind, "--apply", "--set-default")
                    client.assert_called_once_with(root)
                    instance.apply.assert_called_once()
                    args, kwargs = instance.apply.call_args
                    self.assertEqual(generator.spec_as_json(args[0]), generator.spec_as_json(expected))
                    self.assertTrue(kwargs["set_default"])
                    instance.export_snapshot.assert_called_once_with(definition, Path(result["snapshot"]))
                    self.assertEqual(result["workflow_id"], "example-id")
