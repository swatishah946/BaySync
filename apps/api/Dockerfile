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

# Exec form, no shell: migrations, DEMO_MODE initialisation and workers run inside the app's startup.
CMD ["python", "-m", "app.serve"]
