# Agentic Factory Kit (afk)

Continuous software development by AI agents.

afk is at its beginning. It has the rules for tickets, a local board, and it can start coding agents. The agents do not work on the tickets by themselves yet.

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
reviewer = ["sonnet-low", "opus-medium"]   # must be stronger than the author

[agents.local-high]
provider = "attic"      # a tool, or a server from machine.toml
model = "my-model"
effort = "high"
level = 1               # 1 to 5: which tickets it can do, and whose work it may review

[import.levels]         # GitHub label = the level an agent needs, 1 to 3
"good first issue" = 1
```

The settings under `policy` take effect when agents work on the tickets.

| Command | What it does |
|---|---|
| `afk ticket new`, `show`, `edit`, `list` | Tickets and their states |
| `afk ready` | The tickets that can start now, the first one first |
| `afk link SHOP-2 blocked-by SHOP-1` | Also `part-of` and `discovered-from` |
| `afk import github` | Reads the issues with the `gh` program. A second run creates nothing twice and leaves tickets alone that you changed here |
| `afk sync --dry-run` | Shows what a copy to GitHub would change. Writing is not built yet |

All of them accept `--json`. The board is one file under `~/.local/share/afk/`, with a daily backup under `~/.local/state/afk/backups/`.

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
