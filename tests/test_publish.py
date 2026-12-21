from dataclasses import replace
import unittest

from lambda_mock import Binding, MockPublisher


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.target = Binding("222222222222", "us-east-1", "publish", "example", "42/prod")
        self.publisher = MockPublisher(self.target)
        self.identity = (self.target.account, self.target.role)

    def test_target(self):
        for field in vars(self.target):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.publisher.publish(replace(self.target, **{field: "other"}), self.identity, b"x")
        for identity in [("111111111111", "publish"), (self.target.account, "apply")]:
            with self.assertRaises(ValueError):
                self.publisher.publish(self.target, identity, b"x")
        self.assertFalse(self.publisher.objects)

    def test_readback(self):
        publish = self.publisher.publish
        receipt = publish(self.target, self.identity, b"zip")
        self.assertEqual(receipt, publish(self.target, self.identity, b"zip"))
        self.assertEqual(len(self.publisher.objects), 1)
        for field in ("key", "version", "checksum"):
            with self.assertRaises(ValueError):
                self.publisher.verify(replace(receipt, **{field: "other"}), receipt.checksum)
        self.publisher.objects[receipt.key, receipt.version] = b"corrupted"
        with self.assertRaises(ValueError):
            publish(self.target, self.identity, b"zip")



    def test_promotion(self):
        from lambda_mock import MockLambda
        service = MockLambda(self.publisher, "hello", "deploy")
        deploy = (self.target.account, "deploy")
        first, second = [self.publisher.publish(self.target, self.identity, b) for b in (b"one", b"two")]
        with self.assertRaises(ValueError):
            service.approve("bad", first, 20, rollback=True)
        service.approve("a", first, 20)
        service.approve("stale", second, 20)
        for identity, receipt, now in [(self.identity, first, 1), (deploy, second, 1), (deploy, first, 20)]:
            with self.assertRaises(ValueError):
                service.promote("a", identity, receipt, now)
        self.assertIsNone(service.alias)
        self.assertEqual(service.promote("a", deploy, first, 1), 1)
        for op, artifact in [("a", first), ("stale", second)]:
            with self.assertRaises(ValueError):
                service.promote(op, deploy, artifact, 2)
        service.approve("b", second, 20)
        service.promote("b", deploy, second, 2)
        service.approve("back", first, 20, rollback=True)
        with self.assertRaises(ValueError):
            service.promote("back", deploy, first, 3)
        self.assertEqual(service.promote("back", deploy, first, 3, rollback=True), 1)
        self.assertEqual(len(service.versions), 2)
        with self.assertRaises(ValueError):
            service.approve("back", second, 20, rollback=True)
        service.alias = 2
        with self.assertRaises(ValueError):
            service.readback(1, first)

    def test_alias_drift_and_uncertain_result(self):
        from unittest.mock import patch
        from lambda_mock import MockLambda
        service = MockLambda(self.publisher, "hello", "deploy")
        receipt = self.publisher.publish(self.target, self.identity, b"one")
        service.approve("a", receipt, 20)
        service.alias = 7
        with self.assertRaises(ValueError):
            service.promote("a", service.identity, receipt, 1)
        service.alias = None
        with patch.object(service, "readback", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                service.promote("a", service.identity, receipt, 2)
        with self.assertRaises(ValueError):
            service.promote("a", service.identity, receipt, 3)
        self.assertEqual(service.generation, 1)
