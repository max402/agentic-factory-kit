"""How each tool starts, answers and shows its usage. The answers are shortened real ones."""

import json
import os
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from afk.config.machine import Provider
from afk.domain.staffing import Window
from afk.providers import tool as tools
from afk.providers.catalog import TOOLS, tool_of
from afk.providers.tool import Job, Outcome, Reply, ToolError, environment, run, served
from tests.fakes import install, model_server

NOW = datetime(2026, 12, 24, 0, 30, tzinfo=UTC).timestamp()
DAY = 86400


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setattr(tools, "PLACES", ())
    (tmp_path / "home").mkdir()
    return {
        "HOME": str(tmp_path / "home"),
        "PATH": f"{tmp_path / 'bin'}{os.pathsep}/usr/bin{os.pathsep}/bin",
        "GH_TOKEN": "made-up",
        "SSH_AUTH_SOCK": "/made/up",
        "ANTHROPIC_API_KEY": "made-up",
        "XAI_API_KEY": "made-up",
        "GROK_HOME": "/made/up",
    }


def a_job(tmp_path: Path, **changes: Any) -> Job:  # noqa: ANN401
    folder = tmp_path / "work"
    folder.mkdir(exist_ok=True)
    return replace(Job("Hi", "m", folder, tmp_path / "l"), **changes)


def seen(job: Job) -> dict[str, Any]:
    first = (job.logs / "events.jsonl").read_text(encoding="utf-8").splitlines()[0]
    return dict(json.loads(first)["seen"])


GOOD: dict[str, list[dict[str, Any]]] = {
    "claude": [
        {
            "type": "result",
            "is_error": False,
            "result": "done",
            "usage": {"input_tokens": 1, "cache_read_input_tokens": 9, "output_tokens": 5},
        }
    ],
    "codex": [
        {"type": "item.completed", "item": {"type": "agent_message", "text": "first"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
        {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}},
    ],
    "grok": [
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "first"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}]}},
        {
            "type": "result",
            "is_error": False,
            "result": "firstdone",
            "usage": {"inputTokens": 1, "cacheReadTokens": 9, "outputTokens": 5},
        },
    ],
}


@pytest.mark.parametrize("name", TOOLS)
@pytest.mark.parametrize("writes", [False, True])
def test_an_agent_starts_without_the_owners_sign_ins(
    tmp_path: Path, env: dict[str, str], name: str, writes: bool
) -> None:
    install(tmp_path / "bin", name, {"events": GOOD[name]})
    job = a_job(tmp_path, effort="high", writes=writes)
    cached = None if name == "codex" else 9
    assert run(TOOLS[name], Provider(name, name), job, env) == Reply(
        Outcome.OK, "done", input_tokens=10, output_tokens=5, cached_tokens=cached
    )
    got = seen(job)
    assert got["prompt"] == "Hi"
    assert got["cwd"] == str(job.folder.resolve())
    assert "Hi" not in got["args"]
    child = got["env"]
    assert not {"GH_TOKEN", "SSH_AUTH_SOCK", "ANTHROPIC_API_KEY", "XAI_API_KEY"} & child.keys()
    assert ("GROK_HOME" in child) == (name == "grok")
    assert list(Path(child["GH_CONFIG_DIR"]).iterdir()) == []
    assert (child["GIT_CONFIG_KEY_0"], child["GIT_CONFIG_VALUE_0"]) == ("credential.helper", "")
    words = " ".join(got["args"])
    can_write = {
        "claude": "acceptEdits" in words and "Bash" in words,
        "codex": '":workspace"' in words,
        "grok": "Write" in words or "Shell" in words,
    }
    assert can_write[name] == (writes and TOOLS[name].can_write)


@pytest.mark.parametrize(
    ("name", "event", "expected"),
    [
        (
            "claude",
            {"type": "result", "is_error": True, "result": "You've hit your weekly limit"},
            Outcome.LIMIT,
        ),
        (
            "claude",
            {"type": "result", "is_error": True, "result": "Overloaded", "api_error_status": 529},
            Outcome.UNAVAILABLE,
        ),
        ("claude", {"type": "result", "is_error": True, "subtype": "error"}, Outcome.FAILED),
        (
            "codex",
            {"type": "turn.failed", "error": {"message": "You've hit your usage limit."}},
            Outcome.LIMIT,
        ),
        ("codex", {"type": "error", "message": "stream disconnected"}, Outcome.UNAVAILABLE),
        ("codex", {"type": "error", "message": "bad model"}, Outcome.FAILED),
        ("codex", {"type": "error", "message": "429 Too Many Requests"}, Outcome.UNAVAILABLE),
        (
            "claude",
            {"type": "result", "is_error": True, "api_error_status": 429, "result": "API Error"},
            Outcome.UNAVAILABLE,
        ),
        (
            "claude",
            {"type": "result", "is_error": True, "result": "Request timed out"},
            Outcome.UNAVAILABLE,
        ),
        ("grok", {"type": "error", "message": "429 Too many requests"}, Outcome.LIMIT),
        ("grok", {"type": "error", "message": "connect failed"}, Outcome.UNAVAILABLE),
        ("grok", {"type": "result", "is_error": True, "result": "no"}, Outcome.FAILED),
    ],
)
def test_what_went_wrong_is_told_apart(name: str, event: Any, expected: Outcome) -> None:  # noqa: ANN401
    assert TOOLS[name].reply([event]).outcome is expected


