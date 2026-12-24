from pathlib import Path

import pytest

from afk.config.project import ConfigError, parse
from afk.engine.wiki import MOST, pages, pages_for, problems
from tests.engine.test_loop import ticket


def write(folder: Path, name: str, text: str) -> None:
    (folder / name).write_text(text, encoding="utf-8")


def test_an_agent_gets_only_the_pages_for_its_files(tmp_path: Path) -> None:
    write(tmp_path, "prices.md", "# Prices\nFiles: `src/shop/*`, docs/prices.md\nIn cents.")
    write(tmp_path, "other.md", "# Other\nFiles: src/mail/*")
    write(tmp_path, "long.md", "Files: src/*\n" + "x" * MOST)
    write(tmp_path, "none.md", "# Nobody knows")
    found = pages_for(tmp_path, ticket(1, files=("src/shop/a.py",)))
    assert [p.path.name for p in found] == ["prices.md"]
    assert pages_for(tmp_path, ticket(1, files=())) == []
    assert pages(tmp_path / "missing") == []


def test_a_page_from_outside_the_folder_is_left_out(tmp_path: Path) -> None:
    write(tmp_path, "secret.md", "Files: *")
    (tmp_path / "wiki").mkdir()
    (tmp_path / "wiki" / "link.md").symlink_to(tmp_path / "secret.md")
    assert pages(tmp_path / "wiki") == []


def test_what_is_out_of_date_is_named(tmp_path: Path) -> None:
    write(tmp_path, "good.md", "Files: src/a.py\n[b](b.md) [web](https://example.org)")
    write(tmp_path, "b.md", "Files: src/gone.py\n[c](c.md)")
    write(tmp_path, "none.md", "# Nobody knows")
    found = [(p.path.name, text) for p, text in problems(tmp_path, ["src/a.py"])]
    assert [name for name, _ in found] == ["b.md", "b.md", "none.md"]
    assert "src/gone.py" in found[0][1]
    assert "c.md" in found[1][1]


@pytest.mark.parametrize("folder", ["/etc", "../private", "~/notes", 3])
def test_the_wiki_lies_in_the_repository(folder: object) -> None:
    with pytest.raises(ConfigError, match="wiki"):
        parse({"project": {"key": "SHOP", "wiki": folder}})
