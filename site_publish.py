"""Publish the ZIP of a static site to S3 by digest and print its receipt.

The same steps and receipt as lambda_publish.py, with other rules for the content.
"""
import re
import sys
import zipfile

import lambda_publish

SEGMENT = r"[A-Za-z0-9_~@-][A-Za-z0-9._~@-]*"
# The same rule as in runtime-node, which builds the ZIP, and in iac-opentofu, which puts the files in the bucket.
NAME = re.compile(rf"(?:\.well-known/)?{SEGMENT}(?:/{SEGMENT})*")
MAX_FILES, MAX_BYTES = 5000, 250 * 1024 ** 2


def check_site(path):
    """Accept only regular files with plain names, one of them HTML."""
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        names = [item.filename for item in entries]
        if not 0 < len(names) <= MAX_FILES or sum(item.file_size for item in entries) > MAX_BYTES:
            raise ValueError("the site is empty or too large")
        if len(set(names)) != len(names) or not all(NAME.fullmatch(name) for name in names):
            raise ValueError("the ZIP has a repeated or invalid file name")
        if any((item.external_attr >> 16) & 0o170000 != 0o100000 for item in entries):
            raise ValueError("the ZIP must contain only regular files")
        if not any(name.endswith(".html") for name in names):
            raise ValueError("the ZIP has no HTML file")
        if archive.testzip():
            raise ValueError("the ZIP is damaged")


if __name__ == "__main__":
    try:
        lambda_publish.main(check=check_site, description=__doc__)
    except Exception as error:
        sys.exit(f"publication failed: {error}")
