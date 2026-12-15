FROM python:3.11-slim

# Keep Python lean and predictable
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# System deps (optional: install only if needed later)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Install Python deps first to leverage Docker layer cache
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# FB watcher (fb_watch.py) needs a Chromium build + system libraries.
# ARM64 builds are published by Playwright, so this works on Oracle Ampere A1.
RUN python -m playwright install chromium && python -m playwright install-deps chromium

# Copy app code
COPY . .

# Default envs (can be overridden by Fly secrets)
ENV ONE_SHOT=0 \
    USE_AI_SUMMARY=1

# Run the worker
CMD ["python", "adailocal.py"]


