"""One pull request for each ticket: opened, judged by CI, reviewed and merged.

Every write looks first whether it has happened, so that a crash never makes it happen twice.
"""

import re
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from afk.domain.base import BaseCi
from afk.domain.history import Ci
from afk.domain.proofs import CiJob, WorkflowRun, after_merge_result
from afk.domain.review import Word
from afk.domain.tickets import Ticket
from afk.forge.app import Call, NotFoundError, RefusedError
from afk.forge.github import GithubError
from afk.forge.text import Face, face, private_parts

FINE = {"success", "neutral", "skipped"}
BROKEN = {"failure", "timed_out"}  # anything else is no fault of the change
STARTS_WITHIN = 600.0  # seconds in which GitHub has to start CI for a commit
TAIL = 6000
_STAMP = re.compile(r"^\S+Z ", re.MULTILINE)


@dataclass
class Pulls:
    repo: str
    base: str
    writer: Call  # opens and merges
    reviewer: Call  # another identity, because GitHub lets nobody approve an own change
    clock: Callable[[], float] = time.time
    _waits: dict[str, float] = field(default_factory=dict)  # commit -> since when without CI

    def is_public(self) -> bool:
        return not self.writer("GET", f"/repos/{self.repo}", None)["private"]

    # ------------------------------------------------------------------------ the request

    def publish(
        self, branch: str, name: str, ticket: Ticket, commit: str, issue: int | None = None
    ) -> int:
        """Its pull request, opened now if there is none."""
        if found := self._find(branch, commit):
            return int(found["number"])
        shown = _held_back(face(ticket, ()), name)
        text = f"{shown.body}\n\nCloses #{issue}" if issue else shown.body
        body = {"title": shown.title, "body": text, "head": branch, "base": self.base}
        try:
            return int(self.writer("POST", self._at("/pulls"), body)["number"])
        except RefusedError:
            if found := self._find(branch, commit):  # opened, but the answer did not arrive
                return int(found["number"])
            raise

    def _find(self, branch: str, commit: str = "") -> dict[str, Any] | None:
        """The open one, else the one that was merged with this commit."""
        owner = self.repo.partition("/")[0]
        query = f"?head={owner}:{branch}&base={self.base}&state=all&per_page=100"
        found = self.writer("GET", self._at(f"/pulls{query}"), None)
        usable = [
            p
            for p in found
            if p["state"] == "open" or (p["merged_at"] and p["head"]["sha"] == commit)
        ]
        return max(usable, key=lambda p: (p["state"] == "open", p["number"]), default=None)

    def withdraw(self, branch: str) -> int:
        """Closes the open pull request of a branch. 0: there is none. The branch stays."""
        found = self._find(branch)
        if not found or found["state"] != "open":
            return 0
        number = int(found["number"])
        self.writer("PATCH", self._at(f"/pulls/{number}"), {"state": "closed"})
        return number

    def tell(self, number: int, words: Sequence[Word]) -> None:
        """Posts the reviews that are not there yet."""
        if not words:
            return
        there = "\n".join(r["body"] or "" for r in self._pages(f"/pulls/{number}/reviews"))
        for word in words:
            mark = f"<!-- afk:{word.key} -->"
            if mark in there:
                continue
            text = _held_back(Face("", word.text, open=True, labels=frozenset()), "review").body
            body = {
                "commit_id": word.commit,
                "event": "APPROVE" if word.approved else "REQUEST_CHANGES",
                "body": f"{text}\n\n{mark}",
            }
            self.reviewer("POST", self._at(f"/pulls/{number}/reviews"), body)

    # --------------------------------------------------------------------------------- CI

    def ci(self, commit: str) -> tuple[Ci, str]:
        """The newest run of each workflow for the commit. Pending until all have ended."""
        path = f"/actions/runs?head_sha={commit}&per_page=100"
        runs = self.writer("GET", self._at(path), None)["workflow_runs"]
        newest: dict[tuple[int, str], dict[str, Any]] = {}
        for run in sorted(runs, key=lambda r: r["id"]):
            newest[run["workflow_id"], run["event"]] = run
        if not newest:
            return self._without_ci(commit)
        self._waits.pop(commit, None)
        ended = [r for r in newest.values() if r["status"] == "completed"]
        failed = [r for r in ended if r["conclusion"] in BROKEN]
        if failed:  # the others cannot make it better
            return Ci.FAILED, "\n".join(self._failure(r) for r in failed)[-2 * TAIL :]
        if len(ended) < len(newest):
            return Ci.PENDING, ""
        odd = [r for r in ended if r["conclusion"] not in FINE]
        if odd:
            for run in odd:
                with suppress(
                    GithubError
                ):  # some cannot be repeated; then they are looked at again
                    self.writer(
                        "POST", self._at(f"/actions/runs/{run['id']}/rerun-failed-jobs"), None
                    )
            return Ci.ENVIRONMENT, ", ".join(f"{r['name']}: {r['conclusion']}" for r in odd)
        return Ci.GREEN, "\n".join(f"{r['name']}: {r['conclusion']}" for r in ended)

    def base_ci(self) -> BaseCi:
        """The newest run of each workflow that a push to the base branch has started."""
        path = f"/actions/runs?branch={quote(self.base, safe='')}&event=push&per_page=100"
        newest: dict[int, dict[str, Any]] = {}
        for run in sorted(
            self.writer("GET", self._at(path), None)["workflow_runs"], key=lambda r: r["id"]
        ):
            newest[run["workflow_id"]] = run
        failed = [r for r in newest.values() if r["conclusion"] in BROKEN]
        if failed:  # one that is switched off or deleted says nothing any more
            found = self.writer("GET", self._at("/actions/workflows?per_page=100"), None)
            active = {w["id"] for w in found["workflows"] if w["state"] == "active"}
            failed = [r for r in failed if r["workflow_id"] in active]
        if failed:
            last = max(failed, key=lambda r: r["id"])
            text = "\n".join(self._failure(r) for r in failed)[-2 * TAIL :]
            return BaseCi(Ci.FAILED, str(last["head_sha"]), text)
        if any(r["status"] != "completed" for r in newest.values()):
            return BaseCi(Ci.PENDING)
        return BaseCi(Ci.GREEN if newest else Ci.NONE)

    def _without_ci(self, commit: str) -> tuple[Ci, str]:
        if not self.writer("GET", self._at("/actions/workflows"), None)["total_count"]:
            return Ci.NONE, "the repository has no CI"
        since = self._waits.setdefault(commit, self.clock())
        if self.clock() - since < STARTS_WITHIN:
            return Ci.PENDING, ""
        del self._waits[commit]
        return Ci.ENVIRONMENT, "GitHub has started no CI for this commit"

    def _failure(self, run: dict[str, Any]) -> str:
        jobs = self.writer("GET", self._at(f"/actions/runs/{run['id']}/jobs?per_page=100"), None)
        lines = []
        for job in jobs["jobs"]:
            if job["conclusion"] in BROKEN:
                try:
                    log = str(self.writer("GET", self._at(f"/actions/jobs/{job['id']}/logs"), None))
                except NotFoundError:
                    log = "[its log is gone]"
                lines += [f"{run['name']} / {job['name']} failed:", _STAMP.sub("", log)[-TAIL:]]
        return "\n".join(lines) or f"{run['name']} failed"

    # ------------------------------------------------------------------------------ merge

    def merge(self, number: int, commit: str, title: str) -> str:
        """Merges exactly this commit. Empty: GitHub refuses, because something has moved."""
        pull = self.writer("GET", self._at(f"/pulls/{number}"), None)
        if pull["merged"]:  # by somebody else perhaps, without the newest commit
            return str(pull["merge_commit_sha"]) if pull["head"]["sha"] == commit else ""
        body = {"sha": commit, "merge_method": "merge", "commit_title": f"{title} (#{number})"}
        try:
            return str(self.writer("PUT", self._at(f"/pulls/{number}/merge"), body)["sha"])
        except RefusedError:
            pull = self.writer("GET", self._at(f"/pulls/{number}"), None)
            if pull["merged"] and pull["head"]["sha"] == commit:
                return str(pull["merge_commit_sha"])
            if pull["head"]["sha"] != commit or pull.get("mergeable_state") in {"behind", "dirty"}:
                return ""
            raise

    def proven(self, check: str, commit: str) -> tuple[bool | None, str]:
        """Whether the runs on the merge commit prove it. None: they do not speak of it."""
        path = f"/actions/runs?head_sha={commit}&per_page=100"
        found = self.writer("GET", self._at(path), None)["workflow_runs"]
        runs = [
            WorkflowRun(
                r["name"], r["event"], r["conclusion"] or r["status"], r.get("html_url", "")
            )
            for r in found
        ]
        jobs = [
            CiJob(j["name"], j["conclusion"] or "")
            for r in found
            for j in self.writer(
                "GET", self._at(f"/actions/runs/{r['id']}/jobs?per_page=100"), None
            )["jobs"]
        ]
        named = {j.name.strip().lower() for j in jobs}
        if not check.startswith("run ") and check.strip().lower() not in named:
            return None, f"no CI job is called {check}"
        return after_merge_result(check, jobs, runs)

    def _at(self, path: str) -> str:
        return f"/repos/{self.repo}{path}"

    def _pages(self, path: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page in range(1, 100):
            got = self.writer("GET", self._at(f"{path}?per_page=100&page={page}"), None)
            out += got
            if len(got) < 100:
                break
        return out


def _held_back(shown: Face, name: str) -> Face:
    """Nothing private gets into a public text."""
    if not (why := private_parts(shown)):
        return shown
    text = f"The text is held back, because it has {' and '.join(why)}."
    return Face(name, text, shown.open, shown.labels)
