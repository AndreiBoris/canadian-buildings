---
doc_authority: intent
---

# MLOps Canada Construction — Agent Context

## 1. System Overview
  ← A 2026-era MLOps system ingesting Canada federal building registry data (OBD), federal address to coordinate mapping (ODA), and building permits data across multiple Canadian cities, along with synthetic data for transactions transferring ownership of these addresses.

## 2. Core Tech Stack

**Application stack** — designed, not built. The target architecture is
`docs/architecture.md` (DuckDB + SQLMesh, Dagster, Iceberg/Lakekeeper, Garage S3,
Redpanda, LanceDB, etc.). None of it is implemented yet; do not infer that a
component exists because it is in the target design or the sandbox image. The
only implemented stack is the sandbox toolchain below.

**Sandbox toolchain** — baked into the image at build time and fixed at runtime.
The sandbox allow-list is only `openrouter.ai`, `opencode.ai`, and `mcp.exa.ai`, so
these are the only tools available. Full versions and the add-a-tool procedure:
`docs/agent_sandbox.md`.

| Category | Tools |
| --- | --- |
| Agent | opencode on OpenRouter (version pinned in the sandbox Dockerfile), Exa MCP (researcher subagent) |
| Python | uv / uvx 0.13.10, system interpreter 3.14 (no downloads) |
| Lint / format | ruff, yamllint, taplo, yamlfmt |
| Type check | pyrefly |
| Schema / config | check-jsonschema, jq, yq |
| CI / shell | actionlint, hadolint, shellcheck |
| Secrets | betterleaks |
| Tests | pytest from the locked `/opt/venv` (built from `uv.lock`) |

## 3. Documentation

Documentation lives in `docs/` and `AGENTS.md`. Each doc declares its authority
in YAML front matter:

```yaml
---
doc_authority: fact   # or intent
---
```

- `fact` — the doc describes the current repository and may be updated to match
  code, config, and workflows. The scheduled docs bot may edit these.
- `intent` — the doc states design, policy, or process. Humans own it. The bot
  may report drift but must not edit it.

`AGENTS.md` is `intent`. The docs bot’s operating manual is
`docs/docs-bot.md`; one-time setup and fork instructions are in `docs/setup.md`.

Phase and spec tracking lives in GitHub Projects. Do not scaffold empty
`docs/specs/` or `docs/development/` directories or promise docs that are not
written. If a component later needs a detailed Markdown spec, add it then, with
front matter.

## 4. Operational Constraints (generalized principles)
1. **Separation of concerns** — UI files are thin wiring; domain logic lives in separate modules
2. **No secrets in output** — API keys, tokens, credentials never rendered, logged, or echoed
3. **Python/scripts own the numbers** — critical values computed by deterministic code, LLM output is advisory
4. **Determinism settings** — temperature=0, fixed seed (advisory); never set require_parameters
5. **The human owns the remote** — pushing and all remote work (`git push`, `git fetch`, `gh`, PRs) is always done by the human. Commit locally and stop; never ask whether to push. Exception: the scheduled docs bot runs in CI. Its agent step has no GitHub credentials; a deterministic publisher opens draft PRs with a dedicated GitHub App token. This exception does not apply to agents working in local worktrees.
6. **No runtime installs** — the sandbox network is allow-listed, so `pip install`,
   `uv add`, `uv sync`, `uv tool install`, `uvx <tool>`, and `npm install` all fail
   closed. If a tool is missing, stop and report it. Adding one means editing
   `development/sandbox/opencode-strict/opencode.dockerfile` and rebuilding
   (`make sbx-new`) — a reviewed change, not an agent workaround.

## 5. Workflow: Issue Tracking with github projects

Tie work to github project tickets. Ideally to an existing ticket that already exists (should generally be specified at the start of a piece of work in almost eery case), or by creating a ticket to track work that is doesn't already have a github project ticket assigned for it.

Ticket format (title, body, project fields, milestones): see `docs/tickets.md`.
PR format (title, body, stacking): see `docs/pull-requests.md`.

Draft tickets, PRs, and ticket comments from those templates; do not invent
sections or omit required ones. Use GitHub-flavored Markdown checkboxes
everywhere — ticket bodies, PR bodies, and **comments on tickets or project
items** (status updates, paused-work notes, resume instructions):
`- [ ]` for open and `- [x]` for done. Never use `☐`, `☑`, `✓`, or other
Unicode box or tick characters — they render as literal text, do not tick, and
cannot be updated without editing the comment body. Avoid writing out the full
directory path including the user directory when creating these ticket updates.
Instead, start from the directory containing the worktrees (called
"worktrees") when indicating where the work is being completed from for a given
worktree.

