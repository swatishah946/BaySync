# BaySync

### Autonomous Appointment & Dispatch Orchestrator for automotive service centres

**Team Hersheys** · Tek-Qubit: Women of Impact Hackathon (Tekion) · **Theme 1: AI & Automation**

| | |
|---|---|
| 🌐 **Live application** | **https://bay-sync.vercel.app** |
| ⚙️ Backend API | https://baysync.onrender.com |
| 💓 API health | https://baysync.onrender.com/api/health |
| 💻 Source code | https://github.com/swatishah946/BaySync |

> The backend runs on a free hosting tier and sleeps when idle. **The first visit can take about one minute** to wake it up; after that it responds normally.

---

## The problem

A service centre plans its day in the morning, and by 10 AM that plan is already wrong. A part arrives late, a customer doesn't show up, a technician has to leave, a repair runs over, or an inspection finds extra work. Today the service manager fixes this by phone and whiteboard. Customers learn about delays only when they call.

Nobody can quickly answer the five questions that matter:

1. **What changed?**
2. **Which customers are affected?**
3. **What can we realistically do?**
4. **Who decides?**
5. **How do we know it is resolved?**

## Our solution

BaySync turns every disruption into a tracked **case** and answers those five questions automatically.

- **It re-plans the day the moment something changes.** A fast repair heuristic and an **OR-Tools CP-SAT** optimiser propose alternative recovery plans. Each plan respects technician skills, certifications (for example EV high-voltage), bay equipment, shifts, breaks, parts ETAs and customer pickup promises.
- **It explains and protects every decision.**
  - A rule gate called the **Guardian** blocks any plan that breaks a hard rule.
  - A **Monte Carlo** stress test estimates each plan's on-time probability.
  - **Google Gemini** rewords the facts in plain language. It never decides anything itself.
- **It keeps humans in control.** The manager approves, compares or undoes plans, and customers accept or decline new times from their phone. Every action is audited and versioned.
- **It updates every screen in real time.** Manager, technician, parts counter and customer all see the same truth instantly, over WebSockets.

---

## Try it (judges)

Open **https://bay-sync.vercel.app** and click **Staff sign in**.

| Role | E-mail | Password |
|---|---|---|
| **Service manager** | `manager@demo.tekqubit.in` | `Manager@123` |

That's the only account you need. The workshop starts **set up but empty**: four service bays, a team of technicians with different skills and certifications, a service catalogue and parts in stock. There are **no pre-made bookings**, so nothing you see is out of date, whatever day you visit.

As the manager you create every other login yourself, exactly as a real service desk would:

| You want to try… | How to get a login |
|---|---|
| **Technician** app | **Team & Bays → Add technician** (choose skills, shift, e-mail and password), or **Reset password** on an existing technician |
| **Parts counter** app | **Team & Bays → Staff → Add staff** with the role *Parts* |
| **Customer** app | **Register** on the home page, or record a **walk-in** and use **Customers → Give app access** |

### A 5-minute walkthrough

Use two browser windows (or a laptop and a phone).

1. **Manager.** Sign in, open **Team & Bays** and create a technician login and a parts-counter login.
2. **Customer.** In another window, **Register**, add your car under **My vehicles** and book a service (for example *Oil & filter service*, *Brake pad replacement* or *EV diagnostics*) for today or tomorrow. Only times when a qualified technician *and* a suitable bay are free are offered.
3. **Manager.** Open **Live Workshop**. The booking is already placed on a technician and bay that match the job. The customer now appears under **Customers** with their car and visit.
4. **Create a disruption:**

   | Who | Action | What it simulates |
   |---|---|---|
   | Technician | **Unable to continue now** | Emergency leave |
   | Technician | Add more time to a job | Overrun |
   | Technician | Add a photo finding | Extra work |
   | Parts counter | **Delay / ETA** on a part | Late part |
   | Service desk | **Walk-in**, or mark a customer as **no-show** | Unplanned arrival / missed booking |

5. **Manager.** Open **Overview**. You'll see what changed, which customers are affected, the recovery options and who decides.
6. **Manager.** Approve a recovery plan, or **offer the customer a new slot**. The customer accepts or declines on their phone, and every screen updates instantly.

