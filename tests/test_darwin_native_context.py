"""Tests for the opt-in Darwin native observer and its privacy boundary."""

import os
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile
import traceback
import unittest
from unittest.mock import Mock, patch

from workflowkit import operations as op


class DarwinNativeContextTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.kent = self.root / "kent-with-padding"
        self.kent.touch()
        self.database = self.root / "main.sqlite3"
        self.database.touch()
        self.pid = 143
        self.port = 24680
        self.birth = (1796800000, 7721)
        self.command = [str(self.kent), "serve", "--persistence-root", str(self.root)]
        self.descriptors = ([10, 20], [30, 40])
        self.listener = {"pid": self.pid}
        self.record = self.make_record()

    def make_record(self, command=None):
        path = os.fsencode(self.kent) + b"\0"
        path += b"\0" * (-len(path) % 8)
        return struct.pack("=i", 4) + path + b"\0".join(
            os.fsencode(arg) for arg in (self.command if command is None else command)
        ) + b"\0PRIVATE_ENV=never-copy-this\0"

    def kernel(self, raw, *, error=False, stale_size=False, short=False):
        buffer = None

        def read(mib, output):
            nonlocal buffer
            if mib == (1, 8):
                struct.pack_into("=i", output, 0, 8192)
                return 4
            self.assertEqual(mib, (1, 49, self.pid))
            if output is None:
                return ((len(raw) + 3) & ~3) + (4 if stale_size and buffer is not None else 0)
            buffer = output
            output[:len(raw)] = raw
            if error:
                raise op.EffectBlocked("Darwin native process data is unavailable")
            return len(raw) - 4 if short else len(raw)

        return read, lambda: buffer

    def test_private_record_and_wipe_on_success_and_failure(self):
        malformed = self.command[:]
        malformed[2] = "never-copy-this"
        for raw, options in (
            (self.record, {}),
            (self.make_record(malformed), {}),
            (self.record, {"error": True}),
            (self.record, {"short": True}),
            (self.record, {"stale_size": True}),
        ):
            with self.subTest(options=options, valid=raw == self.record and not options):
                read, buffer = self.kernel(raw, **options)
                if raw == self.record and not options:
                    self.assertEqual(op._darwin_exact_argv(read, self.pid, self.kent, self.root), self.command)
                else:
                    with self.assertRaises(op.EffectBlocked) as failure:
                        op._darwin_exact_argv(read, self.pid, self.kent, self.root)
                    self.assertNotIn("never-copy-this", "".join(traceback.format_exception(failure.exception)))
                self.assertIsNotNone(buffer())
                self.assertFalse(any(buffer()))

    def test_argv_parser_rejects_malformed_fields(self):
        endpoint = self.record.index(b"PRIVATE_ENV")
        wrong_count = bytearray(self.record)
        wrong_count[0] = 5
        bad_encoding = bytearray(self.record)
        bad_encoding[5] = 0xff
        path_end = 4 + len(os.fsencode(self.kent))
        bad_padding = bytearray(self.record)
        bad_padding[path_end + 1] = ord("X")
        for raw in (wrong_count, bad_encoding, bad_padding, *[self.record[:i] for i in range(endpoint)]):
            with self.assertRaises(op.EffectBlocked):
                op._darwin_parse_argv(bytearray(raw), len(raw), self.kent, self.root)

    def test_same_uid_foreign_pid_and_pre_read_changes_cannot_reach_argv(self):
        for boundary in ("executable", "database", "listener", "birth"):
            with self.subTest(boundary=boundary):
                read = Mock(side_effect=AssertionError("read of unadmitted process"))
                ids = [self.birth, (self.birth[0], self.birth[1] + 1)] if boundary == "birth" else [self.birth] * 2
                errors = {"executable": "executable mismatch", "database": "database mismatch"}
                with (
                    patch.object(op, "_darwin_birth", side_effect=ids),
                    patch.object(op, "_darwin_descriptor_evidence", **(
                        {"side_effect": op.EffectBlocked(errors[boundary])} if boundary in errors
                        else {"return_value": self.descriptors}
                    )),
                    patch.object(op, "_native_listener_evidence", **(
                        {"side_effect": op.EffectBlocked("foreign listener")} if boundary == "listener"
                        else {"return_value": self.listener}
                    )),
                    self.assertRaises(op.EffectBlocked),
                ):
                    op._darwin_qualified_process(read, self.pid, self.port, self.kent, self.root, self.database)
                read.assert_not_called()

    def test_complete_bracket_and_post_read_change(self):
        observed = []

        def sample(label, value):
            def call(*_args):
                observed.append(label)
                return value
            return call

        with (
            patch.object(op, "_darwin_birth", side_effect=sample("birth", self.birth)),
            patch.object(op, "_darwin_descriptor_evidence", side_effect=sample("descriptors", self.descriptors)),
            patch.object(op, "_native_listener_evidence", side_effect=sample("listener", self.listener)),
            patch.object(op, "_darwin_exact_argv", side_effect=sample("argv", self.command)),
        ):
            process, listener, birth = op._darwin_qualified_process(
                Mock(), self.pid, self.port, self.kent, self.root, self.database,
            )
        self.assertEqual(observed, [
            "birth", "descriptors", "listener", "birth", "argv", "birth", "descriptors", "listener", "birth",
        ])
        self.assertEqual((process["argv"], listener, birth), (self.command, self.listener, self.birth))
        with (
            patch.object(op, "_darwin_birth", side_effect=[self.birth, self.birth, (self.birth[0], 1)]),
            patch.object(op, "_darwin_descriptor_evidence", return_value=self.descriptors),
            patch.object(op, "_native_listener_evidence", return_value=self.listener),
            patch.object(op, "_darwin_exact_argv", return_value=self.command),
            self.assertRaises(op.EffectBlocked),
        ):
            op._darwin_qualified_process(Mock(), self.pid, self.port, self.kent, self.root, self.database)

    def test_unknown_mode_and_unqualified_platform_fail_before_commands(self):
        with (
            patch.object(op.sys, "platform", "linux"),
            patch.object(op, "_run") as run,
            self.assertRaises(op.EffectBlocked),
        ):
            op.native_local_context(kent=str(self.kent), project_root=str(self.root), strict_darwin=True)
        run.assert_not_called()
        with self.assertRaises(op.EffectBlocked):
            op.native_local_context(kent=str(self.kent), project_root=str(self.root), strict_darwin="on")

    def test_invalid_uid_and_kernel_record_length(self):
        def read(mib, info):
            self.assertEqual(mib, (1, 14, 1, self.pid))
            struct.pack_into("=qi", info, 0, *self.birth)
            struct.pack_into("=i", info, 40, self.pid)
            struct.pack_into("=I", info, 392, os.getuid())
            struct.pack_into("=I", info, 420, os.geteuid())
            return len(info)

        self.assertEqual(op._darwin_birth(read, self.pid), self.birth)
        for offset, value, count in ((40, 7, 648), (392, os.getuid() + 1, 648), (420, os.geteuid() + 1, 648),
                                     (8, 1000000, 648), (40, self.pid, 647)):
            def corrupt(mib, info):
                read(mib, info)
                struct.pack_into("=I", info, offset, value)
                return count
            with self.subTest(offset=offset, count=count), self.assertRaises(op.EffectBlocked):
                op._darwin_birth(corrupt, self.pid)


