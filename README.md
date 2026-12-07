# BaySync: Appointment & Dispatch Orchestrator (release 1.3.0)

Team Hersheys · Tekion Tek-Qubit Theme 1 (AI & Automation). A dealership service platform where technicians, the parts counter, customers and monitors report what happens; the platform turns each fact into a **case** with a clear outcome (a validated recommendation, "keep the current schedule" with a reason, or a named owner and next action), and the service manager approves every schedule change. It always runs on **real server time**.

**The question it answers:** what changed, which customers are affected, what we can realistically do, who decides, and how we know it is resolved.

**New in 1.3:**
- The manager's **"What needs my attention?"** briefing.
- Technician **leave requests** and **"Unable to continue now"**, with manager approval.
- **Cross-day recovery offers**: the customer accepts, declines or asks for another time on their phone.
- **Google Gemini** for technician photo findings, customer chat and briefing wording. It is backend-only and every fallback is labelled.
- Business metrics with definitions.
- A bell and banner for notifications.
- **One public origin** through a gateway, ready for an HTTPS tunnel.

Guides: [DEPLOYMENT_AND_JUDGE_GUIDE.md](DEPLOYMENT_AND_JUDGE_GUIDE.md) · [AI_AND_NOTIFICATIONS_SETUP.md](AI_AND_NOTIFICATIONS_SETUP.md) · [TEAM_GITHUB_WORKFLOW.md](TEAM_GITHUB_WORKFLOW.md) · [PPT_DEMO_AND_TEST_REPORT.md](PPT_DEMO_AND_TEST_REPORT.md)

## 1. Start it (Windows PowerShell + Docker Desktop)

1. Install and start **Docker Desktop**.
2. Unzip `BaySync_Final.zip`, for example to `C:\BaySync`.
3. Open **PowerShell** in that folder and run:

```powershell
cd C:\BaySync
Set-ExecutionPolicy -Scope Process Bypass      # allows the launcher for this window only
.\start.ps1 -Practice                          # first run on a laptop for judging/practice
```

- `-Practice` loads **fictional practice data** (a dealership, 4 technicians, 4 bays, 12 visits, plus the Priya leave story). It loads only into an empty database and never overwrites a real dealership. `-Sandbox judge2` adds another isolated practice workshop.
- For a real installation run `.\start.ps1` without `-Practice`; it asks once for the **first manager's email and password**.
- The launcher creates `.env`, checks for occupied ports, runs migrations, and prints the web URL, API health and **worker status**.

Open **http://localhost:3000**. Other commands: `.\start.ps1 -Status`, `.\start.ps1 -Stop` (data kept). Data is never deleted by the launcher; only `docker compose down -v` deletes the database.

macOS/Linux: `cp .env.example .env && docker compose up -d --build`, then `docker compose exec api python -m app.seed --practice` (optional).

## 2. Sign in

Practice data (fictional) — printed by the practice command, never shown on the website:

| Role | Email | Password |
|---|---|---|
| Service manager (Anita) | manager@demo.tekqubit.in | Manager@123 |
| Parts counter (Ravi) | parts@demo.tekqubit.in | Parts@123 |
| Technicians | mike@ / sara@ / tom@ / priya@demo.tekqubit.in | Tech@123 |
| Customers | neha@ / kavya@ / kabir@ / dev@ … @demo.tekqubit.in | Customer@123 |

**Where the practice day lands:** launched between 09:00 and 11:40 (Mon–Sat, India time), the practice story starts *now* (cars have arrived, one job is in progress, a parts delivery is due). At any other time (evening, night, Sunday) the full workload is booked for the **next open day**: open it with the **Next day ›** button in the date bar. Planning, parts delays, absences, quotes and bookings all work on that date; arrival/no-show/overrun monitoring happens on the day itself. Re-run `docker compose exec api python -m app.seed --practice --replace` in the morning for the live story.

## 3. First booking (customer)

1. Homepage → **Book a service** (or **Create an account** first).
2. Choose vehicle, services, a real date and an available time (slots respect opening hours, qualified technicians and bay capacity; Sundays are closed by default), say whether you will **wait on site** or **drop off**, confirm.
3. **Track my service** shows the visit, its stage, the published pickup estimate, any quote to approve, messages and bills. **Ask about my service** answers questions about your own visit.

## 4. Set up a real dealership (manager)

**Team & Bays**: dealership name, address, phone, email and **opening hours** (shown on the homepage, used for bookings); technicians (skills 1–5, certifications, shift, break); bays (capabilities: lift, alignment, ev…); staff accounts (manager, parts); leave. **Parts**: stock and supplier offers. The service catalogue and part prices start from a starter list.

## 5. What is where

| Folder | Contents |
|---|---|
| `apps/api` | FastAPI + PostgreSQL + Redis. Planner (OR-Tools CP-SAT + heuristics), independent Guardian validator, workers (planner, monitor, outbox relay, notifier) |
| `apps/web` | Next.js app: public homepage and four role dashboards |
| `start.ps1` | Windows launcher |
| `samples/registration` | Synthetic registration certificates (PDF) for check-in practice |
| `tests/e2e/smoke.py`, `scripts/` | Browser test and scenario scripts (**test harness only**, see HOW_TO_RUN) |

Read next: **HOW_TO_RUN.md** (setup, deployment, diagnostics), **DEMO_GUIDE.md** (5-minute judge walkthrough), **CHANGELOG.md**, **TEST_REPORT.md** (what was actually run), **EXPLANATION.md** (design).
