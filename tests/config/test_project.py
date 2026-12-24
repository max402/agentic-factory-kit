from pathlib import Path

import pytest

from afk.config.project import ConfigError, Places, Project, load, main_checkout, parse
from afk.domain.lifecycle import Role
from afk.domain.tickets import Lane

GOOD = """
[project]
key = "SHOP"
repo = "someone/shop"

[policy]
auto_merge = ["fast"]
architect_on_standard = false

[import.levels]
"worker:small" = 1
"""


def checkout(folder: Path, text: str = GOOD) -> Path:
    (folder / ".git").mkdir(parents=True)
    (folder / ".afk").mkdir()
    (folder / ".afk" / "config.toml").write_text(text, encoding="utf-8")
    return folder


def test_every_setting_is_read(tmp_path: Path) -> None:
    assert load(checkout(tmp_path)) == Project(
        "SHOP", "someone/shop", frozenset({Lane.FAST}), False, levels={"worker:small": 1}
    )


def test_only_the_key_is_needed() -> None:
    assert parse({"project": {"key": "A1"}}) == Project("A1")
    assert parse({"project": {"key": "A1"}, "policy": {"auto_merge": []}}).auto_merge == frozenset()


@pytest.mark.parametrize(
    ("doc", "says"),
    [
        ({}, "project.key"),
        ({"project": {"key": "shop"}}, "project.key"),
        ({"project": "shop"}, "must be a table"),
        ({"project": {"key": "A1", "repo": "shop"}}, "project.repo"),
        ({"project": {"key": "A1", "rebo": ""}}, "unknown settings: project.rebo"),
        ({"project": {"key": "A1"}, "polisy": {}}, "unknown settings: polisy"),
        ({"project": {"key": "A1"}, "policy": {"auto_merge": ["slow"]}}, "auto_merge"),
        ({"project": {"key": "A1"}, "policy": {"auto_merge": "fast"}}, "auto_merge"),
        ({"project": {"key": "A1"}, "policy": {"architect_on_standard": 1}}, "architect"),
        ({"project": {"key": "A1"}, "import": {"levels": {"big": 4}}}, "big"),
    ],
)
def test_a_wrong_setting_is_named(doc: dict[str, object], says: str) -> None:
    with pytest.raises(ConfigError, match=says):
        parse(doc)


def test_a_missing_or_broken_file_is_named(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not inside a git checkout"):
        load(tmp_path)
    folder = checkout(tmp_path, "[project")
    with pytest.raises(ConfigError, match=r"config\.toml: "):
        load(folder)
    (folder / ".afk" / "config.toml").unlink()
    with pytest.raises(ConfigError, match="is missing"):
        load(folder)


def test_a_worktree_uses_the_main_checkout(tmp_path: Path) -> None:
    main = checkout(tmp_path / "shop")
    inside = main / ".git" / "worktrees" / "one"
    inside.mkdir(parents=True)
    (inside / "commondir").write_text("../..\n", encoding="utf-8")
    tree = tmp_path / "trees" / "one"
    (tree / "src").mkdir(parents=True)
    (tree / ".git").write_text(f"gitdir: {inside}\n", encoding="utf-8")
    assert main_checkout(tree / "src") == main.resolve()


def test_the_board_lives_outside_the_checkout() -> None:
    assert Places.of("SHOP", {"HOME": "/h"}) == Places(
        Path("/h/.local/share/afk/shop/board.db"),
        Path("/h/.local/state/afk/backups/shop"),
        Path("/h/.afk/work/shop"),
    )
    assert Places.of("SHOP", {"HOME": "/h", "XDG_DATA_HOME": "/d"}).board == Path(
        "/d/afk/shop/board.db"
    )


def test_the_owner_has_a_word_for_each_role(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    roles = tmp_path / ".afk/roles"
    roles.mkdir(parents=True)
    (tmp_path / ".afk/config.toml").write_text('[project]\nkey = "SHOP"\n', encoding="utf-8")
    (roles / "dev.md").write_text("Use tabs.\n", encoding="utf-8")
    assert load(tmp_path).notes == {Role.DEV: "Use tabs."}
    (roles / "boss.md").write_text("?", encoding="utf-8")
    with pytest.raises(ConfigError, match="there is no such role"):
        load(tmp_path)
    (roles / "boss.md").unlink()
    (roles / "dev.md").write_text("x" * 5000, encoding="utf-8")
    with pytest.raises(ConfigError, match="more than"):
        load(tmp_path)
