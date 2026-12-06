"""Execute the candidate rc through a small AOSP-style property-event queue model.

This is an instrumented static contract test, not Android init or kernel execution.
The event matcher and FIFO/whole-action order follow android-12.1.0_r4 sources
linked in README. Runtime postconditions remain necessary on the real device.
"""
from collections import deque
from dataclasses import dataclass
from pathlib import Path
import re
import sys
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import patchspec

@dataclass
class Action:
    triggers: dict
    commands: list

class InitModel:
    def __init__(self, source=patchspec.NONE_NEW):
        self.actions = []
        current = None
        for line in source.splitlines():
            if line.startswith("on "):
                triggers = dict(re.findall(r"property:([^= ]+)=([^ ]+)", line))
                current = Action(triggers, [])
                self.actions.append(current)
            elif line.startswith("    ") and current is not None and not line.strip().startswith("#"):
                current.commands.append(line.strip())
        self.props = {"sys.usb.e3.lifecycle": "1", "sys.usb.configfs": "1",
            "sys.usb.config": "mtp,adb", "sys.usb.state": "mtp,adb",
            "sys.usb.ffs.ready": "1", "sys.usb.ffs.mtp.ready": "1",
            "init.svc.adbd": "running", "init.svc.fastbootd": "stopped",
            "sys.usb.e3.teardown_req": "0"}
        self.events = deque()
        self.trace = []
        self.links = {"f1", "f2"}
        self.udc = "a800000.dwc3"
        self.fail_udc = False
        self.fail_stop = False

    def set(self, key, value):
        # AOSP PropertySet does not suppress equal-value notifications.
        self.props[key] = value
        self.events.append((key, value))
        self.trace.append(("property", key, value))

    def matches(self, action, event):
        key, value = event
        if key not in action.triggers:
            return False
        for trigger, expected in action.triggers.items():
            actual = value if trigger == key else self.props.get(trigger, "")
            if expected != "*" and expected != actual:
                return False
        return True

    def execute(self, command):
        self.trace.append(("command", command))
        fields = command.split()
        if fields[0] == "setprop":
            value = fields[2]
            if value.startswith("${"):
                value = self.props.get(value[2:-1], "")
            self.set(fields[1], value)
        elif fields[0] == "write":
            if not self.fail_udc:
                self.udc = ""
        elif fields[0] == "stop":
            if not self.fail_stop:
                self.props["init.svc." + fields[1]] = "stopped"
        elif fields[0] == "rm":
            self.links.discard(fields[1].rsplit("/", 1)[1])
        else:
            raise AssertionError("Unmodeled command: " + command)

    def drain(self, limit=1000):
        count = 0
        while self.events and count < limit:
            event = self.events.popleft()
            # All actions for one event are selected before executing their commands.
            chosen = [action for action in self.actions if self.matches(action, event)]
            for action in chosen:
                for command in action.commands:
                    self.execute(command)
            count += 1
        return not self.events

    def none_complete(self):
        return (self.props.get("sys.usb.config") == "none" and
            self.props.get("sys.usb.state") == "none" and
            self.props.get("sys.usb.ffs.ready") == "0" and
            self.props.get("init.svc.adbd") in ("", "stopped") and
            self.props.get("init.svc.fastbootd") in ("", "stopped") and
            self.udc in ("", "none") and not self.links)

    def request(self, generation, drain_limit=1000):
        if self.props.get("sys.usb.e3.teardown_req") == "1":
            return False  # The C++ path waits without overwriting the old generation.
        self.set("sys.usb.e3.teardown_gen", generation)
        self.set("sys.usb.config", "none")
        self.set("sys.usb.e3.teardown_req", "1")
        self.drain(drain_limit)
        return (self.props.get("sys.usb.e3.teardown_ack") == generation and
            self.props.get("sys.usb.e3.teardown_req") == "0" and self.none_complete())

    def ack_writes(self):
        return [event for event in self.trace if event[:2] == ("property", "sys.usb.e3.teardown_ack")]

