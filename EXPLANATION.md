# How BaySync works

## 1. Domain flow

```mermaid
sequenceDiagram
  autonumber
  participant Cu as Customer
  participant Mg as Manager
  participant Pl as Planner + Guardian
  participant Te as Technician
  participant Pa as Parts counter
  Cu->>Mg: Book from live capacity (or manager books / walk-in)
  Cu->>Mg: Confirm attendance, pre-check-in (VIN, mileage, concerns)
  Mg->>Mg: Physical arrival: verify VIN + mileage (booking ≠ arrival)
  Pl-->>Mg: Ranked technician/bay/time options + feasible day plan (draft)
  Mg->>Te: Publish v1 → technician sees only own published queue
  Pa->>Pl: "Pads delayed to 10:45 AM" (fact)
  Te->>Pl: "Running +30 min" / "Emergency absence" (facts)
  Pl-->>Mg: Alert + up to 3 validated candidates (never auto-applied)
  Mg->>Mg: Compare, edit draft, validate, publish v2 (reason)
  Mg-->>Te: Changed queue (ack required)
  Mg-->>Pa: Changed required-by times
  Mg-->>Cu: Committed pickup change (old → new, friendly reason)
  Te->>Mg: Extra work + photo → Mg sends itemized quote → Cu approves item by item
  Mg->>Cu: QC passed → ready → invoice → payment → collection → receipt
```

Repair orders (ROs) contain **jobs**. Jobs, not ROs, are scheduled. A job carries its required skill, minimum proficiency, optional certification, bay capability, estimated and remaining minutes, priority, dependency, interruptibility, authorization, part requirements, actual clock history, and an optional manager lock.

### Facts vs plans

* **Operational facts** take effect immediately and are never "approved": job start, pause and complete, overrun and early-finish reports, part delays and receipts, absences, arrivals, no-shows, quote decisions, payments.
* **Assignments** (who, which bay, when) change only when a manager publishes a schedule version.
* When new facts make the published plan infeasible, the board shows the affected work as **blocked** or **at risk**, with projected-delay overlays, and blocks unsafe starts (for example, a technician cannot start a job whose part is not physically present). The published plan itself is not rewritten.

## 2. Intelligent dispatch (skill + workload ranking)

`apps/api/app/scheduling/dispatch.py`. Hard filters come first. A technician is **rejected**, with the reason shown, if they lack the skill or proficiency or the certification, if non-interruptible started work is pinned to another technician, or if they have no free window with a compatible bay before end of shift. For every eligible technician, the earliest feasible start is found across compatible bays. That search respects the current plan, breaks, absences, parts ETA, vehicle arrival, dependencies, and the rule that no vehicle has two simultaneous jobs.

Score (soft preference only; it never overrides a hard constraint). Weights are configurable:

```
score = 0.30·skill_fit + 0.25·pickup_feasibility + 0.20·start_soon + 0.15·remaining_capacity + 0.10·continuity
```

| Component (all in [0,1]) | Definition |
|---|---|
| skill_fit | (proficiency − required) / (5 − required); 1 if required = 5 |
| pickup_feasibility | 1 − min(lateness,120)/120. Lateness = projected **RO** completion (all its jobs) − promised pickup, floored at 0; 1 if there is no promise |
| start_soon | 1 − min(wait,240)/240. Wait = feasible start − job's earliest possible start |
| remaining_capacity | 1 − min(projected_load,1). projected_load = (assigned remaining minutes + this job) / remaining productive minutes, with breaks and absences excluded and the candidate counted once. 0 if no productive minutes remain |
| continuity | 1 if the technician already holds work on the same RO/vehicle, else 0 |

Ties are broken deterministically by (finish time, technician id, bay id). The response contains every component, a readable summary ("Sara: brakes level 5, brake_cert certified, 38% projected load, earliest feasible 11:00 AM (bay B2), finishes 11:40 AM, pickup on time") and the rejected list. Choosing an option puts it into a **draft**; the live schedule does not change.

