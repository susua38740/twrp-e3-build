#!/usr/bin/env python3
"""Validate/replay E3 toggle candidate against fixed TeamWin 5c3d206a only.

Default is read-only. --apply writes at most five pinned recovery source files.
No network, git, device access, or Android/C++ build is performed.
"""
from __future__ import annotations
import argparse
from dataclasses import dataclass
import difflib
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from typing import Tuple

from import_fixtures import BLOBS, REVISION, blob
import patchspec

HERE = Path(__file__).resolve().parent

class PatchError(RuntimeError):
    pass

def canonical(raw: bytes, label: str):
    if b"\r\n" in raw:
        normalized = raw.replace(b"\r\n", b"\n")
        if b"\r" in normalized or normalized.count(b"\n") != raw.count(b"\r\n"):
            raise PatchError(label + ": mixed or unsupported line endings")
        newline = "\r\n"
    else:
        normalized, newline = raw, "\n"
        if b"\r" in raw:
            raise PatchError(label + ": unsupported CR line endings")
    try:
        return normalized.decode("utf-8"), newline
    except UnicodeDecodeError as exc:
        raise PatchError(label + ": expected UTF-8") from exc

def replay(text: str, hunks, label: str):
    for index, (old, new) in enumerate(hunks):
        count = text.count(old)
        if count != 1:
            raise PatchError(label + ": hunk " + str(index) + " expected exactly one literal match, got " + str(count))
        text = text.replace(old, new, 1)
    return text

def checked_path(root: Path, relative: str):
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            raise PatchError(relative + ": symlink inputs are not accepted")
    resolved = current.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise PatchError(relative + ": path escapes recovery root") from exc
    if not resolved.is_file():
        raise PatchError(relative + ": expected regular input file")
    return resolved

def fixture_base(relative: str):
    fixture = checked_path(HERE / "fixtures/upstream", relative)
    text, _ = canonical(fixture.read_bytes(), relative + " fixture")
    if blob(text.encode()) != BLOBS[relative]:
        raise PatchError(relative + ": bundled fixture differs from pinned Git blob")
    return text

def variants(relative: str):
    base = fixture_base(relative)
    ep0 = replay(base, patchspec.EP0_HUNKS.get(relative, ()), relative + " ep0")
    final = replay(ep0, patchspec.toggle_hunks(relative), relative + " toggle")
    return base, ep0, final

def transform(relative: str, raw: bytes):
    text, newline = canonical(raw, relative)
    base, ep0, final = variants(relative)
    if text == final:
        return raw, "already_patched" if relative in patchspec.TARGETS else "verified_upstream"
    if text == base:
        status = "would_patch_upstream"
    elif text == ep0:
        status = "would_patch_ep0"
    else:
        raise PatchError(relative + ": complete source matches neither pinned upstream, exact ep0 V1, nor exact combined candidate")
    return final.replace("\n", newline).encode(), status

@dataclass(frozen=True)
class Snapshot:
    relative: str
    path: Path
    before: bytes
    mode: int

@dataclass(frozen=True)
class Change:
    snapshot: Snapshot
    after: bytes
    status: str

@dataclass(frozen=True)
class Plan:
    root: Path
    snapshots: Tuple[Snapshot, ...]
    changes: Tuple[Change, ...]

def plan_patches(recovery_root: Path):
    root = Path(recovery_root).resolve()
    if not root.is_dir():
        raise PatchError("Expected existing recovery source root")
    fixtures = (HERE / "fixtures/upstream").resolve()
    if root == fixtures or fixtures in root.parents:
        raise PatchError("Bundled upstream fixtures are immutable patch inputs; patch an independent copy")
    snapshots, changes = [], []
    for relative in BLOBS:
        path = checked_path(root, relative)
        raw = path.read_bytes()
        snapshot = Snapshot(relative, path, raw, stat.S_IMODE(path.stat().st_mode))
        snapshots.append(snapshot)
        after, status = transform(relative, raw)
        if relative in patchspec.TARGETS:
            changes.append(Change(snapshot, after, status))
    return Plan(root, tuple(snapshots), tuple(changes))

def _atomic_replace(path: Path, data: bytes, mode: int):
    descriptor, name = tempfile.mkstemp(prefix=".e3-toggle-", suffix=".tmp", dir=str(path.parent))
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()

def commit_plan(plan: Plan):
    for snapshot in plan.snapshots:
        current = checked_path(plan.root, snapshot.relative)
        if current != snapshot.path or current.read_bytes() != snapshot.before:
            raise PatchError(snapshot.relative + ": changed after preflight; zero source writes")
    committed = []
    try:
        for change in plan.changes:
            if change.after == change.snapshot.before:
                continue
            if checked_path(plan.root, change.snapshot.relative).read_bytes() != change.snapshot.before:
                raise PatchError(change.snapshot.relative + ": concurrent source edit")
            _atomic_replace(change.snapshot.path, change.after, change.snapshot.mode)
            committed.append(change)
        for change in plan.changes:
            if change.snapshot.path.read_bytes() != change.after:
                raise PatchError(change.snapshot.relative + ": post-write verification failed")
    except Exception as exc:
        errors = []
        for change in reversed(committed):
            snapshot = change.snapshot
            try:
                if checked_path(plan.root, snapshot.relative).read_bytes() != change.after:
                    raise PatchError("concurrent edit preserved")
                _atomic_replace(snapshot.path, snapshot.before, snapshot.mode)
            except Exception as rollback:
                errors.append(snapshot.relative + ": " + str(rollback))
        suffix = "; prior writes restored" if not errors else "; rollback conflicts: " + " | ".join(errors)
        raise PatchError("Patch commit failed: " + str(exc) + suffix) from exc
    return len(committed)

def unified_diff(plan: Plan):
    parts = []
    for change in plan.changes:
        old, _ = canonical(change.snapshot.before, change.snapshot.relative)
        new, _ = canonical(change.after, change.snapshot.relative)
        parts.extend(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
            fromfile="a/" + change.snapshot.relative, tofile="b/" + change.snapshot.relative))
    return "".join(parts)

def report(plan: Plan, applied=False, written=0):
    return {"patch_id": patchspec.PATCH_ID, "upstream_revision": REVISION,
        "mode": "apply" if applied else "check", "root": str(plan.root),
        "source_files_written": written, "complete_input_blobs_checked": len(plan.snapshots),
        "preserves_ep0": patchspec.EP0_ID,
        "files": [{"path": c.snapshot.relative, "status": c.status,
            "sha256_before": hashlib.sha256(c.snapshot.before).hexdigest(),
            "sha256_after": hashlib.sha256(c.after).hexdigest()} for c in plan.changes]}

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recovery-root", required=True, type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="validate/report only (default)")
    modes.add_argument("--apply", action="store_true", help="write the preflighted five-file candidate")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--diff", action="store_true")
    args = parser.parse_args(argv)
    try:
        plan = plan_patches(args.recovery_root)
        diff = unified_diff(plan) if args.diff else ""
        written = commit_plan(plan) if args.apply else 0
        result = report(plan, args.apply, written)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print(patchspec.PATCH_ID + " base=" + REVISION + " mode=" + result["mode"])
            print("complete_input_blobs_checked=" + str(len(plan.snapshots)) + " source_files_written=" + str(written))
            for item in result["files"]:
                print(item["status"] + " " + item["path"])
            if diff:
                print(diff, end="")
        return 0
    except (PatchError, OSError) as exc:
        print("PATCH_ERROR: " + str(exc), file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
