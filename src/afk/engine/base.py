"""Notices that the base branch is red, and lets nobody merge until it is repaired."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from afk.board.store import Board
from afk.domain.base import BaseCi, Next, holds_merges, next_for_base
from afk.domain.history import Ci
from afk.domain.lifecycle import State
from afk.domain.priority import open_blockers
from afk.domain.tickets import Kind, Priority, Ticket

RED, GREEN = "base_red", "base_green"  # board events, on the ticket that repairs it
MERGED = "merged"


@dataclass(frozen=True)
class BaseBranch:
    board: Board
    name: str

    def bugs(self) -> list[int]:
        """The tickets that repair it, since it became red. None: it is not red."""
        out: list[int] = []
        for e in self.board.noted(RED, GREEN):
            out = [*out, e.ticket] if e.what == RED else []
        return out

    def look(
        self, ask: Callable[[], BaseCi], holds: Callable[[str, str], bool]
    ) -> Callable[[], tuple[BaseCi, bool]]:
        """For a thread: what CI says, and whether it has seen the last repair."""
        bugs = self.bugs()
        merged = [e for e in self.board.events(bugs[-1]) if e.what == MERGED] if bugs else []
        repair = str(merged[-1].detail.get("commit") or "") if merged else ""

        def work() -> tuple[BaseCi, bool]:
            said = ask()
            return said, said.ci is Ci.FAILED and bool(repair) and holds(said.commit, repair)

        return work

    def take_in(self, said: BaseCi, who: str, *, repair_was_in: bool) -> str:
        """Writes down what follows. Returns it in words, or nothing."""
        bugs = self.bugs()
        newest = self.board.ticket(bugs[-1]).state if bugs else None
        step = next_for_base(said.ci, len(bugs), newest, repair_was_in=repair_was_in)
        if step is Next.NOTHING:
            return ""
        with self.board.write():
            if step is Next.GREEN:
                self.board.note(bugs[-1], who, GREEN, f"{self.name} is green again")
                return f"{self.name} is green again"
            story = (
                f"The checks of the branch {self.name} fail since commit {said.commit[:10]}, so no"
                f" ticket can be merged. Find the cause and repair it, so that they pass again."
                f"\n\nWhat CI says:\n\n{said.output}"
            )
            if bugs:
                story = f"An earlier repair, ticket {bugs[-1]}, was not enough.\n\n{story}"
            bug = Ticket(
                0, f"The checks of {self.name} fail", Kind.BUG, story=story, priority=Priority.P0,
                discovered_from=bugs[-1] if bugs else None,
            )  # fmt: skip
            made = self.board.add(bug, who, f"{self.name} is red")
            self.board.note(made, who, RED, "", {"commit": said.commit})
            if step is Next.LAST_BUG:
                why = f"{len(bugs)} repairs did not help"
                self.board.move(made, State.PARKED, who, why)
                return f"{self.name} is still red, {why}"
            self.board.move(made, State.SHAPING, who, "nothing can be merged before")
        return f"{self.name} is red, ticket {made} repairs it"

    def held_for(self, tickets: Mapping[int, Ticket]) -> int | None:
        """The ticket that every merge waits for."""
        bugs = self.bugs()
        return bugs[-1] if bugs and holds_merges(tickets[bugs[-1]].state) else None

    @staticmethod
    def helps(number: int, bug: int, tickets: Mapping[int, Ticket]) -> bool:
        """The ticket is the repair, a part of it, or something that the repair waits for."""
        todo, seen = [bug], set[int]()
        while todo:
            n = todo.pop()
            if n in seen or n not in tickets:
                continue
            seen.add(n)
            todo += open_blockers(tickets[n], tickets)
            todo += [t.number for t in tickets.values() if t.part_of == n]
        return number in seen

    def repaired_after(self, at: str) -> bool:
        """A repair was merged, or it became green, after this time."""
        found = self.board.noted(RED, GREEN)
        if any(e.what == GREEN and e.at >= at for e in found):
            return True
        bugs = {e.ticket for e in found if e.what == RED}
        return any(e.ticket in bugs and e.at >= at for e in self.board.noted(MERGED))
