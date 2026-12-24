"""How each acceptance criterion is proven: declared in the ticket, looked up by a script."""

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from afk.domain.tickets import Criterion, Method, Proof

NO_PROOF = "no proof declared"
NEEDS_NAME = {
    Method.CI: "names no CI test",
    Method.AFTER_MERGE: 'says not what to check after the merge ("run push", a CI job or a test)',
}

_AFTER_MERGE = re.compile(r"after[ -]merge", re.IGNORECASE)
# Facts that only the run history holds.
_RUNS = re.compile(
    r"\b(push run|pull_request run|workflow runs?|hosted runs?|actions runs?|run links?)\b",
    re.IGNORECASE,
)
# Facts that a program has to show; reading the change is not enough.
_RUNTIME = re.compile(r"\b(smoke|emulator|simulator)\b", re.IGNORECASE)
_DOCUMENT = re.compile(r"\b(README|guide|document(s|ed|ation)?|checklist)\b", re.IGNORECASE)
_BY_HAND = re.compile(r"\b(manual(ly)?|physical|by hand)\b", re.IGNORECASE)
_FILE = re.compile(r"\S+\.(mjs|js|ts|kt|kts|java|swift|py|sh|yml|yaml)", re.IGNORECASE)
_RUN_CHECK = re.compile(r"run (\w+)")
_SHOWN = 8
_LONG_LABEL = 12


class Outcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class CiCase:
    id: str
    outcome: Outcome


@dataclass(frozen=True)
class CiJob:
    name: str
    conclusion: str  # as GitHub names it: success, failure, skipped, ...
    cases: tuple[CiCase, ...] = ()
    log_lines: tuple[str, ...] = ()  # lines that report a result in a form nobody parsed


@dataclass(frozen=True)
class WorkflowRun:
    name: str
    event: str
    conclusion: str
    url: str = ""


def proof_problems(criteria: Iterable[Criterion], profiles: Collection[str] = ()) -> list[str]:
    """What is wrong with the declared proofs; empty when every criterion has a usable one."""
    out = []
    for c in criteria:
        if c.proof is None:
            out.append(f"{c.id}: {NO_PROOF}")
        else:
            out += [
                f"{c.id}: {p}"
                for p in (_name_problem(c.proof, profiles), _method_problem(c.text, c.proof.method))
                if p
            ]
    return out


def lacks_only_proofs(criteria: Iterable[Criterion], problems: Collection[str]) -> list[str]:
    """The criteria without a proof, if nothing else is wrong with the ticket."""
    missing = [c.id for c in criteria if c.proof is None]
    return missing if set(problems) == {f"{i}: {NO_PROOF}" for i in missing} else []


def _name_problem(proof: Proof, profiles: Collection[str]) -> str:
    name = proof.name.strip()
    if proof.method in NEEDS_NAME and not name:
        return NEEDS_NAME[proof.method]
    if proof.method is Method.CI and _FILE.fullmatch(name):
        return f"{name} is a file; name the test case or the CI job"
    if proof.method is Method.QA and name not in profiles:
        known = ", ".join(sorted(profiles)) or "none"
        return f"QA profile {name!r} is not configured (configured: {known})"
    return ""


def _method_problem(text: str, method: Method) -> str:
    if says_after_merge(text) != (method is Method.AFTER_MERGE):
        return '"(after merge)" in the text and the after_merge method go together'
    if _about(_RUNS, text) and method not in (Method.RUNS, Method.AFTER_MERGE):
        return "is about CI runs; declare runs"
    if method is Method.DIFF and _about(_RUNTIME, text) and not _about(_DOCUMENT, text):
        return "needs something to run; a diff can't prove it"
    return ""


def says_after_merge(text: str) -> bool:
    return bool(_AFTER_MERGE.search(text))


def needs_care(criteria: Iterable[Criterion]) -> list[str]:
    """Criteria that an ordinary CI test probably does not prove."""
    return [c.id for c in criteria if any(_about(p, c.text) for p in (_RUNS, _RUNTIME, _BY_HAND))]


def required_profiles(criteria: Iterable[Criterion]) -> tuple[str, ...]:
    """The QA profiles a ticket asks for. Only a declaration counts, never a name in its text."""
    names = [c.proof.name for c in criteria if c.proof and c.proof.method is Method.QA]
    return tuple(dict.fromkeys(names))


