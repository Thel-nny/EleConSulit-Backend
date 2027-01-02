# EleConSulit Backend

Backend API for **EleConSulit**, an ESP32-S3-CAM and OCR-based system for submeter reading, bill forecasting, and automated tenant billing in Iloilo City rental properties.

This repository contains:

- the **FastAPI** server used by the mobile app, the admin web interface, and the ESP32-S3-CAM devices
- the **database models and migrations** (SQLAlchemy + Alembic) for PostgreSQL / Neon
- accounts and security: sign-in, sign-up with emailed codes, password reset by email or SMS, role-based access
- room join codes (QR), tenant join requests, readings, summaries, bills, and private payment proofs
- meter-display detection and OCR pipeline (RF-DETR, OpenCV, and PaddleOCR)
- planned: **forecasting** (Bayesian degree-day regression) and scheduled billing jobs

The mobile app lives in a separate repository: [EleConSulit-Frontend](https://github.com/Thel-nny/EleConSulit-Frontend).

---

## Table of Contents

1. [Quick Start](#quick-start)
2. [Daily Commands](#daily-commands)
3. [Environment Variables](#environment-variables)
4. [Developer Tools](#developer-tools)
5. [Trying the App Flows Locally](#trying-the-app-flows-locally)
6. [Tech Stack](#tech-stack)
7. [Project Structure](#project-structure)
8. [Database: Local Postgres and Neon](#database-local-postgres-and-neon)
9. [Database Migrations (Alembic)](#database-migrations-alembic)
10. [Running Tests](#running-tests)
11. [OCR Model and Dataset Files](#ocr-model-and-dataset-files)
12. [PaddleOCR Setup (CPU)](#paddleocr-setup-cpu)
13. [Run the OCR Test](#run-the-ocr-test)
14. [Firmware (ESP32-S3-CAM)](#firmware-esp32-s3-cam)
15. [Team Workflow](#team-workflow)
16. [Troubleshooting](#troubleshooting)
17. [Team](#team)

---

## Quick Start

> **First time?** Follow the full step-by-step guide in **[docs/SETUP.md](docs/SETUP.md)**. It explains every step, how to check it worked, and how to fix common errors. The summary below is for people who have done it before.

You need: Git, Python 3.12, Docker Desktop (running), and VS Code. Commands are for **PowerShell**, run from the `EleConSulit-Backend` folder.

```powershell
# 1. Get the code
git clone https://github.com/Thel-nny/EleConSulit-Backend.git
cd EleConSulit-Backend

# 2. Python environment and packages
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt

# 3. Settings: copy the template, then set JWT_SECRET and ADMIN_PASSWORD in .env
copy .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"   # paste the output as JWT_SECRET

# 4. Start Postgres + API + Adminer (leave this terminal running)
docker compose up --build

# 5. In a SECOND terminal (activate .venv again): create tables and demo data
.venv\Scripts\Activate.ps1
alembic upgrade head
python -m app.devtools.seed

# 6. Check
python -m pytest
```

Then open:

| URL                             | What it is                                                                                          |
| ------------------------------- | --------------------------------------------------------------------------------------------------- |
| http://localhost:8000/health    | Should return `{"status":"ok"}`                                                                     |
| http://localhost:8000/health/db | Should return `{"database":"ok"}`                                                                   |
| http://localhost:8000/docs      | Interactive API documentation (Swagger UI)                                                          |
| http://localhost:8080           | Adminer (database browser). System: PostgreSQL, Server: `db`, User/Password/Database: `eleconsulit` |

**Demo accounts** (created by the seed step, local only, `ENVIRONMENT=development`):

| Role     | Email                 | Password              |
| -------- | --------------------- | --------------------- |
| Landlord | `landlord@demo.local` | `demo12345`           |
| Tenant   | `tenant@demo.local`   | `demo12345`           |
| Admin    | your `ADMIN_EMAIL`    | your `ADMIN_PASSWORD` |

---

## Daily Commands

### Start of the day

```powershell
cd <your folder>\EleConSulit-Backend
.venv\Scripts\Activate.ps1
git switch dev                         # or the branch you are working on
git pull                               # get everyone's latest changes
pip install -r requirements-dev.txt    # in case someone added a package
docker compose up -d                   # start db + api + adminer in the background
alembic upgrade head                   # in case someone added a migration
```

Add `--build` to `docker compose up` if `requirements.txt` or the `Dockerfile` changed.

### While working

| Task                                                           | Command                                                             |
| -------------------------------------------------------------- | ------------------------------------------------------------------- |
| See API logs (emailed/texted codes appear here in development) | `docker compose logs -f api`                                        |
| Run all tests                                                  | `python -m pytest`                                                  |
| Run one test file / one test                                   | `python -m pytest tests/test_auth.py` / `python -m pytest -k login` |
| Stop at the first failure, quiet output                        | `python -m pytest -x -q`                                            |
| Recreate demo data (safe to repeat)                            | `python -m app.devtools.seed`                                       |
| Make a test room QR for the app                                | `python -m app.devtools.make_room_qr`                               |
| Check email/SMS sending works                                  | `python -m app.devtools.send_test_code --email you@example.com`     |
| Which migration the database is on                             | `alembic current`                                                   |
| New migration after changing a model                           | `alembic revision --autogenerate -m "short description"`            |
| Apply migrations                                               | `alembic upgrade head`                                              |
| Restart the API container                                      | `docker compose restart api`                                        |
| Run the API without Docker (needs your own database)           | `uvicorn app.main:app --reload --host 0.0.0.0 --port 8000`          |

The API in Docker reloads by itself when you save a `.py` file in `app/`.

### End of the day

```powershell
python -m pytest            # everything green before you commit
git status                  # check what you changed (never .env)
docker compose down         # stop containers; your data is kept
```

`docker compose down -v` also **deletes your local database**. Use it only for a clean start, then repeat `alembic upgrade head` and the seed step.

---

## Environment Variables

All settings live in `.env` (copied from `.env.example`). **Never commit `.env`**; it is in `.gitignore`. Never paste its values in the group chat, an issue or a screenshot.

They are read by `app/core/config.py`. **Required** ones have no default: the API won't start without them.

### Required

| Variable         | Example                                                                   | What it does                                                                                                                                                             |
| ---------------- | ------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `DATABASE_URL`   | `postgresql+psycopg://eleconsulit:eleconsulit@localhost:5432/eleconsulit` | Database connection. Keep `localhost` for alembic, seed and pytest; Docker Compose replaces it inside the `api` container. For Neon, see [below](#setting-up-neon).      |
| `JWT_SECRET`     | long random string                                                        | Signs login tokens, emailed codes and payment-proof links. Generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Changing it signs everyone out. |
| `ADMIN_EMAIL`    | `admin@eleconsulit.local`                                                 | First system administrator, created by `python -m app.devtools.seed`                                                                                                     |
| `ADMIN_PASSWORD` | strong password                                                           | That administrator's password                                                                                                                                            |

### Optional (defaults shown)

| Variable                      | Default                              | What it does                                                                                                                                                                |
| ----------------------------- | ------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `DEMO_LANDLORD_EMAIL`         | `landlord@demo.local`                | Email of the seeded demo landlord (development only)                                                                                                                        |
| `DEMO_TENANT_EMAIL`           | `tenant@demo.local`                  | Email of the seeded demo tenant (development only)                                                                                                                          |
| `ENVIRONMENT`                 | `development`                        | `development`, `staging` or `production`. Demo accounts and `make_room_qr` only work in `development`. Outside it, the API warns at startup if codes would only be printed. |
| `JWT_ALGORITHM`               | `HS256`                              | Token signing algorithm. Leave as is.                                                                                                                                       |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `1440`                               | How long a login lasts (1440 = 1 day)                                                                                                                                       |
| `EMAIL_BACKEND`               | `console`                            | `console` prints emails (sign-up and reset codes) in the API terminal. `smtp` really sends them.                                                                            |
| `SMTP_HOST`                   | _(empty)_                            | Mail server, e.g. `smtp.gmail.com`. Needed when `EMAIL_BACKEND=smtp`.                                                                                                       |
| `SMTP_PORT`                   | `587`                                | `587` for starttls, `465` for ssl                                                                                                                                           |
| `SMTP_SECURITY`               | `starttls`                           | `starttls`, `ssl`, or `none` (local test servers only)                                                                                                                      |
| `SMTP_USER`                   | _(empty)_                            | Mail account login. Needed when `EMAIL_BACKEND=smtp`.                                                                                                                       |
| `SMTP_PASSWORD`               | _(empty)_                            | For Gmail, a 16-letter **App Password** (Google Account → Security → 2-Step Verification → App passwords), not your normal password                                         |
| `EMAIL_FROM`                  | `EleConSulit <no-reply@example.com>` | Sender shown to users. For Gmail, use the same address as `SMTP_USER`.                                                                                                      |
| `SMS_BACKEND`                 | `console`                            | `console` prints texts in the API terminal. `semaphore` sends them through [Semaphore](https://semaphore.co) (Philippine SMS).                                              |
| `SEMAPHORE_API_KEY`           | _(empty)_                            | From your Semaphore dashboard. Needed when `SMS_BACKEND=semaphore`.                                                                                                         |
| `SMS_SENDER_NAME`             | _(empty)_                            | A sender name approved in your Semaphore account; empty uses Semaphore's default                                                                                            |
| `UPLOAD_DIR`                  | `uploads`                            | Folder for uploaded files (payment proofs). Never served publicly. Docker uses `/app/uploads`.                                                                              |
| `OCR_CONFIDENCE_THRESHOLD`    | `60`                                 | Readings below this OCR confidence (0–100) are flagged for review                                                                                                           |
| `BILLING_OVERDUE_OFFSET_DAYS` | _(unset)_                            | Nonnegative days after the due date. Leave unset until approved to disable automatic overdue transitions. Zero marks unpaid bills overdue the next Manila day.              |
| `READING_STALE_AFTER_MINUTES` | `180`                                | After this long, the latest accepted reading is shown as "stale"                                                                                                            |
| `CDD_REFERENCE_TEMP_C`        | `24`                                 | Reference temperature for cooling degree days (forecast)                                                                                                                    |
| `WEATHER_OFFLINE`             | `false`                              | `true` skips Open-Meteo weather calls (work offline)                                                                                                                        |
| `APP_NAME`                    | `EleConSulit API`                    | Title shown on the `/docs` page                                                                                                                                             |

**For local development** you only need to change `JWT_SECRET` and `ADMIN_PASSWORD`. With the `console` defaults, every emailed or texted code appears in `docker compose logs -f api`.

**To really send codes**, set `EMAIL_BACKEND=smtp` (and the `SMTP_*` lines) and/or `SMS_BACKEND=semaphore` (and `SEMAPHORE_API_KEY`), then check with:

```powershell
python -m app.devtools.send_test_code --email you@example.com --mobile 09171234567
```

When you add a new setting:

1. add it to `app/core/config.py`,
2. add it to `.env.example` with a safe example value and a comment,
3. add it to the tables above,
4. tell the team in the group chat.

---

## Developer Tools

All are run from the backend folder with `.venv` active.

| Command                                                         | What it does                                                                                                                                                                                                                                                          |
| --------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `python -m app.devtools.seed`                                   | Creates the admin account. In `development` it also creates the demo landlord and tenant (already email-verified) and a demo boarding house with a room, submeter, a month of readings and a forecast. Safe to run again.                                             |
| `python -m app.devtools.make_room_qr`                           | Development only. Gives the demo "Room 1" a new join code, prints it, and saves `dev-room-qr.png` to scan with the app. Options: `--room "Room 1" --property "Demo Boarding House"`. Needs `pip install "qrcode[pil]"` for the image; the code is printed either way. |
| `python -m app.devtools.send_test_code --email you@example.com` | Sends a test email with your current `.env` settings                                                                                                                                                                                                                  |
| `python -m app.devtools.send_test_code --mobile 09171234567`    | Sends a test SMS with your current `.env` settings                                                                                                                                                                                                                    |

With Docker only (no `.venv`), prefix any of them with `docker compose exec api`, for example `docker compose exec api python -m app.devtools.seed`.

---

## Trying the App Flows Locally

| Flow                        | How                                                                                                                                                                                                                                           |
| --------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Sign in                     | Use a demo account from [Quick Start](#quick-start).                                                                                                                                                                                          |
| Tenant sign-up              | Run `python -m app.devtools.make_room_qr`, then in the app choose Tenant and scan `dev-room-qr.png` (or type the printed code). After sign-up, the 6-digit email code appears in `docker compose logs -f api` (with `EMAIL_BACKEND=console`). |
| Approve the tenant          | Sign in as `landlord@demo.local` and open **Requests**.                                                                                                                                                                                       |
| Forgot password             | Tap **Forgot password?** on sign-in. The reset code appears in the API logs.                                                                                                                                                                  |
| Try the API without the app | Open http://localhost:8000/docs, call `POST /v1/auth/login`, copy `access_token`, click **Authorize**, paste it, then try `GET /v1/me`.                                                                                                       |
| Forecast month-end use      | With a verified account and a unit with accepted readings and property coordinates, call `POST /v1/units/{unit_id}/forecast`.                                                                                                                 |

The forecast response includes month-to-date consumption through yesterday (Manila time), projected use for today through month-end, and a 90% Bayesian prediction interval. Forecasts need at least 14 matched daily consumption and weather observations. Days beyond Open-Meteo's 16-day forecast horizon use the historical mean cooling degree days; `weather_fallback_days` reports how many. The endpoint returns `503` if weather access fails or `WEATHER_OFFLINE=true`.

---

## Tech Stack

| Area               | Tool                                                  |
| ------------------ | ----------------------------------------------------- |
| Language           | Python 3.12                                           |
| Web framework      | FastAPI + Uvicorn                                     |
| Database           | PostgreSQL 16 (local, Docker) / Neon (hosted)         |
| ORM and migrations | SQLAlchemy 2 + Alembic                                |
| Settings           | pydantic-settings (reads `.env`)                      |
| Auth               | JWT (PyJWT) + bcrypt password hashing                 |
| Email / SMS codes  | SMTP (e.g. Gmail) / Semaphore                         |
| OCR                | RF-DETR (meter-display detection), OpenCV + PaddleOCR |
| Forecasting        | pandas, PyMC Bayesian degree-day regression           |
| Weather data       | Open-Meteo API (via httpx)                            |
| Scheduled jobs     | APScheduler (cutoff billing, daily notifications)     |
| Tests              | pytest                                                |
| Containers         | Docker + Docker Compose                               |
| Hosting            | Render (API), Neon (database)                         |
| Firmware           | Arduino framework + PlatformIO                        |

---

## Project Structure

```
EleConSulit-Backend/
├── app/
│   ├── main.py              # Creates the FastAPI app, registers routers, /health endpoints
│   ├── db.py                # SQLAlchemy engine, session, Base, get_db dependency
│   ├── core/
│   │   ├── config.py        # All settings, read from .env
│   │   ├── security.py      # Password hashing and login tokens (JWT)
│   │   ├── deps.py          # Current user and role checks for endpoints
│   │   ├── codes.py         # Join codes and one-time codes
│   │   ├── email.py         # Sends email (console or SMTP)
│   │   ├── sms.py           # Sends SMS (console or Semaphore)
│   │   └── clock.py         # UTC time and Manila calendar days
│   ├── models/              # Database tables: users, properties/rooms, devices, readings, billing, invites, rates, audit
│   ├── schemas/             # Request/response shapes: auth, join, units, bills
│   ├── routers/             # Endpoints: auth, invites (join codes/requests), properties, units, bills
│   ├── services/            # Logic: access rules, accounts, forecasting, summaries, payment proofs
│   └── devtools/            # seed, make_room_qr, send_test_code (development only)
├── migrations/              # Alembic migration scripts (migrations/versions/)
├── alembic.ini              # Alembic configuration
├── tests/                   # pytest tests (in-memory database)
├── docs/SETUP.md            # Step-by-step setup guide for new team members
├── Dockerfile
├── docker-compose.yml       # Local Postgres + API + Adminer
├── requirements.txt         # Runtime packages
├── requirements-dev.txt     # Runtime + test packages
└── .env.example             # Template for your local .env
```

Rules of thumb:

- **Routers** only read the request, call a service, and return a response.
- **Services** hold the logic so it can be tested without HTTP.
- **Who may see what** is decided in `app/services/access.py`, in the database query, never only in the app.
- **Every model must be imported in `app/models/__init__.py`**, otherwise Alembic will not see it.

---

## Database: Local Postgres and Neon

| Environment        | Database                          | Used for                                                         |
| ------------------ | --------------------------------- | ---------------------------------------------------------------- |
| Local development  | Postgres in Docker (`db` service) | Daily coding and testing                                         |
| Shared testing     | Neon branch `dev`                 | Trying migrations and testing with the mobile app on real phones |
| Pilot / production | Neon branch `main`                | The deployed API on Render                                       |

### Setting up Neon

1. Create a project at [console.neon.tech](https://console.neon.tech). Choose the region closest to the Philippines (AWS Asia Pacific, Singapore).
2. The project starts with a `main` branch. Create a `dev` branch from it for testing.
3. Open **Connect**, pick the branch, and copy the connection string.
4. Change the beginning from `postgresql://` to `postgresql+psycopg://` so SQLAlchemy uses psycopg 3. Keep `?sslmode=require` at the end.

Neon gives two connection strings:

- **Pooled** (host contains `-pooler`): use this for the running API.
- **Direct** (no `-pooler`): use this when running Alembic migrations against Neon.

Neon suspends idle databases, so the first request after a pause can take a second or two. The engine uses `pool_pre_ping=True` to recover from dropped connections.

Only the Scrum Master runs migrations or the seed on Neon. Never run them against Neon from your own `.env` unless asked.

---

## Database Migrations (Alembic)

Every change to the database structure goes through Alembic. **Do not create or change tables by hand in Adminer or the Neon console.**

### Typical workflow

```powershell
# 1. Change or add a model in app/models/ (and import it in app/models/__init__.py)

# 2. Generate a migration
alembic revision --autogenerate -m "add num_digits to submeters"

# 3. OPEN the new file in migrations/versions/ and check it.
#    Autogenerate misses some things (renamed columns, data changes, some constraints).

# 4. Apply it
alembic upgrade head

# 5. Commit the model change and the migration file together
```

With Docker only, prefix the commands with `docker compose exec api`, for example
`docker compose exec api alembic upgrade head`.

### Other commands

```powershell
alembic current        # which migration the database is on
alembic history        # list of migrations
alembic downgrade -1   # undo the last migration (local only)
alembic heads          # more than one head = two branches added migrations in parallel
alembic merge heads -m "merge"   # fix multiple heads
```

### Rules

- Never edit a migration that is already merged into `main`. Create a new one.
- Pull the latest `dev` before generating a migration, to avoid two migrations with the same parent.
- Migrations and the model changes that need them go in the same pull request.

---

## Running Tests

```powershell
# Virtual environment active
python -m pytest              # all tests (about 5 minutes)
python -m pytest -x -q        # stop at the first failure
python -m pytest tests/test_privacy.py

# With Docker only
docker compose exec api python -m pytest
```

Tests use their own temporary in-memory database, so they never touch your data, and they need no email or SMS account.

Billing tests must compare the computed bill with a manual computation using the same readings and rate (Definition of Done, Section 3.1.5).

---

## OCR Model and Dataset Files

The trained model and OCR dataset are excluded from Git. Before running the OCR scripts, create these folders in the project root and place the model weights and dataset images at the expected paths:

```text
EleConSulit-Backend/
├── trained-models/
└── ocr-dataset/
```

Obtain the model weights and dataset from the project team. Both folders are listed in `.gitignore`, so their contents will not be committed.

## PaddleOCR Setup (CPU)

Run these commands in the activated project virtual environment:

```powershell
python -m pip install paddleocr
python -m pip install paddlepaddle==3.2.0 -i https://www.paddlepaddle.org.cn/packages/stable/cpu/
python -c "import paddle; print(paddle.__version__)"
```

## Run the OCR Test

With the project virtual environment activated and the model weights and dataset in place, run this from the repository root:

```powershell
python -m scripts.run_ocr
```

The script processes up to the first five images in `ocr-dataset\EleConSulit Meter Display Detect.v1i.yolov8\images\digital` and saves detected crops and processed images under `runs\ocr`. To use the analog dataset instead, change the final directory in `DIGITAL_IMAGES_DIR` in `scripts\run_ocr.py` from `digital` to `analog`.

---

## Firmware (ESP32-S3-CAM)

The firmware is a PlatformIO project in `firmware/`. **It is not in this repository yet**; ask Prince for the current copy until it is committed.

1. Install the PlatformIO extension in VS Code.
2. Open the `firmware/` folder in VS Code.
3. Copy `firmware/src/secrets.example.h` to `firmware/src/secrets.h` and fill in the Wi-Fi details, the API URL, and the device key. `secrets.h` is gitignored.
4. Connect the board with the ESP32-S3-CAM-MB programmer and click **Upload**.

The device captures an image every 30 minutes and uploads it to the backend with its own device key.

---

## Team Workflow

We use Scrum with two-week sprints (see Section 3.1 of the manuscript).

### Branches

- `main` is protected. All changes go through a pull request with at least one review.
- Create one branch per task: `feature/<short-name>`, `fix/<short-name>`, or `chore/<short-name>`.
  Example: `feature/device-upload-endpoint`.

### Commit messages

```
[Type] [Name] Short description
```

Examples:

```
[Feature] [Thelanny] Add device upload endpoint
[Fix] [Prince] Reject readings lower than the previous valid reading
[Docs] [Sean] Update README setup steps
```

### Definition of Done

A task is done when:

1. its acceptance criteria are met,
2. another member reviewed and approved the pull request,
3. it is merged into `main`,
4. it was tested on the target device (real submeter and lighting for hardware/OCR; manual computation match for billing).

---

## Troubleshooting

| Problem                                                                     | Fix                                                                                                                                                                                                    |
| --------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `Field required` … `database_url` / `jwt_secret` / `admin_email` at startup | `.env` is missing or lacks a required setting. Copy `.env.example` to `.env` and fill it in.                                                                                                           |
| `Invalid requirement` during `pip install`                                  | A line in `requirements*.txt` is not a valid requirement. Comments must start with `#`.                                                                                                                |
| `ModuleNotFoundError: app` when running Alembic                             | Run Alembic from the repository root, where `alembic.ini` is.                                                                                                                                          |
| `alembic upgrade head`: `connection refused`                                | The `db` container isn't running (`docker compose up -d`), or `DATABASE_URL` says `db` instead of `localhost`.                                                                                         |
| Autogenerate creates an empty migration                                     | The model is not imported in `app/models/__init__.py`.                                                                                                                                                 |
| `Multiple head revisions`                                                   | Two branches added migrations in parallel. Run `alembic merge heads -m "merge"` (tell the Scrum Master).                                                                                               |
| `port 5432 is already in use`                                               | A local Postgres is running. Stop it, or change the left port in `docker-compose.yml` (for example `"5433:5432"`).                                                                                     |
| Sign-up or reset code never arrives                                         | With `EMAIL_BACKEND=console` it is only printed: run `docker compose logs -f api`. With `smtp`, run `python -m app.devtools.send_test_code --email you@example.com` and read the error.                |
| Gmail: `Username and Password not accepted`                                 | Use a 16-letter App Password, not your Gmail password, and turn on 2-Step Verification.                                                                                                                |
| API startup warns `Code delivery: …`                                        | Email/SMS settings are incomplete for your `ENVIRONMENT`. The warning says which setting is missing.                                                                                                   |
| Login returns 401 for demo accounts                                         | Run `python -m app.devtools.seed`.                                                                                                                                                                     |
| Login returns 429                                                           | Too many wrong passwords for that email. Wait 15 minutes.                                                                                                                                              |
| `make_room_qr`: `Refusing to run`                                           | It only works with `ENVIRONMENT=development`.                                                                                                                                                          |
| PaddleOCR setup or import fails                                             | In the activated project virtual environment, follow [PaddleOCR Setup (CPU)](#paddleocr-setup-cpu) and verify PaddlePaddle with `python -c "import paddle; print(paddle.__version__)"`.                |
| Phone cannot reach the API                                                  | Use your computer's LAN IP (e.g. `http://192.168.1.10:8000`) in the frontend `.env`, not `localhost`. Phone and computer must be on the same Wi-Fi. Allow port 8000 through Windows Defender Firewall. |
| First Neon request is slow                                                  | Normal: Neon wakes from suspend.                                                                                                                                                                       |

---

## Team

| Member                | Scrum Role    | Area                                             |
| --------------------- | ------------- | ------------------------------------------------ |
| Regine Therese Barte  | Product Owner | Requirements, UI design, user acceptance testing |
| Thelanny Maguillano   | Scrum Master  | Server, database, billing logic                  |
| Prince Cedrik Herrera | Developer     | ESP32-S3-CAM hardware, firmware, OCR             |
| Sean Ashton Regalado  | Developer     | Mobile application                               |

Central Philippine University, Department of Software Engineering, Capstone 2026–2027.
