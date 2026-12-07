"""AI assistance with a usable manual fallback.

Design rules
* The backend supplies every FACT (times, prices, parts, statuses, names). The model only drafts WORDING or
  structures a technician's own note. Anything the model returns is validated against those facts and is always
  editable by a person before it reaches a customer.
* Normal startup needs no key. With AI_PROVIDER=none (default when no key), or on timeout/error, a deterministic
  rule-based drafter produces the same fields, labelled source="rules", so every workflow still completes.
* Uncertainty in the technician's words ("looks worn", "confirm with advisor") is preserved, never upgraded.
"""
from __future__ import annotations

import base64
import json
import logging
import re

from ..config import get_settings

log = logging.getLogger("ai")


import hashlib
import threading
import time

_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, object]] = {}
_CALLS: list[float] = []
_COOLDOWN = {"until": 0.0, "why": ""}
STATUS: dict[str, dict] = {}       # workflow -> last outcome (no content, no secrets) for /api/manager/ai/status


def available() -> bool:
    s = get_settings()
    return s.ai_provider == "gemini" and bool(s.ai_api_key)


def _record(workflow: str, outcome: str, model: str | None, detail: str = ""):
    STATUS[workflow] = {"workflow": workflow, "outcome": outcome, "model": model, "detail": detail[:120],
                        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    log.info("ai workflow=%s outcome=%s model=%s %s", workflow, outcome, model, detail[:80])


def gemini(workflow: str, system: str, parts: list[dict], *, schema: dict | None = None, max_tokens: int = 700,
           model: str | None = None, cache: bool = True) -> tuple[object | None, str]:
    """One Gemini generateContent call (REST). Returns (parsed JSON or text, outcome).

    outcome: "live" (a real Gemini response) or "fallback:<reason>" — callers must then use backend wording.
    Bounded: per-process rate limit, response cache, one retry on 5xx only, hard timeout, quota cool-down."""
    s = get_settings()
    model = model or s.ai_model
    if not available():
        _record(workflow, "fallback:no_key", None)
        return None, "fallback:no_key"
    key_src = json.dumps({"m": model, "s": system, "p": [p.get("text") or hashlib.sha256(
        (p.get("inlineData") or {}).get("data", "").encode()).hexdigest() for p in parts], "sc": schema},
        sort_keys=True)
    ck = hashlib.sha256(key_src.encode()).hexdigest()
    now = time.time()
    with _LOCK:
        if cache and ck in _CACHE and now - _CACHE[ck][0] < s.ai_cache_ttl_s:
            _record(workflow, "live", model, "cached")
            return _CACHE[ck][1], "live"
        if now < _COOLDOWN["until"]:
            _record(workflow, f"fallback:{_COOLDOWN['why']}", model, "cooling down")
            return None, f"fallback:{_COOLDOWN['why']}"
        _CALLS[:] = [t for t in _CALLS if now - t < 60]
        if len(_CALLS) >= s.ai_max_calls_per_min:
            _record(workflow, "fallback:local_rate_limit", model)
            return None, "fallback:local_rate_limit"
        _CALLS.append(now)
    body = {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.2}}
    if schema:
        body["generationConfig"]["responseMimeType"] = "application/json"
        body["generationConfig"]["responseJsonSchema"] = schema
    url = f"{s.ai_base_url}/v1beta/models/{model}:generateContent"
    import httpx
    for attempt in (1, 2):
        try:
            r = httpx.post(url, json=body, timeout=s.ai_timeout_s,
                           headers={"x-goog-api-key": s.ai_api_key, "Content-Type": "application/json"})
        except httpx.TimeoutException:
            _record(workflow, "fallback:timeout", model)
            return None, "fallback:timeout"
        except Exception as e:  # noqa: BLE001
            _record(workflow, "fallback:network", model, type(e).__name__)
            return None, "fallback:network"
        if r.status_code in (500, 502, 503, 504) and attempt == 1:
            time.sleep(0.8)
            continue
        break
    if r.status_code != 200:
        why = {400: "invalid_request", 401: "invalid_key", 403: "invalid_key", 404: "unknown_model",
               429: "quota"}.get(r.status_code, f"http_{r.status_code}")
        try:
            msg = (r.json().get("error") or {}).get("status", "")
            if r.status_code == 400 and "API_KEY" in json.dumps(r.json()):
                why = "invalid_key"
        except Exception:  # noqa: BLE001
            msg = ""
        if why in ("quota", "invalid_key"):
            with _LOCK:
                _COOLDOWN.update(until=time.time() + (60 if why == "quota" else 300), why=why)
        _record(workflow, f"fallback:{why}", model, msg)
        return None, f"fallback:{why}"
    try:
        cands = r.json().get("candidates") or []
        text = "".join(p.get("text", "") for p in (cands[0].get("content") or {}).get("parts", [])) if cands else ""
    except Exception:  # noqa: BLE001
        text = ""
    if not text:
        _record(workflow, "fallback:empty_or_blocked", model)
        return None, "fallback:empty_or_blocked"
    out: object = text
    if schema:
        out = _json(text)
        if not isinstance(out, dict):
            _record(workflow, "fallback:invalid_output", model)
            return None, "fallback:invalid_output"
    with _LOCK:
        _CACHE[ck] = (time.time(), out)
        if len(_CACHE) > 500:
            for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:100]:
                _CACHE.pop(k, None)
    _record(workflow, "live", model)
    return out, "live"


