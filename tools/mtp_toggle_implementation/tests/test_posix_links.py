"""Compile the exact HasLink body against real POSIX filesystem objects."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1]

class PosixLinkTests(unittest.TestCase):
    @unittest.skipIf(os.name == 'nt', 'Executed by WSL/Linux regression discovery')
    def test_exact_haslink_on_real_relative_symlinks(self):
        snippet = (HERE / 'snippets/e3_lifecycle.cpp.inc').read_text()
        start = snippet.index('static bool HasLink(')
        end = snippet.index('static bool ReadUdc(', start)
        body = snippet[start:end]
        with tempfile.TemporaryDirectory(prefix='.posix-links-', dir=str(HERE)) as tmp:
            root = Path(tmp)
            gadget = root / 'config/usb_gadget/g1'
            config = gadget / 'configs/b.1'
            functions = gadget / 'functions'
            config.mkdir(parents=True)
            (functions / 'ffs.adb').mkdir(parents=True)
            (functions / 'ffs.mtp').mkdir()
            sibling = root / 'config/usb_gadget/g2/functions/ffs.adb'
            sibling.mkdir(parents=True)
            source = root / 'links.cpp'
            program = '''#include <cstdlib>
#include <cstring>
#include <string>
#include <sys/stat.h>
#include <cstdio>
static std::string kGadget;
''' + body + '''
int main(int argc, char** argv) {
    if (argc != 3) return 2;
    kGadget = std::string(argv[1]) + "/";
    bool result = HasLink("f1", "ffs.adb");
    if (result != (std::string(argv[2]) == "yes")) return 1;
    return 0;
}
'''
            source.write_text(program)
            binary = root / 'links-test'
            build = subprocess.run(['g++', '-std=c++14', '-Wall', '-Wextra', '-Werror', str(source), '-o', str(binary)],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
            self.assertEqual(build.returncode, 0, build.stdout)
            link = config / 'f1'
            def check(target, expected):
                if link.is_symlink():
                    link.unlink()
                if target is not None:
                    link.symlink_to(target)
                run = subprocess.run([str(binary), str(gadget), 'yes' if expected else 'no'],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=5)
                self.assertEqual(run.returncode, 0, (target, expected, run.stdout))
            check(str(functions / 'ffs.adb'), True)
            check('../../../../usb_gadget/g1/functions/ffs.adb', True)
            check('../../functions/ffs.adb', True)
            check(str(functions / 'ffs.mtp'), False)
            check(str(sibling), False)
            check('../../functions/missing', False)
            check('../../functions/ffs.adb', True)
            (functions / 'ffs.adb').rmdir()
            check('../../functions/ffs.adb', False)
            link.unlink()
            link.mkdir()
            run = subprocess.run([str(binary), str(gadget), 'no'], timeout=5)
            self.assertEqual(run.returncode, 0)
            link.rmdir()
            check(None, False)

if __name__ == '__main__':
    unittest.main(verbosity=2)