class InitContractTests(unittest.TestCase):
    def test_single_generic_none_preserves_every_direct_none_caller(self):
        model = InitModel()
        model.set("sys.usb.config", "none")
        model.drain()
        self.assertTrue(model.none_complete())
        self.assertEqual(model.props["sys.usb.ffs.mtp.ready"], "0")
        self.assertEqual(model.ack_writes(), [])

    def test_non_e3_direct_none_still_detaches(self):
        model = InitModel()
        model.props["sys.usb.e3.lifecycle"] = "0"
        model.set("sys.usb.config", "none")
        model.set("sys.usb.e3.teardown_req", "1")
        model.drain()
        self.assertTrue(model.none_complete())
        self.assertEqual(model.ack_writes(), [])

    def test_request_fifo_barrier_ack_is_once_and_after_cleanup(self):
        model = InitModel()
        self.assertTrue(model.request("generation-1"))
        self.assertEqual(len(model.ack_writes()), 1)
        ack_index = next(i for i, item in enumerate(model.trace) if item[:2] == ("property", "sys.usb.e3.teardown_ack"))
        rm_index = next(i for i, item in enumerate(model.trace) if item == ("command", "rm /config/usb_gadget/g1/configs/b.1/f2"))
        self.assertLess(rm_index, ack_index)
        self.assertEqual(model.actions[-1].commands[-1], "setprop sys.usb.e3.teardown_req 0")

    def test_ack_does_not_mutate_config_or_repeat_cleanup(self):
        action = InitModel().actions[-1]
        self.assertEqual(set(action.triggers), {"sys.usb.e3.teardown_req", "sys.usb.configfs", "sys.usb.e3.lifecycle"})
        self.assertEqual(len(action.commands), 2)
        self.assertNotIn("sys.usb.config", action.triggers)
        self.assertNotIn("sys.usb.e3.teardown_gen", action.triggers)

    def test_regression_example_config_condition_double_acks(self):
        bad = patchspec.NONE_NEW.replace(
            "on property:sys.usb.e3.teardown_req=1 &&",
            "on property:sys.usb.e3.teardown_req=1 && property:sys.usb.config=none &&")
        model = InitModel(bad)
        self.assertTrue(model.request("generation-1"))
        self.assertEqual(len(model.ack_writes()), 2)

    def test_equal_value_none_still_replays_teardown(self):
        model = InitModel()
        self.assertTrue(model.request("generation-1"))
        self.assertTrue(model.request("generation-2"))
        self.assertEqual([item[2] for item in model.ack_writes()], ["generation-1", "generation-2"])

    def test_timeout_keeps_generation_and_prevents_overwrite(self):
        model = InitModel()
        self.assertFalse(model.request("generation-1", drain_limit=0))
        self.assertEqual(model.props["sys.usb.e3.teardown_req"], "1")
        self.assertFalse(model.request("generation-2", drain_limit=0))
        self.assertEqual(model.props["sys.usb.e3.teardown_gen"], "generation-1")
        model.drain()
        self.assertTrue(model.request("generation-2"))

    def test_stale_ack_does_not_complete_current_request(self):
        model = InitModel()
        model.props["sys.usb.e3.teardown_ack"] = "old-generation"
        self.assertFalse(model.request("new-generation", drain_limit=0))
        model.drain()
        self.assertEqual(model.props["sys.usb.e3.teardown_ack"], "new-generation")

    def test_udc_write_error_cannot_be_hidden_by_ack(self):
        model = InitModel()
        model.fail_udc = True
        self.assertFalse(model.request("generation-1"))
        self.assertEqual(model.props["sys.usb.e3.teardown_ack"], "generation-1")
        self.assertFalse(model.none_complete())

    def test_service_stop_error_cannot_be_hidden_by_ack(self):
        model = InitModel()
        model.fail_stop = True
        self.assertFalse(model.request("generation-1"))
        self.assertEqual(model.props["sys.usb.e3.teardown_ack"], "generation-1")

    def test_future_request_gen_change_alone_never_acks(self):
        model = InitModel()
        self.assertTrue(model.request("generation-1"))
        model.set("sys.usb.e3.teardown_gen", "generation-2")
        model.drain()
        self.assertEqual(model.props["sys.usb.e3.teardown_ack"], "generation-1")

    def test_cpp_waits_for_exact_ack_req_and_postconditions(self):
        source = patchspec.snippet("e3_lifecycle.cpp.inc")
        self.assertIn('Get("sys.usb.e3.teardown_ack") == generation', source)
        self.assertIn('Get("sys.usb.e3.teardown_req") == "0" && NoneComplete()', source)
        self.assertNotIn('Set("sys.usb.e3.teardown_req", "0")', source)
        self.assertLess(source.index('if (Get("sys.usb.e3.teardown_req") == "1")'), source.index("const std::string generation"))

if __name__ == "__main__":
    unittest.main(verbosity=2)
