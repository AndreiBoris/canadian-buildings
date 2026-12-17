#!/usr/bin/env bash
#
# Retry a command on transient GitHub API failures.
#
# Usage: retry-gh-api.sh <command> [args...]
#
# Only 5xx, HTTP 429, secondary-rate-limit, and GitHub's transient GraphQL
# "Something went wrong" responses are retried. Callers must pass file-based
# inputs (for example `gh api --input payload.json`) because stdin is consumed
# on the first attempt and would be empty on a retry.
#
# Failed-attempt stdout is buffered and discarded: `gh api` prints the error
# response body to stdout, which would otherwise corrupt the caller's capture.
set -euo pipefail

if (( $# == 0 )); then
  echo "usage: retry-gh-api.sh <command> [args...]" >&2
  exit 2
fi

max_attempts=3
outfile="$(mktemp)"
errfile="$(mktemp)"
trap 'rm -f "$outfile" "$errfile"' EXIT

fail() {
  if [ -s "$outfile" ]; then
    head -c 4096 "$outfile" >&2
    printf '\n' >&2
  fi
  exit 1
}

for (( attempt = 1; attempt <= max_attempts; attempt++ )); do
  if "$@" >"$outfile" 2>"$errfile"; then
    cat "$outfile"
    exit 0
  fi

  cat "$errfile" >&2

  if (( attempt == max_attempts )); then
    fail
  fi

  if grep -Eqi 'secondary rate limit|HTTP 429' "$errfile"; then
    delay=60
  elif grep -Eqi \
    'HTTP 5[0-9][0-9]|Something went wrong while executing your query' \
    "$errfile"; then
    if (( attempt == 1 )); then
      delay=5
    else
      delay=15
    fi
  else
    fail
  fi

  sleep "$delay"
done
