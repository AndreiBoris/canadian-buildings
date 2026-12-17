---
doc_authority: intent
---

# Scheduled Documentation Bot

The docs bot is a scheduled GitHub Actions workflow that keeps factual
documentation aligned with the repository. It runs OpenCode without any GitHub
credentials, validates the result with a deterministic gate, and lets a separate
publisher open a single rolling draft PR.

- Workflow: `.github/workflows/docs-bot-sync.yml`
- Agent config: `development/docs_bot/opencode.json`
- Prompt: `development/docs_bot/prompt.md`
- Gate: `development/docs_bot/gatekeeper.py`
- PR body: `development/docs_bot/pr_body.py`
- Setup and fork guide: [`setup.md`](setup.md)

## Trust boundaries

The workflow has three jobs:

| Job | Access | What it does |
| --- | --- | --- |
| `preflight` | `contents: read` | Validates configuration and skips when there are no non-doc commits. |
| `agent` | `contents: read` | Builds the trusted image from the base commit, renders the OpenCode config with `DOCS_BOT_STEPS`, copies the repo without `.git`, runs OpenCode with only the OpenRouter key, and uploads the candidate tree. |
| `publish` | `contents: read` plus a short-lived GitHub App token | Runs the gatekeeper from the pristine base checkout, applies only validated files, runs `make verify` offline, scans the report, and opens or updates the draft PR. |

The agent container has no GitHub token, no App private key, no Docker socket,
no host mounts except the copied repo and a read-only OpenCode config, no shell,
no web tools, and no subagents. The publisher never runs the LLM.

The image is always built from the base commit, before the candidate tree is
used. The gatekeeper runs from the pristine base checkout before any candidate
file is copied in. `apply` copies only the validated files, with plain copies
and mode `0644`.

## Schedule and skip

The workflow runs daily at `23 9 * * *` UTC (04:23 EST / 05:23 EDT). GitHub
cron can be delayed; the default lookback is **36 hours** so a delayed run does
not silently miss commits.

Scheduled runs only proceed when a non-doc commit landed in the lookback:

```bash
git log --since="$DOCS_BOT_LOOKBACK" --pretty=format: --name-only \
  -- . ':(exclude)docs/**'
```

Doc-only commits do not trigger a run. `workflow_dispatch` bypasses the lookback
check.

## Doc authority

Every doc declares its authority in YAML front matter:

```yaml
---
doc_authority: fact   # or intent
---
```

- `fact` — describes the current repository; the bot may edit it.
- `intent` — design, policy, or process; the bot reports drift but does not edit.

`AGENTS.md` is `intent`. `docs/docs-bot.md` and `docs/setup.md` are `intent`.
The gate reads `doc_authority` from the **base** file and fails closed when it is
missing or unknown.

The gate's path set includes `README.md` and `AGENTS.md` to match the ticket's
write boundary. `AGENTS.md` is `intent` and `README.md` is absent, so the bot's
edits are currently limited to `docs/`. If a README is added and marked `fact`,
widen the OpenCode `edit` permission in `development/docs_bot/opencode.json`.

## Gate rules

The gate rejects the whole run when any rule fails:

| Rule | Detail |
| --- | --- |
| Path scope | `docs/**`, `README.md`, `AGENTS.md` only. |
| Authority | Base `doc_authority` must be `fact`. |
| Front matter | The entire block must be byte-identical to the base. |
| New / deleted / renamed files | Rejected. |
| Binary / symlink / special files | Rejected. |
| File modes | Base must be `0644`; apply writes `0644`. |
| Limits | 10 files, +300/−150 lines, 400-line diff; per-file deletion ≤ max(20, 40%). |
| Report | `.docs-bot/report.md` must exist, be non-empty, contain the required headings, and be ≤ 400 lines / 32 KB. |

Limits can be tuned with `DOCS_BOT_MAX_FILES`, `DOCS_BOT_MAX_ADDED`,
`DOCS_BOT_MAX_DELETED`, `DOCS_BOT_MAX_DIFF`, `DOCS_BOT_MAX_REPORT_LINES`, and
`DOCS_BOT_MAX_REPORT_BYTES`.

## Agent budget and failure handling

The agent step budget is `DOCS_BOT_STEPS` (default `60`). The workflow renders
`development/docs_bot/opencode.json` with that value and mounts the rendered file
for both config validation and the agent run; the checked-in config remains the
local/default. The agent runs under a 20-minute container timeout inside a
30-minute `agent` job.

Before `publish` runs, `docs_bot.agent_guard` counts `step_start` events against
the effective budget. It fails the `agent` job when the run hits the step limit,
the report is missing, or the report is empty, heading-only, or missing required
section content. A failed agent job skips `publish`, so no PR is opened or
updated.

Gatekeeper violations are annotated with `::error::`. On a gate failure, the
`publish` job uploads `gate.json` as the `docs-bot-gate` artifact.

## Edits, drift, and structure suggestions

Within an existing `fact` file, the bot may edit freely enough to keep facts
true, clear, and concise. It may update version tables, commands, Make targets,
workflow descriptions, branch examples, and factual prose.

The bot may **not** split, merge, rename, move, or add documentation files. If it
sees a structural improvement, it writes a proposal under
`## Structure Suggestions` with the what, why, benefit, and effort/risk. The
human decides whether to implement it.

