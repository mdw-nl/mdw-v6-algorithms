.PHONY: setup lint test data build push-local push-dev net-up net-down net-reset net-status smoke affected affected-json studies-json release-plan release

IMAGE ?=
SCENARIO ?= healthy
BASE ?= main
IMAGES ?=

setup:
	uv sync

lint:
	uv run ruff format --check .
	uv run ruff check .
	uv run ty check .

# make test [IMAGE=<name>]  -- IMAGE scopes to algorithms/<name>'s own tests;
# omit it to run the whole suite (v6core + every algorithm + the runner).
test:
	@if [ -n "$(IMAGE)" ]; then \
		uv run pytest algorithms/$(IMAGE)/tests -q; \
	else \
		uv run pytest -q; \
	fi

data:
	uv run python datavalgen/generate_profiles.py

# make build IMAGE=<name>  -- builds the shared base image first (cheap/cached
# after the first run), then the algorithm image from the repo root so
# packages/v6core is in the build context (AGENTS.md §2).
build:
	@test -n "$(IMAGE)" || (echo "Usage: make build IMAGE=<name>" >&2; exit 1)
	docker build -f docker/base.Dockerfile -t mdw-v6-base:latest .
	docker build -f algorithms/$(IMAGE)/Dockerfile -t $(IMAGE):dev .

push-local: build
	bash dev-network/scripts/push_image.sh $(IMAGE) dev

# make push-dev IMAGE=<name> REPO=<org>/<repo> TAG=<tag>  -- build, then push to
# this repo's GHCR "dev" path (ghcr.io/<org>/<repo>/dev/<name>:<tag>), for testing
# unreleased versions on a real network. Never used in a published study
# (AGENTS.md §11.1). dev-images.yml calls this on every push to main with
# REPO=${{ github.repository }} and TAG=sha-<short-sha>; nothing else should push
# here.
push-dev: build
	@test -n "$(REPO)" || (echo "Usage: make push-dev IMAGE=<name> REPO=<org>/<repo> TAG=<tag>" >&2; exit 1)
	@test -n "$(TAG)" || (echo "Usage: make push-dev IMAGE=<name> REPO=<org>/<repo> TAG=<tag>" >&2; exit 1)
	docker tag $(IMAGE):dev ghcr.io/$(REPO)/dev/$(IMAGE):$(TAG)
	docker push ghcr.io/$(REPO)/dev/$(IMAGE):$(TAG)

net-up:
	SCENARIO=$(SCENARIO) bash dev-network/scripts/up.sh

net-down:
	bash dev-network/scripts/down.sh

net-reset:
	SCENARIO=$(SCENARIO) bash dev-network/scripts/reset.sh

net-status:
	bash dev-network/scripts/status.sh

# make smoke IMAGE=<name> [STUDY=<path>]  -- push the locally built image, then run
# either every study under examples/studies/ whose `algorithm` matches IMAGE
# (default -- a developer's `make smoke IMAGE=<name>`), or just STUDY if given (one
# example study path -- what the CI matrix, split per study rather than per
# algorithm, uses). Fails if any run isn't at least `partial` (AGENTS.md §6).
smoke: push-local
	@test -n "$(IMAGE)" || (echo "Usage: make smoke IMAGE=<name> [STUDY=<path>]" >&2; exit 1)
	uv run python dev-network/scripts/smoke.py $(IMAGE) $(STUDY)

# make affected [BASE=<ref>]  -- images touched since BASE, or affected indirectly
# by a change to packages/v6core, docker/, versions.toml or datavalgen/schemas/
# (AGENTS.md §11.1). Used by CI.
affected:
	@changed=$$(git diff --name-only $(BASE)...HEAD); \
	if echo "$$changed" | grep -qE '^(packages/v6core/|docker/|versions\.toml|datavalgen/schemas/)'; then \
		ls algorithms | grep -v '^README'; \
	else \
		echo "$$changed" | grep -oE '^algorithms/[^/]+' | sed 's#algorithms/##' | sort -u; \
	fi

# make affected-json [BASE=<ref>]  -- `make affected`, reshaped as a JSON array for
# a GitHub Actions `strategy.matrix`. Single source of truth for both
# smoke-plan/smoke-affected and dev-images-plan/dev-images-publish in ci.yml and
# dev-images.yml -- add a new matrix-driven consumer here, not a duplicate jq
# pipeline in another workflow file.
affected-json:
	@$(MAKE) --no-print-directory affected BASE="$(BASE)" | jq -R -s -c 'split("\n") | map(select(length > 0))'

# make studies-json IMAGES='["a","b"]'  -- expand an images JSON array into one
# {"image":...,"study":...} entry per matching example study, for a matrix that
# parallelizes smoke testing per study rather than per algorithm -- an algorithm
# with more than one example study (e.g. logistic_regression's IRLS and ADMM) no
# longer serializes them inside one job. Single source of truth for both
# ci.yml's and release.yml's smoke matrix. Stdlib-only (plain python3, no uv run
# needed) -- see dev-network/scripts/studies_matrix.py.
studies-json:
	@python3 dev-network/scripts/studies_matrix.py '$(IMAGES)'

# make release-plan  -- JSON list of algorithms whose own pyproject.toml version
# isn't already the one recorded in runner/v6run/images.lock. Cheap (no docker, no
# uv sync -- release/build_images_lock.py is stdlib-only), used by release.yml to
# build the smoke-test matrix before anything expensive runs. Not the same concept
# as `make affected` (a git-diff since some BASE): this compares against the last
# *release*, regardless of how the version bump landed.
release-plan:
	@python3 release/build_images_lock.py plan --previous-lock runner/v6run/images.lock

# make release REPO=<org>/<repo> TAG=v<semver>  -- builds and pushes every image
# whose version isn't already in runner/v6run/images.lock (refusing to overwrite an
# existing, immutable release tag), carries every other image's entry forward
# unchanged, and rewrites images.lock to cover all six. Called by release.yml only
# -- developers never push release images from their machines (AGENTS.md §11.1).
release:
	@test -n "$(REPO)" || (echo "Usage: make release REPO=<org>/<repo> TAG=v<semver>" >&2; exit 1)
	@test -n "$(TAG)" || (echo "Usage: make release REPO=<org>/<repo> TAG=v<semver>" >&2; exit 1)
	docker build -f docker/base.Dockerfile -t mdw-v6-base:latest .
	python3 release/build_images_lock.py build \
		--repository ghcr.io/$(REPO) \
		--repo-tag $(TAG) \
		--previous-lock runner/v6run/images.lock \
		--output runner/v6run/images.lock
