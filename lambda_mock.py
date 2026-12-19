"""Offline model of an existing role binding and versioned object readback."""
from dataclasses import dataclass
import hashlib


@dataclass(frozen=True)
class Binding:
    account: str
    region: str
    role: str
    bucket: str
    prefix: str


@dataclass(frozen=True)
class Receipt:
    binding: Binding
    key: str
    version: str
    checksum: str


class MockPublisher:
    def __init__(self, trusted):
        self.trusted = trusted
        self.objects = {}

    def publish(self, requested, identity, payload):
        if requested != self.trusted or identity != (self.trusted.account, self.trusted.role):
            raise ValueError("unexpected target or session")
        if not payload:
            raise ValueError("missing artifact")
        digest = hashlib.sha256(payload).hexdigest()
        key = f"{self.trusted.prefix}/{digest}.zip"
        version = "mock-v1"
        self.objects.setdefault((key, version), payload)
        receipt = Receipt(self.trusted, key, version, digest)
        self.verify(receipt, digest)
        return receipt

    def verify(self, receipt, expected_digest):
        data = self.objects.get((receipt.key, receipt.version))
        if (receipt.binding != self.trusted or not data
                or receipt.key != f"{self.trusted.prefix}/{expected_digest}.zip"
                or receipt.checksum != expected_digest
                or hashlib.sha256(data).hexdigest() != expected_digest):
            raise ValueError("object readback failed")
