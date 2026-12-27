# syntax=docker/dockerfile:1
#
# Two stages so that dependency installation is cached separately from source.
# CrewAI and its transitive deps take minutes to resolve; without this split,
# editing a single .py file would reinstall all 26 dependencies.

ARG PYTHON_VERSION=3.12

# ---------------------------------------------------------------------------
# Stage 1 — base: system packages shared by build and runtime
# ---------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS base

# fonts-wqy-zenhei: the PDF exporter embeds a CJK font rather than relying on
#   the reader having one (ui/pdf_export.py), and none ship in python:slim.
#
#   Not fonts-noto-cjk, which is the obvious choice and does not work here.
#   Debian ships Noto CJK as OpenType/CFF, and reportlab's TTFont only reads
#   TrueType outlines — it rejects the file with "postscript outlines are not
#   supported" even though the path resolves. The font then degrades to a CID
#   face and reports render as blank boxes for anyone whose reader lacks the
#   typeface. WenQuanYi Zen Hei is TrueType, registers cleanly, and was
#   verified to cover Simplified, Traditional, Japanese and Korean glyphs.
#   Its path is already among _TTF_CANDIDATES, so no code change is needed.
# fonts-dejavu-core: DejaVu Sans, the embedded font of a Russian report. It
#   has the Cyrillic letters, and "•", "₽" and "≥", which WenQuanYi Zen Hei
#   lacks ("•", "₽") although it has the letters. About 2.3 MB installed.
# tini: the UI launches each pipeline run as a subprocess and cancels it with
#   proc.terminate() (ui/runner.py). A bare Python PID 1 neither forwards
#   signals nor reaps children, so cancelled runs would linger as zombies and
#   `docker stop` would sit until it timed out and killed the container.
# util-linux: provides setpriv, used by docker-entrypoint.sh to drop from
#   root to appuser via exec (no wrapper process left behind, unlike su/gosu).
RUN apt-get update && apt-get install -y --no-install-recommends \
        fonts-dejavu-core \
        fonts-wqy-zenhei \
        tini \
        util-linux \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# ---------------------------------------------------------------------------
# Stage 2 — deps: resolve the locked environment, nothing else
# ---------------------------------------------------------------------------
FROM base AS deps

COPY --from=ghcr.io/astral-sh/uv:0.13.4 /uv /usr/local/bin/uv

WORKDIR /app

# Only the lockfile and manifest, so this layer is reused until they change —
# the main speedup this stage relies on. A --mount=type=cache on top of that
# would help when the lockfile does change, but Railway's builder requires
# its own cacheKey-prefixed id format on that flag, which isn't worth
# chasing for a secondary optimization; plain layer caching is enough.
COPY pyproject.toml uv.lock README.md ./
# The project is a package; src/ must exist for the build backend to succeed.
COPY src/academic_agent/__init__.py src/academic_agent/__init__.py

RUN uv sync --frozen --no-dev

# ---------------------------------------------------------------------------
# Stage 3 — runtime
# ---------------------------------------------------------------------------
FROM base AS runtime

# Non-root. The UID is fixed at 1000 so a bind-mounted outputs/ directory has
# predictable ownership; see the compose file, which creates the directory on
# the host before mounting it.
RUN useradd --create-home --uid 1000 appuser

WORKDIR /app

COPY --from=deps --chown=appuser:appuser /app/.venv /app/.venv
# uv is kept in the image so benchmark.py can run inside the container. It adds
# roughly 30 MB; drop this line if image size matters more than being able to
# reproduce a benchmark run in the same environment the app uses.
COPY --from=deps /usr/local/bin/uv /usr/local/bin/uv

COPY --chown=appuser:appuser . .
RUN chmod +x docker-entrypoint.sh

ENV PATH="/app/.venv/bin:$PATH" \
    VIRTUAL_ENV=/app/.venv

# Runs are written here — history and reports are state, so whatever runs
# this image should mount something over it (docker-compose binds a host
# directory; Railway and similar PaaS use their own volume feature instead
# of the Dockerfile VOLUME instruction, which some of their builders reject
# outright). Ownership is fixed at build time for the case where nothing
# ends up mounted over it (e.g. a plain `docker run` with no volume); when
# something *is* mounted here, docker-entrypoint.sh re-chowns it at
# container start, since the mount replaces whatever this RUN set.
RUN mkdir -p /app/outputs && chown appuser:appuser /app/outputs

# Fail the build if no CJK or Russian font resolved. Without this the failure
# is silent: _resolve_font() degrades to a CID font and then to Helvetica, so a
# Chinese or Russian report renders as blank boxes for whoever opens it and
# nothing logs an error.
# Debian has moved these files between releases, so the check asks the
# application's own resolver rather than testing a hard-coded path.
RUN python scripts/verify_container_fonts.py

# No USER here: the container starts as root so docker-entrypoint.sh can fix
# /app/outputs ownership after a volume mount replaces it, then drops to
# appuser itself via setpriv before uvicorn ever runs — the app process
# itself is still unprivileged, only the brief startup chown runs as root.
EXPOSE 8000

# Readiness, not liveness. /health returns 200 for a container that serves
# every page and fails every run — it has no LLM key, or no search key, or an
# outputs volume it cannot write to. This comment used to claim such a
# container would be reported unhealthy while the check below polled /health,
# which returns 200 in all three cases; /health/ready returns 503 instead and
# names the check that failed in its body.
#
# The consequence is deliberate: a misconfigured deploy now fails rather than
# going live as a page that cannot do anything. On a platform that keeps the
# previous version until the new one is healthy, that is the outcome worth
# having. Reads $PORT rather than assuming 8000, so it still checks the right
# port on a platform that assigns one (see CMD below).
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT','8000') + '/health/ready', timeout=4)"

ENTRYPOINT ["/usr/bin/tini", "--", "/app/docker-entrypoint.sh"]
# A single worker on purpose. Runs are subprocesses tracked in an in-process
# registry, so a second worker would enforce its own separate concurrency cap
# and could neither see nor cancel the first one's runs.
#
# Binds to $PORT when the platform sets one (Railway, Render, Heroku-style
# PaaS all assign a port at deploy time and expect the app to listen on it)
# and falls back to 8000 for docker-compose, where the mapping is fixed on
# the host side instead. `exec` replaces this shell rather than forking a
# child of it, so tini still supervises uvicorn directly — the whole reason
# a shell shows up here instead of the exec-form CMD used everywhere else in
# this file is that JSON-array CMD does not expand environment variables.
# Cap how long uvicorn waits for open connections on SIGTERM before entering
# lifespan shutdown (draining the current maintenance stage and stopping live
# assessment workers in runs.shutdown_all()). Without a bound, one stalled
# download holds off worker cleanup until the host kills the container.
# 10 s leaves comfortable room for ordinary requests and cold PDF renders
# (~0.4-2.2 s locally) while preserving most of the stop window for sequential
# worker termination (up to 5 s SIGTERM + 5 s SIGKILL per active run).
CMD ["sh", "-c", "exec uvicorn api.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --timeout-graceful-shutdown 10"]
