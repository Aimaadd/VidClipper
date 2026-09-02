# Shared image for the API and the worker.
# API (default):  uvicorn app.main:app
# Worker:         override command with `python -m worker.main`
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Non-root user (P1-7): yt-dlp/ffmpeg handle hostile media and must not run
# with root. They write to TMPDIR (/tmp, world-writable) and $HOME/.cache,
# so the user needs a real, writable home.
RUN useradd --system --create-home --home-dir /home/app --shell /usr/sbin/nologin app

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Caption model for the vertical-render feature ----
# Bake the faster-whisper (CTranslate2) model into the image at BUILD time so
# ECS tasks never download ~0.5 GB from HuggingFace on cold start — a runtime
# network dependency we don't want on Fargate.
#
# HF_HOME pins the HuggingFace cache to an absolute path under the app user's
# home. At runtime, faster_whisper.WhisperModel(os.environ["WHISPER_MODEL"])
# resolves the same repo from this cache with no network. int8 quantization
# happens at model-load time; there is no separate int8 artifact to fetch.
ARG WHISPER_MODEL=small
ENV WHISPER_MODEL=${WHISPER_MODEL} \
    HF_HOME=/home/app/.cache/huggingface

# TRANSITION NOTE: faster-whisper is being added to requirements.txt by a
# parallel workstream and is NOT installed on main yet. Downloading the model
# only needs huggingface_hub (small, pure-Python, and a hard dependency of
# faster-whisper), so this step works both before and after that merge — once
# requirements.txt has faster-whisper, the pip line below is a no-op. The
# repo name mirrors faster_whisper.utils._MODELS for the standard sizes
# (tiny/base/small/medium/large-v3/...).
#
# This runs before COPY . . so code changes never invalidate the model layer,
# and as root so the cache can then be chown'd to the non-root app user
# (useradd created /home/app, but not .cache; snapshot_download creates it
# owned by root).
RUN pip install --no-cache-dir "huggingface_hub>=0.23" \
    && python -c "import os; from huggingface_hub import snapshot_download; \
snapshot_download('Systran/faster-whisper-' + os.environ['WHISPER_MODEL'])" \
    && chown -R app:app /home/app/.cache

COPY . .

ENV HOME=/home/app
USER app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
