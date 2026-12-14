from __future__ import annotations

from collections.abc import Collection

BUILTIN_BOT_LOGINS = frozenset(
    {
        "dependabot",
        "dependabot-preview",
        "renovate",
        "renovate-bot",
        "github-actions",
        "snyk-bot",
        "greenkeeper",
        "mergify",
        "pre-commit-ci",
        "codecov",
        "imgbot",
        "allcontributors",
        "copilot",
        "copilot-swe-agent",
    }
)


def is_bot(login: str, account_type: str, excluded: Collection[str] = ()) -> bool:
    name = login.lower()
    base = name.removesuffix("[bot]")
    return account_type == "Bot" or name != base or base in BUILTIN_BOT_LOGINS or name in excluded
