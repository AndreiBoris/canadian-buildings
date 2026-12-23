#!/usr/bin/env bash
# Pre-PR verification for a topic branch.
#
# Runs the checks a reviewer would run by hand, then the gates CI runs for the
# changed paths: `make verify` always, `make test-producer` for producer
# changes, and `make verify-infra` when an infra-ci path filter matches.
#
# Read-only apart from the log. The one sanctioned mutation is the opt-in
# `git fetch origin` behind --fetch, which is why it never runs under
# --dry-run: a dry run must not touch remote-tracking refs.
#
# Exit codes: 0 every required check and gate passed; 1 a check or gate
# failed; 2 a required gate was skipped at the prompt, skipped because the run
# was non-interactive without --yes, or could not run (for example, infra
# preconditions unmet). Explicit --no-producer / --no-infra opt-outs are
# recorded as SKIP but do not by themselves make the run incomplete.
#
# See docs/ci.md for the workflow-to-target mapping and docs/branches.md for
# the branch rule this script sources from the repository under test.

set -euo pipefail

# The log records command output; keep it private even when TMPDIR is shared.
umask 077

ROOT=""
LOG_DIR=""
LOG=""
BASE_BRANCH="${BASE_BRANCH:-main}"
BRANCH="${BRANCH:-}"
TICKET="${TICKET:-}"
EXPECTED_COMMITS="${EXPECTED_COMMITS:-}"
ALLOWED_PATHS="${ALLOWED_PATHS:-}"
FORBIDDEN_PATHS="${FORBIDDEN_PATHS:-}"
INFRA_PROFILES="${INFRA_PROFILES:-}"

DRY_RUN=0
ASSUME_YES=0
FORCE=0
FETCH=0
FORCE_INFRA=0
NO_INFRA=0
NO_PRODUCER=0

RESULTS=()
RAN=()
SKIPPED=()
FAILED_CHECKS=0
FAILED_GATES=0
INCOMPLETE=0
MUTATION=0
COMMIT_COUNT=0
CHANGED=()
BASE_REF=""
BASE_OK=0
PRODUCER_CHANGED=0
INFRA_MATCHED=0
SUMMARY_PRINTED=0
_timestamp=""

usage() {
  cat <<'EOF'
Usage: development/pre-pr-verify.sh [options]

Verifies that the current topic branch is ready for a pull request: repository
preconditions, branch name and hooks, base comparison, diff scope, artifact
hygiene, then the gates CI runs for the changed paths.

Options:
  -y, --yes          run every selected gate without prompting
      --force        run gates even when a precondition check failed
      --fetch        run 'git fetch origin' before comparing the base branch
                     (mutates remote-tracking refs; never runs with --dry-run)
      --infra        force 'make verify-infra' even when no infra path matched
      --no-infra     skip 'make verify-infra' explicitly
      --no-producer  skip 'make test-producer' explicitly
      --dry-run      run the read-only checks, print the plan, run no gate
  -h, --help         show this help

Environment:
  BASE_BRANCH        base branch name (default: main)
  BRANCH             branch to verify (default: current HEAD branch)
  TICKET             ticket id for 'Closes #<id>' (default: inferred)
  EXPECTED_COMMITS   exact number of commits expected on the branch
  ALLOWED_PATHS      space-separated path prefixes/globs the diff may touch
  FORBIDDEN_PATHS    space-separated path prefixes/globs the diff must not touch
  INFRA_PROFILES     passed to 'make verify-infra' when set

Exit codes:
  0  every required check and gate passed
  1  a check or gate failed
  2  a required gate was skipped or could not run
EOF
}

log_line() {
  local msg="$*"
  printf '%s\n' "$msg"
  if [[ -n "$LOG" ]]; then
    printf '%s\n' "$msg" >>"$LOG"
  fi
}

log_err() {
  local msg="$*"
  printf '%s\n' "$msg" >&2
  if [[ -n "$LOG" ]]; then
    printf '%s\n' "$msg" >>"$LOG"
  fi
}

die() {
  local code="$1"
  shift
  log_err "error: $*"
  exit "$code"
}

warn() {
  log_line "WARN  $*"
}

