# Agentic Factory Kit (afk)

Continuous software development by AI agents.

afk is at its beginning. It takes tickets from an idea to the merge by itself: it works them out, builds, checks, reviews, repairs and merges. That is tried in practice repositories only: one on one machine, and a small one with pull requests on GitHub.

## Set up a project

```bash
afk init
```

It looks for the coding tools and model servers on your machine, asks who may do what, shows the result, and writes it after a yes. Run it again to change something. `afk init --from FILE` takes a finished configuration and asks nothing.

The result is a file `.afk/config.toml` in the checkout:

```toml
[project]
key = "SHOP"            # in front of every ticket number
repo = "someone/shop"   # on GitHub; leave it out for a project without GitHub

[policy]
auto_merge = ["fast", "standard", "careful"]   # lanes that merge without you; [] for none
architect_on_standard = true        # the architect also reviews standard tickets

[roles]                 # who may do it; the one with the most of its plan left starts
dev = ["local-high"]
senior_dev = ["sonnet-high"]
reviewer = ["sonnet-low", "opus-medium"]   # must be stronger than the author, and level 3 or more
                        # when no reviewer has usage left, reviews wait and other work goes on

[agents.local-high]
provider = "attic"      # a tool, or a server from machine.toml
model = "my-model"
effort = "high"
level = 1               # 1 to 5: which tickets it can do, and whose work it may review

[import.levels]         # GitHub label = the level an agent needs, 1 to 3
"good first issue" = 1
```

More settings, all optional:

```toml
[project]
base = "main"           # the branch that changes are merged into

[policy]
public_ok = false       # afk may push to and merge in this public repository
deploys = false         # a merge into the base branch deploys by itself, so each one waits for you
copy_tickets = false    # copy the tickets to GitHub issues

[paths]
sensitive = ["login/*"]    # makes a ticket a careful one
cannot_undo = ["legal/*"]  # the merge waits for you

[checks]
commands = ["make test"]   # must pass on every commit, run by afk on this machine
minutes = 30

[qa.shop]                  # a way to try the product; a criterion can ask for it by its name
command = "make smoke"     # its output must say how many tests ran
task = "start the shop and buy something, the way a customer would"  # done by an agent with the role qa
minutes = 15
```

| Command | What it does |
|---|---|
| `afk ticket new`, `show`, `edit`, `list` | Tickets and their states |
| `afk ready` | The tickets that can start now, the first one first |
| `afk link SHOP-2 blocked-by SHOP-1` | Also `part-of` and `discovered-from` |
| `afk import github` | Reads the issues with the `gh` program. A second run creates nothing twice and leaves tickets alone that you changed here |
| `afk sync --dry-run` | Shows what a copy to GitHub would change |
| `afk sync` | Copies the tickets to GitHub issues, one way. Off until `copy_tickets` is true. Then `afk run` does it every five minutes. What a person changed on GitHub is left alone |

What everybody in a role should know about your project goes into `.afk/roles/dev.md`, `reviewer.md` and so on. An update of afk never touches these files.

All of them accept `--json`. The board is one file under `~/.local/share/afk/`, with a daily backup under `~/.local/state/afk/backups/`.

## The loop

```bash
afk run
```

It gives every ticket its next step until you stop it. Each ticket has a checkout of its own under `~/.afk/work/`; your own checkout is not touched. Only afk commits, pushes and merges, never with force. If afk dies in the middle, its agents go on, and the next `afk run` takes them over. After `afk stop` or when the machine went down, it repeats the open steps.

`afk restart` takes in new code of afk within seconds; the running agents go on. Checks and tries by QA start again. If the new code does not even start, the old loop goes on.

When the checks of the base branch itself fail, afk makes a bug ticket for it with the highest priority, and nothing else is merged until it is repaired. Drop that ticket to go on anyway.

