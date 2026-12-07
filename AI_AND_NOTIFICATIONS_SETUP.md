# AI and notifications setup — BaySync 1.3

Team Hersheys (Swati, Mragakshi, Advika)

This guide covers two things: how Google Gemini is connected to the platform, and how in-app notifications work. The app runs fully **without** a Gemini key. Every AI feature then uses backend wording or a rule-based draft, and says so on screen.

---

## 1. What Gemini does, and what it never does

| Role | Workflow | What Gemini does | What stays in the backend |
|---|---|---|---|
| Manager | "What needs my attention?" briefing | Rewords each item's explanation in plain language | Facts, item list, who acts next, the one exact action, counts, times, versions |
| Manager | Questions such as "Which customers need me to act now?", "Why can't Neha's car be finished today?" and "What changed since the last published plan?" | Rewords the answer | The answer's facts and any action buttons. Gemini cannot add an action: buttons are checked against the backend's own action list |
| Technician | Photo + note → finding | Reads the photo and note and drafts an **editable** finding. It flags ambiguity, and flags disagreement between the photo and the note. It suggests catalogue matches | Catalogue SKUs are checked against the real catalogue, and unknown SKUs are dropped. Labour minutes are kept only if the technician's note states them. Uncertainty is never removed |
| Customer | "Chat about this visit" (pickup change, photo, extra cost, "Can I choose tomorrow?") | Rewords the backend's answer warmly | Authorization (only the customer's own visits), all numbers, prices and times. Any change (deadline or another day) is a **request** that needs the customer's explicit tap |

**Guards on every call**

- A server-side number guard rejects AI wording that introduces a time, price or count not present in the backend facts. When it rejects, the backend wording is shown instead.
- Structured output is used: `responseMimeType: application/json` plus `responseJsonSchema`, and the result is validated.
- Stale wording is refused. The briefing carries a `facts_hash`. If the facts changed between the backend facts and Gemini's wording, the wording is discarded and the newer facts are shown.
- Fallbacks are labelled, never disguised. The screen says "worded by Gemini" only for a real, validated Gemini response. Otherwise it says "backend wording" and, where relevant, the fallback reason.

## 2. Configuration (backend only)

The key lives **only** in the server `.env`. The browser never receives it. It is not in the frontend bundle, not in logs, not in Git and not in the release ZIP (the packaging script excludes `.env`).

```
AI_PROVIDER=gemini
GEMINI_API_KEY=            # paste it ONLY into the server's .env — never into chat, screenshots, code or Git
GEMINI_MODEL=gemini-3.5-flash-lite
# GEMINI_VISION_MODEL=     # optional; defaults to GEMINI_MODEL
AI_TIMEOUT_S=15
AI_MAX_CALLS_PER_MIN=10    # local per-process limit, below your AI Studio limit
AI_CACHE_TTL_S=300
```

After editing `.env`, restart the containers: `docker compose up -d api worker`.

**To confirm a key is configured, without revealing it:** sign in as the manager and open `/api/manager/ai/status` (or check the "Backend wording / worded by Gemini" line under the briefing). The response shows `configured: true/false`, the model and the last outcome per workflow. It never shows the key, prompts or content.

### Endpoint used and why

The platform calls the stateless REST endpoint:

`POST https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent`

- Header: `x-goog-api-key`
- Request: `systemInstruction`, `contents[].parts` (text, plus `inlineData {mimeType, data}` for photos), and `generationConfig` with a JSON schema.

**Why generateContent rather than the Interactions API:** Google introduced the Interactions API and recommends it for new projects. generateContent is still fully supported, and it is stateless with a stable response shape. The Interactions API stores interactions by default, which we do not want for customer and vehicle content. The model name is configurable, so moving to a newer model is a `.env` change.

### Official links (checked 6 Dec 2026)

Some ai.google.dev pages now redirect to AI Studio. Their content was confirmed through Google's published documentation pages and search results on that date.

