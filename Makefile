.PHONY: install dev-api dev-web \
        test test-api test-agent test-web test-deploy test-shared \
        test-integration test-integration-api test-integration-agent \
        test-cross-component test-e2e \
        polaris-dev polaris-dev-down \
        localstack-dev localstack-dev-down \
        idp-dev idp-dev-down \
        lint format docs-index docs-serve docs-build docs-lint docs-check \
        eval-synth eval-judged eval-compare \
        migrate migrate-new migrate-down \
        compose-up compose-down \
        runtimes-lock build-agent test-agent-runtime test-runtime-compat \
        clean

# ── Dependencies ──────────────────────────────────────────────────────────────
install:
	uv sync --all-packages
	cd web && npm install

# ── Development ───────────────────────────────────────────────────────────────
# ASSISTANT_DOCS_DIR: the setting defaults to the image path, so a checkout must
# point it at docs/ or the assistant runs without documentation.
dev-api:
	ASSISTANT_DOCS_DIR=docs uv run --package duckhaven-api uvicorn api.main:app --reload --port 8000

dev-web:
	cd web && npm run dev

# ── Tests ─────────────────────────────────────────────────────────────────────
test: test-api test-agent test-web test-deploy test-shared

test-api:
	uv run --package duckhaven-api pytest api/tests/unit/ -n auto \
		--cov=api \
		--cov-config=pyproject.toml \
		--cov-report=term-missing \
		--cov-report=html:htmlcov/api \
		--cov-fail-under=80

test-agent:
	uv run --package duckhaven-agent pytest agent/tests/unit/ -v \
		--cov=agent \
		--cov-config=pyproject.toml \
		--cov-report=term-missing \
		--cov-report=html:htmlcov/agent \
		--cov-fail-under=75

test-web:
	cd web && npm run test

test-deploy:
	uv run --package duckhaven-api pytest tests/deploy/ -v

test-shared:
	uv run --package duckhaven-api pytest shared/tests/unit/ -v

# ── Integration tests (opt-in; require Polaris + Postgres) ────────────────────
# Exit code 5 ("no tests ran") is tolerated so the targets are safe to run
# before the first integration test lands on a branch.
test-integration: test-integration-api test-integration-agent test-cross-component

test-integration-api:
	@uv run --package duckhaven-api pytest api/tests/integration/ -v -m integration; \
	  rc=$$?; if [ $$rc -ne 0 ] && [ $$rc -ne 5 ]; then exit $$rc; fi

test-integration-agent:
	@uv run --package duckhaven-agent pytest agent/tests/integration/ -v -m integration; \
	  rc=$$?; if [ $$rc -ne 0 ] && [ $$rc -ne 5 ]; then exit $$rc; fi

# Cross-component (Layer 2): boots the real API + agent over the live control
# channel. Needs Postgres + Polaris + the object store (DATABASE_URL, POLARIS_BASE_URL,
# POLARIS_S3_*); skips cleanly when unset.
test-cross-component:
	@uv run pytest tests/cross_component/ -v -m cross_component; \
	  rc=$$?; if [ $$rc -ne 0 ] && [ $$rc -ne 5 ]; then exit $$rc; fi

# End-to-end (Layer 3): Playwright against the full compose stack. Bring it up
# first (`make compose-up`) and export DH_SETUP_TOKEN for a fresh stack (the api
# image has no shell, so copy the token out rather than `exec ... cat` it):
#   docker compose -f deploy/docker-compose.yml cp api:/var/duckhaven/setup_token ./setup_token
#   export DH_SETUP_TOKEN="$$(cat ./setup_token)"
test-e2e:
	cd tests/e2e && npm ci && npx playwright install --with-deps chromium && npx playwright test