def test_a_limit_comes_with_its_reset() -> None:
    limit = {"status": "rejected", "resetsAt": 1798120800}
    events: list[dict[str, Any]] = [
        {"type": "rate_limit_event", "rate_limit_info": limit},
        {"type": "result", "is_error": True, "result": "no"},
    ]
    got = TOOLS["claude"].reply(events)
    assert (got.outcome, got.resets_at) == (Outcome.LIMIT, 1798120800)


@pytest.mark.parametrize("name", TOOLS)
def test_an_agent_without_a_result_failed(tmp_path: Path, env: dict[str, str], name: str) -> None:
    install(tmp_path / "bin", name, {"stderr": "it broke", "code": 1})
    got = run(TOOLS[name], Provider(name, name), a_job(tmp_path), env)
    assert (got.outcome, got.error) == (Outcome.FAILED, "it broke")


def test_a_missing_tool_is_unavailable(tmp_path: Path, env: dict[str, str]) -> None:
    got = run(TOOLS["codex"], Provider("codex", "codex"), a_job(tmp_path), env)
    assert got == Reply(Outcome.UNAVAILABLE, error="codex is not installed")


@pytest.mark.parametrize(("limit", "says"), [("total", "after 1 s"), ("silent", "without output")])
def test_an_agent_that_takes_too_long_is_stopped(
    tmp_path: Path, env: dict[str, str], limit: str, says: str
) -> None:
    install(tmp_path / "bin", "claude", {"events": GOOD["claude"], "sleep": 60})
    start = time.monotonic()
    got = run(TOOLS["claude"], Provider("claude", "claude"), a_job(tmp_path, **{limit: 1}), env)
    assert got.outcome is Outcome.TIMEOUT
    assert says in got.error
    assert time.monotonic() - start < 20


def test_a_run_stops_when_the_plan_is_used_up(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tools, "WATCH", 0.3)
    install(tmp_path / "bin", "codex", {"events": GOOD["codex"], "sleep": 60})
    asked = iter(["", "weekly limit"])
    job = a_job(tmp_path)
    got = run(TOOLS["codex"], Provider("codex", "codex"), job, env, lambda: next(asked))
    assert (got.outcome, got.error) == (Outcome.LIMIT, "stopped: weekly limit")


def test_a_run_stops_as_soon_as_it_costs_money(tmp_path: Path, env: dict[str, str]) -> None:
    paid = {"type": "rate_limit_event", "rate_limit_info": {"isUsingOverage": True}}
    install(tmp_path / "bin", "claude", {"first": [paid], "sleep": 60})
    start = time.monotonic()
    got = run(TOOLS["claude"], Provider("claude", "claude"), a_job(tmp_path), env)
    assert (got.outcome, got.error) == (Outcome.LIMIT, "stopped: it went on for money")
    assert time.monotonic() - start < 20


# ------------------------------------------------------------------------------- usage

PAGE = """You are currently using your subscription

Current session: 57% used · 2h 50m of 5h · resets Dec 24 at 3:30am (Europe/Berlin)
Current week (all models): 25.5% used · day 7 of 7 · resets Jan 2 at 3pm (Europe/Berlin)
Current week (Big): 80% used
"""


def test_the_usage_page(tmp_path: Path, env: dict[str, str]) -> None:
    install(tmp_path / "bin", "claude", {"asks": {"/usage": json.dumps({"result": PAGE})}})
    claude = TOOLS["claude"]
    child = environment(claude, Provider("claude", "claude"), env)
    assert claude.usage(child, NOW) == [
        Window("5 hour", 57, datetime(2026, 12, 24, 2, 30, tzinfo=UTC).timestamp(), 5 * 3600),
        Window("weekly", 25.5, datetime(2027, 1, 2, 14, tzinfo=UTC).timestamp(), 7 * DAY),
        Window("weekly Big", 80, None, 7 * DAY, "Big"),
    ]


