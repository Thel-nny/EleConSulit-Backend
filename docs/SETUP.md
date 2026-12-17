# Backend Setup Guide

Follow these steps in order to run the EleConSulit backend on your own Windows laptop. Expect about 45 minutes the first time, most of it spent on installs.

When you finish, you will have:

- the API running at http://localhost:8000,
- your own private database with demo accounts in it,
- all tests passing.

You work on **your own local database**, not the team's Neon database, so you can't break anyone else's data.

If a step fails, check [Troubleshooting](#troubleshooting) at the bottom before asking in the group chat. Then post the step number and the **full error text**, not a screenshot of half of it.

---

## Step 0: Install the tools (one time only)

Install these four programs. Restart your laptop after installing all of them.

| Tool | Where to get it | Notes |
| --- | --- | --- |
| **Git** | https://git-scm.com/download/win | Keep the default options. |
| **Python 3.12** | https://www.python.org/downloads/ → choose a **3.12.x** version | Check **"Add python.exe to PATH"** on the first screen. Other versions (3.13, 3.14) may also be installed; we pick 3.12 by name below. |
| **Docker Desktop** | https://www.docker.com/products/docker-desktop/ | Allow it to install or update **WSL 2** if asked. |
| **VS Code** | https://code.visualstudio.com/ | Then install the **Python** extension (by Microsoft) from the Extensions panel. |

**Check:** open **PowerShell** and run each of these. Each should print a version number:

```powershell
git --version
py -3.12 --version
docker --version
```

If `py -3.12` says it can't find Python 3.12, reinstall Python 3.12 and make sure "Add to PATH" is checked.

---

## Step 1: Get the code

Pick a folder for the project, for example `C:\Capstone`, then run:

```powershell
cd C:\Capstone
git clone https://github.com/Thel-nny/EleConSulit-Backend.git
cd EleConSulit-Backend
```

Open the folder in VS Code with **File → Open Folder → EleConSulit-Backend**. Open the backend folder itself, not its parent. Otherwise VS Code says "not a git repository".

From now on, **run every command from inside the `EleConSulit-Backend` folder.** In VS Code, use **Terminal → New Terminal**; it opens in the right place.

---

## Step 2: Create the Python environment

The virtual environment (`.venv`) is a private copy of Python just for this project.

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
```

Your prompt should now start with **`(.venv)`**. If it doesn't, the next commands install packages into the wrong place.

> **Error "running scripts is disabled on this system"?** Run this once, then run the `Activate.ps1` line again:
> ```powershell
> Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
> ```

Install the packages:

```powershell
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
```

This takes a few minutes. OpenCV is large.

**Check:**

```powershell
python -c "import fastapi, sqlalchemy, alembic; print('ok')"
```

It should print `ok`.

> **Every time you open a new terminal**, activate the environment again with `.venv\Scripts\Activate.ps1`. VS Code usually does this for you once you finish Step 3.

---

## Step 3: Point VS Code at the environment

1. Press `Ctrl+Shift+P`, type **Python: Select Interpreter**, and press Enter.
2. Choose the one that shows **`.venv`**. If it isn't listed, choose **Enter interpreter path…** and enter:
   ```
   .venv\Scripts\python.exe
   ```
3. The bottom-right of VS Code should now show something like `3.12.x ('.venv')`.

This removes the yellow "Import could not be resolved" warnings.

---

## Step 4: Create your `.env` file

The `.env` file holds your local settings and secrets. **It is never committed to git**, because `.gitignore` already excludes it.

```powershell
copy .env.example .env
```

Open `.env` in VS Code and change **only these two lines**:

1. **`JWT_SECRET`**: replace it with your own random value. Generate one with:
   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
   Paste the output after `JWT_SECRET=`.
2. **`ADMIN_PASSWORD`**: choose any password for your local admin account.

Leave `DATABASE_URL` pointing at `localhost:5432`. That is the local database Docker will start in the next step.

Leave everything else as it is. In particular, `EMAIL_BACKEND=console` and `SMS_BACKEND=console` mean sign-up and password-reset codes are **printed in the API logs instead of being sent**, so you don't need an email or SMS account. Every setting is explained in `.env.example` and in the README's *Environment Variables* section.

> **Security rules:**
> - Never commit `.env`.
> - Never paste its contents, the Neon connection string or any password into the group chat, an issue or a screenshot.
> - If you need the Neon connection string, ask Thelanny privately.

---

## Step 5: Start the database and the API with Docker

1. **Open Docker Desktop** from the Start menu and wait until it shows **"Engine running"**, bottom-left. The first start can take a couple of minutes.

2. Build and start everything:
   ```powershell
   docker compose up --build
   ```
   The first build takes a few minutes. When it's ready, the logs show:
   ```
   Uvicorn running on http://0.0.0.0:8000
   ```
   Leave this terminal running. Open a **second terminal** for the next steps, and remember to activate `.venv` in it.

This starts three containers:

| Container | What it is | Address |
| --- | --- | --- |
| `db` | Your local PostgreSQL database | `localhost:5432` |
| `api` | The FastAPI backend. It reloads automatically when you save a `.py` file. | http://localhost:8000 |
| `adminer` | A web page for browsing the database | http://localhost:8080 |

---

## Step 6: Create the tables and demo data

In the **second terminal**, with `(.venv)` active:

```powershell
alembic upgrade head
python -m app.devtools.seed
```

- `alembic upgrade head` creates all the tables by running every migration in `migrations/versions/` in order.
- The seed script creates an admin account (using your `.env` values), plus demo accounts and a demo boarding house with readings and a forecast.

You should see lines starting with `created`. Running the seed again is safe; it prints `exists` instead.

**Demo accounts** (local only):

| Role | Email | Password |
| --- | --- | --- |
| Landlord | `landlord@demo.local` | `demo12345` |
| Tenant | `tenant@demo.local` | `demo12345` |
| Admin | the `ADMIN_EMAIL` in your `.env` | the `ADMIN_PASSWORD` in your `.env` |

**Optional: a room QR code for testing tenant sign-up in the app.**

```powershell
pip install "qrcode[pil]"            # once, for the QR image
python -m app.devtools.make_room_qr
```

It prints a room code like `ABCD-2345` and saves `dev-room-qr.png`. In the app, choose **Tenant**, then scan the image or type the code. Running it again makes a new code; the old one stops working.

---

## Step 7: Check that it works

Open each of these in your browser:

1. http://localhost:8000/health should show `{"status":"ok"}`.
2. http://localhost:8000/health/db should show `{"database":"ok"}`.
3. http://localhost:8000/docs should show the interactive API documentation.

**Try logging in from the docs page:**

1. Open **`POST /v1/auth/login`**, click **Try it out**, and enter:
   ```json
   { "email": "tenant@demo.local", "password": "demo12345" }
   ```
   Click **Execute** and copy the `access_token` value from the response, without the quotes.
2. Click the **Authorize** button at the top of the page, paste the token, and click **Authorize**.
3. Try **`GET /v1/me`**. It should return the tenant's name and `"role": "TENANT"`.
4. Try **`GET /v1/units`**, copy the `id`, then try **`GET /v1/units/{unit_id}/summary`** with it. You should see the demo readings and forecast.

**Look at the database (optional):** open http://localhost:8080 and log in with:

| Field | Value |
| --- | --- |
| System | PostgreSQL |
| Server | `db` |
| Username | `eleconsulit` |
| Password | `eleconsulit` |
| Database | `eleconsulit` |

---

## Step 8: Run the tests

With `(.venv)` active:

```powershell
python -m pytest
```

All tests should pass. They take about 5 minutes. The tests use their own temporary in-memory database, so they don't touch your data.

**🎉 Setup is done.**

---

## Every day after this

When you sit down to work:

```powershell
cd C:\Capstone\EleConSulit-Backend
.venv\Scripts\Activate.ps1
git switch dev                        # the team's shared branch
git pull                              # get everyone's latest changes
pip install -r requirements-dev.txt   # in case someone added a package
docker compose up -d                  # start in the background; add --build if the Dockerfile or requirements changed
alembic upgrade head                  # in case someone added a migration
```

While you work:

| Task | Command |
| --- | --- |
| See the API logs, including printed sign-up and reset codes | `docker compose logs -f api` |
| Run the tests | `python -m pytest` (add `-x -q` to stop at the first failure) |
| Recreate the demo data | `python -m app.devtools.seed` |
| New room QR for the app | `python -m app.devtools.make_room_qr` |

The README's *Daily Commands* section has the full list.

To stop everything, run `docker compose down` (or press `Ctrl+C` if you started without `-d`). Your data is kept for next time.

### Making a change

1. Create a branch for your task. Never work directly on `main`.
   ```powershell
   git checkout -b feature/short-task-name
   ```
2. Make your changes. Run `python -m pytest` before committing.
3. Commit using the team format:
   ```powershell
   git add .
   git commit -m "[Feature] [YourName] Short description"
   ```
   Types: `Feature`, `Fix`, `Chore`. Check `git status` before `git add .` to make sure you aren't adding anything unexpected.
4. Push the branch and open a **Pull Request** into `main` on GitHub:
   ```powershell
   git push -u origin feature/short-task-name
   ```
   At least one teammate must review it before it is merged.

### Database rules

- **Never change tables by hand**, whether in Adminer, the Neon console or with SQL. Every change goes through a model in `app/models/` plus an Alembic migration. See *Database Migrations* in the README.
- **Talk to Thelanny before creating a migration**, so two people don't create one at the same time.
- **Never run migrations or the seed script against Neon** unless Thelanny asked you to.

---

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `running scripts is disabled on this system` | Run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, then activate again. |
| Prompt doesn't show `(.venv)` | Run `.venv\Scripts\Activate.ps1` from inside the backend folder. |
| `No module named 'fastapi'` (or any other package) | The environment isn't active, or Step 2's `pip install` didn't finish. Activate it and run `pip install -r requirements-dev.txt` again. |
| VS Code: "Import … could not be resolved" | Do Step 3, then **Developer: Reload Window** (`Ctrl+Shift+P`). |
| `failed to connect to the docker API … dockerDesktopLinuxEngine` | Docker Desktop isn't running. Open it and wait for "Engine running". |
| `exec: "uvicorn": executable file not found` | The image is out of date. Run `docker compose down`, then `docker compose up --build`. |
| `port is already allocated` for 5432 | Another PostgreSQL is installed on your laptop. Stop it in **Services** (search "postgresql"), or ask Thelanny to change the port. |
| `port is already allocated` for 8000 | Another program is using port 8000, often a second `uvicorn`. Close it. |
| `alembic upgrade head`: `connection refused` | The `db` container isn't running. Start Docker (Step 5) first. Also check that `DATABASE_URL` in `.env` says `localhost`, not `db`. |
| `alembic`: `Target database is not up to date` | Run `alembic upgrade head` first. |
| `alembic`: `Multiple head revisions` | Two people created migrations at the same time. Tell Thelanny; don't fix it alone. |
| Login returns 401 | Wrong email or password, or you skipped the seed step. Run `python -m app.devtools.seed`. |
| Sign-up or reset code never arrives | With `EMAIL_BACKEND=console` it is only printed. Run `docker compose logs -f api` and look for the code. |
| `Field required` for `database_url`, `jwt_secret` or `admin_email` | Your `.env` is missing or incomplete. Do Step 4 again. |
| The phone app can't reach the API | Phone and laptop must be on the same Wi-Fi. In the app's `.env`, use your laptop's IPv4 address from `ipconfig`, not `localhost`. Allow port 8000 in Windows Defender Firewall if needed. |
| Everything is broken and you want a clean start | `docker compose down -v` (**deletes your local database**), then repeat Steps 5–6. |

Still stuck? Post in the group chat: the **step number**, the **command** you ran and the **full error text**.
