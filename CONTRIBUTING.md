# Contributing

Use Python 3.11 or later and uv. Make changes on a feature branch. Keep pull requests focused on the current phase in the [roadmap](docs/ROADMAP.md) and include tests for changed behavior.

Clone the repository and install the locked development dependencies. In
VS Code with Dev Containers, **Reopen in Container** uses Python 3.11 and
runs `uv sync --locked --python 3.11` during setup. Local development uses
the same uv commands.

```sh
git clone https://github.com/Mohit-25-tech/FailMatrix.git
cd FailMatrix
uv sync --locked
uv run --locked failmatrix --version
uv run --locked failmatrix --help
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
uv build
```

### Offline demo and tests

After setup, use `uv run --locked --offline python benchmarks/demo_report.py`
to print a CI report using synthetic job logs. The demo and test suite run
offline with no accounts or API keys required. Use
`uv run --locked --offline pytest tests/test_end_to_end.py` to exercise
the mocked GitHub pipeline.

### Environment variables

| Variable | Use |
| --- | --- |
| `GH_TOKEN` / `GITHUB_TOKEN` | Optional live GitHub credentials, tried in that order before the GitHub CLI session. Use repository-scoped read permissions. |
| `LOCALAPPDATA` | Overrides the default history data directory root on Windows. |
| `XDG_DATA_HOME` | Overrides the default history data directory root on Linux. |

FailMatrix reads the process environment. Set credentials through your shell
or use `gh auth login`. Keep API access in the GitHub adapter, diagnostic rules
independent of rendering, and reports honest about missing evidence.

## Good first contributions

These are small areas to investigate, subject to a focused issue and tests:

- Add sanitized parser fixtures for an unsupported Python test runner, preserving an unknown result when the log lacks enough evidence.
- Add a regression case for an incomplete workflow or unavailable job log and verify the report explains the gap.
- Improve wording for one confusing diagnostic next step using an existing report fixture, without changing its verdict.
- Clarify a documentation example or command after reproducing it locally.

Check for an existing issue or PR before starting. Leave a comment describing
the part you want to take on when work might overlap. Use the [issue chooser](https://github.com/Mohit-25-tech/FailMatrix/issues/new/choose)
to report a bug, request a feature, or propose a contributor task. Read the
[code of conduct](CODE_OF_CONDUCT.md) and see [governance](GOVERNANCE.md)
for ways to take on more responsibility.

Use synthetic or sanitized fixtures. Remove credentials and private CI data from issues and pull requests. Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## AI contribution policy

AI tools are optional. Review and understand every submitted change, verify
claims and test results yourself, and disclose substantial generated code or
analysis in the PR. Keep secrets, private logs, and contributor data out of
external tools. Include the commands you ran and their actual results.

## Claim an issue and open a PR

- Select **Contributor interest** when filing a bug or feature request. The
  bot can assign you when the issue is open, unassigned, and labeled
  `good first issue` or `help wanted`. Automatic assignment allows one
  assignee per issue and up to three open issue assignments per contributor.
  Ask a maintainer for a manual assignment. Use `/unassign` to release your
  own assignment.
- Open one PR per issue. Put `Fixes #NUMBER` on its own line in the PR body and
  keep the issue open until the PR lands. The eligibility warning explains
  missing references, missing assignments, and earlier eligible PRs.
- During warning-only enforcement, the bot posts a warning comment on an open
  PR with a confirmed eligibility problem instead of closing it, posting a
  commit status, or blocking merges. For an unassigned issue, wait for
  assignment confirmation or contact a maintainer. If someone else holds the assignment,
  coordinate with them or a maintainer. For a duplicate, continue in the PR
  linked by the bot. Ambiguous references and GitHub verification failures do
  not trigger a warning comment.
- If the change needs an exception, ask the repository owner or a maintainer
  with admin or maintain access. They can comment
  `/eligibility-exception REASON` on the PR and revoke it with
  `/eligibility-normal`. Exceptions cover eligibility only.
- The bot may remind self-assigned contributors after seven inactive days.
  After fourteen inactive days and at least one day of notice, it may release
  the claim if there is no linked open PR. An issue update in a comment or
  ongoing linked PR work keeps the claim active. Maintainer assignments are
  managed manually.
- First-time PR authors receive a welcome. Merged PRs use the existing
  thank-you workflow. External fork CI still needs maintainer approval for
  each updated commit.

See [CI approval and eligibility setup](docs/CI_APPROVAL.md) for activation
and required checks.

## CI and required merge checks

For pull requests into `main`, configure the branch ruleset to require `quality`,
`dependency-review`, `analyze` (CodeQL), and all six `Tests (OS, Python)` checks.
The Linux jobs use `ubuntu-latest` with Python 3.11, 3.12, 3.13 and 3.14.
Windows uses `windows-latest` with 3.11 and 3.14. Select the exact check names
from GitHub after their first run. Enable the dependency graph for dependency
review and use advanced setup for CodeQL. The dependency review job checks PR
dependency changes reported by GitHub and fails on moderate or higher severity.

Linux 3.11 runs the full suite under coverage and displays missing lines. The
minimum statement coverage is 92% across the installed package. The quality
job runs Ruff, mypy across all source modules, a distribution build, strict
Twine checks, and an installation of the wheel in a fresh environment outside
the checkout. To reproduce the additional checks locally, run:

```sh
uv run --locked coverage run -m pytest
uv run --locked coverage report
uv run --locked mypy
uv build
uv run --locked twine check --strict dist/*
```

Dependabot checks uv dependencies and pinned Actions weekly. Review its PRs
through the same checks. Keep fork workflow tokens read-only and disable the repository options to send
write tokens or secrets to fork pull requests. Require approval for all
external contributors so fork PR workflows wait for maintainer approval before
executing; see the [CI approval guide](docs/CI_APPROVAL.md) for the exact
repository setting, review checklist, and preserved required checks. CI runs on
ordinary pull requests with hosted runners and disables persisted checkout
credentials. CodeQL scans Python source without a build step and requests
security event upload permission. Only the separate manual tag
publishing job uses the PyPI environment and OIDC. Configure its environment
protections as described in the [release procedure](docs/RELEASING.md).