def _json(text: str | None) -> dict | None:
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        m = re.search(r"\{.*\}", text, re.S)
        try:
            return json.loads(m.group(0)) if m else None
        except Exception:  # noqa: BLE001
            return None


def no_new_numbers(text: str, facts: str) -> bool:
    """Guard: generated wording may not introduce times, prices or counts absent from the facts."""
    norm = lambda x: {n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:[:.]\d+)?", x)}  # noqa: E731
    return norm(text) <= norm(facts)


# ------------------------------------------------------------------------------------------ technician finding
UNCERTAIN = re.compile(r"\b(looks?|maybe|might|possibly|probably|suspect|seems?|appears?|confirm|check with|"
                       r"not sure|unsure|could be|may need|advisor)\b", re.I)
SEVERE = re.compile(r"\b(crack(ed)?|leak(ing)?|broken|snapp?ed|unsafe|safety|bald|exposed|metal on metal|"
                    r"seized|failed)\b", re.I)
MINUTES = re.compile(r"(\d{1,3})\s*(?:-|to)?\s*(?:\d{1,3}\s*)?(min(?:ute)?s?|mins?|hrs?|hours?)\b", re.I)


def _minutes(note: str) -> int | None:
    m = MINUTES.search(note)
    if not m:
        return None
    n = int(m.group(1))
    return n * 60 if m.group(2).lower().startswith("h") else n


def _match_part(note: str, catalog: list[dict]) -> dict | None:
    words = {w for w in re.findall(r"[a-z]+", note.lower()) if len(w) > 3}
    best, score = None, 0
    for p in catalog:
        pw = {w for w in re.findall(r"[a-z]+", p["name"].lower()) if len(w) > 3}
        sc = len(words & pw)
        if sc > score:
            best, score = p, sc
    return best


FINDING_SCHEMA = {
    "type": "object",
    "properties": {
        "description": {"type": "string"},
        "visible_evidence": {"type": "string", "description": "only what is actually visible in the photo"},
        "photo_agreement": {"type": "string", "enum": ["consistent", "disagrees", "unclear", "no_photo"]},
        "ambiguity": {"type": "string"},
        "component": {"type": "string"},
        "catalogue_skus": {"type": "array", "items": {"type": "string"}},
        "labor_minutes": {"type": ["integer", "null"]},
        "severity": {"type": "string", "enum": ["low", "medium", "high", "safety"]},
        "recommendation": {"type": "string", "enum": ["replace", "repair", "monitor", "needs_advisor"]},
        "uncertain": {"type": "boolean"},
        "customer_explanation": {"type": "string"},
        "questions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["description", "photo_agreement", "severity", "recommendation", "uncertain",
                 "customer_explanation", "questions"],
}