section() {
  log_line ""
  log_line "== $* =="
}

record() { # record <id> <PASS|FAIL|SKIP|WARN> <detail>
  local id="$1" result="$2" detail="${3:-}"
  RESULTS+=("$id|$result|$detail")
}

# Print the command, tee its output to the log, and return the command's own
# status. The `if` guard keeps `set -e` from aborting before PIPESTATUS[0] is
# captured; with pipefail the pipeline status is already the command's status,
# but PIPESTATUS is the explicit contract.
run() {
  local rc=0 header arg
  printf -v header '%s' '$'
  for arg in "$@"; do
    printf -v header '%s %q' "$header" "$arg"
  done
  log_line "$header"
  if "$@" 2>&1 | tee -a "$LOG"; then
    rc=0
  else
    rc=${PIPESTATUS[0]}
  fi
  return "$rc"
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die 2 "required command not found: $1"
}

slug() { # slug <string> -> filesystem-safe token
  printf '%s' "$1" | tr -c 'A-Za-z0-9._-' '-'
}

infer_ticket() { # infer_ticket <branch> -> 102 | eng-412 | (empty)
  local rest="${1#*/}"
  if [[ "$rest" =~ ^(([a-z]+-)?[0-9]+)(-|$) ]]; then
    printf '%s' "${BASH_REMATCH[1]}"
  fi
}

path_matches_any() { # path_matches_any <path> <space-separated prefixes/globs>
  local path="$1" pattern
  local -a patterns=()
  read -r -a patterns <<<"$2"
  for pattern in "${patterns[@]}"; do
    # Unquoted $pattern is a deliberate glob match; quoting it would compare
    # literally and never match "dir/**". A trailing-slash prefix is matched as
    # a directory prefix, and a bare "dir" prefix matches "dir/...".
    # shellcheck disable=SC2053
    if [[ "$path" == $pattern ]] || [[ "$pattern" == */ && "$path" == "${pattern}"* ]] || [[ "$path" == "${pattern}/"* ]]; then
      return 0
    fi
  done
  return 1
}

parse_args() {
  while (($#)); do
    case "$1" in
      -h | --help)
        usage
        exit 0
        ;;
      -y | --yes) ASSUME_YES=1 ;;
      --force) FORCE=1 ;;
      --fetch) FETCH=1 ;;
      --infra) FORCE_INFRA=1 ;;
      --no-infra) NO_INFRA=1 ;;
      --no-producer) NO_PRODUCER=1 ;;
      --dry-run) DRY_RUN=1 ;;
      *)
        usage >&2
        die 2 "unknown argument: $1"
        ;;
    esac
    shift
  done
}

resolve_config() {
  ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" ||
    die 2 "not inside a git work tree"
  cd "$ROOT"

  if [[ -z "$BRANCH" ]]; then
    BRANCH="$(git symbolic-ref --quiet --short HEAD || true)"
  fi
  if [[ -z "$TICKET" && -n "$BRANCH" ]]; then
    TICKET="$(infer_ticket "$BRANCH")"
  fi
  if [[ -n "$EXPECTED_COMMITS" && ! "$EXPECTED_COMMITS" =~ ^[0-9]+$ ]]; then
    die 2 "EXPECTED_COMMITS must be a non-negative integer, got: $EXPECTED_COMMITS"
  fi

  BASE_REF="origin/$BASE_BRANCH"
}