For `intent` documents, the bot writes findings under
`## Drift & Out-of-Scope Findings` with file:line and evidence. It does not edit
them.

The agent always writes `.docs-bot/report.md` with:

```markdown
## Summary

## Edits

## Drift & Out-of-Scope Findings

## Structure Suggestions

## Uncertainties
```

The report is untrusted. Before it reaches a PR body, `pr_body.py` wraps
`@mentions`, rewrites closing keywords (`Closes`, `Fixes`, `Resolves`) to `Refs`,
neutralizes `</details>`/`</summary>` breakouts, and truncates overlong reports.
The PR body shows it under **Agent-reported findings (unverified)**.

## PR lifecycle

- Branch: `ai/docs-sync` (rolling, bot-owned).
- PR: draft, base `main`, title
  `docs(repo): sync documentation with repository state`.
- Body: no issue link. The bot never links or closes an issue automatically.
- If an open draft PR exists, the bot force-pushes a fresh commit from the base
  commit and updates the PR title and body with a REST
  `PATCH /repos/{owner}/{repo}/pulls/{number}` call, which needs only the App's
  Pull requests write permission.
- If no open PR exists, the bot creates a new draft PR. Closed PRs are not
  reopened; close and delete the rolling branch to reset.
- If there are zero validated edits, the bot writes the report to the job
  summary and exits without committing or opening a PR.
- The bot never merges. `main` stays protected.

The App token triggers the normal `quality-gate` and `branch-name` workflows on
the bot PR. `GITHUB_TOKEN` is not used for publishing.

## Configuration

| Name | Type | Default | Purpose |
| --- | --- | --- | --- |
| `DOCS_BOT_ENABLED` | variable | unset = off | Soft switch for scheduled runs. Manual dispatch still works. |
| `DOCS_BOT_MODE` | variable | `pr` | `pr` or `dry-run`. |
| `DOCS_BOT_MODEL` | variable | repo model | Must be `openrouter/...` and match the OpenRouter Guardrail model; changing it requires updating the guardrail. |
| `DOCS_BOT_LOOKBACK` | variable | `36 hours` | Non-doc commit window. |
| `DOCS_BOT_BRANCH` | variable | `ai/docs-sync` | Rolling bot branch; validated against `branch-name.sh`. |
| `DOCS_BOT_STEPS` | variable | `60` | Agent step budget; rendered into the OpenCode config. Must be a positive integer. |
| `OPENROUTER_DOCS_BOT_KEY` | secret | required | Dedicated, spend-capped OpenRouter key with the ZDR guardrail attached. Only the agent job sees it. |
| `DOCS_BOT_CLIENT_ID` | secret | required | GitHub App Client ID (not the App ID). |
| `DOCS_BOT_APP_PRIVATE_KEY` | secret | required | GitHub App private key. Only the publish job sees it. |

Hard stop: disable the workflow in the Actions UI. Soft stop:
`DOCS_BOT_ENABLED=false`. Audit mode: `DOCS_BOT_MODE=dry-run` or a manual
dispatch with `dry_run=true`.

## Cost and limits

- GitHub Actions: public repo free; private repo about 5 minutes/day, within the
  free tier.
- OpenRouter: pennies per run with the default cheap model. Set a monthly spend
  cap on the dedicated key. A stronger model requires updating the OpenRouter
  Guardrail as well as the variable.
- Step budget: raising `DOCS_BOT_STEPS` increases the worst-case token and time
  spend. The dedicated key's spend cap remains the cost control.
- Image build: cached with the GitHub Actions Docker cache.

## Out of scope

- Editing code, configuration, workflows, Makefile, Dockerfile, or `.github/`.
- Auto-merging.
- Creating, deleting, renaming, or moving docs.
- Markdown linting (follow-up).
- A network-egress proxy (the agent has no GitHub credentials and no shell/web
  tools).
- Publishing the toolchain image to GHCR (follow-up if build time becomes a
  problem).
- `docs/INDEX.md` / `docs/specs/` / `docs/development/`; specs live in GitHub
  Projects for now.

## Troubleshooting

- **Step exhaustion:** the `agent` job fails at `Require agent report` and
  `publish` is skipped. Raise `DOCS_BOT_STEPS` or tighten the prompt; do not add
  a skeleton report.
- **Gate failure:** read the `::error::` annotations, the `docs-bot-gate`
  artifact (`gate.json`), and the `docs-bot-worktree` artifact (report and
  transcript). The gate names every violation.
- **No PR:** the run found no validated edits, or a dry-run was requested. The
  summary still contains the report.
- **Missing secret:** set `OPENROUTER_DOCS_BOT_KEY`, `DOCS_BOT_CLIENT_ID`, and
  `DOCS_BOT_APP_PRIVATE_KEY`.
- **App cannot push:** confirm the App is installed on the repository with
  Contents and Pull requests write permissions.
- **Closed rolling PR:** the publisher does not reopen it. Delete the remote
  `ai/docs-sync` branch and rerun; the next run creates a new draft PR.
- **Scheduled run delayed:** the 36-hour lookback covers normal jitter. If a
  commit is still missed, move to last-successful-run SHA tracking.
