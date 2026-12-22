# syntax=docker/dockerfile:1

ARG PYTHON_VERSION=3.14.0
FROM python:${PYTHON_VERSION}-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

ARG UID=10001
RUN adduser \
    --disabled-password \
    --gecos "" \
    --shell "/sbin/nologin" \
    --uid "${UID}" \
    appuser

# [CHANGE 1] apt cache mounts + --no-install-recommends (no more rm -rf needed)
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && \
    apt-get install -y --no-install-recommends curl unzip ffmpeg

# [CHANGE 2] Architecture-aware Deno install — avoids slow/unreliable shell script under emulation
ARG TARGETARCH
ARG DENO_VERSION=v2.9.9
RUN if [ "$TARGETARCH" = "arm64" ]; then \
        DENO_ARCH="aarch64"; \
        DENO_SHA256="038787cef2029b4c8260abfea17bbfd7b7af2d62e023d4d629d0006848c36df1"; \
    else \
        DENO_ARCH="x86_64"; \
        DENO_SHA256="96d071a7efe3104f3aab665ea4cfd7be8268a9b0e1ecdb4648b0108da91dd909"; \
    fi && \
    curl -fsSL "https://github.com/denoland/deno/releases/download/${DENO_VERSION}/deno-${DENO_ARCH}-unknown-linux-gnu.zip" \
         -o /tmp/deno.zip && \
    echo "${DENO_SHA256}  /tmp/deno.zip" | sha256sum -c - && \
    unzip /tmp/deno.zip -d /usr/local/bin && \
    chmod +x /usr/local/bin/deno && \
    rm /tmp/deno.zip

# [CHANGE 3] Upgrade pip first (logical order), with cache mount
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --upgrade pip

# [CHANGE 4] All pip installs now share the same cache mount
RUN --mount=type=cache,target=/root/.cache/pip \
    --mount=type=bind,source=requirements.txt,target=requirements.txt \
    python -m pip install -r requirements.txt

USER appuser

COPY . .
COPY ["./joining voicelines", "/joining voicelines"]

EXPOSE 8000

CMD python ./pythonBot.py