# ── Local Polaris (for integration tests) ─────────────────────────────────────
# Spins up the bundled object store + Apache Polaris-on-S3 (in-memory
# persistence). Object storage is the only storage DuckHaven uses: Polaris vends
# scoped credentials so the agent's DuckDB can read AND write Iceberg tables.
# Override the bucket or image tag if needed. QUARKUS_OTEL_SDK_DISABLED stays
# true here (unlike the compose stacks): this dev flow runs no OTel collector,
# so exporting would only spam connection errors.
POLARIS_IMAGE_TAG ?= 1.7.0
POLARIS_S3_BUCKET ?= warehouse
# Keep in step with OBJECT_STORE_IMAGE_TAG in deploy/docker-compose.yml.
OBJECT_STORE_IMAGE_TAG ?= 1.0.0-rc.6

polaris-dev:
	docker network create dh-polaris-net >/dev/null 2>&1 || true
	docker rm -f dh-polaris-dev dh-objectstore-dev >/dev/null 2>&1 || true
	docker run -d --name dh-objectstore-dev --network dh-polaris-net -p 9000:9000 \
		-e RUSTFS_ACCESS_KEY=duckhaven -e RUSTFS_SECRET_KEY=duckhaven \
		-e RUSTFS_VOLUMES=/data -e RUSTFS_ADDRESS=":9000" -e RUSTFS_REGION=us-east-1 \
		rustfs/rustfs:$(OBJECT_STORE_IMAGE_TAG)
	@echo "Waiting for the object store..."
	@for i in $$(seq 1 30); do \
		curl -sf http://localhost:9000/health/ready >/dev/null 2>&1 && break; sleep 1; \
	done
	docker run --rm --network dh-polaris-net \
		-e AWS_ACCESS_KEY_ID=duckhaven -e AWS_SECRET_ACCESS_KEY=duckhaven -e AWS_REGION=us-east-1 \
		amazon/aws-cli:2.34.48 --endpoint-url http://dh-objectstore-dev:9000 s3 mb s3://$(POLARIS_S3_BUCKET) || true
	docker run -d --name dh-polaris-dev --network dh-polaris-net \
		-p 8181:8181 -p 8182:8182 \
		-e POLARIS_BOOTSTRAP_CREDENTIALS=POLARIS,root,s3cr3t \
		-e POLARIS_REALM_CONTEXT_REALMS=POLARIS \
		-e AWS_REGION=us-east-1 -e AWS_ACCESS_KEY_ID=duckhaven -e AWS_SECRET_ACCESS_KEY=duckhaven \
		-e QUARKUS_OTEL_SDK_DISABLED=true \
		-e 'polaris.features."SUPPORTED_CATALOG_STORAGE_TYPES"=["S3"]' \
		-e 'polaris.features."ALLOW_INSECURE_STORAGE_TYPES"=true' \
		-e polaris.readiness.ignore-severe-issues=true \
		apache/polaris:$(POLARIS_IMAGE_TAG)
	@echo "Waiting for Polaris to become healthy..."
	@for i in $$(seq 1 30); do \
		if curl -sf http://localhost:8182/q/health >/dev/null 2>&1; then echo "Polaris is up."; break; fi; \
		sleep 2; \
	done
	@echo ""
	@echo "Polaris (S3) ready on :8181. Run integration tests with:"
	@echo "  POLARIS_BASE_URL=http://localhost:8181 POLARIS_CLIENT_ID=root POLARIS_CLIENT_SECRET=s3cr3t \\"
	@echo "  POLARIS_S3_BUCKET=s3://$(POLARIS_S3_BUCKET) POLARIS_S3_ENDPOINT=http://localhost:9000 \\"
	@echo "  POLARIS_S3_ENDPOINT_INTERNAL=http://dh-objectstore-dev:9000 make test-integration"

polaris-dev-down:
	docker rm -f dh-polaris-dev dh-objectstore-dev >/dev/null 2>&1 || true

