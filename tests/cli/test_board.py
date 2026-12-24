import json
import os
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

import afk.cli.main as cli
from afk.forge.github import Issue

READY = {
    "story": "A buyer wants to see the price before paying.",
    "criteria": [
        {"id": "AC1", "text": "It shows 5 EUR.", "proof": {"method": "ci", "name": "PriceTest.x"}}
    ],
    "out_of_scope": ["Discounts"],
}
Run = Callable[..., tuple[int, str, str]]


@pytest.fixture
def afk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Run:
    for name in ("XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(os.environ, "HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    (project / ".afk").mkdir()
    settings = '[project]\nkey = "SHOP"\nrepo = "someone/shop"\n'
    (project / ".afk" / "config.toml").write_text(settings, encoding="utf-8")
    monkeypatch.chdir(project)

    def run(*args: str) -> tuple[int, str, str]:
        code = cli.main(args)
        got = capsys.readouterr()
        return code, got.out.strip(), got.err.strip()

    return run


def test_a_ticket_from_a_wish_to_the_queue(afk: Run, tmp_path: Path) -> None:
    fields = tmp_path / "fields.json"
    fields.write_text(json.dumps(READY), encoding="utf-8")
    assert afk("ticket", "new", "Show the price")[1] == "SHOP-1 Show the price"
    assert afk("ticket", "edit", "SHOP-1", "--state", "shaping")[0] == 0
    code, _, error = afk("ticket", "edit", "1", "--state", "ready")
    assert code == 1
    assert "the goal is missing" in error
    ready = ("--file", str(fields), "--size", "S", "--level", "1", "--state", "ready")
    assert afk("ticket", "edit", "shop-1", *ready, "--by", "analyst")[0] == 0
    afk("ticket", "new", "First", "--priority", "P2")
    assert afk("ready")[1] == "SHOP-1     P1  Show the price"
    assert afk("link", "1", "blocked-by", "2")[1] == "SHOP-1 blocked by SHOP-2: linked"
    assert afk("ready")[1] == "nothing can start"
    assert "(blocked by SHOP-2)" in afk("ticket", "list")[1]
    assert afk("link", "1", "blocked-by", "2", "--remove")[1].endswith("removed")
    afk("ticket", "edit", "1", "--waiting", "for paint")
    assert afk("ready")[1] == "nothing can start"

    shown = afk("ticket", "show", "1")[1]
    assert "AC1 It shows 5 EUR. [ci PriceTest.x]" in shown
    assert "Waiting for paint" in shown
    assert "analyst moved" in shown


def test_an_edit_applies_as_a_whole_or_not_at_all(afk: Run) -> None:
    afk("ticket", "new", "Show the price")
    assert afk("ticket", "edit", "1", "--title", "Other", "--state", "done")[0] == 1
    assert json.loads(afk("ticket", "show", "1", "--json")[1])["title"] == "Show the price"
    assert afk("ticket", "edit", "1", "--if-version", "7", "--title", "Other")[0] == 1
    assert afk("ticket", "edit", "1")[2] == "afk: nothing to change"


def test_json_can_be_written_back(afk: Run, tmp_path: Path) -> None:
    afk("ticket", "new", "Show the price")
    [listed] = json.loads(afk("ticket", "list", "--json")[1])
    fields = {k: v for k, v in listed.items() if k in ("title", "tasks", "size", "criteria")}
    path = tmp_path / "fields.json"
    path.write_text(json.dumps(fields | {"tasks": ["Paint"]}), encoding="utf-8")
    out = afk("ticket", "edit", "1", "--file", str(path), "--json")[1]
    assert json.loads(out) == {"number": 1, "changed": ["tasks"]}


@pytest.mark.parametrize(
    "args", [("ticket", "show", "9"), ("ticket", "show", "x"), ("ticket", "show", "gh9")]
)
def test_an_unknown_ticket_is_a_clear_error(afk: Run, args: Sequence[str]) -> None:
    code, out, error = afk(*args)
    assert (code, out) == (1, "")
    assert error.startswith("afk: ")
    assert "Traceback" not in error


def test_import_and_dry_run(afk: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    issues = [Issue(7, "Price"), Issue(4, "Old", open=False, reason="COMPLETED")]
    monkeypatch.setattr(cli, "read_issues", lambda _repo, _ask: issues)
    said = afk("import", "github")[1]
    assert said.startswith("2 new, 0 updated")
    assert "SHOP-2: the effort line" not in said
    assert "Price" in afk("ticket", "show", "#7")[1]
    assert afk("sync", "--dry-run")[1] == "Dry run: 0 to send, nothing was written"
    afk("ticket", "edit", "gh7", "--title", "The price")
    issues.append(Issue(9, "Hello"))
    said = afk("sync", "--dry-run")[1]
    assert "SHOP-2 to issue 7: title" in said
    assert "Open issues without a ticket: 9" in said
    [sending] = json.loads(afk("sync", "--dry-run", "--json")[1])["send"]
    assert (sending["issue"], sending["title"], sending["parts"]) == (7, "The price", ["title"])


def test_copying_is_off_until_the_owner_wants_it(afk: Run) -> None:
    code, _, error = afk("sync")
    assert code == 1
    assert "copying is off" in error