def qualify_host(kent, workspace):
    """Run with physical Python inside the selected no-write sandbox."""
    context = op.native_local_context(kent=kent, project_root=workspace, strict_darwin=True)
    if op.validate_native_local_context(context, strict_darwin=True) != context:
        raise RuntimeError("qualified context changed")
    database = Path(context["persistence_root"]) / "db/main.sqlite3"
    connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        if connection.execute("PRAGMA schema_version").fetchone()[0] <= 0:
            raise RuntimeError("read-only database proof failed")
    finally:
        connection.close()

    observe = op._native_comments_status
    reader = op._darwin_process_sysctl()

    def foreign(*args):
        return {**observe(*args), "health_pid": os.getpid()}

    def guarded(mib, output):
        if mib[:2] == (1, 49):
            raise AssertionError("argv observation attempted for a foreign same-UID process")
        return reader(mib, output)

    with patch.object(op, "_native_comments_status", side_effect=foreign), patch.object(
        op, "_darwin_process_sysctl", return_value=guarded,
    ):
        try:
            op.native_local_context(kent=kent, project_root=workspace, strict_darwin=True)
        except op.EffectBlocked:
            pass
        else:
            raise AssertionError("foreign same-UID process was accepted")
    print(op.canonical_sha256(context))


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--qualify-host":
        qualify_host(*sys.argv[2:])
    else:
        unittest.main()
