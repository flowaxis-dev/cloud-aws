"""Publish one ARM64 Lambda ZIP to S3 by digest and print its receipt.

Standard library only. The object is created once and never overwritten. Publishing the same bytes
again returns the version that already exists.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import zipfile

LIMIT = 250 * 1024 ** 2


def check_zip(path):
    """Accept only a ZIP with one regular executable: a 64-bit little-endian ARM64 ELF named bootstrap."""
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if [item.filename for item in entries] != ["bootstrap"]:
            raise ValueError("the ZIP must contain only bootstrap")
        item = entries[0]
        if (item.external_attr >> 16) & 0o170111 != 0o100111:
            raise ValueError("bootstrap must be a regular executable file")
        if not 0 < item.file_size <= LIMIT:
            raise ValueError("bootstrap is empty or too large")
        with archive.open(item) as stream:
            header = stream.read(20)
            while stream.read(1 << 20):
                pass  # reading to the end checks the CRC
    if len(header) < 20 or header[:6] != b"\x7fELF\x02\x01" or struct.unpack("<H", header[18:20])[0] != 183:
        raise ValueError("bootstrap is not a Linux ARM64 binary")


def aws(*arguments):
    return subprocess.run(["aws", "s3api", *arguments, "--output", "json"], capture_output=True, text=True,
                          timeout=300, stdin=subprocess.DEVNULL)


def publish(path, bucket, repository_id, call=aws, check=check_zip):
    check(path)
    if not re.fullmatch(r"[1-9][0-9]{0,19}", repository_id):
        raise ValueError("the repository ID must be a number")
    raw = hashlib.sha256(path.read_bytes()).digest()
    checksum = base64.b64encode(raw).decode()
    key = f"repository_id:{repository_id}/{base64.urlsafe_b64encode(raw).decode().rstrip('=')}.zip"
    done = call("put-object", "--bucket", bucket, "--key", key, "--body", str(path),
                "--checksum-sha256", checksum, "--if-none-match", "*")
    if done.returncode == 0:
        version = json.loads(done.stdout).get("VersionId")
    elif "PreconditionFailed" in done.stderr:
        version = None  # these bytes were published before
    else:
        raise ValueError("upload failed: " + " ".join(done.stderr.split())[:300])
    pinned = ["--version-id", version] if version else []
    done = call("head-object", "--bucket", bucket, "--key", key, "--checksum-mode", "ENABLED", *pinned)
    if done.returncode:
        raise ValueError("readback failed: " + " ".join(done.stderr.split())[:300])
    found = json.loads(done.stdout)
    if found.get("ChecksumSHA256") != checksum or found.get("ContentLength") != path.stat().st_size:
        raise ValueError("the stored object does not match the ZIP")
    if found.get("VersionId") in (None, "", "null") or (version and found["VersionId"] != version):
        raise ValueError("the bucket must be versioned")
    return {"bucket": bucket, "key": key, "version_id": found["VersionId"], "sha256_base64": checksum}


def main(arguments=None, check=check_zip, description=__doc__):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("zip", type=Path)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--repository-id", required=True, help="folder of the repository in the bucket")
    parser.add_argument("--sha256", required=True, help="digest recorded by the build job")
    args = parser.parse_args(arguments)
    if hashlib.sha256(args.zip.read_bytes()).hexdigest() != args.sha256:
        raise ValueError("the ZIP does not match the build digest")
    receipt = json.dumps(publish(args.zip, args.bucket, args.repository_id, check=check), sort_keys=True)
    print(receipt)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
            stream.write(f"artifact={receipt}\n")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"publication failed: {error}")
