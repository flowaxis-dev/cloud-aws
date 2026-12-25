import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
import zipfile

from layer_publish import assemble, build, check_url, download, publish

URL = "https://example.com/tool.zip"
BINARY, NOTES = b"\x7fELF binary", b"notes"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def make_zip(entries):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return stream.getvalue()


def make_tar(items):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, data, kind in items:
            item = tarfile.TarInfo(name)
            item.type, item.linkname = kind, "/etc/passwd" if kind != tarfile.REGTYPE else ""
            item.size = len(data) if kind == tarfile.REGTYPE else 0
            archive.addfile(item, io.BytesIO(data))
    return stream.getvalue()


FILES = [{"path": "dist/tool", "sha256": sha(BINARY), "target": "bin/tool"},
         {"path": "NOTES", "sha256": sha(NOTES), "target": "share/NOTES", "mode": "0644"}]
EXPECTED = assemble([("bin/tool", 0o755, BINARY), ("share/NOTES", 0o644, NOTES)])


class BuildTests(unittest.TestCase):
    def make(self, data, files=FILES, expected=sha(EXPECTED), source=None):
        return build(URL, source or sha(data), json.dumps(files), expected, fetch=lambda url: data)

    def test_the_result_depends_only_on_the_content(self):
        archives = (make_zip([("dist/tool", BINARY), ("NOTES", NOTES), ("extra", b"x")]), make_zip([("NOTES", NOTES), ("dist/tool", BINARY)]),
                    make_tar([("NOTES", NOTES, tarfile.REGTYPE), ("dist/tool", BINARY, tarfile.REGTYPE)]))
        for data in archives:
            for files in (FILES, FILES[::-1]):
                self.assertEqual(self.make(data, files), EXPECTED)
        with zipfile.ZipFile(io.BytesIO(EXPECTED)) as archive:
            self.assertEqual([(i.filename, i.external_attr >> 16) for i in archive.infolist()], [("bin/tool", 0o100755), ("share/NOTES", 0o100644)])

    def test_a_single_binary(self):
        expected = assemble([("bin/tool", 0o755, BINARY)])
        self.assertEqual(self.make(BINARY, [{"sha256": sha(BINARY), "target": "bin/tool"}], sha(expected)), expected)

    def test_each_different_digest_is_refused(self):
        data, wrong = make_zip([("dist/tool", BINARY), ("NOTES", NOTES)]), "0" * 64
        for text, options in (("downloaded file", {"source": wrong}), ("bin/tool", {"files": [{**FILES[0], "sha256": wrong}, FILES[1]]}),
                              (f"layer ZIP: SHA-256 is {sha(EXPECTED)}", {"expected": wrong})):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, text):
                self.make(data, **options)

    def test_unsafe_archives_and_targets(self):
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE):
            with self.assertRaisesRegex(ValueError, "not a regular file"):
                self.make(make_tar([("dist/tool", b"", kind)]))
        with self.assertRaisesRegex(ValueError, "twice"):
            self.make(make_tar([("dist/tool", BINARY, tarfile.REGTYPE)] * 2))
        with self.assertRaisesRegex(ValueError, "not in the archive"):
            self.make(make_zip([("other", BINARY)]))
        with self.assertRaisesRegex(ValueError, "not a ZIP or TAR"):
            self.make(b"plain")
        for target in ("../x", "/x", "a/../b", "a//b", "a/", "", "a b"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.make(BINARY, [{"sha256": sha(BINARY), "target": target}])
        for second in ("bin/tool", "bin", "bin/tool/x"):
            with self.subTest(second=second), self.assertRaisesRegex(ValueError, "target repeated"):
                self.make(BINARY, [{"sha256": sha(BINARY), "target": "bin/tool"}, {"sha256": sha(BINARY), "target": second}])

    def test_only_public_https(self):
        for url in ("http://example.com/x", "file:///etc/passwd", "https://user:pass@example.com/x", "https:///x"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                check_url(url)
            with self.subTest(url=url), self.assertRaises(ValueError):
                download(url)


class PublishTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, "layer.zip")
        self.path.write_bytes(EXPECTED)
        self.stored, self.calls, self.conflicts = {}, [], 0

    def s3(self, *arguments):
        self.calls.append(arguments)
        key = arguments[arguments.index("--key") + 1]
        error = ""
        if self.conflicts:
            self.conflicts -= 1
            error = "(ConditionalRequestConflict) try again"
        elif key in self.stored:
            error = "An error occurred (PreconditionFailed)"
        else:
            self.stored[key] = Path(arguments[arguments.index("--body") + 1]).read_bytes()
        return subprocess.CompletedProcess(arguments, 1 if error else 0, "{}", error)

    def test_publishing_twice_is_a_success(self):
        first, second = (publish(self.path, "bucket", sha(EXPECTED), self.s3) for _ in range(2))
        self.assertEqual((first["created"], second["created"]), (True, False))
        self.assertEqual(self.stored, {f"layers/{sha(EXPECTED)}.zip": EXPECTED})
        for call in self.calls:
            self.assertEqual(call[0], "put-object")
            self.assertEqual(call[call.index("--if-none-match") + 1], "*")

    def test_a_different_digest_never_reaches_s3(self):
        with self.assertRaisesRegex(ValueError, "expected 0000"):
            publish(self.path, "bucket", "0" * 64, self.s3)
        self.assertFalse(self.calls)

    def test_a_conflict_is_repeated_and_a_denial_is_not(self):
        waits = []
        self.conflicts = 2
        self.assertTrue(publish(self.path, "bucket", sha(EXPECTED), self.s3, waits.append)["created"])
        self.assertEqual(waits, [1, 2])
        denied = lambda *a: subprocess.CompletedProcess(a, 1, "", "(AccessDenied)")
        with self.assertRaisesRegex(ValueError, "AccessDenied"):
            publish(self.path, "bucket", sha(EXPECTED), denied, waits.append)


if __name__ == "__main__":
    unittest.main()
