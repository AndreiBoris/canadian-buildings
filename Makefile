# Docker Sandboxes (sbx) helpers.
#
# Run from any worktree or subdirectory. Recipes always cd to the directory that
# contains all the worktrees before calling sbx, so the sandbox mounts the whole
# worktrees tree.
#
# Quick start:
#   make lock      # host-only: resolve pyproject.toml into uv.lock in a container
#   make sbx       # rebuild on hash change, then run/re-attach
#   make sbx-new   # flush the WAL, remove the sandbox, apply the kit, rebuild

SHELL       := /bin/bash
SBX         ?= sbx
KIT_NAME    ?= opencode
REPO_ROOT   := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
KIT_DIR     := $(REPO_ROOT)/development/sandbox/opencode-strict
APPLY_RULES := $(KIT_DIR)/apply-rules.sh
IMAGE_HASH  := $(REPO_ROOT)/development/sandbox/image-hash.sh
CHECK_POLICY := $(REPO_ROOT)/development/sandbox/check-sbx-policy.sh
KIT_SHORTCUT_DIR ?= $(HOME)/.config/sbx-kits/$(KIT_NAME)

# Resolve the directory that contains all worktrees from git's common dir
# (e.g. <root>/main/.git -> <root>). Override with WORKTREES_ROOT=... when the
# primary repo does not live inside the worktrees directory.
GIT_COMMON_DIR := $(shell git -C "$(KIT_DIR)" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
ifeq ($(strip $(GIT_COMMON_DIR)),)
WORKTREES_ROOT ?=
else
WORKTREES_ROOT ?= $(abspath $(GIT_COMMON_DIR)/../..)
endif

# One kit and one sandbox, matching the original worktrees flow. The sandbox
# name is overridable; the stamp lets `make sbx` rebuild only when the six
# image inputs change.
SANDBOX_NAME ?= $(if $(WORKTREES_ROOT),$(KIT_NAME)-$(notdir $(WORKTREES_ROOT)),)
CACHE_DIR    ?= $(if $(XDG_CACHE_HOME),$(XDG_CACHE_HOME),$(HOME)/.cache)
KIT_STAMP    := $(CACHE_DIR)/opencode-sbx/$(SANDBOX_NAME).kit.hash
SANDBOX_HASH := $(shell "$(IMAGE_HASH)" "$(REPO_ROOT)" 2>/dev/null)

# The uv image is pinned once in the Dockerfile; reuse it for digest checks.
UV_VERSION ?= $(shell sed -n 's/^ARG UV_VERSION=//p' "$(KIT_DIR)/opencode.dockerfile")
UV_DIGEST  ?= $(shell sed -n 's/^ARG UV_DIGEST=//p' "$(KIT_DIR)/opencode.dockerfile")
UV_IMAGE   := ghcr.io/astral-sh/uv:$(UV_VERSION)@sha256:$(UV_DIGEST)

# The scratch uv image is fine for copying /uv into the final image, but
# `uv lock` needs a Python interpreter. Use the Python-enabled variant for lock.
UV_LOCK_TAG    ?= $(UV_VERSION)-python3.14-trixie
UV_LOCK_DIGEST ?= 65557d27bba9d043ce89a7f1ef82bfdaffb1ce45f5e81fce1efd085050673154
UV_LOCK_IMAGE  := ghcr.io/astral-sh/uv:$(UV_LOCK_TAG)@sha256:$(UV_LOCK_DIGEST)

# Persistent volumes need sbx 0.50+; older versions drop the volume on rm.
SBX_MIN_VERSION ?= 0.50.0
SBX_RM_FLAGS    ?=
# Provisioning command for the create/rebuild step in sbx-new. `run` starts the
# agent; `create` provisions without an agent session and lets the sandbox
# idle-stop. sbx-ensure passes `create` so manual commands never start the TUI.
SBX_BUILD_CMD   ?= run

# Raw command for sbx-exec. $(value ...) keeps Make from expanding $VAR or
# interpreting the text; the export hands the untouched string to the recipe
# shell, which passes it to `bash -c` verbatim.
export SBX_CMD := $(value CMD)
SKIP_FLUSH      ?= 0
STATE_FLUSH_SCRIPT := $(REPO_ROOT)/development/sandbox/opencode-state-flush.sh
VENV_PYTHON      ?= /opt/venv/bin/python

# Versioned git hooks (branch-name validation).
HOOKS_PATH ?= .githooks

.DEFAULT_GOAL := help
.PHONY: help hooks hooks-off hooks-test check-root check-hash check-docker check-uv-image check-uv-lock-image uv-digest uv-lock-digest verify verify-raw pre-pr stale-guard lint secrets secrets-config secrets-config-raw secrets-raw secrets-staged secrets-staged-raw format format-raw contracts contracts-raw typecheck test test-producer test-producer-raw host-venv infra-env check-infra check-infra-env check-infra-profiles infra-up infra-down infra-reset infra-logs infra-bootstrap infra-bootstrap-garage infra-bootstrap-lakekeeper verify-infra lock sbx-accept sbx-accept-raw sbx sbx-new sbx-ensure sbx-shell sbx-exec sbx-exec-check sbx-apply sbx-settings sbx-check-policy sbx-flush sbx-rm sbx-check-version sbx-where sbx-ls sbx-version

help:
	@printf '%s\n' \
	  'Git hooks:' \
	  '' \
	  '  make hooks        Install branch-name hooks (all worktrees)' \
	  '  make hooks-off    Disable the branch-name hooks' \
	  '  make hooks-test   Run the branch-name rule tests' \
	  '' \
	  'Quality gate:' \
	  '' \
	  '  make verify       Run stale check, secrets, lint, typecheck and tests (sandbox-aware)' \
	  '  make verify-raw   Run the checks without sandbox delegation' \
	  '  make pre-pr       Check the branch and run the gates CI will run (PR preflight)' \
	  '                    PRE_PR_ARGS="--dry-run|--yes|--force|--no-producer|--no-infra"' \
	  '                    ALLOWED_PATHS / FORBIDDEN_PATHS / EXPECTED_COMMITS / TICKET pass through' \
	  '  make format       Format Python and TOML (sandbox-aware, mutating)' \
	  '  make contracts    Regenerate JSON Schemas from Pydantic models' \
	  '  make lint         Run static checks' \
	  '  make secrets-config  Validate .betterleaks.toml (betterleaks)' \
	  '  make secrets      Scan the working tree for secrets (betterleaks)' \
	  '  make secrets-staged  Scan staged changes for secrets (betterleaks)' \
	  '  make typecheck    Run pyrefly' \
	  '  make test         Run pytest from /opt/venv' \
	  '  make test-producer  Run producer tests only (isolated synthetic boundary)' \
	  '  make sbx-accept   Run the baked-toolchain acceptance checks' \
	  '' \
	  'Local environment:' \
	  '' \
	  '  make host-venv    Sync the host .venv from uv.lock (uv sync --frozen; host only)' \
	  '  make infra-env    Generate missing local infra secrets (merge-only; host only by default)' \
	  '                    Use ENV_FILE=... to override the target; --force rotates (then infra-reset)' \
	  '  make infra-up     Start INFRA_PROFILES services (host only)' \
	  '                    INFRA_PROFILES="storage streaming"; SERVICES="garage redpanda"' \
	  '  make infra-down   Stop every profile, keeping named volumes' \
	  '  make infra-reset  Wipe every profile volume and recreate INFRA_PROFILES (destructive)' \
	  '  make infra-logs   Follow logs for INFRA_PROFILES and SERVICES' \
	  '  make infra-bootstrap-garage  Assign layout, create buckets/keys, set landing TTL' \
	  '  make infra-bootstrap-lakekeeper  Bootstrap Lakekeeper and register the warehouse catalog' \
	  '                    Set LAKEKEEPER_BOOTSTRAP_ARGS=--sync-credential to rotate the stored key' \
	  '  make infra-bootstrap  Run the selected profile bootstraps (does not start the stack)' \
	  '  make verify-infra Run live tests for INFRA_PROFILES (host only)' \
	  '  See infra/README.md for the local infra runbook and security checklist' \
	  '' \
	  'Dependency lock:' \
	  '' \
	  '  make lock         Run uv lock in a throwaway container (host only)' \
	  '  make uv-digest    Print the pinned uv build image index digest' \
	  '  make uv-lock-digest  Print the pinned uv lock image index digest' \
	  '' \
	  'Docker Sandboxes (sbx) targets:' \
	  '' \
	  '  make sbx          Rebuild on hash change; run/re-attach the sandbox' \
	  '  make sbx-new      Flush the WAL, remove, apply the kit, rebuild and run' \
	  '  make sbx-shell    Open an interactive shell in the worktrees root' \
	  '  make sbx-exec     One-shot command: make sbx-exec CMD="..."' \
	  '  make sbx-apply    Copy kit and project files to ~/.config/sbx-kits/$(KIT_NAME)' \
	  '  make sbx-settings Set the kit.shortcuts.$(KIT_NAME) shortcut' \
	  '  make sbx-check-policy  Assert the strict three-domain allow-list' \
	  '  make sbx-flush    Checkpoint the OpenCode WAL and flush the state volume' \
	  '  make sbx-rm       Remove the sandbox VM (volume and host files kept)' \
	  '  make sbx-where    Show resolved paths and the content hash' \
	  '  make sbx-ls       List sandboxes' \
	  '  make sbx-version  Print opencode version inside the sandbox' \
	  '' \
	  'worktrees root: $(if $(WORKTREES_ROOT),$(WORKTREES_ROOT),<unresolved>)' \
	  'sandbox name:   $(if $(SANDBOX_NAME),$(SANDBOX_NAME),<unresolved>)' \
	  'sandbox hash:   $(if $(SANDBOX_HASH),$(SANDBOX_HASH),<unresolved — run make lock>)' \
	  'kit stamp:      $(KIT_STAMP)'

# Install the versioned hooks once per clone. core.hooksPath lives in the shared
# .git/config, so this covers every worktree; the relative path resolves to each
# worktree's own checked-out copy of .githooks.
hooks:
	@chmod +x "$(HOOKS_PATH)"/pre-commit "$(HOOKS_PATH)"/pre-push
	@git config core.hooksPath "$(HOOKS_PATH)"
	@echo "core.hooksPath -> $(HOOKS_PATH) (applies to all worktrees)"

hooks-off:
	@git config --unset core.hooksPath 2>/dev/null || true
	@echo "core.hooksPath unset; branch-name hooks disabled"

hooks-test:
	@./development/githooks/test-branch-names.sh

check-root:
	@command -v "$(SBX)" >/dev/null 2>&1 || { echo "error: '$(SBX)' not found on PATH" >&2; exit 1; }
	@test -n "$(WORKTREES_ROOT)" || { echo "error: cannot resolve the worktrees root; set WORKTREES_ROOT=..." >&2; exit 1; }
	@test -n "$(SANDBOX_NAME)" || { echo "error: cannot resolve the sandbox name; set SANDBOX_NAME=..." >&2; exit 1; }

check-hash:
	@test -n "$(SANDBOX_HASH)" || { echo "error: cannot compute the sandbox hash; uv.lock is missing — run 'make lock' first" >&2; exit 1; }

check-docker:
	@command -v docker >/dev/null 2>&1 || { echo "error: 'docker' not found on PATH" >&2; exit 1; }
	@docker info >/dev/null 2>&1 || { echo "error: Docker daemon unavailable; run 'make lock' on the host" >&2; exit 1; }

check-uv-image:
	@printf '%s' "$(UV_VERSION)" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$$' || { echo "error: cannot parse UV_VERSION from $(KIT_DIR)/opencode.dockerfile" >&2; exit 1; }
	@printf '%s' "$(UV_DIGEST)" | grep -Eq '^[0-9a-f]{64}$$' || { echo "error: UV_DIGEST must be the bare 64-character sha256 digest" >&2; exit 1; }

check-uv-lock-image:
	@printf '%s' "$(UV_LOCK_TAG)" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+-python3\.14-trixie$$' || { echo "error: unexpected UV_LOCK_TAG: $(UV_LOCK_TAG)" >&2; exit 1; }
	@printf '%s' "$(UV_LOCK_DIGEST)" | grep -Eq '^[0-9a-f]{64}$$' || { echo "error: UV_LOCK_DIGEST must be the bare 64-character sha256 digest" >&2; exit 1; }

uv-digest:
	@docker buildx imagetools inspect "ghcr.io/astral-sh/uv:$(UV_VERSION)" --format '{{json .Manifest.Digest}}' | tr -d '"'

uv-lock-digest:
	@docker buildx imagetools inspect "ghcr.io/astral-sh/uv:$(UV_LOCK_TAG)" --format '{{json .Manifest.Digest}}' | tr -d '"'

# Run a raw target in the sandbox, or directly when already inside it. The
# second argument is non-empty only for the staged scan, which must receive
# Git's hook environment (the temporary index from `git commit -a`).
define run_in_sandbox
@if [ -f /etc/opencode/sandbox ]; then \
  $(MAKE) --no-print-directory $(1); \
elif command -v "$(SBX)" >/dev/null 2>&1; then \
  $(MAKE) --no-print-directory check-root check-hash || exit 1; \
  if ! $(SBX) ls -q 2>/dev/null | grep -qx "$(SANDBOX_NAME)"; then \
    echo "error: sandbox $(SANDBOX_NAME) does not exist or is stale — run 'make sbx'" >&2; \
    exit 1; \
  fi; \
  set --; \
  if [ -n "$(2)" ]; then \
    if [ -n "$${GIT_INDEX_FILE:-}" ]; then set -- "$$@" "GIT_INDEX_FILE=$$GIT_INDEX_FILE"; fi; \
    if [ -n "$${GIT_DIR:-}" ]; then set -- "$$@" "GIT_DIR=$$GIT_DIR"; fi; \
    if [ -n "$${GIT_WORK_TREE:-}" ]; then set -- "$$@" "GIT_WORK_TREE=$$GIT_WORK_TREE"; fi; \
  fi; \
  $(SBX) exec "$(SANDBOX_NAME)" -- env "$$@" bash -lc 'cd "$(CURDIR)" && make --no-print-directory $(1)'; \
else \
  echo "error: not inside the sandbox and '$(SBX)' is not on PATH" >&2; \
  echo "       start the sandbox with 'make sbx' and retry" >&2; \
  exit 1; \
fi
endef

# Quality gate. Inside the sandbox this runs directly; on the host it delegates
# into the sandbox so the toolchain lives in one place. A stopped sandbox is
# started on demand; a sandbox that does not exist fails closed.
verify:
	$(call run_in_sandbox,verify-raw)

verify-raw: stale-guard secrets-raw lint typecheck test

stale-guard:
	@expected="$(SANDBOX_HASH)"; \
	if [ -f /etc/opencode/sandbox.hash ]; then actual="$$(cat /etc/opencode/sandbox.hash)"; else actual=""; fi; \
	if [ -z "$$expected" ]; then \
	  echo "error: cannot compute the sandbox hash; uv.lock is missing — run 'make lock'" >&2; \
	  exit 1; \
	fi; \
	if [ "$$actual" != "$$expected" ]; then \
	  echo "error: sandbox image is stale (expected $$expected, image $$actual)" >&2; \
	  echo "       run 'make sbx' on the host to rebuild the sandbox" >&2; \
	  exit 1; \
	fi

lint: secrets-config-raw
	ruff check .
	ruff format --check .
	yamllint . .yamllint .yamlfmt
	yamlfmt -lint -gitignore_excludes . .yamlfmt
	check-jsonschema --builtin-schema vendor.github-workflows \
	  $$(git ls-files -co --exclude-standard -- '.github/workflows/*.yml' '.github/workflows/*.yaml')
	check-jsonschema --builtin-schema custom.github-workflows-require-timeout \
	  $$(git ls-files -co --exclude-standard -- '.github/workflows/*.yml' '.github/workflows/*.yaml')
	check-jsonschema --builtin-schema vendor.github-issue-forms .github/ISSUE_TEMPLATE/work-item.yml
	check-jsonschema --check-metaschema \
	  contracts/http_defaults.schema.json contracts/federal_sources.schema.json \
	  contracts/cities.schema.json contracts/dim_data_sources.schema.json \
	  contracts/property_transactions.schema.json
	check-jsonschema --schemafile contracts/http_defaults.schema.json \
	  ingestion/config/http_defaults.yaml
	check-jsonschema --schemafile contracts/federal_sources.schema.json \
	  ingestion/config/federal_sources.yaml
	check-jsonschema --schemafile contracts/cities.schema.json \
	  ingestion/config/cities.yaml
	taplo fmt --check
	actionlint
	hadolint --failure-threshold warning development/sandbox/opencode-strict/opencode.dockerfile
	shellcheck $$(git ls-files -co --exclude-standard -- '*.sh') .githooks/pre-commit .githooks/pre-push .githooks/lib/branch-name.sh

# Secret scanning is separate from lint so CI can fail and annotate it on its own.
secrets:
	$(call run_in_sandbox,secrets-raw)

secrets-config:
	$(call run_in_sandbox,secrets-config-raw)

# Fail on an invalid config and on a valid TOML that resolves to zero rules
# (for example, a dropped [extend] useDefault). The config is default-only by
# policy; see docs/development/secrets.md.
secrets-config-raw:
	@set -euo pipefail; \
	status=0; \
	out="$$(betterleaks config check .betterleaks.toml 2>&1)" || status=$$?; \
	printf '%s\n' "$$out"; \
	if [ "$$status" -ne 0 ]; then exit "$$status"; fi; \
	printf '%s\n' "$$out" | grep -Eq 'OK: [1-9][0-9]* rules' || { \
	  echo "error: .betterleaks.toml resolves to zero rules; keep [extend] useDefault = true" >&2; \
	  exit 1; \
	}; \
	grep -Eq '^[[:space:]]*useDefault[[:space:]]*=[[:space:]]*true' .betterleaks.toml || { \
	  echo "error: .betterleaks.toml must keep [extend] useDefault = true" >&2; \
	  exit 1; \
	}

secrets-raw: secrets-config-raw
	betterleaks dir --config .betterleaks.toml --redact --verbose --no-banner .

secrets-staged:
	$(call run_in_sandbox,secrets-staged-raw,git-env)

secrets-staged-raw: stale-guard secrets-config-raw
	betterleaks git --pre-commit --staged --config .betterleaks.toml --redact --verbose --no-banner .

# Mutating formatter. Delegates into the sandbox because ruff and taplo are not
# assumed to exist on the host.
format:
	$(call run_in_sandbox,format-raw)

format-raw:
	ruff format .
	taplo fmt

# Mutating exporter for committed contracts/*.schema.json. The contract tests
# fail if these generated files drift from the Pydantic models.
contracts:
	$(call run_in_sandbox,contracts-raw)

contracts-raw:
	PYTHONPATH=src "$(VENV_PYTHON)" -m canadian_buildings.config.schema_export

typecheck:
	@if [ -f pyproject.toml ]; then \
	  if [ -x "$(VENV_PYTHON)" ]; then \
	    pyrefly check --python-interpreter-path "$(VENV_PYTHON)"; \
	  else \
	    pyrefly check; \
	  fi; \
	else \
	  echo "pyrefly: no pyproject.toml"; \
	fi

test:
	@if [ -x "$(VENV_PYTHON)" ]; then \
	  "$(VENV_PYTHON)" -m pytest; \
	else \
	  echo "error: $(VENV_PYTHON) is missing; run 'make sbx-new' to build the locked environment" >&2; \
	  exit 1; \
	fi

# Producer tests are intentionally outside `make verify` so the synthetic
# boundary stays isolated; `producer-ci` runs this target on producer changes.
test-producer:
	$(call run_in_sandbox,test-producer-raw)

test-producer-raw: stale-guard
	@if [ -x "$(VENV_PYTHON)" ]; then \
	  "$(VENV_PYTHON)" -m pytest producer/tests; \
	else \
	  echo "error: $(VENV_PYTHON) is missing; run 'make sbx-new' to build the locked environment" >&2; \
	  exit 1; \
	fi

# Pull-request preflight. Orchestrates the offline gate and the path-selected
# gates through development/pre-pr-verify.sh. Not used by CI, and deliberately
# not wrapped in run_in_sandbox: verify-infra is host-only, so the script owns
# the host/sandbox split.
#   make pre-pr PRE_PR_ARGS="--dry-run"
#   make pre-pr ALLOWED_PATHS="producer tests" EXPECTED_COMMITS=1
PRE_PR_ARGS ?=

pre-pr:
	@development/pre-pr-verify.sh $(PRE_PR_ARGS); \
	  rc=$$?; \
	  printf 'pre-pr: exit %s\n' "$$rc"; \
	  exit $$rc

# Host .venv workflow. The sandbox has its own immutable /opt/venv, so this
# target is host-only and fails closed inside sbx.
host-venv:
	@if [ -f /etc/opencode/sandbox ]; then \
	  echo "error: make host-venv is host-only; run it outside the sandbox" >&2; \
	  exit 1; \
	fi
	cd "$(REPO_ROOT)" && uv sync --frozen

# Merge-only local secret generation. The default write path is the shared XDG
# env file, never a repo-local .env. Pass ENV_FILE to override explicitly.
ENV_FILE ?=
INFRA_ENV_ARGS ?=
infra-env:
	@if [ -f /etc/opencode/sandbox ] && [ -z "$(strip $(ENV_FILE))" ]; then \
	  echo "error: default infra-env target is host-only; pass ENV_FILE=/tmp/... inside the sandbox" >&2; \
	  exit 1; \
	fi
	@cd "$(REPO_ROOT)" && if [ -f /etc/opencode/sandbox ]; then \
	  test -x "$(VENV_PYTHON)" || { echo "error: $(VENV_PYTHON) is missing; run 'make sbx-new'" >&2; exit 1; }; \
	  "$(VENV_PYTHON)" -m infra.env_gen $(if $(strip $(ENV_FILE)),--env-file "$(ENV_FILE)") $(INFRA_ENV_ARGS); \
	else \
	  uv run --frozen python -m infra.env_gen $(if $(strip $(ENV_FILE)),--env-file "$(ENV_FILE)") $(INFRA_ENV_ARGS); \
	fi

# Local Compose stack. INFRA_COMPOSE is recursive so the env-file lookup runs
# when a target executes, not during `make help` or `make verify`. Infra
# targets use the same shared write path as `make infra-env`: explicit
# ENV_FILE, then CANADIAN_BUILDINGS_ENV_FILE, then the XDG file. A repo-local
# .env is deliberately not selected here; runtime reads keep their own
# default_env_file() hierarchy.
INFRA_COMPOSE_FILE := $(REPO_ROOT)/infra/docker-compose.yml
empty :=
space := $(empty) $(empty)
INFRA_PROFILES ?= storage streaming
SERVICES ?=
INFRA_PROFILE_ARGS = $(foreach profile,$(INFRA_PROFILES),--profile $(profile))
INFRA_PROFILE_MARKER_storage := infra_storage
INFRA_PROFILE_MARKER_streaming := infra_streaming
INFRA_VERIFY_MARKERS = $(foreach profile,$(INFRA_PROFILES),$(INFRA_PROFILE_MARKER_$(profile)))
INFRA_VERIFY_EXPR = $(subst $(space), or ,$(strip $(INFRA_VERIFY_MARKERS)))
INFRA_VALID_PROFILES := storage streaming
INFRA_ENV_FILE ?= $(or \
  $(strip $(ENV_FILE)), \
  $(strip $(CANADIAN_BUILDINGS_ENV_FILE)), \
  $(strip $(if $(strip $(XDG_CONFIG_HOME)),$(XDG_CONFIG_HOME),$(HOME)/.config)/canadian-buildings/.env))
# Compose gives exported shell values precedence over --env-file. Unset these
# for infra targets so the shared env file is authoritative.
INFRA_ENV_KEYS := GARAGE_RPC_SECRET GARAGE_ADMIN_TOKEN POSTGRES_SUPERUSER_PASSWORD LAKEKEEPER_DB_PASSWORD DAGSTER_DB_PASSWORD MARQUEZ_DB_PASSWORD LAKEKEEPER__PG_ENCRYPTION_KEY
# The live verification suite loads the env file directly, so it must also
# ignore the admin URL and every runtime key that a stale shell could export.
INFRA_ADMIN_ENV_KEYS := GARAGE_ADMIN_URL GARAGE_ADMIN_TOKEN GARAGE_RPC_SECRET POSTGRES_SUPERUSER_PASSWORD LAKEKEEPER_DB_PASSWORD DAGSTER_DB_PASSWORD MARQUEZ_DB_PASSWORD LAKEKEEPER__PG_ENCRYPTION_KEY
INFRA_RUNTIME_ENV_KEYS := LAKEHOUSE_S3_ENDPOINT LAKEHOUSE_S3_REGION LAKEHOUSE_CATALOG_URI LAKEHOUSE_CATALOG_WAREHOUSE LANDING_RW_ACCESS_KEY_ID LANDING_RW_SECRET_ACCESS_KEY WAREHOUSE_RW_ACCESS_KEY_ID WAREHOUSE_RW_SECRET_ACCESS_KEY SERVING_RW_ACCESS_KEY_ID SERVING_RW_SECRET_ACCESS_KEY
INFRA_STREAMING_ENV_KEYS := STREAMING_KAFKA_BOOTSTRAP_SERVERS STREAMING_CONSUMER_GROUP
INFRA_VERIFY_ENV_KEYS := $(INFRA_ADMIN_ENV_KEYS) $(INFRA_RUNTIME_ENV_KEYS) $(INFRA_STREAMING_ENV_KEYS)
INFRA_COMPOSE = env $(foreach key,$(INFRA_ENV_KEYS),-u $(key)) docker compose --env-file "$(INFRA_ENV_FILE)" -f "$(INFRA_COMPOSE_FILE)"

check-infra:
	@if [ -f /etc/opencode/sandbox ]; then \
	  echo "error: infra targets are host-only; run them outside the sandbox" >&2; \
	  exit 1; \
	fi
	@command -v docker >/dev/null 2>&1 || { echo "error: 'docker' not found on PATH" >&2; exit 1; }
	@docker compose version >/dev/null 2>&1 || { echo "error: 'docker compose' is not available" >&2; exit 1; }
	@docker info >/dev/null 2>&1 || { echo "error: Docker daemon unavailable" >&2; exit 1; }

check-infra-env:
	@env_file="$(INFRA_ENV_FILE)"; \
	if [ -z "$$env_file" ]; then \
	  echo "error: could not resolve INFRA_ENV_FILE; run 'make infra-env' or set ENV_FILE=..." >&2; \
	  exit 1; \
	fi; \
	test -f "$$env_file" || { \
	  echo "error: env file $$env_file not found; run 'make infra-env'" >&2; \
	  exit 1; \
	}

check-infra-profiles:
	@set -eu; \
	profiles="$(strip $(INFRA_PROFILES))"; \
	if [ -z "$$profiles" ]; then \
	  echo "error: INFRA_PROFILES is empty; choose from: $(INFRA_VALID_PROFILES)" >&2; \
	  exit 1; \
	fi; \
	for profile in $$profiles; do \
	  case "$$profile" in \
	    storage|streaming) ;; \
	    *) echo "error: unknown INFRA_PROFILES value '$$profile'; choose from: $(INFRA_VALID_PROFILES)" >&2; exit 1 ;; \
	  esac; \
	done

