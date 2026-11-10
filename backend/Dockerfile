# Shared image for the API and the worker.
# API (default):  uvicorn app.main:app
# Worker:         override command with `python -m worker.main`
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Non-root user: yt-dlp/ffmpeg handle untrusted media and must not run as
# root. They write to TMPDIR (/tmp) and $HOME/.cache, so the user needs a
# real, writable home. /data/media holds finished clips (a compose volume);
# creating it here makes a fresh volume inherit the app user's ownership.
RUN useradd --system --create-home --home-dir /home/app --shell /usr/sbin/nologin app \
    && mkdir -p /data/media && chown app:app /data/media

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Caption model for the vertical-render feature ----
# Bake the faster-whisper (CTranslate2) model into the image at BUILD time so
# the first captioned clip doesn't wait on a ~0.5 GB HuggingFace download.
#
# HF_HOME pins the HuggingFace cache to an absolute path under the app user's
# home. At runtime, faster_whisper.WhisperModel(os.environ["WHISPER_MODEL"])
# resolves the same repo from this cache with no network. int8 quantization
# happens at model-load time; there is no separate int8 artifact to fetch.
ARG WHISPER_MODEL=small
ENV WHISPER_MODEL=${WHISPER_MODEL} \
    HF_HOME=/home/app/.cache/huggingface

# Downloading the model only needs huggingface_hub (a dependency of
# faster-whisper, so this pip line is a no-op). The repo name mirrors
# faster_whisper.utils._MODELS for the standard sizes.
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

ENV HOME=/home/app \
    MEDIA_DIR=/data/media
USER app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
