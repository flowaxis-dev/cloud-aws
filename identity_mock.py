"""Synthetic claims only. No token decoding, signing, exchange or AWS client."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Caller:
    repository_id: str
    ref: str
    environment: str
    workflow: str
    revision: str
    run_attempt: str


@dataclass(frozen=True)
class Claims:
    caller: Caller
    account: str
    region: str
    role: str
    operation: str
    nonce: str
    issued: int
    expires: int
    issuer: str = "https://token.actions.githubusercontent.com"
    audience: str = "sts.amazonaws.com"


class MockOIDC:
    def __init__(self, account, region, roles):
        if (set(roles) != {"publish", "plan", "apply", "deploy"}
                or len(set(roles.values())) != 4 or not all(roles.values())):
            raise ValueError("four distinct roles required")
        self.account = account
        self.region = region
        self.roles = dict(roles)
        self.seen = set()

    def assume(self, claims, expected, operation, now):
        if (not all(vars(expected).values()) or expected.environment not in ("hom", "prod")
                or operation not in self.roles or not claims.nonce or claims.nonce in self.seen
                or not claims.issued <= now < claims.expires):
            raise ValueError("invalid, expired or replayed session")
        trusted = Claims(expected, self.account, self.region, self.roles[operation], operation,
                         claims.nonce, claims.issued, claims.expires)
        if claims != trusted:
            raise ValueError("unexpected caller or role")
        self.seen.add(claims.nonce)
        return claims.account, claims.role
