"""Who may do what. Nobody by default."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Access:
    operators: frozenset[int]  # may list machines and start / shut down / reboot single ones
    admins: frozenset[int]     # also mass actions, node reboot and the weekly updates

    def can_use(self, user_id: int | None) -> bool:
        return user_id is not None and (user_id in self.operators or user_id in self.admins)

    def is_admin(self, user_id: int | None) -> bool:
        return user_id is not None and user_id in self.admins
