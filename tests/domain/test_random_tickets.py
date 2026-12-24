"""Random tickets from `ready` to the end. Every step may go well, badly or nowhere."""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from afk.domain.history import (
    OWNER_ONLY,
    AfkDecided,
    ArchitectReviewed,
    BranchMoved,
    Ci,
    Event,
    Grant,
    OwnerAnswered,
    QaRan,
    QaResult,
    Reviewed,
    Senior,
    SeniorMoved,
    Worked,
    add_up,
)
from afk.domain.lanes import AUTO_MERGE
from afk.domain.lifecycle import FINISHED, State, after_work, move
from afk.domain.planner import Action, Situation, Step, Waiting, next_step, senior_available
from afk.domain.review import (
    MAX_PASSES,
    MAX_REPAIRS,
    MAX_REPAIRS_BEFORE_REVIEW,
    MAX_REQUESTS,
    Cause,
    Disposition,
    Verdict,
    judge,
)
from afk.domain.tickets import Lane

# More than any ticket can need: the owner is asked at most a few times, and between two answers
# every step uses up some budget.
ENOUGH = 200
OWNER_ANSWERS = 3


@dataclass
class World:
    """Stands in for the loop, the agents, CI and the owner."""

    draw: Callable[[st.SearchStrategy[object]], object]
    lane: Lane
    profiles: tuple[str, ...]
    auto_merge: frozenset[Lane] = AUTO_MERGE
    architect: bool = True
    state: State = State.READY
    ci: Ci = Ci.NONE
    history: list[Event] = field(default_factory=list)
    commits: int = 0
    answers: int = 0
    waits: int = 0
    risk: str = ""
    done: Counter[Action] = field(default_factory=Counter)

    def situation(self) -> Situation:
        return Situation(
            self.state,
            self.lane,
            add_up(self.history),
            self.ci,
            self.profiles,
            cannot_undo=self.risk,
            auto_merge=self.auto_merge,
            architect_on_standard=self.architect,
        )

    def chance(self, *options: object) -> object:
        return self.draw(st.sampled_from(options))

    def commit(self) -> str:
        self.commits += 1
        self.ci = Ci.PENDING
        return f"h{self.commits}"

    def head(self) -> str:
        return add_up(self.history).commit

    def take(self, step: Step) -> None:
        if step.state and step.state is not self.state:
            self.state = move(self.state, step.state)
        self.done[step.action] += 1
        getattr(self, f"on_{step.action}")(step)

    def work(self, event: Callable[[str], Event], *, pushed: object) -> None:
        self.history.append(event(self.commit() if pushed else ""))
        self.state = after_work(self.state, new_commit=bool(pushed))

    def on_build(self, _: Step) -> None:
        self.work(Worked, pushed=self.chance(True, True, False))

    on_repair = on_build

    def on_senior_attempt(self, _: Step) -> None:
        self.history.append(SeniorMoved(Senior.RUNNING))
        assert next_step(self.situation()).waiting is Waiting.SENIOR
        end = self.chance(Senior.SUBMITTED, Senior.UNABLE)
        assert isinstance(end, Senior)
        self.work(lambda c: SeniorMoved(end, c), pushed=end is Senior.SUBMITTED)

    def on_run_qa(self, step: Step) -> None:
        result = self.chance(QaResult.PASS, QaResult.PASS, *QaResult)
        assert isinstance(result, QaResult)
        good = result is QaResult.PASS
        self.history.append(
            QaRan(step.qa_profile, result, self.head(), passed=int(good), failed=int(not good))
        )

    def on_review(self, _: Step) -> None:
        s = self.situation()
        outcome = self.chance("approve", "polish", "block", "block", "block", "evidence", "scope")
        if outcome in ("evidence", "scope"):
            hold = Verdict.EVIDENCE_HOLD if outcome == "evidence" else Verdict.SCOPE_HOLD
            self.history.append(Reviewed(hold, self.head(), ci=self.ci))
            return
        known = [c.id for c in s.record.causes]
        found = [Cause(i, self.disposition()) for i in known] + [Cause(f"C{len(known) + 1}")]
        blocks = outcome == "block" or self.ci is Ci.FAILED
        verdict = judge(
            s.record.passes + 1,
            found,
            known,
            blocks=blocks,
            ci_failed=self.ci is Ci.FAILED,
            senior_available=senior_available(s),
        ).verdict
        reviewed = self.head()
        polished = self.commit() if outcome == "polish" and not blocks else ""
        self.history.append(Reviewed(verdict, reviewed, polished, self.ci, tuple(found)))
        self.state = after_work(self.state, new_commit=bool(polished))

    def disposition(self) -> Disposition:
        got = self.chance(*Disposition)
        assert isinstance(got, Disposition)
        return got

    def on_architect_review(self, _: Step) -> None:
        assert self.lane is Lane.CAREFUL or (self.lane is Lane.STANDARD and self.architect)
        self.history.append(ArchitectReviewed(bool(self.chance(True, False)), self.head()))

    def on_raise_lane(self, _: Step) -> None:
        assert self.lane is Lane.FAST
        self.lane = Lane.STANDARD

    def on_merge(self, _: Step) -> None:
        record = add_up(self.history)
        assert record.approved or record.accepted
        assert record.accepted or self.lane in self.auto_merge
        assert record.allowed or not self.risk
        assert self.ci is not Ci.FAILED
        if self.chance(False, True) and self.waits < ENOUGH // 10:
            self.waits += 1
            same = bool(self.chance(True, False))
            self.history.append(BranchMoved(self.commit(), same_change=same))
            self.state = after_work(self.state, new_commit=True)
        else:
            self.state = move(self.state, State.VERIFYING)

    def on_verify(self, _: Step) -> None:
        self.state = move(self.state, State.DONE)

    def on_ask_owner(self, _: Step) -> None:
        self.answers += 1
        if self.answers > OWNER_ANSWERS:
            self.state = move(self.state, State.CANCELLED)
            return
        grant = self.chance(*Grant)
        assert isinstance(grant, Grant)
        self.history.append(OwnerAnswered(grant))

    def on_decide(self, _: Step) -> None:
        assert self.done[Action.DECIDE] == 1
        grant = self.chance(*(g for g in Grant if g not in OWNER_ONLY))
        assert isinstance(grant, Grant)
        self.history.append(AfkDecided(grant))

    def on_park(self, _: Step) -> None:
        assert self.state is State.PARKED

    def on_wait(self, step: Step) -> None:
        """What the ticket waits for happens."""
        if step.waiting is Waiting.CI:
            broken = [Ci.ENVIRONMENT] if self.waits < ENOUGH // 10 else []
            self.waits += 1
            got = self.chance(Ci.GREEN, Ci.GREEN, Ci.FAILED, *broken)
            assert isinstance(got, Ci)
            self.ci = got
        elif self.ci is Ci.ENVIRONMENT:
            self.ci = Ci.PENDING
        else:
            assert step.waiting in (Waiting.ENVIRONMENT, Waiting.QA_MACHINE)
            profile = next(p for p in self.profiles if not self.proven(p))
            self.history.append(QaRan(profile, QaResult.PASS, self.head(), passed=1))

    def proven(self, profile: str) -> bool:
        runs = add_up(self.history).qa
        return profile in runs and runs[profile].proves


