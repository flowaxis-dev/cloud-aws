import json
import unittest

from image_mock import digest, verify_image


class ImageTests(unittest.TestCase):
    def setUp(self):
        config = b'{"os":"linux","architecture":"arm64"}'
        layer = b"synthetic compressed bytes"
        def descriptor(media, payload):
            return dict(mediaType="application/vnd.oci.image." + media, digest=digest(payload), size=len(payload))

        manifest = json.dumps(dict(schemaVersion=2, mediaType="application/vnd.oci.image.manifest.v1+json",
                                   config=descriptor("config.v1+json", config),
                                   layers=[descriptor("layer.v1.tar+gzip", layer)])).encode()
        ref = "222222222222.dkr.ecr.us-east-1.amazonaws.com/example/api@" + digest(manifest)
        self.inputs = dict(account="222222222222", region="us-east-1", repository="example/api",
                           arch="arm64", config_id=digest(config)[7:], approved=ref, observed=ref,
                           manifest=manifest, blobs={digest(config): config, digest(layer): layer})

    def test_readback(self):
        self.assertEqual(verify_image(**self.inputs), self.inputs["approved"])

    def test_drift(self):
        for key, value in dict(account="111111111111", region="us-east-2", repository="other",
                               arch="amd64", config_id="0"*64, approved="latest", observed="changed",
                               manifest=self.inputs["manifest"] + b" ").items():
            with self.subTest(field=key), self.assertRaises(ValueError):
                verify_image(**{**self.inputs, key: value})

    def test_blobs(self):
        for key, data in self.inputs["blobs"].items():
            for wrong in (None, b"x" * len(data)):
                with self.assertRaises(ValueError):
                    verify_image(**{**self.inputs, "blobs": {**self.inputs["blobs"], key: wrong}})
