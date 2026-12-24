"""Reading issues from GitHub, through the `gh` program and its login. Nothing here writes."""

import json
import re
import subprocess
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# A query and its variables -> the `data` of the answer.
type Ask = Callable[[str, Mapping[str, str]], dict[str, Any]]

TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
_PAGE = "pageInfo { hasNextPage endCursor }"
_OPEN = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    issues(first: 50, after: $cursor, states: OPEN, orderBy: {field: CREATED_AT, direction: ASC}) {
      PAGE
      nodes {
        number title body viewerDidAuthor
        parent { number }
        blockedBy(first: 100) { PAGE nodes { number } }
        labels(first: 100) { PAGE nodes { name } }
        comments(first: 100) {
          PAGE nodes { author { login } authorAssociation createdAt body }
        }
        closedByPullRequestsReferences(first: 100, includeClosedPrs: true) {
          PAGE nodes { number state }
        }
      }
    }
  }
}
""".replace("PAGE", _PAGE)
_CLOSED = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    issues(
      first: 100, after: $cursor, states: CLOSED, orderBy: {field: CREATED_AT, direction: ASC}
    ) {
      PAGE
      nodes {
        number title stateReason closedAt
        closedByPullRequestsReferences(first: 100) { PAGE nodes { number state } }
      }
    }
  }
}
""".replace("PAGE", _PAGE)


class GithubError(RuntimeError):
    pass


@dataclass(frozen=True)
class Comment:
    author: str
    trusted: bool  # written by a person who may write to the repository
    at: str
    text: str


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    body: str = ""
    open: bool = True
    reason: str = ""  # why it was closed
    closed_at: str = ""
    labels: frozenset[str] = frozenset()
    parent: int | None = None
    blocked_by: frozenset[int] = frozenset()
    comments: tuple[Comment, ...] = ()
    pulls: tuple[tuple[int, str], ...] = ()  # number and OPEN, MERGED or CLOSED
    mine: bool = False  # written by whoever reads it


def ask_gh(query: str, variables: Mapping[str, str]) -> dict[str, Any]:
    if re.search(r"\bmutation\b", query):
        raise GithubError("this part of afk only reads")
    command = ["gh", "api", "graphql", "--raw-field", f"query={query}"]
    for name, value in variables.items():
        command += ["--raw-field", f"{name}={value}"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
    except FileNotFoundError:
        raise GithubError("the GitHub program `gh` is not installed") from None
    except subprocess.TimeoutExpired:
        raise GithubError("GitHub did not answer within two minutes") from None
    if done.returncode:
        raise GithubError(done.stderr.strip() or "gh failed without a message")
    data = json.loads(done.stdout)["data"]
    if not isinstance(data, dict):
        raise GithubError("GitHub sent no data")
    return data


def read_issues(repo: str, ask: Ask = ask_gh) -> list[Issue]:
    """All issues by number. Closed ones come without their text."""
    found = [_open(node) for node in _nodes(repo, _OPEN, ask)]
    found += [_closed(node) for node in _nodes(repo, _CLOSED, ask)]
    # One that was closed between the two questions is in both: the later answer counts.
    return [issue for _, issue in sorted({i.number: i for i in found}.items())]


def _nodes(repo: str, query: str, ask: Ask) -> Iterator[dict[str, Any]]:
    owner, _, name = repo.partition("/")
    variables = {"owner": owner, "name": name}
    while True:
        repository = ask(query, variables)["repository"]
        if repository is None:
            raise GithubError(f"{repo} was not found, or this login may not see it")
        page = repository["issues"]
        yield from page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return
        variables["cursor"] = page["pageInfo"]["endCursor"]


def _all(node: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """An inner list. Half of one would look like a deliberate change, so that is an error."""
    if node[name]["pageInfo"]["hasNextPage"]:
        raise GithubError(f"issue {node['number']} has more than 100 {name}")
    return list(node[name]["nodes"])


def _pulls(node: dict[str, Any]) -> tuple[tuple[int, str], ...]:
    pulls = _all(node, "closedByPullRequestsReferences")
    return tuple(sorted((p["number"], p["state"]) for p in pulls))


def _open(node: dict[str, Any]) -> Issue:
    return Issue(
        node["number"],
        node["title"],
        (node["body"] or "").replace("\r\n", "\n"),
        labels=frozenset(x["name"] for x in _all(node, "labels")),
        parent=node["parent"] and node["parent"]["number"],
        blocked_by=frozenset(x["number"] for x in _all(node, "blockedBy")),
        comments=tuple(
            Comment(
                (c["author"] or {}).get("login", "ghost"),
                c["authorAssociation"] in TRUSTED,
                c["createdAt"],
                c["body"],
            )
            for c in _all(node, "comments")
        ),
        pulls=_pulls(node),
        mine=bool(node.get("viewerDidAuthor")),
    )


def _closed(node: dict[str, Any]) -> Issue:
    return Issue(
        node["number"],
        node["title"],
        open=False,
        reason=node["stateReason"] or "",
        closed_at=node["closedAt"],
        pulls=_pulls(node),
    )


def repo_of(folder: Path) -> str:
    """`owner/name` from the checkout's remote, empty when it is not on GitHub."""
    done = subprocess.run(
        ["git", "-C", str(folder), "config", "--get", "remote.origin.url"],  # noqa: S607
        check=False,
        capture_output=True,
        text=True,
    )
    found = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(\.git)?$", done.stdout.strip())
    return found[1] if found else ""