*Worked example (seeded J-105, brake inspection):* Tom and Priya are rejected (no brakes skill). Sara scores 0.843 (skill 1.0, load 38%, starts 11:00 AM when the vehicle arrives). Mike scores 0.578 (skill 0.5, load 56%, earliest 12:45 PM). If Mike's brakes level is raised to 5, Sara still wins on workload and start time. A unit test checks this.

## 3. Scheduling maths

One shared domain (`scheduling/core.py`) is used for initial plans, dispatch, recovery and the impact simulation. Times are integer minutes from local midnight. The database stores UTC; the dealership timezone (default Asia/Kolkata) is used only for conversion and display. Every label is rendered with AM/PM.

**Inputs (Snapshot):**
* technicians: skills, certifications, and productive windows (shift minus break minus absences)
* bays: capabilities and opening hours
* plannable jobs: each job's lower bound = max(now, vehicle availability, parts ETA)
* the published assignments
* **fixed** active work: [actual start, now + remaining]
* manager **locks**
* completed jobs (for dependencies)
* RO promises and waiting-customer flags

**Pipeline** (`planner.generate_candidates`), run once per strategy (Minimal Change, Protect Waiters/Pickups, Max Throughput):

1. **Fast heuristic** (`heuristic.py`, under 1 ms): list scheduling with strategy-specific ordering. Minimal Change keeps every published assignment that is still individually valid and re-slots only displaced work, preferring the same technician. Protect Pickups orders work earliest-deadline-first with waiting customers first. Max Throughput orders by earliest availability, then shortest job. Each job goes to the feasible (technician, bay, earliest start) with the lowest strategy cost. This covers shift, reassign, insert/gap-fill and move-after-ETA.
2. **OR-Tools CP-SAT** (`cpsat.py`), hinted with the heuristic solution and capped by `SOLVER_TIME_LIMIT_S` (default 1.5 s):
   * For each job and each eligible (technician, bay, technician-window, bay-window) combination: an optional interval with presence `p` and an integer start inside the intersection of the windows and the lower bound.
   * `Σp + U_j = 1`, where `U_j` = explicitly unassigned (carries a reason, never silently dropped).
   * `NoOverlap` per technician, per bay and per vehicle/RO; fixed and locked work enter as fixed intervals.
   * Precedence: `S_j ≥ E_dep`, and `U_dep ⇒ U_j`.
   * Objective, minimised in integer "penalty points":

     `W_late·Σ_r late_r·(waiting multiplier) + W_move·moved_j + W_tech·techChanged_j + W_end·ΣE_j + W_unassigned·U_j`

     where `late_r = max(0, max end of RO r − promise_r)`.

| Strategy | late/min | waiting× | moved job | tech change | Σend/min | unassigned |
|---|---|---|---|---|---|---|
| Minimal Change | 30 | 2 | 400 | 600 | 0 | 1,000,000 |
| Protect Waiters/Pickups | 500 | 3 | 120 | 200 | 1 | 1,000,000 |
| Max Throughput | 50 | 1 | 20 | 40 | 10 | 1,000,000 |

   **Rationale:** completing authorized work dominates everything else (the unassigned weight). Each strategy then trades customer lateness against plan stability and throughput. Overtime is never used (shift windows are hard limits).
3. The better of heuristic and CP-SAT under the *same* objective wins, provided it passes Guardian. The `engine` label is honest: `heuristic`, `cp-sat optimal` (proven), or `cp-sat feasible (time limit)`. If the solver times out or fails, the Guardian-valid heuristic plan is returned. Solver output is never fabricated.
4. Candidates are de-duplicated (plans differing only in bay choice are not "genuinely distinct"), so fewer than three may be shown. One is *labelled* recommended: fewest unassigned, then highest on-time probability, then least lateness, then fewest moves. It is never applied automatically.
5. **Metrics, diff and explanation** are computed on the server: jobs moved, technician changes, changed pickups (before → after), deterministic lateness, idle technician minutes up to the makespan, unassigned/deferred jobs with reasons, added sourcing cost, and the Monte Carlo risk below.