- API keys: https://ai.google.dev/gemini-api/docs/api-key and https://aistudio.google.com/apikey
- Models: https://ai.google.dev/gemini-api/docs/models
- Text generation (generateContent): https://ai.google.dev/gemini-api/docs/text-generation
- Structured output: https://ai.google.dev/gemini-api/docs/structured-output
- Image understanding: https://ai.google.dev/gemini-api/docs/image-understanding
- Rate limits: https://ai.google.dev/gemini-api/docs/rate-limits. Limits are shown per project in AI Studio. Exceeding them returns `429 RESOURCE_EXHAUSTED`.
- Terms: https://ai.google.dev/gemini-api/terms

### Free-tier rules we follow

- Content sent on the unpaid tier may be used to improve Google products and may be read by human reviewers. **Use only synthetic customer data and demonstration photos.** The practice workshop is entirely fictional.
- Users must be 18 or older. Do not build anything aimed at under-18s.
- Apps serving the EEA, UK or Switzerland must use the paid tier.

## 3. Reliability

| Situation | Behaviour | Label on screen / in status |
|---|---|---|
| No key | No call is made; backend wording is used | `fallback:no_key` → "awaiting credentials" |
| Invalid key (400 `API_KEY_INVALID`, 401 or 403) | Backend wording; 5-minute cool-down | `fallback:invalid_key` |
| Quota exceeded (429) | Backend wording; 60-second cool-down | `fallback:quota` |
| Timeout (`AI_TIMEOUT_S`) | Backend wording | `fallback:timeout` |
| 5xx error | One retry, then backend wording | `fallback:http_5xx` |
| Invalid JSON / schema | Backend wording | `fallback:invalid_output` |
| Blocked or empty response | Backend wording | `fallback:empty_or_blocked` |
| Too many calls this minute | Backend wording | `fallback:local_rate_limit` |
| Same request within `AI_CACHE_TTL_S` | Cached Gemini result | `live` (detail: cached) |

The log records only workflow, outcome, model and a timestamp. It never records the key, prompts or responses.

## 4. Opt-in live check: one call per role

Run this only after the key is configured. It uses a synthetic grey test image and fictional text.

```
docker compose exec api python scripts/ai_live_check.py
```

It prints, for each of technician.finding_draft, customer.chat and manager.briefing: the model, a UTC timestamp and one of these results:

- **live verified**: Gemini answered and the answer was validated
- **fallback verified (reason)**: the fallback worked, and the reason is given. This is **not** a successful Gemini call.
- **awaiting credentials**: no key is configured

**Status in this release:** the build sandbox has no key and no outbound access to Google. All three workflows report **awaiting credentials**. Every failure path (invalid key, quota, timeout, invalid output, ambiguous image) is covered by automated tests with a mocked transport (`tests/test_leave_offers_briefing.py`). Record your own live result in `PPT_DEMO_AND_TEST_REPORT.md`, using the model and timestamp only.

## 5. Notifications

- Notifications are **persistent**: they are stored in the database and survive reloads and sign-out.
- Delivery: a WebSocket push (`/api/ws`, authenticated by the first message, never by URL) plus a REST list (`/api/notifications`). There is also an unread counter at `/api/notifications/unread-count`.
- **The bell** shows the unread count. Each item is tappable and opens the screen it refers to (for example, the offer page or the leave request).
- **The banner** shows the newest unread notification under the top bar on every screen, including phones. "Dismiss" hides it for this session. Opening it marks it read. The same notification never shows twice.
- **Deduplication:** a leave decision, an offer and an accepted booking each produce exactly one notification, even after repeated clicks, two managers deciding at once, or a duplicate customer tap. Tests cover this.
- Who receives what:
  - The manager: leave requests, "Unable to continue now", the customer's answers.
  - The technician: the leave decision.
  - The customer: offers and the booking confirmation.