infra-up: check-infra check-infra-env check-infra-profiles
	$(INFRA_COMPOSE) $(INFRA_PROFILE_ARGS) up -d --wait --wait-timeout 180 --remove-orphans $(SERVICES)

infra-down: check-infra check-infra-env
	$(INFRA_COMPOSE) --profile '*' down --remove-orphans

infra-reset: check-infra check-infra-env check-infra-profiles
	$(INFRA_COMPOSE) --profile '*' down -v --remove-orphans
	$(INFRA_COMPOSE) $(INFRA_PROFILE_ARGS) up -d --wait --wait-timeout 180 --remove-orphans

infra-logs: check-infra check-infra-env check-infra-profiles
	$(INFRA_COMPOSE) $(INFRA_PROFILE_ARGS) logs -f --tail=200 $(SERVICES)

# Idempotent Garage layout, bucket, scoped-key, and landing-TTL bootstrap.
# Host-only; reads the same shared env file as Compose.
infra-bootstrap-garage: check-infra check-infra-env
	@cd "$(REPO_ROOT)" && uv run --frozen python -m infra.bootstrap_garage --env-file "$(INFRA_ENV_FILE)"

# Optional Lakekeeper CLI arguments, e.g.
#   make infra-bootstrap-lakekeeper LAKEKEEPER_BOOTSTRAP_ARGS=--sync-credential
LAKEKEEPER_BOOTSTRAP_ARGS ?=

