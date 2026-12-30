# 🎫 HelpDesk

**Raise a ticket, get matched with a technician, follow it until it's fixed.**

![Python](https://img.shields.io/badge/Python-3.10+-3776AB?logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-3-000000?logo=flask)
![SQLite](https://img.shields.io/badge/SQLite-database-003B57?logo=sqlite&logoColor=white)

An IT service desk web app with separate workspaces for users, technicians and administrators.

## How a ticket flows

```mermaid
flowchart LR
    A[📝 Raised] --> B[🔁 Assigned by round robin]
    B --> C[🔧 In progress]
    C <--> D[⏳ Waiting]
    C --> E[✅ Resolved]
    D --> E
    E --> F[⭐ Rated]
    E -. reopen .-> B
```

## Features

| 👤 Users | 🧑‍🔧 Technicians | 🛡️ Admins |
|---|---|---|
| Register and raise tickets | See assigned tickets | Manage technicians and organizations |
| Track progress and history | Move cards on a drag-and-drop board | See the whole queue and reassign |
| Message the technician | Reply on the ticket | View workload and category charts |
| Reopen or rate a fix | Get due-time and late flags | Allocate resources |

Also: dark mode, quick-fix suggestions while typing, and a limit on repeated sign-in attempts.

### Response targets

| Priority | Due within |
|---|---|
| 🔴 Urgent | 4 hours |
| 🟠 High | 8 hours |
| 🔵 Medium | 24 hours |
| ⚪ Low | 72 hours |

## Run it locally

```bash
git clone https://github.com/Sujal860/helpdesk.git
cd helpdesk
python -m venv venv
venv\Scripts\activate        # macOS/Linux: source venv/bin/activate
python -m pip install -r requirements.txt
copy .env.example .env       # macOS/Linux: cp .env.example .env
python app.py
```

Open `http://127.0.0.1:5000`. Sign in as admin with the `ADMIN_PASSWORD` from `.env`, then add a technician.

## Deploy on Railway

1. Create a project from this repo and add a volume mounted at `/data`.
2. Set `APP_ENV=production`, `SECRET_KEY`, `ADMIN_PASSWORD`, `COOKIE_SECURE=1` and `SQLITE_PATH=/data/helpdesk.db`.
3. Generate a domain.

## Project layout

```
app.py          routes and ticket logic
features.py     board, comments, due times, reopen, login limit
database.py     SQLite/MySQL access
templates/      pages
static/         styles and scripts
```

## Roadmap

- [ ] Password reset and email verification
- [ ] Screenshot attachments
- [ ] Notifications
- [ ] Automated tests
