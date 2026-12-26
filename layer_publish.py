"""Build one reproducible Lambda layer ZIP from a public file and publish it by digest.

Standard library only. build runs without credentials. publish checks the digest again and creates
layers/<sha256>.zip once. Publishing the same bytes again is a success and changes nothing.
"""
import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import time
import urllib.parse
import urllib.request
import zipfile

LIMIT = 250 * 1024 ** 2  # Lambda accepts 250 MB for the function and its layers together
SHA256 = re.compile(r"[0-9a-f]{64}")
TARGET = re.compile(r"[A-Za-z0-9._+-]+(/[A-Za-z0-9._+-]+)*")


class HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, stream, code, message, headers, url):
        check_url(url)
        return super().redirect_request(request, stream, code, message, headers, url)


def check_url(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("the URL must be public https, without a user or password")


def download(url, opener=None):
    check_url(url)
    opener = opener or urllib.request.build_opener(HttpsOnly)
    with opener.open(urllib.request.Request(url, headers={"User-Agent": "layer-publish"}), timeout=60) as stream:
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("the file is larger than 250 MB")
    return data


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check(name, data, expected):
    if digest(data) != expected:
        raise ValueError(f"{name}: SHA-256 is {digest(data)}, expected {expected}")


def parse_files(text):
    files = json.loads(text)
    if not isinstance(files, list) or not files:
        raise ValueError("files must be a JSON list with at least one item")
    targets = set()
    for item in files:
        if not isinstance(item, dict) or not {"sha256", "target"} <= set(item) <= {"path", "sha256", "target", "mode"} \
                or not all(isinstance(v, str) for v in item.values()):
            raise ValueError("each file needs sha256 and target, and may have path and mode, all as text")
        parts = item["target"].split("/")
        if not SHA256.fullmatch(item["sha256"]) or not TARGET.fullmatch(item["target"]) or {".", ".."} & set(parts):
            raise ValueError(f"invalid file: {item}")
        if item.get("mode", "0755") not in ("0755", "0644"):
            raise ValueError("mode must be 0755 or 0644")
        if any(other == item["target"] or other.startswith(item["target"] + "/") or item["target"].startswith(other + "/") for other in targets):
            raise ValueError(f"target repeated or inside another one: {item['target']}")
        targets.add(item["target"])
    return files


def members(data, wanted):
    """Read the wanted regular files of a ZIP or TAR in memory. Nothing is extracted to disk."""
    found, room = {}, LIMIT

    def keep(name, stream):
        nonlocal room
        if name in found:
            raise ValueError(f"{name} appears twice in the archive")
        found[name] = stream.read(room + 1)
        room -= len(found[name])
        if room < 0:
            raise ValueError("the files are larger than 250 MB")

    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for item in archive.infolist():
                if item.filename in wanted:
                    if item.is_dir() or (item.external_attr >> 16) & 0o170000 not in (0, 0o100000):
                        raise ValueError(f"{item.filename} is not a regular file")
                    with archive.open(item) as stream:
                        keep(item.filename, stream)
    else:
        try:
            archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:*")
        except tarfile.TarError:
            raise ValueError("the file is not a ZIP or TAR. For a single binary, leave path out") from None
        with archive:
            seen = 0
            for item in archive:
                seen += item.size
                if seen > 8 * LIMIT:
                    raise ValueError("the archive is too large when open")
                if item.name in wanted:
                    if not item.isreg():
                        raise ValueError(f"{item.name} is not a regular file")
                    keep(item.name, archive.extractfile(item))
    missing = sorted(wanted - set(found))
    if missing:
        raise ValueError(f"not in the archive: {', '.join(missing)}")
    return found


def assemble(entries):
    """The same entries always give the same bytes: no compression, fixed date, order and modes."""
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", zipfile.ZIP_STORED) as archive:
        for target, mode, data in sorted(entries):
            item = zipfile.ZipInfo(target, (1980, 1, 1, 0, 0, 0))
            item.create_system = 3
            item.external_attr = (0o100000 | mode) << 16
            archive.writestr(item, data)
    return result.getvalue()


def build(url, sha256, files, zip_sha256, fetch=download):
    for name, value in (("sha256", sha256), ("zip-sha256", zip_sha256)):
        if not SHA256.fullmatch(value):
            raise ValueError(f"{name} must have 64 lowercase hexadecimal digits")
    files = parse_files(files)
    data = fetch(url)
    check("downloaded file", data, sha256)
    wanted = {item["path"] for item in files if "path" in item}
    contents = members(data, wanted) if wanted else {}
    entries = []
    for item in files:
        content = contents[item["path"]] if "path" in item else data
        check(item["target"], content, item["sha256"])
        entries.append((item["target"], int(item.get("mode", "0755"), 8), content))
    if sum(len(content) for _, _, content in entries) > LIMIT:
        raise ValueError("the layer is larger than 250 MB")
    result = assemble(entries)
    check("layer ZIP", result, zip_sha256)
    return result


def aws(*arguments):
    return subprocess.run(["aws", "s3api", *arguments, "--output", "json"], capture_output=True, text=True,
                          timeout=600, stdin=subprocess.DEVNULL)


def publish(path, bucket, sha256, call=aws, sleep=time.sleep):
    if not SHA256.fullmatch(sha256):
        raise ValueError("invalid SHA-256")
    check("layer ZIP", path.read_bytes(), sha256)
    key = f"layers/{sha256}.zip"
    for attempt in range(4):
        done = call("put-object", "--bucket", bucket, "--key", key, "--body", str(path), "--content-type", "application/zip",
                    "--checksum-sha256", base64.b64encode(bytes.fromhex(sha256)).decode(), "--if-none-match", "*")
        if done.returncode == 0:
            return {"key": key, "sha256": sha256, "created": True}
        if "PreconditionFailed" in done.stderr:
            return {"key": key, "sha256": sha256, "created": False}
        if "ConditionalRequestConflict" not in done.stderr or attempt == 3:
            raise ValueError("upload failed: " + " ".join(done.stderr.split())[:300])
        sleep(2 ** attempt)  # another run is writing the same key


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    maker = modes.add_parser("build")
    for name in ("url", "sha256", "files", "zip-sha256"):
        maker.add_argument("--" + name, required=True)
    maker.add_argument("--output", type=Path, required=True)
    sender = modes.add_parser("publish")
    sender.add_argument("zip", type=Path)
    sender.add_argument("--bucket", required=True)
    sender.add_argument("--sha256", required=True)
    args = parser.parse_args(arguments)
    if args.mode == "build":
        args.output.write_bytes(build(args.url, args.sha256, args.files, args.zip_sha256))
        print(f"layer ZIP ok: {args.zip_sha256}")
        return
    receipt = publish(args.zip, args.bucket, args.sha256)
    print("created" if receipt["created"] else "already published, nothing changed", receipt["key"])
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
            stream.write(f"key={receipt['key']}\n")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"layer refused: {error}")
