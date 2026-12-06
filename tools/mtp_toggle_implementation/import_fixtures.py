#!/usr/bin/env python3
"""Import local, fully pinned upstream fixtures; never accesses network or devices."""
import argparse
import hashlib
import json
from pathlib import Path

REVISION = "5c3d206a5eeb3d446bcda8248a405a4b278bab5c"
BLOBS = {
    "etc/init.rc": "5c13ef74bc3212be8b2f2dd17bba57044ab7d84a",
    "partitionmanager.cpp": "2766b4c07ad77d364069af7afcd18d537fab238d",
    "mtp/ffs/mtp_MtpServer.cpp": "ce890d15d753fc456c877232fd6906f84d97dff5",
    "mtp/ffs/twrpMtp.cpp": "d636580702c8165e0ad0eb5666794f4665584169",
    "mtp/ffs/MtpDescriptors.cpp": "54306a9978d680f199aa9604bdf4dc70cded8769",
    "mtp/ffs/MtpFfsHandle.cpp": "a46cf1f2d77cf1ec00de1e05ba7929008f3502ad",
    "mtp/ffs/MtpServer.cpp": "2a9e305769d57e055b6a92be1b84128ec25d4dae",
    "mtp/ffs/MtpFfsHandle.h": "8c3725ec3071f8735a1c08770fa11ea8eaf53dd7",
    "mtp/ffs/MtpFfsCompatHandle.h": "6f47e60cb3a07d48adb29e2abee12b4c4d5c1696",
    "mtp/ffs/MtpFfsCompatHandle.cpp": "4027d601ca1175d11bd41585a0d381a367792bcf",
    "mtp/ffs/MtpDevHandle.cpp": "e22ba55b2f7004a2aa660aaf0753a72fdcc3329f",
}

def blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", required=True, type=Path)
    args = parser.parse_args()
    out = Path(__file__).resolve().parent
    files = {}
    staged = []
    for rel, expected in BLOBS.items():
        data = (args.source_root / rel).read_bytes().replace(b"\r\n", b"\n")
        if b"\r" in data or blob(data) != expected:
            raise SystemExit("Pinned upstream mismatch: " + rel)
        staged.append((out / "fixtures/upstream" / rel, data))
        files[rel] = {"git_blob_sha1": expected, "sha256": hashlib.sha256(data).hexdigest(),
                      "bytes": len(data), "url": "https://raw.githubusercontent.com/TeamWin/android_bootable_recovery/" + REVISION + "/" + rel}
    for path, data in staged:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.read_bytes() != data:
            raise SystemExit("Existing fixture differs; no overwrite: " + str(path))
        if not path.exists():
            path.write_bytes(data)
    manifest = out / "upstream_manifest.json"
    text = json.dumps({"revision": REVISION, "files": files}, indent=2) + "\n"
    if manifest.exists() and manifest.read_text(encoding="utf-8") != text:
        raise SystemExit("Existing manifest differs; no overwrite")
    if not manifest.exists():
        manifest.write_bytes(text.encode("utf-8"))
    print("Imported " + str(len(staged)) + " pinned fixtures; source unchanged")

if __name__ == "__main__":
    main()
