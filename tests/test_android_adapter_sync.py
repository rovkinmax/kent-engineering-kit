import hashlib
from pathlib import Path
import runpy
import tempfile
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[1]
SYNC = runpy.run_path(str(ROOT / "scripts/sync-project-adapters"))


class AndroidAdapterSyncTests(unittest.TestCase):
    def test_preserves_project_owned_delegate_in_both_sync_modes(self):
        relative = ".kent/adapters/android/android-tools"
        profile = SimpleNamespace(
            schema_version=3, kit_managed_adapters=["resource_lease"],
            kit_managed_commands=[], commands={},
            adapters={"android_tools": relative, "resource_lease": ".kent/adapters/resource-lease"},
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            launcher = root / relative
            launcher.parent.mkdir(parents=True)
            content = b"#!/bin/sh\nexit 71\n"
            launcher.write_bytes(content)
            launcher.chmod(0o751)
            for update in (False, True):
                with self.subTest(update=update):
                    plans, results = SYNC["plan_project_synchronization"](profile, root, update=update)
                    self.assertEqual([plan.target.name for plan in plans], ["resource-lease"])
                    for plan in plans:
                        SYNC["apply_synchronization"](plan)
                    self.assertEqual(results["adapters"][0]["status"], "project-owned")
                    self.assertEqual(list(launcher.parent.iterdir()), [launcher])
                    self.assertEqual(launcher.read_bytes(), content)
                    self.assertEqual(launcher.stat().st_mode & 0o777, 0o751)

            profile.kit_managed_adapters.append("android_tools")
            with self.assertRaisesRegex(ValueError, "install the project-owned android_tools"):
                SYNC["plan_project_synchronization"](profile, root, update=True)
            marker = launcher.with_name("android-tools.project-owned")
            marker.write_text(f"sha256:{hashlib.sha256(content).hexdigest()}\n")
            for update in (False, True):
                plans, results = SYNC["plan_project_synchronization"](profile, root, update=update)
                self.assertEqual([plan.target.name for plan in plans], ["resource-lease"])
                self.assertEqual(results["adapters"][0]["status"], "project-owned")
                self.assertEqual(set(launcher.parent.iterdir()), {launcher, marker})
                self.assertEqual(launcher.read_bytes(), content)
                self.assertEqual(launcher.stat().st_mode & 0o777, 0o751)

            sibling = launcher.with_name("android_tools_native.py")
            sibling.symlink_to("missing")
            with self.assertRaisesRegex(ValueError, "legacy Android bundle siblings"):
                SYNC["plan_project_synchronization"](profile, root, update=True)
            sibling.unlink()
            launcher.write_bytes(b"#!/bin/sh\nexit 72\n")
            with self.assertRaisesRegex(ValueError, "differs from its project-owned marker"):
                SYNC["plan_project_synchronization"](profile, root, update=False)
            launcher.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "not executable"):
                SYNC["plan_project_synchronization"](profile, root, update=True)
            marker.write_text("sha256:BAD\n")
            with self.assertRaisesRegex(ValueError, "invalid project-owned marker digest"):
                SYNC["plan_project_synchronization"](profile, root, update=True)
