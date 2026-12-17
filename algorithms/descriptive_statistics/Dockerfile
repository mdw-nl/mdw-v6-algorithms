# Build context MUST be the repo root so packages/v6core can be installed into the
# image (AGENTS.md §2):
#   docker build -f algorithms/descriptive_statistics/Dockerfile -t descriptive_statistics:dev .
FROM mdw-v6-base:latest

# Only meaningful set at release time (release/build_images_lock.py) -- a dev build
# (`make build`, `make push-dev`) leaves these at "unknown" rather than threading
# real values through for a disposable, never-published image (AGENTS.md §11.1's
# "New gotchas": labels were deliberately deferred to release.yml, not dev-images.yml).
ARG SOURCE_COMMIT=unknown
ARG IMAGE_VERSION=unknown
ARG V6CORE_VERSION=unknown
ARG VANTAGE6_VERSION=unknown
LABEL org.opencontainers.image.source="https://github.com/mdw-nl/mdw-v6-algorithms" \
      org.opencontainers.image.revision=$SOURCE_COMMIT \
      org.opencontainers.image.version=$IMAGE_VERSION \
      nl.medicaldataworks.v6core.version=$V6CORE_VERSION \
      nl.medicaldataworks.vantage6.version=$VANTAGE6_VERSION

WORKDIR /app
COPY packages/v6core /app/v6core
COPY algorithms/descriptive_statistics /app/descriptive_statistics

# --no-deps: every dependency is already pinned in the base image; this only
# installs the two local packages themselves.
RUN pip install --no-cache-dir --no-deps /app/v6core /app/descriptive_statistics

ENV PKG_NAME=descriptive_statistics
CMD ["python", "-c", "from vantage6.algorithm.tools.wrap import wrap_algorithm; wrap_algorithm()"]
