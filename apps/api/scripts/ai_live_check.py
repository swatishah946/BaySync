"""Opt-in LIVE Gemini check — one call per role, synthetic data only.

Run inside the api container (the key is read from the server environment, never typed here):
    docker compose exec api python scripts/ai_live_check.py

Prints, per workflow: model, UTC timestamp, outcome ("live verified" | "fallback verified" | "awaiting credentials").
It never prints the key, prompts or responses. A fallback is NEVER reported as a successful Gemini call.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import get_settings  # noqa: E402
from app.services import ai  # noqa: E402

# 8x8 grey PNG (synthetic demonstration image — no real vehicle, no person)
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAIAQAAAADcWUInAAAAEElEQVR4nGNgYGD4z8DAAAAEAgEAq1ITCwAAAABJRU5ErkJggg==")


def label(outcome: str) -> str:
    if outcome == "live":
        return "live verified"
    if outcome == "fallback:no_key":
        return "awaiting credentials"
    return f"fallback verified ({outcome.split(':', 1)[1]})"


def main() -> int:
    s = get_settings()
    print(f"provider={s.ai_provider} model={s.ai_model} key_configured={'yes' if ai.available() else 'no'}")
    rows = []
    # technician: photo + note -> editable finding draft
    f = ai.draft_finding("Synthetic test: front brake pads look thin, slight squeal at low speed.",
                         vehicle="Demo hatchback", service="Brake inspection",
                         catalog=[{"sku": "BRK-PAD-F", "name": "Front brake pad set"}],
                         skills=["brakes", "oil"], default_skill="brakes", image=PNG, image_mime="image/png")
    rows.append(("technician.finding_draft", f.get("ai_outcome", "fallback:unknown")))
    # customer: chat about this visit
    _, src = ai.phrase({"text": "Your car is planned to be ready at 5:30 PM."}, "When will my car be ready?",
                       workflow="customer.chat_check")
    rows.append(("customer.chat", "live" if src == "gemini" else
                 ai.STATUS.get("customer.chat_check", {}).get("outcome", "fallback:no_key")))
    # manager: briefing wording
    _, out = ai.gemini("manager.briefing_check", "Reword this fact in one short sentence. Do not add numbers.",
                       [{"text": "Fact: one leave request is waiting for your decision."}], max_tokens=60, cache=False)
    rows.append(("manager.briefing", out))
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    report = [{"workflow": w, "model": s.ai_model, "checked_at": now, "result": label(o)} for w, o in rows]
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
