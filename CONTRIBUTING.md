# Contributing to Valxel Agentic SDLC

Thanks for looking. Issues, questions, and pull requests are all welcome.

## Before you start

- **New here?** Browse the
  [good first issues](https://github.com/valxel-platform/agentic-sdlc/labels/good%20first%20issue),
  or open an issue describing what you'd like to work on so we can point you at the right seam.
- **Changing the tool itself** (agents, evals, gates, layout): read
  [docs/contributors.md](docs/contributors.md) first. It covers prompt practices, agent traces,
  the eval harness, and how the design maps to code.
- **Architecture decisions** live in [docs/adr](docs/adr/README.md). If your change contradicts
  an ADR, say so in the PR and why; that conversation is welcome, silently drifting from one
  is not.

## Development setup

```bash
pip install -e ".[dev]"
pytest -n auto
valxel demo --product CLN --fault spec=1 --revise   # offline, no keys needed
```

The offline demo and the test suite run deterministically without model keys. For the web
interface, see the README's "Without Docker" section.

## Pull requests

- Keep the change scoped to one concern; small PRs get reviewed faster.
- Tests must pass, and new behavior needs tests. Checks are never weakened to make a PR pass:
  no skipped or focused tests, no lowered thresholds, no new suppressions without a stated reason.
- Describe what changed and why, and link the issue it addresses.
- Contributions are accepted under this repository's license (see [LICENSE](LICENSE)).

## Reporting bugs and asking questions

Use the issue templates. For security issues, see [SECURITY.md](SECURITY.md) instead of opening
a public issue.

## Code of conduct

Participation is governed by our [Code of Conduct](CODE_OF_CONDUCT.md).
