"""Short-lived proposals for confirmation on a chat surface."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from secrets import token_urlsafe
from time import monotonic

MCP_TURN_HEADER = "x-mai-turn"
CONFIRM_COMMAND = "/confirm_ege"
CANCEL_COMMAND = "/cancel_ege"


@dataclass(frozen=True)
class EgeSnapshot:
    candidate_id: str
    full_name: str
    date_of_birth: date
    scores: tuple[tuple[str, int, int], ...]


@dataclass
class SearchTurn:
    snapshot: EgeSnapshot | None = None
    searches: int = 0


@dataclass(frozen=True)
class EgeProposal:
    snapshot: EgeSnapshot
    code: str
    expires_at: float
    actor: str

    @classmethod
    def create(cls, snapshot: EgeSnapshot, actor: str) -> "EgeProposal":
        return cls(snapshot, token_urlsafe(9), monotonic() + 300, actor)


_active_turns: dict[str, SearchTurn] = {}


@contextmanager
def track_searches(token: str):
    turn = SearchTurn()
    _active_turns[token] = turn
    try:
        yield turn
    finally:
        _active_turns.pop(token, None)


def observe_search(token: str | None, snapshot: EgeSnapshot | None) -> None:
    turn = _active_turns.get(token) if token else None
    if turn is not None:
        turn.searches += 1
        turn.snapshot = snapshot if turn.searches == 1 else None
