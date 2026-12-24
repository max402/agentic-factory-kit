"""Looks every few hours whether something goes wrong again and again, and collects lessons.

The signs come from fixed rules. The analyst is asked only when there is something new, and says for
each sign whether to ignore it, watch it or make a ticket of it. Everything is written on the board
as events of the tickets it is about.
"""

import fnmatch
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from afk.board.store import Board, Entry
from afk.domain.lifecycle import FINISHED, Role, State
from afk.domain.tickets import Ticket
from afk.engine import answers, prompts
from afk.engine.cost import RAN, used
from afk.engine.crew import Done, Task
from afk.engine.signals import Signal, signals
from afk.machine.processes import end_left_over
from afk.providers.tool import Outcome

MARK = "health"
SIGN = "sign"
HELPED = "helped"
WEEK = 7 * 86400.0
PROPOSED, JUDGED = "lesson", "lesson_judged"
MOST_TICKETS = 3  # a day
MOST_LESSONS, LONGEST = 10, 300  # for one agent; characters of one lesson
FIRST = 600.0  # seconds after the start, so that restarts do not ask each time
AGAIN = 1800.0  # seconds, after a look that came to nothing
CAUSES = {"afk", "agent", "project", "outside"}
VERDICTS = {"ignore", "watch", "ticket"}

# Title and story of a fault of afk itself -> where the ticket went. Empty: nowhere.
type Improve = Callable[[str, str], str]
type Beside = Callable[[Callable[[], Done]], Future[Done]]


class Starter(Protocol):
    def start(self, task: Task, picked: Callable[[], None] = ...) -> Done: ...


@dataclass(frozen=True)
class Lesson:
    number: int
    ticket: int
    text: str
    files: tuple[str, ...] = ()
    kept: bool | None = None  # None: nobody has judged it


def all_lessons(board: Board) -> list[Lesson]:
    found = [
        Lesson(i, e.ticket, str(e.detail["text"]))
        for i, e in enumerate(board.noted(PROPOSED), start=1)
    ]
    for e in board.noted(JUDGED):
        i = int(str(e.detail["number"])) - 1
        files = e.detail.get("files")
        patterns = tuple(map(str, files)) if isinstance(files, list) else ()
        text = str(e.detail.get("text") or found[i].text)
        found[i] = Lesson(i + 1, found[i].ticket, text, patterns, bool(e.detail["keep"]))
    return found


def lessons_for(board: Board, ticket: Ticket) -> list[str]:
    """The newest first, those for the ticket's files before those for everything."""
    kept = [x for x in reversed(all_lessons(board)) if x.kept]
    near = [
        x for x in kept if any(fnmatch.fnmatch(f, p) for f in ticket.files for p in x.files)
    ]  # fmt: skip
    return [x.text for x in (*near, *(x for x in kept if not x.files))][:MOST_LESSONS]


def propose(board: Board, number: int, who: str, reply: str) -> None:
    """Takes a lesson out of any agent's answer, if it has one."""
    try:
        said = answers.last_object(reply).get("lesson")
    except answers.BadAnswerError:
        return
    text = " ".join(said.split()) if isinstance(said, str) else ""
    if text and len(text) <= LONGEST and text not in {x.text for x in all_lessons(board)}:
        board.note(number, who, PROPOSED, text, {"text": text})


def judge(board: Board, number: int, who: str, *, keep: bool) -> str:
    known = all_lessons(board)
    if not 1 <= number <= len(known):
        raise ValueError(f"there is no lesson {number}")
    old = known[number - 1]
    detail = {"number": number, "keep": keep, "text": old.text, "files": list(old.files)}
    board.note(old.ticket, who, JUDGED, old.text, detail)
    return old.text