# ── LocalStack (S3 + STS) for the external assume-role health/vending tests ───
# The bundled store has no STS, so the external `s3` path (Polaris assumes an
# IAM role to vend creds) can only be exercised against LocalStack or real AWS.
# This brings up LocalStack and seeds a role + bucket; point `make polaris-dev` at it by
# setting POLARIS_S3_ENDPOINT(_INTERNAL) to the LocalStack URL, then run the
# tests with the printed DH_TEST_S3_* env. See docs/data/configure-storage.md.
# Azure ADLS has no offline emulator for Entra credential vending (Azurite
# emulates Blob/SAS but not Entra), so the ADLS assume-identity path is
# validated against a real Azure account — the agent/api tests skip without it.
LOCALSTACK_BUCKET ?= dh-external-test
LOCALSTACK_ROLE ?= dh-polaris-role
# Pin a community image: localstack/localstack:latest now refuses to start
# without a (paid) license token. 3.8.x runs S3/STS/IAM free, no token.
LOCALSTACK_IMAGE_TAG ?= 3.8.1

localstack-dev:
	docker rm -f dh-localstack-dev >/dev/null 2>&1 || true
	docker run -d --name dh-localstack-dev -p 4566:4566 \
		-e SERVICES=s3,sts,iam localstack/localstack:$(LOCALSTACK_IMAGE_TAG)
	@echo "Waiting for LocalStack..."
	@for i in $$(seq 1 30); do \
		curl -sf http://localhost:4566/_localstack/health >/dev/null 2>&1 && break; sleep 1; \
	done
	docker run --rm --network host -e AWS_ACCESS_KEY_ID=test \
		-e AWS_SECRET_ACCESS_KEY=test -e AWS_REGION=us-east-1 \
		amazon/aws-cli:2.34.48 --endpoint-url http://localhost:4566 \
		s3 mb s3://$(LOCALSTACK_BUCKET) || true
	docker run --rm --network host -e AWS_ACCESS_KEY_ID=test \
		-e AWS_SECRET_ACCESS_KEY=test -e AWS_REGION=us-east-1 \
		amazon/aws-cli:2.34.48 --endpoint-url http://localhost:4566 iam create-role \
		--role-name $(LOCALSTACK_ROLE) \
		--assume-role-policy-document '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"AWS":"*"},"Action":"sts:AssumeRole"}]}' || true
	@echo ""
	@echo "LocalStack S3+STS ready. Run the external assume-role tests with:"
	@echo "  DH_TEST_S3_ROLE_ARN=arn:aws:iam::000000000000:role/$(LOCALSTACK_ROLE) \\"
	@echo "  DH_TEST_S3_ROOT_URI=s3://$(LOCALSTACK_BUCKET)/duckhaven \\"
	@echo "  DH_TEST_S3_ENDPOINT=http://localhost:4566 make test-integration"

localstack-dev-down:
	docker rm -f dh-localstack-dev >/dev/null 2>&1 || true
	docker network rm dh-polaris-net >/dev/null 2>&1 || true

# ── Local IdP + LDAP (for SSO/LDAP integration tests) ─────────────────────────
# Brings up Keycloak (realm imported from deploy/keycloak) and OpenLDAP (seeded
# from deploy/openldap/bootstrap, with the memberof overlay). Both are env-gated
# in the test suite, so integration tests skip cleanly when these aren't up.
KEYCLOAK_IMAGE_TAG ?= 26.0
OPENLDAP_IMAGE_TAG ?= 1.5.0

