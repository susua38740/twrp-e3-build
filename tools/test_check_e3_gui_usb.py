#!/usr/bin/env python3
"""Regression checks for the observed FunctionFS instance-before-mount contract."""
from pathlib import Path
import unittest
from check_e3_gui_usb import Audit, check_usb, parse_rc

ROOT = Path(__file__).resolve().parents[1]
RC = ROOT / 'device_tree/recovery/root/init.recovery.qcom.rc'
LINE = '    mkdir /config/usb_gadget/g1/functions/ffs.mtp\n'
MOUNT = '    mount functionfs mtp /dev/usb-ffs/mtp rmode=0770,fmode=0660,uid=1023,gid=1023\n'

class FunctionFsOrderTests(unittest.TestCase):
    def check_source(self, source):
        audit = Audit(ROOT)
        check_usb(parse_rc(source), 'fixture.rc', audit)
        return {x['id']: x['ok'] for x in audit.checks}

    def test_current_source_passes(self):
        self.assertTrue(all(self.check_source(RC.read_text()).values()))

    def test_missing_startup_instance_fails(self):
        source = RC.read_text()
        self.assertIn(LINE + MOUNT, source)
        broken = source.replace(LINE + MOUNT, MOUNT, 1)
        self.assertFalse(self.check_source(broken)['usb.mtp_instance_before_mount'])

    def test_instance_after_mount_fails(self):
        source = RC.read_text()
        broken = source.replace(LINE + MOUNT, MOUNT + LINE, 1)
        self.assertFalse(self.check_source(broken)['usb.mtp_instance_before_mount'])

    def test_wrong_function_before_mount_fails(self):
        source = RC.read_text()
        broken = source.replace(LINE + MOUNT, LINE.replace('ffs.mtp', 'ffs.adb') + MOUNT, 1)
        self.assertFalse(self.check_source(broken)['usb.mtp_instance_before_mount'])

    def test_second_mount_fails(self):
        source = RC.read_text()
        broken = source.replace(MOUNT, MOUNT + MOUNT, 1)
        self.assertFalse(self.check_source(broken)['usb.mtp_mount_once_at_fs'])

if __name__ == '__main__':
    unittest.main(verbosity=2)
