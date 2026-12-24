"""Takes the tickets from `ready` to `done`.

The board holds everything, so the loop can end at any moment and go on later. Agents, checks and
git run in threads; only the loop itself writes to the board. There is one loop for each project,
held by a lock of the system, so a step that is open when it starts was left by one that died.
"""

import json
import time
import traceback
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from threading import Event as Signal
from typing import Protocol

from afk.board.form import from_data
from afk.board.history import event_from_data
from afk.board.store import HISTORY, Board, Decision, Entry, OpenStep, why_not_ready
from afk.config.project import Project, QaProfile
from afk.domain.base import BaseCi
from afk.domain.history import (
    AfkDecided,
    ArchitectReviewed,
    BaseConflict,
    BranchMoved,
    Ci,
    Event,
    Grant,
    QaRan,
    QaResult,
    Reviewed,
    Senior,
    SeniorMoved,
    Worked,
    add_up,
)
from afk.domain.lanes import lane_for_change
from afk.domain.lifecycle import ELSEWHERE, FINISHED, Role, State, after_work
from afk.domain.planner import (
    CANNOT_UNDO,
    Action,
    Situation,
    Step,
    Waiting,
    next_step,
    senior_available,
)
from afk.domain.priority import open_blockers, queue_key, settle_priorities, waits_for
from afk.domain.proofs import lacks_only_proofs, proof_problems, required_profiles
from afk.domain.review import (
    Status,
    Verdict,
    Word,
    blocks_anyway,
    dropped_causes,
    judge,
    keep_weight,
)
from afk.domain.review import answer_problems as problems_of
from afk.domain.staffing import Candidate, for_level, independent
from afk.domain.tickets import Criterion, Kind, Lane, Method, Ticket
from afk.domain.undo import Act, Place, Undo, why_not, why_not_merge
from afk.engine import answers, prompts
from afk.engine.base import MERGED, BaseBranch
from afk.engine.checks import Checked
from afk.engine.cost import RAN, WASTED, used
from afk.engine.crew import Done, Nobody, Task
from afk.engine.health import Health, Improve, lessons_for, propose
from afk.engine.report import SPLIT, UNPROVEN
from afk.engine.wiki import pages_for
from afk.machine.processes import AGENT, end_left_over, goes_on
from afk.providers.tool import Outcome, Reply
from afk.workspace.git import Workspace

WHO = "afk"
CHECKED = "checked"  # board events that are no part of the history
REFRESHED = "refreshed"  # got the repaired base branch, once for each commit
WITHDRAWN = "withdrawn"  # its pull request is closed
UNPROVABLE = "unprovable"  # a ticket that needs more than proofs to be ready
SHOWN = 3000  # characters of what QA saw
MOST_DEFECTS = 3  # of one run
AWAY = (60, 300, 900, 3600)  # seconds until the next try when something cannot be reached
AFTER_MERGE = 2 * 3600.0  # until a run on the merge commit is missed
LATER = 30.0  # until CI is asked again
LOOK_AT_BASE = 60.0  # seconds between two looks at the CI of the base branch
ASK_AGAIN = 300.0  # until a pull request that could not be closed is tried again
NOBODY = 60.0  # until somebody may have room
WORDS = {
    Action.WAIT: "checks",
    Action.RUN_QA: "QA",
    Action.VERIFY: "look after the merge",
    Action.SHAPE: "work it out",
    Action.SENIOR_ATTEMPT: "senior attempt",
    Action.ARCHITECT_REVIEW: "architect's review",
    Action.ASK_OWNER: "asks the owner",
    Action.DECIDE: "decision",
}
CHOICES = {
    Grant.SEND_BACK.value: "one more repair",
    Grant.FRESH_BUDGET.value: "new reviews",
    Grant.GO_ON.value: "go on",
    "drop": "drop the ticket",
    "split": "smaller tickets take its place",
}
MOST_TRIES = 3  # in a row that came to nothing
LAST_TRY = 6  # then the ticket is put aside, whatever the step was
LEFT_OVER = "left-over.patch"
NOT_KEPT = {Action.RUN_QA, Action.VERIFY}  # more than an agent, so a restart repeats them
WRITING = {Action.BUILD, Action.REPAIR, Action.SENIOR_ATTEMPT}
# Closer to done goes first.
CLOSENESS = [
    Action.VERIFY, Action.MERGE, Action.WAIT, Action.SENIOR_ATTEMPT, Action.REPAIR,
    Action.ARCHITECT_REVIEW, Action.REVIEW, Action.DECIDE, Action.BUILD, Action.SHAPE,
]  # fmt: skip
HOLDS = {Verdict.SCOPE_HOLD, Verdict.EVIDENCE_HOLD, Verdict.AWAITING_SENIOR}
OPEN = {State.BUILDING, State.CHECKING, State.REVIEWING, State.REPAIRING, State.MERGING}

Turn = tuple[Signal | None, Signal]
Apply = Callable[[], None]  # writes the result to the board
Work = Callable[[], Apply]  # runs in a thread


class Starter(Protocol):
    project: Project

    def start(self, task: Task, picked: Callable[[], None] = ...) -> Done: ...


class Forge(Protocol):
    """Where pull requests are. Without one, afk merges in git alone."""

    def publish(
        self, branch: str, name: str, ticket: Ticket, commit: str, issue: int | None
    ) -> int: ...
    def tell(self, number: int, words: Sequence[Word]) -> None: ...
    def ci(self, commit: str) -> tuple[Ci, str]: ...
    def merge(self, number: int, commit: str, title: str) -> str: ...
    def proven(self, check: str, commit: str) -> tuple[bool | None, str]: ...
    def base_ci(self) -> BaseCi: ...
    def withdraw(self, branch: str) -> int: ...


class NothingCame(RuntimeError):
    """A run ended without anything to use."""


class Away(RuntimeError):
    """Something outside cannot be reached. No fault of the ticket."""


class Conflict(RuntimeError):
    """The base branch has moved, and the change does not fit any more."""


class Later(RuntimeError):
    """Nothing is wrong, the answer is only not there yet."""


