# Build context MUST be the repo root so packages/v6core can be installed into the
# image (AGENTS.md §2):
#   docker build -f algorithms/logistic_regression/Dockerfile -t logistic_regression:dev .
FROM mdw-v6-base:latest

WORKDIR /app
COPY packages/v6core /app/v6core
COPY algorithms/logistic_regression /app/logistic_regression

# --no-deps: every dependency is already pinned in the base image; this only
# installs the two local packages themselves.
RUN pip install --no-cache-dir --no-deps /app/v6core /app/logistic_regression

ENV PKG_NAME=logistic_regression
CMD ["python", "-c", "from vantage6.algorithm.tools.wrap import wrap_algorithm; wrap_algorithm()"]