flags_summary() {
  local flags=()
  if ((ASSUME_YES)); then flags+=("--yes"); fi
  if ((FORCE)); then flags+=("--force"); fi
  if ((FETCH)); then flags+=("--fetch"); fi
  if ((FORCE_INFRA)); then flags+=("--infra"); fi
  if ((NO_INFRA)); then flags+=("--no-infra"); fi
  if ((NO_PRODUCER)); then flags+=("--no-producer"); fi
  if ((DRY_RUN)); then flags+=("--dry-run"); fi
  if ((${#flags[@]} == 0)); then
    printf '%s' "<none>"
  else
    printf '%s' "${flags[*]}"
  fi
}

init_log() {
  LOG_DIR="${TMPDIR:-/tmp}/opencode"
  mkdir -p "$LOG_DIR" || die 2 "cannot create log directory: $LOG_DIR"
  LOG="$LOG_DIR/pre-pr-verify-$(slug "${BRANCH:-detached}")-$(date -u +%Y%m%dT%H%M%SZ).log"
  : >"$LOG" || die 2 "cannot write log: $LOG"

  local head
  head="$(git rev-parse HEAD 2>/dev/null || printf 'unknown')"
  log_line "pre-pr-verify"
  log_line "timestamp: ${_timestamp}"
  log_line "repo:      $ROOT"
  log_line "branch:    ${BRANCH:-<detached>}"
  log_line "base:      $BASE_REF"
  log_line "ticket:    ${TICKET:-<none>}"
  log_line "head:      $head"
  log_line "commits:   ${EXPECTED_COMMITS:->=1} expected"
  log_line "allowed:   ${ALLOWED_PATHS:-<unset>}"
  log_line "forbidden: ${FORBIDDEN_PATHS:-<unset>}"
  log_line "profiles:  ${INFRA_PROFILES:-<make default>}"
  log_line "flags:     $(flags_summary)"
  log_line "log:       $LOG"
}

check_a_repo() {
  section "A. Repository preconditions"

  local head_branch dirty count shown
  head_branch="$(git symbolic-ref --quiet --short HEAD || true)"

  if [[ -z "$BRANCH" ]]; then
    record A FAIL "detached HEAD; check out a topic branch"
    FAILED_CHECKS=$((FAILED_CHECKS + 1))
    return 0
  fi
  if [[ "$BRANCH" != "$head_branch" ]]; then
    record A FAIL "BRANCH=$BRANCH but HEAD is ${head_branch:-<detached>}"
    FAILED_CHECKS=$((FAILED_CHECKS + 1))
    return 0
  fi
  if [[ "$BRANCH" == "main" || "$BRANCH" == "$BASE_BRANCH" ]]; then
    record A FAIL "on $BRANCH; a pull request needs a topic branch"
    FAILED_CHECKS=$((FAILED_CHECKS + 1))
    return 0
  fi

  dirty="$(git status --porcelain)"
  if [[ -n "$dirty" ]]; then
    count="$(printf '%s\n' "$dirty" | wc -l | tr -d ' ')"
    shown="$(printf '%s\n' "$dirty" | head -n 20)"
    log_err "working tree is not clean:"
    log_err "$shown"
    if ((count > 20)); then
      log_err "... $((count - 20)) more"
    fi
    record A FAIL "$count uncommitted path(s); commit or stash first"
    FAILED_CHECKS=$((FAILED_CHECKS + 1))
    return 0
  fi

  # Captured first: piping `git worktree list` into grep can die on SIGPIPE
  # under pipefail before grep finishes reading.
  local wt_list
  wt_list="$(git worktree list --porcelain)"
  if ! grep -Fqx "worktree $ROOT" <<<"$wt_list"; then
    record A FAIL "not a registered worktree: $ROOT"
    FAILED_CHECKS=$((FAILED_CHECKS + 1))
    return 0
  fi

  record A PASS "clean worktree on $BRANCH"
}

check_b_branch() {
  section "B. Branch name and hooks"

  local rc=0 hooks
  if [[ ! -f "$ROOT/.githooks/lib/branch-name.sh" ]]; then
    log_err "missing $ROOT/.githooks/lib/branch-name.sh"
    rc=1
  elif ! run bash -c 'source "$1" && validate_branch "$2"' _ "$ROOT/.githooks/lib/branch-name.sh" "$BRANCH"; then
    # Isolated subshell: the rule's output is mirrored to the log and its
    # variables cannot leak into this shell.
    rc=1
  fi

  hooks="$(git config --get core.hooksPath || true)"
  if [[ "$hooks" != ".githooks" && "$hooks" != "$ROOT/.githooks" ]]; then
    log_err "core.hooksPath is '${hooks:-<unset>}'; run 'make hooks'"
    rc=1
  fi

  if ! run make hooks-test; then
    rc=1
  fi

  if ((rc == 0)); then
    record B PASS "branch name valid, hooks installed, hooks-test green"
  else
    record B FAIL "see log"
    FAILED_CHECKS=$((FAILED_CHECKS + 1))
  fi
}

check_c_base() {
  section "C. Base comparison ($BASE_REF)"

  if [[ -z "$BRANCH" || "$BRANCH" == "main" || "$BRANCH" == "$BASE_BRANCH" ]]; then
    record C SKIP "no topic branch to compare"
    return 0
  fi

  if ((FETCH)); then
    if ((DRY_RUN)); then
      log_line "dry-run: not running --fetch (no remote-tracking ref changes)"
    else
      warn "--fetch mutates remote-tracking refs; the human owns remote work"
      if ! run git fetch origin; then
        record C FAIL "git fetch origin failed"
        FAILED_CHECKS=$((FAILED_CHECKS + 1))
        return 0
      fi
    fi
  else
    warn "$BASE_REF may be stale; run 'git fetch origin' yourself before opening the PR"
  fi

  if ! git rev-parse --verify --quiet "$BASE_REF^{commit}" >/dev/null; then
    record C FAIL "missing $BASE_REF; run 'git fetch origin' or set BASE_BRANCH"
    FAILED_CHECKS=$((FAILED_CHECKS + 1))
    return 0
  fi
  BASE_OK=1

  log_line "commits on $BRANCH not in $BASE_REF:"
  run git log --oneline "$BASE_REF..HEAD" || true
  COMMIT_COUNT="$(git rev-list --count "$BASE_REF..HEAD")"

  local behind
  behind="$(git rev-list --count "HEAD..$BASE_REF")"
  if ((behind > 0)); then
    warn "$BRANCH is $behind commit(s) behind $BASE_REF ($(git log -1 --format='%h %cs' "$BASE_REF")); rebase before opening the PR"
  fi

  if [[ -n "$EXPECTED_COMMITS" ]]; then
    if ((COMMIT_COUNT == EXPECTED_COMMITS)); then
      record C PASS "$COMMIT_COUNT commit(s), as expected"
    else
      record C FAIL "$COMMIT_COUNT commit(s); EXPECTED_COMMITS=$EXPECTED_COMMITS"
      FAILED_CHECKS=$((FAILED_CHECKS + 1))
    fi
  elif ((COMMIT_COUNT >= 1)); then
    record C PASS "$COMMIT_COUNT commit(s) ahead of $BASE_REF"
  else
    record C FAIL "no commits ahead of $BASE_REF"
    FAILED_CHECKS=$((FAILED_CHECKS + 1))
  fi
}

check_d_diff() {
  section "D. Diff scope ($BASE_REF...HEAD)"

  if ((BASE_OK == 0)); then
    record D SKIP "no usable base reference"
    return 0
  fi

  local path rc=0
  CHANGED=()
  while IFS= read -r path; do
    if [[ -n "$path" ]]; then
      CHANGED+=("$path")
    fi
  done < <(git diff --name-only "$BASE_REF...HEAD")

  if ((${#CHANGED[@]} == 0)); then
    record D FAIL "empty diff against $BASE_REF"
    FAILED_CHECKS=$((FAILED_CHECKS + 1))
    return 0
  fi

  log_line "${#CHANGED[@]} changed file(s):"
  for path in "${CHANGED[@]}"; do
    log_line "  $path"
  done

  if [[ -z "${ALLOWED_PATHS// /}" ]]; then
    warn "ALLOWED_PATHS is unset; skipping the allow-list"
  else
    for path in "${CHANGED[@]}"; do
      if ! path_matches_any "$path" "$ALLOWED_PATHS"; then
        log_err "not allowed: $path"
        rc=1
      fi
    done
  fi

  if [[ -n "${FORBIDDEN_PATHS// /}" ]]; then
    for path in "${CHANGED[@]}"; do
      if path_matches_any "$path" "$FORBIDDEN_PATHS"; then
        log_err "forbidden: $path"
        rc=1
      fi
    done
  fi

  if ! run git diff --check "$BASE_REF...HEAD"; then
    rc=1
  fi

  if ((rc == 0)); then
    record D PASS "${#CHANGED[@]} file(s) in scope"
  else
    record D FAIL "see log"
    FAILED_CHECKS=$((FAILED_CHECKS + 1))
  fi
}

check_e_artifacts() {
  section "E. Artifact hygiene"

  local rc=0 tracked hits hit find_rc=0
  # '*/.env' also catches a force-tracked nested .env whose directory is pruned
  # from the find scan below.
  tracked="$(git ls-files -- '*.parquet' '*.duckdb' '*.duckdb.wal' '.env' '*/.env')"
  if [[ -n "$tracked" ]]; then
    while IFS= read -r hit; do
      if [[ -n "$hit" ]]; then
        log_err "tracked artifact: $hit"
      fi
    done <<<"$tracked"
    rc=1
  fi

  # The five root data roots are gitignored local volumes, not PR payload; a
  # legitimate data/ directory would otherwise fail every run and train people
  # to ignore this check. Caches are pruned for speed.
  hits="$(find "$ROOT" \
    \( -name .git -o -name .venv -o -name .pytest_cache -o -name .ruff_cache -o -name node_modules \) -prune -o \
    \( -path "$ROOT/data" -o -path "$ROOT/volumes" -o -path "$ROOT/landing" \
    -o -path "$ROOT/warehouse" -o -path "$ROOT/serving" \) -prune -o \
    -type f \( -name '*.parquet' -o -name '*.duckdb' -o -name '*.duckdb.wal' -o -name '.env' \) -print)" || find_rc=$?
  if ((find_rc != 0)); then
    log_err "find failed (exit $find_rc); artifact scan is incomplete"
    rc=1
  fi
  if [[ -n "$hits" ]]; then
    while IFS= read -r hit; do
      if [[ -n "$hit" ]]; then
        log_err "untracked artifact: ${hit#"$ROOT"/}"
      fi
    done <<<"$hits"
    rc=1
  fi

  if ((rc == 0)); then
    record E PASS "no data artifacts in the tree"
  else
    record E FAIL "remove the artifacts above"
    FAILED_CHECKS=$((FAILED_CHECKS + 1))
  fi
}

infra_filters() { # infra_filters -> newline-separated pull_request paths
  local workflow="$ROOT/.github/workflows/infra-ci.yml"
  if [[ ! -f "$workflow" ]]; then
    return 0
  fi
  # POSIX awk only (yq is not assumed on the host): scope to pull_request:,
  # track the paths: indentation, skip blank and comment lines, and stop at the
  # first non-blank, non-comment line that dedents to or past paths:. Inline
  # comments and optional single or double quotes are stripped.
  awk '
    /^[[:space:]]*#/ { next }
    /^[[:space:]]*$/ { next }
    /^[[:space:]]*pull_request:[[:space:]]*(#.*)?$/ { inpr = 1; next }
    inpr && !inpaths && /^[[:space:]]*paths:[[:space:]]*(#.*)?$/ {
      match($0, /^[[:space:]]*/)
      paths_indent = RLENGTH
      inpaths = 1
      next
    }
    inpaths {
      match($0, /^[[:space:]]*/)
      if (RLENGTH <= paths_indent) {
        inpaths = 0
        inpr = 0
        next
      }
      item = $0
      sub(/^[[:space:]]*-[[:space:]]*/, "", item)
      sub(/[[:space:]]+#.*$/, "", item)
      sub(/[[:space:]]+$/, "", item)
      gsub(/^["\047]|["\047]$/, "", item)
      if (item != "") print item
      next
    }
  ' "$workflow" | sort -u
}

select_scope() {
  local path filters
  if ((${#CHANGED[@]} > 0)); then
    for path in "${CHANGED[@]}"; do
      if path_matches_any "$path" 'producer/**'; then
        PRODUCER_CHANGED=1
      fi
    done
  fi

  filters="$(infra_filters)"
  if [[ -z "$filters" ]]; then
    warn "could not read infra-ci paths; not auto-selecting 'make verify-infra'"
    return 0
  fi
  filters="${filters//$'\n'/ }"
  if ((${#CHANGED[@]} > 0)); then
    for path in "${CHANGED[@]}"; do
      if path_matches_any "$path" "$filters"; then
        INFRA_MATCHED=1
      fi
    done
  fi
}

gate_id() { # gate_id <name> -> F1|F2|F3
  case "$1" in
    verify) printf 'F1' ;;
    test-producer) printf 'F2' ;;
    verify-infra) printf 'F3' ;;
  esac
}

gate_preconditions_ok() {
  run make check-infra check-infra-env check-infra-profiles
}

run_gates() {
  section "F. Gates"

  local name target answer blocked=0
  if ((FAILED_CHECKS > 0 && FORCE == 0)); then
    blocked=1
  fi

  for name in verify test-producer verify-infra; do
    target="make $name"

    if [[ "$name" == "test-producer" ]]; then
      if ((NO_PRODUCER)); then
        record "$(gate_id "$name")" SKIP "explicit --no-producer"
        SKIPPED+=("$target (--no-producer)")
        continue
      fi
      if ((PRODUCER_CHANGED == 0)); then
        record "$(gate_id "$name")" SKIP "no producer/** changes"
        SKIPPED+=("$target (not needed)")
        continue
      fi
    fi

    if [[ "$name" == "verify-infra" ]]; then
      if ((NO_INFRA)); then
        record "$(gate_id "$name")" SKIP "explicit --no-infra"
        SKIPPED+=("$target (--no-infra)")
        continue
      fi
      if ((FORCE_INFRA == 0 && INFRA_MATCHED == 0)); then
        record "$(gate_id "$name")" SKIP "no infra-ci path match"
        SKIPPED+=("$target (not needed)")
        continue
      fi
    fi

    if ((blocked)); then
      record "$(gate_id "$name")" SKIP "checks failed; pass --force to run gates anyway"
      SKIPPED+=("$target (checks failed)")
      continue
    fi

    if ((DRY_RUN)); then
      record "$(gate_id "$name")" SKIP "dry-run"
      SKIPPED+=("$target (dry-run)")
      continue
    fi

    if ((ASSUME_YES)); then
      answer="run"
    elif [[ -t 0 ]]; then
      printf 'Press Enter to run %s, or type s then Enter to skip: ' "$target" | tee -a "$LOG"
      IFS= read -r answer || answer="s"
      log_line "> ${answer:-<enter>}"
      case "$answer" in
        "" | y | Y) answer="run" ;;
        s | S) answer="skip" ;;
        *)
          warn "unrecognised answer '$answer'; skipping"
          answer="skip"
          ;;
      esac
    else
      record "$(gate_id "$name")" SKIP "non-interactive; pass --yes"
      SKIPPED+=("$target (non-interactive)")
      INCOMPLETE=1
      continue
    fi

    if [[ "$answer" == "skip" ]]; then
      record "$(gate_id "$name")" SKIP "skipped at prompt"
      SKIPPED+=("$target (skipped at prompt)")
      INCOMPLETE=1
      continue
    fi

    # Probed only once the gate is actually going to run, so a skip (explicit,
    # non-interactive, or at the prompt) never touches the host-only checks.
    if [[ "$name" == "verify-infra" ]] && ! gate_preconditions_ok; then
      if ((FORCE_INFRA)); then
        record "$(gate_id "$name")" FAIL "infra preconditions unmet"
        FAILED_GATES=$((FAILED_GATES + 1))
      else
        record "$(gate_id "$name")" SKIP "infra preconditions unmet (host-only: Docker and env file)"
        SKIPPED+=("$target (preconditions unmet)")
        INCOMPLETE=1
      fi
      continue
    fi

    RAN+=("$target")
    local rc=0
    if [[ "$name" == "verify-infra" && -n "$INFRA_PROFILES" ]]; then
      if ! run env INFRA_PROFILES="$INFRA_PROFILES" make verify-infra; then
        rc=1
      fi
    else
      if ! run make "$name"; then
        rc=1
      fi
    fi
    if ((rc == 0)); then
      record "$(gate_id "$name")" PASS "$target"
    else
      record "$(gate_id "$name")" FAIL "$target"
      FAILED_GATES=$((FAILED_GATES + 1))
    fi
  done
}

mutation_guard() { # mutation_guard <status-before>
  section "G. Repository mutation guard"

  local before="$1" after line
  after="$(git status --porcelain)"
  if [[ "$before" == "$after" ]]; then
    record MUT PASS "no tracked or non-ignored changes"
    return 0
  fi

  log_err "working tree changed while the gates ran:"
  while IFS= read -r line; do
    if [[ -n "$line" ]]; then
      log_err "  $line"
    fi
  done < <(comm -13 <(printf '%s\n' "$before" | sort) <(printf '%s\n' "$after" | sort))
  record MUT FAIL "gates mutated tracked or non-ignored files"
  MUTATION=1
}

pr_title() {
  local subject
  subject="$(git log -1 --format=%s 2>/dev/null || true)"
  printf '%s' "$subject" | sed -E 's/ \(#[0-9]+\)$//'
}

summary() {
  section "H. Summary"

  local row id result detail path
  log_line "$(printf '%-10s | %-6s | %s' "CHECK" "RESULT" "DETAIL")"
  log_line "-----------+--------+-------"
  for row in "${RESULTS[@]}"; do
    id="${row%%|*}"
    row="${row#*|}"
    result="${row%%|*}"
    detail="${row#*|}"
    log_line "$(printf '%-10s | %-6s | %s' "$id" "$result" "$detail")"
  done

  log_line ""
  log_line "branch:        ${BRANCH:-<detached>}"
  log_line "base branch:   $BASE_BRANCH"
  log_line "commits:       $COMMIT_COUNT"
  log_line "changed files: ${#CHANGED[@]}"
  if ((${#CHANGED[@]} > 0)); then
    for path in "${CHANGED[@]}"; do
      log_line "  $path"
    done
  fi

  log_line ""
  if ((${#RAN[@]} == 0)); then
    log_line "ran:           <none>"
  else
    log_line "ran:"
    for row in "${RAN[@]}"; do
      log_line "  $row"
    done
  fi
  if ((${#SKIPPED[@]} == 0)); then
    log_line "skipped:       <none>"
  else
    log_line "skipped:"
    for row in "${SKIPPED[@]}"; do
      log_line "  $row"
    done
  fi

  log_line ""
  log_line "suggested PR metadata:"
  log_line "  base:  $BASE_BRANCH"
  log_line "  title: $(pr_title)"
  if [[ -n "$TICKET" ]]; then
    log_line "  Closes #$TICKET"
  fi

  log_line ""
  log_line "expected CI checks:"
  log_line "  quality-gate"
  log_line "  secrets"
  log_line "  branch-name"
  if ((PRODUCER_CHANGED)); then
    log_line "  producer-ci"
  fi
  if ((INFRA_MATCHED)); then
    log_line "  infra-ci"
  fi

  log_line ""
  log_line "log: $LOG"
  SUMMARY_PRINTED=1
}

final_exit() {
  if ((DRY_RUN)); then
    printf '0'
  elif ((FAILED_CHECKS > 0 || FAILED_GATES > 0 || MUTATION > 0)); then
    printf '1'
  elif ((INCOMPLETE > 0)); then
    printf '2'
  else
    printf '0'
  fi
}

# Invoked through the EXIT trap below; ShellCheck cannot see that edge.
# shellcheck disable=SC2329
on_exit() {
  local rc=$?
  if ((rc != 0 && SUMMARY_PRINTED == 0)) && [[ -n "$LOG" ]]; then
    log_err "log: $LOG"
  fi
  return 0
}

main() {
  parse_args "$@"
  require_cmd git
  require_cmd make
  require_cmd awk
  require_cmd find
  require_cmd tee
  require_cmd date
  require_cmd comm
  require_cmd sed

  resolve_config
  _timestamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  init_log

  check_a_repo
  check_b_branch
  check_c_base
  check_d_diff
  check_e_artifacts

  select_scope

  local status_before
  status_before="$(git status --porcelain)"
  run_gates
  mutation_guard "$status_before"

  summary
  exit "$(final_exit)"
}

trap on_exit EXIT
trap 'exit 130' INT TERM

main "$@"