### Risk (Monte Carlo stress test)

`risk.py` runs 500 samples per candidate by default (`RISK_SAMPLES`). The assumptions are seeded and shown in the UI:
* duration multiplier ~ LogNormal(0, 0.18); active remaining ~ LogNormal(0, 0.25)
* a part not yet received slips with probability (1 − supplier reliability) by Exp(mean 20 min)
* a vehicle not yet arrived is late with p = 0.2, by Exp(mean 10 min)

Technicians follow plan order and never start before the planned start. Uncertainty propagates through technician, bay, vehicle and dependency chains. **Common random numbers** are used: each job's draws are seeded by (seed, job id), so all candidates face identical samples. The outputs are P(pickup ≤ promise), expected and P90 completion, and expected delay. These are labelled *simulated estimates*. No trained ML model is involved.

### Explanations

These are deterministic, built from the diff and metrics. For example: "J-90 (RO-1042): 10:00 AM → 10:45 AM — parts expected 10:45 AM". No LLM is involved. A template "suggest reply" exists for chat; it is editable and never sent automatically.

## 4. Guardian: an independent hard-constraint validator

`scheduling/guardian.py` is deliberately separate from the generators and re-derives every rule from the facts. It runs on every candidate, every draft edit, inside the publish transaction (after re-reading facts), and before undo. It returns structured `{rule, message, job_id, resource}` errors:

`SKILL`, `CERTIFICATION`, `BAY_CAPABILITY`, `TECH_AVAILABILITY` (shift/break/absence), `BAY_AVAILABILITY`, `TECH_OVERLAP`, `BAY_OVERLAP`, `VEHICLE_OVERLAP`, `PRECEDENCE`, `APPROVAL`, `PARTS` (no credible source/ETA, or a start before the ETA), `VEHICLE_AVAILABILITY`, `DURATION`, `PAST_START`, `ACTIVE_FIXED` (work in progress cannot move or shrink), `LOCKED`, `NOT_INTERRUPTIBLE` (started non-interruptible work stays with its technician), and `NO_DISAPPEARING_WORK` (every authorized job is either assigned or explicitly unassigned with a reason).

Starting a job is guarded separately in the technician API. The checks are: it is in the technician's published queue, the vehicle has arrived and been verified, the work is authorized, the prerequisite is done, every part is physically present (reserved or on the shelf; parts are issued automatically on start), the technician is inside an available window, and they have no other open clock (also enforced by a partial unique index).

## 5. The seven disruption families

Every trigger is an ordinary business action or a monitor check. The manager never has to press "generate plan". **Manual replan** exists as a secondary control.

| # | Natural source (endpoint) | Automatic response |
|---|---|---|
| 1 | Parts counter marks delayed / received / wrong part; technician reports a missing part (`/parts/job-parts/*`, `/tech/jobs/*/part-issue`); ETA monitor | Job blocked immediately; impact analysis; candidates (shift, swap, gap-fill, move after ETA); sourcing alternatives ranked by cost + delay penalty; early receipt is flagged as an *opportunity* |
| 2 | Arrival monitor (expected arrival + `NO_SHOW_GRACE_MIN`) → **suspected** alert; manager confirms | No capacity freed until confirmed; then the slot is released and the planner proposes advancing ready work (or records "no impact") |
| 3 | Manager creates an urgent walk-in RO | Dispatch ranking for the new job; candidates may move flexible work |
| 4 | Technician reports an emergency absence or break extension; manager records leave | Active work paused safely (clock history kept). Interruptible remaining work can be reassigned; non-interruptible work is escalated. Candidates use qualified, less-loaded technicians |
| 5 | Technician reports late / revised remaining / completes early; overrun monitor | Downstream delay prediction or reclaimed capacity; candidates or "no impact" |
| 6 | Technician finding → manager quote → customer (or recorded verbal) consent | Manager notified immediately. Only approved items become authorized jobs (idempotent per quote item), then planning runs |
| 7 | VIN/mileage comparison at arrival | Verification alert with **no** replan. If the verified correction materially changes the work, the manager records it, which creates a planning fact |