idp-dev:
	docker rm -f dh-keycloak-dev dh-openldap-dev >/dev/null 2>&1 || true
	docker run -d --name dh-keycloak-dev -p 8080:8080 \
		-e KEYCLOAK_ADMIN=admin -e KEYCLOAK_ADMIN_PASSWORD=admin \
		-v $(PWD)/deploy/keycloak/duckhaven-realm.json:/opt/keycloak/data/import/duckhaven-realm.json:ro \
		quay.io/keycloak/keycloak:$(KEYCLOAK_IMAGE_TAG) start-dev --import-realm
	docker run -d --name dh-openldap-dev -p 389:389 \
		-e LDAP_ORGANISATION="DuckHaven" -e LDAP_DOMAIN="duckhaven.test" \
		-e LDAP_ADMIN_PASSWORD="admin" \
		-v $(PWD)/deploy/openldap/bootstrap:/container/service/slapd/assets/config/bootstrap/ldif/custom:ro \
		osixia/openldap:$(OPENLDAP_IMAGE_TAG) --copy-service
	@echo "Waiting for Keycloak..."
	@for i in $$(seq 1 60); do \
		curl -sf http://localhost:8080/realms/duckhaven/.well-known/openid-configuration >/dev/null 2>&1 \
			&& { echo "Keycloak is up."; break; }; sleep 2; \
	done
	@echo ""
	@echo "Keycloak + OpenLDAP ready. Run SSO/LDAP integration tests with:"
	@echo "  OIDC_SERVER_METADATA_URL=http://localhost:8080/realms/duckhaven/.well-known/openid-configuration \\"
	@echo "  OIDC_CLIENT_ID=duckhaven-api OIDC_CLIENT_SECRET=duckhaven-secret \\"
	@echo "  LDAP_SERVER_URI=ldap://localhost:389 \\"
	@echo "  LDAP_BIND_DN='cn=admin,dc=duckhaven,dc=test' LDAP_BIND_PASSWORD=admin \\"
	@echo "  LDAP_USER_SEARCH_BASE='ou=people,dc=duckhaven,dc=test' \\"
	@echo "  make test-integration-api"

idp-dev-down:
	docker rm -f dh-keycloak-dev dh-openldap-dev >/dev/null 2>&1 || true

# ── Lint / Format ─────────────────────────────────────────────────────────────
lint:
	uv run ruff check api/src agent/src shared/src
	cd web && npm run lint

format:
	uv run ruff format api/src agent/src shared/src
	cd web && npm run format

# ── Assistant documentation index ─────────────────────────────────────────────
# Regenerates docs_index.yaml (what the assistant sees) and docs/llms.txt from
# docs/ and zensical.toml; each summary is the page's lead sentence. Run after
# adding, removing or renaming a docs page; pre-commit and CI check for drift.
docs-index:
	uv run --package duckhaven-api python -m api.services.assistant.knowledge.generate

# ── Documentation site ────────────────────────────────────────────────────────
# The Zensical toolchain is pinned in requirements-docs.txt. Vale is a single
# binary (https://vale.sh/docs/install); CI pins its version in ci.yml.
DOCS_RUN = uv run --no-project --with-requirements requirements-docs.txt

docs-serve:
	$(DOCS_RUN) zensical serve

# The llmstxt plugin writes the Markdown copy of each page, and its own
# site/llms.txt; ours, generated from the nav by `make docs-index`, replaces it.
# Then every page llms.txt links must have a Markdown copy in the build.
docs-build:
	$(DOCS_RUN) zensical build --strict
	cp docs/llms.txt site/llms.txt
	@missing=$$(grep -oE '\]\(https://tamasmrtn\.github\.io/duckhaven/[^)]*/index\.md\)' site/llms.txt \
	  | sed -E 's#^\]\(https://tamasmrtn\.github\.io/duckhaven/(.*)\)$$#site/\1#' \
	  | while read -r f; do [ -f "$$f" ] || echo "$$f"; done); \
	  [ -z "$$missing" ] || { echo "llms.txt links pages with no Markdown copy:"; echo "$$missing"; exit 1; }

docs-lint:
	@command -v vale >/dev/null || { echo "vale is not on PATH; install it from https://vale.sh/docs/install"; exit 1; }
	vale docs/
	pre-commit run markdownlint --all-files

