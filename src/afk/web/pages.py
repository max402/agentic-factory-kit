"""The pages. They only show; what they say about answering is for the chat."""

from collections.abc import Iterable, Sequence
from datetime import datetime
from itertools import zip_longest
from urllib.parse import urlencode

from afk.board.store import Decision, Entry
from afk.domain.lifecycle import State
from afk.domain.milestones import Progress
from afk.domain.tickets import Kind, Lane, Ticket
from afk.engine.around import Around, Plan
from afk.engine.screens import (
    BoardScreen,
    Card,
    Changed,
    Day,
    DecisionScreen,
    Factory,
    Head,
    Results,
    TicketScreen,
    Today,
    Work,
    seconds,
)
from afk.web import words
from afk.web.html import Html, Part, el, join, linked

SCREENS = (("/", "Today"), ("/board", "Board"), ("/factory", "Factory"), ("/results", "Results"))
COLUMNS = (
    ("Being described", {State.IDEA, State.SHAPING}),
    ("Ready", {State.READY}),
    ("Being built", {State.BUILDING, State.REPAIRING}),
    ("In review", {State.CHECKING, State.REVIEWING}),
    ("Last step", {State.MERGING, State.VERIFYING}),
)
MOST_CELLS = 40  # a milestone with more parts gets a bar
MOST_EVENTS = 60
LONG = 400  # characters of a reason; the rest folds away


def page(head: Head, here: str, title: str, *inside: Part) -> Html:
    around = head.around
    links = [
        el("a", name, href=path, aria_current="page" if path == here else None)
        for path, name in SCREENS
    ]
    waits = el("a", f"{head.waiting} for you", href="/", class_="asks") if head.waiting else None
    return join(
        Html("<!doctype html>"),
        el(
            "html",
            el(
                "head",
                el("meta", charset="utf-8"),
                el("meta", name="viewport", content="width=device-width, initial-scale=1"),
                el("meta", name="color-scheme", content="dark"),
                el("title", f"{title} - {around.project.key}"),
                el("link", rel="stylesheet", href="/style.css"),
                el("script", src="/live.js", defer=""),
            ),
            el(
                "body",
                el(
                    "header",
                    el(
                        "div",
                        el("strong", around.project.key),
                        el("nav", links, aria_label="Screens"),
                        el("p", waits, el("span", _status(head)), id="status"),
                    ),
                ),
                el("main", *inside),
            ),
            lang="en",
        ),
    )


def _status(head: Head) -> str:
    if not head.around.process:
        return "afk does not run"
    if head.around.paused:
        return "Paused, nothing new starts"
    return f"Running, {words.count(head.agents, 'agent')} at work"


def problem(title: str, text: str) -> Html:
    """Without a head, because the board may be what is missing."""
    return join(
        Html("<!doctype html>"),
        el(
            "html",
            el(
                "head",
                el("meta", charset="utf-8"),
                el("meta", name="viewport", content="width=device-width, initial-scale=1"),
                el("title", title),
                el("link", rel="stylesheet", href="/style.css"),
            ),
            el("body", el("main", el("h1", title), el("p", text), _link("/", "Go to Today"))),
            lang="en",
        ),
    )


# -------------------------------------------------------------------------------- pieces


def _link(path: str, *inside: Part) -> Html:
    return el("a", *inside, href=path)


def _section(title: str, *inside: Part, note: str = "") -> Html:
    return el("section", el("h2", title), el("p", note, class_="quiet") if note else None, *inside)


def _columns(wide: Sequence[Part], narrow: Sequence[Part]) -> Html:
    return el("div", el("div", *wide), el("div", *narrow), class_="columns")


def _name(around: Around, t: Ticket) -> Html:
    return join(_link(f"/ticket/{t.number}", t.title), " ", _tag(around.name(t.number)))


def _tag(text: str) -> Html:
    return el("span", text, class_="quiet nowrap")


def _text(text: str, around: Around) -> Html:
    """A long one shows its beginning."""
    text = text.strip()
    if len(text) <= LONG:
        return el("p", linked(text, around.project.key), class_="text")
    start = text[:LONG].rsplit(" ", 1)[0]
    return el(
        "details",
        el("summary", linked(start, around.project.key), " …"),
        el("p", linked(text[len(start) :].strip(), around.project.key), class_="text"),
    )


def _rows(rows: Iterable[tuple[Part, Part]]) -> Html | None:
    """A main thing on the left and what belongs to it on the right."""
    found = [el("li", el("div", a), el("div", b)) for a, b in rows]
    return el("ul", *found, class_="rows") if found else None


