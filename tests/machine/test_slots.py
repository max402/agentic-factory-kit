import os
import subprocess
import sys
import time
from pathlib import Path

from afk.machine.slots import INSIDE, run_heavy, slot


def test_only_so_many_at_once(tmp_path: Path) -> None:
    with (
        slot(tmp_path, "a", 2) as one,
        slot(tmp_path, "a", 2) as two,
        slot(tmp_path, "a", 2) as three,
        slot(tmp_path, "b", 1) as other,
    ):
        assert (one, two, three, other) == (True, True, False, True)
    with slot(tmp_path, "a", 1) as again:
        assert again


def test_no_limit_needs_no_file(tmp_path: Path) -> None:
    with slot(tmp_path / "none", "a", 0) as held:
        assert held
    assert not (tmp_path / "none").exists()


def test_a_process_that_dies_leaves_no_slot_taken(tmp_path: Path) -> None:
    code = (
        "import sys, time\nfrom pathlib import Path\nfrom afk.machine.slots import slot\n"
        "with slot(Path(sys.argv[1]), 'a', 1):\n    print('held', flush=True)\n    time.sleep(60)"
    )
    with subprocess.Popen(
        [sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE, text=True
    ) as other:
        assert other.stdout is not None
        assert other.stdout.readline() == "held\n"
        with slot(tmp_path, "a", 1) as held:
            assert not held
        other.kill()
        other.wait()
    with slot(tmp_path, "a", 1) as held:
        assert held


def test_heavy_jobs_take_turns(tmp_path: Path) -> None:
    code = (
        "import sys, os\nfrom pathlib import Path\nfrom afk.machine.slots import run_heavy\n"
        "log = sys.argv[1] + '/log'\n"
        "job = f'echo start >> {log}; sleep 0.3; echo end >> {log}'\n"
        "sys.exit(run_heavy(['sh', '-c', job], Path(sys.argv[1]), 1, os.environ))"
    )
    jobs = [subprocess.Popen([sys.executable, "-c", code, str(tmp_path)]) for _ in range(3)]
    assert [job.wait(timeout=30) for job in jobs] == [0, 0, 0]
    assert (tmp_path / "log").read_text(encoding="utf-8").split() == ["start", "end"] * 3


def test_a_heavy_job_inside_another_does_not_wait(tmp_path: Path) -> None:
    start = time.monotonic()
    with slot(tmp_path, "heavy", 1):
        assert run_heavy(["sh", "-c", "exit 3"], tmp_path, 1, {**os.environ, INSIDE: "1"}) == 3
    assert time.monotonic() - start < 5
