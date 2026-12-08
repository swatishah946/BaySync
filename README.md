# BaySync

**Appointment scheduling and workshop recovery for automotive dealerships**

**Team Hersheys** · Mragakshi Garg, Advika Tiwari and Swati Shah  
**Tekion Tek-Qubit: Women of Impact 2026** · Theme 1 — AI & Automation

[Open the BaySync application](https://bay-sync.vercel.app/) · [Check API and worker health](https://baysync.onrender.com/api/health)

## Project Demo

**[Demo Video](https://drive.google.com/file/d/17lp8BIG7QVGSN2GXXimMUnLhL2O2_VYL/view)**

## The problem

A dealership may start the day with every technician and bay assigned. Then a technician requests leave, a replacement part arrives late, or an inspection reveals an additional repair. Moving one job can affect several vehicles and the pickup times already communicated to customers.

For example, a technician may have a free hour but lack the certification for EV diagnostics. A qualified technician may be available tomorrow morning while the EV bay is already occupied. The manager needs to know **which repair can move, whose pickup changes, and what the customer can realistically be offered**.

## Our solution

BaySync connects the service manager, technicians, parts counter and customers through one published workshop schedule. Each role reports the facts it knows. The parts counter updates a delivery ETA, a technician records progress, and a customer responds to a quote or slot offer.

The planner uses those facts to evaluate recovery options. For example, if Priya’s leave affects Arjun’s oil service and Neha’s EV diagnostics, the two visits need different decisions. Arjun’s car may move to another qualified technician today. Neha may need a later slot when both an EV-certified technician and an EV bay are available. The manager sees the effect on each customer before publishing a change.

BaySync uses real server time and displays the workshop calendar in the dealership’s local time zone.

## Key Features

1. **Automatic workshop replanning.** When a technician finishes early, a customer misses an appointment, or a part is delayed, BaySync identifies the affected visits and evaluates how the workshop can recover.
2. **Skill- and bay-based scheduling.** The planner checks technician skills, certifications, bay equipment, shift timings, breaks, part availability and the full duration of the repair.
3. **Next-day scheduling and customer offers.** When a job cannot fit today, the manager can offer a feasible slot on a later working day. The customer can accept, decline or request another time.
4. **Manager review and approval.** The manager can review the affected customers and vehicles, compare pickup times, edit a draft, validate it and publish the revised schedule.
5. **Live workshop board and technician calendars.** Managers view work by technician or bay. Technicians can select a service date to see today’s jobs and upcoming assignments.
6. **Technician leave approval.** A technician can request leave. The manager reviews which jobs would be affected before deciding, and approved leave feeds into recovery planning.
7. **Parts inventory and delivery tracking.** Staff can reserve, issue and receive stock, compare supplier alternatives, and record an updated delivery **date and time** when a part is delayed.
8. **Photo evidence and digital quote approval.** A technician can document extra work discovered during a repair. The customer reviews the finding, photo and additional cost before deciding. Approved work feeds back into planning.
9. **Customer booking and service tracking.** Customers can book service, follow the progress of a specific visit, check their pickup estimate, message the service desk and view their bill.
10. **Role-specific Gemini assistance.** Managers get a briefing on decisions requiring attention, technicians get help explaining inspection findings, and customers can ask questions about their selected visit.
11. **In-app notifications.** The relevant users receive updates about approval requests, schedule changes and revised pickups.
12. **Schedule history and impact measurement.** Managers can trace published decisions and compare on-time pickups, delays and jobs moved in a workshop simulation.

## User flows

| Role | Typical flow |
|---|---|
| **Service manager** | Open the briefing → inspect a disruption → compare feasible options → approve or edit a plan → publish → review affected pickups. |
| **Technician** | Open the work calendar → select an assigned vehicle → start work → report progress, a delay or an additional finding → complete the job. |
| **Parts counter** | Open a job’s part request → check stock and suppliers → reserve, issue or receive the part → update its ETA if delayed. |
| **Customer** | Book a service → track the visit → review a quote or revised slot → respond → receive pickup updates and view the bill. |

## How the scheduling engine works

1. **Record the workshop event.** A staff action or background monitor records a change and links it to the affected work.
2. **Check feasibility.** The planner considers qualifications, bay capabilities, job duration, dependencies, shifts, breaks, existing assignments and parts readiness.
3. **Compare recovery options.** Scheduling heuristics and Google OR-Tools CP-SAT generate candidate plans. The manager can inspect trade-offs such as protecting pickup commitments, moving fewer existing jobs or completing more work.
4. **Handle unavailable capacity.** If a suitable same-day assignment is unavailable, BaySync can look for a later working day. If a prerequisite is unknown, such as an unconfirmed parts ETA, the case identifies the next action before a slot is promised.
5. **Approve and publish.** An independent schedule validator checks the draft. Versioned publication helps detect stale approvals and keeps a record of the decision.

**Where AI fits.** Gemini helps people interpret workshop information. The scheduling engine calculates assignments, the validator checks the rules, and the manager reviews the operational decision. The interface identifies fallback responses when live Gemini assistance is unavailable.

## Architecture

```mermaid
%%{init: {
  "theme": "base",
  "themeVariables": {
    "background": "#0D1117",
    "primaryColor": "#1E293B",
    "primaryTextColor": "#FFFFFF",
    "primaryBorderColor": "#64748B",
    "lineColor": "#94A3B8",
    "clusterBkg": "#111827",
    "clusterBorder": "#64748B",
    "edgeLabelBackground": "#1F2937",
    "fontFamily": "Inter, Arial, sans-serif"
  },
  "flowchart": {
    "curve": "basis",
    "nodeSpacing": 35,
    "rankSpacing": 50,
    "htmlLabels": true
  }
}}%%

flowchart LR

  subgraph Clients["CLIENT WORKSPACES"]
    direction TB
    M["Manager"]
    T["Technician"]
    P["Parts Counter"]
    C["Customer"]
  end

  W["Next.js 15 Web App<br/>Vercel"]
  A["FastAPI Backend<br/>Render · Docker"]

  M & T & P & C -->|"HTTPS + WebSocket"| W
  W -->|"REST /api + WSS /api/ws"| A

  A --> G["Guardian<br/>Rule Validation"]
  A --> S["Planner<br/>Heuristics + OR-Tools CP-SAT<br/>Monte Carlo Risk"]
  A --> AI["Google Gemini<br/>Wording + Photo Findings"]

  A <--> DB[("PostgreSQL<br/>Supabase")]
  A <--> R[("Redis Streams<br/>Render Key Value")]

  subgraph Workers["BACKGROUND WORKERS"]
    direction LR
    PL["Planner"]
    MO["Monitor"]
    RE["Relay"]
    NO["Notifier"]
    PL --- MO --- RE --- NO
  end

  A --- Workers

  classDef client fill:#334155,stroke:#94A3B8,color:#FFFFFF,stroke-width:1.5px
  classDef frontend fill:#6D28D9,stroke:#A78BFA,color:#FFFFFF,stroke-width:2px
  classDef backend fill:#0F766E,stroke:#5EEAD4,color:#FFFFFF,stroke-width:2px
  classDef guardian fill:#92400E,stroke:#FBBF24,color:#FFFFFF,stroke-width:2px
  classDef planner fill:#075985,stroke:#38BDF8,color:#FFFFFF,stroke-width:2px
  classDef ai fill:#9D174D,stroke:#F9A8D4,color:#FFFFFF,stroke-width:2px
  classDef database fill:#166534,stroke:#86EFAC,color:#FFFFFF,stroke-width:2px
  classDef redis fill:#9A3412,stroke:#FDBA74,color:#FFFFFF,stroke-width:2px
  classDef worker fill:#374151,stroke:#9CA3AF,color:#FFFFFF,stroke-width:1.5px

  class M,T,P,C client
  class W frontend
  class A backend
  class G guardian
  class S planner
  class AI ai
  class DB database
  class R redis
  class PL,MO,RE,NO worker

  style Clients fill:#111827,stroke:#64748B,color:#FFFFFF,stroke-width:1.5px
  style Workers fill:#111827,stroke:#64748B,color:#FFFFFF,stroke-width:1.5px
```


---

## Technology stack

| Component | Technology | Purpose |
|---|---|---|
| Frontend | Next.js and React | Public website and four role-specific workspaces |
| Backend | Python and FastAPI | Authentication, workshop operations, recovery and publication APIs |
| Scheduling | Google OR-Tools CP-SAT and scheduling heuristics | Resource allocation and recovery-plan generation |
| Database | PostgreSQL, SQLAlchemy and Alembic | Persistent workshop records, schedule versions and migrations |
| Live updates | Redis, WebSockets and background workers | Event processing, disruption monitoring and notifications |
| AI assistance | Google Gemini API | Manager briefings, technician findings and customer visit explanations |
| Deployment | Docker, Vercel, Render and Supabase PostgreSQL | Local setup, hosted frontend, backend processing and persistent data |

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

## Run locally on Windows

Start Docker Desktop and wait for its Linux engine to be ready. Extract the project ZIP and open the folder containing `start.ps1` and `docker-compose.yml` in VS Code. Run the following in the PowerShell terminal:

```powershell
docker version
docker compose version
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\start.ps1 -Practice
```

Open the address printed by the launcher. The default is `http://localhost:3000`. The launcher also prints the service date populated with fictional workshop data.

### Local practice accounts

| Role | Email | Password |
|---|---|---|
| Manager | `manager@demo.tekqubit.in` | `Manager@123` |
| Technician | `priya@demo.tekqubit.in` | `Tech@123` |
| Parts counter | `parts@demo.tekqubit.in` | `Parts@123` |

These credentials belong to the fictional practice workshop. For the hosted demonstration, use the judging accounts supplied with the submission.

### Useful commands

```powershell
# Check the local API and background workers
.\start.ps1 -Status

# Inspect recent backend and worker logs
docker compose logs --tail 100 api worker

# Stop the application and keep its local database
.\start.ps1 -Stop
```


## Interpreting the impact dashboard

**Impact & History** compares static scheduling with recovery-enabled scheduling on the same simulated workload. Read **on-time pickups** alongside **jobs moved**: one plan may keep more pickup promises while requiring more technicians to change their day. The displayed figures describe the selected simulation run.