def look_up(name: str, jobs: Sequence[CiJob]) -> tuple[bool, str]:
    """Whether CI proves this test case or job, and what it shows for it.

    A test case decides before a job of the same name, and a line in a log is never proof.
    """
    key = _words(name)
    hits = {
        (j.name, c.id): c.outcome
        for j in jobs
        for c in j.cases
        if _same_case(key, _words(c.id)) or key in _words(c.id).split(" ")
    }
    if hits:
        bad = [k for k, v in hits.items() if v is not Outcome.PASSED]
        shown = "; ".join(
            f"{job}: {case} = {hits[job, case]}"
            for job, case in (bad + [k for k in hits if k not in bad])[:_SHOWN]
        )
        return not bad, f"{len(hits)} matching case(s), {len(bad)} not passed: {shown}"
    for j in jobs:
        if j.name.strip().lower() == name.strip().lower():
            return j.conclusion == "success", f"CI job {j.name}: {j.conclusion or 'unknown'}"
    for j in jobs:
        for line in j.log_lines:
            if key and key in _words(line):
                return False, f"only a log line in {j.name}: {line[:200]}"
    return False, "NOT FOUND by this name in CI; look for the test in the change"


def after_merge_result(
    check: str, jobs: Sequence[CiJob], runs: Sequence[WorkflowRun]
) -> tuple[bool | None, str]:
    """Whether the merge commit proves it, and what was found. None: no script can decide it."""
    listing = (
        "; ".join(f"{r.name} event={r.event} {r.conclusion} {r.url}".rstrip() for r in runs)
        or "no runs"
    )
    if not check:
        return None, f"the ticket does not say what to check. Runs on the merge commit: {listing}"
    asked = _RUN_CHECK.fullmatch(check)
    if not asked:
        return look_up(check, jobs)
    by_workflow: dict[str, list[WorkflowRun]] = {}
    for r in runs:
        if r.event == asked.group(1):
            by_workflow.setdefault(r.name, []).append(r)
    # Exactly one run per workflow: a second one means the trigger is wrong.
    passed = bool(by_workflow) and all(
        len(rs) == 1 and rs[0].conclusion == "success" for rs in by_workflow.values()
    )
    return passed, f"{check}: {listing}"


def evidence_lines(
    criteria: Iterable[Criterion],
    jobs: Sequence[CiJob] | None = None,
    profiles: Mapping[str, str] | None = None,
    history: Sequence[str] = (),
) -> list[str]:
    """For the reviewer: one line per criterion with its declared proof and what was found."""
    return [
        f"- {c.id} [{c.proof.method}] {_found(c.proof, jobs, profiles or {}, history)}"
        for c in criteria
        if c.proof
    ]


def _found(
    proof: Proof, jobs: Sequence[CiJob] | None, profiles: Mapping[str, str], history: Sequence[str]
) -> str:
    match proof.method:
        case Method.CI:
            read = (
                "CI was not read for this review" if jobs is None else look_up(proof.name, jobs)[1]
            )
            return f"{proof.name} -> {read}"
        case Method.QA:
            return f"{proof.name} -> {profiles.get(proof.name) or 'no result on this commit'}"
        case Method.RUNS:
            return "; ".join(history) or "no run history was read"
        case Method.AFTER_MERGE:
            return f"{proof.name} -> checked on the merge commit, not now"
        case Method.DIFF:
            return "judge it from the change and the source"


def _about(pattern: re.Pattern[str], text: str) -> bool:
    """Whether a criterion speaks of this. Code marks don't matter: `pull_request` run."""
    return bool(pattern.search(text.replace("`", "")))


def _words(name: str) -> str:
    """One spelling for a test name across test tools.

    XCTest '-[Module.Class method]', Swift Testing 'method()', Gradle 'Class > method()', JUnit
    'package.Class.method' and 'Class.method' in a ticket all become lower-case words.
    """
    text = name.strip().lower().replace("-[", " ").replace("()", "")
    text = re.sub(r"[\[\]'\"`]", " ", text)
    return re.sub(r"(?:\s*>\s*|[.#$/:\s])+", " ", text).strip()


def _same_case(key: str, case: str) -> bool:
    if not key or not case:
        return False
    if f" {key} " in f" {case} " or f" {case} " in f" {key} ":
        return True
    # Part of a longer label counts only when it is long enough to mean this one.
    return " " in key and len(key) >= _LONG_LABEL and key in case
