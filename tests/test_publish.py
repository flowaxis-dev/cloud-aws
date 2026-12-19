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
