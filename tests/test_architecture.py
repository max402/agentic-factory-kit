"""Which part may use what. A part without an entry here fails, so each new one is a decision."""

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

PACKAGE = Path(__file__).parent.parent / "src" / "afk"

# Part of afk -> the other parts it may import.
MAY_IMPORT: dict[str, set[str]] = {
    "domain": set(),
    "config": {"domain"},
    "board": {"domain"},
    "forge": {"board", "config", "domain"},
    "machine": set(),
    "providers": {"config", "domain", "machine"},
    "workspace": set(),
    "engine": {"board", "config", "domain", "machine", "providers", "workspace"},
    "web": {"board", "domain", "engine"},
    "cli": {
        "board", "config", "domain", "engine", "forge", "machine", "providers", "web", "workspace",
    },
}  # fmt: skip
# What the domain may take from the standard library: nothing that reads a file, a clock, the
# network, the environment or chance.
PURE = {
    "collections",
    "dataclasses",
    "enum",
    "fnmatch",
    "functools",
    "itertools",
    "math",
    "re",
    "typing",
}
IMPURE_CALLS = {"open", "print", "input", "exec", "eval", "__import__", "breakpoint"}
# Module -> the only parts that may use it.
RESERVED = {
    "sqlite3": {"board"},
    "http": {"forge", "providers", "web"},
    "urllib": {"forge", "providers", "web"},
    "socket": {"web"},
    "subprocess": {"engine", "forge", "machine", "providers", "qa", "workspace"},
}
# Vendors, models and agents belong to the adapters in `providers`.
NAMES = re.compile(
    r"\b(claude|anthropic|opus|sonnet|haiku|codex|openai|gpt|grok|xai|gemini|qwen\d*|flash)\b",
    re.IGNORECASE,
)

FILES = sorted(PACKAGE.rglob("*.py"))


def part(path: Path) -> str:
    inside = path.relative_to(PACKAGE).parts
    return inside[0] if len(inside) > 1 else ""


def imports(path: Path) -> Iterator[str]:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (name.name for name in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path}: write imports in full"
            assert node.module is not None
            # `from afk import board` names the part only in the list of names.
            yield from (
                [f"afk.{name.name}" for name in node.names]
                if node.module == "afk"
                else [node.module]
            )


def ids(path: Path) -> str:
    return str(path.relative_to(PACKAGE))


@pytest.mark.parametrize("path", FILES, ids=ids)
def test_imports_follow_the_layers(path: Path) -> None:
    here = part(path)
    if not here:
        assert path.name == "__init__.py", "code belongs into a part of the package"
        assert not list(imports(path))
        return
    assert here in MAY_IMPORT, f"decide what {here} may import"
    for module in imports(path):
        top, _, rest = module.partition(".")
        if top == "afk":
            other = rest.partition(".")[0]
            assert other == here or other in MAY_IMPORT[here], f"{here} imports {module}"
        else:
            assert here in RESERVED.get(top, {here}), f"{here} imports {module}"
            assert here != "domain" or top in PURE, f"domain imports {module}"


@pytest.mark.parametrize("path", [p for p in FILES if part(p) == "domain"], ids=ids)
def test_the_domain_does_no_input_or_output(path: Path) -> None:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in IMPURE_CALLS, f"line {node.lineno} calls {node.func.id}"


def test_no_vendor_model_or_agent_is_named_outside_the_adapters() -> None:
    for path in PACKAGE.rglob("*"):
        if path.is_file() and path.suffix != ".pyc" and part(path) != "providers":
            found = NAMES.search(path.read_text(encoding="utf-8"))
            assert not found, f"{path.relative_to(PACKAGE)} names {found and found.group()}"
