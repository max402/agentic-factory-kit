# Agentic Factory Kit (afk)

Continuous software development by AI agents.

afk is at its beginning. The package has the rules for tickets and one command, `afk --version`.

## Development

You need [uv](https://docs.astral.sh/uv/). It brings the right Python.

```bash
scripts/check.sh
```

This runs everything CI runs: format, lint, types, tests, and an installation of the built package. It needs no credentials.
