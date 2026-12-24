import tomllib
from pathlib import Path

import pytest

from afk.config.machine import Machine, Provider, load_machine, parse_machine
from afk.config.project import ConfigError, Project, QaProfile, parse
from afk.config.write import project_text, provider_text
from afk.domain.lifecycle import Role
from afk.domain.staffing import Candidate
from afk.domain.tickets import Lane

SMALL = Candidate("small", "org/model:q4", 1, "high", "attic")
BIG = Candidate("big-low", "vendor-big[1m]", 4, "", "vendor")
TEXT = """
[project]
key = "SHOP"

[roles]
dev = ["small"]
reviewer = ["big-low"]
qa = []

[agents.small]
provider = "attic"
model = "org/model:q4"
effort = "high"
level = 1

[agents.big-low]
provider = "vendor"
model = "vendor-big[1m]"
level = 4
"""


def test_roles_share_named_agents() -> None:
    project = parse(tomllib.loads(TEXT))
    assert project.agents == {"small": SMALL, "big-low": BIG}
    assert project.roles == {Role.DEV: (SMALL,), Role.REVIEWER: (BIG,), Role.QA: ()}


@pytest.mark.parametrize(
    ("old", "new", "says"),
    [
        ('dev = ["small"]', 'dev = ["smal"]', r"roles.dev: there is no \[agents.smal\]"),
        ('dev = ["small"]', 'dev = "small"', "must be a list"),
        ('dev = ["small"]', 'dev = ["small", "small"]', "twice"),
        ('dev = ["small"]', 'boss = ["small"]', "unknown settings: roles.boss"),
        ('["big-low"]', '["big-low", "small"]', "small is too weak to judge a change"),
        ("qa = []", 'architect = ["small"]', "roles.architect: small is too weak"),
        ("level = 1", "level = 9", "agents.small.level"),
        ("level = 1", "level = true", "agents.small.level"),
        ('effort = "high"', 'efort = "high"', "unknown settings: agents.small.efort"),
        ('model = "org/model:q4"', 'model = "--danger"', "agents.small.model"),
        ('model = "org/model:q4"', "", "agents.small.model is missing"),
    ],
)
def test_a_wrong_team_is_named(old: str, new: str, says: str) -> None:
    with pytest.raises(ConfigError, match=says):
        parse(tomllib.loads(TEXT.replace(old, new)))


def test_what_is_written_reads_the_same() -> None:
    project = Project(
        "SHOP",
        "someone/shop",
        frozenset({Lane.FAST}),
        False,
        "trunk",
        True,
        False,
        True,
        ("login/*",),
        ("legal/*",),
        ("make test",),
        5,
        {"smoke": QaProfile("smoke", "make smoke", "Look at it", 7)},
        {"good first issue": 1},
        {"small": SMALL, "big-low": BIG, "über": SMALL.__class__("über", "m", 2, "", "p")},
        {Role.DEV: (SMALL,), Role.QA: ()},
    )
    assert parse(tomllib.loads(project_text(project))) == project
    server = Provider("attic", "tool", "http://127.0.0.1:8000", '~/a "b"', 2)
    assert parse_machine(tomllib.loads(provider_text(server))) == Machine({"attic": server})


def test_a_provider_without_an_entry_is_the_tool_of_that_name(tmp_path: Path) -> None:
    assert load_machine(tmp_path / "none.toml").provider("vendor") == Provider("vendor", "vendor")


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("heavy_jobs = 0", "heavy_jobs"),
        ("heavy = 1", "unknown settings: heavy"),
        ("accepted_gaps = 'files'", "accepted_gaps"),
        ("closed = [1]", "closed must be a list"),
        ("[providers.a]\nslot = 1", "unknown settings: providers.a.slot"),
        ("[providers.a]\nslots = true", "providers.a.slots has the wrong type"),
        ("[providers.a]\nslots = -1", "slots"),
        ("[providers.a]\nkeep_free = 100", "keep_free"),
        ("[providers.a]\nurl = 'file:///etc'", "url"),
        ("[providers.A]\nslots = 1", "small letters"),
        ("providers = 1", "providers.NAME"),
        ("= 1", "machine.toml"),
    ],
)
def test_a_wrong_machine_setting_is_named(tmp_path: Path, text: str, says: str) -> None:
    path = tmp_path / "machine.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=says):
        load_machine(path)


def test_key_files_are_private_places() -> None:
    text = 'closed = ["~/notes"]\n[providers.attic]\nkey_file = "~/keys/attic"'
    assert parse_machine(tomllib.loads(text)).private() == ("~/notes", "~/keys/attic")


def test_a_key_that_others_can_read_is_refused(tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text("made-up\n", encoding="utf-8")
    provider = Provider("a", "a", key_file=str(key))
    key.chmod(0o644)
    with pytest.raises(ConfigError, match="chmod 600"):
        provider.secret()
    key.chmod(0o600)
    assert provider.secret() == "made-up"
    key.unlink()
    with pytest.raises(ConfigError, match="the key of a"):
        provider.secret()