# Idempotent Lakekeeper bootstrap and warehouse catalog registration.
# Host-only; reads the same shared env file as Compose.
infra-bootstrap-lakekeeper: check-infra check-infra-env
	@cd "$(REPO_ROOT)" && uv run --frozen python -m infra.bootstrap_lakekeeper --env-file "$(INFRA_ENV_FILE)" $(LAKEKEEPER_BOOTSTRAP_ARGS)

# Run the selected profile bootstraps in order. This deliberately does not
# start Compose. SERVICES is intentionally ignored: bootstraps are
# profile-scoped, not service-scoped.
infra-bootstrap: check-infra check-infra-env check-infra-profiles
	@cd "$(REPO_ROOT)" && if [ -n "$(filter storage,$(INFRA_PROFILES))" ]; then \
	  $(MAKE) --no-print-directory infra-bootstrap-garage && \
	  $(MAKE) --no-print-directory infra-bootstrap-lakekeeper; \
	fi
	@cd "$(REPO_ROOT)" && if [ -n "$(filter streaming,$(INFRA_PROFILES))" ]; then \
	  uv run --frozen python -m infra.bootstrap_redpanda --env-file "$(INFRA_ENV_FILE)"; \
	fi

# Live Phase 2 contract. Host-only because it needs the Compose stack and the
# shared env file. Ambient exports are unset so the env file, not the caller's
# shell, supplies every credential. The marker expression is profile-scoped.
verify-infra: check-infra check-infra-env check-infra-profiles
	@cd "$(REPO_ROOT)" && env $(foreach key,$(INFRA_VERIFY_ENV_KEYS),-u $(key)) \
	  CANADIAN_BUILDINGS_ENV_FILE="$(INFRA_ENV_FILE)" \
	  uv run --frozen pytest -m "infra and ($(INFRA_VERIFY_EXPR))"