@dataclass
class Health:
    board: Board
    crew: Starter
    folder: Path  # where the analyst may read the code
    logs: Path
    clock: Callable[[], float]
    running: Path | None = None  # the logs of the analyst that is asked now
    _next: float | None = None
    _asked: tuple[list[Signal], list[Lesson], int, Future[Done]] | None = None

    def look(self, hours: float, beside: Beside, improve: Improve) -> list[str]:
        """Asked in every round. Returns what is new for the log."""
        if self._asked:
            return self._take_in(improve) if self._asked[3].done() else []
        if self._next is None:
            self._next = self.clock() + FIRST
        if not hours or self.clock() < self._next:
            return []
        self._next = self.clock() + hours * 3600
        helped = self._what_helped()
        signs, until = self.new_signs()
        proposed = [x for x in all_lessons(self.board) if x.kept is None]
        if not signs and not proposed:
            self.board.set_mark(MARK, until)
            return helped
        prompt = prompts.health(
            [_sign_words(i, s) for i, s in enumerate(signs, start=1)],
            [f"{x.number}. {x.text}" for x in proposed],
            [x.text for x in all_lessons(self.board) if x.kept],
        )
        logs = self.logs / f"health-{self.clock():.0f}"
        task = Task(Role.ANALYST, prompt, self.folder, 1, (), logs)
        self._asked = signs, proposed, until, beside(lambda: self.crew.start(task))
        self.running = logs
        return helped

    def new_signs(self) -> tuple[list[Signal], int]:
        """Those that nobody has judged, that are watched, or that came back after their ticket."""
        after = self.board.mark(MARK)
        _, until = self.board.news(after)
        last: dict[object, Entry] = {}
        for e in self.board.noted(SIGN):
            last[e.detail["fingerprint"]] = e
        tickets = self.board.tickets()

        def is_new(sign: Signal) -> bool:
            if not (before := last.get(sign.fingerprint)):
                return True
            made = before.detail.get("made")
            over = isinstance(made, int) and tickets[made].state in FINISHED
            return before.detail["verdict"] == "watch" or over

        return [s for s in signals(self.board, after, self.clock()) if is_new(s)], until

    def end(self) -> None:
        """The analyst is asked again later. Nothing is lost."""
        if self.running and self._asked and not self._asked[3].done():
            with suppress(OSError):
                end_left_over(self.running)

    def _what_helped(self) -> list[str]:
        """A week after its ticket is done, a trouble that stayed away counts as solved."""
        ended = {
            e.ticket: e
            for e in self.board.noted("moved")
            if isinstance(s := e.detail.get("state"), list) and s[-1] == State.DONE
        }
        said = {e.detail["fingerprint"] for e in self.board.noted(HELPED)}
        found = list[str]()
        for e in self.board.noted(SIGN):
            made, mark = e.detail.get("made"), e.detail["fingerprint"]
            end = ended.get(made) if isinstance(made, int) else None
            if mark in said or not end or self._age(end) < WEEK:
                continue
            if any(s.fingerprint == mark for s in signals(self.board, end.number, self.clock())):
                continue  # it came back, and is judged again
            said.add(mark)
            why = f"it has not come back in the week after ticket {made}"
            self.board.note(e.ticket, "afk", HELPED, why, {"fingerprint": mark})
            found.append(f"{e.detail['sign']}: {why}")
        return found

    def _age(self, entry: Entry) -> float:
        return self.clock() - datetime.fromisoformat(entry.at).timestamp()

    def _take_in(self, improve: Improve) -> list[str]:
        assert self._asked  # noqa: S101
        signs, proposed, until, future = self._asked
        self._asked = self.running = None
        try:
            done = future.result()
            if done.reply.outcome is not Outcome.OK:
                raise answers.BadAnswerError(done.reply.error or done.reply.outcome)  # noqa: TRY301
            said = read_health(done.reply.text, len(signs), [x.number for x in proposed])
        except Exception as error:  # noqa: BLE001  the look is repeated, the tickets go on
            self._next = self.clock() + AGAIN
            return [f"health check came to nothing: {error}"]
        with self.board.write():
            about = signs[0].tickets[0] if signs else proposed[0].ticket
            self.board.note(about, done.agent.name, RAN, "", used(Role.ANALYST, done))
            words = [self._judged(s, a, done, improve) for s, a in zip(signs, said[0], strict=True)]
            for lesson, a in zip(proposed, said[1], strict=True):
                detail = {"number": lesson.number, "keep": a["keep"], "text": a["text"]}
                files = {"files": a["files"]}
                self.board.note(lesson.ticket, done.agent.name, JUDGED, a["text"], detail | files)
            self.board.set_mark(MARK, until)
        return words

    def _judged(self, sign: Signal, answer: Mapping[str, Any], done: Done, improve: Improve) -> str:
        verdict, where = answer["verdict"], ""
        about, made = sign.tickets[0], None
        if verdict == "ticket" and self._made_today() >= MOST_TICKETS:
            verdict = "watch"  # it is asked again
        if verdict == "ticket" and answer["cause"] in {"afk", "agent"}:
            where = improve(answer["title"], answer["story"])
        elif verdict == "ticket":
            idea = Ticket(0, answer["title"], story=answer["story"], discovered_from=about)
            made = self.board.add(idea, done.agent.name, "the health check found it")
            where = f"ticket {made}"
        detail = {
            "fingerprint": sign.fingerprint, "verdict": verdict, "cause": answer["cause"],
            "sign": sign.text, "made": made, "where": where, "title": answer["title"],
        }  # fmt: skip
        self.board.note(about, done.agent.name, SIGN, answer["why"], detail)
        return f"{sign.text}: {verdict}{f', {where}' if where else ''}. {answer['why']}"

    def _made_today(self) -> int:
        day = self.clock() - 86400
        return sum(
            e.detail["verdict"] == "ticket" and datetime.fromisoformat(e.at).timestamp() > day
            for e in self.board.noted(SIGN)
        )


