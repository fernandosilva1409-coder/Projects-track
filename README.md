# Project Tracker (CSDB & Platbricks)

Small web app to follow up customer projects for **CSDB Multiclient & Kubernetes** and
**Platbricks Health Care Suite**: customers and contacts, contracts (effort, man-day rate,
scope, SharePoint link), CMOs, serial numbers, pre-project steps, PM tasks with
serial/parallel dependencies, invoices and credit notes, files, notes and a full change history.

Stack: Python 3.13, Flask, SQLAlchemy, SQLite (on a Fly.io volume), server-rendered HTML.
No JavaScript build, no external services.

## Features

- **Login** for each colleague; admins manage users (Settings > Users).
- **Customers** with contacts; tick "invoice contact" for the person who receives invoices.
- **Projects** created from a template: pre-project checklist (contract signed, create project
  with the controlling team, upload contract to SharePoint) and the PM task list are copied in.
- **Dependencies**: each task lists the tasks it waits on. Tasks with the same "step" number
  run in parallel. Configure defaults per template in Settings > Project templates
  (per task, or "All in series" / "All in parallel" per phase), and adjust per project.
- **Contracts**: reference, dates, effort (man-days), man-day rate or fixed price, scope,
  payment terms, SharePoint link. Contract value = fixed price or effort x rate.
- **Sales handovers**: Sales fills in the customer (existing or new), product, contract terms
  (effort, rate or fixed price, payment terms, period, scope), key contacts, sites/CMOs,
  commitments and risks, and uploads the contract. The contract is **approved internally** before
  it goes to the customer: draft -> waiting for approval -> approved (or changes requested) ->
  sent to customer -> signed -> handed over. Approvers are users with "Can approve contracts"
  ticked in Users; whoever submits cannot approve their own contract. While waiting or approved,
  the handover is locked (reopen it to change it, which needs a new approval). Handing over
  creates the project from the template with the contract, the files and a note with the info.
- **Invoices & credit notes** per project with status (planned, to issue, issued, sent, paid,
  cancelled); credit notes link to the invoice they correct. Project totals show invoiced,
  credited, net, paid and remaining to invoice. The Invoices page filters and exports CSV.
- **Dashboard**: open projects with progress and next steps, my tasks, ready-to-start tasks,
  overdue/blocked tasks, invoices to issue in the next 14 days and unpaid invoices.
- **History**: every create/update/delete is logged with user, time and old/new values.
  Deleted records stay in the history. Projects are closed rather than deleted.
- **Files** per project (contract copy, documentation) and **notes** for meeting follow-up.
- **Backup**: admins can download the whole database from Settings.
- **CATS review** (menu "CATS review"): each person uploads their PFM/CATS export (.xlsx, or a
  .csv in the same layout), sees hours by category (billable, non-billable, internal, vacation,
  other), moves flagged entries to the right order or keeps them, and exports the corrected CSV
  for the SAP import (`;` separator, `yyyy/mm/dd` dates, dot decimals). An entry is flagged when
  its order is disabled, or when it is customer work classified as non-billable or other.
  The **Orders catalog** is shared: every order seen in an upload is added and marked "new"
  until someone reviews it; a category set there wins over the keyword rules. Admins set
  min/max hours (and % per category) for the team, and per person in **CATS admin**, which also
  shows who uploads every week. **Team trend** shows the billable % per person and period,
  saved at each export. Entries are visible only to their owner and admins, and are not in the
  History. A catalog project whose code equals a customer's "CATS number" links to that
  customer. Classification and CSV rules are in `app/cats.py`, ported from the earlier
  standalone `cats_review` app: keep them identical unless checked against a real export.

## MCP server (read-only data export)

`POST /mcp` is a read-only [MCP](https://modelcontextprotocol.io) server (Streamable HTTP, stateless JSON).
Admins create and revoke API keys in **Administration > MCP / API access**; clients send
`Authorization: Bearer <key>`. Only a SHA-256 hash of each key is stored. Tools: `get_overview`,
`list_customers`, `get_customer`, `list_projects`, `get_project`, `list_tasks`, `list_invoices`,
`budget_overview`, `list_handovers`, `get_history`, `list_users`. Code: `app/mcp_server.py`.

In Claude: Settings > Connectors > Add custom connector, URL `https://<app>.fly.dev/mcp`, request header
`Authorization` = `Bearer <key>`.

## Run locally

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
export FLASK_APP=app:create_app
flask db upgrade
ADMIN_USERNAME=admin ADMIN_PASSWORD='choose-a-password' flask seed
flask run   # http://127.0.0.1:5000
pytest      # tests
```

## Deploy to Fly.io

One-time setup (needs a Fly.io account and `flyctl`, https://fly.io/docs/flyctl/install/):

```bash
fly auth login
fly launch --no-deploy --copy-config --name <your-app-name> --region mad
fly volumes create tracker_data --size 1 --region mad
fly secrets set SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')" \
                ADMIN_USERNAME=fernando ADMIN_PASSWORD='choose-a-strong-password' ADMIN_NAME='Fernando'
fly deploy
```

The admin is created on first boot only (when there are no users). If you skip the secrets,
the app still starts: it creates its own `SECRET_KEY` on the volume and an `admin` user with a
random password printed once in `fly logs`. Log in, then add
Antonio and Jose in Settings > Users and remove `ADMIN_PASSWORD` with `fly secrets unset ADMIN_PASSWORD`.

Later deploys: `fly deploy`. Database migrations run automatically on boot (`start.sh`).

**Notes**
- Keep exactly **one machine**: the database is a SQLite file on the volume. Fly may create
  two machines on first deploy; run `fly scale count 1` if so.
- The machine stops when idle and starts on the next request (first page takes a few seconds).
  Set `min_machines_running = 1` in `fly.toml` to keep it always on.
- Fly takes daily volume snapshots (kept 14 days, see `fly.toml`). The Settings page also
  offers a manual database download.
- To deploy automatically from GitHub, add a `FLY_API_TOKEN` secret (`fly tokens create deploy`)
  and use the workflow in `.github/workflows/fly-deploy.yml`.

## Changing the data model

Edit `app/models.py`, then:

```bash
flask db migrate -m "describe the change"
flask db upgrade
```

Commit the new file in `migrations/versions/`.