def test_the_usage_from_the_tools_own_server(tmp_path: Path, env: dict[str, str]) -> None:
    limits = {
        "primary": {"usedPercent": 3, "windowDurationMins": 300, "resetsAt": 5},
        "secondary": {"usedPercent": 100, "windowDurationMins": 10080, "resetsAt": 9},
        "rateLimitReachedType": "weekly",
    }
    listed = [{"id": "big", "supportedReasoningEfforts": [{"reasoningEffort": "low"}]}]
    server = {
        "account/rateLimits/read": {"rateLimitsByLimitId": {"codex": limits}},
        "model/list": {"data": listed},
    }
    install(tmp_path / "bin", "codex", {"server": server})
    codex = TOOLS["codex"]
    child = environment(codex, Provider("codex", "codex"), env)
    assert codex.usage(child, NOW) == [
        Window("5 hour", 3, 5, 5 * 3600),
        Window("weekly", 100, 9, 7 * DAY),
        Window("plan", 100, 9),
    ]
    assert codex.models(child) == {"big": ("low",)}


def test_the_usage_as_json(tmp_path: Path, env: dict[str, str]) -> None:
    usage = {"status": "ok", "period": "weekly", "usedPercent": 41.3}
    usage |= {"resetsAt": "2026-12-29T14:39:50Z"}
    page = "Available models:\n  - default\n  * big (default)\n"
    install(tmp_path / "bin", "grok", {"asks": {"usage": json.dumps(usage), "models": page}})
    grok = TOOLS["grok"]
    child = environment(grok, Provider("grok", "grok"), env)
    resets = datetime(2026, 12, 29, 14, 39, 50, tzinfo=UTC).timestamp()
    assert grok.usage(child, NOW) == [Window("weekly", 41.3, resets, 7 * DAY)]
    assert grok.models(child) == {"default": (), "big": ()}


@pytest.mark.parametrize(
    ("name", "play"),
    [
        ("claude", {"asks": {"/usage": '{"result": "a new layout"}'}}),
        ("claude", {"asks": {"/usage": "no JSON"}}),
        ("codex", {"server": {}}),
        ("grok", {"asks": {"usage": '{"partialFailure": "away"}'}}),
        ("grok", {"asks": {"usage": "signed out"}, "ask_code": 1}),
    ],
)
def test_a_usage_that_cannot_be_read_is_an_error(
    tmp_path: Path, env: dict[str, str], name: str, play: dict[str, object]
) -> None:
    install(tmp_path / "bin", name, play)
    with pytest.raises(ToolError):
        TOOLS[name].usage(environment(TOOLS[name], Provider(name, name), env), NOW)


# ------------------------------------------------------------------------- model servers


def test_a_model_server_gets_only_its_own_key(tmp_path: Path, env: dict[str, str]) -> None:
    install(tmp_path / "bin", "claude", {"events": GOOD["claude"]})
    key = tmp_path / "key"
    key.write_text("made-up-key", encoding="utf-8")
    key.chmod(0o600)
    models: list[dict[str, object]] = [
        {"id": "small", "max_model_len": 5000, "reasoning": {"efforts": ["low"]}},
        {"id": "bare"},
    ]
    with model_server(models, "made-up-key") as url:
        attic = Provider("attic", "claude", url, str(key))
        assert served(attic) == {"small": tools.Served(5000, ("low",)), "bare": tools.Served()}
        job = a_job(tmp_path)
        assert run(tool_of(attic), attic, job, env).outcome is Outcome.OK
        with pytest.raises(ToolError, match="refuses the key"):
            served(Provider("attic", "claude", url))
    child = seen(job)["env"]
    assert child["ANTHROPIC_BASE_URL"] == url
    assert child["ANTHROPIC_AUTH_TOKEN"] == "made-up-key"  # noqa: S105
    assert child["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "5000"
    assert child["CLAUDE_CONFIG_DIR"].startswith(str(job.logs))
    # The server is gone now.
    assert run(tool_of(attic), attic, job, env).outcome is Outcome.UNAVAILABLE


def test_only_one_tool_can_use_a_model_server(tmp_path: Path, env: dict[str, str]) -> None:
    with model_server([]) as url, pytest.raises(ToolError, match="own sign-in"):
        environment(TOOLS["codex"], Provider("attic", "codex", url), env)
    with pytest.raises(ToolError, match="unknown tool"):
        tool_of(Provider("attic", "attic"))
    assert not list(tmp_path.glob("l/*"))