> **Walk-in customers.** A walk-in recorded at the desk has no app login yet. Use **Customers → Give app access** to set an e-mail and temporary password, and the customer immediately sees that visit and car. If the customer registers on their own instead, BaySync links the account to the existing record **only when both e-mail and phone number match**, so the history is never duplicated or exposed to someone who only knows an e-mail address.

---

## Key features

### Disruption handling (7 types)
- Parts delay
- No-show
- Walk-in
- Technician absence or leave
- Job overrun
- Extra work found during inspection
- Vehicle check-in mismatch

Each becomes a case with an owner, an outcome and an audit trail.

### Planning engine
- **Two-speed re-planning:** an instant repair heuristic plus an OR-Tools CP-SAT optimiser.
- **Up to 3 plan options:** minimal change, on-time-first, and keep the current order.
- **Guardian rule gate:** checks skills, certifications, bay capability, overlaps, shifts, breaks, locked work and remaining duration.
- **Monte Carlo ETA stress test:** the on-time probability for each plan.
- **Cross-day recovery:** if nothing works today, it finds the first feasible slot on a later open day, checking technician, bay and vehicle together for the whole visit.
- **Optional auto-apply** of low-risk plans (same technician, same bay, no pickup change), audited and reversible.

### Human control and audit
- Every plan is a versioned schedule, with publish, compare and undo.
- **Three separate decisions:** the leave, the recovery plan and the customer's date change. Automation never decides leave or customer consent.
- **Customer offers with expiring holds:** accept, decline, or ask for another time.

### Role-based apps
| Role | What they can do |
|---|---|
| **Manager** | "What needs my attention?" briefing, live Gantt board, recovery plans, leave decisions, slot offers, customer directory and app access, team settings, billing, messages, metrics |
| **Technician** | My Day, start / pause / finish jobs, photo findings, part issues, leave requests, "Unable to continue now" |
| **Parts counter** | Part requests, delays with dated ETAs, deliveries, stock |
| **Customer** | Booking, live status, extra-work approval, "Chat about this visit", date-change offers, bills and payment |

### AI (Google Gemini) with guardrails
- **Technician:** a photo plus a note becomes an **editable** finding. Ambiguity and photo/note disagreement are flagged, and catalogue items are checked against the real catalogue.
- **Manager:** briefing explanations and natural-language questions. Actions always come from the backend.
- **Customer:** a friendly "Chat about this visit". Any change it suggests needs the customer's explicit confirmation.

Guardrails apply to all three:
- Gemini runs on the **backend only**; the key never reaches the browser.
- Output is structured and validated.
- A number guard stops invented prices or times.
- Stale wording is rejected.
- Every fallback is labelled; a fallback is never shown as an AI answer.

### Real-time and business metrics
- WebSocket updates, plus in-app notifications with a bell and a tappable banner.
- Homepage metrics, each with its definition and denominator:
  - on-time pickups
  - technician utilisation
  - extra-work approval rate
  - approved value per repair order
  - minutes of delay recovered

---

## Architecture

```mermaid
flowchart LR
  subgraph Clients
    M[Manager]:::c
    T[Technician]:::c
    P[Parts counter]:::c
    C[Customer]:::c
  end
  M & T & P & C -->|HTTPS + WebSocket| W[Next.js 15 web app<br/>Vercel]
  W -->|REST /api + WSS /api/ws| A[FastAPI backend<br/>Render · Docker]
  A --> G[Guardian rule gate]
  A --> S[Planner: heuristic + OR-Tools CP-SAT<br/>Monte Carlo risk]
  A --> AI[Google Gemini<br/>wording + photo findings]
  A <--> DB[(PostgreSQL<br/>Supabase)]
  A <--> R[(Redis Streams<br/>Render Key Value)]
  subgraph Workers[In-process workers]
    PL[planner] --- MO[monitor] --- RE[relay] --- NO[notifier]
  end
  A --- Workers
  classDef c fill:#eef,stroke:#88a
```

| Layer | Technology |
|---|---|
| Frontend | Next.js 15, React, TypeScript, Tailwind CSS |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2, Alembic |
| Optimisation | Google OR-Tools CP-SAT, custom heuristics, Monte Carlo simulation |
| AI | Google Gemini API (`generateContent`, JSON-schema output) |
| Data | PostgreSQL (Supabase), Redis Streams (Render Key Value) |
| Real time | WebSockets, persistent notification outbox |
| Hosting | Vercel (web), Render (API, Docker), Supabase (database) |