@dataclass
class Loop:
    board: Board
    crew: Starter
    work: Workspace
    logs: Path  # one folder for each run below it
    # Commands, minutes, the checkout, the logs.
    check: Callable[[Sequence[str], float, Path, Path], Checked]
    place: Place = field(default_factory=Place)
    clock: Callable[[], float] = time.time
    say: Callable[[str], None] = print
    forge: Forge | None = None
    improve: Improve = lambda _title, _story: ""  # takes in faults of afk itself
    only_proofs: bool = False  # adds missing proofs to tickets and does nothing else
    guarded: tuple[str, ...] = ()  # more path patterns whose merge waits for the owner
    aside: Callable[[], None] = lambda: None  # done in each round and never waits
    has_room: Callable[[], bool] = lambda: True  # on the disk, for one more checkout
    pool: ThreadPoolExecutor | None = None  # None: one after the other, for tests
    running: dict[int, Future[Apply]] = field(default_factory=dict)
    _turn: Signal | None = None
    # What the runs have used that ended and are not on the board yet, by the folder of their logs.
    _spent: dict[str, tuple[Role, Done]] = field(default_factory=dict)
    _no_place: set[int] = field(default_factory=set)
    _stale: set[int] = field(default_factory=set)  # asked about before the base branch moved
    _merged_at: dict[str, float] = field(default_factory=dict)
    _checked: dict[str, Checked] = field(default_factory=dict)  # by commit, while CI runs
    _issues: dict[int, int] = field(default_factory=dict)  # ticket -> its issue on GitHub
    _said: dict[int, str] = field(default_factory=dict)
    _base_look: Future[tuple[BaseCi, bool]] | None = None
    _look_after: float = 0.0
    _closing: dict[int, Future[int]] = field(default_factory=dict)
    _close_after: dict[int, float] = field(default_factory=dict)
    _closed: set[int] = field(default_factory=set)
    health: Health = field(init=False)

    def __post_init__(self) -> None:
        self.health = Health(self.board, self.crew, self.work.main, self.logs, self.clock)

    @property
    def project(self) -> Project:
        return self.crew.project

    @property
    def has_checks(self) -> bool:
        return bool(self.project.checks or self.forge)

    @property
    def base(self) -> BaseBranch:
        return BaseBranch(self.board, self.work.base)

    def name(self, number: int) -> str:
        return f"{self.project.key}-{number}"

    # ------------------------------------------------------------------------- one round

    def recover(self) -> None:
        """What an earlier loop has left: its agents go on, everything else starts again."""
        self._stale = {d.ticket for d in self.board.decisions() if d.ticket and self._waits(d)}
        for step in self.board.steps().values():
            if step.logs and not self._carry_on(step):
                end_left_over(Path(step.logs))
                self._note_who(step)
                self.board.put_step(replace(step, logs="", why="afk ended in the middle"))
                self.say(f"{self.name(step.ticket)}: {step.action} starts again")

    def _note_who(self, step: OpenStep) -> None:
        """Whoever wrote before afk died is an author, also if nothing else is known of the run."""
        if step.action not in WRITING:
            return
        with suppress(OSError, ValueError, TypeError, KeyError):
            found = json.loads((Path(step.logs) / AGENT).read_text(encoding="utf-8"))
            done = Done(Candidate(**found["agent"]), Reply(Outcome.FAILED), Path(step.logs))
            role = Role.SENIOR_DEV if step.action == Action.SENIOR_ATTEMPT else Role.DEV
            why = "afk ended in the middle"
            self.board.note(step.ticket, done.agent.name, WASTED, why, used(role, done))

    def _carry_on(self, left: OpenStep) -> bool:
        """Takes over the agent that does this step, if the step is still what has to happen."""
        if not self.can_go_on(left) or self._is_off(left.ticket):
            return False
        if self.only_proofs and left.action != Action.SHAPE:
            return False
        tickets = self.board.tickets()
        ticket = tickets[left.ticket]
        step = next_step(self.situation(ticket, tickets))
        if ticket.waiting or step.action != left.action:
            return False
        self.say(f"{self.name(left.ticket)}: {WORDS.get(step.action, step.action)} goes on")
        return self._go(ticket, step, Path(left.logs))

    @staticmethod
    def can_go_on(step: OpenStep) -> bool:
        """Its agent needs no afk to go on."""
        return bool(step.logs) and step.action not in NOT_KEPT and goes_on(Path(step.logs))

    def round(self, *, start: bool = True) -> bool:
        """Takes in what has ended and starts what can start. False: nothing happened."""
        self.aside()
        self._issues = {n: m.issue for n, m in self.board.mirrors().items()}
        ended = [n for n, future in self.running.items() if future.done()]
        for number in ended:
            future = self.running.pop(number)
            if not self._is_off(number):
                self._take_in(number, future)
        self._call_off()
        if ended:  # whoever had no place may find one now
            for number in self._no_place - set(ended):
                if (waits := self.board.steps().get(number)) and not waits.logs:
                    self.board.put_step(replace(waits, not_before=0))
            self._no_place &= set(ended)
        noticed = self._look_at_base() if start else False
        noticed = self._close_dropped() or noticed
        noticed = (self._look_for_signs() if start else False) or noticed
        started = False
        for ticket, step in self.queue() if start else []:
            # One that was started a moment ago may be in the way now.
            if step.action is Action.BUILD and not self.starts(ticket, step, self.board.tickets()):
                continue
            started = self._go(ticket, step) or started
        over = self._end_epics()
        return bool(ended) or started or over or noticed

    def queue(self) -> list[tuple[Ticket, Step]]:
        """What can happen now, the most important first."""
        tickets = self.board.tickets()
        settled, _ = settle_priorities(tickets)
        steps, now = self.board.steps(), self.clock()
        found = []
        for number, ticket in tickets.items():
            if ticket.state in FINISHED | {State.PARKED} or ticket.kind is Kind.EPIC:
                continue
            if ticket.waiting or self.is_elsewhere(ticket):
                continue
            if number in self.running or (number in steps and steps[number].not_before > now):
                continue
            step = next_step(self.situation(ticket, tickets))
            if self.starts(ticket, step, tickets):
                found.append((ticket, step))
        found.sort(
            key=lambda f: (
                settled[f[0].number].priority,
                CLOSENESS.index(f[1].action) if f[1].action in CLOSENESS else -1,
                queue_key(settled[f[0].number]),
            )
        )
        return found

    def is_elsewhere(self, ticket: Ticket) -> bool:
        """Others have it in work, so afk leaves it alone."""
        return ticket.state in ELSEWHERE and not self.board.history(ticket.number)

    def starts(self, ticket: Ticket, step: Step, tickets: Mapping[int, Ticket]) -> bool:
        if self.only_proofs:  # what it waits for does not change how it is proven
            wanted = step.action is Action.SHAPE and ticket.state is State.SHAPING
            return wanted and bool(self._unproven(ticket)) and self.has_room()
        if self._waits_for_base(ticket, step, tickets):
            return False
        if step.action is Action.WAIT:
            return step.waiting in (Waiting.CI, Waiting.ENVIRONMENT) and self.has_checks
        if step.action is Action.ASK_OWNER:
            return ticket.number in self._stale or not self._is_asked(ticket, step)
        if step.action is Action.SHAPE:
            # An idea stays one until somebody wants it.
            wanted = ticket.state is State.SHAPING and not open_blockers(ticket, tickets)
            return wanted and self.has_room()  # what it waits for may change how to do it
        if step.action is Action.RUN_QA:
            return self._can_try(step.qa_profile)
        if step.action is Action.NOTHING:
            return False
        if step.action is Action.BUILD and ticket.state is State.READY:
            return self.has_room() and not self._in_the_way(ticket, tickets)
        return True

    def _waits_for_base(
        self, ticket: Ticket, step: Step, tickets: Mapping[int, Ticket]
    ) -> int | None:
        """The ticket that repairs the base branch, if this step has to wait for it."""
        failed = {Action.REPAIR, Action.SENIOR_ATTEMPT, Action.REVIEW, Action.DECIDE}
        if step.action is not Action.MERGE and step.action not in failed:
            return None
        bug = self.base.held_for(tickets)
        if bug is None or self.base.helps(ticket.number, bug, tickets):
            return None
        if step.action is Action.MERGE:
            return bug
        # Its CI runs together with the base branch, so the change may be fine.
        s = self.situation(ticket, tickets)
        return bug if s.ci is Ci.FAILED and not s.record.conflict else None

    def _look_at_base(self) -> bool:
        if not self.forge or self.only_proofs:
            return False
        if self._base_look is None:
            if self.clock() < self._look_after:
                return False
            self._look_after = self.clock() + LOOK_AT_BASE
            self._base_look = self._beside(self.base.look(self.forge.base_ci, self.work.holds))
        if not self._base_look.done():
            return False
        look, self._base_look = self._base_look, None
        if look.exception():  # it is asked again in a minute
            return False
        return self._base_said(*look.result())

    def _base_said(self, said: BaseCi, repair_was_in: bool) -> bool:  # noqa: FBT001
        words = self.base.take_in(said, WHO, repair_was_in=repair_was_in)
        if words:
            self.say(words)
        return bool(words)

    def _look_for_signs(self) -> bool:
        if self.only_proofs:
            return False
        found = self.health.look(self.project.health_hours, self._beside, self.improve)
        for words in found:
            self.say(words)
        return bool(found)

    def _close_dropped(self) -> bool:
        """Closes the pull requests of tickets that were dropped, or split after work on them."""
        if not self.forge:
            return False
        happened = False
        for n in [n for n, f in self._closing.items() if f.done()]:
            future = self._closing.pop(n)
            if future.exception():
                self._close_after[n] = self.clock() + ASK_AGAIN
                continue
            self._closed.add(n)
            if number := future.result():
                self.board.note(n, WHO, WITHDRAWN, f"pull request {number} is closed")
                self.say(f"{self.name(n)}: pull request {number} is closed")
                happened = True
        steps, now = self.board.steps(), self.clock()
        for n, ticket in self.board.tickets().items():
            gone = ticket.state in {State.CANCELLED, State.DUPLICATE} or ticket.kind is Kind.EPIC
            if not gone or n in self._closed or n in self._closing:
                continue
            if n in steps or n in self.running or self._close_after.get(n, now) > now:
                continue
            if not add_up(self.board.history(n)).commit:
                self._closed.add(n)
                continue
            withdraw, branch = self.forge.withdraw, self.work.branch(n)
            self._closing[n] = self._beside(partial(withdraw, branch))
            happened = happened or not self.pool
        return happened

    def _beside[T](self, work: Callable[[], T]) -> Future[T]:
        """Something that belongs to no step, in a thread if there are any."""
        if self.pool:
            return self.pool.submit(work)
        future: Future[T] = Future()
        try:
            future.set_result(work())
        except Exception as error:  # noqa: BLE001  the same way as in a thread
            future.set_exception(error)
        return future

    def _in_the_way(self, ticket: Ticket, tickets: Mapping[int, Ticket]) -> list[int]:
        """Open tickets that change the same files, except those that wait for this one."""
        bug = self.base.held_for(tickets)
        repairs = bug is not None and self.base.helps(ticket.number, bug, tickets)
        return [
            n
            for n, t in tickets.items()
            if t.state in OPEN
            and t.kind is not Kind.EPIC
            and n != ticket.number
            and set(t.files) & set(ticket.files)
            and ticket.number not in waits_for(tickets, n)
            and not (repairs and bug is not None and not self.base.helps(n, bug, tickets))
        ]

    def situation(self, ticket: Ticket, tickets: Mapping[int, Ticket]) -> Situation:
        events = self.board.events(ticket.number)
        record = add_up(self.board.history(ticket.number))
        last = _last(events, CHECKED)
        fresh = last if last and last["commit"] == record.commit else None
        ci = Ci(str(fresh["ci"])) if fresh else Ci.PENDING if self.has_checks else Ci.NONE
        # Every answer counts: a later review may see only the repair.
        said = [Undo(str(e.detail["undo"])) for e in events if "undo" in e.detail]
        risk = why_not(Act.MERGE, self.place) or str((last or {}).get("risk") or "")
        return Situation(
            ticket.state,
            ticket.lane,
            record,
            ci,
            required_profiles(ticket.criteria),
            tuple(open_blockers(ticket, tickets)),
            "; ".join(ticket.open_questions),
            cannot_undo=risk or why_not_merge({}, said),
            auto_merge=self.project.auto_merge,
            architect_on_standard=self.project.architect_on_standard,
        )

    def why(self, number: int) -> str:
        """Why the ticket is where it is."""
        tickets = self.board.tickets()
        ticket, step = tickets[number], self.board.steps().get(number)
        if ticket.waiting:
            return f"waits: {ticket.waiting}"
        if self.is_elsewhere(ticket):
            return "others have it in work, so afk leaves it alone"
        if step and step.logs:
            return f"{WORDS.get(Action(step.action), step.action)} is running"
        if step and step.not_before > self.clock():
            wait = step.not_before - self.clock()
            return f"{WORDS.get(Action(step.action), step.action)} waits {wait:.0f} s: {step.why}"
        got = next_step(self.situation(ticket, tickets))
        if bug := self._waits_for_base(ticket, got, tickets):
            return f"waits for {self.name(bug)}, because the checks of {self.work.base} fail"
        if got.action is Action.BUILD and (others := self._in_the_way(ticket, tickets)):
            return f"waits for {', '.join(map(self.name, others))}, which change the same files"
        if got.action is Action.SHAPE and ticket.state is State.IDEA:
            return "an idea; `--state shaping` makes afk work it out"
        if got.action is Action.SHAPE and (others := open_blockers(ticket, tickets)):
            return f"is worked out after {', '.join(map(self.name, others))}"
        if got.action is Action.RUN_QA and not self._can_try(got.qa_profile):
            return f"nobody can run the QA profile {got.qa_profile}; see [qa] and [roles]"
        if got.action is Action.WAIT and got.waiting is Waiting.DEPENDENCIES:
            return f"waits for {', '.join(map(self.name, open_blockers(ticket, tickets)))}"
        return f"{WORDS.get(got.action, got.action)}: {got.reason}"

    # -------------------------------------------------------------------- start and end

    def _go(self, ticket: Ticket, step: Step, logs: Path | None = None) -> bool:
        """`logs`: of a run that goes on. Else it gets a new folder."""
        number = ticket.number
        at_once = {
            Action.RAISE_LANE: self._raise_lane,
            Action.PARK: self._park,
        }
        try:
            with self.board.write():
                if step.action not in at_once:
                    self._enter(ticket, step)
                if act := at_once.get(step.action):
                    act(self.board.ticket(number), step)
                    self.board.end_step(number)
                    return True
        except (OSError, ValueError, RuntimeError) as error:
            self._came_to_nothing(number, step.action, error)
            return False
        logs = logs or self.logs / f"{number}-{step.action}-{uuid.uuid4().hex[:8]}"
        before = self.board.steps().get(number)
        same = before is not None and before.action == step.action
        tries = before.tries if before and same else 0
        self.board.put_step(OpenStep(number, step.action, str(logs), tries))
        work = self._work(self.board.ticket(number), step, logs, tries)
        if self.pool:
            self.running[number] = self.pool.submit(work)
        else:
            future: Future[Apply] = Future()
            try:
                future.set_result(work())
            except Exception as error:  # noqa: BLE001  the same way as in a thread
                future.set_exception(error)
            self._take_in(number, future)
        return True

    def _enter(self, ticket: Ticket, step: Step) -> None:
        if step.state and step.state is not ticket.state:
            self.board.move(ticket.number, step.state, WHO, step.reason)

    def _work(self, ticket: Ticket, step: Step, logs: Path, tries: int) -> Work:
        s = self.situation(ticket, {n: self.board.ticket(n) for n in ticket.blocked_by})
        if self._only_the_base_was_red(ticket, step, s):
            return self._refresh(ticket)
        if step.action in WRITING:
            return self._write(ticket, step, s, logs, tries)
        if step.action is Action.REVIEW:
            return self._review(ticket, s, logs)
        if step.action is Action.ARCHITECT_REVIEW:
            return self._architect(ticket, s, logs)
        if step.action is Action.SHAPE:
            return self._shape(ticket, logs)
        if step.action is Action.RUN_QA:
            return self._run_qa(ticket, step, s, logs)
        if step.action is Action.VERIFY:
            return self._verify(ticket, logs)
        if step.action is Action.DECIDE:
            return self._decide(ticket, step, logs, tries)
        if step.action is Action.ASK_OWNER:
            return self._bring_and_ask(ticket, step)
        if step.action is Action.MERGE:
            return self._merge(ticket, s)
        return self._check(ticket, s, logs)

    def _is_off(self, number: int) -> bool:
        return self.board.ticket(number).state in FINISHED | {State.PARKED}

    def _call_off(self) -> None:
        """Ends the work on tickets that somebody has dropped or parked meanwhile."""
        for number, step in self.board.steps().items():
            if not self._is_off(number) or step.action == Action.MERGE:  # a merge is over at once
                continue
            if number in self.running:
                if step.logs:
                    end_left_over(Path(step.logs))
                continue
            self.board.end_step(number)
            if self.board.ticket(number).state in FINISHED:
                self._remove(number)

    def _remove(self, number: int) -> None:
        """A checkout that cannot be deleted costs only room."""
        try:
            self.work.remove(number)
        except (OSError, RuntimeError) as error:
            self.say(f"{self.name(number)}: its checkout stays: {error}")

    def _take_in(self, number: int, future: Future[Apply]) -> None:
        action = Action(self.board.steps()[number].action)
        try:
            apply = future.result()
            with self.board.write():
                self.board.end_step(number)
                apply()
        except Exception as error:  # noqa: BLE001  one ticket must not stop the others
            try:
                self._came_to_nothing(number, action, error)
            except Exception as worse:  # noqa: BLE001
                later = self.clock() + AWAY[-1]
                self.board.put_step(OpenStep(number, action, "", 0, later, str(worse)))
                self.say(f"{self.name(number)}: {WORDS.get(action, action)}: {worse}")
        else:
            ticket = self.board.ticket(number)
            self._said.pop(number, None)
            self.say(f"{self.name(number)}: {WORDS.get(action, action)} done, now {ticket.state}")

    def _came_to_nothing(self, number: int, action: Action, error: BaseException) -> None:
        step = self.board.steps().get(number) or OpenStep(number, action)
        if spent := self._spent.pop(step.logs, None):
            role, done = spent
            self.board.note(number, done.agent.name, WASTED, str(error)[:200], used(role, done))
        tries, now = step.tries, self.clock()
        if isinstance(error, Nobody):
            wait = NOBODY
            self._no_place.add(number)
        elif isinstance(error, Later):
            self.board.put_step(OpenStep(number, action, "", tries, now + LATER, str(error)))
            return
        elif isinstance(error, (Away, ConnectionError)):
            # Counted by the events, so that it does not use up the tries.
            events = [e for e in self.board.events(number) if e.what != WASTED]
            in_a_row = 0
            while in_a_row < len(events) and events[-1 - in_a_row].what == "away":
                in_a_row += 1
            wait = AWAY[min(in_a_row, len(AWAY) - 1)]
            self.board.note(number, WHO, "away", str(error))
        else:
            tries += 1
            wait = 0 if tries < MOST_TRIES else AWAY[-1]
            known = isinstance(error, (NothingCame, answers.BadAnswerError, OSError, RuntimeError))
            detail = {} if known else {"trace": "".join(traceback.format_exception(error))[-3000:]}
            self.board.note(number, WHO, "failed", f"{action}: {error}", detail)
            if tries >= LAST_TRY:
                with self.board.write():
                    self.board.end_step(number)
                    why = f"{WORDS.get(action, action)} never came to a result: {error}"
                    self.board.move(number, State.PARKED, WHO, why)
                return
            if tries >= MOST_TRIES and action in WRITING:
                self._give_up(number, action, str(error))
                return
            if tries >= MOST_TRIES and action in {Action.RUN_QA, Action.VERIFY}:
                self._nothing_seen(number, action, str(error))
                return
            if tries >= MOST_TRIES and action is Action.SHAPE and self.only_proofs:
                self._needs_more(number, str(error))
                return
            if tries >= MOST_TRIES and action is Action.SHAPE:
                with self.board.write():
                    self.board.end_step(number)
                    self.board.move(number, State.PARKED, WHO, f"cannot be worked out: {error}")
                return
        why = str(error) or type(error).__name__
        self.board.put_step(OpenStep(number, action, "", tries, now + wait, why))
        if self._said.get(number) != why:  # the same reason once a minute says nothing new
            self._said[number] = why
            self.say(f"{self.name(number)}: {WORDS.get(action, action)}: {why}")

    def _give_up(self, number: int, action: Action, why: str) -> None:
        """Counts as a try without a commit, so that the planner's limits end it."""
        senior = action is Action.SENIOR_ATTEMPT
        with self.board.write():
            self.board.end_step(number)
            if senior:
                self.board.happened(number, WHO, SeniorMoved(Senior.RUNNING))
            event = SeniorMoved(Senior.UNABLE) if senior else Worked()
            self.board.happened(number, WHO, event, why)
            self._after_work(number, new_commit=False)

    # --------------------------------------------------------------------- without a run

    def _raise_lane(self, ticket: Ticket, step: Step) -> None:
        self.board.edit(ticket.number, {"lane": Lane.STANDARD}, WHO, step.reason)

    def _park(self, ticket: Ticket, step: Step) -> None:
        self.board.move(ticket.number, State.PARKED, WHO, step.reason)
        self.say(f"{self.name(ticket.number)}: parked, {step.reason}")

    @staticmethod
    def _waits(d: Decision) -> bool:
        return d.state == "waiting"

    def _bring_and_ask(self, ticket: Ticket, step: Step) -> Work:
        """The newest base branch first, because a yes counts for one commit only."""
        n, commit = ticket.number, add_up(self.board.history(ticket.number)).commit
        self._stale.discard(n)

        def work() -> Apply:
            self.work.prepare(n)
            if (head := self.work.head(n)) != commit:  # brought up to date before afk died
                return lambda: self._moved(n, head)
            if self.work.up_to_date(n):
                return lambda: self._ask(self.board.ticket(n), step)
            new = self.work.bring_up_to_date(n)
            return lambda: self._moved(n, new)

        return work

    def _same_change(self, number: int, since: str) -> bool:
        """Only the base branch was merged in after this commit."""
        for event in reversed(self.board.history(number)):
            if isinstance(event, (Worked, SeniorMoved, BranchMoved)) and event.commit == since:
                return True
            if isinstance(event, (Worked, SeniorMoved, BaseConflict)):
                return False
        return False

    def _is_asked(self, ticket: Ticket, step: Step) -> bool:
        commit = add_up(self.board.history(ticket.number)).commit
        return any(
            self._waits(d)
            and (d.ticket, d.commit, d.question) == (ticket.number, commit, step.reason)
            for d in self.board.decisions()
        )

    def _ask(self, ticket: Ticket, step: Step) -> None:
        """The step waits, nothing else does."""
        commit = add_up(self.board.history(ticket.number)).commit
        for old in self.board.decisions():
            if old.ticket != ticket.number or not self._waits(old):
                continue
            if old.question == step.reason and self._same_change(ticket.number, old.commit):
                self.board.put_decision(replace(old, commit=commit))
                return
            if old.commit != commit or old.question != step.reason:
                self.board.put_decision(replace(old, state="changed", why="asked again"))
        doubt = CANNOT_UNDO in step.reason
        more = _last_waits(self.board.events(ticket.number)) if doubt else {}
        question = Decision(
            step.reason, "", "only the owner can decide this", ticket.number,
            ("merge it", "send it back"), "", "waiting", commit,
            effects=(more.get("if_yes", ""), more.get("if_no", "")),
            lost=more.get("lost", ""), advice=more.get("advice", ""),
        )  # fmt: skip
        number = self.board.put_decision(question)
        self.say(f"{self.name(ticket.number)}: decision {number} waits for you: {step.reason}")

    def _finish(self, n: int, why: str) -> None:
        self.board.move(n, State.DONE, WHO, why)
        self._remove(n)

    # ------------------------------------------------------------------------ with a run

    def _run(self, task: Task, turn: Turn) -> Done:
        """Runs an agent. Those that were started earlier look for a place first."""
        before, mine = turn
        try:
            if before:
                before.wait()
            done = self.crew.start(task, mine.set)
        finally:
            mine.set()
        reply = done.reply
        if task.logs:
            self._spent[str(task.logs)] = task.role, done
        if reply.outcome is Outcome.UNAVAILABLE:
            raise Away(reply.error)
        if reply.outcome is Outcome.LIMIT:
            raise Nobody(reply.error or "the plan is used up")
        if reply.outcome is not Outcome.OK:
            raise NothingCame(f"{done.agent.name}: {reply.error or reply.outcome}")
        return done

    def _next_turn(self) -> Turn:
        before, self._turn = self._turn, Signal()
        return before, self._turn

    def _note_run(self, number: int, role: Role, done: Done, undo: Undo | None = None) -> None:
        self._spent.pop(str(done.logs), None)
        propose(self.board, number, done.agent.name, done.reply.text)
        detail = used(role, done)
        said = answers.for_the_owner(done.reply.text)
        if undo:
            said["undo"] = undo.value
        self.board.note(number, done.agent.name, RAN, "", detail | said)

    def _background(self, ticket: Ticket) -> str:
        """What is not in the ticket: pages of the wiki and the lessons of others."""
        found = list[tuple[str, str]]()
        if self.project.wiki:
            folder = self.work.main / self.project.wiki
            found = [(p.path.name, p.text) for p in pages_for(folder, ticket)]
        return prompts.wiki(found) + prompts.lessons(lessons_for(self.board, ticket))

    def _write(self, ticket: Ticket, step: Step, s: Situation, logs: Path, tries: int) -> Work:
        n, text = ticket.number, prompts.ticket_text(ticket, self.name(ticket.number))
        text += self._earlier(ticket)
        text += self._background(ticket)
        senior = step.action is Action.SENIOR_ATTEMPT
        devs, seniors = (self.project.roles.get(r, ()) for r in (Role.DEV, Role.SENIOR_DEV))
        strongest = max((c.level for c in (seniors if senior else devs)), default=1)
        level = max(ticket.level or 1, strongest if tries else 1)  # after a failure a stronger one
        if not senior:
            senior, level = for_level(devs, seniors, level)
        role = Role.SENIOR_DEV if senior else Role.DEV
        events = self.board.events(n)
        words = self._words(events, "")
        findings, output = _to_settle(events), _failed_output(events, s.record.commit)
        turn = self._next_turn()

        def work() -> Apply:
            going = goes_on(logs)  # then the checkout belongs to the agent
            try:
                path = self.work.prepare(n)
                head = self.work.head(n)
                if head != s.record.commit and self.work.started(n) and not going:
                    # afk died after the commit and before it was written down.
                    turn[1].set()
                    return lambda: self._worked(n, step, head, None)
                left_over = self.work.dirty(n)
                if not left_over and not self.work.started(n) and not going:
                    self.work.bring_up_to_date(n)  # the checkout may be from the shaping
                if s.record.conflict and not left_over and not going:
                    self.work.bring_up_to_date(n, keep_conflict=True)
                if step.action is Action.BUILD:
                    prompt = prompts.build(text, left_over=left_over)
                else:
                    self._tell(ticket, s.record.commit, words)
                    prompt = prompts.repair(
                        text, step.reason, findings, output, conflict=s.record.conflict
                    )
            except BaseException:
                turn[1].set()
                raise
            done = self._run(Task(role, prompt, path, level, (), logs), turn)
            commit = self.work.commit(n, f"{self.name(n)}: {ticket.title}")
            if going and not commit and self.work.started(n):
                head = self.work.head(n)  # committed before afk ended, but not written down
                commit = head if head != s.record.commit else ""
            if commit:
                with suppress(OSError, RuntimeError):  # the check pushes it again
                    self.work.push(n)
            return lambda: self._worked(n, step, commit, done)

        return work

    def _worked(self, n: int, step: Step, commit: str, done: Done | None) -> None:
        role = Role.SENIOR_DEV if step.action is Action.SENIOR_ATTEMPT else Role.DEV
        if done:
            self._note_run(n, role, done, answers.undo_of(done.reply.text))
        event: Event = Worked(commit)
        if role is Role.SENIOR_DEV:
            self.board.happened(n, WHO, SeniorMoved(Senior.RUNNING))
            event = SeniorMoved(Senior.SUBMITTED if commit else Senior.UNABLE, commit)
        said = done.reply.text[-2000:] if done else "found after a restart"
        self.board.happened(n, done.agent.name if done else WHO, event, said)
        self._after_work(n, new_commit=bool(commit))

    def _after_work(self, n: int, *, new_commit: bool) -> None:
        state = self.board.ticket(n).state
        to = after_work(state, new_commit=new_commit)
        if to is not state:
            self.board.move(n, to, WHO, "a new commit" if new_commit else "no new commit")

    def _only_the_base_was_red(self, ticket: Ticket, step: Step, s: Situation) -> bool:
        """The checks failed before the base branch was repaired, so they may pass without a run."""
        if not self.forge or s.ci is not Ci.FAILED or s.record.conflict or s.record.sent_back:
            return False
        if step.action not in {*WRITING, Action.REVIEW}:
            return False
        events = self.board.events(ticket.number)
        if any(e.what == REFRESHED and e.detail["commit"] == s.record.commit for e in events):
            return False
        checked = [e for e in events if e.what == CHECKED]
        return bool(checked) and self.base.repaired_after(checked[-1].at)

    def _refresh(self, ticket: Ticket) -> Work:
        n = ticket.number

        def work() -> Apply:
            self.work.prepare(n)
            new = self.work.bring_up_to_date(n)
            if new:
                self.work.push(n)

            def apply() -> None:
                self.board.note(n, WHO, REFRESHED, "", {"commit": new})
                self._moved(n, new)

            return apply

        return work

    def _check(self, ticket: Ticket, s: Situation, logs: Path) -> Work:
        n, commit = ticket.number, s.record.commit
        look = self.base.look(self.forge.base_ci, self.work.holds) if self.forge else None

        def work() -> Apply:
            path = self.work.settle(n, commit, logs / LEFT_OVER)
            change = self.work.change(n)
            try:
                got = self._judge(ticket, commit, path, logs)
            except Conflict:
                return lambda: self._moved(n, "")
            # Before anybody repairs a change that may be fine.
            base = look() if look and got.ci is Ci.FAILED else None
            risk = why_not_merge(change.files, [], (*self.project.cannot_undo, *self.guarded))
            lane, why = lane_for_change(
                ticket.lane, change.files, change.lines, self.project.sensitive
            )

            def apply() -> None:
                if got.ci is Ci.ENVIRONMENT:
                    raise Away(got.output)
                if base:
                    self._base_said(*base)
                detail = {"commit": commit, "ci": got.ci.value, "risk": risk, "output": got.output}
                self.board.note(n, WHO, CHECKED, "", detail)
                if lane is not ticket.lane:
                    self.board.edit(n, {"lane": lane}, WHO, why)

            return apply

        return work

    def _judge(self, ticket: Ticket, commit: str, path: Path, logs: Path) -> Checked:
        """The project's checks on this machine first, then CI, if there is one."""
        own = self._checked.get(commit)
        if own is None:
            self.work.push(ticket.number)
            own = Checked(Ci.NONE)
            if self.project.checks:
                with self.work.unchanged(ticket.number):
                    own = self.check(self.project.checks, self.project.check_minutes, path, logs)
        if not self.forge:
            return own
        number = self._publish(self.forge, ticket, commit)
        if own.ci not in {Ci.GREEN, Ci.NONE}:
            return own
        self._checked[commit] = own
        ci, said = self.forge.ci(commit)
        if ci is Ci.PENDING and self.work.conflicts(ticket.number):
            # GitHub starts no CI for it, and it has to be settled before the merge anyway.
            self._checked.pop(commit, None)
            raise Conflict
        if ci is Ci.PENDING:
            raise Later(f"CI is running for pull request {number}")
        self._checked.pop(commit, None)
        both = "\n".join(x for x in (own.output, said) if x)
        return Checked(own.ci if ci is Ci.NONE else ci, both)

    def _publish(self, forge: Forge, ticket: Ticket, commit: str) -> int:
        """The number of its pull request, which closes the ticket's issue when it is merged."""
        branch, issue = self.work.branch(ticket.number), self._issues.get(ticket.number)
        return forge.publish(branch, self._title(ticket), ticket, commit, issue)

    def _title(self, ticket: Ticket) -> str:
        return f"{self.name(ticket.number)}: {ticket.title}"

    def _tell(self, ticket: Ticket, commit: str, words: Sequence[Word]) -> None:
        if self.forge and words:
            self.forge.tell(self._publish(self.forge, ticket, commit), words)

    def _words(self, events: Sequence[Entry], commit: str) -> list[Word]:
        """All reviews so far, and one for `commit` if only the base branch came in after them."""
        out = []
        for i, e in enumerate(events):
            if e.what != HISTORY or not isinstance(e.detail["event"], dict):
                continue
            event = event_from_data(e.detail["event"])
            text = "\n".join([e.why, *(f"- {s}" for s in _texts(e.detail.get("settle")))]).strip()
            if isinstance(event, ArchitectReviewed):
                said = text or "The design fits."
                out.append(Word(f"{e.ticket}-{i}", event.commit, event.approved, said))
            elif isinstance(event, Reviewed) and event.verdict not in HOLDS:
                good = event.verdict is Verdict.APPROVED
                out.append(Word(f"{e.ticket}-{i}", event.commit, good, text))
        if commit and out and out[-1].commit != commit:
            said = "The approved change with the newest base branch."
            out.append(Word(f"{events[0].ticket}-{commit[:12]}", commit, True, said))  # noqa: FBT003
        return out

    # ------------------------------------------------------------------------------- QA

    def _can_try(self, name: str) -> bool:
        profile = self.project.qa.get(name)
        return bool(profile and (not profile.task or self.project.roles.get(Role.QA)))

    def _try(
        self, ticket: Ticket, profile: QaProfile, asked: Sequence[Criterion], logs: Path, turn: Turn
    ) -> tuple[answers.Tried, Done | None]:
        """Runs the profile in the ticket's checkout. Whatever it leaves there is thrown away."""
        n, path = ticket.number, self.work.path(ticket.number)
        output = ""
        with self.work.unchanged(n):
            if profile.command:
                ran = self.check((profile.command,), profile.minutes, path, logs / "command")
                if ran.ci is Ci.ENVIRONMENT:
                    raise Away(ran.output)
                output, count = ran.output, answers.count_tests(ran.output)
                if ran.ci is Ci.FAILED or not profile.task:
                    failed = int(ran.ci is Ci.FAILED)
                    result = QaResult.FAIL if failed else QaResult.PASS
                    return answers.Tried(result, count, failed, output), None
            text = prompts.ticket_text(ticket, self.name(n))
            listed = [f"{c.id}: {c.text}" for c in asked]
            prompt = prompts.qa(text, profile.task, listed, output)
            done = self._run(Task(Role.QA, prompt, path, 1, (), logs), turn)
        return answers.read_tried(done.reply.text, [c.id for c in asked]), done

    def _run_qa(self, ticket: Ticket, step: Step, s: Situation, logs: Path) -> Work:
        n, commit, turn = ticket.number, s.record.commit, self._next_turn()
        profile = self.project.qa[step.qa_profile]
        asked = [
            c for c in ticket.criteria
            if c.proof and c.proof.method is Method.QA and c.proof.name == profile.name
        ]  # fmt: skip

        def work() -> Apply:
            try:
                self.work.settle(n, commit, logs / LEFT_OVER)
                tried, done = self._try(ticket, profile, asked, logs, turn)
            finally:
                turn[1].set()

            def apply() -> None:
                if done:
                    self._note_run(n, Role.QA, done)
                event = QaRan(profile.name, tried.result, commit, tried.passed, tried.failed)
                who = done.agent.name if done else WHO
                self.board.happened(n, who, event, tried.text[-SHOWN:])
                self._add_defects(ticket, tried.defects, who)

            return apply

        return work

    def _add_defects(self, ticket: Ticket, defects: Sequence[str], who: str) -> None:
        """Ideas, because QA may be wrong and the ticket did not ask for it."""
        for text in defects[:MOST_DEFECTS]:
            title = text.splitlines()[0][:80]
            found = Ticket(0, title, Kind.BUG, story=text, discovered_from=ticket.number)
            self.board.add(found, who, f"seen while trying {self.name(ticket.number)}")

    def _verify(self, ticket: Ticket, logs: Path) -> Work:
        """What can be seen only on the merge commit. It holds up nobody."""
        n, turn = ticket.number, self._next_turn()
        late = [c for c in ticket.criteria if c.proof and c.proof.method is Method.AFTER_MERGE]
        commit = str((_last(self.board.events(n), MERGED) or {}).get("commit") or "")

        def work() -> Apply:
            seen: list[tuple[Criterion, bool | None, str]] = []
            defects: tuple[str, ...] = ()
            done = None
            try:
                if late:
                    self.work.prepare(n)
                    self.work.show(n, commit)
                for c in late:
                    good, said = self._after_merge(c, commit)
                    if good is None and (profile := self._late_profile(c)):
                        tried, done = self._try(ticket, profile, [c], logs, turn)
                        said, defects = tried.text, tried.defects
                        good = {QaResult.PASS: True, QaResult.FAIL: False}.get(tried.result)
                    seen.append((c, good, said))
            finally:
                turn[1].set()

            def apply() -> None:
                if done:
                    self._note_run(n, Role.QA, done)
                self._add_defects(ticket, defects, done.agent.name if done else WHO)
                self._verified(ticket, seen)

            return apply

        return work

    def _after_merge(self, criterion: Criterion, commit: str) -> tuple[bool | None, str]:
        check = criterion.proof.name if criterion.proof else ""
        if not self.forge or check in self.project.qa:
            return None, "nobody can look at it"
        good, said = self.forge.proven(check, commit)
        since = self._merged_at.setdefault(commit, self.clock())
        if good is False and self.clock() - since < AFTER_MERGE:
            raise Later(f"{criterion.id}: {said}")  # its run may not have ended or begun
        return good, said

    def _late_profile(self, criterion: Criterion) -> QaProfile | None:
        name = criterion.proof.name if criterion.proof else ""
        if name in self.project.qa:
            return self.project.qa[name] if self._can_try(name) else None
        if not self.project.roles.get(Role.QA):
            return None
        return QaProfile(name or "after the merge", task=name or "look at what the merge changed")

    def _verified(self, ticket: Ticket, seen: Sequence[tuple[Criterion, bool | None, str]]) -> None:
        n, words = ticket.number, []
        for c, good, said in seen:
            state = {True: "proven", False: "not met", None: "not seen"}[good]
            words.append(f"{c.id} {state}")
            if good is True:
                self.board.note(n, WHO, "proven", f"{c.id}: {said[-SHOWN:]}")
                continue
            self.board.note(n, WHO, UNPROVEN, f"{c.id} {state} after the merge: {said[-SHOWN:]}")
            if good is False:
                story = f"After the merge of {self.name(n)} this is not so: {c.text}\n\n{said}"
                title = f"{ticket.title}: {c.id} is not met after the merge"
                bug = Ticket(0, title, Kind.BUG, story=story, discovered_from=n)
                made = self.board.add(bug, WHO)
                if not ticket.discovered_from:  # else one bug could breed the next without an end
                    self.board.move(made, State.SHAPING, WHO, "a bug in the product")
        self._finish(n, "; ".join(words) or "merged")

    def _nothing_seen(self, n: int, action: Action, why: str) -> None:
        with self.board.write():
            self.board.end_step(n)
            ticket = self.board.ticket(n)
            if action is Action.VERIFY:
                late = [
                    c for c in ticket.criteria if c.proof and c.proof.method is Method.AFTER_MERGE
                ]
                self._verified(ticket, [(c, None, why) for c in late])
                return
            step = next_step(self.situation(ticket, self.board.tickets()))
            commit = add_up(self.board.history(n)).commit
            event = QaRan(step.qa_profile, QaResult.MISSING, commit)
            self.board.happened(n, WHO, event, why)

    def _authors(self, events: Sequence[Entry]) -> tuple[Candidate, ...]:
        wrote = {Role.DEV.value, Role.SENIOR_DEV.value}
        ran = [e for e in events if e.what in {RAN, WASTED}]  # what they left may be in the change
        found = [e.detail["agent"] for e in ran if e.detail["role"] in wrote]
        return tuple(dict.fromkeys(Candidate(**a) for a in found if isinstance(a, dict)))

    def _review(self, ticket: Ticket, s: Situation, logs: Path) -> Work:
        n, record = ticket.number, s.record
        events = self.board.events(n)
        authors = self._authors(events)
        known = {c.id: c for c in record.causes}
        texts = _findings(events)
        listed = [
            f"{i}{'' if c.blocking else ' (a note)'}: {texts.get(i, '')}" for i, c in known.items()
        ]
        output = str((_last(events, CHECKED) or {}).get("output") or "")
        for profile, ran in record.qa.items():
            said = next(e.why for e in reversed(events) if _is_qa(e, profile))
            output += f"\n\nQA profile {profile}: {ran.result}\n{said}"
        last, before = _last_reviewed(events), _answers_before(events)
        late = {c.id for c in ticket.criteria if c.proof and c.proof.method is Method.AFTER_MERGE}
        wrong_before = events[-1].why if events[-1].what == "failed" else ""
        turn = self._next_turn()

        def work() -> Apply:
            try:
                path = self.work.settle(n, record.commit, logs / LEFT_OVER)
                change = self.work.change(n)
                text = prompts.ticket_text(ticket, self.name(n))
                if last and last != record.commit and before:
                    repaired = self.work.change(n, since=last, only=change.files).text
                    prompt = prompts.review_again(
                        text, repaired, change.files, output, listed, before
                    )
                else:
                    prompt = prompts.review(text, change.text, output, listed)
                prompt += prompts.unusable(wrong_before)
            except BaseException:
                turn[1].set()
                raise
            done = self._run(Task(Role.REVIEWER, prompt, path, 1, authors, logs), turn)
            review = answers.read_review(done.reply.text)
            causes = tuple(f.cause for f in review.findings)
            wrong = problems_of([c.id for c in ticket.criteria], (), review.answers)
            wrong += [
                f"{a.criterion}: after_merge is only for a criterion that is proven so"
                for a in review.answers
                if a.status is Status.AFTER_MERGE and a.criterion not in late
            ]
            wrong += [f"{i}: says nothing about it" for i in dropped_causes(known, causes)]
            if wrong:
                raise answers.BadAnswerError("; ".join(wrong))
            return lambda: self._reviewed(ticket, s, done, review, authors)

        return work

    def _reviewed(
        self,
        ticket: Ticket,
        s: Situation,
        done: Done,
        review: answers.Review,
        authors: tuple[Candidate, ...],
    ) -> None:
        n = ticket.number
        causes = keep_weight(s.record.causes, [f.cause for f in review.findings])
        review = replace(
            review,
            findings=tuple(
                replace(f, cause=c) for f, c in zip(review.findings, causes, strict=True)
            ),
        )
        settled = {"resolved", "withdrawn"}
        open_ones = [f for f in review.findings if f.cause.disposition.value not in settled]
        blocking = any(f.cause.blocking for f in open_ones)
        failed = s.ci is Ci.FAILED
        blocks = blocks_anyway(review.answers, blocking_finding=blocking, ci_failed=failed)
        unclear = not blocks and any(a.status is Status.UNCLEAR for a in review.answers)
        if unclear and review.unclear:
            verdict, why = Verdict.SCOPE_HOLD, review.unclear
        elif unclear:
            verdict, why = Verdict.EVIDENCE_HOLD, "a criterion has no proof"
        else:
            got = judge(
                s.record.passes + 1,
                causes,
                [c.id for c in s.record.causes],
                blocks=blocks,
                ci_failed=failed,
                senior_available=senior_available(s),
            )
            verdict, why = got.verdict, got.reason
        if authors and not independent(done.agent, authors):
            why += "; the reviewer is not independent, because the pool has nobody better"
        self._note_run(n, Role.REVIEWER, done, review.undo)
        listed = {f.cause.id: f"{f.text} ({f.where})" for f in review.findings}
        missed = [f"{a.criterion}: {a.evidence}" for a in review.answers if a.status is Status.FAIL]
        settle = [listed[f.cause.id] for f in open_ones if f.cause.blocking] + missed
        event = Reviewed(verdict, s.record.commit, ci=s.ci, causes=causes)
        said = [f"{a.criterion}: {a.status}, {a.evidence}" for a in review.answers]
        self.board.happened(
            n, done.agent.name, event, why, findings=listed, settle=settle, answers=said
        )

    def _architect(self, ticket: Ticket, s: Situation, logs: Path) -> Work:
        n, turn = ticket.number, self._next_turn()
        brief = prompts.product(self.board.brief())

        def work() -> Apply:
            try:
                path = self.work.settle(n, s.record.commit, logs / LEFT_OVER)
                text = prompts.ticket_text(ticket, self.name(n))
                prompt = prompts.architect(text + brief, self.work.change(n).text)
            except BaseException:
                turn[1].set()
                raise
            done = self._run(Task(Role.ARCHITECT, prompt, path, 1, (), logs), turn)
            verdict = answers.read_verdict(done.reply.text)

            def apply() -> None:
                self._note_run(n, Role.ARCHITECT, done, verdict.undo)
                event = ArchitectReviewed(verdict.approved, s.record.commit)
                why = "fits the project" if verdict.approved else "; ".join(verdict.findings)
                who, settle = done.agent.name, list(verdict.findings)
                self.board.happened(n, who, event, why[:300], settle=settle)

            return apply

        return work

    def _shape(self, ticket: Ticket, logs: Path) -> Work:
        if asked := self._unproven(ticket):
            return self._prove(ticket, asked, logs)
        n, turn = ticket.number, self._next_turn()
        last = self.board.events(n)[-1]
        wrong = last.why if last.what == "failed" else ""
        profiles = {
            name: p.task or f"runs `{p.command}`"
            for name, p in self.project.qa.items()
            if self._can_try(name)
        }
        parent, may_split = ticket.part_of, not self._is_a_part(ticket)
        text = prompts.ticket_text(ticket, self.name(n))
        if parent:
            whole = prompts.ticket_text(self.board.ticket(parent), self.name(parent))
            text += f"\n\nIt is one part of this bigger one. Work out only the part.\n\n{whole}"
            text += self._earlier(ticket)
        text += self._background(ticket)
        text += prompts.product(self.board.brief())
        prompt = prompts.shape(text, wrong, profiles, self._levels(), may_split=may_split)
        has = [c.id for c in ticket.criteria]

        def work() -> Apply:
            try:
                path = self.work.prepare(n)
            except BaseException:
                turn[1].set()
                raise
            done = self._run(Task(Role.ANALYST, prompt, path, 1, (), logs), turn)
            shaped = answers.read_shape(done.reply.text, has, may_split=may_split)
            if shaped.parts and self.work.started(n):
                raise answers.BadAnswerError("work on it has begun, so it is not split any more")
            if shaped.parts:
                return lambda: self._split_first(ticket, done, shaped)
            fields = from_data(shaped.fields)
            wanted = required_profiles(fields["criteria"])  # type: ignore[arg-type]
            if unknown := [p for p in wanted if p not in profiles]:
                raise answers.BadAnswerError(f"there is no QA profile {', '.join(unknown)}")
            return lambda: self._shaped(n, done, shaped)

        return work

    def _unproven(self, ticket: Ticket) -> list[str]:
        """The criteria without a proof, if a ticket is ready but for them."""
        if any(e.what == UNPROVABLE for e in self.board.events(ticket.number)):
            return []
        return lacks_only_proofs(ticket.criteria, why_not_ready(ticket))

    def _prove(self, ticket: Ticket, asked: list[str], logs: Path) -> Work:
        """Somebody has worked the ticket out already, so its words stay."""
        n, turn = ticket.number, self._next_turn()
        last = self.board.events(n)[-1]
        profiles = {
            name: p.task or f"runs `{p.command}`"
            for name, p in self.project.qa.items()
            if self._can_try(name)
        }
        wrong = last.why if last.what == "failed" else ""
        prompt = prompts.prove(prompts.ticket_text(ticket, self.name(n)), wrong, asked, profiles)

        def work() -> Apply:
            try:
                path = self.work.prepare(n)
            except BaseException:
                turn[1].set()
                raise
            done = self._run(Task(Role.ANALYST, prompt, path, 1, (), logs), turn)
            try:
                criteria = answers.read_proofs(done.reply.text, ticket.criteria)
            except answers.NoProofError as error:
                why = str(error)
                return lambda: self._needs_more(n, why, done)
            if wrong := proof_problems(criteria, profiles):
                raise answers.BadAnswerError("; ".join(wrong))
            return lambda: self._proven(n, criteria, done)

        return work

    def _proven(self, n: int, criteria: tuple[Criterion, ...], done: Done) -> None:
        self._note_run(n, Role.ANALYST, done)
        self.board.edit(n, {"criteria": criteria}, done.agent.name, "added the missing proofs")
        self.board.move(n, State.READY, WHO, "nothing but proofs was missing")

    def _needs_more(self, n: int, why: str, done: Done | None = None) -> None:
        """It stays in `shaping`, and the analyst may work it out anew."""
        with self.board.write():
            if done:
                self._note_run(n, Role.ANALYST, done)
            self.board.end_step(n)
            self.board.note(n, done.agent.name if done else WHO, UNPROVABLE, why)

    def _levels(self) -> int:
        """The highest level that somebody here can build."""
        roles = self.project.roles
        writers = (*roles.get(Role.DEV, ()), *roles.get(Role.SENIOR_DEV, ()))
        return max((c.level for c in writers), default=1)

    def _is_a_part(self, ticket: Ticket) -> bool:
        return bool(ticket.part_of and _last(self.board.events(ticket.part_of), SPLIT))

    def _earlier(self, ticket: Ticket) -> str:
        """Where the work on the whole is, if the ticket was split after it had begun."""
        if not self._is_a_part(ticket) or not ticket.part_of:
            return ""
        commit = add_up(self.board.history(ticket.part_of)).commit
        return prompts.earlier(commit) if commit else ""

    def _split_first(self, ticket: Ticket, done: Done, shaped: answers.Shaped) -> None:
        self._note_run(ticket.number, Role.ANALYST, done)
        self._split(ticket, done.agent.name, shaped.parts, shaped.why)

    def _split(self, ticket: Ticket, who: str, parts: Sequence[answers.Part], why: str) -> None:
        """The ticket stays as the frame around its parts and ends with the last of them."""
        n, made = ticket.number, list[int]()
        self.board.make_epic(n, who, why)
        for part in parts:
            new = Ticket(
                0, part.title, ticket.kind, story=part.story,
                criteria=tuple(c for c in ticket.criteria if c.id in part.criteria),
                out_of_scope=ticket.out_of_scope, lane=ticket.lane, priority=ticket.priority,
                blocked_by=ticket.blocked_by | {made[a] for a in part.after}, part_of=n,
            )  # fmt: skip
            made.append(self.board.add(new, who, f"a part of {self.name(n)}"))
            self.board.move(made[-1], State.SHAPING, WHO, "a part of it")
        self.board.note(n, who, SPLIT, why, {"parts": made})
        self._remove(n)

    def _end_epics(self) -> bool:
        """Those that afk made, when all their parts have ended."""
        tickets, ended = self.board.tickets(), False
        for n, epic in tickets.items():
            parts = [t for t in tickets.values() if t.part_of == n]
            over = parts and all(t.state in FINISHED for t in parts)
            if epic.kind is not Kind.EPIC or epic.state in FINISHED or not over:
                continue
            if _last(self.board.events(n), SPLIT):  # an epic of the owner may get more tickets
                self.board.finish_epic(n, WHO, "all its parts have ended")
                ended = True
        return ended

    def _shaped(self, n: int, done: Done, shaped: answers.Shaped) -> None:
        who = done.agent.name
        self._note_run(n, Role.ANALYST, done)
        if self.board.ticket(n).state is not State.SHAPING:
            self.board.note(n, WHO, "dropped", "the owner has moved the ticket in the meantime")
            return
        self.board.edit(n, from_data(shaped.fields) | {"open_questions": ()}, who, "worked out")
        told = False
        for d in shaped.decisions:
            matters, told = d.matters and not told, told or d.matters  # one for each ticket
            self.board.put_decision(
                Decision(d.question, d.answer, d.why, n, d.options, matters=matters), who
            )
        for text in shaped.left_over:  # an idea, so that it is in the report and not forgotten
            rest = Ticket(0, text.strip()[:80] or "The rest", story=text, discovered_from=n)
            self.board.add(rest, who, f"left over from {self.name(n)}")
        self.board.move(n, State.READY, WHO, "worked out")

    def _decide(self, ticket: Ticket, step: Step, logs: Path, tries: int) -> Work:
        n, turn = ticket.number, self._next_turn()
        events = self.board.events(n)
        asked = _to_settle(events)
        past = [f"{e.at} {e.who}: {e.what} {e.why[:300]}" for e in events][-40:]
        may_split, has = not self._is_a_part(ticket), [c.id for c in ticket.criteria]
        text = prompts.ticket_text(ticket, self.name(n))
        text += prompts.product(self.board.brief())
        prompt = prompts.decide(text, step.reason, past, asked, may_split=may_split)

        def work() -> Apply:
            if tries >= MOST_TRIES:
                turn[1].set()
                usual = "nobody gave a usable answer, so the ticket gets one more round"
                choice = answers.Choice(Grant.FRESH_BUDGET, step.reason, usual, (), "")
                return lambda: self._decided(ticket, step, choice, None)
            try:
                path = self.work.prepare(n)  # with the change, which the main checkout lacks
            except BaseException:
                turn[1].set()
                raise
            done = self._run(Task(Role.ANALYST, prompt, path, 1, (), logs), turn)
            choice = answers.read_choice(done.reply.text, has, may_split=may_split)
            return lambda: self._decided(ticket, step, choice, done)

        return work

    def _decided(
        self, ticket: Ticket, step: Step, choice: answers.Choice, done: Done | None
    ) -> None:
        n, who = ticket.number, done.agent.name if done else WHO
        if done:
            self._note_run(n, Role.ANALYST, done)
        if choice.parts and done:
            words = f"{CHOICES['split']}: {'; '.join(p.title for p in choice.parts)}"
            asked = choice.question or step.reason
            self.board.put_decision(Decision(asked, words, choice.why, n, choice.options))
            self._split(ticket, done.agent.name, choice.parts, choice.why)
            return
        chosen = choice.grant.value if choice.grant else "drop"
        undo = "say that you want it after all, and afk makes a new ticket of it"
        undo = "" if choice.grant else undo
        said = f"{CHOICES[chosen]}: {choice.answer}" if choice.answer else CHOICES[chosen]
        question = choice.question or step.reason
        dropped = choice.grant is None  # how a ticket got out of a dead end is afk's own business
        self.board.put_decision(
            Decision(question, said, choice.why, n, choice.options, undo, matters=dropped)
        )
        if ticket.open_questions:
            self.board.edit(n, {"open_questions": ()}, who, choice.answer)
        if not choice.grant:
            self.board.move(n, State.CANCELLED, who, choice.why)
            return
        settle = [choice.answer] if choice.answer else []
        self.board.happened(n, who, AfkDecided(choice.grant), choice.why, settle=settle)

    def _merge(self, ticket: Ticket, s: Situation) -> Work:
        n = ticket.number
        if why := why_not(Act.MERGE, self.place):
            assert s.record.allowed, why  # noqa: S101  the planner has asked
        commit, words = s.record.commit, self._words(self.board.events(n), s.record.commit)

        def work() -> Apply:
            self.work.prepare(n)
            if self.work.head(n) != s.record.commit and not self.work.merged(n):
                # afk died after it had brought the branch up to date.
                return lambda: self._moved(n, self.work.head(n))
            made = self._merge_it(ticket, commit, words)
            if made:
                return lambda: self._merged(n, made)
            new = self.work.bring_up_to_date(n)
            if new == commit:
                self.work.push(n)  # fails if somebody else has pushed to the branch
                raise Later("GitHub does not know the newest commit yet")
            if new:
                self.work.push(n)
            return lambda: self._moved(n, new)

        return work

    def _merge_it(self, ticket: Ticket, commit: str, words: Sequence[Word]) -> str:
        """The commit in the base branch. Empty: the base branch has moved."""
        n, title = ticket.number, self._title(ticket)
        if not self.forge:
            return self.work.merge(n, title)
        number = self._publish(self.forge, ticket, commit)
        if not self.work.merged(n):
            self.forge.tell(number, words)
        with self.work.alone:  # GitHub would merge two at once that nobody has tried together
            self.work.fetch()
            if not self.work.merged(n) and not self.work.up_to_date(n):  # merged before a crash
                return ""
            made = self.forge.merge(number, commit, title)
            self.work.fetch()
        return made

    def _merged(self, n: int, commit: str) -> None:
        self.board.note(n, WHO, MERGED, "", {"commit": commit})
        self._stale = {d.ticket for d in self.board.decisions() if d.ticket and self._waits(d)}
        self.board.move(n, State.VERIFYING, WHO, f"merged as {commit[:10]}")

    def _moved(self, n: int, commit: str) -> None:
        event = BranchMoved(commit, same_change=True) if commit else BaseConflict()
        self.board.happened(n, WHO, event, "the base branch has moved")
        if commit:
            self._after_work(n, new_commit=True)


