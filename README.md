# Prophet

[![CI](https://github.com/EricW9888/Prophet/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/EricW9888/Prophet/actions/workflows/ci.yml)
[![Secret Scan](https://github.com/EricW9888/Prophet/actions/workflows/secret-scan.yml/badge.svg?branch=main)](https://github.com/EricW9888/Prophet/actions/workflows/secret-scan.yml)

Prophet is a personal investment intelligence system that autonomously
researches companies, markets, events, sources, and portfolio exposures;
maintains a persistent, time-aware model of evidence and views; continuously
identifies what changed and what matters; challenges and verifies its own
conclusions; tests ideas through simulation without real trading; and learns
from later outcomes.

It’s designed to give one investor the research depth, institutional memory,
portfolio context, skepticism, and continuous monitoring of a small investment
firm—without placing trades or moving money.

Unlike a generic chat assistant, Prophet maintains research state across
sessions. Unlike a broker, it never places real orders. The LLM organizes and
challenges evidence; deterministic services own portfolio truth, calculations,
timestamps, and guarded state transitions. Private model chain-of-thought is not
exposed.

## What Prophet Does

Prophet is organized around six areas:

| Area | What you do there |
| --- | --- |
| **Portfolio** | See holdings, today's and total gain/loss, history, risk against a loss budget, and how Prophet's past calls turned out. |
| **Chat** | Ask about a holding, a company, or what changed; answers draw on the research and portfolio context Prophet has stored. |
| **Research** | Browse sources, the knowledge map of companies, themes and claims, and new ideas from a broader universe. |
| **Monitor** | Follow new facts, claims and events as they arrive, with when they happened and where they came from. |
| **Review** | Settle what needs a person: whether a claim turned out right, or whether two receipts are the same. |
| **Simulate** | Test a policy in a paper portfolio next to the real one, then compare the results. Nothing trades. |

Behind those, background jobs keep researching, re-checking accepted views, and
scoring earlier claims once their outcome is known.

<details>
<summary>Full capability list</summary>

- Reconstructs holdings from deterministic transaction records and optional
  broker-confirmation ingestion.
- Preserves research evidence with source lineage and event, publication, and
  ingestion times.
- Maintains one current accepted view per subject, separate from the evidence,
  analyses, and unresolved questions that support or challenge it.
- Connects holdings to fundamentals, investor expectations, peers, themes,
  historical analogies, contradictions, and portfolio-level transmission paths.
- Runs bounded research, verification, monitoring, reminders, integrity review,
  and source-learning workflows in the background.
- Can deliver opt-in, generic owner notifications when a durable watch or
  reminder changes state; the full evidence and action plan remain inside
  Prophet.
- Surveys an operator-defined investable universe assembled manually or from
  tracked positions, researched entities, and latest stored benchmark snapshots,
  for provisional opportunities,
  then evaluates immutable discovery-time hypotheses against dated market and cash controls,
  exposing coverage, assumptions, evidence, skips, failures, and provider cost.
- Can expand research to broad U.S.-listed companies using exchange-directory
  metadata. Listings stay separate from the knowledge graph; only bounded
  research batches become subjects. Ideas exposes coverage, instrument-type
  gaps, source checkpoints and reversible exclusions.
- Tests ideas through shadow experiments and paper accounts, then records
  outcomes and lessons without sending real orders.

</details>

## How It Works

```mermaid
flowchart LR
    B["Broker activity<br/>Gmail / CSV / manual / optional Plaid"] --> P["Portfolio ledger<br/>holdings / cash / transactions"]
    R["Research<br/>web / filings / YouTube / market data"] --> E["Evidence store<br/>source / date / provenance"]
    P --> X["Prophet research context"]
    E --> X
    X --> L["LLM research and challenge"]
    L --> D["Guarded state updates<br/>accepted views / questions / risks / catalysts"]
    D --> U["Portfolio / Research / Knowledge / Review"]
    D --> M["Watches / reminders / shadow experiments"]
    M --> E
```

The model can organize evidence, propose hypotheses, and identify weak points.
It cannot directly rewrite portfolio truth or promote unsupported claims into
accepted state.

> **Experimental software:** Prophet is not investment advice. Its data and
> analysis may be incomplete or incorrect; verify important evidence and
> decisions independently.

## Run Locally

Requirements:

- Python 3.11-3.14
- [Poetry](https://python-poetry.org/docs/#installation) 2.3.2, installed in
  its own environment (prefer `pipx install poetry==2.3.2`). If Windows Smart
  App Control blocks the `poetry` command, the launcher runs pipx's Poetry
  through that environment's own Python instead.
- Node.js 24.15 or newer in the 24 LTS line, and npm
- Docker with Compose, or an existing reachable PostgreSQL 16 server

Start Prophet from the repository root:

```bash
python3 scripts/prophet.py
```

On Windows, use `py -3.11 scripts\prophet.py`. The same command handles first
run and ordinary startup: it checks prerequisites, creates a private `.env`
with a generated local database password when needed, reuses the configured
PostgreSQL server or starts the local Compose service when none is listening,
installs lockfile-pinned dependencies, applies migrations, rebuilds changed
frontend code, waits for readiness, and opens [Prophet](http://127.0.0.1:3000).
It never installs or starts Ollama or another model provider.

Keep the launcher window open while using Prophet. Press `Ctrl+C` there to stop
the backend and frontend processes it started; PostgreSQL remains available for
the next run.

To start Prophet with a double-click instead, put a shortcut with Prophet's icon
on your desktop:

```bash
python3 scripts/prophet.py shortcut
```

On Windows (`py -3.11 scripts\prophet.py shortcut`) the shortcut starts the
launcher minimized; on macOS it is a `Prophet.command` file, and on Linux a
`prophet.desktop` entry. Run it again after moving the checkout. Until a
shortcut exists, `start` mentions this option once it is ready.

Diagnose setup or inspect a running stack with:

```bash
python3 scripts/prophet.py doctor
python3 scripts/prophet.py status
python3 scripts/prophet.py restart --no-open
python3 scripts/prophet.py stop
```

`status` compares the running build fingerprints with the checkout. Settings
shows the fingerprints reported by each running service. `restart` stops a
verified stack through the original launcher, then starts the current checkout
in the calling terminal. `stop` leaves PostgreSQL running. If either service
has unknown ownership (including a launcher from before these commands), stop
it through its original launcher once. Prophet never guesses process IDs from
port numbers. Use `--dev` for frontend hot reload; it has no fixed frontend
build fingerprint. Logs live in the ignored `.prophet-local/runtime/` directory.

The production frontend includes an installable web-app manifest. Open
**Settings → Desktop window** for the install action where supported. You can
also use your browser's **Add to Home Screen** or **Install app** action. Open
the installed Prophet app for a standalone window; keep the local launcher
running for data and background work. Offline navigation shows an explicit unavailable
state; Prophet does not cache portfolio, research, chat, or API data for offline
use. The default launcher remains loopback-only, so installation on another
device requires a separately secured private HTTPS access path rather than
exposing ports 3000 or 8000 to the LAN or public internet.
See [Private access](docs/private-access.md) for the supported Tailscale Serve
boundary, exact operator-identity gate, mobile installation, notifications,
configuration, and threat model.

Do not install Poetry into `backend/.venv`; Poetry must remain isolated from the
environment it manages. The older `dev_up.sh`, `stable_up.sh`, and status
commands remain as macOS/Linux compatibility aliases, but delegate to the same
launcher rather than maintaining a second service-orchestration path.

The API health endpoint is `http://127.0.0.1:8000/health`. If the database port
is already in use, set another loopback `POSTGRES_PORT` in the private `.env`
before retrying.

The local database defaults to `127.0.0.1`, matching Compose's IPv4-only
loopback listener. On systems that resolve `localhost` to IPv6 first, an
explicit `POSTGRES_SERVER=localhost` can delay each fresh connection while the
IPv6 attempt fails. Existing explicit hosts are preserved; use the published
address for local Compose, or your server's actual hostname for an external
database. No system IPv6 setting needs changing.

Configure model and research integrations from **Settings > Research**.
Prophet's implemented LLM provider registry currently contains:

- **NVIDIA NIM (Cloud):** uses an API key and supports a configurable hosted
  model and base URL. Streaming is supported.
- **Codex CLI:** uses an installed and authenticated Codex CLI. Prophet does not
  manage an API key, model, or base URL for this adapter. Streaming is not
  supported.
- **Ollama (Local):** supports a configurable local model and base URL, plus
  streaming. It remains unavailable unless the operator explicitly enables
  local-provider use with `LLM_ALLOW_LOCAL_PROVIDER=true`; Prophet never starts
  Ollama.
- **Ollama Cloud:** add a model connection in Settings with an Ollama API key
  and the model ID shown in Ollama's direct API example. It runs remotely
  and uses the account's usage credits. Prophet requests JSON in the prompt
  and validates it locally because the hosted API lacks structured outputs.

External source discovery is separate from the LLM and from Prophet's stored
retrieval system. Prophet can query an operator-supplied **SearXNG** endpoint
first and use **Tavily** as a metered fallback. Search results identify candidate
pages; Prophet attempts to fetch the underlying page through its outbound URL
safety policy before creating evidence. Prophet neither installs nor starts
SearXNG. Tavily is a search provider, not an LLM provider or RAG system.

The settings UI stores configured secrets in an ignored mode-0600 sidecar and
only returns key-presence flags. Environment-based deployments may instead set
`NVIDIA_API_KEY` and `TAVILY_API_KEY`. SearXNG endpoint and provider order are
runtime settings; an optional local Tavily credit budget can bound fallback use.

YouTube ingestion reads an individual video's existing captions first, then
assesses what material questions remain unresolved. A bounded deeper pass can
verify a specific claim through the normal research pipeline or, when explicitly
enabled, use separately installed `yt-dlp`, `ffmpeg`, and the OpenAI Whisper CLI
for missing or materially incomplete speech. A separately enabled Tesseract
adapter can sample bounded frames when on-screen text is material. Raw media
stays in disposable temporary workspaces and is removed after extraction.
Neither OCR nor speech transcription implies complete visual understanding.

With `yt-dlp` installed, automation periodically reviews operator-trusted
YouTube channel sources. New-upload metadata is first stored as a provisional
discovery observation, not evidence. A bounded number of unseen uploads then
enter the same caption-first pipeline and remain attributed to the tracked
channel. Channel review and automatic ingestion are independently bounded and
configurable in `.env.example`.

## Verification

<details>
<summary>Run the complete local check suite</summary>

Create and select a disposable test database as described in
[the backend test instructions](backend/README.md#tests-and-checks).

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

</details>

The backend suite includes synthetic characterization tests for high-risk
user-visible behavior. The Chromium suite runs the production frontend with
synthetic API responses and checks timeline pointer geometry and the Review
journeys. Credentialed Gmail/Plaid flows require live verification.

CI validates backend migrations and tests on Linux and native Windows with
Python 3.11 and 3.14. The Windows jobs also lint, test, and build the frontend,
then start the production launcher in a disposable checkout, check the frontend
API proxy, and verify that launcher-owned processes stop. These checks use
synthetic data and disabled external automation; they do not establish live
connector or model quality.

Frontend audits reject low-severity and higher findings in production without
exceptions, then audit the full dependency tree with pinned `audit-ci`.
`frontend/audit-ci.json` has an empty allowlist. The lint toolchain uses a scoped
patched minimatch dependency, verified through the actual TypeScript project
service; this does not exempt an advisory or disable lint coverage.

## Data and Secrets

Do not commit `.env`, `data/`, backups, runtime settings, secret sidecars,
mailbox data, broker statements, media workspaces, local agent or tool state, or
logs. The root `.gitignore` and `.dockerignore` exclude these categories.
The ongoing repository-policy check rejects private runtime or machine-local
artifacts that are eligible for commit. Gitleaks performs credential scanning in
CI across the repository history. Rotate any credential that was exposed
outside its intended secret store.

The application is local-first and has no multi-user authentication boundary.
Do not bind it to a public interface or deploy it as a shared service without
adding authentication, authorization, CSRF protection, and a deployment threat
model.

## Documentation

- [Product vision](docs/product-vision.md): durable product direction and principles
- [Architecture](docs/architecture.md): current components, data flow, and invariants
- [Limitations](docs/limitations.md): important operational and quality boundaries
- [Presentation language](docs/presentation-language.md): supported coverage and traceable source translations
- [Investor workflows](docs/investor-workflows.md): navigation, task context and recovery semantics
- GitHub Issues: reproducible bugs and proposed improvements

The Python package retains the historical name `investos`; the product name is
Prophet.

## Source Availability

**Copyright (c) 2026 Eric Wang. All rights reserved.** Prophet is a personal,
source-available project, not an open-source product or commercial service.
You may inspect, clone, run, and modify it locally for personal, non-commercial
evaluation, study, and experimentation.

Commercial use, redistribution, resale, sublicensing, hosted services, and
incorporation into other products require separate written permission. See
[LICENSE.md](LICENSE.md) for the complete terms, [CONTRIBUTING.md](CONTRIBUTING.md)
before proposing changes, and [SECURITY.md](SECURITY.md) for security reporting
and runtime boundaries.
