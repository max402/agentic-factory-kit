"""How much of each plan is used: read shortly before each start and remembered for all projects."""

import fcntl
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from afk.config.machine import Provider
from afk.domain.staffing import Offer, Window, offer
from afk.providers.catalog import tool_of
from afk.providers.tool import ToolError, environment

FRESH = 15.0  # seconds a reading counts as current
MISSES = 3  # failed readings in a row that end a run
FULL = 97.0  # percent; the usage page lags behind
PAUSE = 3600.0  # after a limit without a time of reset


@dataclass(frozen=True)
class Reading:
    windows: tuple[Window, ...] = ()
    unknown: str = ""  # why it could not be read
    pause: float = 0  # nothing starts before this moment, because a run met the limit
    models: Mapping[str, float] = field(default_factory=dict)  # the same for one model each

    def offer(self, provider: Provider, model: str, now: float) -> Offer:
        if max(self.pause, self.models.get(model, 0)) > now:
            return Offer(0, "a run met the limit of the plan")
        if self.unknown:
            # An account may go on for money when its plan is used up, and afk never pays.
            return Offer(0, f"usage unknown, and it could cost money: {self.unknown}")
        return offer(self.windows, model, now, provider.keep_free)


class Meter:
    def __init__(self, folder: Path, env: Mapping[str, str], clock: Callable[[], float]) -> None:
        self.folder, self.env, self.clock = folder, env, clock

    def read(self, provider: Provider) -> Reading:
        """Never raises for a plan that cannot be read: the reading says why."""
        if provider.url:
            return Reading()  # an own server has slots, not a plan
        now = self.clock()
        with self._saved(provider.name) as saved:
            if not 0 <= now - saved.get("at", -FRESH) < FRESH:
                saved.update(self._ask(provider, now), at=now)
                self._end_pause(saved, now)
            windows = tuple(Window(**w) for w in saved.get("windows", ()))
            return Reading(
                windows, saved.get("unknown", ""), saved.get("pause", 0), saved.get("models", {})
            )

    def watch(self, provider: Provider, model: str) -> Callable[[], str]:
        """Asked again and again during a run: why it must stop, or nothing."""
        misses = 0

        def used_up() -> str:
            nonlocal misses
            reading = self.read(provider)
            misses = misses + 1 if reading.unknown else 0
            if 0 < misses < MISSES:  # one failed question should not cost a long run
                return ""
            return reading.offer(provider, model, self.clock()).blocked

        return used_up

    def limit_met(self, provider: Provider, resets_at: float | None, model: str = "") -> None:
        now = self.clock()
        with self._saved(provider.name) as saved:
            later = resets_at if resets_at and resets_at > now else now + PAUSE
            saved.update(self._ask(provider, now))
            if _only_of(model, [Window(**w) for w in saved["windows"]]):
                saved["models"] = saved.get("models", {}) | {model: later}
                return
            saved.update(pause=max(later, saved.get("pause", 0)), seen_full=False)
            saved.pop("at", None)

    def _ask(self, provider: Provider, now: float) -> dict[str, Any]:
        try:
            tool = tool_of(provider)
            windows = tool.usage(environment(tool, provider, self.env), now)
        except (ToolError, ValueError, KeyError, TypeError, AttributeError) as error:
            # A tool that changed its answer must not stop the others.
            return {"windows": [], "unknown": str(error) or type(error).__name__}
        return {"windows": [asdict(w) for w in windows], "unknown": ""}

    @staticmethod
    def _end_pause(saved: dict[str, Any], now: float) -> None:
        """Earlier than planned, if the usage was seen full and has room again.

        Without having seen it full, the reading does not show the limit that was met, and the
        same run would fail again and again.
        """
        if saved.get("unknown"):
            return
        full = any(w["used"] >= 100 for w in saved["windows"])
        if saved.get("pause", 0) > now and saved.get("seen_full") and not full:
            saved["pause"] = 0
        saved["seen_full"] = full

    @contextmanager
    def _saved(self, name: str) -> Iterator[dict[str, Any]]:
        self.folder.mkdir(parents=True, exist_ok=True)
        with (self.folder / f"{name}.json").open("a+", encoding="utf-8") as file:
            fcntl.flock(file, fcntl.LOCK_EX)  # others wait for this reading and then use it
            file.seek(0)
            try:
                saved = json.loads(file.read() or "{}")
            except ValueError:
                saved = {}
            yield saved
            file.seek(0)
            file.truncate()
            json.dump(saved, file)


def _only_of(model: str, windows: Sequence[Window]) -> bool:
    """The model has a limit of its own that is full, and the plan has room for the others."""
    own = [w.used for w in windows if w.model and w.model.lower() in model.lower()]
    common = [w.used for w in windows if not w.model]
    return max(own, default=0) >= FULL > max(common, default=100)