# ------------------------------------------------------------------------- from the events


def _last(events: Sequence[Entry], what: str) -> dict[str, object] | None:
    return next((e.detail for e in reversed(events) if e.what == what), None)


def _findings(events: Sequence[Entry]) -> dict[str, str]:
    """The newest words about each cause."""
    out: dict[str, str] = {}
    for e in events:
        if isinstance(found := e.detail.get("findings"), dict):
            out |= found
    return out


def _to_settle(events: Sequence[Entry]) -> list[str]:
    """What the newest review, architect or decision wants changed."""
    found = next((e.detail["settle"] for e in reversed(events) if "settle" in e.detail), [])
    return _texts(found)


def _texts(found: object) -> list[str]:
    return [str(f) for f in found] if isinstance(found, list) else []


def _failed_output(events: Sequence[Entry], commit: str) -> str:
    last = _last(events, CHECKED) or {}
    failed = last.get("commit") == commit and last.get("ci") == Ci.FAILED.value
    return str(last.get("output") or "") if failed else ""


def _is_qa(entry: Entry, profile: str) -> bool:
    event = entry.detail.get("event")
    return (
        isinstance(event, dict) and event["type"] == QaRan.__name__ and event["profile"] == profile
    )


def _answers_before(events: Sequence[Entry]) -> list[str]:
    """What the last review said about each criterion."""
    return _texts(
        next((e.detail["answers"] for e in reversed(events) if "answers" in e.detail), [])
    )


def _last_waits(events: Sequence[Entry]) -> dict[str, str]:
    """What the newest agent with a doubt has told the owner."""
    found = next((e.detail["waits"] for e in reversed(events) if e.detail.get("waits")), {})
    return {str(k): str(v) for k, v in found.items()} if isinstance(found, dict) else {}


def _last_reviewed(events: Sequence[Entry]) -> str:
    for e in reversed(events):
        event = e.detail.get("event")
        if isinstance(event, dict) and event["type"] == Reviewed.__name__:
            return str(event["commit"])
    return ""