def draft_finding(note: str, *, vehicle: str, service: str, catalog: list[dict], skills: list[str],
                  default_skill: str, image: bytes | None = None, image_mime: str | None = None) -> dict:
    """Turn the technician's note (+ the actual photo) into an EDITABLE finding. Nothing is saved or sent here."""
    note = (note or "").strip()
    uncertain = bool(UNCERTAIN.search(note))
    rule = {
        "description": note[:1].upper() + note[1:] if note else "",
        "component": None, "part_sku": None, "part_name": None,
        "labor_minutes": _minutes(note),
        "severity": "high" if SEVERE.search(note) else "medium",
        "recommendation": "needs_advisor" if uncertain else "replace",
        "required_skill": default_skill, "uncertain": uncertain,
        "visible_evidence": None, "photo_agreement": "no_photo" if image is None else "unclear",
        "ambiguity": None, "catalogue_matches": [],
    }
    part = _match_part(note, catalog)
    if part:
        rule.update(part_sku=part["sku"], part_name=part["name"], component=part["name"],
                    catalogue_matches=[{"sku": part["sku"], "name": part["name"]}])
    questions = []
    if rule["labor_minutes"] is None:
        questions.append("How many minutes of extra labour will this take?")
    if part is None and re.search(r"\b(replace|replacement|new)\b", note, re.I):
        questions.append("Which part is needed? Pick it from the parts list.")
    if uncertain:
        questions.append("You marked this as uncertain: it will go to the advisor to confirm before any quote.")
    if image is not None:
        questions.append("AI is not available, so the photo was not analysed: describe what it shows in the note.")
    out = {**rule, "customer_explanation": _explain_rule(rule, vehicle), "questions": questions, "source": "rules",
           "ai_outcome": "fallback:no_key"}
    if not available():
        return out
    sys = ("You help a car technician turn a workshop photo and note into a structured inspection finding. "
           "Describe ONLY what is visible in the photo in visible_evidence. Compare the photo with the note: "
           "photo_agreement=disagrees if they conflict, unclear if the photo does not show the component clearly, "
           "no_photo if there is no image. Never invent prices, times or parts: catalogue_skus must come from the "
           "list given, labor_minutes only if the note states it. If the note is uncertain (looks, maybe, confirm "
           "with advisor) set uncertain=true and recommendation=needs_advisor. customer_explanation: 2 short plain "
           "sentences, no price, no time promise. questions: what the technician should add or check.")
    plist = "\n".join(f"{p['sku']}: {p['name']}" for p in catalog[:60])
    parts = [{"text": f"Vehicle: {vehicle}\nCurrent job: {service}\nCatalogue:\n{plist}\n\nTechnician note: {note}"}]
    if image is not None:
        parts.append({"inlineData": {"mimeType": image_mime or "image/jpeg",
                                     "data": base64.b64encode(image).decode()}})
    res, outcome = gemini("technician_finding", sys, parts, schema=FINDING_SCHEMA,
                          model=get_settings().ai_vision_model)
    if not isinstance(res, dict):
        out["ai_outcome"] = outcome
        return out
    valid = {p["sku"]: p["name"] for p in catalog}
    skus = [x for x in (res.get("catalogue_skus") or []) if x in valid][:3]       # references validated
    lm = res.get("labor_minutes")
    lm = int(lm) if isinstance(lm, (int, float)) and 1 <= lm <= 600 and str(int(lm)) in note else rule["labor_minutes"]
    unc = bool(res.get("uncertain")) or uncertain                                # never remove uncertainty
    agree = res.get("photo_agreement") if res.get("photo_agreement") in (
        "consistent", "disagrees", "unclear", "no_photo") else rule["photo_agreement"]
    q = [str(x)[:200] for x in (res.get("questions") or [])][:4]
    if agree == "disagrees":
        q.insert(0, "The photo and the note do not seem to match — check before sending.")
    sku = skus[0] if skus else rule["part_sku"]
    return {**out, "description": str(res.get("description") or rule["description"])[:500],
            "visible_evidence": str(res.get("visible_evidence") or "")[:400] or None,
            "photo_agreement": agree, "ambiguity": str(res.get("ambiguity") or "")[:300] or None,
            "component": res.get("component") or rule["component"], "part_sku": sku, "part_name": valid.get(sku),
            "catalogue_matches": [{"sku": x, "name": valid[x]} for x in skus] or rule["catalogue_matches"],
            "labor_minutes": lm,
            "severity": res.get("severity") if res.get("severity") in ("low", "medium", "high", "safety")
            else rule["severity"],
            "recommendation": "needs_advisor" if unc else (res.get("recommendation") or rule["recommendation"]),
            "uncertain": unc,
            "customer_explanation": str(res.get("customer_explanation") or out["customer_explanation"])[:600],
            "questions": q, "source": "gemini", "ai_outcome": "live"}


def _explain_rule(f: dict, vehicle: str) -> str:
    comp = (f.get("component") or "a part").lower()
    if f.get("uncertain"):
        return (f"During the service our technician noticed that the {comp} on your {vehicle} may need attention. "
                "Your service advisor will confirm whether it needs replacing before anything is done.")
    what = {"replace": "recommends replacing it", "repair": "recommends repairing it",
            "monitor": "suggests keeping an eye on it"}.get(f.get("recommendation"), "recommends replacing it")
    why = " A worn or cracked part can fail without warning." if f.get("severity") in ("high", "safety") else ""
    return f"During the service our technician found an issue with the {comp} on your {vehicle} and {what}.{why} " \
           "You will see the photo and an itemised price before deciding."


