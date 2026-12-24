"""Signs in to GitHub as one of afk's apps and talks to its REST interface."""

import base64
import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any

from afk.config.machine import GithubApp
from afk.forge.github import GithubError

HOST = "https://api.github.com"
MOST = 20 * 1024 * 1024  # bytes of one answer

# Method, path, body -> the answer, or its text when it is no JSON.
type Call = Callable[[str, str, object], Any]
type Send = Callable[[str, str, object, str], Any]  # with the sign-in
WRITER = {"contents": "write", "pull_requests": "write", "actions": "write"}
REVIEWER = {"pull_requests": "write"}


class NotFoundError(GithubError):
    pass


class RefusedError(GithubError):
    """GitHub understood and said no: the state is another one than expected."""


class GithubAwayError(GithubError, ConnectionError):
    """GitHub does not answer or wants a pause. Later it may."""


def request(method: str, path: str, body: object, authorization: str) -> Any:  # noqa: ANN401
    data = None if body is None else json.dumps(body).encode()
    ask = urllib.request.Request(  # noqa: S310  HOST is https
        HOST + path,
        data,
        ({"Authorization": authorization} if authorization else {})
        | {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "afk",
        },
        method=method,
    )
    try:
        with _OPENER.open(ask, timeout=60) as answer:
            text = answer.read(MOST).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        raise _error(error, f"{method} {path}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
        raise GithubAwayError(f"GitHub cannot be reached: {error}") from None
    try:
        return json.loads(text) if text else None
    except ValueError:
        return text


class _Redirect(urllib.request.HTTPRedirectHandler):
    """Logs are kept on another host, which must not get the sign-in."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> urllib.request.Request | None:  # noqa: ANN401
        new = super().redirect_request(*args, **kwargs)
        if new:
            new.remove_header("Authorization")
        return new


_OPENER = urllib.request.build_opener(_Redirect)


def _error(error: urllib.error.HTTPError, what: str) -> GithubError:
    text = error.read(4000).decode("utf-8", errors="replace")
    try:
        said = str(json.loads(text).get("message"))
    except (ValueError, AttributeError):
        said = text[:200]
    words = f"{what}: {error.code} {said}"
    limited = error.code in {403, 429} and re.search(r"rate limit|abuse", said, re.IGNORECASE)
    if error.code >= 500 or limited:
        return GithubAwayError(words)
    if error.code in {404, 410}:
        return NotFoundError(words)
    if error.code in {405, 409, 422}:
        return RefusedError(words)
    return GithubError(words)


@dataclass
class SignedIn:
    """One app on one repository. Its token lives for an hour and only in memory."""

    app: GithubApp
    repo: str
    send: Send = request
    clock: Callable[[], float] = time.time
    _token: str = ""
    _until: float = 0
    _lock: Lock = field(default_factory=Lock)

    def __call__(self, method: str, path: str, body: object = None) -> Any:  # noqa: ANN401
        return self.send(method, path, body, f"Bearer {self.token()}")

    def token(self) -> str:
        with self._lock:
            if self.clock() > self._until:
                me = f"Bearer {self._own_word()}"
                place = self.send("GET", f"/repos/{self.repo}/installation", None, me)
                only = {"repositories": [self.repo.partition("/")[2]]}
                path = f"/app/installations/{place['id']}/access_tokens"
                self._token = self.send("POST", path, only, me)["token"]
                self._until = self.clock() + 50 * 60
            return self._token

    def git_login(self) -> dict[str, str]:
        basic = base64.b64encode(f"x-access-token:{self.token()}".encode()).decode()
        # The empty helper keeps the owner's own sign-in out of it.
        return {
            "http.https://github.com/.extraheader": f"Authorization: Basic {basic}",
            "credential.helper": "",
            f"url.https://github.com/{self.repo}.insteadOf": f"git@github.com:{self.repo}",
        }

    def _own_word(self) -> str:
        """A text signed with the app's key. The key itself stays in its file."""
        now = int(self.clock())
        claims = {"iat": now - 60, "exp": now + 300, "iss": self.app.app}
        parts = [_b64(json.dumps(p).encode()) for p in ({"alg": "RS256", "typ": "JWT"}, claims)]
        text = b".".join(parts)
        key = str(Path(self.app.key_file).expanduser())
        done = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", key],  # noqa: S607
            check=False,
            input=text,
            capture_output=True,
        )
        if done.returncode:
            raise GithubError("the key of the GitHub app cannot be used")
        return (text + b"." + _b64(done.stdout)).decode()


def ci_passed(app: GithubApp | None, repo: str, commit: str, send: Send = request) -> bool:
    """Whether everything that the push of this commit has started ended well. Only reads.

    A public repository needs no app.
    """
    path = f"/repos/{repo}/actions/runs?head_sha={commit}&event=push&per_page=100"
    try:
        found = SignedIn(app, repo, send)("GET", path) if app else send("GET", path, None, "")
    except NotFoundError:
        if not app:
            raise
        found = send("GET", path, None, "")
    newest = {r["workflow_id"]: r for r in sorted(found["workflow_runs"], key=lambda r: r["id"])}
    return bool(newest) and all(r["conclusion"] == "success" for r in newest.values())


def app_problems(app: GithubApp, repo: str, needs: Mapping[str, str], send: Send) -> list[str]:
    """Why the app cannot do its part in the repository. Reads only, and shows no token."""
    try:
        me = f"Bearer {SignedIn(app, repo)._own_word()}"  # noqa: SLF001
        has = send("GET", f"/repos/{repo}/installation", None, me)["permissions"]
    except NotFoundError:
        return [f"is not installed for {repo}"]
    except GithubError as error:
        return [str(error)]
    enough = {"read": {"read", "write"}, "write": {"write"}}
    return [
        f"may not {level} {name.replace('_', ' ')}"
        for name, level in needs.items()
        if has.get(name) not in enough[level]
    ]


def _b64(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")
