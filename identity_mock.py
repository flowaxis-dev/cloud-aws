"""Synthetic claims only. No token decoding, signing, exchange or AWS client."""
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import sqlite3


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
    def __init__(self, account, region, roles, *, ledger=None):
        if (set(roles) != {"publish", "plan", "apply", "deploy"}
                or len(set(roles.values())) != 4 or not all(roles.values())):
            raise ValueError("four distinct roles required")
        self.account = account
        self.region = region
        self.roles = dict(roles)
        if ledger is not None and (not str(ledger) or str(ledger) == ":memory:"):
            raise ValueError("persistent ledger required")
        self.ledger = ledger
        self.seen = set()

    def assume(self, claims, expected, operation, now):
        if (not all(vars(expected).values()) or expected.environment not in ("sandbox", "prod")
                or operation not in self.roles or not claims.nonce or claims.nonce in self.seen
                or not claims.issued <= now < claims.expires):
            raise ValueError("invalid, expired or replayed session")
        trusted = Claims(expected, self.account, self.region, self.roles[operation], operation,
                         claims.nonce, claims.issued, claims.expires)
        if claims != trusted:
            raise ValueError("unexpected caller or role")
        if self.ledger is None:
            self.seen.add(claims.nonce)
        else:
            digest = sha256(claims.nonce.encode()).hexdigest()
            with closing(sqlite3.connect(self.ledger)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS sessions (digest TEXT PRIMARY KEY)")
                try:
                    db.execute("INSERT INTO sessions VALUES (?)", (digest,))
                except sqlite3.IntegrityError as exc:
                    raise ValueError("replayed session") from exc
        return claims.account, claims.role
