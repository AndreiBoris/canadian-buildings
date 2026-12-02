#!/usr/bin/env bash
#
# Run one quality-gate target inside the baked toolchain image.
#
# The workflow builds the image from development/sandbox/opencode-strict and
# exports QUALITY_GATE_IMAGE. Keeping the container invocation in one place
# gives every target the same user, cache directories, and log file.
set -euo pipefail

target="${1:?usage: run-gate.sh <secrets|lint|typecheck|test|test-producer|verify>}"
case "$target" in
  secrets | lint | typecheck | test | test-producer | verify) ;;
  *)
    echo "error: unknown quality-gate target: $target" >&2
    exit 2
    ;;
esac

: "${QUALITY_GATE_IMAGE:?QUALITY_GATE_IMAGE is not set}"
: "${GITHUB_WORKSPACE:?GITHUB_WORKSPACE is not set}"
: "${RUNNER_TEMP:?RUNNER_TEMP is not set}"

log_dir="${RUNNER_TEMP}/quality-gate"
mkdir -p "$log_dir"

# The gate is offline by design; --network none makes an accidental external
# dependency fail here instead of silently passing in CI.
docker run --rm --network none \
  --user "$(id -u):$(id -g)" \
  -e HOME=/tmp \
  -e XDG_CACHE_HOME=/tmp/.cache \
  -e XDG_CONFIG_HOME=/tmp/.config \
  -e USER=runner \
  -e LOGNAME=runner \
  -e CI=true \
  -e GITHUB_ACTIONS=true \
  -e USE_FIXTURES=true \
  -e RUFF_OUTPUT_FORMAT=github \
  -v "${GITHUB_WORKSPACE}:/workspace" \
  -w /workspace \
  --entrypoint bash \
  "$QUALITY_GATE_IMAGE" \
  -c 'exec make --no-print-directory "$1"' _ "$target" \
  2>&1 | tee "${log_dir}/${target}.log"
