# Test report — release 1.2.0 (historical; release 1.3 results are in PPT_DEMO_AND_TEST_REPORT.md)

**Run on 5 Dec 2026 (IST)** in the build sandbox: Linux, 2 vCPUs, Python 3.13, Node 22, PostgreSQL 16 and Redis 7 running **natively**, and headless Chromium. Every result below comes from a run on the final code. Nothing is estimated.

## What was and was not exercised

| Item | Exercised? |
|---|---|
| Backend tests (pytest, real PostgreSQL + Redis, migrations 0001→0003 from an empty database) | **Yes: 68 passed, 0 failed** (172.8 s) |
| Frontend type check + production build | **Yes: pass** |
| Browser end-to-end through the normal dashboards (two manager sessions + parts + technician + customer) | **Yes: 19/19 steps** |
| Route crawl (every page, all roles, including other service dates) | **Yes: 29 pages, 0 client-side errors** |
| Scenario scripts through the real HTTP API | **Yes: 10/10** |
| Fresh launch on real time (no test clock, empty database, practice data) | **Yes** (output below) |
| **Windows PowerShell (`start.ps1`)** | **No.** Written, not executed: the sandbox is Linux without PowerShell or Docker Desktop |
| **Docker Compose `up --build`** | **No.** Container registries are unreachable from the sandbox; the same code ran as native processes |
| **A real AI provider call** | **No.** There is no API key and no outbound access to the provider. Every AI test exercised the **rule-based fallback**. The provider path (HTTP call, timeout, JSON validation, the guard that stops new numbers being introduced) is implemented but has not been called live |

## Reproduced causes → fixes