---

## Repository structure

```
BaySync/
├── apps/
│   ├── api/                  FastAPI backend
│   │   ├── app/
│   │   │   ├── scheduling/   Guardian, heuristic, CP-SAT, risk, dispatch
│   │   │   ├── services/     planning, leave, offers, briefing, AI, billing, metrics …
│   │   │   ├── routers/      manager, technician, parts, customer, recovery, billing …
│   │   │   ├── workers/      planner, monitor, relay, notifier
│   │   │   ├── demo.py       self-initialising demo environment (DEMO_MODE)
│   │   │   └── serve.py      container entry point
│   │   ├── migrations/       Alembic migrations
│   │   └── Dockerfile
│   └── web/                  Next.js frontend (role-based workspaces)
├── deploy/Caddyfile          single-origin gateway for local Docker runs
├── docker-compose.yml        full local stack
├── start.ps1                 one-command local start (Windows)
└── .env.example              configuration template (no secrets)
```

---

## Run it locally

You need **Docker Desktop**. On Windows, run:

```powershell
git clone https://github.com/swatishah946/BaySync.git
cd BaySync
Copy-Item .env.example .env
.\start.ps1 -Practice
```

On macOS or Linux, run:

```bash
git clone https://github.com/swatishah946/BaySync.git && cd BaySync
cp .env.example .env
docker compose up -d --build
docker compose exec -T api python -m app.seed --practice
```

Then open **http://localhost:3000** and sign in as the manager above. Locally, `--practice` also loads a sample day of bookings; add `--starter` for the same empty workshop as the live demo.

---

## Deployment

| Service | Platform | Key settings |
|---|---|---|
| Web | Vercel | Root directory `apps/web`; `PUBLIC_API_URL=https://baysync.onrender.com` |
| API | Render (Docker, root `apps/api`) | Docker Command left empty (the image runs `python -m app.serve`); health check `/api/health` |
| Database | Supabase | Session pooler connection string |
| Redis | Render Key Value | Internal URL |

API environment variables:
- `APP_ENV=production`
- `DATABASE_URL`
- `REDIS_URL`
- `JWT_SECRET`
- `CORS_ORIGINS=https://bay-sync.vercel.app`
- `RUN_WORKERS_IN_API=true`
- `DEMO_MODE=true`
- `DB_POOL_SIZE=3`
- `DB_MAX_OVERFLOW=2`
- `GEMINI_API_KEY` (optional)

**Self-initialising demo (`DEMO_MODE=true`).** On an empty database, the API creates the workshop set-up once: the manager account, technicians, bays, services and parts in stock. It creates no bookings or customers. Every restart keeps all existing data, and a real dealership is never touched. `DEMO_DATA=full` instead loads a complete practice story with bookings.

Secrets live only in the hosting dashboards. They are never in this repository.

---

## Quality

The project has these automated tests:
- **117 backend tests:** scheduling rules, workflows, leave and offers, briefing, AI fallbacks, security, billing, real time, and restart-safe initialisation, and customer accounts. The startup tests use real server processes.
- **Browser end-to-end tests** (Playwright): the multi-role judge flow and the manager–technician–customer leave-and-offer flow.

Security:
- bcrypt password hashing and JWT sessions with role- and dealership-scoped access
- sign-in lockout
- strict CORS
- no secrets in the repository

## Known limitations

- **Free-tier hosting:** the first request after idle time takes about 1 minute, and uploaded photos are not kept after a server restart.
- **Shared demo workshop:** judges share one workshop, so bookings and actions by one judge are visible to others.
- **SMS and e-mail are simulated** through a persisted outbox. In-app notifications are real.

---

## Team Hersheys

| Member | Focus |
|---|---|
| **Swati** | Scheduling engine and cross-day recovery: planner, Guardian rules, slot offers, leave-to-recovery flow |
| **Mragakshi Garg** | AI and role workflows: Gemini integration, manager briefing, technician and customer experiences |
| **Advika** | Deployment, notifications, metrics and integration: hosting, real-time updates, business metrics, end-to-end testing |

Built for the **Tek-Qubit: Women of Impact Hackathon by Tekion**, Theme 1: AI & Automation.
