# Agentic Factory Kit (afk)

Continuous software development by AI agents.

afk is at its beginning. It has the rules for tickets and a local board. Agents do not work on the tickets yet.

## The board

Each project needs a file `.afk/config.toml` in its checkout:

```toml
[project]
key = "SHOP"            # in front of every ticket number
repo = "someone/shop"   # on GitHub; leave it out for a project without GitHub

[policy]
auto_merge = ["fast", "standard"]   # lanes that merge without you; [] for none
architect_on_standard = true        # the architect also reviews standard tickets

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

## Development

You need [uv](https://docs.astral.sh/uv/). It brings the right Python.

```bash
scripts/check.sh
```

This runs everything CI runs: format, lint, types, tests, and an installation of the built package. It needs no credentials.
