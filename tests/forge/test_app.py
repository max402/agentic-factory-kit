import base64
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from afk.config.machine import GithubApp, parse_machine
from afk.config.project import ConfigError
from afk.forge.app import NotFoundError, SignedIn, app_problems


@pytest.fixture
def key(tmp_path: Path) -> Path:
    path = tmp_path / "app.pem"
    subprocess.run(
        ["openssl", "genrsa", "-out", str(path), "2048"], check=True, capture_output=True
    )
    return path


def test_it_signs_in_for_one_repository_and_again_when_the_token_is_old(key: Path) -> None:
    asked: list[tuple[str, str, object, str]] = []
    now = 1000.0

    def send(method: str, path: str, body: object, authorization: str) -> Any:  # noqa: ANN401
        asked.append((method, path, body, authorization))
        if path.endswith("/installation"):
            return {"id": 7}
        if path.endswith("/access_tokens"):
            return {"token": f"token{len(asked)}"}
        return "answer"

    app = SignedIn(GithubApp("12", str(key)), "someone/shop", send, lambda: now)
    assert app("GET", "/repos/someone/shop") == "answer"
    app("GET", "/repos/someone/shop")
    assert [a[1] for a in asked] == [
        "/repos/someone/shop/installation",
        "/app/installations/7/access_tokens",
        "/repos/someone/shop",
        "/repos/someone/shop",
    ]
    assert asked[1][2] == {"repositories": ["shop"]}
    assert asked[2][3] == "Bearer token2"
    head, claims, _ = asked[0][3].removeprefix("Bearer ").split(".")
    assert json.loads(base64.urlsafe_b64decode(head + "=="))["alg"] == "RS256"
    said = json.loads(base64.urlsafe_b64decode(claims + "=="))
    assert (said["iss"], said["exp"] - said["iat"]) == ("12", 360)
    login = app.git_login()
    basic = login["http.https://github.com/.extraheader"].rpartition(" ")[2]
    assert base64.b64decode(basic) == b"x-access-token:token2"
    now += 3600
    app("GET", "/repos/someone/shop")
    assert asked[-1][3] == "Bearer token6"


def test_the_two_apps_are_read_and_their_keys_are_closed_to_agents() -> None:
    apps = {
        "writer": {"app": "1", "key_file": "/k/a"},
        "reviewer": {"app": "2", "key_file": "/k/b"},
    }
    assert parse_machine({"github": apps}).private() == ("/k/a", "/k/b")
    with pytest.raises(ConfigError, match="two apps"):
        parse_machine({"github": apps | {"reviewer": apps["writer"]}})
    with pytest.raises(ConfigError, match="needs writer and reviewer"):
        parse_machine({"github": {"writer": apps["writer"]}})


def test_doctor_names_what_an_app_may_not_do(key: Path) -> None:
    app = GithubApp("12", str(key))

    def send(_method: str, path: str, _body: object, _who: str) -> object:
        if "gone" in path:
            raise NotFoundError("404")
        return {"permissions": {"contents": "write", "pull_requests": "read"}}

    needs = {"contents": "read", "pull_requests": "write", "actions": "write"}
    assert app_problems(app, "a/b", needs, send) == [
        "may not write pull requests",
        "may not write actions",
    ]
    assert app_problems(app, "a/gone", needs, send) == ["is not installed for a/gone"]
    missing = GithubApp("12", str(key) + "x")
    assert app_problems(missing, "a/b", needs, send) == ["the key of the GitHub app cannot be used"]
