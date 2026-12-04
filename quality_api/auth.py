"""Demo identities. In production this is the company SSO (JWT); here a static token table.

Each user can only read the plants listed for them. The agent never gets its own wider access
when answering a user: it forwards that user's token, so this table is the single place
that decides what an answer may contain.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class User:
    name: str
    plants: tuple[str, ...]
    role: str


TOKENS = {
    "tok-alice": User("alice", ("A",), "process_engineer"),
    "tok-bob": User("bob", ("B",), "process_engineer"),
    "tok-carol": User("carol", ("A", "B"), "quality_manager"),
    # read-only service account used by the patrol job
    "tok-patrol": User("patrol-bot", ("A", "B"), "service"),
}


def user_for(authorization: str | None) -> User | None:
    if not authorization or not authorization.startswith("Bearer "):
        return None
    return TOKENS.get(authorization.removeprefix("Bearer ").strip())
