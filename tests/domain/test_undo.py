import pytest

from afk.domain.undo import HARMLESS, Act, Place, Undo, why_not, why_not_merge

PRIVATE = Place(public=False)


@pytest.mark.parametrize("act", list(Act))
def test_every_act_waits_or_is_on_the_short_list(act: Act) -> None:
    assert bool(why_not(act, PRIVATE)) == (act not in HARMLESS)


def test_an_unknown_act_waits() -> None:
    assert why_not("send_pigeon", PRIVATE) == "send_pigeon is not a known act"


def test_nothing_happens_in_a_public_repository_without_permission() -> None:
    for act in HARMLESS:
        assert "public" in why_not(act, Place())
        assert not why_not(act, Place(public_ok=True))
    assert why_not(Act.RELEASE, Place(public_ok=True))


def test_a_merge_that_deploys_waits() -> None:
    place = Place(public=False, deploys=True)
    assert "deploys" in why_not(Act.MERGE, place)
    assert not why_not(Act.PUSH_BRANCH, place)


@pytest.mark.parametrize(
    ("path", "lines", "waits"),
    [
        ("db/migrations/7.sql", "ALTER TABLE t ADD COLUMN c int", False),
        ("db/migrations/7.sql", "ALTER TABLE t DROP  COLUMN c", True),
        ("db/migrations/7.sql", "alter table t alter column c type bigint", True),
        ("db/migrations/7.sql", "DELETE FROM t", True),
        ("db/migrate/7_x.rb", "remove_column :t, :c", True),
        ("shop/migrations/7.py", "migrations.RemoveField(", True),
        ("src/list.py", "drop table is a phrase here", False),
        ("src/price.py", "return 1", False),
        (".github/workflows/ci.yml", "", True),
        ("scripts/deploy.sh", "", True),
        (".env", "", True),
        ("own/thing.txt", "", True),
    ],
)
def test_what_a_change_touches(path: str, lines: str, waits: bool) -> None:
    assert bool(why_not_merge({path: lines}, [Undo.YES], ["own/*"])) == waits


def test_one_doubt_is_enough() -> None:
    assert not why_not_merge({}, [Undo.YES, Undo.YES])
    assert why_not_merge({}, [Undo.YES, Undo.UNSURE]) == "an agent is unsure"
    assert "cannot" in why_not_merge({}, [Undo.UNSURE, Undo.NO])