docs-check: docs-lint docs-build
	uv run --package duckhaven-api pytest api/tests/unit/test_docs_structure.py -q

# ── Assistant evals ───────────────────────────────────────────────────────────
# Tier 1 (deterministic, free) runs inside `make test-api`; the retrieval half
# needs Postgres and runs inside `make test-integration-api`. Neither needs a
# provider key. Only synthesis costs money, and it is a deliberate act: it drafts
# candidate cases for a human to promote, never the golden set itself.
eval-synth:
	@set -a; [ -f .env ] && . ./.env; set +a; [ -n "$$ASSISTANT_EVAL_API_KEY" ] || { echo "ASSISTANT_EVAL_API_KEY not set; synthesis calls a model"; exit 1; }
	set -a; [ -f .env ] && . ./.env; set +a; \
	  ASSISTANT_API_KEY=$$ASSISTANT_EVAL_API_KEY PYTHONPATH=api \
	  uv run --package duckhaven-api python -m tests.evals.synth $(ARGS)

# Tier 2, absolute: faithfulness, answer relevancy and pass^k against
# thresholds. This is the regression and reporting mode. Each case is sampled
# twice and the run gates on pass^2 >= 0.9; ~$23 per run at 103 cases on a
# hosted provider. See docs/developer/testing.md before enabling it on a
# schedule.
#
# ASSISTANT_EVAL_API_KEY is the gate and the key. It reaches an OpenAI-compatible
# endpoint (Ollama, vLLM) as ASSISTANT_API_KEY; a hosted provider reads its own
# standard variable, which your shell already exports.
eval-judged:
	@set -a; [ -f .env ] && . ./.env; set +a; [ -n "$$ASSISTANT_EVAL_API_KEY" ] || { echo "ASSISTANT_EVAL_API_KEY not set; tier 2 calls a model"; exit 1; }
	set -a; [ -f .env ] && . ./.env; set +a; \
	  ASSISTANT_EVAL_ARM=$(or $(ARM),with-docs) \
	  ASSISTANT_API_KEY=$$ASSISTANT_EVAL_API_KEY \
	  uv run --package duckhaven-api pytest api/tests/evals/test_tier2_judged.py -v -s

# Tier 2, pairwise: which of two arms is better, judged in both orders. This is
# the mode that answers "did my change help?". ~$6.40 per run.
eval-compare:
	@set -a; [ -f .env ] && . ./.env; set +a; [ -n "$$ASSISTANT_EVAL_API_KEY" ] || { echo "ASSISTANT_EVAL_API_KEY not set; tier 2 calls a model"; exit 1; }
	set -a; [ -f .env ] && . ./.env; set +a; \
	  ASSISTANT_API_KEY=$$ASSISTANT_EVAL_API_KEY PYTHONPATH=api \
	  uv run --package duckhaven-api python -m tests.evals.compare \
	    --a=$(or $(ARM_A),with-docs) --b=$(or $(ARM_B),baseline)

# ── Database migrations ───────────────────────────────────────────────────────
migrate:
	uv run --package duckhaven-api alembic -c api/alembic.ini upgrade head

migrate-new:
	uv run --package duckhaven-api alembic -c api/alembic.ini revision --autogenerate -m "$(name)"

migrate-down:
	uv run --package duckhaven-api alembic -c api/alembic.ini downgrade -1

# ── Docker / deployment ───────────────────────────────────────────────────────
# The compose stack auto-applies migrations and runs the browser-driven
# first-admin flow on first boot — `compose-up` is the whole install.
#
# Run from `deploy/` rather than pointing `-f` at the file from here. Compose
# only looks for `docker-compose.override.yml` when it is discovering files on
# its own, and naming one with `-f` turns that off — so the override was being
# ignored, silently, by every target below. That is how a stack comes up without
# the settings its own override file turns on (SQL sessions, say, which the dbt
# adapter needs) and reports them as simply unavailable.
#
# The project name is derived from the directory either way, so this keeps
# addressing the same `deploy-*` containers as before.
compose-up:
	cd deploy && docker compose up -d

