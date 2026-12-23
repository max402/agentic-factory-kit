# Agent instructions

## Memory and plans

- The memory and plans for this project live outside this repository, in `~/IdeaProjects/llm-memory/afk`. The plans are in `plans/` there; start with `plans/README.md`.
- Read them before planning or changing anything here, and record plan changes and lasting decisions there.
- They are private and this repository is public. Never commit, quote or copy their content into this repository, its issues or its pull requests.

## Commits and pushes

- Do not push each small change, in any repository. Recording one answer from the owner is a small change. Commit it locally and push the collected commits together when a larger piece of work is finished or the owner asks for a push.
- In `llm-memory`, commit directly on `main` and create no branches, but do not push after every answer or detail.
- In this repository, collect small changes on a branch.

## Code

- `scripts/check.sh` runs everything CI runs. Run it before each commit.
- `src/afk/domain` holds the rules as pure functions: no files, no clock, no network, no import from another part of afk.
- `tests/test_architecture.py` says which part may import what. A new part needs an entry there.
- The core uses the standard library only. Vendor, model and agent names appear only in `providers`.
- Create `private-names.txt` (ignored by git) with one name per line that must never be published. A test then searches the repository for them.
