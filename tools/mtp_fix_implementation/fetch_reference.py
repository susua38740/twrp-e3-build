#!/usr/bin/env python3
"""Fetch six small immutable reference files into this isolated review directory."""
from pathlib import Path
import hashlib
import json
from urllib.request import Request, urlopen

REVISION = "5c3d206a5eeb3d446bcda8248a405a4b278bab5c"
BLOBS = {
    "mtp/ffs/MtpFfsHandle.cpp": "a46cf1f2d77cf1ec00de1e05ba7929008f3502ad",
    "mtp/ffs/MtpServer.cpp": "2a9e305769d57e055b6a92be1b84128ec25d4dae",
    "mtp/ffs/MtpFfsHandle.h": "8c3725ec3071f8735a1c08770fa11ea8eaf53dd7",
    "mtp/ffs/MtpFfsCompatHandle.h": "6f47e60cb3a07d48adb29e2abee12b4c4d5c1696",
    "mtp/ffs/MtpFfsCompatHandle.cpp": "4027d601ca1175d11bd41585a0d381a367792bcf",
    "mtp/ffs/MtpDevHandle.cpp": "e22ba55b2f7004a2aa660aaf0753a72fdcc3329f",
}


def git_blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()


def main():
    directory = Path(__file__).resolve().parent
    destination = directory / "fixtures" / "upstream"
    manifest = {"revision": REVISION, "files": {}}
    for relative, expected in BLOBS.items():
        url = "https://raw.githubusercontent.com/TeamWin/android_bootable_recovery/" + REVISION + "/" + relative
        request = Request(url, headers={"User-Agent": "E3-MTP-source-review/1"})
        with urlopen(request, timeout=30) as response:
            data = response.read()
        actual = git_blob(data)
        if actual != expected:
            raise SystemExit("Reference blob mismatch: " + relative + " " + actual)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if target.read_bytes() != data:
                raise SystemExit("Existing reference differs; preserve it: " + str(target))
        else:
            target.write_bytes(data)
        manifest["files"][relative] = {"url": url, "git_blob_sha1": actual, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        print(relative + " " + actual)
    manifest_path = directory / "upstream_manifest.json"
    rendered = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if manifest_path.exists() and manifest_path.read_bytes() != rendered:
        raise SystemExit("Existing manifest differs; preserve it: " + str(manifest_path))
    if not manifest_path.exists():
        manifest_path.write_bytes(rendered)


if __name__ == "__main__":
    main()
