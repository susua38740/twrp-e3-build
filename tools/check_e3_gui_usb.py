#!/usr/bin/env python3
"""Read-only E3 GUI/USB semantic checks; standard library only.

--theme overrides portrait.xml for negative regressions. ui.xml and the USB rc
still come from --repo-root. JSON is printed to stdout; failures exit nonzero.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shlex
import sys
import xml.etree.ElementTree as ET
from xml.parsers import expat

TARGETS = {
    "rb_system_btn": "system", "reboot_system_btn": "system",
    "rb_poweroff_btn": "poweroff", "rb_recovery_btn": "recovery",
    "rb_bootloader_btn": "bootloader", "rb_download_btn": "download",
    "fastboot_button": "fastboot", "rb_edl_btn": "edl",
}
ALLOWED = set(TARGETS.values())
USB = "/config/usb_gadget/g1"
MTP = "/dev/usb-ffs/mtp"
BASE_GATES = frozenset({"property:sys.usb.config=mtp,adb",
    "property:sys.usb.configfs=1", "property:sys.usb.e3.lifecycle=1"})
READY_GATES = frozenset({"property:sys.usb.ffs.ready=1",
    "property:sys.usb.ffs.mtp.ready=1"})


class Audit:
    def __init__(self, repo_root):
        self.repo_root = Path(repo_root).resolve()
        self.checks, self.facts, self.inputs = [], {}, {}

    def path(self, path):
        try:
            return Path(path).resolve().relative_to(self.repo_root).as_posix()
        except ValueError:
            return str(Path(path).resolve())

    def add(self, check_id, ok, file, line, message, details=None):
        item = {"id": check_id, "ok": bool(ok), "file": str(file),
                "line": line, "message": message}
        if details is not None:
            item["details"] = details
        self.checks.append(item)

    def result(self):
        failures = [item for item in self.checks if not item["ok"]]
        return {"schema_version": 1, "ok": not failures, "inputs": self.inputs,
                "summary": {"checks": len(self.checks),
                    "passed": len(self.checks) - len(failures), "failed": len(failures)},
                "failures": failures, "checks": self.checks, "facts": self.facts}


class XmlDocument:
    def __init__(self, source, name):
        self.name = name
        self.root = ET.fromstring(source)
        self.parent = {child: node for node in self.root.iter() for child in node}
        lines = []
        parser = expat.ParserCreate()
        parser.StartElementHandler = lambda _tag, _attrs: lines.append(parser.CurrentLineNumber)
        parser.Parse(source, True)
        self.lines = dict(zip(self.root.iter(), lines))

    def line(self, node):
        return self.lines.get(node)

    def ancestor(self, node, tag):
        while node is not None:
            if node.tag == tag:
                return node
            node = self.parent.get(node)
        return None


def text(node):
    return (node.text or "").strip()


def sequence(node):
    return [(child.get("function"), text(child), child)
            for child in node.findall("action") if child.get("function")]


def assignments(actions):
    values, positions = {}, {}
    for index, (function, arg, _node) in enumerate(actions):
        if function == "set" and "=" in arg:
            key, value = arg.split("=", 1)
            values[key], positions[key] = value, index
    return values, positions


def target_label(node):
    label = node.get("name", "") + " " + node.findtext("text", default="")
    found = [value for key, value in TARGETS.items() if key in label]
    return label.strip(), found[0] if len(set(found)) == 1 else None


def check_theme(theme, ui, audit):
    include = ui.root.findall("./include/xmlfile[@name='portrait.xml']")
    audit.add("theme.ui_includes_portrait", len(include) == 1, ui.name,
              ui.line(include[0]) if include else None,
              "ui.xml must include portrait.xml exactly once")
    pages = {}
    for page in theme.root.findall("./pages/page"):
        pages.setdefault(page.get("name"), []).append(page)
    required = ("reboot", "fastbootreboot", "reboot_system_routine", "rebootcheck",
                "confirm_action", "action_page")
    audit.add("theme.required_pages", all(len(pages.get(name, [])) == 1 for name in required),
              theme.name, None, "Required reboot pages must each exist exactly once",
              {name: len(pages.get(name, [])) for name in required})

    entries, blocks = [], set()
    for node in theme.root.iter():
        actions = sequence(node)
        values, positions = assignments(actions)
        if not any(function == "set" and arg == "tw_action=reboot"
                   for function, arg, _ in actions):
            continue
        blocks.add(node)
        page = theme.ancestor(node, "page")
        page_name = page.get("name", "") if page is not None else ""
        control = theme.ancestor(node, "button")
        if control is None:
            control = theme.ancestor(node, "listitem")
        label, expected = target_label(control) if control is not None else ("", None)
        if page_name == "reboot_system_routine":
            expected = "system"
        if expected is None:
            expected = values.get("tw_action_param")
        routes = [(index, arg) for index, (function, arg, _) in enumerate(actions)
                  if function == "page"]
        route = "confirm_action" if page_name == "fastbootreboot" else "rebootcheck"
        wanted = {"tw_action": "reboot", "tw_action_param": expected,
                  "tw_reboot_param": expected, "tw_has_action2": "0"}
        issues = []
        if expected not in ALLOWED:
            issues.append("Reboot target must be a supported literal")
        for key, value in wanted.items():
            if values.get(key) != value:
                issues.append(f"{key}: expected {value!r}, got {values.get(key)!r}")
        if routes != [(len(actions) - 1, route)]:
            issues.append(f"Final action must be the only page change to {route}")
        if routes and any(positions.get(key, len(actions)) >= routes[0][0] for key in wanted):
            issues.append("Reboot variables must be initialized before changing pages")
        evidence = next((child for function, arg, child in actions
                         if function == "set" and arg.startswith("tw_reboot_param=")), node)
        entry = {"page": page_name, "label": label, "expected": expected,
                 "tw_action_param": values.get("tw_action_param"),
                 "tw_reboot_param": values.get("tw_reboot_param"),
                 "line": theme.line(evidence), "issues": issues}
        entries.append(entry)
        audit.add(f"theme.reboot_entry.{page_name}.{expected}.{theme.line(node)}", not issues,
                  theme.name, theme.line(evidence),
                  "Both arguments must match the control and be initialized before routing", entry)

    inventories, uncovered = {}, []
    for control in theme.root.iter():
        if control.tag not in {"button", "listitem"}:
            continue
        label, target = target_label(control)
        if target is None:
            continue
        page = theme.ancestor(control, "page")
        page_name = page.get("name", "") if page is not None else ""
        if page_name in {"reboot", "fastbootreboot"}:
            inventory = inventories.setdefault(page_name, {})
            inventory[target] = inventory.get(target, 0) + 1
        has_reboot = any(node in blocks for node in control.iter())
        container = control.find("actions")
        actions = sequence(container if container is not None else control)
        via_system = (target == "system" and actions and
                      actions[-1][:2] == ("page", "reboot_system_routine"))
        if not (has_reboot or via_system):
            uncovered.append({"page": page_name, "label": label, "line": theme.line(control)})
    inventory = {target: 1 for target in ALLOWED}
    audit.add("theme.reboot_controls_covered", not uncovered and all(
        inventories.get(name) == inventory for name in ("reboot", "fastbootreboot")),
        theme.name, None, "Every labeled reboot control must route through a checked block",
        {"uncovered": uncovered, "inventories": inventories})
    audit.add("theme.system_routine_present", sum(
        entry["page"] == "reboot_system_routine" for entry in entries) == 1,
        theme.name, None, "System routine must have one explicit self-initializing reboot block")
    audit.facts["reboot_entries"] = entries

    def page_check(name, check_id, predicate, message):
        matches = pages.get(name, [])
        page = matches[0] if len(matches) == 1 else None
        audit.add(check_id, page is not None and predicate(page), theme.name,
                  theme.line(page), message)

    def rebootcheck_ok(page):
        actual = []
        for branch in page.findall("action"):
            conditions = [(c.get("var1"), c.get("op", "="), c.get("var2"))
                          for c in branch.findall("condition")]
            actions = [(f, arg) for f, arg, _ in sequence(branch)]
            actual.append((conditions, actions))
        expected = [
            ([("tw_backup_system_size", ">=", "%tw_min_system%")],
             [("reboot", "%tw_reboot_param%")]),
            ([("tw_backup_system_size", "<", "%tw_min_system%")],
             [("page", "confirm_action")]),
        ]
        return len(actual) == 2 and all(branch in actual for branch in expected)

    page_check("rebootcheck", "theme.rebootcheck_branches", rebootcheck_ok,
               "OS-present branch must consume tw_reboot_param; OS-missing branch must confirm")
    direct = theme.root.findall(".//action[@function='reboot']")
    audit.add("theme.no_bypass_reboot", len(direct) == 1 and all(
        theme.ancestor(node, "page") is not None and
        theme.ancestor(node, "page").get("name") == "rebootcheck" and
        text(node) == "%tw_reboot_param%" for node in direct) and not
        ui.root.findall(".//action[@function='reboot']"), theme.name,
        theme.line(direct[0]) if direct else None,
        "All direct GUI reboots must use the guarded rebootcheck consumer")
    page_check("confirm_action", "theme.confirm_slider", lambda page:
               len(page.findall("slider")) == 1 and
               [(f, arg) for f, arg, _ in sequence(page.find("slider"))] ==
               [("page", "action_page")], "Confirmation slider must route to action_page")

    def action_page_ok(page):
        expected = {"0": [("%tw_action%", "%tw_action_param%")],
                    "1": [("%tw_action%", "%tw_action_param%"),
                          ("%tw_action2%", "%tw_action2_param%")]} 
        seen = {}
        for branch in page.findall("action"):
            gate = branch.find("condition[@var1='tw_has_action2']")
            if gate is None:
                continue
            container = branch.find("actions")
            actions = sequence(container if container is not None else branch)
            key = gate.get("var2")
            if key in seen or gate.get("op", "=") != "=":
                return False
            seen[key] = [(f, arg) for f, arg, _ in actions]
        return seen == expected

    page_check("action_page", "theme.confirm_consumers", action_page_ok,
               "Both action_page branches must consume tw_action and tw_action_param")


@dataclass
class RcCommand:
    line: int
    args: tuple


@dataclass
class RcAction:
    line: int
    trigger: str
    terms: tuple
    commands: list


def parse_rc(source):
    actions, current = [], None
    in_service = False
    pending, start_line = "", 0
    for line_number, raw in enumerate(source.splitlines(), 1):
        clean = raw.split("#", 1)[0].strip()
        if not clean:
            continue
        if not pending:
            start_line = line_number
        pending += clean[:-1] + " " if clean.endswith("\\") else clean
        if clean.endswith("\\"):
            continue
        line, pending = pending, ""
        if line.startswith("on "):
            in_service = False
            trigger = line[3:].strip()
            terms = tuple(re.split(r"\s*&&\s*", trigger))
            if not trigger or any(not term for term in terms):
                raise ValueError(f"Invalid init trigger at line {start_line}")
            current = RcAction(start_line, trigger, terms, [])
            actions.append(current)
        elif line.startswith("service ") and not raw[:1].isspace():
            current = None
            in_service = True
        elif in_service and raw[:1].isspace():
            continue
        elif line.startswith("import ") and not raw[:1].isspace():
            raise ValueError(f"External init imports need explicit audit at line {start_line}")
        else:
            if current is None or not raw[:1].isspace():
                raise ValueError(f"Expected an action or indented command at line {start_line}")
            current.commands.append(RcCommand(start_line, tuple(shlex.split(line))))
    if pending:
        raise ValueError("Unterminated init line continuation")
    return actions


def check_usb(actions, name, audit):
    commands = [(action, command) for action in actions for command in action.commands]

    def occurrences(predicate):
        return [(a, c) for a, c in commands if predicate(c.args)]

    def add(check_id, ok, message, found=None):
        evidence = [{"line": c.line, "trigger_line": a.line,
                     "trigger": a.trigger, "command": list(c.args)} for a, c in (found or [])]
        audit.add(check_id, ok, name, evidence[0]["line"] if evidence else None, message, evidence)

    init = [a for a in actions if a.terms == ("init",)]
    values = {}
    if len(init) == 1:
        for c in init[0].commands:
            if len(c.args) == 3 and c.args[0] == "setprop":
                values.setdefault(c.args[1], []).append(c.args[2])
    add("usb.init_lifecycle", len(init) == 1 and
        values.get("sys.usb.configfs") == ["1"] and
        values.get("sys.usb.e3.lifecycle") == ["1"] and
        len(values.get("sys.usb.controller", [])) == 1 and
        bool(values["sys.usb.controller"][0]),
        "Init must enable configfs/lifecycle and initialize one controller")
    mounts = occurrences(lambda args: len(args) >= 4 and args[0] == "mount" and
                         (args[1:3] == ("functionfs", "mtp") or args[3] == MTP))
    add("usb.mtp_mount_once_at_fs", len(mounts) == 1 and
        mounts[0][1].args[:4] == ("mount", "functionfs", "mtp", MTP) and
        set(mounts[0][0].terms) == {"fs", "property:sys.usb.configfs=1"} and
        len(mounts[0][0].terms) == 2,
        "MTP FunctionFS must mount exactly once, only in the configfs fs action", mounts)
    instances = occurrences(lambda args: args == ("mkdir", USB + "/functions/ffs.mtp"))
    before_mount = [(a, c) for a, c in instances if len(mounts) == 1 and
                    a is mounts[0][0] and c.line < mounts[0][1].line]
    add("usb.mtp_instance_before_mount", len(before_mount) == 1,
        "The startup action must create ffs.mtp before mounting its FunctionFS", before_mount)
    unmounts = occurrences(lambda args: len(args) >= 2 and
                          args[0] in {"umount", "unmount"} and MTP in args[1:])
    add("usb.no_mtp_remount_cleanup", not unmounts,
        "Device rc must retain the per-boot MTP FunctionFS mount", unmounts)
    none_actions = [a for a in actions if "property:sys.usb.config=none" in a.terms]
    audit.add("usb.no_second_none_action", not none_actions, name,
              none_actions[0].line if none_actions else None,
              "Device rc must not add a second config=none cleanup action",
              [{"line": a.line, "trigger": a.trigger} for a in none_actions])
    starters = occurrences(lambda args: args == ("start", "adbd"))
    starter_ok = len(starters) == 1
    if starter_ok:
        starter = starters[0][0]
        starter_ok = (frozenset(starter.terms) == BASE_GATES and len(starter.terms) == len(BASE_GATES)
                      and [c.args for c in starter.commands] == [
                          ("mkdir", USB + "/functions/ffs.mtp"), ("start", "adbd")])
    add("usb.adbd_independent_start", starter_ok,
        "Config action must only create ffs.mtp and start adbd without ready gates", starters)
    f1 = occurrences(lambda args: len(args) >= 3 and args[0] == "symlink" and
                     args[-1] == USB + "/configs/b.1/f1")
    f2 = occurrences(lambda args: len(args) >= 3 and args[0] == "symlink" and
                     args[-1] == USB + "/configs/b.1/f2")
    udc = occurrences(lambda args: len(args) >= 2 and args[:2] == ("write", USB + "/UDC"))
    state = occurrences(lambda args: args[:2] == ("setprop", "sys.usb.state"))
    binder = f1[0][0] if len(f1) == 1 else None
    unique = (binder is not None and len(f2) == len(udc) == len(state) == 1 and
              all(found[0][0] is binder for found in (f2, udc, state)))
    gates = BASE_GATES | READY_GATES
    add("usb.single_fully_gated_bind", unique and
        frozenset(binder.terms) == gates and len(binder.terms) == len(gates),
        "One action must own f1/f2/UDC/state under both ready, config, configfs and lifecycle gates",
        f1 + f2 + udc + state)
    expected = [
        ("symlink", USB + "/functions/ffs.adb", USB + "/configs/b.1/f1"),
        ("symlink", USB + "/functions/ffs.mtp", USB + "/configs/b.1/f2"),
        ("write", USB + "/idProduct", "0x4EE2"),
        ("write", USB + "/configs/b.1/strings/0x409/configuration", "mtp,adb"),
        ("write", USB + "/UDC", "${sys.usb.controller}"),
        ("setprop", "sys.usb.state", "mtp,adb"),
    ]
    add("usb.bind_operation_order", unique and [c.args for c in binder.commands] == expected,
        "Bind order must be f1, f2, identity, UDC, state ACK; no mount/start/cleanup in bind action",
        [(binder, c) for c in binder.commands] if binder is not None else [])
    audit.facts["usb_actions"] = [{"line": a.line, "trigger": a.trigger,
                                  "command_count": len(a.commands)} for a in actions]


def run_checks(repo_root, theme_path=None):
    repo_root = Path(repo_root).resolve()
    audit = Audit(repo_root)
    root = repo_root / "device_tree" / "recovery" / "root"
    paths = {"theme": Path(theme_path) if theme_path is not None else root / "twres" / "portrait.xml",
             "ui": root / "twres" / "ui.xml", "qcom_rc": root / "init.recovery.qcom.rc"}
    if not paths["theme"].is_absolute():
        paths["theme"] = repo_root / paths["theme"]
    sources, documents = {}, {}
    for key, path in paths.items():
        name = audit.path(path)
        audit.inputs[key] = name
        try:
            sources[key] = path.read_text(encoding="utf-8-sig")
            if key != "qcom_rc":
                documents[key] = XmlDocument(sources[key], name)
        except (OSError, UnicodeError, ET.ParseError, expat.ExpatError) as error:
            audit.add("input." + key, False, name, None, str(error))
    if "theme" in documents and "ui" in documents:
        check_theme(documents["theme"], documents["ui"], audit)
    if "qcom_rc" in sources:
        try:
            actions = parse_rc(sources["qcom_rc"])
        except ValueError as error:
            audit.add("input.qcom_rc_syntax", False, audit.inputs["qcom_rc"], None, str(error))
        else:
            check_usb(actions, audit.inputs["qcom_rc"], audit)
    return audit.result()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1],
                        help="Repository root (default: parent of this script's tools directory)")
    parser.add_argument("--theme", type=Path,
                        help="Read this portrait.xml instead; relative paths resolve under repo root")
    args = parser.parse_args(argv)
    result = run_checks(args.repo_root, args.theme)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
