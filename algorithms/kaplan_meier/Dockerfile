# Build context MUST be the repo root so packages/v6core can be installed into the
# image (AGENTS.md §2):
#   docker build -f algorithms/kaplan_meier/Dockerfile -t kaplan_meier:dev .
FROM mdw-v6-base:latest

WORKDIR /app
COPY packages/v6core /app/v6core
COPY algorithms/kaplan_meier /app/kaplan_meier

# --no-deps: every dependency is already pinned in the base image; this only
# installs the two local packages themselves.
RUN pip install --no-cache-dir --no-deps /app/v6core /app/kaplan_meier

ENV PKG_NAME=kaplan_meier
CMD ["python", "-c", "from vantage6.algorithm.tools.wrap import wrap_algorithm; wrap_algorithm()"]