Cancellation, late arrival and reschedule are handled as appointment-capacity variants.

**Lifecycle:** `detected → analyzing → plans_ready → resolved`, with the alternative outcomes `awaiting_decision`, `escalated`, `superseded` and `no_impact`.
* Duplicate alerts are suppressed by an *unresolved condition key*, enforced with a partial unique index.
* The planner worker batches the facts for each dealership and date until none is newer than `PLANNER_DEBOUNCE_S` (2.5 s), takes an advisory lock, and runs the analysis.
* If no impact exists, it records `no_impact` and does not manufacture a plan.
* If recovery is infeasible, it records `escalated` with the exact reasons. The manager can then **defer** work explicitly; work is never silently deleted.

## 6. Human approval, versioning and safe undo

* **Plan modes:** *Published* (read-only assignments), *Proposed* (machine candidates, immutable) and *Manual draft* (editable). Editing a candidate copies it into a draft first.
* **Draft operations:** move or assign (drag-and-drop across time and rows, or the form fallback), resize, swap, unassign/defer (reason required), lock/unlock (reason required), **repair conflicts** (minimal-change re-slot of only the work new facts invalidated), re-optimize, validate, reset, discard. Every edit is persisted with a `draft_revision` compare-and-swap and returns fresh metrics and violations.
* **Publish** (`services/schedule.publish`) runs as one transaction:
  1. take the advisory lock for the dealership and date
  2. take the `schedule_heads` row lock
  3. check the base version (compare-and-swap; HTTP **409** if stale)
  4. re-read facts and re-run Guardian
  5. write the immutable `schedule_versions` row: actor, reason, triggering facts, server diff, validation, metrics
  6. move the head pointer
  7. mark other candidates stale
  8. resolve the linked disruptions
  9. send notifications
* **Undo** creates a *restore draft* from version N and validates it against current facts. It never rewrites history or undoes completed work, receipts or consent. If the old assignments are unsafe, the reasons are shown and a feasible restorative draft is proposed. Only a manager can publish it.

## 7. Events, realtime and notifications

* **Transactional outbox:** the business fact, its `events` row (the audit record) and its `outbox` row commit together (`events.emit`). The relay worker (single, advisory-locked) publishes to the Redis Stream `tq:events` in commit order and assigns the **delivery sequence** (`event_delivery_seq`, never reset). If a publish fails, it is retried from the durable outbox.
* **Event envelope:** id, dealership, type, delivery seq, timestamp, actor, correlation id, entity and revision, optional schedule version, payload, and the server-assigned audience (roles and/or user ids).
* **WebSocket gateway** (`realtime.py`):
  * authenticates with a JWT; there are no client-chosen subscriptions
  * on connect, replays audience-filtered events after the client's cursor, then streams live
  * events the user may not see advance their cursor through `cursor` frames, so clients never see false gaps
  * payloads are minimal; clients re-fetch authorized REST resources
  * the browser client reconnects with backoff (0.5→8 s), de-duplicates by event id, never toasts replayed events, and shows Live / Reconnecting / Offline with the last sync time
  * publishing is disabled while not live
* **Drafts never leak:** `plan.*` events go only to managers. Technicians get `schedule.queue_changed` (their own user id only), parts staff get `required_by_changed`, and customers get only committed pickup changes.
* **Notifications** are de-duplicated with the durable key `(event_id, recipient_id, channel, type)`. In-app notifications are real; SMS and email are written to an inspectable outbox (`GET /api/dev/outbox`) by mock adapters.
* **Customer pickup notices:**
  * are sent only for *published* changes of at least `PICKUP_NOTICE_THRESHOLD_MIN` (10) minutes
  * are coalesced for `PICKUP_NOTICE_COALESCE_S` (60 in production; the demo `.env` uses 5, clearly labelled)
  * are re-checked against the latest version before sending; superseded notices are cancelled
  * quote, booking and ready notices are never suppressed

## 8. Parts intelligence

