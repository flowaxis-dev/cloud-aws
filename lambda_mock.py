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


@dataclass(frozen=True)
class Promotion:
    function: str
    generation: int
    alias: int | None
    receipt: Receipt
    rollback: bool
    expires: int


class MockLambda:
    """Single writer, immutable versions and a compare-and-swap alias."""
    def __init__(self, publisher, function, deploy_role):
        self.publisher = publisher
        self.function = function
        self.identity = (publisher.trusted.account, deploy_role)
        self.versions = {}
        self.alias = None
        self.previous = None
        self.generation = 0
        self.pending = {}
        self.used = set()

    def approve(self, operation_id, receipt, expires, *, rollback=False):
        if not operation_id or operation_id in self.pending or operation_id in self.used:
            raise ValueError("replayed promotion")
        self.publisher.verify(receipt, receipt.checksum)
        if rollback and self.versions.get(self.previous) != receipt:
            raise ValueError("rollback requires the previous verified version")
        self.pending[operation_id] = Promotion(self.function, self.generation, self.alias, receipt, rollback, expires)

    def promote(self, operation_id, identity, receipt, now, *, rollback=False):
        approval = self.pending.get(operation_id)
        if (identity != self.identity or not approval or now >= approval.expires
                or approval != Promotion(self.function, self.generation, self.alias, receipt, rollback, approval.expires)):
            raise ValueError("stale or unauthorized promotion")
        self.publisher.verify(receipt, receipt.checksum)
        self.used.add(operation_id)
        del self.pending[operation_id]
        if rollback:
            version = self.previous
            if self.versions.get(version) != receipt:
                raise ValueError("rollback target drift")
        else:
            version = len(self.versions) + 1
            self.versions[version] = receipt
        self.previous, self.alias = self.alias, version
        self.generation += 1
        self.readback(version, receipt)
        return version

    def readback(self, version, receipt):
        if self.alias != version or self.versions.get(version) != receipt:
            raise ValueError("unexpected Lambda version or alias")
        self.publisher.verify(receipt, receipt.checksum)