def _sign_words(number: int, sign: Signal) -> str:
    evidence = "\n".join(f"   {e}" for e in sign.evidence)
    tickets = ", ".join(map(str, sign.tickets[:10]))
    return f"{number}. {sign.text} (tickets {tickets})\n{evidence}".rstrip()


def read_health(
    text: str, signs: int, lessons: Sequence[int]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    data = answers.last_object(text)
    judged, kept = _by_number(data, "signs"), _by_number(data, "lessons")
    if set(judged) != set(range(1, signs + 1)) or set(kept) != set(lessons):
        raise answers.BadAnswerError("every sign and every lesson has to be there exactly once")
    for a in judged.values():
        if a.get("cause") not in CAUSES or a.get("verdict") not in VERDICTS:
            raise answers.BadAnswerError("a sign has an unknown cause or verdict")
        for name in ("why", "title", "story"):
            a[name] = str(a.get(name) or "").strip()
        if a["verdict"] == "ticket" and not (a["title"] and a["story"]):
            raise answers.BadAnswerError("a ticket needs a title and a story")
    for a in kept.values():
        a["text"], a["keep"] = str(a.get("text") or "").strip(), a.get("keep") is True
        files = a.get("files")
        a["files"] = [f for f in files if isinstance(f, str)] if isinstance(files, list) else []
        if a["keep"] and not 0 < len(a["text"]) <= LONGEST:
            raise answers.BadAnswerError("a lesson is one short sentence")
    return [judged[i] for i in sorted(judged)], [kept[i] for i in lessons]


def _by_number(data: Mapping[str, Any], name: str) -> dict[int, dict[str, Any]]:
    found = data.get(name) or []
    if not isinstance(found, list) or not all(isinstance(a, dict) for a in found):
        raise answers.BadAnswerError(f"{name} must be a list")
    out = {a["number"]: dict(a) for a in found if isinstance(a.get("number"), int)}
    if len(out) != len(found):
        raise answers.BadAnswerError(f"{name}: a number is missing or there twice")
    return out