compose-down:
	cd deploy && docker compose down

# ── Agent runtimes ────────────────────────────────────────────────────────────
# A runtime is one agent image per DuckDB line (duckhaven_shared.runtimes). The
# default runtime's DuckDB comes from uv.lock; every other runtime pins its own in
# agent/runtimes/<id>.in, compiled here to a hash-locked <id>.txt the image build
# installs. CI fails if a .txt is stale, so rerun this after editing an .in file.
runtimes-lock:
	@for f in agent/runtimes/*.in; do \
		[ -e "$$f" ] || continue; \
		uv pip compile --universal --generate-hashes --no-header --quiet "$$f" -o "$${f%.in}.txt"; \
	done

# Run the agent's unit tests on another runtime's DuckDB, in its own virtualenv
# (`.venv-duckdb<id>`) so the main one stays on the default runtime:
# `make test-agent-runtime RUNTIME=1.5`. AGENT_TESTS/PYTEST_ARGS select other
# suites, e.g. AGENT_TESTS=agent/tests/integration PYTEST_ARGS="-m integration".
AGENT_TESTS ?= agent/tests/unit
PYTEST_ARGS ?=
test-agent-runtime:
	UV_PROJECT_ENVIRONMENT=.venv-duckdb$(RUNTIME) uv sync --frozen --all-packages --quiet --python 3.14
	uv pip install --quiet --python .venv-duckdb$(RUNTIME)/bin/python --require-hashes --no-deps \
		-r agent/runtimes/$(RUNTIME).txt
	.venv-duckdb$(RUNTIME)/bin/python -m pytest $(AGENT_TESTS) $(PYTEST_ARGS)

# Cross-runtime compatibility: data written on one runtime read on another, for
# every non-default runtime against the default. Needs Postgres + Polaris + the
# object store (as the integration tests do) and DUCKLAKE_DATABASE_URL.
test-runtime-compat:
	@for runtime in $$(python3 scripts/runtime_matrix.py --others); do \
		$(MAKE) --no-print-directory test-agent-runtime RUNTIME=$$runtime AGENT_TESTS=--version >/dev/null; \
	done
	uv run pytest tests/runtime_compat/ -v -m runtime_compat

# Build one runtime's agent image locally: `make build-agent RUNTIME=1.5`. Tagged
# the way the API resolves images (`<tag>-duckdb<id>`), so elastic compute uses
# this build instead of pulling the published one; the default runtime also gets
# the unsuffixed tag the bundled compose agent has always used.
AGENT_REPO ?= ghcr.io/tamasmrtn/duckhaven-agent
AGENT_TAG ?= latest
# Deferred (`=`), so only targets that use it pay for the lookup.
DEFAULT_RUNTIME_ID = $(shell uv run --no-sync python -c "from duckhaven_shared.runtimes import DEFAULT_RUNTIME_ID; print(DEFAULT_RUNTIME_ID)")
RUNTIME ?= $(DEFAULT_RUNTIME_ID)
build-agent:
	docker build -f agent/Dockerfile --build-arg DUCKHAVEN_RUNTIME=$(RUNTIME) \
		-t $(AGENT_REPO):$(AGENT_TAG)-duckdb$(RUNTIME) \
		$(if $(filter $(RUNTIME),$(DEFAULT_RUNTIME_ID)),-t $(AGENT_REPO):$(AGENT_TAG)) .

# ── Cleanup ───────────────────────────────────────────────────────────────────
clean:
	find . -type d -name __pycache__ -exec rm -rf {} +
	find . -type d -name .pytest_cache -exec rm -rf {} +
	find . -type d -name .ruff_cache -exec rm -rf {} +
	rm -rf htmlcov/ .coverage .coverage.*
	rm -rf web/dist web/node_modules
