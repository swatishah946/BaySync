"""Container entry point: `python -m app.serve`.

Starts the API on $PORT (default 8000). Migrations, demo initialisation (DEMO_MODE) and the in-process workers
(RUN_WORKERS_IN_API) run in the application's startup, so no shell command chaining is needed anywhere
(Dockerfile, docker-compose or the Render dashboard)."""
from __future__ import annotations

import logging
import os

import uvicorn


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run("app.main:app", host=os.getenv("HOST", "0.0.0.0"), port=int(os.getenv("PORT", "8000")),
                proxy_headers=True, forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "*"))


if __name__ == "__main__":
    main()