For each job part, the options are own stock (secured) plus the seeded local, sister-store and vendor offers. Ranking:

`parts cost + delivery + ⌈penalty_per_hour × expected_delay/60⌉`

* expected_delay = max(0, ETA − required-by) + (1 − reliability) × 20 min
* the default penalty is ₹1,000/hour (configurable)

Each option shows its projected finish and whether it protects the promised pickup. An estimated arrival is clearly labelled as *not secured until received*. Ordering requires an explicit confirmation (`confirm: true`), and nothing is reserved or purchased silently. Stock is transactional: `SELECT … FOR UPDATE` plus CHECK constraints `on_hand ≥ 0` and `reserved ≤ on_hand`.

## 9. Billing, payments and accounting

* All money is **integer paise** with server-side pricing. GST defaults to 18% and is configurable (`dealership.settings.tax_rate_bp`); it is illustrative only. Rounding is **per line, half-up** (`ledger.round_half_up`).
* **Invoice** = completed, authorized work after quality check: labour lines plus *issued* parts. Lines from quotes use the frozen quoted prices and are validated against the approved amounts; higher amounts require fresh consent.
  * Drafts are editable (line discounts).
  * Issued invoices are immutable, with a unique number `INV-YYYY-NNNN` and an authenticated PDF.
  * Corrections are made by credit note or void-and-reissue, with a reason and an audit trail.
* **Payments:** customers use the demo simulator (success or failure). Managers can record cash, UPI or external payments with a reference.
  * An `Idempotency-Key` is required; a retry returns the original result (no double capture).
  * The balance is checked under a row lock (no overpayment).
  * Partial payments and the states unpaid / partially paid / paid / refunded are supported.
  * Refunds cannot exceed the net amount paid.
* **Journal** (chart of accounts): 1000 Cash/Bank, 1100 AR, 1200 Inventory, 2000 AP, 2100 GST payable, 3000 Opening equity, 4000 Labour revenue, 4100 Parts revenue, 5000 COGS.

| Event | Entry |
|---|---|
| Opening stock | Dr 1200 / Cr 3000 |
| Part received | Dr 1200 / Cr 2000 (at cost) |
| Part issued to job | Dr 5000 / Cr 1200 (at cost) |
| Invoice issued | Dr 1100 total / Cr 4000 labour net, Cr 4100 parts net, Cr 2100 tax |
| Payment | Dr 1000 / Cr 1100 |
| Credit note | Dr 4000 or 4100 net, Dr 2100 tax / Cr 1100 |
| Refund | Dr 1100 / Cr 1000 |
| Void | Exact reversal of the issue entry |

Every entry must balance (an unbalanced entry is rejected), carries a unique `source_ref`, and is written in the same transaction as its source event.

*Worked example (`scripts/scenarios.py full-flow`):*
* Oil service: labour ₹600, oil ₹2,400 and filter ₹350, so net ₹3,350.
* Per-line 18% GST: ₹108 + ₹432 + ₹63 = ₹603, for a total of ₹3,953.
* Issuing posts Dr AR 3,953 / Cr Labour 600, Cr Parts 2,750, Cr GST 603. The simulator payment posts Dr Cash 3,953 / Cr AR 3,953.
* The pytest flow on the same job also applies a ₹50 line discount, takes a ₹1,000 simulator payment plus the balance by UPI, issues a ₹100 labour credit note (₹118 with tax) and refunds ₹118.

The trial balance balances, ledger cash equals the payments table, and AR equals the open invoice balances. The Summary tab separates *recognized revenue* (recognized on invoice issue; quotes are never revenue) from *cash collected*.

**Checkout:** QC → ready (customer notified) → invoice → payment(s) → collection acknowledgment (customer or manager) → close. Closing with an outstanding balance requires a reason, which is audited.

## 10. Security model