def _decision_row(d: Decision, *more: Part) -> Html:
    title = el("a", d.chosen or d.question, href=f"/decision/{d.number}", class_="title")
    question = el("p", d.question, class_="quiet") if d.chosen else None
    return el("li", el("b", d.number), el("div", title, question, *more))


def _bar(share: float) -> Html:
    width = round(max(0.0, min(1.0, share)) * 1000)
    return el(
        "svg",
        el("rect", class_="track", width=1000, height=10),
        el("rect", class_="fill", width=width, height=10),
        class_="bar",
        viewBox="0 0 1000 10",
        preserveAspectRatio="none",
        aria_hidden="true",
    )


# --------------------------------------------------------------------------------- today


def today(around: Around, t: Today) -> list[Part]:
    r, now = t.report, around.now
    wide = [
        _waits(r.waiting),
        _section(
            "Decided by afk",
            el("ul", *(_decision_row(d) for d in reversed(r.decided)), class_="numbered"),
            _smaller(r.small),
            note="Work goes on. Say so if you want something else.",
        )
        if r.decided
        else None,
        _section(
            "What you changed",
            el("ul", *(_decision_row(c.decision, _carried(c, now)) for c in t.changed),
               class_="numbered"),
        )
        if t.changed
        else None,
        _told("Not going smoothly", r.trouble, around),
        _told("Not proven after the merge", r.unproven, around),
        _told("Put aside", r.parked, around),
        _told("Finished", [(n, title, _try(r.try_it.get(n))) for n, title in r.finished], around),
        _told("Found by afk on the way", [(n, title, "") for n, title in r.found], around),
        _told(
            "Split, because one ticket was too big",
            [(n, x, f"Now {', '.join(map(around.name, new))}. {y}") for n, x, new, y in r.split],
            around,
        ),
    ]  # fmt: skip
    narrow = [
        *(_milestone(m, t.expected_before.get(m.number), now) for m in r.milestones if m.total),
        _section("At work now", _works(around, t.working)) if t.working else None,
        _section("Since your last talk", el("p", _in_short(t))),
    ]
    quiet = not any(wide)
    return [
        el("p", f"{datetime.fromtimestamp(now).astimezone():%A %-d %B}. Since your last talk"
           + (f" {words.when(seconds(t.talk.at), now)}" if t.talk else ""), class_="quiet"),
        el("h1", _headline(t)),
        el("p", t.talk.state, class_="big state") if t.talk and t.talk.state else None,
        _columns([el("p", "There is nothing new to tell.")] if quiet else wide, narrow),
    ]  # fmt: skip


def _try(how: str | None) -> str:
    return f"Try it: {how}" if how else ""


def _headline(t: Today) -> str:
    r = t.report
    first = (
        f"{words.count(len(r.waiting), 'decision')} {'waits' if len(r.waiting) == 1 else 'wait'}"
        " for you"
        if r.waiting
        else "Nothing waits for you"
    )
    if r.trouble:
        verb = "is" if len(r.trouble) == 1 else "are"
        return f"{first}. {words.count(len(r.trouble), 'ticket')} {verb} not going smoothly"
    if r.finished:
        verb = "is" if len(r.finished) == 1 else "are"
        return f"{first}. {words.count(len(r.finished), 'ticket')} {verb} finished"
    return first


def _smaller(number: int) -> Html | None:
    if not number:
        return None
    return el("p", f"And {words.count(number, 'smaller decision')}.", class_="quiet")


def _in_short(t: Today) -> str:
    r = t.report
    done = words.count(len(r.finished), "ticket")
    return f"{done} finished, {words.count(r.sent_back, 'change')} sent back by a review."


def _waits(waiting: Sequence[Decision]) -> Html | None:
    if not waiting:
        return None
    asked = [
        el(
            "div",
            el("a", f"{d.number}. {d.question}", href=f"/decision/{d.number}", class_="big"),
            el("p", f"Gone for good: {d.lost}") if d.lost else None,
            el("p", "Tell the coordinator ", _answers(d), "."),
        )
        for d in waiting
    ]
    return el("section", el("h2", "Waits for you"), *asked, class_="asks box")


def _answers(d: Decision) -> Html:
    return join(el("b", f"“{d.number} yes”"), " or ", el("b", f"“{d.number} no”"))


