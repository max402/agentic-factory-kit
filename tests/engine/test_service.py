import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

from afk.board.store import Board
from afk.domain.lifecycle import State
from afk.engine.service import Switches, serve
from afk.machine.processes import end_left_over, remember
from tests.engine.test_loop import Outside, loop_for, luck_of, ticket


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_it_ends_when_nothing_is_left_and_only_one_runs(tmp_path: Path) -> None:
    switches = Switches(tmp_path / "state")
    with Board.open(tmp_path / "b.db") as board:
        numbers = [board.add(ticket(n), "me") for n in range(1, 4)]
        loop = loop_for(board, Outside(luck_of(1)), tmp_path)
        before = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        try:
            assert serve(loop, switches, until_done=True)
        finally:
            for sign, handler in before.items():
                signal.signal(sign, handler)
        # Three at once: a base that moved is merged in and checked again.
        assert {board.ticket(n).state for n in numbers} == {State.DONE}
    assert switches.running() == 0


def test_a_second_loop_is_refused(tmp_path: Path) -> None:
    code = textwrap.dedent(f"""
        import sys, time
        from pathlib import Path
        from afk.machine.slots import slot
        with slot(Path({str(tmp_path)!r}), "loop", 1):
            Path({str(tmp_path)!r}, "loop.pid").write_text("4711")
            print("held", flush=True)
            time.sleep(30)
    """)
    with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE) as other:
        assert other.stdout
        other.stdout.readline()
        try:
            assert Switches(tmp_path).running() == 4711
            with Board.open(tmp_path / "b.db") as board:
                assert not serve(loop_for(board, Outside(luck_of(1)), tmp_path), Switches(tmp_path))
        finally:
            other.kill()
    assert Switches(tmp_path).running() == 0


def test_what_a_dead_loop_left_is_ended_and_nothing_else(tmp_path: Path) -> None:
    sleep = [sys.executable, "-c", "import time; time.sleep(60)"]
    with subprocess.Popen(sleep, start_new_session=True) as mine:
        remember(mine.pid, tmp_path)
        file = tmp_path / "process"
        right = file.read_text(encoding="utf-8")
        file.write_text(f"{mine.pid}\nThu Jan  1 00:00:00 1970", encoding="utf-8")
        assert not end_left_over(tmp_path)  # the number belongs to another program now
        assert alive(mine.pid)
        file.write_text(right, encoding="utf-8")
        assert end_left_over(tmp_path)
        assert mine.wait(timeout=5)
    assert not end_left_over(tmp_path)
