from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping


class Anonymizer:
    def __init__(self, logins_by_role: Mapping[str, Iterable[str]]) -> None:
        self._index = {role: _numbering(logins) for role, logins in logins_by_role.items()}

    def alias(self, role: str, login: str | None) -> str | None:
        if login is None:
            return None
        return f"{role}-{self._index[role][login.lower()]}"


def _numbering(logins: Iterable[str]) -> dict[str, int]:
    ordered = sorted({login.lower() for login in logins}, key=lambda login: hashlib.sha256(login.encode()).hexdigest())
    return {login: position + 1 for position, login in enumerate(ordered)}
