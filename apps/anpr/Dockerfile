FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# OpenCV / FFmpeg shared libraries for headless RTSP decoding.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libglib2.0-0 \
    libgomp1 \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY anpr.py config.yaml ./
COPY anpr_core ./anpr_core

# Pre-create non-root service user and data/model directories.
RUN useradd --create-home --shell /bin/false anpr \
    && mkdir -p /app/models_cache /app/data \
    && chown -R anpr:anpr /app

USER anpr

# Optional: bake models into image during build, or mount /app/models_cache at runtime.
# RUN python anpr.py --config config.yaml --download-models --model-cache-dir /app/models_cache

ENV ANPR_MODEL_CACHE_DIR=/app/models_cache \
    ANPR_OUTPUT_DIR=/app/data

ENTRYPOINT ["python", "anpr.py", "--config", "config.yaml"]
