"""Two-step confirmation of dangerous actions.

A button press only *asks*; the action is stored under a random one-time token and runs when the
same user presses "Confirm" within the time limit. The token, not the action, goes into the
callback data, so a forged or replayed button does nothing.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class Pending:
    kind: str                 # key of ACTIONS in service.py
    server_id: Optional[str]  # the server that was selected when the question was asked
    vmid: Optional[int]
    description: str          # shown in the question


class ConfirmStore:
    def __init__(self, ttl_seconds: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = ttl_seconds
        self._clock = clock
        self._items: dict[str, tuple[float, int, Pending]] = {}

    def create(self, user_id: int, pending: Pending) -> str:
        self._purge()
        token = secrets.token_urlsafe(6)
        self._items[token] = (self._clock() + self._ttl, user_id, pending)
        return token

    def take(self, token: str, user_id: int) -> Optional[Pending]:
        """The action for a token, once. None if it is unknown, used, expired, or someone else's."""
        self._purge()
        item = self._items.get(token)
        if item is None or item[1] != user_id:
            return None
        del self._items[token]
        return item[2]

    def discard(self, token: str, user_id: int) -> None:
        item = self._items.get(token)
        if item and item[1] == user_id:
            del self._items[token]

    def _purge(self) -> None:
        now = self._clock()
        for token in [t for t, (expires, _, _) in self._items.items() if expires <= now]:
            del self._items[token]
