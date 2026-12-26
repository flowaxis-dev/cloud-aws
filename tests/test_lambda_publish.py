import base64
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
import zipfile

from lambda_publish import check_zip, main, publish

ELF = b"\x7fELF\x02\x01\x01" + b"\0" * 9 + struct.pack("<HH", 2, 183) + b"\0" * 44


class Bucket:
    """Versioned bucket that answers like the AWS CLI."""

    def __init__(self, versioned=True):
        self.objects, self.versioned, self.corrupt, self.calls = {}, versioned, False, []

    def __call__(self, operation, *arguments):
        options = dict(zip(arguments[::2], arguments[1::2]))
        self.calls.append((operation, options))
        key = options["--key"]
        if operation == "put-object":
            if options["--if-none-match"] != "*":
                raise AssertionError("overwrite allowed")
            if key in self.objects:
                return subprocess.CompletedProcess([], 254, "", "An error occurred (PreconditionFailed)")
            body = Path(options["--body"]).read_bytes()
            self.objects[key] = body
            reply = {"VersionId": "v-1"} if self.versioned else {}
            return subprocess.CompletedProcess([], 0, json.dumps(reply), "")
        body = self.objects[key] + (b"x" if self.corrupt else b"")
        reply = {"ContentLength": len(body),
                 "ChecksumSHA256": base64.b64encode(hashlib.sha256(body).digest()).decode()}
        if self.versioned:
            reply["VersionId"] = "v-1"
        return subprocess.CompletedProcess([], 0, json.dumps(reply), "")


class PublishTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "app.zip"
        self.pack()

    def pack(self, body=ELF, name="bootstrap", mode=0o100755, extra=False):
        with zipfile.ZipFile(self.path, "w") as archive:
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            archive.writestr(info, body)
            if extra:
                archive.writestr("other", b"x")

    def test_receipt_is_bound_to_the_bytes(self):
        bucket = Bucket()
        receipt = publish(self.path, "artifacts", "20", bucket)
        raw = hashlib.sha256(self.path.read_bytes()).digest()
        self.assertEqual(base64.b64decode(receipt["sha256_base64"]), raw)
        self.assertRegex(receipt["key"], r"^repository_id:20/[A-Za-z0-9_-]{43}[.]zip$")
        self.assertEqual(bucket.calls[1][1]["--version-id"], "v-1")

    def test_same_bytes_return_the_same_receipt(self):
        bucket = Bucket()
        first = publish(self.path, "artifacts", "20", bucket)
        self.assertEqual(publish(self.path, "artifacts", "20", bucket), first)

    def test_corrupt_readback(self):
        bucket = Bucket()
        bucket.corrupt = True
        with self.assertRaisesRegex(ValueError, "does not match"):
            publish(self.path, "artifacts", "20", bucket)

    def test_unversioned_bucket(self):
        with self.assertRaisesRegex(ValueError, "versioned"):
            publish(self.path, "artifacts", "20", Bucket(versioned=False))

    def test_denied_upload(self):
        def denied(*_):
            return subprocess.CompletedProcess([], 254, "", "An error occurred (AccessDenied)")
        with self.assertRaisesRegex(ValueError, "AccessDenied"):
            publish(self.path, "artifacts", "20", denied)

    def test_unexpected_packages(self):
        amd64 = ELF[:18] + struct.pack("<H", 62) + ELF[20:]
        for case in ({"body": amd64}, {"body": b"#!/bin/sh"}, {"name": "main"}, {"mode": 0o100644},
                     {"mode": 0o120755}, {"extra": True}):
            with self.subTest(case), self.assertRaises(ValueError):
                self.pack(**case)
                check_zip(self.path)

    def test_only_a_repository_id_names_the_folder(self):
        for name in ("", "0", "api", "20/..", "20:30"):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "repository ID"):
                publish(self.path, "artifacts", name, Bucket())

    def test_build_digest_is_required(self):
        with self.assertRaisesRegex(ValueError, "build digest"):
            main([str(self.path), "--bucket", "artifacts", "--repository-id", "20", "--sha256", "0" * 64])


if __name__ == "__main__":
    unittest.main()
