# syntax=docker/dockerfile:1.7
# Stage 1: build the web interface (React + Vite) into web/dist.
FROM node:26-alpine@sha256:6bd9ab43c0ec0190ca7b2d193906cb8b7edf6e7f4afa43ddeccd6452710bffb5 AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web ./
RUN npm run build

# Stage 2: the plugins whose skills the agents follow: Anthropic's Product Management, Engineering
# and Design plugins (Apache 2.0) at a pinned commit, and ours (plugins/valxel). The pin is config
# (sdlc-config's config/plugins.yaml), so moving it goes through the release evals; this default must name
# the same commit (tests/test_plugins.py checks), and CI builds with the config's. CI also checks
# that every skill the phases name is in them.
FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e AS plugins
ARG KNOWLEDGE_WORK_PLUGINS_REF=e605d8ddbfb688da57dfaaceebd93f12a64ef1d3
ADD --keep-git-dir=false https://github.com/anthropics/knowledge-work-plugins.git#${KNOWLEDGE_WORK_PLUGINS_REF} /upstream
COPY plugins /src/plugins
# Skills and commands only: the plugins' connectors (.mcp.json) and hooks are left out. REF records
# the commit, so the tool can tell when a config pins another one.
RUN /src/plugins/prepare.sh /upstream /src/plugins/valxel /plugins \
 && echo "${KNOWLEDGE_WORK_PLUGINS_REF}" > /plugins/REF

# Stage 3: OpenAI's Codex CLI, for roles that run on the codex runtime (models.yaml).
FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e AS codex
ARG CODEX_VERSION=0.167.0
# The download must match this checksum (moving the version moves both, by pull request).
ADD --checksum=sha256:9d64836106d5b374e90ee4454c7ebcde7ca7106558bd7e41a34b9f26ebda251a \
    https://github.com/openai/codex/releases/download/rust-v${CODEX_VERSION}/codex-x86_64-unknown-linux-musl.tar.gz /tmp/codex.tar.gz
RUN tar -xzf /tmp/codex.tar.gz -C /tmp && install -m 0755 /tmp/codex-x86_64-unknown-linux-musl /codex

# Stage 4: the API, which also serves the built web interface.
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VALXEL_ROOT=/app \
    VALXEL_ARTIFACT_DIR=/data/artifacts \
    VALXEL_SKILLS_DIR=/opt/valxel/plugins \
    VALXEL_PLUGIN_SRC=/opt/valxel/plugin-src \
    VALXEL_CODEX_HOME=/opt/valxel/codex-home

# Debian's security updates since the base image was built (the image scan in CI fails on high and
# critical CVEs with a fix), and what Claude Code's sandbox needs on Linux: agents' shell commands
# run inside bubblewrap, their network through socat (valxel_sdlc.sandbox).
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends bubblewrap socat git \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md requirements.lock ./
# Exactly the locked versions, each checked against its hash (requirements.lock is uv.lock's export;
# CI fails when they differ), then the tool itself with no further resolution.
RUN pip install --no-cache-dir --require-hashes --no-deps -r requirements.lock
COPY src ./src
RUN pip install --no-cache-dir --no-deps .
COPY config ./config
# What steers the agents, at the sdlc-config commit this code is pinned to (the submodule): the
# image's default, as the plugins above are. Deployments run the pinned config image (configImage).
COPY sdlc-config/config ./sdlc-config/config
# Sample governance repos, used only when VALXEL_GOVERNANCE_SOURCE=local.
COPY examples ./examples
# The committed eval corpus (valxel_sdlc.release_evals), replayed in the tools staging plane.
COPY evals ./evals
# Synthetic code for the coder's and reviewer's evals, at the eval-sandbox commit this code is pinned
# to (the submodule; valxel_sdlc.code_evals): its base project and tasks, not its scripts or CI.
COPY eval-sandbox/base ./eval-sandbox/base
COPY eval-sandbox/tasks ./eval-sandbox/tasks
# The AWS connect stack: `valxel dev aws connect` deploys it into moto on the laptop tier.
COPY deploy/customer-stack.yaml ./deploy/customer-stack.yaml
COPY --from=web /web/dist ./web/dist
COPY --from=plugins /plugins /opt/valxel/plugins
# What lays out a copy at another pin (an eval run's or the canary's config): valxel_sdlc.plugins.
COPY plugins /opt/valxel/plugin-src
COPY --from=codex /codex /usr/local/bin/codex
# The same plugins, installed for Codex: each Codex session starts from a copy of this home.
RUN export CODEX_HOME=/opt/valxel/codex-home && mkdir -p "$CODEX_HOME" \
 && codex plugin marketplace add /opt/valxel/plugins \
 && for p in product-management engineering design valxel; do codex plugin add "$p@valxel-plugins"; done \
 && find "$CODEX_HOME" -mindepth 1 -maxdepth 1 ! -name config.toml ! -name plugins -exec rm -rf {} + \
 && chmod -R a+rX "$CODEX_HOME"

RUN useradd --create-home --uid 10001 valxel && mkdir -p /data/artifacts && chown -R valxel /data
USER valxel

EXPOSE 8080
CMD ["uvicorn", "--factory", "valxel_sdlc.api.app:create_app", "--host", "0.0.0.0", "--port", "8080"]
