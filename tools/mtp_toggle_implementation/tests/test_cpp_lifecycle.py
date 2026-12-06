"""Compile/run only fake host stubs; never build Android or access a device.

Linux uses g++; Windows uses the explicitly named WSL distro Ubuntu2004.
The helper and E3 branches are inserted verbatim; only steady_clock is replaced
by a deterministic fast clock so bounded-time error tests take milliseconds.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import apply_recovery_patches as patcher
import patchspec

class HostCppTests(unittest.TestCase):
    def test_compile_and_execute_candidate_control_flow(self):
        with tempfile.TemporaryDirectory(prefix=".host-cpp-test-", dir=str(HERE)) as folder:
            root = Path(folder)
            template = (HERE / "tests/lifecycle_host_stub.cpp.in").read_text(encoding="utf-8")
            helper = patchspec.snippet("e3_lifecycle.cpp.inc")
            self.assertEqual(helper.count("using Clock = std::chrono::steady_clock;"), 1)
            helper = helper.replace("using Clock = std::chrono::steady_clock;", "using Clock = FakeClock;")
            fork_source = patcher.fixture_base("mtp/ffs/twrpMtp.cpp")
            start = fork_source.index("pid_t twrpMtp::forkserver(")
            end = fork_source.index("void twrpMtp::addStorage", start)
            replacements = {"// @FORKSERVER@": fork_source[start:end], "// @HELPER@": helper,
                "// @ENABLE@": patchspec.snippet("enable_mtp.cpp.inc"),
                "// @DISABLE@": patchspec.snippet("disable_mtp.cpp.inc")}
            for marker, value in replacements.items():
                self.assertEqual(template.count(marker), 1)
                template = template.replace(marker, value)
            source = root / "lifecycle.cpp"
            source.write_bytes(template.encode())
            binary = root / "lifecycle-test"
            if os.name == "nt":
                if not shutil.which("wsl"):
                    self.skipTest("WSL Ubuntu2004 host compiler not installed")
                def linux_path(path):
                    normalized = str(path.resolve()).replace("\\", "/")
                    self.assertRegex(normalized, r"^[A-Za-z]:/")
                    return "/mnt/" + normalized[0].lower() + normalized[2:]
                prefix = ["wsl", "-d", "Ubuntu2004", "--"]
                source_arg, binary_arg = linux_path(source), linux_path(binary)
            else:
                if not shutil.which("g++"):
                    self.skipTest("g++ host compiler not installed")
                prefix, source_arg, binary_arg = [], str(source), str(binary)
            build = subprocess.run(prefix + ["g++", "-std=c++14", "-Wall", "-Wextra", "-Werror",
                "-pthread", source_arg, "-o", binary_arg], stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, timeout=60)
            self.assertEqual(build.returncode, 0, build.stdout)
            run = subprocess.run(prefix + [binary_arg], stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, timeout=15)
            self.assertEqual(run.returncode, 0, run.stdout)
            self.assertIn("host_cpp_cases passed", run.stdout)

if __name__ == "__main__":
    unittest.main(verbosity=2)
