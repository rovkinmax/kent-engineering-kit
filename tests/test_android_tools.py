"""Facade admission and verified-byte bundle tests."""
import importlib.machinery
import importlib.util
from pathlib import Path
import tempfile
import unittest
import hashlib
import json
import os
import runpy
import socket
import subprocess
import sys
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from unittest.mock import Mock
from types import SimpleNamespace
from dataclasses import make_dataclass
from contextlib import redirect_stdout
import io


SOURCE = Path(__file__).resolve().parents[1] / "templates/project/android-tools"
loader = importlib.machinery.SourceFileLoader("android_tools_facade", str(SOURCE))
spec = importlib.util.spec_from_loader(loader.name, loader)
facade = importlib.util.module_from_spec(spec)
loader.exec_module(facade)


class BundleTests(unittest.TestCase):
    def test_literal_handoff_retains_process_root_and_suppresses_malformed_argv(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            launcher = home / facade._CLEAN_INSTALLATION
            launcher.parent.mkdir(parents=True, mode=0o700)
            launcher.write_bytes(SOURCE.read_bytes())
            marker = "synthetic-private-argv"
            wrapper = ("import runpy,sys; from pathlib import Path; "
                       "sys.argv=sys.argv[1:]; f=runpy.run_path(sys.argv[0])['main']; "
                       "f.__globals__['_clean_account_home']=lambda: Path(sys.argv[0]).parents[4]\n"
                       "try:\n f()\nexcept ValueError:\n sys.exit(1)")
            rejected = subprocess.run([sys.executable, "-ISB", "-c", wrapper,
                                       str(launcher), "--config", "/unused", "device", "input",
                                       "--unexpected", marker], cwd="/", capture_output=True, timeout=10)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertEqual(rejected.stderr, b"")
            self.assertNotIn(marker.encode(), rejected.stdout)
            python = Path(sys.executable).resolve()
            controller = home / "controller"
            controller.write_text("import os,sys\nassert sys.flags.isolated and sys.flags.no_site\n"
                                  "assert sys.argv[1]=='direct-device' and sys.argv[6:9]==['device','input','--arguments']\n"
                                  "assert sys.argv[9]=='{\"text\": \"synthetic-private-argv\"}'\n"
                                  "print(os.getpid())\n")
            config = launcher.with_name(facade._CLEAN_CONFIG)
            child = subprocess.Popen([str(python), "-ISB", "-c",
                "import runpy,sys; f=runpy.run_path(sys.argv[1])['direct_handoff'];"
                "from pathlib import Path; f(Path(sys.argv[1]),sys.argv[2],"
                "{'python':{'path':sys.executable},'controller':{'path':sys.argv[3]}},'input',sys.argv[4])",
                str(launcher), str(config), str(controller), json.dumps({"text":marker})],
                cwd="/", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                out, err = child.communicate(timeout=10)
                self.assertEqual((child.returncode, out.strip(), err), (0, str(child.pid).encode(), b""))
            finally:
                if child.poll() is None:
                    child.kill()
                child.communicate()

    def test_selected_pair_pins_config_controller_python_and_bundle(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            launcher = home / facade._CLEAN_INSTALLATION
            root = launcher.parent
            root.mkdir(parents=True, mode=0o700)
            for directory in launcher.parents:
                if directory == home:
                    break
                directory.chmod(0o700)
            launcher.write_bytes(SOURCE.read_bytes())
            launcher.chmod(0o700)
            for name in facade.BUNDLE_HASHES:
                module = root / name
                module.write_bytes(SOURCE.with_name(name).read_bytes())
                module.chmod(0o600)
            config = root / facade._CLEAN_CONFIG
            controller = home / "settings/.kent/scripts/workflow-android-lease"
            controller.parent.mkdir(parents=True)
            controller.write_text("fixture")
            controller.chmod(0o600)
            python = home / "fixture-python"
            python.write_text("fixture")
            python.chmod(0o700)
            def pin(path):
                return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            host_config = home / ".local/state/resource-lease/android-host/host.json"
            host_config.parent.mkdir(parents=True)
            host_config.write_text(json.dumps({"sdk": str(home / "sdk")}))
            host_config.chmod(0o600)
            value = dict(schema="android-tools-clean-lease-v1", target_package="com.osome.stage",
                         records_directory=str(home / ".local/state/appsome-android-task-evidence"),
                         source_root=str(home), timeout_seconds=10, output_limit_bytes=4096,
                         retention=dict(max_age_seconds=60, max_bytes=1048576),
                         mobile_native=dict(version="4.4.1", executable="/native", sha256="a"*64),
                         resource_lease=dict(executable="/lease", sha256="a"*64,
                                             config=str(host_config), config_sha256=pin(host_config)["sha256"]),
                         android_sdk=dict(root=str(home / "sdk"), adb_sha256="a"*64))
            config.write_text(json.dumps(value))
            config.chmod(0o600)
            fingerprint = hashlib.sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
            record = dict(schema="android-tools-clean-direct-v1", config=pin(config), fingerprint=fingerprint,
                          controller=pin(controller), python=pin(python))
            owner = root / facade._CLEAN_OWNER
            raw = '{"text": "synthetic-only", "device_serial": "emulator-5576"}'
            with patch.object(facade, "__file__", str(launcher)), patch.object(
                facade, "_clean_account_home", return_value=home
            ), patch.object(sys, "executable", str(python)), patch.object(
                facade.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(home))
            ), patch.object(
                facade, "verify_clean_pins"
            ), patch.object(
                os, "execv", side_effect=SystemExit
            ) as replace:
                with self.assertRaisesRegex(facade.Error, "clean_owner_unqualified"):
                    facade.qualify_clean_pair(config, expected_controller=controller)
                owner.write_text(json.dumps(record))
                owner.chmod(0o600)
                with self.assertRaisesRegex(facade.Error, "clean_pair_mismatch"):
                    facade.qualify_clean_pair(root / "different", expected_controller=controller)
                parent_mode = root.parent.stat().st_mode & 0o777
                try:
                    root.parent.chmod(0o770)
                    with self.assertRaisesRegex(facade.Error, "clean_pair_mismatch"):
                        facade.qualify_clean_pair(config, expected_controller=controller)
                finally:
                    root.parent.chmod(parent_mode)
                with self.assertRaisesRegex(facade.Error, "clean_owner_mismatch"):
                    facade.qualify_clean_pair(config, expected_controller=home / controller.name)
                bundle = facade.load_bundle()
                with patch.object(facade, "load_bundle", return_value=bundle), patch.object(
                    bundle["android_tools_custody"], "_qualified_transport_host", side_effect=[False, True],
                ):
                    with self.assertRaisesRegex(facade.Error, "clean_transport_unqualified"):
                        facade.qualify_clean_pair(config, expected_controller=controller)
                    pair = facade.qualify_clean_pair(config, expected_controller=controller)
                self.assertEqual(set(pair), {"owner", "configuration", "bundle"})
                self.assertEqual(pair["owner"], record)
                self.assertEqual(pair["configuration"], value)
                closure = {"launcher_sha256": pin(launcher)["sha256"], "bundle_sha256s": facade.BUNDLE_HASHES}
                self.assertEqual(pair["bundle"]["installation_id"], hashlib.sha256(
                    json.dumps(closure, separators=(",", ":"), sort_keys=True).encode(),
                ).hexdigest())
                with self.assertRaises(SystemExit):
                    facade.direct_handoff(launcher, str(config), pair["owner"], "input", raw)
                self.assertEqual(replace.call_args.args, (str(python), [str(python), "-I", "-S", "-B",
                    str(controller), "direct-device", "--launcher", str(launcher), "--config", str(config),
                    "device", "input", "--arguments", raw]))
                config.write_text(json.dumps(value, indent=2))
                with self.assertRaisesRegex(facade.Error, "clean_owner_mismatch"):
                    facade.qualify_clean_pair(config, expected_controller=controller)
                config.write_text(json.dumps(value))
                controller.write_text("changed")
                with self.assertRaisesRegex(facade.Error, "clean_owner_mismatch"):
                    facade.qualify_clean_pair(config, expected_controller=controller)
                self.assertEqual(replace.call_count, 1)
                controller.write_text("fixture")
                (root / next(iter(facade.BUNDLE_HASHES))).write_text("changed")
                with self.assertRaisesRegex(facade.Error, "bundle_mismatch"):
                    facade.qualify_clean_pair(config, expected_controller=controller)

    def test_generic_bundle_qualification_is_not_selected_by_directory_name(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "clean-lease-v1"
            root.mkdir()
            launcher = root / "android-tools"
            launcher.write_bytes(SOURCE.read_bytes())
            for name in facade.BUNDLE_HASHES:
                (root / name).write_bytes(SOURCE.with_name(name).read_bytes())
            child = subprocess.run([sys.executable, "-ISB", str(launcher), "bundle", "qualify"],
                                   cwd="/", check=True, capture_output=True, timeout=10)
            self.assertEqual(child.stderr, b"")
            self.assertEqual(json.loads(child.stdout)["schema"], "android-tools-bundle-qualification-v1")

    def test_clean_provider_format_is_not_a_magic_prefix_or_a_wheel(self):
        prefix = b"#!/usr/bin/env python3\n"
        from io import BytesIO
        fixture = BytesIO(prefix)
        fixture.seek(0, os.SEEK_END)
        with zipfile.ZipFile(fixture, "a") as archive:
            for path in ("__main__.py", "resourcelease/__main__.py", "resourcelease/android_cli.py"):
                archive.writestr(path, "# fixture")
        facade.verify_clean_archive(fixture.getvalue())
        for rejected in (fixture.getvalue()[len(prefix):], prefix + b"PK\x03\x04", b"#!/usr/bin/python3\n"):
            with self.assertRaisesRegex(facade.Error, "clean_provider_format_unqualified"):
                facade.verify_clean_archive(rejected)

    def test_partial_proof_never_routes_to_direct_owner(self):
        argv = ["android-tools", "--config", "/config", "device", "input", "--arguments",
                '{"device_serial":"emulator-5576","text":"synthetic-only"}']
        cfg = {"schema":"android-tools-clean-lease-v1", "resource_lease":{"executable":"/unused"},
               "android_sdk":{"root":"/sdk"}}
        for key in facade._CLAIM_FIELDS:
            with patch.dict(os.environ, {key:""}, clear=True), patch.object(sys, "argv", argv), patch.object(
                facade, "configuration", return_value=cfg
            ), patch.object(facade, "direct_handoff", side_effect=AssertionError), patch.object(
                facade, "qualify_clean_pair", return_value={"configuration": cfg}
            ), patch.object(
                facade, "clean_records_root", return_value=Path("/fixture/records")
            ), self.assertRaisesRegex(facade.Error, "clean_command_mismatch"):
                facade.main()

    def test_group_absence_does_not_attest_new_session_descendant(self):
        native = facade.load_bundle()["android_tools_native"]
        with tempfile.TemporaryDirectory(dir="/tmp") as directory, socket.socket(socket.AF_UNIX) as listener:
            path = str(Path(directory) / "socket")
            listener.bind(path)
            listener.listen()
            listener.settimeout(5)
            child = (f"import socket; s=socket.socket(socket.AF_UNIX); s.settimeout(5); s.connect({path!r});"
                     "s.sendall(b'R'); s.recv(1); s.sendall(b'A')")
            parent = ("import subprocess as p,sys;"
                      f"p.Popen([sys.executable,'-c',{child!r}],start_new_session=True,"
                      "stdin=p.DEVNULL,stdout=p.DEVNULL,stderr=p.DEVNULL)")
            result = native._run_process((sys.executable, "-c", parent),
                                         timeout_s=5, output_limit_bytes=4096)
            self.assertEqual((result.exit_code, result.error), (0, None))
            with listener.accept()[0] as conn:
                conn.settimeout(5)
                self.assertEqual(conn.recv(1), b"R")
                conn.sendall(b"?")
                self.assertEqual(conn.recv(1), b"A")
                self.assertEqual(conn.recv(1), b"")

    def test_clean_candidate_never_qualifies_or_dispatches(self):
        with patch.object(sys, "argv", ["android-tools", "bundle", "qualify-clean-lease"]):
            with self.assertRaisesRegex(facade.Error, "clean_pair_mismatch"):
                facade.main()
        d = "a" * 64
        value = dict(schema="android-tools-clean-lease-v1", target_package="com.osome.stage",
                     records_directory="/records",
                     source_root="/source", timeout_seconds=10, output_limit_bytes=4096,
                     retention=dict(max_age_seconds=60, max_bytes=1048576),
                     mobile_native=dict(version="4.4.1", executable="/native", sha256=d),
                     resource_lease=dict(executable="/lease", sha256=d, config="/host", config_sha256=d),
                     android_sdk=dict(root="/sdk", adb_sha256=d))
        with self.assertRaisesRegex(facade.Error, "clean_pin_mismatch"):
            facade.verify_clean_pins(value)
        with self.assertRaisesRegex(facade.Error, "clean_pair_mismatch"):
            facade.qualify_clean_pair(Path("/unselected"))
        for changes in ({"lease": {}}, {"timeout_seconds": True}, {"android_sdk": {"root": "/sdk"}},
                        {"source_root": "relative"}, {"target_package": "not-a-package"}):
            with self.assertRaisesRegex(facade.Error, "invalid_clean_configuration"):
                facade.validate_clean_candidate({**value, **changes})

    def test_public_clean_export_is_rejected_before_opening_invocation(self):
        evidence = SimpleNamespace()
        evidence.open_run = lambda *args, **kwargs: self.fail("clean export opened a run")
        with patch.object(sys, "argv", [
            "android-tools", "--config", "/fixture/config", "evidence", "export",
            "--arguments", '{"invocation_id":"00000000-0000-4000-8000-000000000001"}',
            "--binding-file", "/fixture/binding", "--helper", "/fixture/workflow-project-memory",
            "--interface", "workflow",
        ]), patch.object(facade, "configuration", return_value={
            "schema": "android-tools-clean-lease-v1", "records_directory": "/fixture/clean",
            "target_package": "com.osome.stage",
            "retention": {"max_bytes": 1048576, "max_age_seconds": 60},
        }), patch.object(facade, "load_bundle", return_value={
            "android_tools_evidence": evidence,
        }), patch.object(facade, "read_private", side_effect=AssertionError("read binding")), \
                self.assertRaisesRegex(facade.Error, "clean_public_export_disabled"):
            facade.main()

    def test_clean_records_root_is_canonical_and_validate_mode_does_not_create(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            root = home / ".local/state/appsome-android-task-evidence"
            custom_root = home / ".local/state/other-project-task-evidence"
            config = {
                "schema": "android-tools-clean-lease-v1",
                "records_directory": str(root),
            }
            account = SimpleNamespace(pw_dir=str(home))
            with patch.object(facade.pwd, "getpwuid", return_value=account):
                self.assertEqual(facade.clean_records_root(config), root)
                custom_config = dict(config, records_directory=str(custom_root))
                self.assertEqual(facade.clean_records_root(custom_config), custom_root)
                self.assertFalse(root.exists())
                self.assertFalse(custom_root.exists())
                with self.assertRaisesRegex(facade.Error, "clean_records_root_missing"):
                    facade.clean_records_root(config, validate_only=True)
                custom_root.mkdir(parents=True, mode=0o700)
                self.assertEqual(
                    facade.clean_records_root(custom_config, validate_only=True), custom_root,
                )
                root.parent.mkdir(parents=True, exist_ok=True)
                root.mkdir(mode=0o700)
                self.assertEqual(
                    facade.clean_records_root(config, validate_only=True), root,
                )
                invalid = dict(config, records_directory=str(home / ".local/state/android-tools"))
                with self.assertRaisesRegex(facade.Error, "clean_records_root_invalid"):
                    facade.clean_records_root(invalid)
                invalid = dict(config, records_directory=str(home.parent / "outside-clean-records"))
                with self.assertRaisesRegex(facade.Error, "clean_records_root_invalid"):
                    facade.clean_records_root(invalid)
                root.chmod(0o750)
                with self.assertRaisesRegex(facade.Error, "clean_records_root_invalid"):
                    facade.clean_records_root(config, validate_only=True)
                root.chmod(0o700)
                legacy_alias = home / ".local/state/android-tools"
                legacy_alias.symlink_to(root, target_is_directory=True)
                with self.assertRaisesRegex(facade.Error, "clean_records_root_invalid"):
                    facade.clean_records_root(config, validate_only=True)
                legacy_alias.unlink()
                moved = root.with_name("moved-clean-records")
                root.rename(moved)
                root.symlink_to(moved, target_is_directory=True)
                with self.assertRaisesRegex(facade.Error, "clean_records_root_invalid"):
                    facade.clean_records_root(config, validate_only=True)
                redirect_target = home / "redirect-target"
                redirect_target.mkdir()
                redirect = root.parent / "redirect"
                redirect.symlink_to(redirect_target, target_is_directory=True)
                invalid = dict(config, records_directory=str(redirect / "redirected-records"))
                with self.assertRaisesRegex(facade.Error, "clean_records_root_invalid"):
                    facade.clean_records_root(invalid)

    @staticmethod
    def _clean_records_fixture(home, records_root, owner):
        config = {
            "schema": "android-tools-clean-lease-v1",
            "source_root": str(home / f"project-{owner}"),
            "records_directory": str(records_root),
            "target_package": "com.osome.stage",
            "timeout_seconds": 10,
            "output_limit_bytes": 4096,
            "retention": {"max_bytes": 1048576, "max_age_seconds": 60},
            "mobile_native": {
                "version": "4.4.1", "executable": "/native", "sha256": "a" * 64,
            },
            "resource_lease": {
                "executable": "/lease", "sha256": "b" * 64,
                "config": "/host.json", "config_sha256": "c" * 64,
            },
            "android_sdk": {"root": "/sdk", "adb_sha256": "d" * 64},
        }
        fingerprint = hashlib.sha256(json.dumps(
            config, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()).hexdigest()
        return config, fingerprint

    def test_concurrent_first_clean_record_directories_accept_safe_winner(self):
        for owners in (("A", "B"), ("A", "A")):
            with self.subTest(owners=owners), tempfile.TemporaryDirectory() as temporary:
                home = Path(temporary).resolve()
                root = home / "records"
                owners_root = root / "owners"
                inputs = [self._clean_records_fixture(home, root, owner) for owner in owners]
                expected = [owners_root / fingerprint for _, fingerprint in inputs]
                contended = {root, owners_root}
                if expected[0] == expected[1]:
                    contended.add(expected[0])
                rendezvous = threading.Barrier(2, timeout=5)
                mkdir = Path.mkdir

                def racing_mkdir(directory, *args, **kwargs):
                    if directory in contended:
                        rendezvous.wait()
                    return mkdir(directory, *args, **kwargs)

                with (
                    patch.object(facade.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(home))),
                    patch.object(Path, "mkdir", racing_mkdir),
                    ThreadPoolExecutor(max_workers=2) as executor,
                ):
                    futures = [
                        executor.submit(facade.clean_records_store_root, *values, create=True)
                        for values in inputs
                    ]
                    self.assertEqual([future.result(timeout=20) for future in futures], expected)
                    self.assertEqual([
                        facade.clean_records_store_root(*values, validate_only=True) for values in inputs
                    ], expected)

    def test_first_clean_record_mkdir_rechecks_unsafe_winner_at_each_level(self):
        for depth, kind in ((0, "symlink"), (1, "public"), (2, "file")):
            with self.subTest(depth=depth, kind=kind), tempfile.TemporaryDirectory() as temporary:
                home = Path(temporary).resolve()
                root = home / "records"
                values = self._clean_records_fixture(home, root, "A")
                directories = (root, root / "owners", root / "owners" / values[1])
                for directory in directories[:depth]:
                    directory.mkdir(mode=0o700)
                redirected = home / "redirected"
                redirected.mkdir(mode=0o700)
                winner = directories[depth]
                mkdir = Path.mkdir

                def competing_mkdir(directory, *args, **kwargs):
                    if directory == winner:
                        if kind == "symlink":
                            directory.symlink_to(redirected, target_is_directory=True)
                        elif kind == "public":
                            mkdir(directory, mode=0o755)
                            directory.chmod(0o755)
                        else:
                            directory.touch()
                    return mkdir(directory, *args, **kwargs)

                with (
                    patch.object(facade.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(home))),
                    patch.object(Path, "mkdir", competing_mkdir),
                    self.assertRaisesRegex(facade.Error, "clean_records_namespace_unsafe"),
                ):
                    facade.clean_records_store_root(*values, create=True)
                self.assertEqual(list(redirected.iterdir()), [])
                self.assertTrue(all(not os.path.lexists(path) for path in directories[depth + 1:]))

    def test_clean_records_namespaces_isolate_configured_owners_before_retention(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            explicit_root = home / "shared-private-records"
            configs, fingerprints = zip(
                *(self._clean_records_fixture(home, explicit_root, owner) for owner in ("A", "B")),
                strict=True,
            )
            with patch.object(
                facade.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(home)),
            ):
                stores = [
                    facade.clean_records_store_root(config, fingerprint)
                    for config, fingerprint in zip(configs, fingerprints, strict=True)
                ]
                self.assertEqual(facade.clean_records_root(configs[0]), explicit_root)
                self.assertEqual(facade.clean_records_root(configs[1]), explicit_root)
                self.assertNotEqual(stores[0], stores[1])
                self.assertTrue(stores[0].is_relative_to(explicit_root))
                self.assertTrue(stores[1].is_relative_to(explicit_root))
                self.assertFalse(explicit_root.exists())
                with self.assertRaisesRegex(facade.Error, "clean_records_namespace_missing"):
                    facade.clean_records_store_root(
                        configs[0], fingerprints[0], validate_only=True,
                    )
                with self.assertRaisesRegex(facade.Error, "clean_records_owner_mismatch"):
                    facade.clean_records_store_root(configs[1], fingerprints[0], create=True)
                self.assertFalse(explicit_root.exists())

                stores = [
                    facade.clean_records_store_root(config, fingerprint, create=True)
                    for config, fingerprint in zip(configs, fingerprints, strict=True)
                ]
                self.assertEqual(stores[0].parent, explicit_root / "owners")
                self.assertEqual(stores[0].name, fingerprints[0])
                self.assertEqual(stores[1].name, fingerprints[1])
                self.assertEqual(
                    facade.clean_records_store_root(
                        configs[0], fingerprints[0], validate_only=True,
                    ),
                    stores[0],
                )
                self.assertEqual(
                    facade.clean_records_store_root(
                        configs[1], fingerprints[1], validate_only=True,
                    ),
                    stores[1],
                )
                redirect = home / "namespace-redirect"
                redirect.mkdir(mode=0o700)
                stores[0].rmdir()
                stores[0].symlink_to(redirect, target_is_directory=True)
                with self.assertRaisesRegex(facade.Error, "clean_records_namespace_unsafe"):
                    facade.clean_records_store_root(
                        configs[0], fingerprints[0], validate_only=True,
                    )
                stores[0].unlink()
                stores[0].mkdir(mode=0o700)

            evidence_module = facade.load_bundle()["android_tools_evidence"]
            native_module = facade.load_bundle()["android_tools_native"]
            now = 1_800_000_000_000_000_000
            time_module = evidence_module.time

            with patch.object(time_module, "time_ns", return_value=now):
                legacy = evidence_module.begin_run(
                    explicit_root, "device.key", "mobile-native", {
                        "lease_id": "legacy", "generation": 1,
                        "device_serial": "emulator-5558", "custody": "task-clean-lease-v1",
                    }, max_age_seconds=60,
                )
                evidence_module.finish_run(
                    legacy, native_module.NativeResult("completed", "unknown"),
                )
                evidence_module.release_run(legacy)

            def context(owner):
                serial = "emulator-5554" if owner == "A" else "emulator-5556"
                return {
                    "lease_id": f"lease-{owner}", "generation": 1,
                    "device_serial": serial, "custody": "task-clean-lease-v1",
                }

            with patch.object(time_module, "time_ns", return_value=now):
                original = evidence_module.begin_run(
                    stores[0], "device.key", "mobile-native", context("A"),
                    max_age_seconds=60,
                )
                evidence_module.finish_run(
                    original, native_module.NativeResult("completed", "unknown"),
                )
                evidence_module.release_run(original)

            reads = []
            read_started = evidence_module._read_started

            def trace_started(path, invocation_id):
                reads.append(Path(path))
                return read_started(path, invocation_id)

            device_actions = []
            with patch.object(
                time_module, "time_ns", return_value=now + 61_000_000_000,
            ), patch.dict(
                evidence_module.__dict__, {"_read_started": trace_started},
            ):
                admitted = evidence_module.begin_run(
                    stores[1], "device.key", "mobile-native", context("B"),
                    max_age_seconds=60,
                )
                evidence_module.release_run(admitted)

            self.assertNotIn(original.run_directory, reads)
            self.assertNotIn(legacy.run_directory, reads)
            self.assertTrue(original.run_directory.exists())
            self.assertTrue(legacy.run_directory.exists())
            self.assertEqual(device_actions, [])

    def test_internal_clean_export_entry_is_closed_and_returns_only_verified_receipt(self):
        runpy_entry = runpy.run_path(str(SOURCE))
        self.assertTrue(callable(runpy_entry["clean_records_root"]))
        self.assertTrue(callable(runpy_entry["clean_evidence_export"]))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            config_path = root / "config.json"
            helper = root / "workflow-project-memory"
            config_path.write_text("{}")
            helper.write_text("fixture")
            config_path.chmod(0o600)
            helper.chmod(0o700)
            binding = {"workspace_path": str(root), "native_task_id": "task-A"}
            request = {
                "config": str(config_path),
                "binding": binding,
                "helper": str(helper),
                "invocation_id": "00000000-0000-4000-8000-000000000001",
                "manifest_sha256": "a" * 64,
                "attachment_sha256": None,
            }
            handle = object()
            evidence = Mock()
            evidence.open_run.return_value = handle
            evidence.export_clean_run.return_value = SimpleNamespace(
                status="exported", manifest_sha256="a" * 64,
                attachment_sha256s=("b" * 64,),
            )
            candidate = {
                "schema": "android-tools-clean-lease-v1",
                "records_directory": str(root / "records"),
                "target_package": "com.osome.stage",
                "retention": {"max_bytes": 1048576, "max_age_seconds": 60},
            }
            fingerprint = "d" * 64
            pair = {"configuration": candidate, "owner": {"fingerprint": fingerprint}}
            with patch.object(facade, "configuration", return_value=candidate), patch.object(
                facade, "qualify_clean_pair", return_value=pair,
            ), patch.object(
                facade, "clean_records_store_root", return_value=root / "records/owners" / fingerprint,
            ) as validate_root, patch.object(facade, "load_bundle", return_value={
                "android_tools_evidence": evidence,
            }):
                result = facade.clean_evidence_export(request)
            self.assertEqual(result, {
                "invocation_id": request["invocation_id"],
                "manifest_sha256": "a" * 64,
                "attachment_sha256": "b" * 64,
            })
            self.assertEqual(set(result), {
                "invocation_id", "manifest_sha256", "attachment_sha256",
            })
            validate_root.assert_called_once_with(candidate, fingerprint, validate_only=True)
            evidence.export_clean_run.assert_called_once_with(
                handle, binding, helper=helper, manifest_sha256="a" * 64,
                attachment_sha256=None, max_bytes=1048576, max_age_seconds=60,
            )
            with self.assertRaisesRegex(facade.Error, "clean_export_rejected"):
                facade.clean_evidence_export(request | {"extra": "private"})

    def test_clean_dispatch_records_original_invocation_and_never_closes_unknown(self):
        bundle = facade.load_bundle()
        native = bundle["android_tools_native"]
        custody = bundle["android_tools_custody"]
        for failure, scope in ((None, b"BC"), ("drain_unknown", b"B"), ("lease_lost", b"B"),
                               ("provider_failed", b"B"), ("query_timeout", b"B"),
                               ("invalid_provider_output", b"B"), ("provider_version_mismatch", b"B"),
                               ("final_claim", b"B"), ("unsupported_host", b""),
                               ("standalone", b"BC"), ("standalone_unknown", b"B")):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                standalone = failure in {"standalone", "standalone_unknown"}
                receipt = (root / ".local/state/resource-lease/standalone-receipts/receipt"
                           if standalone else root / "receipt")
                if standalone:
                    receipt.parent.mkdir(mode=0o700, parents=True)
                identity = ("a"*32, 2, "emulator-5576")
                receipt.write_text(json.dumps({"id": identity[0]}))
                receipt.chmod(0o600)
                read_fd, write_fd = os.pipe()
                os.set_blocking(read_fd, False)
                inspect_env = {"ANDROID_SERIAL": identity[2], "ANDROID_ADB_SERVER_PORT": "19551"}
                config = {"schema": "android-tools-clean-lease-v1", "records_directory": str(root / "records"),
                          "target_package": "com.osome.stage",
                          "retention": {"max_bytes": 1048576} if standalone else {}, "source_root": str(root),
                          "timeout_seconds": 1, "output_limit_bytes": 4096,
                          "android_sdk": {"root": "/fixture/sdk"}, "resource_lease": {"executable": "/fixture/provider"},
                          "mobile_native": {"executable": "/fixture/native", "version": "4.4.1"}}
                def execute(*args, **kwargs):
                    self.assertNotEqual(failure, "unsupported_host")
                    self.assertEqual(kwargs["device_environment"], inspect_env)
                    wrapped = kwargs["_clean_transport"](("/fixture/native",))
                    self.assertEqual((wrapped[0], wrapped[-1]), ("/usr/bin/sandbox-exec", "/fixture/native"))
                    kwargs["before_effect"]()
                    error = {"final_claim": None, "standalone": None,
                             "standalone_unknown": "drain_unknown"}.get(failure, failure)
                    return native.NativeResult("completed" if error is None else "unknown",
                                               "unknown", error)
                output = io.StringIO()
                try:
                    with patch.dict(os.environ, RESOURCE_LEASE_ANDROID_RECEIPT=str(receipt),
                                    RESOURCE_LEASE_ANDROID_COMMAND="b"*64,
                                    RESOURCE_LEASE_ANDROID_UNSAFE_FD=str(write_fd)), patch.object(
                        custody, "_clean_command_view", return_value=(identity, inspect_env)
                    ), patch.object(custody, "_qualified_transport_host", return_value=failure != "unsupported_host"
                    ), patch.object(facade, "load_bundle", return_value=bundle), patch.object(
                        facade, "configuration", return_value=config
                    ), patch.object(facade, "qualify_clean_pair", return_value={
                        "configuration": config, "owner": {"fingerprint": "e" * 64},
                    }, side_effect=(
                        [
                            {"configuration": config, "owner": {"fingerprint": "e" * 64}},
                            {"configuration": config, "owner": {"fingerprint": "e" * 64}},
                            facade.Error("lease_lost"),
                        ]
                        if failure == "final_claim" else None
                    )), patch.object(
                        facade, "clean_records_root", return_value=root / "records"
                    ), patch.object(
                        facade, "clean_records_store_root", return_value=root / "records"
                    ), patch.object(facade, "_clean_account_home", return_value=root), patch.object(
                        facade, "verify_native_child", return_value=None
                    ) as verifier, patch.object(
                        native, "execute_android_native", side_effect=execute
                    ), patch.object(sys, "argv", ["android-tools", "--config", "/fixture", "device", "key",
                                 "--arguments", json.dumps({"device_serial": identity[2], "key": "back"}),
                                 *(["--interface", "standalone"] if standalone else [])]
                    ), redirect_stdout(output):
                        if failure == "unsupported_host":
                            with self.assertRaisesRegex(facade.Error, "clean_transport_unqualified"):
                                facade.main()
                        else:
                            self.assertEqual(facade.main(), int(failure not in {None, "standalone"}))
                        self.assertEqual(verifier.call_count, int(not standalone))
                    if failure == "unsupported_host":
                        with self.assertRaises(BlockingIOError):
                            os.read(read_fd, 2)
                        continue
                    self.assertEqual(os.read(read_fd, 2), scope)
                    result = json.loads(output.getvalue())
                    self.assertNotIn("local_manifest", result)
                    manifest = json.loads(next(root.rglob("manifest.json")).read_bytes())
                    self.assertEqual(manifest["invocation_id"], result["invocation_id"])
                    self.assertEqual(manifest["context"], {
                        **dict(zip(("lease_id", "generation", "device_serial"), identity)),
                        "custody": "standalone-clean-lease-v1" if standalone else "task-clean-lease-v1",
                    })
                finally:
                    os.close(write_fd)
                    os.close(read_fd)

    @unittest.skipUnless(os.getenv("KIT_TEST_MCP_DEVICES_BINARY"), "explicit offline binary fixture")
    def test_pinned_android_key_fake_adb_process_group(self):
        binary = Path(os.environ["KIT_TEST_MCP_DEVICES_BINARY"]).resolve(strict=True)
        self.assertEqual(hashlib.sha256(binary.read_bytes()).hexdigest(),
                         "52be7b89e46e68e84bfc657a9cb75288b2a0fb9a04d772e88249298efa4f3ac1")
        native = facade.load_bundle()["android_tools_native"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tools = root / "platform-tools"
            tools.mkdir()
            adb = tools / "adb"
            adb.write_text(f"#!{sys.executable}\nimport os, sys, json, subprocess\n"
                           "from pathlib import Path\n"
                           "nested = subprocess.check_output([sys.executable, '-c', "
                           "'import os; print(os.getpgrp())'])\n"
                           "Path(os.environ['HOME'], 'seen').write_text(json.dumps("
                           "[os.getppid(), os.getpgrp(), int(nested), sys.argv[1:]]))\n")
            adb.chmod(0o700)
            env = dict(PATH=str(tools), HOME=directory, ANDROID_HOME=directory,
                       ANDROID_SDK_ROOT=directory, ADB_SERVER_SOCKET="tcp:127.0.0.1:49999")
            result = native._run_process((str(binary), "key", "--platform", "android",
                                          "--device", "emulator-5576", "back"),
                                         timeout_s=5, output_limit_bytes=4096, env=env, cwd=root)
            self.assertIsNone(result.error)
            self.assertEqual(result.exit_code, 0)
            parent, group, nested, args = json.loads((root / "seen").read_text())
            self.assertEqual((parent, parent), (group, nested))
            self.assertEqual(args[:2], ["-s", "emulator-5576"])

    @unittest.skipUnless(os.getenv("KIT_TEST_MCP_DEVICES_BINARY"), "explicit offline binary fixture")
    def test_clean_key_with_actual_binary_owned_inspector_and_fake_sdk(self):
        binary = Path(os.environ["KIT_TEST_MCP_DEVICES_BINARY"]).resolve(strict=True)
        digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            adb = root / "platform-tools/adb"
            adb.parent.mkdir()
            serial = "emulator-5576"
            endpoint = "tcp:127.0.0.1:49999"
            receipt = root / "receipt"
            receipt.write_text(json.dumps({"id": "a"*32}))
            receipt.chmod(0o600)
            result = {"id": "a"*32, "generation": 3, "state": "active", "cleanup_pending": False,
                      "endpoint": {"adb_serial": serial, "adb_server_socket": endpoint}}
            inspector = root / "inspector"
            inspector.write_bytes(b"#!/usr/bin/env python3\n")
            with zipfile.ZipFile(inspector, "a") as archive:
                archive.writestr("__main__.py", "import json, os, sys\n"
                                 f"assert sys.argv[1:] == {['android','inspect','--owned-command','--lease',str(receipt)]!r}\n"
                                 "assert os.environ['RESOURCE_LEASE_ANDROID_COMMAND'] == 'b'*64\n"
                                 f"print(json.dumps({result!r}))\n")
                archive.writestr("resourcelease/__main__.py", "# fixture")
                archive.writestr("resourcelease/android_cli.py", "# fixture")
            inspector.chmod(0o700)
            seen = root / "seen"
            adb.write_text(f"#!{sys.executable}\nimport os,sys\nfrom pathlib import Path\n"
                           f"assert sys.argv[1:3] == ['-s', {serial!r}]\n"
                           f"assert os.environ['ADB_SERVER_SOCKET'] == {endpoint!r}\n"
                           "assert not any(k.startswith('RESOURCE_LEASE_') for k in os.environ)\n"
                           "print(' '.join(sys.argv[1:]), file=sys.stderr)\n"
                           f"Path({str(seen)!r}).write_text('fake-adb')\n")
            adb.chmod(0o700)
            cfg = {"schema": "android-tools-clean-lease-v1", "records_directory": str(root / "records"),
                   "target_package": "com.osome.stage", "source_root": str(root), "timeout_seconds": 5,
                   "output_limit_bytes": 4096,
                   "retention": {"max_bytes": 10485760, "max_age_seconds": 3600},
                   "mobile_native": {"executable": str(binary), "version": "4.4.1", "sha256": digest(binary)},
                   "resource_lease": {"executable": str(inspector), "sha256": digest(inspector),
                                      "config": str(receipt), "config_sha256": digest(receipt)},
                   "android_sdk": {"root": str(root), "adb_sha256": digest(adb)}}
            config = root / "config.json"
            config.write_text(json.dumps(cfg))
            config.chmod(0o600)
            read_fd, write_fd = os.pipe()
            try:
                os.set_blocking(read_fd, False)
                env = dict(RESOURCE_LEASE_ANDROID_RECEIPT=str(receipt), RESOURCE_LEASE_ANDROID_COMMAND="b"*64,
                           RESOURCE_LEASE_ANDROID_UNSAFE_FD=str(write_fd), ANDROID_SERIAL=serial,
                           ANDROID_HOME=str(root), ANDROID_SDK_ROOT=str(root), ANDROID_ADB_SERVER_PORT="49999",
                           ADB_SERVER_SOCKET=endpoint)
                def qualify(_):
                    facade.verify_clean_pins(cfg)
                    return {"configuration": cfg, "owner": {"fingerprint": "e" * 64}}
                with patch.object(facade, "verify_native_child"), patch.object(
                    facade, "qualify_clean_pair", side_effect=qualify
                ), patch.object(
                    facade, "clean_records_root", return_value=root / "records"
                ), patch.object(
                    facade, "clean_records_store_root", return_value=root / "records"
                ), patch.dict(
                    os.environ, env, clear=True
                ), patch.object(sys, "argv", ["android-tools", "--config", str(config), "device", "key",
                                             "--arguments", json.dumps({"device_serial": serial, "key": "back"})]
                ), redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(facade.main(), 0, output.getvalue())
                self.assertEqual(os.read(read_fd, 8), b"BC")
                self.assertEqual(seen.read_text(), "fake-adb")
                marker = "synthetic-private-marker"
                with patch.object(facade, "verify_native_child"), patch.object(
                    facade, "qualify_clean_pair", side_effect=qualify
                ), patch.object(
                    facade, "clean_records_root", return_value=root / "records"
                ), patch.dict(
                    os.environ, env, clear=True
                ), patch.object(sys, "argv", ["android-tools", "--config", str(config), "device", "input",
                                             "--arguments", json.dumps({"device_serial": serial, "text": marker})]
                ), redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(facade.main(), 0, output.getvalue())
                self.assertEqual(os.read(read_fd, 8), b"BC")
                self.assertEqual(set(json.loads(output.getvalue())), {"invocation_id","error","effect","transport"})
                self.assertNotIn(marker, output.getvalue())
                self.assertFalse(any(marker.encode() in path.read_bytes()
                                     for path in (root / "records").rglob("*")
                                     if path.is_file()))
            finally:
                os.close(write_fd)
                os.close(read_fd)

    def test_evidence_cli_passes_native_task_binding_from_private_file_unchanged(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binding_path = root / "binding.json"
            binding = {
                "workspace_path": str(root / "workspace"),
                "project_path": str(root / "r2/appsome"),
                "project_uid": "project-uid",
                "task_key": "APP-7",
                "task_uid": "task-uid",
                "task_binding_sha256": "a" * 64,
                "native_task_id": "native-task-7",
            }
            binding_path.write_text(json.dumps(binding), encoding="utf-8")
            binding_path.chmod(0o600)
            evidence = Mock()
            export_result = make_dataclass(
                "ExportResult",
                [("status", str), ("manifest_sha256", str), ("attachment_sha256s", tuple),
                 ("attempt", int), ("reason_code", str)],
            )
            evidence.open_run.return_value = object()
            evidence.export_run.return_value = export_result(
                "exported", "b" * 64, ("c" * 64,), 1, "",
            )
            output = io.StringIO()
            argv = [
                "android-tools", "--config", str(root / "config.json"), "evidence", "export",
                "--arguments", '{"invocation_id":"00000000-0000-4000-8000-000000000001"}',
                "--binding-file", str(binding_path), "--helper", str(root / "helper"),
                "--interface", "workflow",
            ]
            with patch.object(facade, "configuration", return_value={
                "records_directory": str(root / "records"), "retention": {},
            }), patch.object(facade, "load_bundle", return_value={
                "android_tools_evidence": evidence,
            }), patch.object(sys, "argv", argv), redirect_stdout(output):
                self.assertEqual(facade.main(), 0)

            self.assertEqual(
                evidence.open_run.call_args.args,
                (Path(root / "records"), "00000000-0000-4000-8000-000000000001"),
            )
            self.assertEqual(evidence.export_run.call_args.args[1], binding)
            self.assertEqual(
                evidence.export_run.call_args.kwargs,
                {"helper": Path(root / "helper"), "interface": "workflow",
                 "include_artifacts": False},
            )
            self.assertNotIn("native_task_id", output.getvalue())

    def test_managed_unknown_drain_preserves_marker_and_attempt_provenance(self):
        attempt = "00000000-0000-4000-8000-000000000001"
        borrowed = Mock()
        borrowed.serial = "emulator-5554"
        borrowed.check.return_value = {"id": "lease", "generation": 1}
        config = {
            "schema": 1, "timeout_seconds": 2, "output_limit_bytes": 4096,
            "source_root": "/verified-checkout", "records_directory": "/private-records",
            "providers": {"mobile-native": {"executable": "/provider", "version": "1.0"}},
            "lease": {"schema": 1, "executable": "/allocator", "pool": "/pool",
                      "runs_directory": "/runs", "profiles": {"smoke.clean": "clean"}},
        }
        modules = facade.load_bundle()
        native = modules["android_tools_native"]
        runner = Mock(return_value=native.NativeResult(
            transport="unknown", effect="not_dispatched", error="drain_unknown",
        ))
        evidence = Mock()
        evidence.begin_run.return_value = SimpleNamespace(
            staging_directory=Path("/private-stage"), invocation_id=attempt,
        )
        custody = Mock()
        custody.managed_device.return_value = (config, borrowed, {"HOME": "/fixture"})
        allowed = ["android-tools", "--attempt", attempt, "device", "key",
                   "--arguments", '{"key":"back"}']
        output = io.StringIO()
        with patch.object(facade, "load_bundle", return_value={
            "android_tools_custody": custody, "android_tools_native": native,
            "android_tools_evidence": evidence,
        }), patch.object(native, "execute_android_native", runner), redirect_stdout(output):
            with patch.object(sys, "argv", [*allowed, "--interface", "standalone"]):
                with self.assertRaisesRegex(facade.Error, "managed_device_arguments_rejected"):
                    facade.main()
                custody.managed_device.assert_not_called()
                runner.assert_not_called()
            with patch.object(sys, "argv", allowed):
                self.assertEqual(facade.main(), 1)
        borrowed.begin_remote_execution.assert_called_once_with()
        borrowed.confirm_remote_stopped.assert_not_called()
        borrowed.handoff_uncertain.assert_called_once_with("native_runner_drain_unconfirmed")
        self.assertEqual(runner.call_args.kwargs["device_environment"], {"HOME": "/fixture"})
        self.assertTrue(callable(runner.call_args.kwargs["before_effect"]))
        self.assertEqual(evidence.begin_run.call_args.args[3]["attempt_id"], attempt)
        self.assertEqual(json.loads(output.getvalue())["invocation_id"], attempt)
        self.assertNotIn("/private", output.getvalue())

    def test_managed_device_rechecks_lease_after_provider_version(self):
        native = facade.load_bundle()["android_tools_native"]
        approved = {"HOME": "/trusted", "ADB_SERVER_SOCKET": "tcp:127.0.0.1:5037"}
        custody = Mock(side_effect=facade.Error("lease_lost"))
        with patch.object(native, "_run_process",
                          return_value=native._ProcessOutput(b"fixture 1.0", 0)) as provider:
            result = native.execute_android_native(
                "mobile-native", "device.key", {"device_serial": "emulator-5554", "key": "back"},
                executable=Path(sys.executable), expected_version="1.0",
                before_effect=custody, device_environment=approved,
            )
        self.assertEqual((result.error, result.effect), ("lease_lost", "not_dispatched"))
        custody.assert_called_once_with()
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(provider.call_args.args[0][-1], "--version")
        self.assertEqual(provider.call_args.kwargs["env"], approved)
        self.assertEqual(provider.call_args.kwargs["cwd"], Path("/"))

    def test_managed_selector_uses_the_same_environment_for_read_and_effect(self):
        from test_android_tools_native import _ui_node_xml, _ui_xml

        native = facade.load_bundle()["android_tools_native"]
        approved = {"HOME": "/trusted", "ADB_SERVER_SOCKET": "tcp:127.0.0.1:5037"}
        events = []

        def process(command, **kwargs):
            self.assertEqual(kwargs["env"], approved)
            self.assertEqual(kwargs["cwd"], Path("/"))
            if command[-1] == "--version":
                events.append("version")
                return native._ProcessOutput(b"fixture 1.0", 0)
            if command[1] != "tap":
                events.append("observe")
                xml = _ui_xml(_ui_node_xml("android.widget.Button", text="Continue", clickable=True))
                return native._ProcessOutput(xml.encode(), 0)
            events.append("tap")
            return native._ProcessOutput(b"", 0)

        with patch.object(native, "_run_process", side_effect=process):
            result = native.execute_android_native(
                "mobile-native", "device.tap", {"device_serial": "emulator-5554", "text": "Continue"},
                executable=Path(sys.executable), expected_version="1.0",
                before_effect=lambda: events.append("check"), device_environment=approved,
            )
        self.assertIsNone(result.error)
        self.assertEqual(events, ["version", "check", "observe", "check", "tap"])

    def test_explicit_native_devices_keep_the_existing_child_environment(self):
        native = facade.load_bundle()["android_tools_native"]
        # Observe the actual default process boundary without a device call.
        inherited = "tcp:127.0.0.1:46441"
        with patch.dict(os.environ, {"ADB_SERVER_SOCKET": inherited}):
            outcome = native._run_process(
                (str(Path(sys.executable)), "-c", "import os; print(os.environ['ADB_SERVER_SOCKET'])"),
                timeout_s=5, output_limit_bytes=4096,
            )
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.stdout.decode().strip(), inherited)

    def test_input_dispatch_rechecks_custody_and_records_only_safe_context(self):
        native = facade.load_bundle()["android_tools_native"]
        lease = {"id": "lease", "generation": 1}
        config = {
            "records_directory": "/records", "source_root": "/source",
            "output_limit_bytes": 4096, "timeout_seconds": 2,
            "retention": {"max_bytes": 500000000, "max_age_seconds": 604800},
            "providers": {
                "mobile-native": {"executable": Path(sys.executable), "version": "4.4.1"},
            },
        }
        evidence = Mock()
        evidence.begin_run.return_value = SimpleNamespace(staging_directory=Path("/stage"))
        evidence.reservation_for_operation.return_value = 100
        evidence.finish_run.return_value = Path("/records/id/manifest.json")
        value = "stage-input-sentinel"
        events = []

        def process(argv, **_kwargs):
            if "--version" in argv:
                events.append("version")
                return native._ProcessOutput(b"mcp-devices-cli 4.4.1", 0)
            events.append("input")
            return native._ProcessOutput(b"private-provider-sentinel", 0)

        def checked_custody(*_args):
            events.append("custody")
            return lease

        output = io.StringIO()
        with patch.object(facade, "configuration", return_value=config), patch.object(
            facade, "load_bundle", return_value={
                "android_tools_native": native,
                "android_tools_evidence": evidence,
                "android_tools_custody": object(),
            }
        ), patch.object(facade, "custody", side_effect=checked_custody), patch.object(
            native, "_run_process", side_effect=process
        ), patch.object(sys, "argv", [
            "android-tools", "--config", "/config", "device", "input",
            "--arguments", json.dumps({"device_serial": "emulator-5554", "text": value}),
        ]), redirect_stdout(output):
            self.assertEqual(facade.main(), 0)

        self.assertEqual(events, ["custody", "version", "custody", "input", "custody"])
        self.assertEqual(
            json.loads(output.getvalue()),
            {
                "transport": "completed", "effect": "unknown", "error": None,
                "data": {"dispatched": True}, "artifacts": [],
                "local_manifest": "/records/id/manifest.json",
            },
        )
        self.assertNotIn(value, output.getvalue())
        self.assertNotIn("private-provider-sentinel", output.getvalue())
        evidence.begin_run.assert_called_once()
        safe_context = evidence.begin_run.call_args.args[3]
        self.assertEqual(safe_context, {
            "lease_id": "lease", "generation": 1, "device_serial": "emulator-5554",
        })
        self.assertNotIn(value, json.dumps(safe_context))
        result = evidence.finish_run.call_args.args[1]
        self.assertEqual(result.data, {"dispatched": True})
        self.assertNotIn(value, json.dumps(result.to_dict()))

    def test_input_custody_loss_after_version_query_prevents_dispatch(self):
        native = facade.load_bundle()["android_tools_native"]
        lease = {"id": "lease", "generation": 1}
        config = {
            "records_directory": "/records", "source_root": "/source",
            "output_limit_bytes": 4096, "timeout_seconds": 2,
            "retention": {"max_bytes": 500000000, "max_age_seconds": 604800},
            "providers": {
                "mobile-native": {"executable": Path(sys.executable), "version": "4.4.1"},
            },
        }
        evidence = Mock()
        evidence.begin_run.return_value = SimpleNamespace(staging_directory=Path("/stage"))
        evidence.reservation_for_operation.return_value = 100
        evidence.finish_run.return_value = Path("/records/id/manifest.json")
        events = []

        def process(argv, **_kwargs):
            events.append("version" if "--version" in argv else "input")
            return native._ProcessOutput(b"mcp-devices-cli 4.4.1", 0)

        custody_results = [lease, facade.Error("lease_lost"), facade.Error("lease_lost")]

        def custody_check(*_args):
            events.append("custody")
            result = custody_results.pop(0)
            if isinstance(result, BaseException):
                raise result
            return result

        output = io.StringIO()
        with patch.object(facade, "configuration", return_value=config), patch.object(
            facade, "load_bundle", return_value={
                "android_tools_native": native,
                "android_tools_evidence": evidence,
                "android_tools_custody": object(),
            }
        ), patch.object(facade, "custody", side_effect=custody_check), patch.object(
            native, "_run_process", side_effect=process
        ), patch.object(sys, "argv", [
            "android-tools", "--config", "/config", "device", "input",
            "--arguments", '{"device_serial":"emulator-5554","text":"ordinary"}',
        ]), redirect_stdout(output):
            self.assertEqual(facade.main(), 1)

        payload = json.loads(output.getvalue())
        self.assertEqual((payload["effect"], payload["error"]), ("not_dispatched", "lease_lost"))
        self.assertEqual(events, ["custody", "version", "custody", "custody"])
        self.assertEqual(evidence.finish_run.call_args.args[1].effect, "not_dispatched")

    def test_input_custody_loss_after_dispatch_is_unknown_without_replay(self):
        native = facade.load_bundle()["android_tools_native"]
        lease = {"id": "lease", "generation": 1}
        config = {
            "records_directory": "/records", "source_root": "/source",
            "output_limit_bytes": 4096, "timeout_seconds": 2,
            "retention": {"max_bytes": 500000000, "max_age_seconds": 604800},
            "providers": {
                "mobile-native": {"executable": Path(sys.executable), "version": "4.4.1"},
            },
        }
        evidence = Mock()
        evidence.begin_run.return_value = SimpleNamespace(staging_directory=Path("/stage"))
        evidence.reservation_for_operation.return_value = 100
        evidence.finish_run.return_value = Path("/records/id/manifest.json")
        events = []

        def process(argv, **_kwargs):
            if "--version" in argv:
                events.append("version")
                return native._ProcessOutput(b"mcp-devices-cli 4.4.1", 0)
            events.append("input")
            return native._ProcessOutput(b"", 0)

        custody_results = [lease, lease, facade.Error("lease_lost")]

        def custody_check(*_args):
            events.append("custody")
            result = custody_results.pop(0)
            if isinstance(result, BaseException):
                raise result
            return result

        output = io.StringIO()
        with patch.object(facade, "configuration", return_value=config), patch.object(
            facade, "load_bundle", return_value={
                "android_tools_native": native,
                "android_tools_evidence": evidence,
                "android_tools_custody": object(),
            }
        ), patch.object(facade, "custody", side_effect=custody_check), patch.object(
            native, "_run_process", side_effect=process
        ), patch.object(sys, "argv", [
            "android-tools", "--config", "/config", "device", "input",
            "--arguments", '{"device_serial":"emulator-5554","text":"ordinary"}',
        ]), redirect_stdout(output):
            self.assertEqual(facade.main(), 1)

        payload = json.loads(output.getvalue())
        self.assertEqual(
            (payload["transport"], payload["effect"], payload["error"]),
            ("unknown", "unknown", "lease_lost"),
        )
        self.assertEqual(payload["local_manifest"], "/records/id/manifest.json")
        self.assertEqual(events, ["custody", "version", "custody", "input", "custody"])
        self.assertEqual(events.count("input"), 1)
        evidence.finish_run.assert_called_once()
        self.assertEqual(evidence.finish_run.call_args.args[1].effect, "unknown")

    def test_input_evidence_reservation_failure_prevents_provider_dispatch(self):
        native = facade.load_bundle()["android_tools_native"]
        lease = {"id": "lease", "generation": 1}
        config = {
            "records_directory": "/records", "source_root": "/source",
            "output_limit_bytes": 4096, "timeout_seconds": 2,
            "retention": {"max_bytes": 500000000, "max_age_seconds": 604800},
            "providers": {
                "mobile-native": {"executable": Path(sys.executable), "version": "4.4.1"},
            },
        }
        evidence = Mock()
        evidence.reservation_for_operation.side_effect = ValueError("capacity sentinel")
        native.execute_android_native = Mock()
        with patch.object(facade, "configuration", return_value=config), patch.object(
            facade, "load_bundle", return_value={
                "android_tools_native": native,
                "android_tools_evidence": evidence,
                "android_tools_custody": object(),
            }
        ), patch.object(facade, "custody", return_value=lease), patch.object(
            sys, "argv", [
                "android-tools", "--config", "/config", "device", "input",
                "--arguments", '{"device_serial":"emulator-5554","text":"ordinary"}',
            ]
        ):
            with self.assertRaisesRegex(facade.Error, "android_tools_rejected"):
                facade.main()

        evidence.begin_run.assert_not_called()
        native.execute_android_native.assert_not_called()

    def test_selector_tap_rechecks_identity_and_preserves_proven_no_dispatch(self):
        native = facade.load_bundle()["android_tools_native"]
        lease = {"id": "lease", "generation": 1}
        config = {
            "records_directory": "/records", "source_root": "/source",
            "output_limit_bytes": 4096, "timeout_seconds": 2,
            "retention": {"max_bytes": 500000000, "max_age_seconds": 604800},
            "providers": {"mobile-native": {"executable": sys.executable, "version": "1"}},
        }
        xml = (b'<hierarchy><node class="Button" bounds="[0,0][100,50]" '
               b'clickable="true" password="false" enabled="true" resource-id="login_button"/></hierarchy>')
        for middle in (lease, {"id": "lease", "generation": 2}, facade.Error("lost")):
            evidence = Mock()
            evidence.begin_run.return_value = SimpleNamespace(staging_directory=Path("/stage"))
            evidence.reservation_for_operation.return_value = 100
            evidence.finish_run.return_value = Path("/records/id/manifest.json")
            final = lease if middle is lease else facade.Error("lost")
            responses = [native._ProcessOutput(b"1", 0), native._ProcessOutput(xml, 0),
                         native._ProcessOutput(b"", 0)]
            output = io.StringIO()
            with self.subTest(middle=middle), patch.object(
                facade, "configuration", return_value=config
            ), patch.object(facade, "load_bundle", return_value={
                "android_tools_native": native, "android_tools_evidence": evidence,
                "android_tools_custody": object(),
            }), patch.object(facade, "custody", side_effect=[lease, middle, final]) as custody, patch.object(
                native, "_run_process", side_effect=responses
            ) as process, patch.object(sys, "argv", [
                "android-tools", "--config", "/config", "device", "tap",
                "--arguments", '{"device_serial":"offline-parser-fixture","resource_id":"login_button"}',
            ]), redirect_stdout(output):
                self.assertEqual(facade.main(), 0 if middle is lease else 1)
            self.assertEqual(custody.call_count, 3)
            self.assertEqual(process.call_count, 3 if middle is lease else 2)
            payload = json.loads(output.getvalue())
            if middle is not lease:
                self.assertEqual((payload["error"], payload["effect"]), ("lease_lost", "not_dispatched"))
            self.assertNotIn("login_button", output.getvalue())
            evidence.finish_run.assert_called_once()
            evidence.release_run.assert_called_once()

    def docs_config(self):
        return {
            "schema": 1, "timeout_seconds": 2, "output_limit_bytes": 4096,
            "providers": {"google-android": {"executable": "/tool", "version": "1"}},
        }

    def test_docs_without_recording_needs_no_store_source_or_lease(self):
        native_class = facade.load_bundle()["android_tools_native"].NativeResult
        for action, arguments in (("search", {"query": "Compose"}), ("fetch", {"url": "kb://guide"})):
            for full in (False, True):
                for error in (None, "provider_failed"):
                    config = self.docs_config()
                    if full:
                        config.update(source_root="/missing", records_directory="/unavailable", lease=None)
                        config["providers"]["mobile-native"] = {"unavailable": True}
                    result = native_class("completed", "not_applicable", error=error)
                    native, evidence = Mock(), Mock()
                    native.execute_android_native.return_value = result
                    output = io.StringIO()
                    with self.subTest(action=action, full=full, error=error), patch.object(
                        facade, "read_private", return_value=config
                    ), patch.object(facade, "load_bundle", return_value={
                        "android_tools_native": native, "android_tools_evidence": evidence,
                    }), patch.object(facade, "custody", side_effect=AssertionError("no lease needed")), patch.object(
                        sys, "argv", ["android-tools", "--config", "/private/config", "docs", action,
                                      "--arguments", json.dumps(arguments)]
                    ), redirect_stdout(output):
                        self.assertEqual(facade.main(), 0 if error is None else 1)
                    payload = json.loads(output.getvalue())
                    self.assertIsNone(payload["local_manifest"])
                    self.assertEqual(payload["error"], error)
                    evidence.assert_not_called()
                    self.assertEqual(evidence.mock_calls, [])
                    native.execute_android_native.assert_called_once_with(
                        "google-android", f"docs.{action}", arguments,
                        executable=Path("/tool"), expected_version="1",
                        timeout_s=2, output_limit_bytes=4096,
                    )

    def test_minimal_docs_config_does_not_admit_recorded_device_or_preview(self):
        for family, action, extra in (("docs", "search", ["--record"]),
                                      ("device", "tree", []), ("preview", "list", [])):
            with self.subTest(family=family), patch.object(
                facade, "read_private", return_value=self.docs_config()
            ), patch.object(facade, "load_bundle") as bundle, patch.object(
                sys, "argv", ["android-tools", "--config", "/config", family, action, *extra]
            ), self.assertRaisesRegex(facade.Error, "unsupported_configuration"):
                facade.main()
            bundle.assert_not_called()

    def test_docs_configuration_still_validates_limits_provider_and_unknown_keys(self):
        for change in (
            {"schema": 2}, {"extra": True}, {"timeout_seconds": True},
            {"timeout_seconds": 301}, {"output_limit_bytes": 4095},
            {"providers": {}}, {"providers": {"google-android": {"executable": "relative", "version": "1"}}},
        ):
            with self.subTest(change=change), patch.object(
                facade, "read_private", return_value={**self.docs_config(), **change}
            ), self.assertRaises(facade.Error):
                facade.configuration(Path("/config"), docs_only=True)

    def test_docs_unknown_action_and_record_on_other_family_fail_before_config(self):
        for family, action, extra in (("docs", "future", []), ("preview", "list", ["--record"])):
            with patch.object(facade, "configuration") as config, patch.object(
                sys, "argv", ["android-tools", "--config", "/config", family, action, *extra]
            ), self.assertRaises(facade.Error):
                facade.main()
            config.assert_not_called()

    def test_explicit_docs_and_both_preview_operations_keep_recording(self):
        native_class = facade.load_bundle()["android_tools_native"].NativeResult
        for family, action, extra in (("docs", "search", ["--record"]),
                                      ("preview", "list", []), ("preview", "render", [])):
            config = self.docs_config()
            config.update(source_root="/source", records_directory="/records",
                          retention={"max_bytes": 500000000, "max_age_seconds": 604800})
            native, evidence = Mock(), Mock()
            native.execute_android_native.return_value = native_class("completed", "not_applicable")
            evidence.begin_run.return_value = SimpleNamespace(staging_directory=Path("/stage"))
            evidence.reservation_for_operation.return_value = 100
            evidence.finish_run.return_value = Path("/records/id/manifest.json")
            output = io.StringIO()
            with self.subTest(family=family, action=action), patch.object(
                facade, "configuration", return_value=config
            ), patch.object(facade, "load_bundle", return_value={
                "android_tools_native": native, "android_tools_evidence": evidence,
            }), patch.object(sys, "argv", [
                "android-tools", "--config", "/config", family, action, *extra,
            ]), redirect_stdout(output):
                self.assertEqual(facade.main(), 0)
            self.assertEqual(json.loads(output.getvalue())["local_manifest"], "/records/id/manifest.json")
            evidence.begin_run.assert_called_once()
            evidence.finish_run.assert_called_once()
            evidence.release_run.assert_called_once_with(evidence.begin_run.return_value)
            self.assertEqual(native.execute_android_native.call_args.kwargs["source_root"], Path("/source"))
            self.assertEqual(native.execute_android_native.call_args.kwargs["staging_dir"], Path("/stage"))

    def test_unqualified_bundle_rejected(self):
        with patch.object(facade, "BUNDLE_HASHES", {"absent.py": "0" * 64}):
            with self.assertRaises(facade.Error):
                facade.load_bundle()

    def test_bundle_executes_verified_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            content = b"BUNDLE_PROTOCOL = 1\nVALUE = 42\n"
            (root / "sample.py").write_bytes(content)
            with patch.object(facade, "__file__", str(root / "android-tools")), patch.object(
                facade, "BUNDLE_HASHES", {"sample.py": hashlib.sha256(content).hexdigest()}
            ):
                self.assertEqual(facade.load_bundle()["sample"].VALUE, 42)
                (root / "sample.py").write_bytes(b"raise AssertionError('must not execute')\n")
                with self.assertRaises(facade.Error):
                    facade.load_bundle()

    def test_stable_bundle_reader_rejects_unsafe_files_and_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "module.py"
            path.write_bytes(b"BUNDLE_PROTOCOL = 1\n")
            path.chmod(0o600)
            self.assertEqual(facade._read_stable_file(path)[1]["size_bytes"], path.stat().st_size)

            path.chmod(0o622)
            with self.assertRaisesRegex(facade.Error, "bundle_unsafe"):
                facade._read_stable_file(path)
            path.chmod(0o600)
            link = root / "link.py"
            link.symlink_to(path)
            with self.assertRaises(facade.Error):
                facade._read_stable_file(link)

            directory_path = root / "directory.py"
            directory_path.mkdir()
            with self.assertRaisesRegex(facade.Error, "bundle_unsafe"):
                facade._read_stable_file(directory_path)
            oversize_path = root / "oversize.py"
            oversize_path.write_bytes(b"x" * (facade.MAX_BUNDLE_FILE_BYTES + 1))
            oversize_path.chmod(0o600)
            with self.assertRaisesRegex(facade.Error, "bundle_unsafe"):
                facade._read_stable_file(oversize_path)
            fifo = root / "pipe.py"
            os.mkfifo(fifo)
            with self.assertRaisesRegex(facade.Error, "bundle_unsafe"):
                facade._read_stable_file(fifo)
            path.chmod(0o600)
            with patch.object(facade.os, "getuid", return_value=os.getuid() + 1):
                with self.assertRaisesRegex(facade.Error, "bundle_unsafe"):
                    facade._read_stable_file(path)
            hardlink = root / "hardlink.py"
            os.link(path, hardlink)
            with self.assertRaisesRegex(facade.Error, "bundle_unsafe"):
                facade._read_stable_file(path)

    def test_stable_bundle_reader_rejects_replacement_growth_and_truncation(self):
        for case in ("replace", "growth", "truncate"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path = root / "module.py"
                path.write_bytes(b"x" * 128)
                path.chmod(0o600)
                original_fstat = os.fstat
                calls = 0

                def fstat(descriptor):
                    nonlocal calls
                    calls += 1
                    before = original_fstat(descriptor)
                    if calls == 2 and case == "replace":
                        replacement = root / "replacement.py"
                        replacement.write_bytes(b"x" * 128)
                        replacement.chmod(0o600)
                        replacement.replace(path)
                    return before

                original_read = os.read
                reads = 0

                def read(descriptor, count):
                    nonlocal reads
                    raw = original_read(descriptor, count)
                    reads += 1
                    if reads == 1 and case in {"growth", "truncate"}:
                        path.write_bytes(b"x" * (256 if case == "growth" else 64))
                        path.chmod(0o600)
                    return raw

                with patch.object(facade.os, "fstat", side_effect=fstat), patch.object(
                    facade.os, "read", side_effect=read
                ), self.assertRaisesRegex(facade.Error, "bundle_unstable"):
                    facade._read_stable_file(path)

    def test_loaded_bundle_metadata_describes_the_verified_module_bytes(self):
        bundle = facade.load_bundle()
        self.assertEqual(set(bundle.files), set(facade.BUNDLE_HASHES))
        for filename, expected in facade.BUNDLE_HASHES.items():
            metadata = bundle.files[filename]
            self.assertEqual(metadata["sha256"], expected)
            self.assertEqual(metadata["size_bytes"], Path(metadata["path"]).stat().st_size)
            self.assertEqual(Path(metadata["path"]), SOURCE.parent / filename)

    def test_bundle_qualification_returns_only_fixed_contracts_and_verified_metadata(self):
        with patch.object(facade, "read_private", side_effect=AssertionError("config read")), patch.object(
            facade, "configuration", side_effect=AssertionError("config admission")
        ), patch.object(facade, "custody", side_effect=AssertionError("custody operation")):
            result = facade.qualify_bundle()
        bundle = facade.load_bundle()
        self.assertEqual(set(result), {"schema", "installation_id", "contracts", "custody"})
        self.assertEqual(result["schema"], "android-tools-bundle-qualification-v1")
        self.assertEqual(result["contracts"], facade.BUNDLE_CONTRACTS)
        self.assertEqual(
            result["custody"],
            {key: bundle.files["android_tools_custody.py"][key]
             for key in ("path", "size_bytes", "sha256")},
        )
        identity = {
            "launcher_sha256": hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
            "bundle_sha256s": {
                name: bundle.files[name]["sha256"] for name in sorted(facade.BUNDLE_HASHES)
            },
        }
        canonical = json.dumps(
            identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")
        self.assertEqual(result["installation_id"], hashlib.sha256(canonical).hexdigest())
        emitted = json.dumps(result, sort_keys=True).encode("utf-8") + b"\n"
        self.assertLessEqual(
            len(emitted),
            facade.MAX_QUALIFICATION_BYTES,
        )

    def test_bundle_qualification_cli_needs_no_options_or_config(self):
        output = io.StringIO()
        with patch.object(sys, "argv", ["android-tools", "bundle", "qualify"]), redirect_stdout(output):
            self.assertEqual(facade.main(), 0)
        self.assertEqual(json.loads(output.getvalue()), facade.qualify_bundle())

    def test_pair_rollback_restores_captured_qualification_raw(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            filenames = (
                "android-tools",
                "android_tools_native.py",
                "android_tools_evidence.py",
                "android_tools_custody.py",
            )
            for filename in filenames:
                source = SOURCE.parent / filename
                destination = root / filename
                destination.write_bytes(source.read_bytes())
                destination.chmod(0o700 if filename == "android-tools" else 0o600)

            launcher = root / "android-tools"
            evidence = root / "android_tools_evidence.py"
            old_launcher = launcher.read_bytes()
            old_evidence = evidence.read_bytes()

            def qualify():
                return subprocess.run(
                    [sys.executable, str(launcher), "bundle", "qualify"],
                    cwd=root,
                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                    capture_output=True,
                    timeout=15,
                )

            old_result = qualify()
            self.assertEqual(old_result.returncode, 0, old_result.stdout + old_result.stderr)
            old_raw = old_result.stdout
            historical_context = root / "prepared-context.json"
            historical_bytes = json.dumps(
                {"qualification_raw": old_raw.decode("utf-8")},
                sort_keys=True,
            ).encode("utf-8")
            historical_context.write_bytes(historical_bytes)
            historical_context.chmod(0o600)

            candidate_evidence = old_evidence + b"\n# isolated candidate pair\n"
            evidence.write_bytes(candidate_evidence)
            evidence.chmod(0o600)
            old_digest = hashlib.sha256(old_evidence).hexdigest()
            candidate_digest = hashlib.sha256(candidate_evidence).hexdigest()
            launcher_text = old_launcher.decode("utf-8")
            old_pin = f'"android_tools_evidence.py": "{old_digest}"'
            self.assertEqual(launcher_text.count(old_pin), 1)
            launcher.write_text(
                launcher_text.replace(
                    old_pin, f'"android_tools_evidence.py": "{candidate_digest}"',
                ),
                encoding="utf-8",
            )
            launcher.chmod(0o700)

            candidate_result = qualify()
            self.assertEqual(candidate_result.returncode, 0, candidate_result.stderr)
            self.assertNotEqual(
                json.loads(candidate_result.stdout)["installation_id"],
                json.loads(old_raw)["installation_id"],
            )
            self.assertNotEqual(historical_bytes, json.dumps(
                {"qualification_raw": candidate_result.stdout.decode("utf-8")},
                sort_keys=True,
            ).encode("utf-8"))
            self.assertEqual(historical_context.read_bytes(), historical_bytes)

            launcher.write_bytes(old_launcher)
            launcher.chmod(0o700)
            evidence.write_bytes(old_evidence)
            evidence.chmod(0o600)
            self.assertEqual(hashlib.sha256(launcher.read_bytes()).hexdigest(),
                             hashlib.sha256(old_launcher).hexdigest())
            self.assertEqual(hashlib.sha256(evidence.read_bytes()).hexdigest(),
                             old_digest)
            rollback_result = qualify()
            self.assertEqual(rollback_result.returncode, 0, rollback_result.stderr)
            self.assertEqual(rollback_result.stdout, old_raw)
            self.assertEqual(historical_context.read_bytes(), historical_bytes)

    def test_relative_config_named_bundle_keeps_existing_docs_dispatch(self):
        native = facade.load_bundle()["android_tools_native"]
        result = native.NativeResult("completed", "not_applicable")
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "bundle"
            config_path.write_text(json.dumps(self.docs_config()), encoding="utf-8")
            config_path.chmod(0o600)
            previous_cwd = Path.cwd()
            try:
                os.chdir(directory)
                output = io.StringIO()
                with patch.object(facade, "load_bundle", return_value={
                    "android_tools_native": native,
                }), patch.object(
                    native, "execute_android_native", return_value=result,
                ) as execute, patch.object(sys, "argv", [
                    "android-tools", "--config", "bundle", "docs", "search",
                    "--arguments", '{"query":"Compose"}',
                ]), redirect_stdout(output):
                    self.assertEqual(facade.main(), 0)
                self.assertIsNone(json.loads(output.getvalue())["local_manifest"])
                execute.assert_called_once()
            finally:
                os.chdir(previous_cwd)

    def test_bundle_qualification_rejects_all_extra_and_unknown_arguments(self):
        cases = (
            ["bundle", "qualify", "--record"],
            ["bundle", "qualify", "--config", "/private/config"],
            ["bundle", "qualify", "--include-artifacts"],
            ["bundle", "qualify", "--helper", "/private/helper"],
            ["bundle", "qualify", "--operation", "device.launch"],
            ["--record", "bundle", "qualify"],
            ["--config", "/private/config", "bundle", "qualify"],
            ["bundle", "unsupported"],
        )
        for arguments in cases:
            with self.subTest(arguments=arguments), patch.object(
                facade, "load_bundle", side_effect=AssertionError("invalid invocation loaded bundle")
            ), patch.object(
                facade, "configuration", side_effect=AssertionError("invalid invocation read config")
            ), patch.object(sys, "argv", ["android-tools", *arguments]), self.assertRaisesRegex(
                facade.Error, "bundle_qualification_arguments_rejected"
            ):
                facade.main()

    def test_bundle_qualification_invalid_cli_emits_only_bounded_failure_json(self):
        result = subprocess.run(
            [sys.executable, "-B", str(SOURCE), "bundle", "qualify", "--record"],
            cwd=SOURCE.parent,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stderr, b"")
        self.assertLessEqual(len(result.stdout), facade.MAX_QUALIFICATION_BYTES)
        value = json.loads(result.stdout)
        self.assertEqual(set(value), {"error", "effect"})
        self.assertEqual(value["error"], "bundle_qualification_arguments_rejected")
        self.assertNotIn("schema", value)

    def test_bundle_qualification_requires_the_public_custody_marker_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            launcher = root / "android-tools"
            launcher.write_text("#!/usr/bin/env python3\n")
            launcher.chmod(0o700)
            custody_path = root / "android_tools_custody.py"
            content = (
                b"BUNDLE_PROTOCOL = 1\n"
                b"CUSTODY_API_VERSION = 1\n"
                b"CUSTODY_MARKER_PROTOCOL = 2\n"
            )
            custody_path.write_bytes(content)
            custody_path.chmod(0o600)
            with patch.object(facade, "__file__", str(launcher)), patch.object(
                facade, "BUNDLE_HASHES", {
                    "android_tools_custody.py": hashlib.sha256(content).hexdigest(),
                }
            ), self.assertRaisesRegex(facade.Error, "custody_marker_mismatch"):
                facade.qualify_bundle()

    def test_source_bundle_hashes_match_and_mixed_native_bundle_is_rejected(self):
        for filename in facade.BUNDLE_HASHES:
            source = SOURCE.parent / filename
            self.assertEqual(
                facade.BUNDLE_HASHES[filename],
                hashlib.sha256(source.read_bytes()).hexdigest(),
            )
        facade.load_bundle()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for filename in facade.BUNDLE_HASHES:
                (root / filename).write_bytes((SOURCE.parent / filename).read_bytes())
            with patch.object(facade, "__file__", str(root / "android-tools")):
                facade.load_bundle()
                for filename in facade.BUNDLE_HASHES:
                    sibling = root / filename
                    original = sibling.read_bytes()
                    sibling.write_bytes(original + b"\n")
                    with self.subTest(filename=filename), self.assertRaisesRegex(
                            facade.Error, "bundle_mismatch"):
                        facade.load_bundle()
                    sibling.write_bytes(original)

    def test_private_binding_required(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "binding.json"
            path.write_text("{}")
            path.chmod(0o644)
            with self.assertRaises(facade.Error):
                facade.read_private(path)
            path.chmod(0o600)
            self.assertEqual(facade.read_private(path), {})

    def test_custody_api_version_is_checked_after_byte_qualification(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for version in (None, 0, 2):
                content = b"BUNDLE_PROTOCOL = 1\n"
                if version is not None:
                    content += f"CUSTODY_API_VERSION = {version}\n".encode()
                (root / "android_tools_custody.py").write_bytes(content)
                with patch.object(facade, "__file__", str(root / "android-tools")), patch.object(
                        facade, "BUNDLE_HASHES", {
                            "android_tools_custody.py": hashlib.sha256(content).hexdigest(),
                        }
                ), self.assertRaisesRegex(facade.Error, "custody_api_mismatch"):
                    facade.load_bundle()
            content = b"BUNDLE_PROTOCOL = 1\nCUSTODY_API_VERSION = 1\n"
            (root / "android_tools_custody.py").write_bytes(content)
            with patch.object(facade, "__file__", str(root / "android-tools")), patch.object(
                    facade, "BUNDLE_HASHES", {
                        "android_tools_custody.py": hashlib.sha256(content).hexdigest(),
                    }
            ):
                self.assertEqual(
                    facade.load_bundle()["android_tools_custody"].CUSTODY_API_VERSION, 1,
                )

    def test_managed_projection_includes_complete_qualified_bundle(self):
        sync = runpy.run_path(str(SOURCE.parents[2] / "scripts/sync-project-adapters"))
        profile = SimpleNamespace(
            schema_version=3, kit_managed_adapters=["android_tools"],
            kit_managed_commands=[], commands={},
            adapters={"android_tools": ".kent/adapters/android/android-tools"},
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            plans, _ = sync["plan_project_synchronization"](profile, root, update=False)
            expected = {"android-tools", *facade.BUNDLE_HASHES}
            self.assertEqual({plan.target.name for plan in plans}, expected)
            for plan in plans:
                sync["apply_synchronization"](plan)
                self.assertEqual(plan.target.read_bytes(), (SOURCE.parent / plan.target.name).read_bytes())
            target = root / ".kent/adapters/android"
            with patch.object(facade, "__file__", str(target / "android-tools")):
                self.assertEqual(set(facade.load_bundle()), {
                    name.removesuffix(".py") for name in facade.BUNDLE_HASHES
                })
            custody = target / "android_tools_custody.py"
            custody.write_bytes(custody.read_bytes() + b"\n")
            before = {name: (target / name).read_bytes() for name in expected}
            with self.assertRaisesRegex(ValueError, "differs"):
                sync["plan_project_synchronization"](profile, root, update=False)
            self.assertEqual(before, {name: (target / name).read_bytes() for name in expected})
            plans, _ = sync["plan_project_synchronization"](profile, root, update=True)
            for plan in plans:
                sync["apply_synchronization"](plan)
            with patch.object(facade, "__file__", str(target / "android-tools")):
                facade.load_bundle()

    def test_missing_run_is_not_ownership(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(facade.Error):
                facade.custody(facade.load_bundle()["android_tools_custody"], {}, "emulator-5576")

    def test_retention_defaults_and_explicit_bounds(self):
        config = {
            "schema": 1, "source_root": "/source", "records_directory": "/records",
            "timeout_seconds": 120, "output_limit_bytes": 1048576,
            "providers": {name: {"executable": "/tool", "version": "1"}
                          for name in ("mobile-native", "google-android")},
            "lease": {"schema": 1, "executable": "/lease", "pool": "/pool",
                      "runs_directory": "/runs", "profiles": {"ui": "clean"}},
        }
        with patch.object(facade, "read_private", return_value=dict(config)):
            self.assertEqual(facade.configuration(Path("/config"))["retention"],
                             {"max_bytes": 500000000, "max_age_seconds": 604800})
        for limits in (
            {"max_bytes": True, "max_age_seconds": 604800},
            {"max_bytes": 0, "max_age_seconds": 604800},
            {"max_bytes": 500000000, "max_age_seconds": 0},
            {"max_bytes": 500000000},
            {"max_bytes": 500000000, "max_age_seconds": 604800, "extra": 1},
        ):
            with self.subTest(limits=limits), patch.object(
                facade, "read_private", return_value={**config, "retention": limits}
            ), self.assertRaisesRegex(facade.Error, "invalid_retention"):
                facade.configuration(Path("/config"))
        limits = {"max_bytes": 10000000, "max_age_seconds": 3600}
        with patch.object(facade, "read_private",
                          return_value={**config, "retention": limits}):
            self.assertEqual(facade.configuration(Path("/config"))["retention"], limits)

    def test_admission_rejection_precedes_dispatch_and_run_is_released(self):
        config = {
            "records_directory": "/records", "source_root": "/source",
            "output_limit_bytes": 1048576, "timeout_seconds": 120,
            "retention": {"max_bytes": 500000000, "max_age_seconds": 604800},
            "providers": {"google-android": {"executable": "/tool", "version": "1"}},
        }
        handle = SimpleNamespace(staging_directory=Path("/stage"))
        for failure in ("admission", "native", "finish", "interrupt"):
            evidence = Mock()
            native = Mock()
            evidence.begin_run.return_value = handle
            evidence.reservation_for_operation.return_value = 2000000
            native.execute_android_native.return_value = SimpleNamespace(error=None)
            if failure == "admission":
                evidence.begin_run.side_effect = ValueError("storage_capacity")
            elif failure == "finish":
                evidence.finish_run.side_effect = ValueError("write_failed")
            else:
                native.execute_android_native.side_effect = (
                    KeyboardInterrupt() if failure == "interrupt" else ValueError("native_failed")
                )
            with self.subTest(failure=failure), patch.object(
                facade, "configuration", return_value=config
            ), patch.object(facade, "load_bundle", return_value={
                "android_tools_native": native, "android_tools_evidence": evidence,
            }), patch.object(sys, "argv", [
                "android-tools", "--config", "/config", "docs", "search",
                "--arguments", '{"query":"Compose"}', "--record",
            ]), self.assertRaises((ValueError, KeyboardInterrupt)):
                facade.main()
            if failure == "admission":
                native.execute_android_native.assert_not_called()
                evidence.release_run.assert_not_called()
            else:
                evidence.release_run.assert_called_once_with(handle)
            self.assertEqual(evidence.begin_run.call_args.kwargs, {
                "max_bytes": 500000000, "max_age_seconds": 604800,
                "reservation_bytes": 2000000,
            })

    def test_dpad_keys_use_custody_and_evidence_path(self):
        sentinel_custody = object()
        result_type = make_dataclass("DpadResult", [
            ("transport", str), ("effect", str), ("error", str),
            ("data", dict), ("artifacts", tuple),
        ])
        config = {
            "records_directory": "/records", "source_root": "/source",
            "output_limit_bytes": 1048576, "timeout_seconds": 120,
            "retention": {"max_bytes": 500000000, "max_age_seconds": 604800},
            "providers": {"mobile-native": {"executable": "/native", "version": "1"}},
        }
        aliases = ("up", "down", "left", "right", "center")
        for key in aliases:
            with self.subTest(key=key):
                evidence, native = Mock(), Mock()
                handle = SimpleNamespace(staging_directory=Path("/stage"))
                manifest = Path("/records/run/manifest.json")
                evidence.begin_run.return_value = handle
                evidence.reservation_for_operation.return_value = 4096
                evidence.finish_run.return_value = manifest
                result = result_type("completed", "unknown", None, {"dispatched": True}, ())
                native.execute_android_native.return_value = result
                lease = {"id": "lease-123", "generation": 7}
                serial = "emulator-5554"
                arguments = {"device_serial": serial, "key": key}
                output = io.StringIO()

                with patch.object(facade, "configuration", return_value=config), patch.object(
                    facade,
                    "load_bundle",
                    return_value={
                        "android_tools_native": native,
                        "android_tools_evidence": evidence,
                        "android_tools_custody": sentinel_custody,
                    },
                ) as bundle, patch.object(facade, "custody", side_effect=[lease, lease]) as custody, patch.object(
                    sys,
                    "argv",
                    [
                        "android-tools", "--config", "/config", "device", "key",
                        "--arguments", json.dumps(arguments),
                    ],
                ), redirect_stdout(output):
                    self.assertEqual(facade.main(), 0)

                payload = json.loads(output.getvalue())
                self.assertEqual(payload["effect"], "unknown")
                self.assertEqual(payload["data"], {"dispatched": True})
                self.assertEqual(payload["local_manifest"], str(manifest))
                self.assertEqual(custody.call_count, 2)
                bundle.assert_called_once_with()
                for call_args in custody.call_args_list:
                    self.assertEqual(call_args.args, (sentinel_custody, config, serial))
                self.assertEqual(
                    evidence.begin_run.call_args.args,
                    (
                        Path("/records"),
                        "device.key",
                        "mobile-native",
                        {
                            "lease_id": lease["id"],
                            "generation": lease["generation"],
                            "device_serial": serial,
                        },
                    ),
                )
                self.assertEqual(evidence.begin_run.call_args.kwargs, {
                    "max_bytes": 500000000,
                    "max_age_seconds": 604800,
                    "reservation_bytes": 4096,
                })
                native.execute_android_native.assert_called_once()
                self.assertEqual(
                    native.execute_android_native.call_args.args,
                    ("mobile-native", "device.key", arguments),
                )
                self.assertEqual(
                    native.execute_android_native.call_args.kwargs,
                    {
                        "executable": Path("/native"),
                        "expected_version": "1",
                        "timeout_s": 120,
                        "output_limit_bytes": 1048576,
                        "source_root": Path("/source"),
                        "staging_dir": handle.staging_directory,
                    },
                )
                evidence.finish_run.assert_called_once_with(handle, result)
                evidence.release_run.assert_called_once_with(handle)

    def test_dpad_keys_are_blocked_before_evidence_without_valid_lease(self):
        config = {
            "records_directory": "/records", "source_root": "/source",
            "output_limit_bytes": 1048576, "timeout_seconds": 120,
            "retention": {"max_bytes": 500000000, "max_age_seconds": 604800},
            "providers": {"mobile-native": {"executable": "/native", "version": "1"}},
        }
        failures = {
            "missing": facade.Error("owned_run_required"),
            "foreign": facade.Error("lease_lost_or_foreign"),
            "expired": facade.Error("lease_lost_or_foreign"),
        }
        for key in ("up", "down", "left", "right", "center"):
            for failure_name, failure in failures.items():
                with self.subTest(key=key, failure=failure_name):
                    evidence, native = Mock(), Mock()
                    with patch.object(
                        facade, "configuration", return_value=config
                    ), patch.object(
                        facade,
                        "load_bundle",
                        return_value={
                            "android_tools_native": native,
                            "android_tools_evidence": evidence,
                            "android_tools_custody": Mock(),
                        },
                    ), patch.object(
                        facade, "custody", side_effect=failure
                    ), patch.object(
                        sys,
                        "argv",
                        [
                            "android-tools", "--config", "/config", "device", "key",
                            "--arguments",
                            json.dumps({
                                "device_serial": "emulator-5554",
                                "key": key,
                            }),
                        ],
                    ), self.assertRaises(facade.Error):
                        facade.main()

                    evidence.begin_run.assert_not_called()
                    native.execute_android_native.assert_not_called()

    def test_uncertain_drain_preserves_handoff_outcome_and_releases_record(self):
        sentinel_custody = object()
        result_type = make_dataclass("Result", [
            ("transport", str), ("effect", str), ("error", str),
            ("data", dict), ("artifacts", tuple),
        ])
        result = result_type("unknown", "unknown", "drain_unknown", {}, ())
        config = {
            "records_directory": "/records", "source_root": "/source",
            "output_limit_bytes": 1048576, "timeout_seconds": 120,
            "retention": {"max_bytes": 500000000, "max_age_seconds": 604800},
            "providers": {"mobile-native": {"executable": "/tool", "version": "1"}},
        }
        for marker_failure in (False, True):
            evidence, native = Mock(), Mock()
            native.execute_android_native.return_value = result
            evidence.finish_run.return_value = Path("/records/id/manifest.json")
            output = io.StringIO()
            with self.subTest(marker_failure=marker_failure), patch.object(
                facade, "configuration", return_value=config
            ), patch.object(facade, "load_bundle", return_value={
                "android_tools_native": native, "android_tools_evidence": evidence,
                "android_tools_custody": sentinel_custody,
            }) as bundle, patch.object(facade, "custody", side_effect=[
                {"id": "lease", "generation": 1}, facade.Error("lease_lost"),
            ]), patch.object(facade, "handoff_uncertain",
                             side_effect=OSError() if marker_failure else None) as handoff, patch.object(
                sys, "argv", ["android-tools", "--config", "/config", "device", "tap",
                              "--arguments", '{"device_serial":"emulator-5576"}']
            ), redirect_stdout(output):
                self.assertEqual(facade.main(), 1)
            bundle.assert_called_once_with()
            handoff.assert_called_once_with(sentinel_custody)
            payload = json.loads(output.getvalue())
            self.assertEqual(payload["error"], "drain_unknown")
            self.assertEqual(payload["lease_handoff"],
                             "handoff_unknown" if marker_failure else "uncertainty_recorded")
            self.assertIs(evidence.finish_run.call_args.args[1], result)
            evidence.release_run.assert_called_once_with(evidence.begin_run.return_value)

    def test_facade_delegates_to_qualified_public_custody_without_remote_marker(self):
        module = facade.load_bundle()["android_tools_custody"]
        borrowed = Mock()
        borrowed.__enter__ = Mock(return_value=borrowed)
        borrowed.__exit__ = Mock(return_value=None)
        current = {"id": "original", "generation": 1}
        borrowed.check.return_value = current
        with patch.object(facade, "load_bundle", side_effect=AssertionError("must reuse module")), patch.object(
                module, "borrow_device", return_value=borrowed) as borrow:
            self.assertEqual(facade.custody(module, {"lease": {"fixture": 1}}, "emulator-5576"), current)
            borrow.assert_called_once_with({"fixture": 1}, "emulator-5576")
            borrowed.begin_remote_execution.assert_not_called()
            borrowed.confirm_remote_stopped.assert_not_called()
            for reason in ("lease_lost_or_foreign", "lease_owner_not_running"):
                borrowed.check.side_effect = module.Error(reason)
                with self.assertRaisesRegex(facade.Error, reason):
                    facade.custody(module, {"lease": {"fixture": 1}}, "emulator-5576")

    def test_uncertainty_marker_survives_owner_resource_teardown(self):
        from test_resource_lease_client import FAKE, SCRIPT
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pool = root / "pool"
            pool.mkdir()
            executable = root / "resource-lease"
            executable.write_text(FAKE)
            executable.chmod(0o700)
            runs = root / "runs"
            config = root / "config.json"
            config.write_text(json.dumps({
                "schema": 1, "executable": str(executable), "pool": str(pool),
                "runs_directory": str(runs), "profiles": {"ui.clean": "clean"},
            }))
            config.chmod(0o600)
            code = (
                "import runpy; "
                f"scope=runpy.run_path({str(SOURCE)!r},run_name='facade_fixture'); "
                "scope['handoff_uncertain'](scope['load_bundle']()['android_tools_custody']); raise SystemExit(1)"
            )
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "run", "--config", str(config),
                 "--profile", "ui.clean", "--owner", "fixture", "--",
                 sys.executable, "-c", code],
                capture_output=True, timeout=15,
            )
            self.assertNotEqual(result.returncode, 0)
            statuses = list(runs.glob("*/status.json"))
            self.assertEqual(len(statuses), 1)
            status = json.loads(statuses[0].read_text())
            self.assertEqual(status["phase"], "failed")
            self.assertEqual(status["command_stop"], "unconfirmed")
            self.assertEqual(status["lease"]["state"], "completed")
            self.assertFalse(status["lease"]["cleanup_pending"])
            self.assertIn("command stop is uncertain", status["error"])
            self.assertEqual((pool / "calls").read_text().splitlines().count("acquire"), 1)
            self.assertEqual((pool / "calls").read_text().splitlines().count("release"), 1)
            marker = statuses[0].parent / "command-stop-uncertain.json"
            self.assertFalse(marker.exists())
            self.assertTrue(status["external_stop_unconfirmed"])
            retried = subprocess.run(
                [sys.executable, str(SCRIPT), "finish", "--run-dir", str(statuses[0].parent)],
                capture_output=True, timeout=15,
            )
            self.assertNotEqual(retried.returncode, 0)
            self.assertEqual(json.loads(retried.stdout)["phase"], "failed")
            self.assertIn("resource cleanup confirmed", json.loads(retried.stdout)["error"])


if __name__ == "__main__":
    unittest.main()