def _carried(c: Changed, now: float) -> Html:
    if not c.follow:
        return el("p", f"You said so {words.when(c.at, now)}.", class_="quiet")
    state = words.STATES[c.follow.state].lower()
    link = _link(f"/ticket/{c.follow.number}", "The ticket for it")
    return el("p", link, f" is {state}." if state != "an idea" else " waits.", class_="quiet")


def _told(title: str, items: Sequence[tuple[int, str, str]], around: Around) -> Html | None:
    if not items:
        return None
    rows = [
        el(
            "li",
            _link(f"/ticket/{n}", name),
            " ",
            _tag(around.name(n)),
            _text(why, around) if why else None,
        )
        for n, name, why in items
    ]
    return _section(title, el("ul", *rows, class_="list"))


def _milestone(m: Progress, before: float | None, now: float) -> Html:
    cells = [el("i", class_="done" if n < m.done else None) for n in range(m.total)]
    return el(
        "section",
        el("h2", m.title),
        el("p", el("b", f"{m.done} of {m.total}", class_="large"), " done"),
        el("div", *cells, class_="cells", aria_hidden="true")
        if m.total <= MOST_CELLS
        else _bar(m.done / m.total),
        el("p", *_expected(m, before, now)),
    )


def _expected(m: Progress, before: float | None, now: float) -> list[Part]:
    if m.done == m.total:
        return ["Nothing is left in it."]
    if m.expected is None:
        return ["No date yet: too little was finished lately."]
    date = words.day(m.expected, now)
    said: list[Part] = [el("b", f"Expected {date}.")]
    if before is not None and (was := words.day(before, now)) != date:
        said.append(f" Yesterday it was {was}.")
    return said


def _works(around: Around, working: Sequence[Work]) -> Html | None:
    return _rows(
        (
            [
                _name(around, w.ticket),
                el("p", words.ACTIONS.get(w.action, w.action), class_="quiet"),
            ],
            [
                el("b", w.agent or "afk itself"),
                el("p", _role_and_time(w, around.now), class_="quiet"),
            ],
        )
        for w in working
    )


def _role_and_time(w: Work, now: float) -> str:
    role = words.ROLES.get(w.role, w.role)
    return f"{role}, for {words.lasted(now - w.begun)}" if w.begun else ""


# ------------------------------------------------------------------------------ decision


def decision(around: Around, s: DecisionScreen) -> list[Part]:
    d, key = s.decision, around.project.key
    waits = d.state == "waiting"
    by_owner = bool(s.changed) or d.state == "approved"
    status = words.DECISIONS[d.state] if waits or by_owner else words.DECISIONS["accepted"]
    why = "Why you are asked" if waits else "Why"
    if s.changed:
        why = "Why afk had decided otherwise"
    options = [
        el(
            "li",
            el("b", option),
            " ",
            el("span", "chosen", class_="chip") if option == d.chosen else None,
            el("p", effect, class_="quiet") if effect else None,
        )
        for option, effect in zip_longest(d.options, d.effects[: len(d.options)], fillvalue="")
    ]
    wide = [
        el("p", el("span", f"{d.number}. {status}", class_="asks chip" if waits else "chip")),
        el("h1", linked(d.question, key)),
        _section("What counts now", el("p", linked(d.chosen, key), class_="big"))
        if d.chosen
        else None,
        _section("The options", el("ul", *options, class_="list")) if options else None,
        _section("Gone for good with a yes", el("p", d.lost)) if d.lost else None,
        _section("What the agent advises", el("p", d.advice)) if d.advice else None,
        _section(why, _text(d.why, around)) if d.why else None,
        _section("What you said", el("p", d.words)) if d.words else None,
    ]
    narrow = [
        _say(d),
        _section("How to take it back", el("p", linked(d.undo, key))) if d.undo else None,
        _section(
            "It is about",
            el("p", _name(around, s.ticket)),
            el("p", words.STATES[s.ticket.state], class_="quiet"),
        )
        if s.ticket
        else None,
        _section("What followed", _carried(s.changed, around.now)) if s.changed else None,
        _section("Asked" if waits else "Decided", el("p", words.when(seconds(d.at), around.now))),
    ]
    return [el("p", _link("/", "Back to Today"), class_="back"), _columns(wide, narrow)]


def _say(d: Decision) -> Html:
    if d.state == "waiting":
        return el(
            "section",
            el("h2", "Tell the coordinator"),
            el("p", _answers(d), class_="big"),
            el("p", "It cannot be undone, so nothing happens until you answer."),
            class_="asks box",
        )
    return el(
        "section",
        el("h2", "If you want something else"),
        el("p", f"“change decision {d.number} to: …”", class_="big"),
        el("p", "Tell the coordinator. Work goes on until then."),
        class_="box",
    )


