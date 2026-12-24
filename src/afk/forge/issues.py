"""Copies tickets to GitHub issues, one way. The board stays the source.

Each issue ends with a mark that names its ticket and what was written. It tells afk's own writing
from a change by a person, also when afk died between the write and its note about it.
"""

import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from afk.board.store import Board, Mirror
from afk.forge.app import Call
from afk.forge.github import GithubError, Issue, read_issues
from afk.forge.sync import MirrorPlan, catch_up, face_hash, mark, plan_mirror, seen

MOST = 40  # writes at once; GitHub slows down whoever writes more than 80 in a minute
EVERY = 300.0  # seconds


def asks_as(call: Call) -> Callable[[str, Mapping[str, str]], dict[str, Any]]:
    """Reads with the app's sign-in instead of the owner's."""

    def ask(query: str, variables: Mapping[str, str]) -> dict[str, Any]:
        if re.search(r"\bmutation\b", query):
            raise GithubError("a question does not write")
        got = call("POST", "/graphql", {"query": query, "variables": dict(variables)})
        if got.get("errors") or not isinstance(got.get("data"), dict):
            raise GithubError(f"GitHub did not answer the question: {got.get('errors')}")
        return dict(got["data"])

    return ask


def send(plan: MirrorPlan, call: Call, repo: str, key: str) -> Iterator[Mirror]:
    """Writes one after the other. Whoever takes a result notes it before asking for the next."""
    for s in [s for s in plan.send if not s.private][:MOST]:
        path = f"/repos/{repo}/issues"
        body = {"title": s.shown.title, "body": f"{s.shown.body}\n\n{mark(key, s.ticket, s.shown)}"}
        if s.issue is None:
            got = call("POST", path, body | {"labels": sorted(s.shown.labels)})
        else:
            now = _issue(call("GET", f"{path}/{s.issue}", None))
            if seen(now) != s.seen:
                continue  # somebody has changed it a moment ago; the next plan says so
            fields: dict[str, object] = dict(body)
            if "labels" in s.parts:
                fields["labels"] = sorted((now.labels - s.managed) | s.shown.labels)
            if "state" in s.parts:
                fields |= {"state": "open" if s.shown.open else "closed", "state_reason": s.reason}
            got = call("PATCH", f"{path}/{s.issue}", fields)
        made = _issue(got)
        yield Mirror(s.ticket, made.number, face_hash(s.shown), seen(made))


def _issue(data: Mapping[str, Any]) -> Issue:
    return Issue(
        data["number"],
        data["title"],
        (data["body"] or "").replace("\r\n", "\n"),
        open=data["state"] == "open",
        labels=frozenset(x["name"] for x in data["labels"]),
    )


def copy_now(board: Board, call: Call, repo: str, key: str) -> MirrorPlan:
    plan = plan_mirror(board, read_issues(repo, asks_as(call)), key)
    for mirror in plan.known:
        board.agree(mirror)
    for mirror in send(plan, call, repo, key):
        board.agree(mirror)
    return plan


@dataclass
class Copies:
    """The same beside the loop. GitHub is asked in a thread, the board is written in this one."""

    board: Board
    call: Call
    repo: str
    key: str
    say: Callable[[str], None] = print
    clock: Callable[[], float] = time.monotonic
    copy: bool = True  # False: only looks what others did with the issues
    _next: float = 0
    _reading: Future[Sequence[Issue]] | None = None
    _sending: Future[None] | None = None
    _sent: list[Mirror] = field(default_factory=list)
    _pool: ThreadPoolExecutor = field(default_factory=lambda: ThreadPoolExecutor(1))

    def __call__(self) -> None:
        """Looks how far it is. Called again and again, and never waits."""
        while self._sent:
            self.board.agree(self._sent.pop(0))
        if self._sending:
            if self._sending.done():
                done, self._sending = self._sending, None
                while self._sent:  # what came in since the look above
                    self.board.agree(self._sent.pop(0))
                self._complain(done)
        elif self._reading:
            if self._reading.done():
                read, self._reading = self._reading, None
                if not self._complain(read):
                    for number, what in catch_up(self.board, read.result()).items():
                        self.say(f"{self.key}-{number}: {what}")
                    if self.copy:
                        self._send(read.result())
        elif self.clock() >= self._next:
            self._next = self.clock() + EVERY
            self._reading = self._pool.submit(read_issues, self.repo, asks_as(self.call))

    def _send(self, issues: Sequence[Issue]) -> None:
        plan = plan_mirror(self.board, issues, self.key)
        for mirror in plan.known:
            self.board.agree(mirror)
        if any(not s.private for s in plan.send):
            self._sending = self._pool.submit(self._write, plan)

    def _write(self, plan: MirrorPlan) -> None:
        for mirror in send(plan, self.call, self.repo, self.key):
            self._sent.append(mirror)

    def _complain(self, future: Future[Any]) -> bool:
        error = future.exception()
        if error:
            self.say(f"the issues on GitHub are not looked at now: {error}")
        return bool(error)
