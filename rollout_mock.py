"""Single-writer OCI rollout rehearsal. No registry, host or cloud client."""
from dataclasses import dataclass

from image_mock import verify_image


@dataclass(frozen=True)
class Target:
    account: str
    region: str
    environment: str
    repository: str
    arch: str
    role: str
    service: str
    resources: tuple[str, ...]

    def __post_init__(self):
        # ECS cluster/service/container or one EC2 deployment group.
        if (self.environment not in ("sandbox", "prod") or not self.role
                or len(self.resources) != {"ecs": 3, "ec2": 1}.get(self.service)
                or not all(self.resources)):
            raise ValueError("unbound rollout target")


@dataclass(frozen=True)
class Decision:
    operation: str
    target: Target
    generation: int
    current: str | None
    desired: str
    expires: int
    rollback: bool = False


class MockRollout:
    def __init__(self, target):
        self.target = target
        self.generation = 0
        self.current = None
        self.previous = None
        self.pending = None
        self.decisions = {}

    def approve(self, decision):
        if (not decision.operation or decision.operation in self.decisions or decision.target != self.target
                or type(decision.expires) is not int or type(decision.rollback) is not bool):
            raise ValueError("invalid or repeated decision")
        self.decisions[decision.operation] = decision

    def stage(self, operation, identity, now, **image):
        decision = self.decisions.get(operation)
        t = self.target
        if (not decision or self.pending or type(now) is not int or identity != (t.account, t.role)
                or decision.target != t or decision.generation != self.generation
                or decision.current != self.current or now >= decision.expires
                or decision.desired == self.current
                or decision.rollback != (self.previous is not None and decision.desired == self.previous)):
            raise ValueError("stale, ambiguous or unauthorized rollout")
        ref = verify_image(account=t.account, region=t.region, repository=t.repository, arch=t.arch,
                           approved=decision.desired, **image)
        self.decisions[operation] = None
        self.pending = (operation, ref)
        return ref

    def reconcile(self, operation, target, observed, healthy):
        # An ambiguous readback keeps the operation pending and blocks new writes.
        if (not self.pending or self.pending[0] != operation or target != self.target
                or healthy is not True or observed not in (self.pending[1], self.current) or not observed):
            raise ValueError("unconfirmed rollout")
        changed = observed != self.current
        if changed:
            self.previous, self.current = self.current, observed
        self.generation += 1
        self.pending = None
        return changed