# ------------------------------------------------------------------------------- factory


def factory(around: Around, f: Factory) -> list[Part]:
    agents = sum(bool(w.agent) for w in f.working)
    verb = "is" if agents == 1 else "are"
    title = f"{words.count(agents, 'agent')} {verb} at work" if agents else "No agent is at work"
    queue = [
        el(
            "li",
            el("b", place),
            el(
                "div",
                _name(around, t),
                el("p", words.ACTIONS.get(action, action), class_="quiet"),
            ),
        )
        for place, (t, action) in enumerate(f.queue[:10], 1)
    ]
    more = len(f.queue) - len(queue)
    wide = [
        _section("At work now", _works(around, f.working)) if f.working else None,
        _section(
            "Comes next",
            el("ol", *queue, class_="numbered") if queue else el("p", "Nothing can start now."),
            el("p", f"And {more} more.", class_="quiet") if more > 0 else None,
        ),
        _section(
            "Not at work, and why",
            _rows(
                (
                    linked(i.why, around.project.key) if i.why else "Nothing to do for it",
                    [
                        el("b", i.agent),
                        el("p", ", ".join(words.ROLES[r] for r in i.roles), class_="quiet"),
                    ],
                )
                for i in f.idle
            ),
        )
        if f.idle
        else None,
    ]
    narrow = [
        _section("How much of the plans is used", *(_plan(p, around.now) for p in f.plans)),
        _section("Waits for you", el("ul", *map(_decision_row, f.waiting), class_="numbered"))
        if f.waiting
        else None,
    ]
    return [el("h1", title), _columns(wide, narrow)]


def _plan(plan: Plan, now: float) -> Html:
    said: list[Part] = [el("h3", plan.name)]
    if plan.own_server:
        return el("div", *said, el("p", "An own server without a limit", class_="quiet"))
    if plan.reading.pause > now:
        said.append(el("p", f"Met its limit. Goes on {words.when(plan.reading.pause, now)}"))
    if plan.reading.unknown:
        said.append(el("p", f"Not known: {plan.reading.unknown}"))
    for w in plan.reading.windows:
        # A reading from before the reset says nothing about now.
        if w.resets_at and w.resets_at < now:
            said.append(el("p", f"{w.name}: has started again since the last look"))
            continue
        ends = f", starts again {words.when(w.resets_at, now)}" if w.resets_at else ""
        said += [_bar(w.used / 100), el("p", f"{w.name}: {w.used:.0f} % used{ends}")]
    read = f"Looked at {words.when(plan.at, now)}" if plan.at else "Not looked at yet"
    return el("div", *said, el("p", read, class_="quiet"))


# --------------------------------------------------------------------------------- board


def board(around: Around, b: BoardScreen, epic: int, lane: str) -> list[Part]:
    """`epic` 0 and an empty `lane` show all."""

    def wanted(cards: Sequence[Card]) -> list[Card]:
        return [
            c
            for c in cards
            if (not epic or (c.epic and c.epic.number == epic))
            and (not lane or c.ticket.lane == lane)
        ]

    def choice(name: str, chosen: bool, **query: object) -> Html:  # noqa: FBT001
        asked = urlencode({k: v for k, v in query.items() if v})
        path = f"/board?{asked}" if asked else "/board"
        return el("a", name, href=path, aria_current="true" if chosen else None)

    epics = [choice(e.title, epic == e.number, milestone=e.number, lane=lane) for e in b.epics]
    lanes = [choice(x.value.capitalize(), lane == x, milestone=epic, lane=x.value) for x in Lane]
    cards = wanted(b.cards)
    aside = [c for c in cards if c.ticket.state is State.PARKED]
    finished = wanted(b.finished)
    return [
        el("h1", f"{words.count(len(cards), 'open ticket')}"),
        el(
            "div",
            _choices("Milestone", choice("All", not epic, lane=lane), *epics) if epics else None,
            _choices("Care", choice("All", not lane, milestone=epic), *lanes),
            class_="filters",
        ),
        el(
            "div",
            *(
                _column(name, [c for c in cards if c.ticket.state in states], around)
                for name, states in COLUMNS
            ),
            class_="board",
        ),
        _column("Put aside", aside, around, row=True) if aside else None,
        _column("Finished since your last talk", finished, around, row=True) if finished else None,
    ]


