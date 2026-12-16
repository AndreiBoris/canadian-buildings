---
doc_authority: intent
---

# Repository Setup and Fork Guide

This guide covers the one-time setup for the scheduled docs bot and the checklist
for enabling it on a fork. Scheduled runs are off by default; manual dispatch
still works. Set `DOCS_BOT_ENABLED=true` when you are ready.

Operating manual: [`docs-bot.md`](docs-bot.md).

## One-time setup

### 1. Dedicated OpenRouter key

Create a **separate** OpenRouter API key for the bot. Do not reuse the local
sandbox key or a personal key.

1. OpenRouter → Keys → Create key, for example `canadian-buildings-docs-bot`.
2. Attach the OpenRouter Guardrail described in
   [`development/openrouter.md`](development/openrouter.md). The key is
   restricted to the pinned model and the vetted ZDR providers.
3. Set a low monthly spend cap appropriate to the bot's usage; raise it only
   after reviewing usage.
4. GitHub → Settings → Secrets and variables → Actions → New repository secret:
   - Name: `OPENROUTER_DOCS_BOT_KEY`
   - Value: the new key

The agent job is the only job that receives this secret. The local
`opencode-strict` sandbox and normal worktrees never see it.

### 2. GitHub App

Create a dedicated App so the bot has its own identity, short-lived tokens, and
PRs that trigger the normal CI workflows.

1. GitHub → Settings → Developer settings → GitHub Apps → New GitHub App.
2. Name: `canadian-buildings-docs-bot` (or your fork's equivalent).
3. Homepage URL: the repository URL. Webhook: off.
4. Repository permissions:
   - **Contents:** Read and write
   - **Pull requests:** Read and write
   - **Metadata:** Read-only (automatic)
5. Where can it be installed: only on this account.
6. Create the App, note the **Client ID** (not the App ID), and generate a
   private key (`.pem`).
7. Install the App on the repository.
8. Add Actions secrets:
   - `DOCS_BOT_CLIENT_ID`: the App's Client ID
   - `DOCS_BOT_APP_PRIVATE_KEY`: the full PEM contents

The publish job mints a short-lived installation token with
`actions/create-github-app-token` v3.4.0, pinned by SHA like the other actions
in this repository. The action uses the `client-id` input and exposes
`app-slug`, which the publisher uses to resolve the bot's login and numeric user
ID. The token is only available in the publish job.

### 3. Repository variables

Set under Settings → Secrets and variables → Actions → Variables:

| Variable | Value |
| --- | --- |
| `DOCS_BOT_ENABLED` | `true` to enable scheduled runs; omit or `false` to keep it off |
| `DOCS_BOT_MODE` | `pr` (default) or `dry-run` |
| `DOCS_BOT_MODEL` | an `openrouter/...` model; omit to use the repo default |
| `DOCS_BOT_LOOKBACK` | `36 hours` (default) |
| `DOCS_BOT_BRANCH` | `ai/docs-sync` (default) |
| `DOCS_BOT_STEPS` | `60` (optional; positive integer) |
| `DOCS_BOT_MAX_FILES` | `10` (optional) |
| `DOCS_BOT_MAX_ADDED` | `300` (optional) |
| `DOCS_BOT_MAX_DELETED` | `150` (optional) |
| `DOCS_BOT_MAX_DIFF` | `400` (optional) |
| `DOCS_BOT_MAX_REPORT_LINES` | `400` (optional) |
| `DOCS_BOT_MAX_REPORT_BYTES` | `32768` (optional) |

### 4. Required checks

If `quality-gate` or `branch-name` are required status checks on `main`, keep
them. The App token is used instead of `GITHUB_TOKEN` precisely so the bot's PR
triggers those workflows. The bot's own gate runs `make verify` before the PR
exists, and the PR then gets the normal checks.

The bot opens a **draft** PR and never merges it. `main` stays protected.

## Enable, pause, or dry-run

| Goal | Action |
| --- | --- |
| Scheduled runs off | `DOCS_BOT_ENABLED` unset or `false` |
| Hard stop | Actions → Docs Bot → Disable workflow |
| Audit without a PR | `DOCS_BOT_MODE=dry-run`, or manual dispatch with `dry_run=true` |
| One-off run | Actions → Docs Bot → Run workflow |
| Change model | Set `DOCS_BOT_MODEL` |
| Change lookback | Set `DOCS_BOT_LOOKBACK` |

A manual run bypasses the non-doc commit check. A dry-run still runs the agent,
gate, `make verify`, and report scan; it only skips the push and PR.

## Fork checklist

Each fork must bring its own credentials. Never reuse the upstream repository's
App, private key, or OpenRouter key.

- [ ] Create a dedicated OpenRouter key and set `OPENROUTER_DOCS_BOT_KEY`.
- [ ] Create and install a GitHub App for the fork; set
      `DOCS_BOT_CLIENT_ID` and `DOCS_BOT_APP_PRIVATE_KEY`.
- [ ] Set the repository variables; leave `DOCS_BOT_ENABLED` off until you are
      ready.
- [ ] Confirm Actions can create pull requests.
- [ ] If `quality-gate` / `branch-name` are required, confirm the App token
      triggers them.
- [ ] Keep the OpenRouter key spend-capped.
- [ ] The rolling branch is `ai/docs-sync`; close/delete it to reset. Closed PRs
      are not reopened.

## Security model

- The agent job has no GitHub token, no App private key, no Docker socket, no
  shell, no web tools, and no subagents. It runs on a `.git`-less copy of the
  repo with project config discovery disabled.
- The publish job has the App token only for the short publish step. The
  gatekeeper runs from the pristine base checkout before any candidate file is
  applied.
- The image is built from the base commit, never from the candidate tree.
- `make verify` runs with `--network none` and `USE_FIXTURES=true`.
- The report is scanned with `betterleaks` and sanitized before the PR body.
- The local sandbox and normal worktrees never receive the bot secrets.

## Troubleshooting

- **`OPENROUTER_DOCS_BOT_KEY is not set`:** add the repository secret.
- **App token step fails:** check the Client ID, the full PEM, and that the App
  is installed on this repository with Contents/Pull requests write.
- **Gate failure:** download the `docs-bot-worktree` artifact and read the job
  summary. The gate names the file and rule.
- **No PR:** the run found no validated edits, or it was a dry-run. The summary
  still has the report.
- **The bot PR is unmergeable:** confirm the App token, not `GITHUB_TOKEN`, was
  used and that the required checks ran on the PR.
- **A scheduled run was delayed:** the 36-hour lookback covers normal cron
  jitter. If a commit is still missed, move to last-successful-run SHA tracking.
