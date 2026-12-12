from __future__ import annotations

import ast
import hashlib
import os
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
INLINE_RUBY_SHA256 = "d04d0423c0a7cd38d6d63ef62383814841c9c78d97e9999ad0e222dde36c9e7d"
HISTORICAL_REVISIONS = {
    "7734db4443ba860f7fb17bf6986dc2bd9c4831c2": {
        "workflowkit/kit_runtime.py": False,
        "scripts/inspect-delivery-source": False,
    },
    "b9de82c42ad097f31ac9e865dc49d59f916248bf": {
        "workflowkit/kit_runtime.py": False,
        "scripts/inspect-delivery-source": False,
    },
    "9e7da4ee800d3e0e9c1bbd0d419cd87faa011dfc": {
        "workflowkit/kit_runtime.py": False,
        "scripts/inspect-delivery-source": True,
    },
    "30b908c9fc7097c0464ae67d58f891a1dd7103fb": {
        "workflowkit/kit_runtime.py": True,
        "scripts/inspect-delivery-source": True,
    },
}


def git_bytes(*arguments: str) -> bytes:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GIT_")
    }
    environment.update({
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_NO_LAZY_FETCH": "1",
    })
    return subprocess.run(
        ["git", *arguments],
        cwd=ROOT,
        env=environment,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ).stdout


def git_tree_paths(revision: str) -> set[str]:
    return {
        line.split("\t", 1)[1]
        for line in git_bytes("ls-tree", "-r", revision).decode().splitlines()
    }


class RubySourceCohortFixtureTest(unittest.TestCase):
    def test_inline_and_asset_backed_shapes_are_supported_by_the_audit(self) -> None:
        inline = ast.parse(
            'def _ruby_normalizer():\n    return r"""historical ruby"""\n'
        )
        inline_value = inline.body[0].body[0].value
        self.assertIsInstance(inline_value, ast.Constant)
        self.assertEqual(inline_value.value, "historical ruby")

        extracted = ast.parse(
            'def _ruby_normalizer():\n'
            '    return Path(__file__).with_name("ci_contract_ruby.rb").read_text()\n'
        )
        extracted_value = extracted.body[0].body[0].value
        self.assertIsInstance(extracted_value, ast.Call)
        self.assertIn(
            "ci_contract_ruby.rb",
            ast.unparse(extracted_value),
        )


@unittest.skipUnless(
    os.environ.get("KIT_TEST_HISTORY") == "1",
    "requires the explicitly prepared full-history Kit checkout",
)
class HistoricalRubySourceContractTest(unittest.TestCase):
    def test_historical_oids_keep_their_inline_ruby_and_reader_surfaces(self) -> None:
        for revision, expected_paths in HISTORICAL_REVISIONS.items():
            with self.subTest(revision=revision):
                self.assertEqual(
                    git_bytes("rev-parse", "--verify", f"{revision}^{{commit}}")
                    .decode()
                    .strip(),
                    revision,
                )
                source = git_bytes(
                    "show",
                    f"{revision}:workflowkit/ci_contract.py",
                ).decode("utf-8")
                module = ast.parse(source)
                normalizer = next(
                    node for node in module.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == "_ruby_normalizer"
                )
                program = normalizer.body[0].value.value
                self.assertIsInstance(program, str)
                self.assertEqual(
                    hashlib.sha256(program.encode("utf-8")).hexdigest(),
                    INLINE_RUBY_SHA256,
                )
                tree_paths = git_tree_paths(revision)
                self.assertNotIn("workflowkit/ci_contract_ruby.rb", tree_paths)
                for path, expected in expected_paths.items():
                    self.assertEqual(path in tree_paths, expected, path)
