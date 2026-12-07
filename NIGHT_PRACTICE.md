# Night practice on Windows

Extract the full BaySync archive and open the folder containing docker-compose.yml. Copy your existing local configuration here, or run `if (!(Test-Path .env)) { Copy-Item .env.example .env }` for local practice. Docker Desktop must be running. Open PowerShell in this folder and run:

    Set-ExecutionPolicy -Scope Process Bypass
    .\night-practice.ps1

Open http://localhost:3100. Use separate browsers or private windows for different roles. All accounts and full-day shifts below are fictional practice data.

| Login | Password | What to try |
|---|---|---|
| manager@night.example | Manager@123 | Open the board on the printed date. Review leave and inspect recovery options by customer and vehicle. |
| priya@night.example | Tech@123 | Check My Day or request planned leave covering the two bookings. If both are today, report an emergency and set the expected return late enough to affect both visits. |
| mike@night.example | Tech@123 | Open the active Honda City inspection, report a finding with a photo, or finish early. |
| neha@night.example | Customer@123 | Ask about pickup, select between visits, and review a slot offer once the manager sends one. |
| arjun@night.example | Customer@123 | Follow the Swift inspection and changes to its pickup. |
| parts@night.example | Parts@123 | Inspect stock and respond to parts requests. |

The fixture uses real India time, all seven days, with both technicians and three bays available 00:00–24:00. The first start creates the schedule relative to now. The script prints the date and start time of Priya's appointments. Mike can do brake inspections. Only Priya holds the EV qualification. Check the available options after her leave; if she returns before closing, a later same-day option can be valid.

Appointments stay on their service date. Near midnight the two upcoming bookings move together to 12:15 AM on the next day if they cannot both fit today. The last four minutes before midnight omit the active inspection. A separate later visit gives Neha two open visits to test the chat picker. This is a practice snapshot, not a daily recurring schedule. Start again preserves progress. To regenerate relative to a later real time, reset and start again.

    .\night-practice.ps1 -Action Stop

Stop keeps night progress. To delete the night project containers, database and uploads, run the following and type NIGHT. This action targets only the separate tekqubit-night Compose project.

    .\night-practice.ps1 -Action Reset

For your normal workshop, use your original localhost port (usually 3000) and existing login. Start it with .\start.ps1 if needed. No reset of the normal database is needed. Rebuild the normal web, API and worker if you want the included customer-chat and recovery UI changes there too:

    docker compose up -d --build api worker web gateway

The night instance binds its gateway to this computer on port 3100 and uses your local .env for provider settings. AI can use fallback if live Gemini access is unavailable. No live credentials are included here.