| Observed | Reproduced cause | Fix | Test |
|---|---|---|---|
| After v6, older cases still said "plans ready" / "awaiting decision" | Publish resolved only cases linked to the approved proposal. Later analyses retired options without moving their cases. Unrelated cases were never re-checked | Settle every open case for the dealership and date in the publish transaction; carry cases onto new options; re-check the rest | `test_publish_b_settles_walk_in_retires_siblings_keeps_unrelated_task`, e2e steps 7–8 |
| Handled parts alert came back | The monitor deduplicated against *open* cases only | Fact fingerprint (ETA); an unchanged fact never reopens a case, a new ETA opens a linked follow-up | `test_unchanged_overdue_observation_never_reopens_but_new_eta_follows_up` |
| Arrival left the overdue-arrival alert | `mark_arrived` never touched `noshow:{ro}` | Close it atomically under a row lock; duplicate submit is a no-op; a stale tab can't record a no-show; migration and monitor reconcile old rows | `test_arrival_retires_overdue_alert_idempotently`, e2e step 19 |
| "Time already passed" before the visible deadline | `valid_until` (and Guardian's past-start rule) counted unchanged jobs | Only moved or new work counts; the 409 response states the cause (move expired vs new facts) | `test_expiry_counts_only_moved_work…`, `test_expiry_boundary_before_and_at_cutoff…`, `test_approval_after_window…` |
| Parts alert at 11:54 PM on a workshop showing 10:51 AM | Demo-clock workshop time vs real-time case timestamps | Demo clock removed; one real clock | `test_no_simulated_clock_endpoints_in_product`, fresh-launch check |
| A manual dispatch draft failed with VALIDATION_FAILED when an active job ran long | Overlaps with work in progress were treated as the manager's own edits | They now count as new facts, so the manager gets a reviewed update (found by the full-flow scenario) | scenario `full-flow` |

## Browser end-to-end (actual output)
```
[PASS] five sessions live (two managers, parts, technician, customer) 
[PASS] technician sees blocked brake job without refresh 0.87s
[PASS] manager sees a customer-first case on the board 0.87s
[PASS] recommendation generated automatically; visible in both manager sessions 5.34s
[PASS] card shows what is approved, who is affected and keep-current-order comparison 
[PASS] approval after the shown cutoff is NOT published; changes shown by customer 
[PASS] published v2; dialog confirms which case it settled 
[PASS] second manager session dropped the handled case live and after reload 0.68s
[PASS] technician queue updated to v2 without refresh 0.90s after publish
[PASS] technician acknowledged queue change 
[PASS] customer received committed pickup update 6.44s after publish (incl. coalescing)
[PASS] customer/manager chat both directions, live and persistent 
[PASS] technician photo + note -> drafted finding (belt, 30 min labour) -> confirmed once 
[PASS] advisor priced and sent the itemised quote 
[PASS] assistant explained the charge from the customer's own quote and offered Review quote 
[PASS] customer saw photo, explanation, provisional pickup impact; approved once 
[PASS] approved extra work reached the managers as a new case 
[PASS] overdue-arrival case appears with the customer and owner 
[PASS] check-in retired the overdue-arrival case in the other session without refresh 0.05s

19/19 steps passed
```
The test harness pins time with `TQ_TEST_CLOCK=true` so that "after the cutoff" and "car overdue" can be reproduced. Pickup-notice coalescing was set to 5 s for this run (production default 60 s).

## New tests in this release (`tests/test_release_12.py`, 22 tests)
- Publication cleanup matrix:
  - one plan settling a case
  - partial resolution with owner
  - failed publish leaves the case open
  - siblings retired; a second manager gets STALE_PLAN with who and when
  - counts agree; a later worker cycle does not resurrect the case
- Expiry boundaries: 10:12 publishes the reviewed 10:45 move exactly; after the cutoff → REVISION_REQUIRED with cause; unrelated early jobs don't count.
- Arrival: idempotent, stale tab refused, monitor doesn't resurrect, late arrival follow-up; return after a confirmed no-show becomes a late arrival.
- Early finish with and without a useful move (specific reason).
- Bay held by a vehicle on a lift, then released.
- Emergency leave:
  - both entry points record the same facts
  - resequencing with a residual owner
  - no qualified technician → intervention
  - controlled partial-capacity fixture: 120 min of work, 75 usable → whole jobs, 60-minute shortfall
- Ranking worked comparisons: onsite vs flexible, staged/imminent vs afternoon, repeated moves; keep-current-order comparison reported.
- Dates: a future date is isolated and triggers no monitors; opening hours on real dates (closed Sunday).
- AI fallback: belt draft (part, 30 min labour), uncertainty preserved, retry idempotent, quote shows explanation + provisional pickup impact.
- Customer assistant: answers own visit only; deadline needs explicit confirmation; another customer gets 404.
- Registration PDF: VIN with evidence; mismatch surfaced, not auto-corrected.

## Fresh launch on real time (actual output)
```
--- fresh launch, real time (no TQ_TEST_CLOCK), empty database ---
Database ready.
Practice workshop loaded for Sat, 05 Dec 2026 (bookings for the next open day; nothing has arrived yet).
Practice sign-ins (fictional): manager@demo.tekqubit.in / Manager@123, parts@demo.tekqubit.in / Parts@123, mike@demo.tekqubit.in / Tech@123, neha@demo.tekqubit.in / Customer@123
Database ready.
clock: {"now":"2026-12-04T20:42:56.727104+00:00","label":"02:12 AM","date":"2026-12-05","date_label":"Sat, 05 Dec 2026","timezone":"Asia/Kolkata","time_source":"server time"}
real UTC now: 20:42  (IST 02:12)
test clock endpoint: 404
old demo endpoints: 404 404
meta: {"configured":true,"name":"Hersheys Motors – Andheri Service Centre","tagline":"Car servicing, repairs and genuine parts","address":"Plot 14, Marol Industrial Area, Andheri East, Mumbai 400059 (fictional)","contact":{"phone":"+91 22 4000 1042","email":"service@hersheysmotors.example","whatsapp":nu
board 2026-12-05 blocks 13 version 1
board 2026-12-06 blocks 0 version 0
board 2026-12-07 blocks 0 version 0
board 2026-12-08 blocks 0 version 0
practice again (must refuse to overwrite): Practice data is already loaded. Use --replace to rebuild it (practice data only).
```
Launched at 02:12 AM IST on a Saturday, the practice data went to the next opening (Sat 09:00), with nothing arrived. `/api/_test/*` and the old `/api/demo/*` both return 404.

## Scenarios (actual output, harness server)
```
parts-delay exit 0 ::      candidate #1 Minimal Change [recommended]: moved 1, on-time 11/12, P(on-time) 0.916
no-show exit 0 ::      candidate #1 Minimal Change [recommended]: moved 4, on-time 9/11, P(on-time) 0.743
walk-in exit 0 ::      candidate #1 Minimal Change [recommended]: moved 0, on-time 13/13, P(on-time) 0.934
absence exit 0 ::      candidate #1 Minimal Change [recommended]: moved 6, on-time 12/12, P(on-time) 0.89
overrun exit 0 ::   -> disruption 'duration' status: no_impact (4.7s)
extra-work exit 0 ::      candidate #1 Minimal Change: moved 0, on-time 12/12, P(on-time) 0.912
checkin exit 0 :: RO-1053 arrived with mismatches: ['VIN MAT62EV19MLA1053X ≠ record MAT62EV19MLA10531', 'Mileage 15,100 km is below last recorded 15,200 km'
dispatch exit 0 ::   rejected Priya: Not qualified: 'brakes' level 0 < required 3
concurrent exit 0 ::      candidate #1 Minimal Change [recommended]: moved 5, on-time 11/12, P(on-time) 0.893
full-flow exit 0 :: 7 collected & closed. Ledger balanced: True, cash reconciled: True (after reviewing an updated plan when a fact changed)
```
`full-flow` was re-run after the fact-driven overlap fix (above). The other nine ran just before that fix; it only changes manual drafts that overlap work in progress.

## Measured impact (simulation, seed 7, same inputs for both policies)
Static vs recovery:
- on-time pickups **7 → 11**
- mean pickup delay **49.8 → 3.8 min**
- max delay **263 → 45 min**
- 14 = 14 jobs completed

The 1.1 recovery figures were 6.7 / 80 min; the improvement comes from the new ranking. Labelled SIMULATION in the UI. It never touches the live schedule or the clock.

## Limitations (honest)
- PowerShell launcher, Docker Compose and a live AI provider call: **not executed** (see the table above).
- Photos of registration documents need an AI key. Without one, staff type the VIN; the document is kept as evidence. PDFs are read from their text layer (no OCR).
- The technician uses the phone keyboard's dictation; there is no in-app speech recognition.
- No real payment gateway: the "Pay now" simulator only appears for the practice dealership. Real installations take payment at the desk.
- Session token is in browser localStorage, mitigated by a strict CSP. No email password reset (managers reset staff passwords).
- No price/catalogue editing UI.
- Partial recovery reports the shortfall; it does not plan overtime (only suggested when approved by policy, not automated).
- No load, soak or penetration testing. Run a pilot with one dealership before wider rollout.

---

# Earlier runs (history)
## Release 1.1.0

**Final run: 4 Dec 2026** (release 1.1.0) in the build sandbox: Linux, 2 vCPUs, Python 3.13, Node 22, PostgreSQL 16 and Redis 7 run natively, and headless Chrome. Every result below comes from an actual run on the final code. The 3 Dec figures further down are kept for history.

## Summary (final, 4 Dec)

| Check | Command | Result |
|---|---|---|
| Backend tests (real PostgreSQL + Redis, migrations 0001→0002 from an empty DB) | `cd apps/api && python -m pytest tests -v` | **44 passed, 0 failed** (108.8 s) |
| Frontend type check + production build | `npm run typecheck && npm run build` | **pass** |
| Browser end-to-end (4 separate role sessions, production 60 s pickup coalescing) | `python tests/e2e/smoke.py` | **15/15 steps passed** |
| Scripted scenarios (7 disruption families + dispatch + concurrent + full checkout) | `python scripts/scenarios.py <name>` | **10/10 exit 0** |
| Route crawl, all roles | Playwright | **25 pages, 0 client-side errors** |
| Production-mode checks | see below | **all as expected** |
| `docker compose up --build` | | **NOT executed** (container registries blocked in this sandbox) |

### What the end-to-end run proves (actual output)
```
[PASS] four role sessions live (websocket)
[PASS] technician sees blocked J-90 without refresh 0.94s
[PASS] manager alert on live board without refresh 0.94s
[PASS] recovery candidates generated automatically (no manual replan) 5.39s
[PASS] recovery card shows what happened, pickups and approval window
[PASS] late approval is NOT published; updated plan + differences shown
[PASS] manager approved updated plan -> published v2
[PASS] technician queue updated to v2 without refresh 1.37s after publish
[PASS] technician acknowledged queue change
[PASS] customer received committed pickup update 61.54s after publish (incl. coalescing)
[PASS] customer/manager chat both directions, live and persistent
[PASS] technician recorded finding with photo + part from phone
[PASS] manager prepared itemized quote from the finding
[PASS] customer saw photo + price and approved (double tap recorded once)
[PASS] approved extra work reached manager as a recovery decision
15/15 steps passed
```
"Persistent" means the chat step reloads the page and checks that the messages are still there (they are stored in PostgreSQL, not in the browser).

### New tests in this release
* Approval inside the window publishes; a **late approval is never published** and returns `REVISION_REQUIRED` with the revised plan, its differences and any newly unscheduled work; the revised plan then publishes.
* Double click publishes once; a second manager approving an old plan gets `STALE_PLAN` naming who published.
* A deliberately invalid manual draft gets `VALIDATION_FAILED` (it is not silently auto-repaired).
* WebSocket: no token in the URL, first-message auth, wrong Origin refused, unauthenticated socket closed (4401).
* Sign-in lockout (429), password policy, token revocation (password change / disable / "sign out everywhere"), technician photo access limited to their own jobs, security headers present.

### Production-mode checks (DEMO_MODE=false, APP_ENV=production, fresh database)
```
meta: {"demo_mode":false}
docs: 404
clock: {"detail":"Not authenticated"}
demo reset: 401
demo login: 401
owner login token: ...
payment simulator: 401
headers:
x-frame-options: DENY
content-security-policy: default-src 'none'; frame-ancestors 'none'
strict-transport-security: max-age=31536000; includeSubDomains
6th bad login: 429
weak secret: RuntimeError: JWT_SECRET must be set to a random value of at least 32 characters in production
owner login: ok (0-char token)
clock (authenticated): {"detail":"Not authenticated"}
manager board: 401
demo clock control: 401
--- with bootstrap manager ---
owner login (mixed-case email at setup): 184-char token
clock: {"now":"2026-12-04T18:05:02.208227+00:00","label":"11:35 PM","date":"2026-12-04","date_label":"Fri, 04 Dec 2026","timezone":"Asia/Kolkata","demo_mode":false,"time_source":"server time","running":true,"real_date":"2026-12
manager plans: 200
demo clock control: 404
demo reset: 404
catalogue: {"detail":"Not Found"}
seed without bootstrap: warning "No manager account exists ... nobody can sign in"
bootstrap with a weak password: refused (password policy)
```
In short: **real server time** (`time_source: server time`), no API docs, no demo accounts, demo clock/reset return 404, the payment simulator is refused, the sign-in page shows no demo panel, HSTS + CSP + frame-deny headers sent, brute force locked out after 5 attempts, weak secrets refuse to start.

### Scenario results (final run)
```
parts-delay exit 0 ::      candidate #1 Minimal Change [recommended]: moved 1, on-time 11/12, P(on-time) 0.916
no-show exit 0 ::      candidate #1 Minimal Change: moved 11, on-time 6/11, P(on-time) 0.363
walk-in exit 0 ::      candidate #1 Minimal Change: moved 0, on-time 13/13, P(on-time) 0.934
absence exit 0 ::      candidate #1 Minimal Change: moved 6, on-time 12/12, P(on-time) 0.891
overrun exit 0 ::   -> disruption 'duration' status: no_impact (4.6s)
extra-work exit 0 ::      candidate #1 Minimal Change: moved 0, on-time 12/12, P(on-time) 0.912
checkin exit 0 :: RO-1053 arrived with mismatches: ['VIN MAT62EV19MLA1053X ≠ record MAT62EV19MLA10531', 'Mileage 15,100 km is below last recorded 15,200 km'] -> verif
dispatch exit 0 ::   rejected Priya: Not qualified: 'brakes' level 0 < required 3
concurrent exit 0 ::      candidate #1 Minimal Change [recommended]: moved 5, on-time 11/12, P(on-time) 0.914
full-flow exit 0 :: 7 collected & closed. Ledger balanced: True, cash reconciled: True
```

---

# Earlier run (3 Dec 2026, release 1.0)
## Bugs found by these tests and fixed before delivery
1. **Overrun monitor** set the system estimate to *elapsed + 15* minutes instead of *15 more minutes* (`workers/main.py`).
2. **Guardian** treated work already in progress that runs into a break as a hard violation. That made every candidate invalid after a demo-clock jump. Active work is a fact, not a planning choice (`guardian.py`).
3. **Concurrent publication deadlock**: the row lock was taken before the advisory lock. The lock order is now advisory → head → proposal. The concurrent test now gives exactly one 200 and one 409.
4. **Invoice draft** inserted lines before totals were computed (a NOT NULL violation).
5. **Overdue published work** made every new draft (including simple dispatches) unpublishable. We added an explicit *Repair conflicts* draft operation, which dispatch drafts apply automatically and which shows up in the diff.
6. **Impact simulation** was not reproducible (multi-threaded, wall-clock-limited CP-SAT). It now uses a single worker with a deterministic time budget, so the same seed gives the same numbers on every run.

## Feature → test mapping (spec §17)

| Requirement | Test(s) |
|---|---|
| Dispatch uses skill eligibility, workload, feasible start; unqualified/unavailable rejected | `test_dispatch_rejects_unqualified_and_prefers_less_loaded`, `test_dispatch_equal_skill_overloaded_tech_loses`, scenario `dispatch` |
| Heuristic & CP-SAT candidates pass the independent Guardian | `test_candidates_pass_guardian_and_handle_parts_delay`, `test_cpsat_and_heuristic_both_valid_for_each_strategy` |
| Guardian rejects overlap, breaks, dependencies, missing approval, unavailable parts, locks, skills, bay capability, disappearing work, moving active work | `test_guardian_rejects_overlap_break_dependency_parts_lock_and_approval`, `test_active_work_is_fixed` |
| 1 Parts delayed/received | `test_parts_delay_from_parts_counter_creates_alert_and_candidates`, `test_part_received_early_records_opportunity_or_no_impact`, e2e |
| 2 No-show | `test_no_show_monitor_then_manager_confirmation` (suspected → confirmed → planning; dedup) |
| 3 Urgent walk-in | `test_urgent_walk_in_gets_dispatch_and_candidates` |
| 4 Technician absence (from own UI) | `test_technician_emergency_absence_from_own_ui`, `test_tech_absence_reassigns_to_qualified_or_reports_reason` |
| 5 Overrun / early finish | `test_overrun_and_early_finish`, scenario `overrun` (correctly reports **no_impact**) |
| 6 Extra work only after consent | `test_extra_work_not_scheduled_without_consent` (no planning before consent, verbal consent needs a reason, duplicate decision → 409, no duplicate job) |
| 7 Check-in mismatch: verification, no replan | `test_vin_mismatch_creates_verification_alert_without_replan` |
| Reports reach the manager and create proposals with no refresh and no manual replan | e2e steps 2–4, workflow tests (planner invoked as the worker would) |
| Draft edits recalc metrics + validate; invalid can't publish; stale draft revision 409 | `test_draft_edit_validates_and_invalid_cannot_publish` |
| Manager-only publish; concurrent publication → one 200 / one 409 | `test_manager_only_publish_and_concurrent_publication` |
| New facts invalidate candidates | `test_new_fact_invalidates_candidate` |
| Undo validated against current facts; history immutable | `test_undo_is_validated_against_current_facts` |
| Overdue work shown at risk, never silently rewritten, explicitly repairable | `test_overdue_published_work_is_flagged_and_repairable` |
| Unsafe starts blocked; no overlapping clocks; no starting another technician's job | `test_technician_cannot_start_blocked_or_foreign_job` |
| Realtime: outbox → Redis → WebSocket, monotonic seq, replay, role scoping, invalid token | `test_outbox_relay_assigns_monotonic_seq_and_publishes`, `test_websocket_live_delivery_replay_and_role_scoping`, `test_websocket_audience_filtering_unit`, e2e |
| No wrong-recipient customer notices; committed pickup update | `test_publish_updates_roles_and_customer_pickup`, e2e step 10 |
| Concurrent booking, stock reservation, duplicate approval/booking | `test_concurrent_booking_of_last_slot`, `test_booking_idempotent_retry`, `test_no_negative_stock_or_double_reservation`, extra-work test |
| Auth, ownership, forbidden role operations; customer can't access another RO/attachment/quote/invoice/thread | `test_auth_and_role_boundaries`, `test_customer_isolation_ro_quote_invoice_attachment_thread`, `test_technician_view_has_no_customer_contact_or_pricing` |
| Sourcing never orders without explicit confirmation | `test_sourcing_requires_explicit_confirmation` |
| Invoice totals, PDF, quote consent, failed/partial/duplicate payments, overpayment, refund limit, credit note, balanced journal, reconciliation | `test_invoice_payments_refunds_credit_and_balanced_ledger`, `test_cannot_invoice_without_qc_and_quotes_not_revenue`, scenario `full-flow` |
| Chat both directions, persistence, unread, internal notes, isolation | `test_two_way_chat_unread_internal_notes_isolation`, e2e step 11 |
| Seeded schedule valid; impact computed (not hardcoded) | `test_seed_schedule_is_valid`, `test_impact_simulation_is_computed_not_hardcoded` |

## Browser end-to-end (actual output)
```
[PASS] four role sessions live (websocket)
[PASS] technician sees blocked J-90 without refresh 0.93s
[PASS] manager alert on live board without refresh 0.93s
[PASS] recovery candidates generated automatically (no manual replan) 5.39s
[PASS] candidate copied into editable draft
[PASS] manual edit persisted & validated by Guardian
[PASS] manager published v2
[PASS] technician queue updated to v2 without refresh 0.72s after publish
[PASS] technician acknowledged queue change
[PASS] customer received committed pickup update 6.21s after publish (incl. coalescing)
[PASS] customer/manager chat both directions, live and persistent
11/11 steps passed
```
The timings are measured from the click to the element appearing in the *other* role's browser. They include the 250 ms client refetch debounce and the REST refetch. The 5.39 s candidate time is the 2.5 s batching window plus about 1.7 s of solving plus the polling cadence. The customer notice includes the demo's 5 s coalescing window.

## Scenario script output (abridged, actual)
```
dispatch     #1 Sara … 38% projected load, earliest feasible 11:00 AM (bay B2) … score=0.8426
             #2 Mike … 56% projected load, earliest feasible 12:45 PM (bay B1) … score=0.5778
             rejected Tom / Priya: Not qualified: 'brakes' level 0 < required 3
parts-delay  disruption 'parts' plans_ready (4.7s): Max Throughput / Protect Waiters/Pickups [recommended] / Minimal Change
absence      disruption 'tech_absence' plans_ready (4.7s): 3 candidates, on-time 12/12
walk-in      disruption 'walk_in' plans_ready (5.2s): 2 distinct candidates, on-time 13/13
overrun      disruption 'duration' no_impact (5.2s)   <- J-92 +30 min still finishes before Sara's next job
extra-work   quote 944.00 INR sent; not schedulable until Kavya approved; then plans_ready (4.7s)
checkin      VIN/mileage mismatches -> verification alert, no bay replan
concurrent   parts delay + absence batched into one analysis: plans_ready (4.6s)
no-show      monitor flagged RO-1047 at 11:50 AM; confirmed; plans_ready (5.2s)
full-flow    booked RO-2001 -> arrived -> dispatched to Sara & published -> work done -> INV-2026-0001 3953.00 INR
             -> paid via simulator -> collected & closed. Ledger balanced: True, cash reconciled: True
```

## Performance (demo workload, 2 vCPU sandbox, local network)

| Metric | Sample size | p50 | p95 | max | Target |
|---|---|---|---|---|---|
| Fact commit → WebSocket frame at a connected manager client | n = 100 | 157.8 ms | 161.3 ms | 171.6 ms | < 1 s ✔ |
| Heuristic, per strategy | n = 12 | 0.6 ms | 0.8 ms | 8.0 ms | ~1 s ✔ |
| CP-SAT, per strategy (1.5 s cap, 4 workers) | n = 12 | 112.5 ms | 1508.8 ms | 1509.2 ms | |
| Full candidate generation: 3 strategies + Guardian + 500-sample Monte Carlo | n = 5 | 1692.8 ms | 1751.6 ms | 1751.6 ms | 2–5 s ✔ |
| Dispatch recommendation | n = 5 | 0.2 ms | 0.3 ms | 0.3 ms | |
| Publish → technician screen updated (browser) | n = 1 (e2e) | 0.72 s | | | < 1 s ✔ |
| Reconnect | not separately benchmarked | | | | client backoff starts at 0.5 s |

About 150 ms of the transport latency is the outbox relay's polling interval (0.15 s). Batching (2.5 s) and solver time are separate from transport latency. These are local, single-machine figures; we make no claim about delivery to disconnected clients or under load.

## Measured impact (simulation, seed 7, reproducible)
Static vs recovery: on-time pickups **7/12 → 11/12**, mean pickup delay **49.8 → 6.7 min**, max **263 → 80 min**, jobs completed 14 = 14, moved jobs 0 → 11. Both policies use the same inputs; the recovery side runs the real planner and Guardian, with a scripted "approve recommended" policy standing in for the manager. This is labelled SIMULATION in the UI and is not live operational data.

## Limitations (honest)
* **Docker Compose was not executed** here (registries unreachable). The Dockerfiles and compose file follow standard patterns and `docker compose config` validates, but the first real `docker compose up --build` will happen on your machine. If it fails, the no-Docker path in HOW_TO_RUN.md is the same code that was tested.
* **PostgreSQL RLS is not implemented.** Tenant and ownership isolation is enforced in the API layer (dealership scoping plus ownership checks) and tested at that layer.
* **Single dealership** in the demo. The schema is dealership-scoped, but cross-dealership isolation was not exercised.
* **SMS/email** use mock adapters with an inspectable outbox (`/api/dev/outbox`). There is no Twilio or payment-provider adapter; payments go through a clearly labelled local simulator only.
* **Tax** is illustrative (flat configurable GST rate, per-line half-up rounding). It is not a statutory compliance claim.
* **Breaks:** a job is not split across a break. Planned work must fit inside one availability window; active work may run through a break.
* **The Monte Carlo risk** uses fixed, documented assumptions, not a learned model.
* **The e2e** covers the parts-delay path plus chat. The other disruption families are covered by API tests and scenario scripts rather than separate browser runs. Billing UI screens were checked visually and by the route crawl, but billing actions are not automated in the browser (they are covered by API tests and `full-flow`).
* **CP-SAT** in the live planner uses 4 workers and a wall-clock limit, so repeated live runs on a loaded machine can return different but equally Guardian-valid candidates. The engine label states whether a result is proven optimal.
* **Payments:** there is no real payment gateway. In production the online "Pay now" simulator is disabled and customers are asked to pay at the desk; the desk records cash/UPI collection.
* **Session token** is kept in browser localStorage (not an httpOnly cookie). A strict Content-Security-Policy and the absence of third-party scripts reduce, but do not remove, the XSS risk.
* **No email-based password reset** (no mail provider). Managers reset staff passwords; customers must ask the dealership.
* **Catalogue / price editing** has no UI yet; production starts with a starter catalogue that must be priced via the API or database.
* The quote builder can't add parts the technician didn't select; there is no "expedite part" option in recovery plans; VIN/document OCR is not built.
* No load, soak or third-party penetration testing was performed. The security work above is a code-level review plus automated tests, not an audit. Before going live with real customers, run a pilot with one dealership, a penetration test, and set up backups and monitoring.
