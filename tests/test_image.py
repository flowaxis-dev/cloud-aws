from dataclasses import replace
import json
import unittest

from image_mock import digest, verify_image
from rollout_mock import Decision, MockRollout, Target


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

    def test_rollout_and_recovery(self):
        for service, resources in [("ecs", ("cluster", "api", "web")), ("ec2", ("group",))]:
            with self.subTest(service=service):
                target = Target("222222222222", "us-east-1", "prod", "example/api", "arm64",
                                "mock-deploy", service, resources)
                flow = MockRollout(target)
                session = (target.account, target.role)
                image = {k: self.inputs[k] for k in ("observed", "config_id", "manifest", "blobs")}
                first = image["observed"]
                grant = Decision("one", target, 0, None, first, 20)
                flow.approve(grant)
                for identity, now in [(session, 20), ((target.account, "publish"), 10)]:
                    with self.assertRaises(ValueError):
                        flow.stage("one", identity, now, **image)
                flow.approve(replace(grant, operation="stale"))
                flow.stage("one", session, 10, **image)
                for binding, ref, healthy in [(target, first, False), (target, "wrong", True),
                                               (replace(target, environment="sandbox"), first, True)]:
                    with self.assertRaises(ValueError):
                        flow.reconcile("one", binding, ref, healthy)
                self.assertIsNone(flow.current)
                with self.assertRaises(ValueError):
                    flow.stage("one", session, 11, **image)
                with self.assertRaises(ValueError):
                    flow.stage("stale", session, 11, **image)
                self.assertTrue(flow.reconcile("one", target, first, True))
                with self.assertRaises(ValueError):
                    flow.stage("stale", session, 12, **image)
                with self.assertRaises(ValueError):
                    flow.approve(grant)

                changed = {**json.loads(image["manifest"]), "annotations": {"example": "second"}}
                raw = json.dumps(changed).encode()
                second = first.split("@")[0] + "@" + digest(raw)
                flow.approve(Decision("two", target, 1, first, second, 30))
                with self.assertRaises(ValueError):
                    flow.stage("two", session, 12, **image)
                flow.stage("two", session, 12, **{**image, "manifest": raw, "observed": second})
                self.assertTrue(flow.reconcile("two", target, second, True))
                flow.approve(Decision("denied", target, 2, second, first, 30))
                with self.assertRaises(ValueError):
                    flow.stage("denied", session, 13, **image)
                flow.approve(Decision("restore", target, 2, second, first, 30, rollback=True))
                flow.stage("restore", session, 14, **image)
                self.assertTrue(flow.reconcile("restore", target, first, True))
                self.assertEqual((flow.current, flow.generation), (first, 3))
                with self.assertRaises(ValueError):
                    flow.stage("restore", session, 15, **image)

    def test_invalid_targets(self):
        for service, resources in [("ecs", ("one",)), ("ec2", ()), ("other", ("group",))]:
            with self.assertRaises(ValueError):
                Target("222222222222", "us-east-1", "prod", "example/api", "arm64", "role", service, resources)