# Lock resolution never runs on the host. The Python-enabled uv image supplies
# the interpreter that `uv lock` needs; the tmpfs keeps /tmp writable.
lock: check-docker check-uv-lock-image
	@test -f pyproject.toml || { echo "error: pyproject.toml is missing" >&2; exit 1; }
	docker run --rm \
	  --read-only \
	  --user "$$(id -u):$$(id -g)" \
	  --cap-drop ALL \
	  --security-opt no-new-privileges \
	  --tmpfs /tmp:rw,noexec,nosuid,size=256m \
	  -e HOME=/tmp \
	  -e UV_CACHE_DIR=/tmp/uv-cache \
	  -v "$(REPO_ROOT)":/workspace \
	  -w /workspace \
	  --entrypoint /usr/local/bin/uv \
	  "$(UV_LOCK_IMAGE)" \
	  lock --no-build --no-python-downloads

# Baked-toolchain acceptance. Same sandbox-aware delegation as verify.
sbx-accept:
	@if [ -f /etc/opencode/sandbox ]; then \
	  $(MAKE) --no-print-directory sbx-accept-raw; \
	elif command -v "$(SBX)" >/dev/null 2>&1; then \
	  $(MAKE) --no-print-directory check-root check-hash || exit 1; \
	  if ! $(SBX) ls -q 2>/dev/null | grep -qx "$(SANDBOX_NAME)"; then \
	    echo "error: sandbox $(SANDBOX_NAME) does not exist or is stale — run 'make sbx'" >&2; \
	    exit 1; \
	  fi; \
	  $(SBX) exec "$(SANDBOX_NAME)" -- bash -lc 'cd "$(CURDIR)" && make --no-print-directory sbx-accept-raw'; \
	else \
	  echo "error: not inside the sandbox and '$(SBX)' is not on PATH" >&2; \
	  exit 1; \
	fi