def _choices(name: str, *links: Html) -> Html:
    return el(
        "div", el("p", name, class_="quiet"), el("div", *links), role="group", aria_label=name
    )


def _column(name: str, cards: Sequence[Card], around: Around, *, row: bool = False) -> Html:
    return el(
        "section",
        el("h2", name, " ", _tag(str(len(cards)))),
        el("div", *(_card(c, around) for c in cards)) if cards else el("p", "None", class_="quiet"),
        class_="row" if row else None,
    )


def _card(c: Card, around: Around) -> Html:
    t = c.ticket
    if c.asks:
        said = "Waits for you"
    elif c.working:
        said = f"{words.STATES[t.state]}, now"
    elif t.waiting:
        said = "Held up"
    elif t.state in {State.IDEA, State.CHECKING, State.REPAIRING}:
        said = words.STATES[t.state]
    else:
        said = ""
    return el(
        "a",
        el("b", t.title),
        el("span", " · ".join(x for x in (around.name(t.number), said) if x)),
        href=f"/ticket/{t.number}",
        class_="card asks" if c.asks else "card working" if c.working else "card",
    )


# -------------------------------------------------------------------------------- ticket


def ticket(around: Around, s: TicketScreen) -> list[Part]:
    t, key, now = s.ticket, around.project.key, around.now
    kind = {Kind.BUG: "Bug", Kind.EPIC: "Group of tickets"}.get(t.kind, "Ticket")
    wide = [
        el("p", f"{kind} {around.name(t.number)}", class_="quiet"),
        el("h1", t.title),
        _text(t.story, around) if t.story else None,
        _now(around, s),
        _section("Its parts", el("ul", *(_part(around, p) for p in s.parts), class_="list"))
        if s.parts
        else None,
        _section(
            "What must be true at the end",
            _rows(
                (
                    linked(c.text, key),
                    _text(s.proofs[c.id], around)
                    if c.id in s.proofs
                    else el("span", "Not proven yet", class_="quiet"),
                )
                for c in t.criteria
            ),
        )
        if t.criteria
        else None,
        _section("What happened", _events(around, s.events)),
    ]
    narrow = [
        _section(
            "Waits for you", el("ul", *map(_decision_row, s.asks), class_="numbered")
        )
        if s.asks
        else None,
        _section("Belongs to", el("p", _name(around, s.epic))) if s.epic else None,
        _section("Waits for", el("ul", *(_part(around, w) for w in s.waits_for), class_="list"))
        if s.waits_for
        else None,
        _section(
            "Decisions", el("ul", *map(_decision_row, s.decisions), class_="numbered")
        )
        if s.decisions
        else None,
        _section(
            "Care", el("p", {"fast": "Fast: small and safe", "standard": "Standard"}.get(
                t.lane.value, "Careful: more reviews")),
        ),
        _section("Used so far", el("p", f"{words.amount(s.tokens)} tokens")) if s.tokens else None,
        _section("Last change", el("p", words.when(seconds(s.events[-1].at), now)))
        if s.events
        else None,
    ]  # fmt: skip
    return [el("p", _link("/board", "Back to the board"), class_="back"), _columns(wide, narrow)]


def _part(around: Around, t: Ticket) -> Html:
    return el("li", _name(around, t), el("p", words.STATES[t.state], class_="quiet"))


def _now(around: Around, s: TicketScreen) -> Html:
    more = s.why[:1].upper() + s.why[1:]
    if s.work and s.work.agent:
        more = f"{s.work.agent}, {_role_and_time(s.work, around.now)}"
    return el(
        "section",
        el("h2", "Now"),
        el("p", words.STATES[s.ticket.state], class_="big"),
        el("p", linked(more, around.project.key)) if more else None,
        class_="asks box" if s.asks else "box",
    )


def _events(around: Around, events: Sequence[Entry]) -> Html:
    told = [(e, text) for e in events if (text := _event(e))]
    rows = [
        el(
            "li",
            el("div", words.when(seconds(e.at), around.now), class_="quiet"),
            el(
                "div",
                el("b", text),
                " ",
                _tag(e.who),
                _text(e.why, around) if e.why else None,
            ),
        )
        for e, text in reversed(told[-MOST_EVENTS:])
    ]
    more = len(told) - len(rows)
    rest = el("p", f"And {more} earlier ones.", class_="quiet") if more else None
    return join(el("ol", *rows, class_="events"), rest)


