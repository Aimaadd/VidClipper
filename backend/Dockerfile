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

COPY . .

ENV HOME=/home/app
USER app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
