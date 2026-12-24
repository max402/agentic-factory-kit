"""The whole dashboard over HTTP, on a made-up board."""

import argparse
import http.client
import os
import re
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from afk.board.reading import read_only
from afk.board.store import Board
from afk.cli import dashboard
from afk.cli.main import main
from afk.config.machine import Machine, parse_machine
from afk.config.project import parse
from afk.domain.lifecycle import State
from afk.engine import screens
from afk.engine.around import Around, look_around
from afk.engine.report import MARK
from afk.web import server
from afk.web.html import el, join, linked
from afk.web.server import Server, Site
from tests.web import busy

SECRET = "a-long-secret"  # noqa: S105


@pytest.fixture
def places(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("config", "data", "state"):
        monkeypatch.setenv(f"XDG_{name.upper()}_HOME", str(tmp_path / name))
    (tmp_path / "shop" / ".git").mkdir(parents=True)
    (tmp_path / "shop" / ".afk").mkdir()
    (tmp_path / "shop" / ".afk" / "config.toml").write_text(busy.CONFIG)
    (tmp_path / "config" / "afk").mkdir(parents=True)
    (tmp_path / "config" / "afk" / "machine.toml").write_text(busy.MACHINE)
    busy.fill(board_of(tmp_path), tmp_path / "state" / "afk")
    return tmp_path


def board_of(places: Path) -> Path:
    return places / "data" / "afk" / "shop" / "board.db"


@pytest.fixture
def site(places: Path) -> Site:
    return dashboard.site_of(argparse.Namespace(project=places / "shop"))


@pytest.fixture
def port(site: Site) -> Iterator[int]:
    yield from serving(site)


def serving(site: Site) -> Iterator[int]:
    with Server(("127.0.0.1", 0), site) as running:
        thread = threading.Thread(target=running.serve_forever, args=(0.01,))
        thread.start()
        yield running.server_port
        running.shutdown()
        thread.join()


def ask(port: int, path: str, method: str = "GET", **heads: str) -> tuple[int, str, dict[str, str]]:
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    link.request(method, path, headers=heads)
    answer = link.getresponse()
    found = answer.status, answer.read().decode(), dict(answer.getheaders())
    link.close()
    return found


def text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]*>", " ", html).split())


@pytest.fixture
def around(places: Path) -> Around:
    machine = parse_machine({"providers": {"home": {"tool": "north", "url": "http://x"}}})
    project = parse(
        {
            "project": {"key": "SHOP"},
            "agents": {"bob": {"provider": "south", "model": "mid", "level": 2}},
            "roles": {"dev": ["bob"], "senior_dev": ["bob"]},
        }
    )
    return look_around(project, machine, places / "state" / "afk")


# --------------------------------------------------------------------------------- pages


@pytest.mark.parametrize(
    ("path", "told"),
    [
        ("/", ["1 decision waits for you", "“4 yes” or “4 no”", "4 of 10 done", "At work now"]),
        ("/", ["Which days can be chosen?", "And 1 smaller decision"]),
        ("/", ["What you changed", "The ticket for it is being described", "Put aside"]),
        ("/decision/1", ["Changed by you", "In the app chosen", "without a network", "otherwise"]),
        ("/decision/2", ["Decided by afk", "“change decision 2 to: …”", "one line"]),
        ("/decision/4", ["Waits for you", "It cannot be undone", "Drop the old price table"]),
        ("/board", ["7 open tickets", "Being built 2", "Last step 0", "SHOP-8 · Being built, now"]),
        ("/factory", ["2 agents are at work", "week: 62 % used", "An own server", "cleo"]),
        ("/results", ["4 tickets finished in 14 days", "3 of them passed", "bob developer 8 0"]),
        ("/ticket/6", ["Being repaired", "fail, no limit", "Sent back by the review", "Careful"]),
        ("/ticket/9", ["Waits for", "Pay by card", "nobody can build it yet"]),
        ("/ticket/5", ["Not proven after the merge", "Finished"]),
        ("/ticket/1", ["Group of tickets", "Its parts", "Give vouchers"]),
    ],
)  # fmt: skip
def test_what_the_pages_tell(port: int, path: str, told: list[str]) -> None:
    status, html, _ = ask(port, path)
    assert status == 200
    for words in told:
        assert words in text(html).replace(" .", ".") or words in html, words


def test_the_status_says_whether_afk_runs(places: Path, port: int) -> None:
    assert "afk does not run" in ask(port, "/")[1]
    loop = places / "state" / "afk" / "loops" / "shop"
    loop.mkdir(parents=True)
    (loop / "loop.pid").write_text(str(os.getpid()))
    assert "Running, 2 agents at work" in ask(port, "/")[1]
    (loop / "paused").touch()
    assert "Paused, nothing new starts" in ask(port, "/")[1]


def test_texts_from_the_board_are_never_html(port: int) -> None:
    for path in ("/", "/board", "/factory", "/ticket/6", "/ticket/9", "/ticket/1"):
        html = ask(port, path)[1]
        assert "alert(1)" in html
        assert "<script>alert" not in html


def test_every_link_leads_somewhere(port: int) -> None:
    todo, seen = ["/"], set[str]()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        status, body, _ = ask(port, path)
        assert status == 200, path
        todo += [x.replace("&amp;", "&") for x in re.findall(r'(?:href|src)="([^"]+)"', body)]
    assert {"/board?milestone=1&lane=fast", "/ticket/12", "/decision/4", "/live.js"} <= seen


def test_the_board_can_be_narrowed_down(port: int) -> None:
    assert "1 open ticket<" in ask(port, "/board?lane=careful")[1]
    assert "6 open tickets" in ask(port, "/board?milestone=1")[1]
    assert "7 open tickets" in ask(port, "/board?milestone=x&lane=%3Cb%3E")[1]