def _event(e: Entry) -> str:
    """Empty: nothing that tells the reader anything."""
    state = e.detail.get("state")
    if e.what == "moved" and isinstance(state, list):
        return words.STATES[State(state[-1])]
    if e.what == "ran":
        role = words.ROLES.get(str(e.detail["role"]), str(e.detail["role"]))
        time = float(str(e.detail.get("seconds") or 0))  # the first runs did not note it
        return f"The {role} worked" + (f" for {words.lasted(time)}" if time else "")
    if e.what == "history":
        return _step_of_history(e.detail["event"])
    return {
        "created": "Written down",
        "wasted": "A run came to nothing",
        "failed": "Something failed",
        "away": "Something could not be reached",
        "merged": "Merged",
        "proven": "Proven after the merge",
        "unproven": "Not proven after the merge",
        "split": "Split into smaller tickets",
        "decision": "Decision",
        "edited": "Changed",
        "withdrawn": "Pull request closed",
    }.get(e.what, "")


def _step_of_history(event: object) -> str:
    if not isinstance(event, dict):
        return ""
    if event["type"] == "Reviewed":
        return {
            "approved": "Approved by the review",
            "changes_requested": "Sent back by the review",
            "senior": "Sent back by the review, to the senior",
            "owner": "Not accepted by the last review",
        }.get(event["verdict"], "The review waits for something")
    if event["type"] == "ArchitectReviewed":
        return "Approved by the architect" if event["approved"] else "Sent back by the architect"
    if event["type"] == "QaRan":
        return "Tried out"
    return {
        "OwnerAnswered": "You answered",
        "AfkDecided": "afk decided",
        "BaseConflict": "Does not fit the newest code",
    }.get(event["type"], "")


# ------------------------------------------------------------------------------- results


def results(r: Results) -> list[Part]:
    title = f"{words.count(r.finished, 'ticket')} finished in {len(r.days)} days"
    at_once = f"{r.at_once} of them passed every review at once." if r.finished else ""
    agents = [
        el(
            "tr",
            el("th", a.name, scope="row"),
            el("td", ", ".join(sorted(words.ROLES.get(x, x) for x in a.roles))),
            el("td", a.runs, class_="number"),
            el("td", a.wasted, class_="number"),
            el("td", words.lasted(a.seconds) if a.seconds else "not noted", class_="number"),
            el("td", words.amount(a.tokens), class_="number"),
        )
        for a in r.agents
    ]
    names = ("Agent", "Role", "Runs", "Came to nothing", "Worked", "Tokens")
    heads = [
        el("th", x, scope="col", class_="number" if i > 1 else None) for i, x in enumerate(names)
    ]
    table = el("table", el("thead", el("tr", *heads)), el("tbody", *agents))
    return [
        el("h1", title),
        el("p", at_once) if at_once else None,
        el(
            "div",
            _chart("Tickets finished", r.days, [d.finished for d in r.days]),
            _chart("Changes sent back by a review", r.days, [d.sent_back for d in r.days]),
            _chart("Tokens used, in millions", r.days, [round(d.tokens / 1e6, 1) for d in r.days]),
            _chart("Your minutes in talks", r.days, [round(d.talked) for d in r.days])
            if any(d.talked for d in r.days)
            else None,
            class_="charts",
        ),
        _section(
            "The agents",
            el("div", table, class_="scroll") if agents else el("p", "None has worked yet."),
        ),
    ]


def _chart(title: str, days: Sequence[Day], values: Sequence[float]) -> Html:
    most, inside = max([*values, 1]), []
    for i, (d, value) in enumerate(zip(days, values, strict=True)):
        height, x = round(value / most * 100), i * 40
        middle = {"x": x + 20, "text_anchor": "middle"}
        inside += [
            el("rect", class_="fill", x=x + 6, y=120 - height, width=28, height=height, rx=3)
            if value
            else None,
            el("text", f"{value:g}", y=114 - height, class_="strong", **middle) if value else None,
            el("text", d.day.day, y=138, **middle),
        ]
    return el(
        "figure",
        el("figcaption", title),
        el(
            "svg",
            el("rect", class_="line", x=0, y=120, width=40 * len(days), height=1),
            *inside,
            viewBox=f"0 0 {40 * len(days)} 144",
            role="img",
            aria_label=f"{title}: "
            + ", ".join(f"{d.day:%d %b} {v:g}" for d, v in zip(days, values, strict=True)),
        ),
    )
