#!/usr/bin/env python3
"""Replay the minimal E3 MTP ep0 fix against TeamWin 5c3d206a only.

No network, git mutation, Android build, or device access is performed here.
Default mode validates and reports; --apply explicitly writes only two cpp files.
All six inputs must match their pinned upstream Git blobs (or this exact patch).
LF and uniform CRLF checkouts are accepted; each file keeps its line endings.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from typing import Dict, List, Tuple

UPSTREAM_REVISION = "5c3d206a5eeb3d446bcda8248a405a4b278bab5c"
PATCH_ID = "E3_MTP_KEEP_EP0_V1"
UPSTREAM_BLOBS = {
    "mtp/ffs/MtpFfsHandle.cpp": "a46cf1f2d77cf1ec00de1e05ba7929008f3502ad",
    "mtp/ffs/MtpServer.cpp": "2a9e305769d57e055b6a92be1b84128ec25d4dae",
    "mtp/ffs/MtpFfsHandle.h": "8c3725ec3071f8735a1c08770fa11ea8eaf53dd7",
    "mtp/ffs/MtpFfsCompatHandle.h": "6f47e60cb3a07d48adb29e2abee12b4c4d5c1696",
    "mtp/ffs/MtpFfsCompatHandle.cpp": "4027d601ca1175d11bd41585a0d381a367792bcf",
    "mtp/ffs/MtpDevHandle.cpp": "e22ba55b2f7004a2aa660aaf0753a72fdcc3329f",
}

# Literal old blocks are deliberately not regular expressions or fuzzy matches.
CTOR_OLD = "MtpFfsHandle::MtpFfsHandle(int controlFd) {\n"
CTOR_NEW = "MtpFfsHandle::MtpFfsHandle(int controlFd) : mCtx(0) {\n"
CLOSE_OLD = """void MtpFfsHandle::close() {
\tio_destroy(mCtx);
\tcloseEndpoints();
\tcloseConfig();
}
"""
CLOSE_NEW = """void MtpFfsHandle::close() {
\t// E3_MTP_KEEP_EP0_V1: retry data endpoints without unregistering the gadget.
\tif (mCtx != 0) {
\t\tio_destroy(mCtx);
\t\tmCtx = 0;
\t}
\tcloseEndpoints();
\tmEventFd.reset();
\t// mControl owns ep0; unique_fd releases it when the handle is destroyed.
}
"""
SERVER_OLD = """void MtpServer::run() {
\tif (mHandle->start(mPtp)) {
\t\tMTPE("Failed to start usb driver!\\n");
\t\tmHandle->close();
        int controlFd = open(FFS_MTP_EP0, O_RDWR);
        bool ffs_ok = access(FFS_MTP_EP0, W_OK) == 0;
        if (ffs_ok) {
            bool aio_compat = android::base::GetBoolProperty("sys.usb.ffs.aio_compat", false);
            mHandle = aio_compat ? new MtpFfsCompatHandle(controlFd) : new MtpFfsHandle(controlFd);
            mHandle->writeDescriptors(mPtp);
        } else {
            mHandle = new MtpDevHandle(controlFd);
        }
\t\treturn;
\t}
"""
SERVER_NEW = """void MtpServer::run() {
\tif (mHandle->start(mPtp)) {
\t\tMTPE("Failed to start usb driver!\\n");
\t\tmHandle->close();
\t\t// E3_MTP_KEEP_EP0_V1: the outer loop retries this same handle.
\t\treturn;
\t}
"""
HUNKS: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "mtp/ffs/MtpFfsHandle.cpp": ((CTOR_OLD, CTOR_NEW), (CLOSE_OLD, CLOSE_NEW)),
    "mtp/ffs/MtpServer.cpp": ((SERVER_OLD, SERVER_NEW),),
}


class PatchError(RuntimeError):
    """Source identity, patch state, or write validation failed."""


def git_blob_sha1(data: bytes) -> str:
    header = b"blob " + str(len(data)).encode("ascii") + b"\0"
    return hashlib.sha1(header + data).hexdigest()


def canonical_text(raw: bytes, label: str) -> Tuple[str, str]:
    if b"\r\n" in raw:
        normalized = raw.replace(b"\r\n", b"\n")
        if b"\r" in normalized or normalized.count(b"\n") != raw.count(b"\r\n"):
            raise PatchError(label + ": mixed or unsupported line endings")
        newline = "\r\n"
    else:
        normalized = raw
        if b"\r" in raw:
            raise PatchError(label + ": unsupported CR line endings")
        newline = "\n"
    try:
        return normalized.decode("utf-8"), newline
    except UnicodeDecodeError as error:
        raise PatchError(label + ": expected UTF-8 source") from error


def encode_text(text: str, newline: str) -> bytes:
    return text.replace("\n", newline).encode("utf-8")


def replace_exact(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise PatchError(label + ": expected one literal source block, got " + str(count))
    return text.replace(old, new, 1)


def verify_base(text: str, relative: str) -> None:
    actual = git_blob_sha1(text.encode("utf-8"))
    expected = UPSTREAM_BLOBS[relative]
    if actual != expected:
        raise PatchError(relative + ": pinned upstream blob mismatch (expected " + expected + ", got " + actual + ")")


def transform(relative: str, raw: bytes) -> Tuple[bytes, str]:
    """Validate one complete file, then apply or strictly recognize this patch."""
    if relative not in HUNKS:
        raise PatchError("Not a patch target: " + relative)
    text, newline = canonical_text(raw, relative)
    if PATCH_ID in text:
        if text.count(PATCH_ID) != 1:
            raise PatchError(relative + ": invalid patch marker count")
        base = text
        for index, (old, new) in reversed(list(enumerate(HUNKS[relative]))):
            base = replace_exact(base, new, old, relative + " reverse hunk " + str(index))
        verify_base(base, relative)
        rebuilt = base
        for index, (old, new) in enumerate(HUNKS[relative]):
            rebuilt = replace_exact(rebuilt, old, new, relative + " replay hunk " + str(index))
        if rebuilt != text:
            raise PatchError(relative + ": marker exists but complete patched content differs")
        return raw, "already_patched"
    if "E3_MTP_KEEP_EP0_" in text:
        raise PatchError(relative + ": unknown E3 patch marker version")
    verify_base(text, relative)
    for index, (old, new) in enumerate(HUNKS[relative]):
        text = replace_exact(text, old, new, relative + " hunk " + str(index))
    if text.count(PATCH_ID) != 1:
        raise PatchError(relative + ": patch marker missing after transform")
    return encode_text(text, newline), "would_patch"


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
class PatchPlan:
    root: Path
    snapshots: Tuple[Snapshot, ...]
    changes: Tuple[Change, ...]


def checked_path(root: Path, relative: str) -> Path:
    candidate = root
    for part in Path(relative).parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise PatchError(relative + ": symlink inputs are not accepted")
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise PatchError(relative + ": path resolves outside recovery root") from error
    if not resolved.is_file():
        raise PatchError(relative + ": expected a regular source file")
    return resolved


def validate_compatibility(texts: Dict[str, str]) -> None:
    header = texts["mtp/ffs/MtpFfsCompatHandle.h"]
    source = texts["mtp/ffs/MtpFfsCompatHandle.cpp"]
    base_header = texts["mtp/ffs/MtpFfsHandle.h"]
    if "class MtpFfsCompatHandle : public MtpFfsHandle" not in header:
        raise PatchError("Compat no longer inherits MtpFfsHandle")
    if re.search(r"\bclose\s*\(", header + "\n" + source):
        raise PatchError("Compat defines close(); review its virtual cleanup behavior")
    if "void close() override;" not in base_header:
        raise PatchError("Expected virtual MtpFfsHandle::close contract is missing")
    if "io_setup(" in source:
        raise PatchError("Compat now creates AIO contexts; review cleanup contract")
    if "mFd.reset(TEMP_FAILURE_RETRY(open(mtp_dev_path, O_RDWR)));" not in texts["mtp/ffs/MtpDevHandle.cpp"]:
        raise PatchError("Legacy MtpDevHandle::start no longer reopens its fd")


def plan_patches(recovery_root: Path) -> PatchPlan:
    root = Path(recovery_root).resolve()
    if not root.is_dir():
        raise PatchError("Expected an existing recovery source root: " + str(root))
    snapshots: List[Snapshot] = []
    texts: Dict[str, str] = {}
    # Read and preflight every input before any source mutation.
    for relative in UPSTREAM_BLOBS:
        path = checked_path(root, relative)
        raw = path.read_bytes()
        snapshot = Snapshot(relative, path, raw, stat.S_IMODE(path.stat().st_mode))
        snapshots.append(snapshot)
        text, _ = canonical_text(raw, relative)
        texts[relative] = text
        if relative not in HUNKS:
            verify_base(text, relative)
    validate_compatibility(texts)
    changes = []
    for snapshot in snapshots:
        if snapshot.relative in HUNKS:
            after, status = transform(snapshot.relative, snapshot.before)
            changes.append(Change(snapshot, after, status))
    return PatchPlan(root, tuple(snapshots), tuple(changes))


def _atomic_replace(path: Path, content: bytes, mode: int) -> None:
    # Each file is replaced atomically. commit_plan rolls back prior writes on error.
    descriptor, temporary_name = tempfile.mkstemp(prefix=".e3-mtp-", suffix=".tmp", dir=str(path.parent))
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def commit_plan(plan: PatchPlan) -> int:
    for snapshot in plan.snapshots:
        current = checked_path(plan.root, snapshot.relative)
        if current != snapshot.path or current.read_bytes() != snapshot.before:
            raise PatchError(snapshot.relative + ": changed after preflight; no writes performed")
    committed: List[Change] = []
    try:
        for change in plan.changes:
            if change.after == change.snapshot.before:
                continue
            snapshot = change.snapshot
            if checked_path(plan.root, snapshot.relative).read_bytes() != snapshot.before:
                raise PatchError(snapshot.relative + ": changed during commit")
            _atomic_replace(snapshot.path, change.after, snapshot.mode)
            committed.append(change)
        for change in plan.changes:
            if change.snapshot.path.read_bytes() != change.after:
                raise PatchError(change.snapshot.relative + ": post-write verification failed")
    except Exception as error:
        rollback_errors = []
        for change in reversed(committed):
            try:
                snapshot = change.snapshot
                # Preserve another writer's edits rather than overwriting them.
                current = checked_path(plan.root, snapshot.relative).read_bytes()
                if current != change.after:
                    raise PatchError("concurrent edit encountered; original bytes were not restored")
                _atomic_replace(snapshot.path, snapshot.before, snapshot.mode)
            except Exception as rollback_error:
                rollback_errors.append(change.snapshot.relative + ": " + str(rollback_error))
        suffix = "; rollback errors: " + " | ".join(rollback_errors) if rollback_errors else "; prior source writes rolled back"
        raise PatchError("Patch commit failed: " + str(error) + suffix) from error
    return len(committed)


def unified_diff(plan: PatchPlan) -> str:
    parts = []
    for change in plan.changes:
        if change.after == change.snapshot.before:
            continue
        old, _ = canonical_text(change.snapshot.before, change.snapshot.relative)
        new, _ = canonical_text(change.after, change.snapshot.relative)
        parts.extend(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                         fromfile="a/" + change.snapshot.relative,
                                         tofile="b/" + change.snapshot.relative))
    return "".join(parts)


def report(plan: PatchPlan, apply: bool, written: int) -> dict:
    return {
        "patch_id": PATCH_ID,
        "upstream_revision": UPSTREAM_REVISION,
        "root": str(plan.root),
        "mode": "apply" if apply else "check",
        "source_files_written": written,
        "compat_close": "inherits MtpFfsHandle::close; no override; no AIO io_setup",
        "files": [{"path": change.snapshot.relative,
                   "status": "patched" if apply and change.status == "would_patch" else change.status,
                   "sha256_before": hashlib.sha256(change.snapshot.before).hexdigest(),
                   "sha256_after": hashlib.sha256(change.after).hexdigest()}
                  for change in plan.changes],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recovery-root", required=True, type=Path,
                        help="Root of android_bootable_recovery, not an Android device tree")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Validate only (default)")
    mode.add_argument("--apply", action="store_true", help="Apply the two preflighted cpp changes")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--diff", action="store_true", help="Print the exact proposed unified diff")
    output.add_argument("--json", action="store_true", help="Print a machine-readable result")
    args = parser.parse_args(argv)
    try:
        plan = plan_patches(args.recovery_root)
        diff = unified_diff(plan) if args.diff else ""
        written = commit_plan(plan) if args.apply else 0
        result = report(plan, args.apply, written)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(PATCH_ID + " base=" + UPSTREAM_REVISION + " mode=" + result["mode"])
            print("Compat close: inherited; base AIO context initialized to zero")
            for item in result["files"]:
                print(item["status"] + " " + item["path"])
            print("source_files_written=" + str(written))
            if diff:
                print(diff, end="")
        return 0
    except (PatchError, OSError) as error:
        print("PATCH_ERROR: " + str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
