# Build context MUST be the repo root so packages/v6core can be installed into the
# image (AGENTS.md §2):
#   docker build -f algorithms/poisson_regression/Dockerfile -t poisson_regression:dev .
FROM mdw-v6-base:latest

WORKDIR /app
COPY packages/v6core /app/v6core
COPY algorithms/poisson_regression /app/poisson_regression

# --no-deps: every dependency is already pinned in the base image; this only
# installs the two local packages themselves.
RUN pip install --no-cache-dir --no-deps /app/v6core /app/poisson_regression

ENV PKG_NAME=poisson_regression
CMD ["python", "-c", "from vantage6.algorithm.tools.wrap import wrap_algorithm; wrap_algorithm()"]