sbx-accept-raw:
	@set -euo pipefail; \
	echo "== toolchain =="; \
	uv tool list; \
	ruff --version; \
	pyrefly --version; \
	yamllint --version; \
	check-jsonschema --version; \
	yamlfmt -version; \
	taplo --version; \
	jq --version; \
	yq --version; \
	actionlint -version; \
	hadolint --version; \
	shellcheck --version; \
	betterleaks version; \
	echo "== locked environment =="; \
	"$(VENV_PYTHON)" --version; \
	"$(VENV_PYTHON)" -c "import duckdb; assert duckdb.execute('SELECT 1').fetchone() == (1,)"; \
	"$(VENV_PYTHON)" -m pytest --version; \
	echo "== network =="; \
	for url in https://pypi.org/simple/ https://github.com https://registry.npmjs.org/; do \
	  code="$$(curl -sS -o /dev/null -w '%{http_code}' "$$url" || true)"; \
	  if [ "$$code" != "403" ]; then echo "network: $$url expected 403, got $$code" >&2; exit 1; fi; \
	done; \
	echo "sbx-accept: ok"

sbx-where:
	@echo "worktrees root: $(if $(WORKTREES_ROOT),$(WORKTREES_ROOT),<unresolved>)"
	@echo "sandbox name:   $(if $(SANDBOX_NAME),$(SANDBOX_NAME),<unresolved>)"
	@echo "sandbox hash:   $(if $(SANDBOX_HASH),$(SANDBOX_HASH),<unresolved — run make lock>)"
	@echo "kit stamp:      $(KIT_STAMP)"
	@echo "kit dir:        $(KIT_DIR)"