@pytest.mark.parametrize("lane", list(Lane))
@settings(max_examples=300, deadline=None, derandomize=True)
@given(
    data=st.data(),
    profiles=st.sampled_from([(), ("smoke",), ("smoke", "web")]),
    auto_merge=st.sampled_from([AUTO_MERGE, frozenset({Lane.FAST}), frozenset[Lane]()]),
    architect=st.booleans(),
    risk=st.sampled_from(["", "it drops a table"]),
)
def test_every_ticket_comes_to_an_end_within_its_limits(
    lane: Lane,
    data: st.DataObject,
    profiles: tuple[str, ...],
    auto_merge: frozenset[Lane],
    architect: bool,
    risk: str,
) -> None:
    world = World(data.draw, lane, profiles, auto_merge, architect, risk=risk)
    for _ in range(ENOUGH):
        step = next_step(world.situation())
        if step.action is Action.NOTHING:
            break
        assert step.reason
        # Somebody acts, or there is a condition that ends the wait.
        assert step.role or step.waiting
        world.take(step)
        record = add_up(world.history)
        assert record.passes <= MAX_PASSES
        assert record.requests <= MAX_REQUESTS
        assert record.repairs <= MAX_REPAIRS
        assert record.repairs_before_review <= MAX_REPAIRS_BEFORE_REVIEW
        assert world.done[Action.SENIOR_ATTEMPT] <= 1
        if lane is Lane.CAREFUL:
            assert not world.done[Action.SENIOR_ATTEMPT]
        if world.lane is Lane.FAST:
            # Sent back by the owner, a ticket gets that repair and then its own one again.
            assert world.done[Action.REPAIR] <= 1 + 2 * (world.answers + world.done[Action.DECIDE])
    assert world.state in FINISHED | {State.PARKED}
