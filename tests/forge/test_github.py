import json
import subprocess
from collections.abc import Mapping
from typing import Any

import pytest

from afk.forge.github import Comment, GithubError, Issue, ask_gh, read_issues


def nodes(*found: object, more: bool = False) -> dict[str, Any]:
    return {"pageInfo": {"hasNextPage": more, "endCursor": "next"}, "nodes": list(found)}


def an_open(number: int, **changes: object) -> dict[str, Any]:
    return {
        "number": number,
        "title": f"Issue {number}",
        "body": "one\r\ntwo",
        "parent": None,
        "blockedBy": nodes(),
        "labels": nodes(),
        "comments": nodes(),
        "closedByPullRequestsReferences": nodes(),
    } | changes


def a_closed(number: int) -> dict[str, Any]:
    return {
        "number": number,
        "title": f"Issue {number}",
        "stateReason": "COMPLETED",
        "closedAt": "2026-01-02T00:00:00Z",
        "closedByPullRequestsReferences": nodes({"number": 9, "state": "MERGED"}),
    }


class Github:
    def __init__(self, open_pages: list[dict[str, Any]], closed: dict[str, Any]) -> None:
        self.open_pages, self.closed = open_pages, closed

    def __call__(self, query: str, variables: Mapping[str, str]) -> dict[str, Any]:
        assert (variables["owner"], variables["name"]) == ("someone", "shop")
        if "states: CLOSED" in query:
            page = self.closed
        else:
            page = self.open_pages[1 if variables.get("cursor") == "next" else 0]
        return {"repository": {"issues": page}}


def test_all_pages_are_read() -> None:
    full = an_open(
        2,
        parent={"number": 1},
        blockedBy=nodes({"number": 3}),
        labels=nodes({"name": "epic"}),
        comments=nodes(
            {"author": {"login": "a"}, "authorAssociation": "OWNER", "createdAt": "t", "body": "x"},
            {"author": None, "authorAssociation": "NONE", "createdAt": "t", "body": "y"},
        ),
    )
    github = Github([nodes(an_open(1), more=True), nodes(full)], nodes(a_closed(3)))
    one, two, three = read_issues("someone/shop", github)
    assert one == Issue(1, "Issue 1", "one\ntwo")
    assert (two.parent, [*two.blocked_by], [*two.labels]) == (1, [3], ["epic"])
    assert two.comments == (Comment("a", True, "t", "x"), Comment("ghost", False, "t", "y"))
    assert (three.open, three.reason, three.pulls) == (False, "COMPLETED", ((9, "MERGED"),))


def test_half_a_list_is_an_error() -> None:
    github = Github([nodes(an_open(1, labels=nodes({"name": "a"}, more=True)))], nodes())
    with pytest.raises(GithubError, match="more than 100 labels"):
        read_issues("someone/shop", github)


def test_an_unknown_repository_is_an_error() -> None:
    with pytest.raises(GithubError, match="not found"):
        read_issues("someone/shop", lambda _q, _v: {"repository": None})


def test_a_query_that_writes_is_refused() -> None:
    with pytest.raises(GithubError, match="only reads"):
        ask_gh("mutation { closeIssue }", {})


def test_answers_and_failures_of_gh(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    answer = subprocess.CompletedProcess([], 0, json.dumps({"data": {"a": 1}}), "")

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return answer

    monkeypatch.setattr(subprocess, "run", run)
    assert ask_gh("query", {"name": "1"}) == {"a": 1}
    assert calls[0][-2:] == ["--raw-field", "name=1"]
    answer = subprocess.CompletedProcess([], 1, "", "not signed in")
    with pytest.raises(GithubError, match="not signed in"):
        ask_gh("query", {})

    def missing(*_: object, **__: object) -> None:
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(GithubError, match="not installed"):
        ask_gh("query", {})
