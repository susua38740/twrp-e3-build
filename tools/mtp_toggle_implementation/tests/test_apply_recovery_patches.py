"""Offline patcher tests; all writes stay in disposable copies inside this directory."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import apply_recovery_patches as patcher
import patchspec
from import_fixtures import BLOBS, REVISION, blob

class PatcherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix=".toggle-test-", dir=str(HERE))
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "recovery"
        shutil.copytree(HERE / "fixtures/upstream", self.root)

    def read(self, rel):
        return (self.root / rel).read_bytes()

    def write(self, rel, raw):
        (self.root / rel).write_bytes(raw)

    def snapshot(self):
        return {rel: self.read(rel) for rel in BLOBS}

    def test_manifest_and_all_fixture_blobs(self):
        manifest = json.loads((HERE / "upstream_manifest.json").read_text())
        self.assertEqual(manifest["revision"], REVISION)
        self.assertEqual(set(manifest["files"]), set(BLOBS))
        for rel, expected in BLOBS.items():
            data = self.read(rel)
            self.assertEqual(blob(data), expected, rel)
            self.assertEqual(hashlib.sha256(data).hexdigest(), manifest["files"][rel]["sha256"])

    def test_check_is_read_only_and_covers_ten_inputs(self):
        before = self.snapshot()
        plan = patcher.plan_patches(self.root)
        self.assertEqual(len(plan.snapshots), 11)
        self.assertEqual(len(plan.changes), 5)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(set(c.snapshot.relative for c in plan.changes), set(patchspec.TARGETS))

    def test_apply_only_five_sources_and_recheck(self):
        before = self.snapshot()
        plan = patcher.plan_patches(self.root)
        self.assertEqual(patcher.commit_plan(plan), 5)
        after = self.snapshot()
        changed = {rel for rel in BLOBS if before[rel] != after[rel]}
        self.assertEqual(changed, set(patchspec.TARGETS))
        self.assertTrue(all(c.status == "already_patched" for c in patcher.plan_patches(self.root).changes))

    def test_exact_old_ep0_continues_without_changing_handle(self):
        for rel, hunks in patchspec.EP0_HUNKS.items():
            self.write(rel, patcher.replay(self.read(rel).decode(), hunks, rel).encode())
        old_handle = self.read("mtp/ffs/MtpFfsHandle.cpp")
        plan = patcher.plan_patches(self.root)
        self.assertEqual(patcher.commit_plan(plan), 4)
        self.assertEqual(self.read("mtp/ffs/MtpFfsHandle.cpp"), old_handle)
        server = self.read("mtp/ffs/MtpServer.cpp").decode()
        self.assertIn(patchspec.EP0_ID, server)
        self.assertIn(patchspec.PATCH_ID, server)

    def test_partial_old_ep0_is_recognized_file_by_file(self):
        rel = "mtp/ffs/MtpServer.cpp"
        self.write(rel, patcher.replay(self.read(rel).decode(), patchspec.EP0_HUNKS[rel], rel).encode())
        self.assertEqual(patcher.commit_plan(patcher.plan_patches(self.root)), 5)

    def test_partial_combined_apply_can_continue(self):
        plan = patcher.plan_patches(self.root)
        first = plan.changes[0]
        self.write(first.snapshot.relative, first.after)
        self.assertEqual(patcher.commit_plan(patcher.plan_patches(self.root)), 4)

    def test_idempotent_preserves_bytes_and_mtime(self):
        patcher.commit_plan(patcher.plan_patches(self.root))
        before = {rel: ((self.root / rel).stat().st_mtime_ns, self.read(rel)) for rel in BLOBS}
        self.assertEqual(patcher.commit_plan(patcher.plan_patches(self.root)), 0)
        self.assertEqual(before, {rel: ((self.root / rel).stat().st_mtime_ns, self.read(rel)) for rel in BLOBS})

    def test_source_drift_anywhere_is_zero_write_error(self):
        self.write("partitionmanager.cpp", self.read("partitionmanager.cpp") + b"// unrelated drift\n")
        before = self.snapshot()
        with self.assertRaises(patcher.PatchError):
            patcher.plan_patches(self.root)
        self.assertEqual(before, self.snapshot())

    def test_support_header_drift_rejected(self):
        self.write("mtp/ffs/MtpFfsCompatHandle.h", self.read("mtp/ffs/MtpFfsCompatHandle.h") + b" ")
        with self.assertRaises(patcher.PatchError):
            patcher.plan_patches(self.root)

    def test_fake_toggle_marker_rejected(self):
        self.write("partitionmanager.cpp", self.read("partitionmanager.cpp") + ("// " + patchspec.PATCH_ID + "\n").encode())
        with self.assertRaises(patcher.PatchError):
            patcher.plan_patches(self.root)

    def test_old_ep0_tampering_rejected(self):
        rel = "mtp/ffs/MtpFfsHandle.cpp"
        ep0 = patcher.replay(self.read(rel).decode(), patchspec.EP0_HUNKS[rel], rel)
        self.write(rel, ep0.replace("mCtx = 0;", "mCtx = 1;").encode())
        with self.assertRaises(patcher.PatchError):
            patcher.plan_patches(self.root)

    def test_combined_tampering_rejected(self):
        patcher.commit_plan(patcher.plan_patches(self.root))
        rel = "etc/init.rc"
        self.write(rel, self.read(rel).replace(b"setprop sys.usb.state none", b"setprop sys.usb.state adb"))
        with self.assertRaises(patcher.PatchError):
            patcher.plan_patches(self.root)

    def test_missing_file_rejected(self):
        path = self.root / "mtp/ffs/MtpDescriptors.cpp"
        self.assertEqual(path.resolve().relative_to(self.root.resolve()), Path("mtp/ffs/MtpDescriptors.cpp"))
        path.unlink()
        with self.assertRaises(patcher.PatchError):
            patcher.plan_patches(self.root)

    def test_mixed_endings_rejected(self):
        rel = "etc/init.rc"
        self.write(rel, self.read(rel).replace(b"\n", b"\r\n", 1))
        with self.assertRaises(patcher.PatchError):
            patcher.plan_patches(self.root)

    def test_uniform_crlf_roundtrip(self):
        for rel in BLOBS:
            self.write(rel, self.read(rel).replace(b"\n", b"\r\n"))
        patcher.commit_plan(patcher.plan_patches(self.root))
        for rel in BLOBS:
            raw = self.read(rel)
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertEqual(patcher.commit_plan(patcher.plan_patches(self.root)), 0)

    def test_unsupported_cr_and_invalid_utf8_rejected(self):
        for bad in (b"\r", b"\xff"):
            with self.subTest(bad=bad), self.assertRaises(patcher.PatchError):
                patcher.transform("etc/init.rc", bad)

    def test_symlinked_input_rejected(self):
        rel = "etc/init.rc"
        with mock.patch.object(Path, "is_symlink", lambda path: path.name == "init.rc"):
            with self.assertRaises(patcher.PatchError):
                patcher.plan_patches(self.root)

    def test_mode_preserved(self):
        rel = "partitionmanager.cpp"
        mode = stat.S_IMODE((self.root / rel).stat().st_mode)
        patcher.commit_plan(patcher.plan_patches(self.root))
        self.assertEqual(stat.S_IMODE((self.root / rel).stat().st_mode), mode)

    def test_preflight_concurrent_drift_is_zero_write_error(self):
        plan = patcher.plan_patches(self.root)
        self.write("etc/init.rc", self.read("etc/init.rc") + b"# concurrent\n")
        before = self.snapshot()
        with self.assertRaises(patcher.PatchError):
            patcher.commit_plan(plan)
        self.assertEqual(before, self.snapshot())

    def test_second_write_failure_rolls_back(self):
        plan, before = patcher.plan_patches(self.root), self.snapshot()
        original, calls = patcher._atomic_replace, []
        def flaky(path, data, mode):
            calls.append(path)
            if len(calls) == 2:
                raise OSError("injected write failure")
            original(path, data, mode)
        with mock.patch.object(patcher, "_atomic_replace", flaky):
            with self.assertRaises(patcher.PatchError):
                patcher.commit_plan(plan)
        self.assertEqual(before, self.snapshot())

    def test_rollback_preserves_concurrent_writer(self):
        plan = patcher.plan_patches(self.root)
        original, calls = patcher._atomic_replace, []
        first = plan.changes[0].snapshot.relative
        def conflicting(path, data, mode):
            calls.append(path)
            if len(calls) == 2:
                self.write(first, b"# third-party edit\n")
                raise OSError("injected conflict")
            original(path, data, mode)
        with mock.patch.object(patcher, "_atomic_replace", conflicting):
            with self.assertRaisesRegex(patcher.PatchError, "rollback conflicts"):
                patcher.commit_plan(plan)
        self.assertEqual(self.read(first), b"# third-party edit\n")

    def test_fixture_root_is_immutable(self):
        with self.assertRaises(patcher.PatchError):
            patcher.plan_patches(HERE / "fixtures/upstream")

    def test_exact_hunks_reject_duplicate_match(self):
        with self.assertRaises(patcher.PatchError):
            patcher.replay("xx", (("x", "y"),), "duplicate")

    def test_cli_default_check_and_apply_json(self):
        before = self.snapshot()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(patcher.main(["--recovery-root", str(self.root), "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["source_files_written"], 0)
        self.assertEqual(before, self.snapshot())
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(patcher.main(["--recovery-root", str(self.root), "--apply", "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["source_files_written"], 5)

    def test_cli_failure_returns_two(self):
        self.write("etc/init.rc", b"unknown input")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(patcher.main(["--recovery-root", str(self.root)]), 2)

    def test_diff_has_only_candidate_targets(self):
        diff = patcher.unified_diff(patcher.plan_patches(self.root))
        headers = {line[6:] for line in diff.splitlines() if line.startswith("+++ b/")}
        self.assertEqual(headers, set(patchspec.TARGETS))

    def test_e3_stays_opt_in_and_non_e3_methods_preserved(self):
        final = patcher.variants("partitionmanager.cpp")[2]
        self.assertIn('Get("sys.usb.e3.lifecycle") == "1" && Get("sys.usb.configfs") == "1"', final)
        self.assertIn('property_set("sys.usb.config", "mtp,adb");', final)
        self.assertIn('gui_err("mtp_already_enabled=MTP already enabled")', final)
        self.assertEqual(final.count("std::lock_guard<std::mutex> lock(e3_usb::operation_mutex);"), 2)

    def test_pid_is_not_cleared_before_exact_bounded_reap(self):
        helper = patchspec.snippet("e3_lifecycle.cpp.inc")
        stop = helper[helper.index("static bool StopChild("):helper.index("static bool ChildAlive(")]
        self.assertIn("const pid_t child = pid;", stop)
        self.assertIn("waitpid(child, &status, WNOHANG)", stop)
        self.assertIn("errno != EINTR", stop)
        self.assertIn("Clock::now() < deadline", stop)
        self.assertLess(stop.index("result == child"), stop.index("pid = 0;"))
        self.assertNotIn("waitpid(0", stop)
        self.assertNotIn("pid = 0;", stop[stop.index("// Preserve the exact PID"):])

    def test_status_error_propagation_and_driver_started_order(self):
        server = patcher.variants("mtp/ffs/MtpServer.cpp")[2]
        run = server[server.index("void MtpServer::run() {"):]
        self.assertLess(run.index("mHandle->start(mPtp)"), run.index('"started"'))
        self.assertIn('"descriptor_error"', server)
        self.assertIn('"start_error"', run)
        child = patcher.variants("mtp/ffs/mtp_MtpServer.cpp")[2]
        self.assertIn('"ep0_error"', child)
        self.assertIn('"descriptor_error"', child)
        self.assertIn("return; // The fork child exits", child)

    def test_no_host_enumeration_prerequisite_or_ep0_regression(self):
        helper = patchspec.snippet("e3_lifecycle.cpp.inc")
        self.assertNotIn("/sys/class/udc/", helper)
        self.assertNotIn('"configured"', helper)
        close = patcher.variants("mtp/ffs/MtpFfsHandle.cpp")[2]
        close = close[close.index("void MtpFfsHandle::close() {"):close.index("int MtpFfsHandle::waitEvents")]
        self.assertNotIn("closeConfig();", close)
        self.assertIn("mEventFd.reset();", close)
        self.assertEqual(patcher.variants("mtp/ffs/MtpFfsCompatHandle.cpp")[0], patcher.variants("mtp/ffs/MtpFfsCompatHandle.cpp")[2])

    def test_ui_only_enabled_after_startup_success(self):
        branch = patchspec.snippet("enable_mtp.cpp.inc")
        tail = branch[branch.index("if (!ready || startup_failed || e3_usb::Rescuing())"):]
        self.assertLess(tail.index("return false;"), tail.index('DataManager::SetValue("tw_mtp_enabled", 1)'))
        self.assertIn('status == "started" && e3_usb::UsbReady(true)', branch)
        self.assertIn('status == "ep0_error" || status == "descriptor_error"', branch)

if __name__ == "__main__":
    unittest.main(verbosity=2)
