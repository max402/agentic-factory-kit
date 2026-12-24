"""What cannot be undone. Only this waits for the owner; everything else afk decides itself.

Everything that afk does outside its own folders is one of these acts. An act that is not listed
here counts as one that cannot be undone.
"""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum
from fnmatch import fnmatchcase


class Act(StrEnum):
    # Can be undone.
    PUSH_BRANCH = "push_branch"
    OPEN_PR = "open_pr"
    COMMENT = "comment"  # in the project's own repository
    MERGE = "merge"
    DELETE_MERGED_BRANCH = "delete_merged_branch"
    # Cannot.
    DELETE_DATA = "delete_data"
    MIGRATE_DATA = "migrate_data"
    PUBLISH = "publish"
    RELEASE = "release"
    REWRITE_HISTORY = "rewrite_history"
    MESSAGE_OUTSIDE = "message_outside"
    SPEND = "spend"
    CHANGE_ACCESS = "change_access"
    LOOSEN_GUARDS = "loosen_guards"


HARMLESS = frozenset(
    {Act.PUSH_BRANCH, Act.OPEN_PR, Act.COMMENT, Act.MERGE, Act.DELETE_MERGED_BRANCH}
)


class Undo(StrEnum):
    """What an agent says about the ticket it works on."""

    YES = "yes"
    NO = "no"
    UNSURE = "unsure"


@dataclass(frozen=True)
class Place:
    """Where an act happens."""

    public: bool = True  # until somebody has looked
    public_ok: bool = False  # the owner allowed work in this public repository
    deploys: bool = False  # a merge into the base branch deploys by itself


def why_not(act: str, place: Place) -> str:
    """Why the act has to wait for the owner, or nothing."""
    if act not in HARMLESS:
        return f"{act} cannot be undone" if act in set(Act) else f"{act} is not a known act"
    if place.public and not place.public_ok:
        return "the repository is public, and what is there once can be copied"
    if act == Act.MERGE and place.deploys:
        return "a merge into this branch deploys by itself"
    return ""


# A database change that loses data.
_LOSES = re.compile(
    r"\b(drop\s+(table|column|database|schema|index|constraint|type|view)|truncate|delete\s+from"
    r"|alter\s+(column\s+\S+\s+)?(set\s+data\s+)?type|rename\s+(column|table|to)"
    r"|update\s+\S+\s+set|(drop|remove|delete|rename|alter|change)_?(table|column|field|model))",
    re.IGNORECASE,
)
_MIGRATIONS = ("*migration*", "*migrate*", "*.sql", "*schema*", "*/alembic/*", "*.xcdatamodel*")
_GUARDED = {
    "releases or deploys": (
        "*release*", "*deploy*", "*fastlane*", "*publish*", "*.tf", "*helm*", "*k8s*", "*Procfile",
        "*vercel.json", "*netlify.toml", "*wrangler.*", "*firebase.json",
    ),
    "changes access or guards": (
        ".github/*", "*.gitlab-ci*", "*CODEOWNERS", ".afk/*",
        "*.entitlements", "*firestore.rules", "*storage.rules", "*iam*.json", "*.env*",
    ),
}  # fmt: skip


def why_not_merge(
    changed: Mapping[str, str], answers: Collection[Undo], more: Collection[str] = ()
) -> str:
    """Why this merge has to wait for the owner, or nothing.

    `changed`: the added and removed lines of each file. `answers`: what everybody said who worked
    on the ticket. `more`: the project's own path patterns.
    """
    for path, lines in sorted(changed.items()):
        for what, patterns in _GUARDED.items():
            if _fits(path, patterns):
                return f"{path} {what}"
        if _fits(path, more):
            return f"{path} is on the project's list"
        if _fits(path, _MIGRATIONS) and (hit := _LOSES.search(lines)):
            return f"{path} may lose data: {' '.join(hit[0].split())}"
    doubts = [a for a in answers if a is not Undo.YES]
    if doubts:
        return (
            "an agent says that it cannot be undone" if Undo.NO in doubts else "an agent is unsure"
        )
    return ""


def _fits(path: str, patterns: Collection[str]) -> bool:
    return any(fnmatchcase(path.lower(), p.lower()) for p in patterns)