* JWT (HS256) and bcrypt. Staff roles come only from the server; public registration creates customers only, and there are no role switches. A `system` account exists but cannot log in or publish.
* Every endpoint enforces role checks and ownership: customers see only their own ROs, appointments, quotes, invoices, threads and attachments. Records are scoped to a dealership.
* Technician payloads contain no customer contact details and no prices. Parts staff get operational fields only. Internal chat notes are hidden from customers.
* Uploads accept only JPEG, PNG or WEBP (checked by magic bytes, not the declared type), up to 5 MB, stored under random names and downloaded through authenticated routes.
* **Not implemented:** PostgreSQL row-level security (RLS) policies. Isolation is enforced in the API layer and covered by tests.

## 11. Impact dashboard

`scheduling/simulation.py` replays one workshop day (09:00 AM – 06:00 PM, minute resolution).
* **Identical for both policies:** the workload, the disruption script, the resources and the sampled actual durations.
* **Static** policy: keeps the original plan, waits or appends FIFO, never resequences, and still respects absences.
* **Recovery** policy: calls the *real* planner and Guardian at each fact, and a scripted approval policy accepts the candidate labelled "recommended". CP-SAT runs single-threaded on a deterministic work budget, so a given seed is reproducible.

The dashboard reports completed jobs, idle technician minutes, utilisation, bay utilisation, on-time pickups, mean and max pickup delay, moved and deferred jobs, and reclaimed capacity. It also shows per-RO tables and both executed timelines. Everything is labelled **SIMULATION**. With seed 7 and the current code: on-time pickups 7/12 (static) → 11/12 (recovery), mean delay 49.8 → 6.7 min, max 263 → 80 min, with 11 jobs moved; both policies complete all 14 jobs. These figures are computed when requested, not hardcoded.

## 12. Agents / services

| "Agent" | Implementation |
|---|---|
| Watcher | `workers/main.monitor_once`: overruns, suspected no-shows, parts ETA risk (deduplicated) |
| Parts | `services/ops` parts functions + `sourcing_options` |
| Planner | `services/planning.analyze` → `scheduling/planner` (heuristic + CP-SAT + risk) |
| Guardian | `scheduling/guardian.validate` (independent) |
| Explainer | `planner.explain` (deterministic text from diff and metrics) |
| Document Verification | `ops.mark_arrived` / `resolve_verification` (VIN and mileage vs record and pre-check) |
| Dispatcher | `scheduling/dispatch.recommend` |
| Notifier / Relay | `workers/main.notifier_once`, `relay_once` |

## 13. Keyloop-inspired vs our design

Public material describes Keyloop's morning workshop scheduling and real-time workshop management. We make no claims about what their undisclosed recovery capabilities are or are not. What *we* demonstrate:
* automatic impact analysis from role actions
* explainable, Guardian-validated recovery alternatives
* manager-controlled publishing with compare-and-swap versioning and safe undo
* role-scoped realtime propagation
* a measured static-versus-recovery comparison

## 14. File map

```
apps/api/app/
  main.py                FastAPI app, routers, lifespan (migrate + seed), impact endpoint
  config.py db.py models.py security.py timeutil.py events.py views.py realtime.py
  demo_data.py           canonical fictional workload (shared by seed, tests, simulation)
  seed.py                migrations + idempotent demo seed / reset / production bootstrap
  scheduling/            core.py guardian.py heuristic.py cpsat.py risk.py planner.py dispatch.py scenario.py simulation.py
  services/              state.py (DB→Snapshot) schedule.py planning.py disruptions.py ops.py billing.py ledger.py messaging.py board.py
  routers/               common.py manager.py technician.py parts.py customer.py messages.py billing.py
  workers/main.py        relay, planner, monitor, notifier loops
apps/api/migrations/     Alembic (0001 initial schema)
apps/api/tests/          pytest suites (scheduling core, workflows, security/billing/realtime)
apps/web/src/
  lib/                   api.ts realtime.ts hooks.ts types.ts
  components/            AppShell Gantt PlanViews PartsDesk Chat TechJob Photo Pay Alerts ui
  app/                   landing, login, register, manager/*, tech/*, parts/*, customer/*, runtime-config
scripts/                 scenarios.py (all disruption families + full flow via real APIs), bench.py
tests/e2e/smoke.py       4-role browser smoke test (Playwright)
```