## 6. Workflow: Starting New Work
- Git worktree procedure (create worktree, move session, work, commit)
- Generalized from the existing script — no project-specific assumptions
- Run `make hooks` once per clone — installs the branch-name hook (see `docs/branches.md`)

## 7. Workflow: Stacked Branches (generalized from Stacked PRs)
- When to stack: distinct independently-reviewable stages where later work depends on earlier
- When not to stack: single concern, speculative work, same-file conflicts
- One stack = one worktree; switch layers with `git checkout` inside it
- Merge bottom-up
- Generalized — not tied to `gh stack`, just describes the branching pattern

## 8. Workflow: Task Status Bookkeeping
- git project statuses map the lifecycle:
- `Backlog` → `Todo` → `In progress` → `In review` → `Done`
- Additional `Not planned` (Won't fix) and `Duplicate` statuses are also available 

## 9. Workflow: Pre-Commit Quality Gate
- Run "staged secret scan → working-tree secret scan → linter → type checker →
  tests before every commit"
- `make verify` runs the gate. Inside the sandbox it runs directly; from the host
  it delegates into the sandbox, starting a stopped sandbox on demand. A sandbox
  that does not exist fails closed — create it with `make sbx-new`.
- `make secrets-staged` scans the exact index payload and is called by the
  pre-commit hook before `make verify`.
- The `.githooks/pre-commit` hook calls `make secrets-staged` and then
  `make verify`; there is no skip-if-missing fallback. `git commit --no-verify`
  remains git's own escape hatch.
- CI builds the same baked image and runs the same targets on every PR and
  `main` push; see `docs/ci.md`.
- Secret scanning uses `betterleaks` with the checked-in `.betterleaks.toml`;
  `--config` is always passed explicitly. Modes, false positives, baselines,
  and the finding playbook:
  [`docs/development/secrets.md`](docs/development/secrets.md).
- Agents must not add `betterleaks:allow` / `gitleaks:allow` comments or edit
  `.betterleaks.toml` without explicit human approval in the pull request. Use
  `# betterleaks:allow` only, never `gitleaks:allow`.
- Never paste a detected raw value into prompts, chat, commit messages, or pull
  request comments. Work from redacted output only.
- Baked tools for the lint and type-check stages: `ruff`, `yamllint`, `taplo`, `yamlfmt`, `pyrefly`
- Test runner is pytest from the locked `/opt/venv`, built from `uv.lock`
  (baked inventory: §2; dependency plan: `docs/agent_sandbox.md`)

## 10. Workflow: Visual/Functional Evidence Before a PR
- Any UI change requires visual evidence — no exceptions
- Verification loop: capture → verify via separate vision model → read report → publish
- After 5 failed attempts, ask for guidance
- CI gate (if applicable) fails a PR touching UI without evidence

## 11. Coding Standards
- Type hints on all public functions
- Docstrings on public entry points (CLI `main`, `from_env`/loaders, exported
  classes) covering the loading contract, defaults, and failure modes; skip
  boilerplate `Args:`/`Returns:` that repeat type hints
- Comment non-obvious guards and invariants with *why*, not *what*; prefer a
  self-documenting function name and reserve comments for the reason a name
  cannot carry
- Tests for all pure functions in core/ and pipeline/
- Max line length
- Use `| None` over `Optional` (Python 3.10+)
- Run quality gate before committing

## 12. Testing & Fail-Closed Invariants

- **Hermetic toolchain assumption:** Every tool baked into the sandbox image
  (`ruff`, `pyrefly`, `yq`, `jq`, `check-jsonschema`, `betterleaks`) is a hard
  requirement. Never add `pytest.mark.skipif`, `shutil.which` guards, or
  fallback paths for missing toolchain binaries—a missing tool must fail
  loudly.
- **No silent degradation:** Tests and gates must fail closed. Do not skip
  tests, swallow exceptions, or pass CLI flags (`--select`, `--config`, etc.)
  that override or mask the repository's real configuration.
- **Prove the failure mode:** Every regression or guardrail test must test
  behavior against the real config/code path, not a mocked copy or config
  parse. Before finishing a guardrail test, verify mentally (or locally) what
  single-line deletion in the repo would make the test fail.