sbx-apply:
	@KIT_TARGET_DIR="$(KIT_SHORTCUT_DIR)" "$(APPLY_RULES)"

sbx-settings: sbx-apply
	@$(SBX) settings set kit.shortcuts.$(KIT_NAME) "$(KIT_SHORTCUT_DIR)"

sbx-check-version: check-root
	@command -v "$(SBX)" >/dev/null 2>&1 || { echo "error: '$(SBX)' not found on PATH" >&2; exit 1; }
	@v="$$($(SBX) version 2>/dev/null | sed -E -n 's/.*sbx version:?[[:space:]]+v?([0-9][0-9.]*).*/\1/p' | head -n1)"; \
	if [ -z "$$v" ]; then echo "error: cannot determine sbx version" >&2; exit 1; fi; \
	if ! awk -v have="$$v" -v need="$(SBX_MIN_VERSION)" 'BEGIN { \
	  split(have,h,"."); split(need,n,"."); \
	  h[1]+=0; h[2]+=0; h[3]+=0; n[1]+=0; n[2]+=0; n[3]+=0; \
	  exit !((h[1] > n[1]) || (h[1] == n[1] && (h[2] > n[2] || (h[2] == n[2] && h[3] >= n[3])))) \
	}'; then \
	  echo "error: sbx $$v is too old; $(SBX_MIN_VERSION)+ required for persistent volumes" >&2; \
	  exit 1; \
	fi