## Release 1.1: approval window, rebase and security (design notes)

**Why approvals used to fail.** A candidate was optimised from "now", so its first moved job often started in the same minute. Human review takes 1–3 minutes. By the time the manager approved, that start was in the past, and Guardian correctly refused (PAST_START). The fix has three layers:
1. **Review buffer.** Non-fixed work may not start before `now + buffer`, rounded up to 5 minutes. The buffer is 10 min by default and 5 min for waiting or priority ≥ 5 work. Fixed facts (active jobs, parts ETAs) are unaffected.
2. **Valid until.** Each plan reports the earliest start among its movable work. Before that moment, approval publishes exactly what was shown.
3. **Rebase, never silently.** After that moment, publish re-validates. If the plan is no longer valid, the server builds a minimal-change repair anchored on the plan the manager saw, stores it as a new proposal, marks the old one superseded, and returns `409 REVISION_REQUIRED` with the differences and any newly unscheduled work. Nothing is published in that request. The manager approves the updated plan with one click. Publication is still compare-and-swap (advisory lock → head row → proposal), and re-publishing an already published plan is idempotent.

**Time.** `timeutil.now()` is real server time unless `DEMO_MODE=true`. In demo mode a persisted clock anchor (`speed 0` = paused) is used, so judges control time. Debounce and coalescing timers always use real time, so a paused demo clock never stalls the planner.

**Sessions.** JWTs carry a per-user `token_version`. Changing or resetting a password, disabling an account, or "sign out everywhere" increments it, which invalidates every existing token, including open WebSockets on their next 25 s check. WebSockets authenticate with a first message, so tokens never appear in URLs or proxy logs.

## Release 1.2: cases, outcomes and real time (design notes)

**One clock.** `timeutil.now()` is the real server clock. The test harness can pin time only when `TQ_TEST_CLOCK=true` (refused in production); debounce and coalescing always use real time.

**A case per real-world condition.** Each case has a condition key and a *fingerprint* of the observed fact. An unchanged observation never reopens a closed case; a new fact opens a follow-up linked to it. Open cases end in one of three outcomes: `recommendation` (validated options), `keep` (with a reason) or `intervention` (owner `manager | parts | desk` and a next action). Cases close as `handled` with version, actor and time.

**Publication settles cases in the same transaction.** It writes the new version, retires the alternatives, and settles the cases on that dealership and date:
- **Linked cases, or new-work cases whose services are now all placed:** closed as handled. Any still-unplaced services stay open as an intervention owned by the manager.
- **Cases waiting on a person** (check-in verification, parts ETA passed, a suspected no-show): untouched.
- **Everything else:** re-checked against the new version.

The planner carries cases whose options it retires onto its new options, so no case ever points at a retired plan.

**Expiry.** `valid_until` = the earliest start among work the plan moves or newly places. Guardian's past-start rule applies only to that work. After the cutoff, publish rebuilds a minimal-change plan and returns it with the cause (`expired` vs `new_facts`) and the affected customers; nothing is published on that click.

**Physical bays.** A vehicle immobilised on a lift (waiting for a part, or kept for its technician after a handoff decision) blocks that bay's windows from now until the part ETA (or the end of the day). Releasing the bay is an explicit manager action that triggers re-planning.

**Final ranking** (label only; a manager approves): fewest unscheduled services, then weighted late minutes (onsite waiting counts twice), then on-time probability in 5-point bands, then `move_cost` (+2 if the move is due within 30 min, +3 if staged, +2 if that customer was already moved today). Weights are in minutes or moves. One known bad case is documented in tests: a plan that keeps one waiting customer on time can outrank a plan that is slightly later for that customer but much earlier for several drop-offs. This is why the comparison table, not the score, is shown to the manager.

**AI boundary.** The backend supplies every fact (times, prices, stock, statuses). The model only structures the technician's own note or rewords facts for the customer, and any rewording that introduces a new number is discarded. Without a key, or on timeout, rule-based drafting produces the same fields, labelled "rules".
