# EleConSulit Backend

Backend API for **EleConSulit**, an ESP32-S3-CAM and OCR-based system for submeter reading, bill forecasting, and automated tenant billing in Iloilo City rental properties.

This repository contains:

- the **FastAPI** server used by the mobile app, the admin web interface, and the ESP32-S3-CAM devices
- the **OCR pipeline** (OpenCV + PaddleOCR) that turns meter images into kWh readings
- the **forecasting** (Bayesian degree-day regression) and **billing** logic
- the **database migrations** (Alembic) for PostgreSQL / Neon
- the **ESP32-S3-CAM firmware** (PlatformIO, in `firmware/`)

The mobile app lives in a separate repository: [EleConSulit-Frontend](https://github.com/Thel-nny/EleConSulit-Frontend).

---

## Table of Contents

1. [Tech Stack](#tech-stack)
2. [Project Structure](#project-structure)
3. [Prerequisites](#prerequisites)
4. [Getting Started (Docker, recommended)](#getting-started-docker-recommended)
5. [Getting Started (without Docker)](#getting-started-without-docker)
   - [PaddleOCR setup (CPU)](#paddleocr-setup-cpu)
   - [Run the OCR test](#run-the-ocr-test)
6. [Environment Variables](#environment-variables)
7. [Database: Local Postgres and Neon](#database-local-postgres-and-neon)
8. [Database Migrations (Alembic)](#database-migrations-alembic)
9. [Running Tests](#running-tests)
10. [Firmware (ESP32-S3-CAM)](#firmware-esp32-s3-cam)
11. [Team Workflow](#team-workflow)
12. [Troubleshooting](#troubleshooting)
13. [Team](#team)

---

## Tech Stack

| Area               | Tool                                              |
| ------------------ | ------------------------------------------------- |
| Language           | Python 3.12                                       |
| Web framework      | FastAPI + Uvicorn                                 |
| Database           | PostgreSQL 16 (local, Docker) / Neon (hosted)     |
| ORM and migrations | SQLAlchemy 2 + Alembic                            |
| Settings           | pydantic-settings (reads `.env`)                  |
| Auth               | JWT (PyJWT) + bcrypt password hashing             |
| OCR                | OpenCV (preprocessing) + PaddleOCR                |
| Forecasting        | NumPy / pandas, Bayesian degree-day regression    |
| Weather data       | Open-Meteo API (via httpx)                        |
| Scheduled jobs     | APScheduler (cutoff billing, daily notifications) |
| Tests              | pytest                                            |
| Containers         | Docker + Docker Compose                           |
| Hosting            | Render (API), Neon (database)                     |
| Firmware           | Arduino framework + PlatformIO                    |

---

## Project Structure

```
EleConSulit-Backend/
├── app/
│   ├── main.py              # FastAPI app: creates the app and registers routers
│   ├── db.py                # SQLAlchemy engine, session, Base, get_db dependency
│   ├── core/
│   │   ├── config.py        # Settings loaded from environment variables
│   │   └── security.py      # Password hashing and JWT helpers
│   ├── models/              # SQLAlchemy models, one file per area (users, readings, billing ...)
│   ├── schemas/             # Pydantic request/response models
│   ├── routers/             # API endpoints grouped by feature (auth, devices, readings, bills ...)
│   ├── services/            # Business logic: OCR, validation, forecasting, billing
│   └── devtools/            # Seed data and helper scripts for development only
├── migrations/              # Alembic migration scripts
├── alembic.ini              # Alembic configuration
├── tests/                   # pytest tests
├── firmware/                # ESP32-S3-CAM PlatformIO project
├── docs/                    # Diagrams (ERD, architecture) and technical notes
├── Dockerfile
├── docker-compose.yml       # Local Postgres + API + Adminer
├── requirements.txt         # Runtime dependencies
├── requirements-dev.txt     # Test and development dependencies
└── .env.example             # Template for your local .env
```

Rules of thumb:

- **Routers** only read the request, call a service, and return a response.
- **Services** hold the logic (OCR, the four reading-validation rules, billing math, forecasting) so it can be tested without HTTP.
- **Every model must be imported in `app/models/__init__.py`**, otherwise Alembic will not see it.

---

## Prerequisites

Install these once:

- [Git](https://git-scm.com/)
- [Docker Desktop](https://www.docker.com/products/docker-desktop/) (recommended path)
- [Python 3.12](https://www.python.org/downloads/) (needed for the non-Docker path and for running Alembic locally)
- PaddleOCR and PaddlePaddle (CPU setup instructions below)
- [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki) (only if using the legacy Tesseract OCR path)
- [VS Code](https://code.visualstudio.com/) with the Python and PlatformIO extensions (PlatformIO only if you work on firmware)

---

## Getting Started (Docker, recommended)

Docker runs Postgres, the API, and Adminer (a database browser) with one command, so every team member has the same setup.

```powershell
# 1. Clone the repository
git clone https://github.com/Thel-nny/EleConSulit-Backend.git
cd EleConSulit-Backend

# 2. Create your local environment file and fill in the values
copy .env.example .env

# 3. Build and start the containers
docker compose up --build

# 4. In a second terminal, create the database tables
docker compose exec api alembic upgrade head
```

Then open:

| URL                          | What it is                                                                       |
| ---------------------------- | -------------------------------------------------------------------------------- |
| http://localhost:8000/health | Should return `{"status": "ok"}`                                                 |
| http://localhost:8000/docs   | Interactive API documentation (Swagger UI)                                       |
| http://localhost:8080        | Adminer. System: PostgreSQL, Server: `db`, User/Password/Database: `eleconsulit` |

Code in `app/` reloads automatically while the containers are running.

Useful commands:

```powershell
docker compose up -d          # start in the background
docker compose logs -f api    # follow API logs
docker compose down           # stop containers (data is kept)
docker compose down -v        # stop and DELETE the local database
docker compose up --build     # rebuild after changing requirements.txt or the Dockerfile
```

---

## Getting Started (without Docker)

Use this if Docker is too heavy for your laptop. You will need a Postgres database: either install Postgres locally or use your own Neon branch (see [Database](#database-local-postgres-and-neon)).

```powershell
# 1. Create and activate a virtual environment
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements-dev.txt

# 3. Create your .env and set DATABASE_URL to your database
copy .env.example .env

# 4. Create the tables
alembic upgrade head

# 5. Run the API
uvicorn app.main:app --reload
```

If PowerShell blocks `Activate.ps1`, run once:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

### OCR model and dataset files

The trained model and OCR dataset are excluded from Git. Before running the OCR scripts, create these folders in the project root and place the model weights and dataset images at the expected paths:

```text
EleConSulit-Backend/
├── trained-models/
└── ocr-dataset/
```

Obtain the model weights and dataset from the project team. Both folders are listed in `.gitignore`, so their contents will not be committed.

### PaddleOCR setup (CPU)

Run these commands in the activated project virtual environment:

```powershell
python -m pip install paddleocr
python -m pip install paddlepaddle==3.2.0 -i https://www.paddlepaddle.org.cn/packages/stable/cpu/
python -c "import paddle; print(paddle.__version__)"
```

### Run the OCR test

With the project virtual environment activated and the model weights and dataset in place, run this from the repository root:

```powershell
python -m scripts.test_ocr
```

The script tests the first five images in `ocr-dataset\EleConSulit Meter Display Detect.v1i.yolov8\images\digital` and saves detected crops and processed images under `runs\ocr`. You can change digital to analog in the path to test the analog dataset.

---

## Environment Variables

Copy `.env.example` to `.env`. **Never commit `.env`.** It is already in `.gitignore`.

| Variable                   | Example                                                  | Description                                                                                      |
| -------------------------- | -------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `DATABASE_URL`             | `postgresql+psycopg://user:pass@host/db?sslmode=require` | Database connection. Docker Compose overrides this with the local `db` container.                |
| `JWT_SECRET`               | long random string                                       | Signs login tokens. Generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `ADMIN_EMAIL`              | `admin@eleconsulit.local`                                | First system administrator account, created on startup if missing                                |
| `ADMIN_PASSWORD`           | strong password                                          | Password of that admin account                                                                   |
| `OCR_CONFIDENCE_THRESHOLD` | `60`                                                     | Readings below this OCR confidence are flagged for review (validation rule 4)                    |
| `CDD_REFERENCE_TEMP_C`     | `24`                                                     | Reference temperature for cooling degree days                                                    |
| `WEATHER_OFFLINE`          | `false`                                                  | `true` skips Open-Meteo calls and uses cached temperatures (useful offline)                      |
| `UPLOAD_DIR`               | `uploads`                                                | Folder where meter images are saved in development                                               |

When you add a new variable:

1. add it to `app/core/config.py`,
2. add it to `.env.example` with a safe example value,
3. tell the team in the group chat.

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

Only the Scrum Master runs migrations on the Neon `main` branch.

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

With Docker, prefix the commands with `docker compose exec api`, for example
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
- Pull `main` before generating a migration, to avoid two migrations with the same parent.
- Migrations and the model changes that need them go in the same pull request.

---

## Running Tests

```powershell
# With Docker
docker compose exec api pytest

# Without Docker (virtual environment active)
pytest
```

Billing tests must compare the computed bill with a manual computation using the same readings and rate (Definition of Done, Section 3.1.5).

---

## Firmware (ESP32-S3-CAM)

The firmware lives in `firmware/` and is a PlatformIO project.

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

| Problem                                               | Fix                                                                                                                                                                                           |
| ----------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Invalid requirement` during `pip install`            | A line in `requirements*.txt` is not a valid requirement. Comments must start with `#`.                                                                                                       |
| `ModuleNotFoundError: app` when running Alembic       | Run Alembic from the repository root, where `alembic.ini` is.                                                                                                                                 |
| Autogenerate creates an empty migration               | The model is not imported in `app/models/__init__.py`.                                                                                                                                        |
| `port 5432 is already in use`                         | A local Postgres is running. Stop it, or change the left port in `docker-compose.yml` (for example `"5433:5432"`).                                                                            |
| `tesseract is not installed or it's not in your PATH` | Without Docker, install Tesseract and add its folder to PATH.                                                                                                                                 |
| Phone cannot reach the API                            | Use your computer's LAN IP (e.g. `http://192.168.1.10:8000`) in the frontend `.env`, not `localhost`. Phone and computer must be on the same Wi-Fi. Allow port 8000 through Windows Firewall. |
| First Neon request is slow                            | Normal: Neon wakes from suspend.                                                                                                                                                              |

---

## Team

| Member                | Scrum Role    | Area                                             |
| --------------------- | ------------- | ------------------------------------------------ |
| Regine Therese Barte  | Product Owner | Requirements, UI design, user acceptance testing |
| Thelanny Maguillano   | Scrum Master  | Server, database, billing logic                  |
| Prince Cedrik Herrera | Developer     | ESP32-S3-CAM hardware, firmware, OCR             |
| Sean Ashton Regalado  | Developer     | Mobile application                               |

Central Philippine University, Department of Software Engineering, Capstone 2026–2027.