# ------------------------------------------------------------------------------------------ customer assistant
INTENTS = [
    ("photo", re.compile(r"\b(photo|picture|image|pic|show(s)? (me )?(what|the))\b", re.I)),
    ("reschedule", re.compile(r"\b(choose|pick|move|change|switch).{0,20}\b(tomorrow|another day|other day|date|"
                              r"day)\b|\breschedul|\bcan i (come|bring).{0,20}(tomorrow|later)", re.I)),
    ("pickup_change", re.compile(r"\b(pickup|pick up|ready|when|time|delay|late|changed?)\b", re.I)),
    ("extra_charge", re.compile(r"\b(charge|cost|price|extra|quote|bill|why .*pay|amount)\b", re.I)),
    ("decline", re.compile(r"\b(decline|refuse|don'?t want|skip|not do|say no|reject)\b", re.I)),
    ("deadline", re.compile(r"\b(need (it|the car|my car)|by (\d|noon|tonight|evening|morning)|before \d|urgent|"
                            r"deadline|by noon)\b", re.I)),
    ("human", re.compile(r"\b(talk|speak|call|human|advisor|person|someone)\b", re.I)),
]


PRIORITY = ("reschedule", "deadline", "decline", "photo", "extra_charge", "pickup_change", "human")


def classify(q: str) -> str:
    rx = dict(INTENTS)
    for name in PRIORITY:
        if rx[name].search(q or ""):
            return name
    return "other"


def phrase(answer_facts: dict, question: str, workflow: str = "customer_chat") -> tuple[str, str]:
    """Wording only: the facts come from the backend; returns (text, "gemini"|"rules")."""
    base = answer_facts["text"]
    if not available():
        return base, "rules"
    sys = ("You are the service desk assistant of a car dealership. Rewrite the FACTS as a short, warm, plain answer "
           "to the question (max 70 words). Use ONLY the facts; never add times, prices, promises or advice not in "
           "the facts. If the facts say something is pending or unknown, say so clearly.")
    out, outcome = gemini(workflow, sys, [{"text": f"Question: {question}\n\nFACTS:\n{base}"}], max_tokens=250)
    if not isinstance(out, str) or not no_new_numbers(out, base + " " + question):
        if isinstance(out, str):
            _record(workflow, "fallback:guard_rejected", get_settings().ai_model)
        return base, "rules"
    return out.strip(), "gemini"


# ------------------------------------------------------------------------------------------ registration document
VIN_RX = re.compile(r"\b([A-HJ-NPR-Z0-9]{17})\b")
REG_RX = re.compile(r"\b([A-Z]{2}[- ]?\d{1,2}[- ]?[A-Z]{1,3}[- ]?\d{3,4})\b")


def extract_registration(data: bytes, content_type: str) -> dict:
    """VIN / registration number from an uploaded registration document, with the evidence it came from."""
    text, method = "", None
    if content_type == "application/pdf" or data[:4] == b"%PDF":
        try:
            import io

            from pypdf import PdfReader
            text = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages[:2])
            method = "pdf text layer"
        except Exception as e:  # noqa: BLE001
            log.warning("pdf read failed: %s", e)
    if not text and content_type.startswith("image/") and available():
        sys = ("Read this vehicle registration document. Return vin, registration, evidence (the exact text line "
               "you read the VIN from). Use null when not legible. Do not guess.")
        res, _ = gemini("checkin_document", sys, [{"text": "Extract the fields."},
                                                  {"inlineData": {"mimeType": content_type,
                                                                  "data": base64.b64encode(data).decode()}}],
                        schema={"type": "object", "properties": {"vin": {"type": ["string", "null"]},
                                                                 "registration": {"type": ["string", "null"]},
                                                                 "evidence": {"type": ["string", "null"]}}},
                        model=get_settings().ai_vision_model)
        if isinstance(res, dict):
            vin = (res.get("vin") or "").replace(" ", "").upper() or None
            return {"vin": vin if vin and VIN_RX.fullmatch(vin) else None, "registration": res.get("registration"),
                    "evidence": res.get("evidence"), "method": "Gemini vision", "source": "gemini"}
    if not text:
        return {"vin": None, "registration": None, "evidence": None, "method": method or "none",
                "source": "manual", "message": "Could not read the document automatically. Enter the VIN from the "
                                               "document; the upload is kept as evidence."}
    flat = text.upper()
    vm = VIN_RX.search(flat.replace(" ", "")) or VIN_RX.search(flat)
    rm = REG_RX.search(flat)
    line = next((ln.strip() for ln in text.splitlines() if vm and vm.group(1) in ln.upper().replace(" ", "")), None)
    return {"vin": vm.group(1) if vm else None, "registration": rm.group(1) if rm else None,
            "evidence": line, "method": method, "source": "rules"}