| Command | What it does |
|---|---|
| `afk watch` | What afk would do now, and with which agent. Starts nothing |
| `afk run`, `stop`, `restart`, `pause`, `resume` | The loop. `pause` lets running agents finish |
| `afk run --only-proofs` | Lets the analyst add missing proofs to tickets that are ready otherwise, for example after an import. Their words stay, nothing is built or pushed |
| `afk status`, `afk why SHOP-1` | Where each ticket is, and why |
| `afk report` | The news since the last session |
| `afk decisions TEXT`, `afk change 12 "…"` | What afk decided, and how to decide something else. The report shows only the few that matter, 7 at most; `afk decisions --new` lists all since the last session |
| `afk dashboard` | Shows all of it in the browser, read-only, on this machine. `--home-network` also opens it for your phone, with a secret link |
| `afk cost --days 7` | The tokens used, by kind of work, agent and ticket |
| `afk health` | Every 3 hours fixed rules look for trouble that comes again and again: the same failure, many repairs, a ticket far dearer or slower than usual, one that stands still. The analyst judges only what is new. `--now` looks without a model |
| `afk wiki` | With `wiki = "docs/wiki"` in `[project]`, agents get the pages that fit the files of their ticket. A page names them in a line like `Files: src/shop/*`. This command lists dead links, pages about files that are gone and pages nobody gets |
| `afk lessons` | What agents have learned here and the analyst has kept; the next agents get it. `--drop 3` takes one back |
| `afk approve 14` | Allows one step that cannot be undone |
| `afk login on`, `off`, `show` | macOS: starts the loop at each login, and again after a breakdown. `show` prints the file and changes nothing |
| `afk session` | The instructions for a coding tool that goes through the news with you |
| `afk coordinator claude` | Opens that tool with these instructions. In a new project the first talk is about the product: it ends with a brief and the first milestones |
| `afk skills ~/.claude/skills` | Writes three small skills there, so that a coding tool knows by itself when to open the session, talk about a new product or explain a ticket |
| `afk session --task` | The text for a scheduled task of your coding tool, so that the session starts by itself every day |
| `afk brief` | What the product is for, as you said it. The agents who plan tickets and judge the design get it |

**What waits for you.** afk decides by itself and reports it. Only what cannot be undone waits: a merge that may lose data, release, deploy, or change access or guards, and one that an agent has doubts about. A yes counts for that one change.

**Big wishes.** What is too big for one ticket is split into parts, 8 at most. The parts are worked out and built one by one.

**After the merge.** What can be seen only then is checked by a CI job or by QA. If it is not met, afk writes a bug and works on it.

**GitHub.** afk needs two GitHub apps of yours, because nobody can approve an own change. They need write access to contents, pull requests and actions, to workflows if tickets change those, and to issues if tickets are copied. Install both on the repository and put into `machine.toml`:

```toml
[github]
writer = { app = "123", key_file = "~/.config/afk/writer.pem" }
reviewer = { app = "456", key_file = "~/.config/afk/reviewer.pem" }
```

## The agents

afk starts Claude Code, Codex and Grok Build with the plans you are signed in to, and Claude Code with model servers of your own. Grok gets only roles that write no code.

| Command | What it does |
|---|---|
| `afk agents list` | The agents of each role and the room they have |
| `afk agents try dev "…"` | Runs one agent now, outside of any ticket |
| `afk usage` | How much of each plan is used |
| `afk doctor` | What keeps agents from working, and what they could get at. Asks no model |
| `afk heavy -- COMMAND` | Runs a build or a full test when the machine has room for it |

**Plans, not bills.** An agent starts only while its plan has something left, and not when that cannot be read. During a run afk looks again every minute and stops the run when the plan is used up. If your account allows paid extra usage, a run can still go over by what it uses in that minute. Turn paid usage off at the provider to exclude that.

**What an agent cannot reach.** Agents run as your user, in a sandbox that keeps them out of sign-ins, keys, the keychain, browser profiles, the histories of the coding tools, and the board. Writing agents write only into their folder and the caches of build tools, not into the git data. They get no GitHub sign-in, and no network except their model. afk tries the sandbox before every start and does not start an agent that gets out. This stops mistakes and simple attacks. It is not a separation as strong as an own user or an own machine. The sandbox needs macOS; elsewhere afk starts only agents whose tool has a working sandbox of its own.

What belongs to the machine is in `~/.config/afk/machine.toml`. All of it is optional:

```toml
update_itself = false        # restart with new code of afk once it is on main and its tests have passed;
                             # only if afk runs from a clean checkout of main. New code that does not
                             # start, or breaks down within an hour, is taken back
heavy_jobs = 1               # builds and full tests at the same time
closed = ["~/notes"]         # more places closed to agents
accepted_gaps = []           # ways out you accept: files, write, network, github, keychain

[providers.attic]
tool = "claude"
url = "http://127.0.0.1:8000"
key_file = "~/.config/afk/attic.key"   # readable only for you
slots = 1                    # agents at the same time

[providers.claude]
tool = "claude"
keep_free = 10               # percent of the plan left for yourself; 0 if not set
```

## Development

You need [uv](https://docs.astral.sh/uv/). It brings the right Python.

```bash
scripts/check.sh
```

This runs everything CI runs: format, lint, types, tests, and an installation of the built package. It needs no credentials.
