FROM node:22-bookworm-slim AS cli
RUN npm install --global --no-audit --no-fund --ignore-scripts @openai/codex@0.178.0 \
    && find /usr/local/lib/node_modules/@openai -type f -name codex -exec cp {} /codex \; \
    && /codex --version

FROM python:3.15.2-slim-bookworm AS build
WORKDIR /app
RUN pip install --no-cache-dir uv==0.13.13
COPY uv.lock pyproject.toml ./
RUN uv sync --locked --no-dev --no-install-project
COPY src/ src/
RUN uv sync --locked --no-dev --no-editable

FROM python:3.15.2-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends git ripgrep ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=cli /codex /usr/local/bin/codex
COPY --from=build /app/.venv /app/.venv
ARG HARNESS_UID=1000
ARG HARNESS_GID=1000
RUN groupadd --gid "$HARNESS_GID" harness && useradd --uid "$HARNESS_UID" --gid harness --create-home harness \
    && install -d -o harness -g harness -m 0700 /state /codex-home /repo \
    && for cmd in status retry; do \
      printf '#!/bin/sh\nexec template-harness %s "$@"\n' "$cmd" > "/usr/local/bin/$cmd"; \
      chmod +x "/usr/local/bin/$cmd"; done
ENV PATH="/app/.venv/bin:$PATH" CODEX_HOME=/codex-home HARNESS_STATE=/state HARNESS_ROOT=/repo \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 GIT_OPTIONAL_LOCKS=0
WORKDIR /app
USER harness
RUN codex --version && python -m template_harness --help
ENTRYPOINT ["python", "-m", "template_harness"]
CMD ["watch"]
