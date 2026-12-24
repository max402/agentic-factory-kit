import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from afk.workspace.git import GitError, Workspace


def git(folder: Path, *command: str) -> str:
    who = ("-c", "user.name=t", "-c", "user.email=t@localhost")
    done = subprocess.run(
        ["git", *who, *command], check=True, capture_output=True, text=True, cwd=folder
    )
    return done.stdout.strip()


def practice(folder: Path) -> Workspace:
    """An origin on this machine and the owner's checkout of it."""
    origin, main = folder / "origin.git", folder / "main"
    git(folder, "init", "-q", "--bare", "-b", "main", str(origin))
    git(folder, "clone", "-q", str(origin), str(main))
    (main / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    git(main, "add", "-A")
    git(main, "commit", "-qm", "start")
    git(main, "push", "-q", "origin", "HEAD:main")
    return Workspace(main, folder / "work")


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    return practice(tmp_path)


def build(ws: Workspace, ticket: int, name: str, text: str) -> str:
    path = ws.prepare(ticket)
    (path / name).write_text(text, encoding="utf-8")
    return ws.commit(ticket, f"Change {name}")


def test_from_a_checkout_to_the_base_branch(ws: Workspace) -> None:
    commit = build(ws, 1, "b.txt", "new\n")
    assert commit == ws.head(1)
    assert ws.commit(1, "nothing") == ""
    change = ws.change(1)
    assert (change.files, change.lines) == ({"b.txt": "new"}, 1)
    ws.push(1)
    made = ws.merge(1, "Merge 1")
    assert made
    assert ws.merge(1, "Merge 1") == made  # after a crash nothing happens twice
    assert git(ws.main, "rev-list", "--count", "origin/main") == "3"
    assert ws.remove(1)
    assert not ws.path(1).exists()
    # The owner's checkout was not touched.
    assert git(ws.main, "status", "--porcelain") == ""
    assert not (ws.main / "b.txt").exists()


def test_a_moved_base_is_merged_into_the_branch(ws: Workspace) -> None:
    build(ws, 1, "b.txt", "1\n")
    build(ws, 2, "c.txt", "2\n")
    assert ws.merge(1, "one")
    assert ws.merge(2, "two") == ""
    assert ws.bring_up_to_date(2) == ws.head(2)
    assert set(ws.change(2).files) == {"c.txt"}
    assert ws.merge(2, "two")
    # What came with the base branch is no part of a repair.
    before = build(ws, 3, "d.txt", "3\n")
    build(ws, 4, "e.txt", "4\n")
    ws.merge(4, "four")
    ws.bring_up_to_date(3)
    build(ws, 3, "d.txt", "three\n")
    assert set(ws.change(3, since=before).files) == {"d.txt", "e.txt"}
    assert set(ws.change(3, since=before, only=ws.change(3).files).files) == {"d.txt"}


def test_a_conflict_is_left_for_an_agent(ws: Workspace) -> None:
    build(ws, 1, "a.txt", "one\nTWO\nthree\n")
    build(ws, 2, "a.txt", "one\nzwei\nthree\n")
    ws.merge(1, "one")
    ws.fetch()
    assert ws.bring_up_to_date(2) == ""
    assert not ws.dirty(2)
    assert ws.bring_up_to_date(2, keep_conflict=True) == ""
    with pytest.raises(GitError, match="conflict markers"):
        ws.commit(2, "x")
    (ws.path(2) / "a.txt").write_text("one\nTWO zwei\nthree\n", encoding="utf-8")
    assert ws.commit(2, "Settle it")
    assert ws.merge(2, "two")


def test_work_that_is_nowhere_else_stays(ws: Workspace) -> None:
    build(ws, 1, "b.txt", "1\n")
    assert not ws.remove(1)
    assert ws.path(1).exists()


def test_hooks_do_not_run(ws: Workspace) -> None:
    for name in ("pre-commit", "post-checkout", "pre-push", "post-commit"):
        hook = ws.main / ".git/hooks" / name
        hook.write_text(f"#!/bin/sh\ntouch {ws.main}/ran-{name}\n", encoding="utf-8")
        hook.chmod(0o755)
    build(ws, 1, "b.txt", "1\n")
    ws.push(1)
    assert not list(ws.main.glob("ran-*"))


def test_what_the_checks_leave_behind_is_no_part_of_the_change(ws: Workspace) -> None:
    build(ws, 1, "b.txt", "1\n")
    with ws.unchanged(1):
        (ws.path(1) / "report.txt").write_text("made by a test", encoding="utf-8")
        (ws.path(1) / "a.txt").write_text("changed by a test", encoding="utf-8")
    assert not ws.dirty(1)
    (ws.path(1) / "work.txt").write_text("not committed yet", encoding="utf-8")
    with ws.unchanged(1):
        pass
    assert (ws.path(1) / "work.txt").exists()


def test_many_at_once(ws: Workspace) -> None:
    with ThreadPoolExecutor(8) as threads:
        list(threads.map(lambda n: build(ws, n, f"{n}.txt", "x\n"), range(1, 9)))

        def finish(n: int) -> None:
            while not ws.merge(n, f"Merge {n}"):
                ws.bring_up_to_date(n)

        list(threads.map(finish, range(1, 9)))
    assert git(ws.main, "rev-list", "--count", "--first-parent", "origin/main") == "9"


def test_a_conflict_is_seen_without_a_change(ws: Workspace) -> None:
    mine = build(ws, 1, "a.txt", "mine\n")
    build(ws, 2, "b.txt", "other\n")
    (ws.main / "a.txt").write_text("another\n", encoding="utf-8")
    git(ws.main, "commit", "-qam", "Another")
    git(ws.main, "push", "-q", "origin", "HEAD:main")
    ws.fetch()
    assert (ws.conflicts(1), ws.conflicts(2)) == (True, False)
    assert ws.head(1) == mine
