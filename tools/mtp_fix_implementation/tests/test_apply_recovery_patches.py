#!/usr/bin/env python3
"""Offline tests of the patch replayer and its narrowly scoped C++ source contract.

Run: python tests/test_apply_recovery_patches.py
These are Python/source-transform tests, not an Android/C++ build or device test.
"""
from pathlib import Path
import contextlib
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import apply_recovery_patches as patch

REFERENCE = HERE / "fixtures" / "upstream"
FFS = "mtp/ffs/MtpFfsHandle.cpp"
SERVER = "mtp/ffs/MtpServer.cpp"


class PatchReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not REFERENCE.is_dir():
            raise RuntimeError("Pinned local fixtures missing: run fetch_reference.py once")
        for relative, blob in patch.UPSTREAM_BLOBS.items():
            data = (REFERENCE / relative).read_bytes()
            if patch.git_blob_sha1(data) != blob:
                raise RuntimeError("Pinned fixture differs: " + relative)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="test_case_", dir=str(HERE))
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "recovery source with spaces"
        shutil.copytree(REFERENCE, self.root)
        self.before = self.state()

    def state(self):
        return {relative: ((self.root / relative).read_bytes(), (self.root / relative).stat().st_mtime_ns)
                for relative in patch.UPSTREAM_BLOBS if (self.root / relative).is_file()}

    def apply(self):
        return patch.commit_plan(patch.plan_patches(self.root))

    def test_pristine_preflight_has_exactly_two_targets_and_no_writes(self):
        plan = patch.plan_patches(self.root)
        self.assertEqual([item.snapshot.relative for item in plan.changes], [FFS, SERVER])
        self.assertEqual([item.status for item in plan.changes], ["would_patch", "would_patch"])
        self.assertEqual(self.state(), self.before)

    def test_apply_changes_only_two_cpp_files(self):
        sentinel = self.root / "etc" / "init.rc"
        sentinel.parent.mkdir()
        sentinel.write_bytes(b"generic USB rules remain unchanged\n")
        self.assertEqual(self.apply(), 2)
        for relative in patch.UPSTREAM_BLOBS:
            after = (self.root / relative).read_bytes()
            if relative in patch.HUNKS:
                self.assertNotEqual(after, self.before[relative][0])
                self.assertEqual(after.count(patch.PATCH_ID.encode()), 1)
            else:
                self.assertEqual(after, self.before[relative][0])
        self.assertEqual(sentinel.read_bytes(), b"generic USB rules remain unchanged\n")

    def test_replay_is_byte_and_mtime_idempotent(self):
        self.apply()
        first_state = self.state()
        plan = patch.plan_patches(self.root)
        self.assertTrue(all(item.status == "already_patched" for item in plan.changes))
        self.assertEqual(patch.commit_plan(plan), 0)
        self.assertEqual(patch.unified_diff(plan), "")
        self.assertEqual(self.state(), first_state)

    def test_partially_applied_valid_patch_resumes(self):
        target = self.root / FFS
        target.write_bytes(patch.transform(FFS, target.read_bytes())[0])
        self.assertEqual(self.apply(), 1)
        self.assertEqual(self.apply(), 0)

    def test_wrong_base_aborts_before_mutating_either_file(self):
        target = self.root / SERVER
        target.write_bytes(target.read_bytes() + b"// unrelated drift\n")
        changed_state = self.state()
        with self.assertRaisesRegex(patch.PatchError, "pinned upstream blob mismatch"):
            self.apply()
        self.assertEqual(self.state(), changed_state)

    def test_wrong_base_compat_file_aborts_before_writes(self):
        target = self.root / "mtp/ffs/MtpFfsCompatHandle.h"
        target.write_bytes(target.read_bytes().replace(b"public:\n", b"public:\n\tvoid close() override;\n"))
        changed_state = self.state()
        with self.assertRaises(patch.PatchError):
            self.apply()
        self.assertEqual(self.state(), changed_state)

    def test_compatibility_guard_detects_virtual_override(self):
        texts = {relative: (self.root / relative).read_text(encoding="utf-8") for relative in patch.UPSTREAM_BLOBS}
        texts["mtp/ffs/MtpFfsCompatHandle.h"] += "\nvoid close() override;\n"
        with self.assertRaisesRegex(patch.PatchError, "Compat defines close"):
            patch.validate_compatibility(texts)

    def test_real_compat_inherits_close_and_does_not_create_aio(self):
        texts = {relative: (self.root / relative).read_text(encoding="utf-8") for relative in patch.UPSTREAM_BLOBS}
        patch.validate_compatibility(texts)
        self.assertNotIn("MtpFfsCompatHandle::close", texts["mtp/ffs/MtpFfsCompatHandle.cpp"])
        self.assertNotIn("io_setup(", texts["mtp/ffs/MtpFfsCompatHandle.cpp"])

    def test_missing_support_file_aborts_before_writes(self):
        target = self.root / "mtp/ffs/MtpFfsCompatHandle.cpp"
        target.unlink()
        changed_state = self.state()
        with self.assertRaisesRegex(patch.PatchError, "regular source file"):
            self.apply()
        self.assertEqual(self.state(), changed_state)

    def test_marker_alone_does_not_bypass_validation(self):
        target = self.root / FFS
        target.write_bytes(target.read_bytes() + ("// " + patch.PATCH_ID + "\n").encode())
        changed_state = self.state()
        with self.assertRaises(patch.PatchError):
            self.apply()
        self.assertEqual(self.state(), changed_state)

    def test_tampered_patched_content_is_rejected(self):
        self.apply()
        target = self.root / FFS
        target.write_bytes(target.read_bytes().replace(b"mEventFd.reset();", b"mEventFd.release();", 1))
        changed_state = self.state()
        with self.assertRaises(patch.PatchError):
            self.apply()
        self.assertEqual(self.state(), changed_state)

    def test_duplicate_literal_anchor_is_rejected(self):
        with self.assertRaisesRegex(patch.PatchError, "got 2"):
            patch.replace_exact(patch.CLOSE_OLD * 2, patch.CLOSE_OLD, patch.CLOSE_NEW, "duplicate fixture")

    def test_uniform_crlf_is_preserved(self):
        for relative in patch.UPSTREAM_BLOBS:
            target = self.root / relative
            target.write_bytes(target.read_bytes().replace(b"\n", b"\r\n"))
        self.assertEqual(self.apply(), 2)
        for relative in patch.UPSTREAM_BLOBS:
            data = (self.root / relative).read_bytes()
            self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
        self.assertEqual(self.apply(), 0)

    def test_mixed_newlines_are_rejected_before_writes(self):
        target = self.root / SERVER
        target.write_bytes(target.read_bytes().replace(b"\n", b"\r\n", 1))
        changed_state = self.state()
        with self.assertRaisesRegex(patch.PatchError, "mixed"):
            self.apply()
        self.assertEqual(self.state(), changed_state)

    def test_concurrent_edit_after_preflight_prevents_commit(self):
        plan = patch.plan_patches(self.root)
        target = self.root / SERVER
        target.write_bytes(target.read_bytes() + b"// concurrent edit\n")
        changed_state = self.state()
        with self.assertRaisesRegex(patch.PatchError, "changed after preflight"):
            patch.commit_plan(plan)
        self.assertEqual(self.state(), changed_state)

    def test_second_file_write_failure_rolls_back_first_file(self):
        plan = patch.plan_patches(self.root)
        original_writer = patch._atomic_replace
        calls = []

        def fail_second(path, content, mode):
            calls.append(path)
            if len(calls) == 2:
                raise OSError("injected second-file write failure")
            return original_writer(path, content, mode)

        with mock.patch.object(patch, "_atomic_replace", side_effect=fail_second):
            with self.assertRaisesRegex(patch.PatchError, "prior source writes rolled back"):
                patch.commit_plan(plan)
        self.assertEqual(len(calls), 3)
        self.assertEqual({key: value[0] for key, value in self.state().items()},
                         {key: value[0] for key, value in self.before.items()})
        self.assertFalse(list(self.root.rglob(".e3-mtp-*.tmp")))

    def test_file_modes_are_preserved(self):
        if os.name != "nt":
            (self.root / FFS).chmod(0o640)
            (self.root / SERVER).chmod(0o644)
        modes = {relative: stat.S_IMODE((self.root / relative).stat().st_mode) for relative in patch.HUNKS}
        self.apply()
        self.assertEqual(modes, {relative: stat.S_IMODE((self.root / relative).stat().st_mode)
                                 for relative in patch.HUNKS})

    def test_cpp_contract_preserves_ep0_and_guards_zero_aio_for_compat(self):
        self.apply()
        ffs = (self.root / FFS).read_text(encoding="utf-8")
        close_body = ffs.split("void MtpFfsHandle::close() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("MtpFfsHandle::MtpFfsHandle(int controlFd) : mCtx(0)", ffs)
        self.assertIn("if (mCtx != 0) {\n\t\tio_destroy(mCtx);\n\t\tmCtx = 0;", close_body)
        self.assertIn("closeEndpoints();", close_body)
        self.assertIn("mEventFd.reset();", close_body)
        self.assertNotIn("closeConfig();", close_body)
        self.assertNotIn("mControl.reset", close_body)
        # Final handle destruction retains the unique_fd ownership contract.
        self.assertIn("android::base::unique_fd mControl;", (self.root / "mtp/ffs/MtpFfsHandle.h").read_text())
        self.assertIn("void MtpFfsHandle::closeConfig() {\n\tmControl.reset();\n}", ffs)

    def test_server_reuses_handle_and_keeps_initial_descriptor_publication(self):
        self.apply()
        server = (self.root / SERVER).read_text(encoding="utf-8")
        run = server.split("void MtpServer::run() {", 1)[1].split("void MtpServer::sendObjectAdded", 1)[0]
        self.assertNotIn("new Mtp", run)
        self.assertNotIn("open(FFS_MTP_EP0", run)
        self.assertNotIn("writeDescriptors", run)
        self.assertIn("mHandle->close();", run)
        self.assertEqual(server.count("mHandle->writeDescriptors(mPtp);"), 1)
        self.assertIn("new MtpFfsCompatHandle(controlFd)", server)
        self.assertEqual(server.count("new MtpDevHandle(controlFd)"), 1)

    def test_cli_defaults_to_check_and_can_emit_json(self):
        output, error = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            result = patch.main(["--recovery-root", str(self.root), "--json"])
        self.assertEqual(result, 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["upstream_revision"], patch.UPSTREAM_REVISION)
        self.assertEqual(payload["mode"], "check")
        self.assertEqual(payload["source_files_written"], 0)
        self.assertEqual(error.getvalue(), "")
        self.assertEqual(self.state(), self.before)

    def test_cli_apply_then_replay(self):
        for expected in (2, 0):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = patch.main(["--recovery-root", str(self.root), "--apply", "--json"])
            self.assertEqual(result, 0)
            self.assertEqual(json.loads(output.getvalue())["source_files_written"], expected)

    def test_cli_mismatch_is_nonzero_and_diff_is_reviewable(self):
        plan = patch.plan_patches(self.root)
        diff = patch.unified_diff(plan)
        self.assertIn("--- a/" + FFS, diff)
        self.assertIn("+++ b/" + SERVER, diff)
        self.assertIn("-\tcloseConfig();", diff)
        self.assertIn("+\tmEventFd.reset();", diff)
        target = self.root / FFS
        target.write_bytes(b"different revision\n")
        output, error = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            result = patch.main(["--recovery-root", str(self.root), "--apply"])
        self.assertEqual(result, 2)
        self.assertIn("PATCH_ERROR", error.getvalue())
        self.assertEqual((self.root / SERVER).read_bytes(), self.before[SERVER][0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