sbx-flush: check-root
	@if ! $(SBX) ls -q 2>/dev/null | grep -qx "$(SANDBOX_NAME)"; then \
	  echo "sandbox $(SANDBOX_NAME) does not exist; nothing to flush"; \
	  exit 0; \
	fi; \
	if [ "$(SKIP_FLUSH)" = "1" ]; then \
	  echo "warning: SKIP_FLUSH=1; not flushing $(SANDBOX_NAME); recent work may be lost" >&2; \
	  exit 0; \
	fi; \
	status=""; \
	if command -v jq >/dev/null 2>&1; then \
	  status="$$($(SBX) ls --format json 2>/dev/null | jq -r --arg name "$(SANDBOX_NAME)" '.[] | select(.name == $$name) | .status')" || status=""; \
	fi; \
	if [ -n "$$status" ] && [ "$$status" != "running" ]; then \
	  echo "sandbox $(SANDBOX_NAME) is $$status; skipping flush"; \
	  exit 0; \
	fi; \
	if [ ! -f "$(STATE_FLUSH_SCRIPT)" ]; then \
	  echo "error: flush script $(STATE_FLUSH_SCRIPT) is missing" >&2; \
	  exit 1; \
	fi; \
	if ! $(SBX) exec -u agent "$(SANDBOX_NAME)" -- bash "$(STATE_FLUSH_SCRIPT)"; then \
	  echo "error: could not flush $(SANDBOX_NAME); refusing to remove it" >&2; \
	  echo "       if the sandbox is wedged, re-run with SKIP_FLUSH=1 (may lose recent work)" >&2; \
	  exit 1; \
	fi

sbx-rm: sbx-check-version sbx-flush
	@if $(SBX) ls -q 2>/dev/null | grep -qx "$(SANDBOX_NAME)"; then \
	  $(SBX) rm $(SBX_RM_FLAGS) "$(SANDBOX_NAME)"; \
	else \
	  echo "sandbox $(SANDBOX_NAME) does not exist; nothing to remove"; \
	fi
	@if $(SBX) ls -q 2>/dev/null | grep -qx "$(SANDBOX_NAME)"; then \
	  echo "error: sandbox $(SANDBOX_NAME) still exists; aborting" >&2; \
	  exit 1; \
	fi
	@rm -f "$(KIT_STAMP)"

