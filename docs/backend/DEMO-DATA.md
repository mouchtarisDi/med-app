# Isolated synthetic demo database

Run from the repository root. The provisioning command is explicit. It is never launched by the API. Select the dedicated Compose file and set demo-specific values in the shell. Use the same values while working with that project.

```powershell
$env:DEMO_POSTGRES_PASSWORD = [guid]::NewGuid().ToString('N')
$env:DEMO_DATABASE_URL = "postgresql+psycopg2://med_demo:$($env:DEMO_POSTGRES_PASSWORD)@db-demo:5432/med_demo"
$env:DEMO_STAFF_PASSWORD = [guid]::NewGuid().ToString('N')
$env:DEMO_SECRET_KEY = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
docker compose --env-file .env.example -p med-dashboard-demo -f docker-compose.demo.yml run --rm --build seed-demo python -m scripts.seed_demo --apply
docker compose --env-file .env.example -p med-dashboard-demo -f docker-compose.demo.yml --profile api up -d --build api-demo
```

The demo API is exposed only on `127.0.0.1:18000`. For local Vite development set `AUTH_PROXY_TARGET=http://127.0.0.1:18000` before starting Vite. Each clinic uses `owner-a@example.com`, `doctor-a@example.com`, `secretary-a@example.com` and `combined-a@example.com` (or replace `-a` with `-b`). All accounts use the password set in `DEMO_STAFF_PASSWORD`. Treat it as a disposable credential.

The seed command accepts only PostgreSQL at `db-demo:5432/med_demo` as `med_demo`. It verifies the connected database, role, and demo-specific server setting before running migrations on that same connection. The database has no host port and uses a temporary filesystem. The seed populates two independent tenants, each with four staff roles/memberships, two doctor profiles, patients, several appointment states and histories, a draft and finalized visit, all settlement states, a reversal and a cancelled charge. Dates are relative to first execution.

A second successful run leaves existing records and dates in place and does not rotate staff passwords. A fresh seed refuses an occupied database without the fixture's marker account. Migrations and first provisioning share one transaction, with an advisory lock across concurrent runs. The seeder performs no destructive reset. Shutting down the disposable project removes its data.

```powershell
docker compose --env-file .env.example -p med-dashboard-demo -f docker-compose.demo.yml --profile api down
```