# -------------------------------------------------------------------------------- safety


@pytest.mark.parametrize("path", ["/nope", "/ticket/999", "/decision/999", "/../x", "/ticket/-1"])
def test_unknown_pages(port: int, path: str) -> None:
    assert ask(port, path)[0] == 404


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_nothing_can_be_changed(port: int, method: str) -> None:
    assert ask(port, "/decision/4", method)[0] == 501


def test_another_site_cannot_read_through_the_browser(port: int) -> None:
    assert ask(port, "/", Host="evil.example")[0] == 403
    assert ask(port, "/", Host=f"localhost:{port}")[0] == 200


def test_no_page_runs_code_from_elsewhere(port: int) -> None:
    for path in ("/", "/results", "/style.css", "/nope"):
        rules = ask(port, path)[2]["Content-Security-Policy"]
        assert rules.startswith("default-src 'none'")
        assert "unsafe" not in rules
    for path in ("/", "/board", "/factory", "/results", "/ticket/6"):
        assert not re.search(r"<style| style=| on\w+=|<form|<button", ask(port, path)[1])


def test_other_devices_need_the_secret(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "HERE", set())  # so this machine counts as another one
    for port in serving(Site(site.look, site.board, SECRET)):
        assert ask(port, "/")[0] == 403
        assert ask(port, "/?key=wrong")[0] == 403
        assert ask(port, "/changes")[0] == 403
        assert ask(port, "/", Cookie="afk=wrong")[0] == 403
        status, _, heads = ask(port, f"/?key={SECRET}")
        assert (status, heads["Location"]) == (303, "/")
        assert "HttpOnly" in heads["Set-Cookie"]
        assert ask(port, "/", Cookie=heads["Set-Cookie"].split(";")[0])[0] == 200
    for port in serving(site):  # without a secret nobody else gets in
        assert ask(port, "/?key=")[0] == 403


def test_the_secret_stays_the_same_and_private(tmp_path: Path) -> None:
    file = tmp_path / "new" / "key"
    first = dashboard.secret_in(file)
    assert len(first) >= 32
    assert dashboard.secret_in(file) == first
    assert file.stat().st_mode & 0o077 == 0


def test_a_board_that_cannot_be_read_is_told(places: Path, port: int) -> None:
    board_of(places).rename(places / "away.db")
    status, body, _ = ask(port, "/")
    assert status == 500
    assert "cannot be read" in body


def test_changes_are_told_at_once(places: Path, port: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "LOOK", 0.01)
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    link.request("GET", "/changes")
    stream = link.getresponse()
    assert stream.readline() == b": here\n"
    with Board.open(board_of(places)) as board:
        board.note(2, "owner", "seen")
    assert stream.readline() == b"\n"
    assert stream.readline() == b"data: changed\n"
    stream.close()
    link.close()


# ---------------------------------------------------------------------------------- data


def test_the_date_of_yesterday_comes_from_the_events(places: Path) -> None:
    with read_only(board_of(places)) as board:
        now = busy.Clock().now.timestamp()
        tickets, done_at = screens.as_of(board, now - 86400)
        assert tickets[5].state is not State.DONE  # it got done later
        assert tickets[2].state is State.DONE
        assert 12 not in tickets  # it was made later
        assert sorted(done_at) == [2, 3, 4]


def test_only_what_the_owner_changed_counts_as_changed(places: Path) -> None:
    with read_only(board_of(places)) as board:
        found = screens.changes(board)
    assert list(found) == [1]
    assert found[1].follow
    assert found[1].follow.number == 12


def test_a_plan_that_is_used_up_explains_an_idle_agent(places: Path, around: Around) -> None:
    with Board.open(board_of(places)) as board:
        board.end_step(8)
    with read_only(board_of(places)) as board:
        shown = screens.factory(board, around)
    assert [i.agent for i in shown.idle] == ["bob"]
    assert shown.idle[0].why


def test_broken_files_of_the_loop_do_not_matter(places: Path, around: Around) -> None:
    state = places / "state" / "afk"
    (state / "usage" / "south.json").write_text('{"windows": [{"odd": 1}]}')
    (state / "runs" / "8-build" / "agent.json").write_text("{")
    again = look_around(around.project, Machine(), state)
    assert "no sense" in again.plans[0].reading.unknown
    with read_only(board_of(places)) as board:
        assert [w.agent for w in screens.working(board, again)] == ["ada", ""]


def test_html_escapes_what_was_not_built_here() -> None:
    assert join("a<b", el("b", "&", title='"')) == 'a&lt;b<b title="&quot;">&amp;</b>'
    assert linked("see SHOP-3, XSHOP-4 <", "SHOP") == (
        'see <a href="/ticket/3">SHOP-3</a>, XSHOP-4 &lt;'
    )


def test_the_command_tells_what_is_wrong(places: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--project", str(places), "dashboard", "--port", "0"]) == 1
    assert "not inside a git checkout" in capsys.readouterr().err


def test_the_owner_sees_what_a_yes_means_and_how_to_try_what_is_new(
    places: Path, port: int
) -> None:
    with Board.open(board_of(places)) as board:
        board.set_mark(MARK, 0)
    today = text(ask(port, "/")[1])
    assert "The shop is on track." in today
    assert "Try it: Open the list" in today
    assert "Gone for good: All prices before 2025" in today
    decision = text(ask(port, "/decision/4")[1])
    for part in ("The old prices go", "The table stays", "No, unless there is a copy"):
        assert part in decision
    assert "Your minutes in talks" in text(ask(port, "/results")[1])
