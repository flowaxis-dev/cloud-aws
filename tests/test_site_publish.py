import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import lambda_publish
from site_publish import check_site
import site_publish
from tests.test_lambda_publish import Bucket


class SiteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "site.zip"

    def pack(self, names=("index.html", "main-ABCDEFGH.js"), mode=0o100644):
        with zipfile.ZipFile(self.path, "w") as archive:
            for name in names:
                info = zipfile.ZipInfo(name)
                info.external_attr = mode << 16
                archive.writestr(info, name)

    def test_the_receipt_is_the_same_as_for_a_function(self):
        self.pack()
        receipt = lambda_publish.publish(self.path, "artifacts", "20", Bucket(), check=check_site)
        self.assertEqual(set(receipt), {"bucket", "key", "version_id", "sha256_base64"})
        self.assertRegex(receipt["key"], r"^repository_id:20/[A-Za-z0-9_-]{43}[.]zip$")
        with self.assertRaisesRegex(ValueError, "only bootstrap"):
            lambda_publish.publish(self.path, "artifacts", "20", Bucket())

    def test_names(self):
        self.pack((".well-known/security.txt", "legal/terms/index.html", "a@2x.png"))
        check_site(self.path)
        for name in ("/index.html", "../index.html", "a/../b.html", "a\\b.html", ".env", "a/.git/x", "a b.html", "a//b.html", "a/", "é.html"):
            self.pack(("index.html", name))
            with self.subTest(name), self.assertRaisesRegex(ValueError, "file name"):
                check_site(self.path)

    def test_content(self):
        for names, mode in (((), 0o100644), (("main.js",), 0o100644), (("index.html",), 0o120777), (("index.html",), 0)):
            self.pack(names, mode)
            with self.subTest(names=names, mode=mode), self.assertRaises(ValueError):
                check_site(self.path)
        for name in ("MAX_FILES", "MAX_BYTES"):
            self.pack()
            with patch.object(site_publish, name, 1), self.assertRaisesRegex(ValueError, "too large"):
                check_site(self.path)

    def test_the_command_checks_the_digest_and_writes_the_receipt(self):
        self.pack()
        out = self.path.with_name("out")
        digest = lambda_publish.hashlib.sha256(self.path.read_bytes()).hexdigest()
        arguments = [str(self.path), "--bucket", "artifacts", "--repository-id", "20", "--sha256"]
        with patch.object(lambda_publish.publish, "__defaults__", (Bucket(), lambda_publish.check_zip)), patch.dict(os.environ, {"GITHUB_OUTPUT": str(out)}):
            lambda_publish.main([*arguments, digest], check=check_site)
            with self.assertRaisesRegex(ValueError, "build digest"):
                lambda_publish.main([*arguments, "0" * 64], check=check_site)
        self.assertEqual(json.loads(out.read_text().removeprefix("artifact="))["bucket"], "artifacts")


if __name__ == "__main__":
    unittest.main()