sbx-new: sbx-check-version check-hash sbx-settings sbx-rm
	@echo "building sandbox $(SANDBOX_NAME) from $(KIT_SHORTCUT_DIR)"
	@hash="$$( "$(IMAGE_HASH)" "$(REPO_ROOT)" )"; \
	[ -n "$$hash" ] || { echo "error: cannot compute the sandbox hash; uv.lock is missing — run 'make lock' first" >&2; exit 1; }; \
	mkdir -p "$$(dirname "$(KIT_STAMP)")"; \
	printf '%s\n' "$$hash" > "$(KIT_STAMP)"
	@cd "$(WORKTREES_ROOT)" && SBX_KIT_BUILDER=sandbox $(SBX) $(SBX_BUILD_CMD) --name "$(SANDBOX_NAME)" $(KIT_NAME) .

sbx: check-root check-hash
	@stamp="$(KIT_STAMP)"; \
	current="$(SANDBOX_HASH)"; \
	if [ -f "$$stamp" ] && [ "$$(cat "$$stamp")" = "$$current" ] && $(SBX) ls -q 2>/dev/null | grep -qx "$(SANDBOX_NAME)"; then \
	  echo "sandbox $(SANDBOX_NAME) is current; re-attaching"; \
	  cd "$(WORKTREES_ROOT)" && $(SBX) run --name "$(SANDBOX_NAME)" $(KIT_NAME) .; \
	else \
	  echo "sandbox $(SANDBOX_NAME) is missing or stale; rebuilding"; \
	  $(MAKE) --no-print-directory sbx-new; \
	fi

sbx-check-policy: check-root
	@if ! $(SBX) ls -q 2>/dev/null | grep -qx "$(SANDBOX_NAME)"; then \
	  echo "error: sandbox $(SANDBOX_NAME) is not running; run 'make sbx' first" >&2; \
	  exit 1; \
	fi
	@"$(CHECK_POLICY)" "$(SANDBOX_NAME)"

# Ensure the sandbox exists and matches the image inputs without opening the
# agent session. Mirrors `sbx`, but a rebuild runs sbx-new with `create`, which
# provisions without attaching and lets the sandbox idle-stop. Status output
# goes to stderr so a piped `sbx-exec` keeps stdout clean. The rebuild's stdin
# is isolated from the caller's (TTY when interactive, /dev/null otherwise), so
# piped input is never consumed by sbx rm's confirmation prompt. Never forces
# sbx-rm: a rebuild with an attached session, or without a terminal to confirm
# the prompt, fails closed with a hint.
sbx-ensure: check-root check-hash sbx-check-version
	@[ -d "$(KIT_DIR)" ] || { echo "error: kit dir $(KIT_DIR) is missing" >&2; exit 1; }; \
	hash="$$( "$(IMAGE_HASH)" "$(REPO_ROOT)" )"; \
	[ -n "$$hash" ] || { echo "error: cannot compute the sandbox hash; uv.lock is missing — run 'make lock' first" >&2; exit 1; }; \
	if $(SBX) ls -q 2>/dev/null | grep -qx "$(SANDBOX_NAME)" \
	   && [ -f "$(KIT_STAMP)" ] && [ "$$(cat "$(KIT_STAMP)")" = "$$hash" ]; then \
	  exit 0; \
	fi; \
	echo "kit sources changed or sandbox missing; rebuilding $(SANDBOX_NAME) without the agent" >&2; \
	if [ -t 0 ]; then exec 3<&0; else exec 3</dev/null; fi; \
	if ! $(MAKE) --no-print-directory sbx-new SBX_BUILD_CMD=create >&2 <&3 3<&-; then \
	  echo "hint: rebuild failed. Quit any attached agent session and run" >&2; \
	  echo "      from an interactive terminal, or run make sbx-new yourself." >&2; \
	  exit 1; \
	fi

# Manual commands run as the image's `agent` user, explicitly (`-u agent`,
# matching sbx-flush), so caches, $HOME, and new files never end up root-owned.
# `-i` keeps stdin open (pipes, here-docs); `-t` is added only on a real TTY.
# GNU make reports a failed recipe as exit 2; the in-sandbox status is printed.
sbx-shell: sbx-ensure
	@tty=""; if [ -t 0 ] && [ -t 1 ]; then tty="-t"; fi; \
	exec $(SBX) exec -i $$tty -u agent -w "$(WORKTREES_ROOT)" "$(SANDBOX_NAME)" -- bash -l

sbx-exec-check:
	@test -n "$$SBX_CMD" || { \
	  echo 'error: CMD is required, e.g. make sbx-exec CMD="pwd"' >&2; exit 2; \
	}

sbx-exec: sbx-exec-check sbx-ensure
	@tty=""; if [ -t 0 ] && [ -t 1 ]; then tty="-t"; fi; \
	status=0; \
	$(SBX) exec -i $$tty -u agent -w "$(WORKTREES_ROOT)" "$(SANDBOX_NAME)" -- \
	  bash -c "$$SBX_CMD" || status=$$?; \
	if [ $$status -ne 0 ]; then echo "sbx-exec: command exited $$status" >&2; fi; \
	exit $$status

sbx-ls:
	@$(SBX) ls

sbx-version: check-root
	@$(SBX) exec "$(SANDBOX_NAME)" -- $(KIT_NAME) --version
