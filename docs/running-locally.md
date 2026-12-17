# Running Prophet locally

The README covers the first start. This page covers everything after it.

## Requirements

- Python 3.11–3.14
- [Poetry](https://python-poetry.org/docs/#installation) 2.3.2, installed in
  its own environment (prefer `pipx install poetry==2.3.2`). Do not install it
  into `backend/.venv`. If Windows Smart App Control blocks the `poetry`
  command, the launcher runs pipx's Poetry through that environment's own
  Python instead.
- Node.js 24.15 or newer in the 24 LTS line, and npm
- Docker with Compose, or an existing reachable PostgreSQL 16 server

## Start, stop and check

```bash
python3 scripts/prophet.py            # start; Windows: py -3.11 scripts\prophet.py
python3 scripts/prophet.py status     # compare running builds with the checkout
python3 scripts/prophet.py restart --no-open
python3 scripts/prophet.py stop       # PostgreSQL keeps running
python3 scripts/prophet.py doctor     # diagnose setup
```

The same start command handles the first run and every later one:
- it checks prerequisites and creates a private `.env`, with a generated local
  database password, when needed;
- it reuses the configured PostgreSQL server or starts the local Compose
  database. If the selected local Docker Desktop engine is down, the launcher
  asks Docker's CLI to start it and checks the engine before running Compose;
- it installs lockfile-pinned dependencies and applies migrations;
- it rebuilds changed frontend code, waits until Prophet is ready, and opens
  it.

Keep the launcher window open while you use Prophet. `Ctrl+C` there stops the
backend and frontend it started.

`restart` and `stop` act only through the launcher that started the services.
Prophet never guesses process IDs from port numbers. If ownership cannot be
verified, stop the stack from its original launcher once. Use `--dev` for
frontend hot reload. Logs are in `.prophet-local/runtime/`.

The API health endpoint is `http://127.0.0.1:8000/health`.

## Desktop shortcut and app window

```bash
python3 scripts/prophet.py shortcut
```

This puts a shortcut with Prophet's icon on your desktop:
- On Windows, the shortcut starts the launcher minimized.
- On macOS, it is a `Prophet.command` file.
- On Linux, it is a `prophet.desktop` entry.

Run the command again after moving the checkout.

The production frontend can be installed as an app from **Settings → General**
or your browser's **Install app** action. The launcher must still be running.
Prophet does not cache portfolio, research or chat data for offline use.

Prophet listens on loopback only. To use it from a phone, follow
[Private access](private-access.md). Do not expose ports 3000 or 8000.

## AI models

Add connections in **Settings → Models**. Prophet tries them in your order
and moves to the next when one cannot answer.

| Kind | What it needs |
| --- | --- |
| NVIDIA NIM | An API key from build.nvidia.com |
| Google Gemini | A key from Google AI Studio. On the free tier, Google may use and review what Prophet sends |
| Any OpenAI-compatible API | A base URL (usually ending in `/v1`), a key and a model ID. A model server on this computer (an address such as `http://127.0.0.1:8080/v1`, for example llama.cpp's `llama-server`, LM Studio or vLLM) needs no key and counts as a local model: **Allow local models** must be on. For llama.cpp, give the connection a **Model file** and Prophet runs `llama-server` itself, with the connection's address, model ID and key, and only that model's options (such as `-c` for its context size) to add. Prophet finds `llama-server` on your PATH, or you enter where it is. Another kind of server can be given its full start command instead |
| Ollama Cloud | An Ollama API key. Runs on Ollama's servers using your account's credits |
| Ollama (Local) | A model installed in your own Ollama, and **Allow local models** turned on. Prophet never starts Ollama |
| Codex (command line) | The Codex command line, installed and signed in |
| Claude Code (command line) | The Claude Code command line, signed in; uses your Claude plan |

Each connection's card shows whether it is ready. When a service refuses a
request, the card shows the service's own reason.

## Web search

Search finds candidate pages. Prophet then fetches each page itself, under its
outbound URL safety policy, before keeping anything as evidence. Prophet does
not install or start a search service.
- **SearXNG** is the first choice, at an endpoint you run.
- **Tavily** is a metered fallback. An optional local credit budget can limit
  how much it is used.

## Videos

For a YouTube video, Prophet reads its existing captions first. It then checks
whether important questions remain, and can verify a specific claim through
normal research.

**yt-dlp** comes with Prophet, so followed channels are checked for new
uploads with no setup. Two optional tools add more, each enabled separately:
- **ffmpeg and the OpenAI Whisper command line** transcribe speech when
  captions are missing.
- **ffmpeg and Tesseract** read on-screen text from sampled frames.

Downloaded media stays in temporary folders and is deleted after reading.

## Secrets and private data

Keys saved in Settings are kept in an ignored file readable only by your user.
The settings page shows only whether a key is set. Environment variables also
work: `TAVILY_API_KEY` for web search, and on a first start `NVIDIA_API_KEY`
adds an NVIDIA model to the model list.

Never commit any of these (the root `.gitignore` excludes them):
- `.env`, `data/` and backups;
- runtime settings and key files;
- mailbox data and broker statements;
- media workspaces, local tool state and logs.

The repository-policy check rejects them in CI, and Gitleaks scans the whole
history.

## Move Prophet to another computer

Code comes from Git. Everything else moves as one encrypted archive: the
database, `data/` (settings, keys, stored documents), `.env` and the private
records in `.prophet-local`.

On the computer Prophet is leaving:

```bash
python3 scripts/prophet.py export            # Windows: py -3.11 scripts\prophet.py export
```

Export stops Prophet, asks for a passphrase of at least 12 characters, and
writes `prophet-state-<time>.prophet` to the Desktop (`--to <folder>` writes it
elsewhere). The archive is sealed with AES-256-GCM under a key derived from the
passphrase with scrypt. Copy it over a USB drive or your own network; it holds
your keys and portfolio.

The launcher waits for the backend and frontend to exit and prevents another
launch throughout the transfer. Export marks the source as moved away before
the archive is ready to copy. Leave it stopped while the destination is active
so only one computer reads the mailbox, runs watches, and sends alerts.
An interrupted ordinary startup can be retried. If a transfer is interrupted
and the launcher reports a remaining reservation, inspect the database and
files before clearing it or starting either copy.

On the other computer, with Prophet's prerequisites installed and the same or
newer code checked out:

```bash
python3 scripts/prophet.py import ~/Desktop/prophet-state-<time>.prophet
python3 scripts/prophet.py start
```

Import checks the whole archive before changing anything. It refuses a wrong
passphrase, an archive cut off or altered in copying, and an archive whose
database is newer than the checked-out code (`git pull` first). It restores to
a separate database and checks every table's row count first. The previous
state is saved under `.prophet-local/backups/before-import-<time>/` at cutover.
The destination can start after import succeeds and clears its moved-away mark.

To come back, run export on the second computer and import on the first.
`export --copy-only` writes an archive without stopping Prophet or marking the
computer: a backup.

Not moved:
- local model servers and their model files, such as llama.cpp or Ollama;
- launcher logs and caches;
- transfer backups from previous moves, which stay on their original computer;
- agent context, which each computer syncs from its own repository.

A local model connection that points at `127.0.0.1` reaches nothing on a
computer without that server. It shows as failing, and work moves on to your
other connections.

## Troubleshooting

- **Database port in use:** set another loopback `POSTGRES_PORT` in `.env`.
- **Slow database connections:** keep `POSTGRES_SERVER` at `127.0.0.1`. If
  `localhost` resolves to IPv6 first, each fresh connection can be delayed.

## Checks

Create and select a disposable test database as described in
[the backend test instructions](../backend/README.md#tests-and-checks).

```bash
cd backend
poetry run coverage run --branch --source=investos -m pytest -q
poetry run coverage report --precision=1 --fail-under=40
poetry run alembic check
poetry run black --check investos tests ../scripts
poetry run isort --check-only investos tests ../scripts
poetry run flake8 investos tests ../scripts --select=E9,F63,F7,F82
poetry run bandit -q -r investos -ll
poetry run python ../scripts/repository_policy_check.py
poetry run python ../scripts/audit_python_lock.py
poetry run python ../scripts/audit_state.py

cd ../frontend
npm run lint
npm run test:unit
BACKEND_URL=http://127.0.0.1:9 npm run build
npx playwright install --only-shell chromium
npm run test:browser
npm run audit:security
```

CI runs the backend on Linux and native Windows with Python 3.11 and 3.14. On
Windows it also lints, tests and builds the frontend, starts the production
launcher in a disposable checkout, and checks that the processes it started
stop. Frontend audits allow no known vulnerabilities, and
`frontend/audit-ci.json` has an empty allowlist.
