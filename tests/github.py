"""A made-up GitHub: the repository is a folder, everything else is in memory."""

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from afk.forge.app import GithubAwayError, NotFoundError, RefusedError

ROOT = "/repos/someone/shop"


@dataclass
class FakeGithub:
    origin: Path  # a bare repository
    private: bool = True
    workflows: int = 1
    # What CI says about a commit, one after the other; the last one stays.
    results: list[str] = field(default_factory=lambda: ["success"])
    slow: int = 1  # how often CI is still running when somebody asks
    pulls: list[dict[str, Any]] = field(default_factory=list)
    reviews: list[dict[str, Any]] = field(default_factory=list)
    runs: list[dict[str, Any]] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)
    writes: list[tuple[str, str, str]] = field(default_factory=list)
    lose: set[str] = field(default_factory=set)  # writes whose answer gets lost once
    die: Callable[[], None] = lambda: None  # called before and after each write
    by_files: bool = False  # CI fails as long as there is a file broken.txt, on main as well
    protected: bool = True  # a merge needs an approval of the newest commit

    def git(self, *command: str) -> str:
        who = ("-c", "user.name=github", "-c", "user.email=github@localhost")
        done = subprocess.run(
            ["git", "-C", str(self.origin), *who, *command],
            check=True,
            capture_output=True,
            text=True,
        )
        return done.stdout.strip()

    def as_app(self, app: str) -> "AsApp":
        return AsApp(self, app)

    def answer(self, app: str, method: str, path: str, body: Any) -> Any:  # noqa: ANN401
        if path == "/graphql":
            return {"data": {"repository": {"issues": self.issue_page(app, body["query"])}}}
        parts = urlsplit(path)
        assert parts.path.startswith(ROOT)
        place, query = parts.path.removeprefix(ROOT), parse_qs(parts.query)
        for pattern, name in ROUTES:
            if found := re.fullmatch(pattern, f"{method} {place}"):
                if method != "GET":
                    self.die()
                    self.writes.append((app, method, place))
                got = getattr(self, name)(*found.groups(), app=app, query=query, body=body)
                if method != "GET" and name in self.lose:
                    self.lose.discard(name)
                    raise GithubAwayError("the answer got lost")
                if method != "GET":
                    self.die()
                return got
        raise AssertionError(f"afk asked for {method} {path}")

    # -- answers

    def repository(self, **_: object) -> object:
        return {"private": self.private}

    def issue_page(self, app: str, query: str) -> dict[str, Any]:
        def nodes(found: list[Any]) -> dict[str, Any]:
            return {"pageInfo": {"hasNextPage": False, "endCursor": ""}, "nodes": found}

        state = "closed" if "states: CLOSED" in query else "open"
        return nodes(
            [
                {
                    "number": i["number"], "title": i["title"], "body": i["body"],
                    "viewerDidAuthor": i["by"] == app, "parent": None, "stateReason": "COMPLETED",
                    "closedAt": "2026-01-01T00:00:00Z", "blockedBy": nodes([]),
                    "labels": nodes(i["labels"]), "comments": nodes([]),
                    "closedByPullRequestsReferences": nodes([]),
                }
                for i in self.issues
                if i["state"] == state
            ]
        )  # fmt: skip

    def issue(self, number: str, **_: object) -> dict[str, Any]:
        return dict(self.issues[int(number) - 1])

    def new_issue(self, app: str, body: dict[str, Any], **_: object) -> dict[str, Any]:
        made = {"number": len(self.issues) + 1, "by": app, "state": "open"} | body
        made["labels"] = [{"name": x} for x in body["labels"]]
        self.issues.append(made)
        return dict(made)

    def change_issue(self, number: str, body: dict[str, Any], **_: object) -> dict[str, Any]:
        labels = {"labels": [{"name": x} for x in body["labels"]]} if "labels" in body else {}
        self.issues[int(number) - 1] |= body | labels
        return self.issue(number)

    def find(self, query: dict[str, list[str]], **_: object) -> object:
        branch = query["head"][0].partition(":")[2]
        return [self.seen(p) for p in self.pulls if p["branch"] == branch]

    def seen(self, pull: dict[str, Any]) -> dict[str, Any]:
        if not pull["merged"]:
            pull["head"] = {"sha": self.git("rev-parse", f"refs/heads/{pull['branch']}")}
        return pull | {"merged_at": "now" if pull["merged"] else None}

    def open(self, app: str, body: dict[str, str], **_: object) -> object:
        if any(p["branch"] == body["head"] and p["state"] == "open" for p in self.pulls):
            raise RefusedError("a pull request exists")
        pull = {
            "number": len(self.pulls) + 1, "state": "open", "branch": body["head"], "by": app,
            "title": body["title"], "body": body["body"], "merged": False, "merge_commit_sha": "",
        }  # fmt: skip
        self.pulls.append(pull)
        return self.seen(pull)

    def pull(self, number: str, **_: object) -> object:
        return self.seen(self.pulls[int(number) - 1])

    def said(self, number: str, **_: object) -> object:
        return [r for r in self.reviews if r["pull"] == int(number)]

    def review(self, number: str, app: str, body: dict[str, Any], **_: object) -> object:
        assert app != self.pulls[int(number) - 1]["by"], "nobody approves an own change"
        self.reviews.append(body | {"pull": int(number)})
        return {}

    def merge(self, number: str, body: dict[str, str], **_: object) -> object:
        pull = self.seen(self.pulls[int(number) - 1])
        if pull["merged"] or pull["head"]["sha"] != body["sha"]:
            raise RefusedError("head has moved")
        good = [r for r in self.reviews if r["pull"] == int(number)][-1:]
        if self.protected and [(r["event"], r["commit_id"]) for r in good] != [
            ("APPROVE", body["sha"])
        ]:
            raise RefusedError("needs an approval")
        tree = self.git("merge-tree", "--write-tree", "main", body["sha"]).splitlines()[0]
        old = self.git("rev-parse", "main")
        parents = ("-p", old, "-p", body["sha"])
        made = self.git("commit-tree", tree, *parents, "-m", body["commit_title"])
        self.git("update-ref", "refs/heads/main", made)
        self.pulls[int(number) - 1] |= {
            "merged": True, "state": "closed", "merge_commit_sha": made, "head": pull["head"],
        }  # fmt: skip
        if self.by_files:
            self.pushed(made)
        return {"sha": made}

    def pushed(self, commit: str) -> None:
        """CI of the base branch."""
        self.runs.append(self.new_run(commit, "push", self.verdict(commit)))

    def verdict(self, tree: str) -> str:
        return "failure" if "broken.txt" in self.git("ls-tree", "--name-only", tree) else "success"

    def new_run(self, commit: str, event: str, result: str) -> dict[str, Any]:
        return {
            "id": len(self.runs) + 1, "commit": commit, "head_sha": commit, "name": "ci",
            "workflow_id": 1, "event": event, "left": self.slow, "result": result,
        }  # fmt: skip

    def close(self, number: str, body: dict[str, str], **_: object) -> object:
        self.pulls[int(number) - 1] |= body
        return {}

    def workflow_list(self, **_: object) -> object:
        listed = [{"id": n + 1, "state": "active"} for n in range(self.workflows)]
        return {"total_count": self.workflows, "workflows": listed}

    def run_list(self, query: dict[str, list[str]], **_: object) -> object:
        if "branch" in query:
            return {"workflow_runs": self.look([r for r in self.runs if r["event"] == "push"])}
        commit = query["head_sha"][0]
        if not self.workflows:
            return {"workflow_runs": []}
        mine = [r for r in self.runs if r["commit"] == commit]
        if not mine and self.in_conflict(commit):
            return {"workflow_runs": []}  # GitHub has no merge commit to run them on
        if not mine:
            result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
            if self.by_files:  # like GitHub, on the merge with the base branch
                both = self.git("merge-tree", "--write-tree", "main", commit).splitlines()[0]
                result = self.verdict(both)
            mine = [self.new_run(commit, "pull_request", result)]
            self.runs += mine
        return {"workflow_runs": self.look(mine)}

    @staticmethod
    def look(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for run in runs:
            run["left"] -= 1
            ended = run["left"] < 0
            run["status"] = "completed" if ended else "in_progress"
            run["conclusion"] = run["result"] if ended else None
        return runs

    def in_conflict(self, commit: str) -> bool:
        both = ["git", "-C", str(self.origin), "merge-tree", "--write-tree", "main", commit]
        return subprocess.run(both, check=False, capture_output=True).returncode == 1

    def jobs(self, run: str, **_: object) -> object:
        result = self.runs[int(run) - 1]["result"]
        return {"jobs": [{"id": int(run), "name": "test", "conclusion": result}]}

    def log(self, _: str, **__: object) -> object:
        if self.runs[0]["result"] == "gone":
            raise NotFoundError("gone")
        return "2026-12-24T01:00:00.0Z test_one failed\n2026-12-24T01:00:01.0Z 1 != 2"

    def rerun(self, run: str, **_: object) -> object:
        self.runs[int(run) - 1] |= {"left": self.slow, "result": "success"}
        return None


ROUTES = [
    (r"GET ", "repository"),
    (r"GET /issues/(\d+)", "issue"),
    (r"POST /issues", "new_issue"),
    (r"PATCH /issues/(\d+)", "change_issue"),
    (r"GET /pulls", "find"),
    (r"POST /pulls", "open"),
    (r"GET /pulls/(\d+)", "pull"),
    (r"GET /pulls/(\d+)/reviews", "said"),
    (r"POST /pulls/(\d+)/reviews", "review"),
    (r"PATCH /pulls/(\d+)", "close"),
    (r"PUT /pulls/(\d+)/merge", "merge"),
    (r"GET /actions/workflows", "workflow_list"),
    (r"GET /actions/runs", "run_list"),
    (r"GET /actions/runs/(\d+)/jobs", "jobs"),
    (r"GET /actions/jobs/(\d+)/logs", "log"),
    (r"POST /actions/runs/(\d+)/rerun-failed-jobs", "rerun"),
]


@dataclass(frozen=True)
class AsApp:
    github: FakeGithub
    app: str

    def __call__(self, method: str, path: str, body: object = None) -> Any:  # noqa: ANN401
        return self.github.answer(self.app, method, path, body)
