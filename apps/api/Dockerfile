FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-dev.txt ./

RUN pip install -r requirements-dev.txt

COPY . .

RUN useradd -m app && mkdir -p /data/uploads && chown -R app /app /data

USER app

EXPOSE 8000

CMD ["sh", "-c", "python -m app.seed --practice && exec python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]