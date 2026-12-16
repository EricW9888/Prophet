# Prophet

[![CI](https://github.com/EricW9888/Prophet/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/EricW9888/Prophet/actions/workflows/ci.yml)
[![Secret Scan](https://github.com/EricW9888/Prophet/actions/workflows/secret-scan.yml/badge.svg?branch=main)](https://github.com/EricW9888/Prophet/actions/workflows/secret-scan.yml)

Prophet is a research assistant for one investor's portfolio. It reads the
filings, news and videos about the companies you hold or follow, tells you
what changed and why it matters, and keeps a record of what it believed and
whether that turned out right.

It runs on your own computer. It never places trades or moves money.

## What it does

**Tells you what matters today.** Today ranks recent developments by how much
they could change a holding, one story per item, with its sources a click
away. Mark a story not relevant and it is not shown again.

**Answers questions about your portfolio.** Chat answers from your holdings,
transactions and the research Prophet has stored. Answers that draw on
research link their sources and dates.

**Keeps researching while you are away.** Background jobs read new SEC
filings, news and followed sources, connect them to the companies and themes
they affect, and re-check earlier views when new evidence arrives.

**Checks its own track record.** Prophet records the claims and forecasts it
relies on, scores them once the outcome is known, and learns which sources
have been reliable.

**Tests ideas without risking money.** Simulate runs a strategy in a paper
account next to your real portfolio, so you can compare the two.

**Asks before it assumes.** When something needs a person, such as whether a
claim turned out right or whether two brokerage emails describe the same
trade, it goes to Review.

## What it is not

- **Not investment advice.** Prophet's data and analysis can be incomplete or
  wrong. Check important evidence and decisions yourself.
- **Not a broker.** There is no path to place a real order.
- **Not a hosted service.** It is built for one person on one computer, with
  no multi-user sign-in. Do not expose it to a network without adding that
  protection first.

## Common questions

**Where does my data live?** In a PostgreSQL database and private files on
your computer. Prophet does not upload them anywhere by itself.

**What leaves my computer?** The text Prophet sends to the AI services you
connect, which can include portfolio context, and the searches it runs.
Those services handle it under their own terms. For example, Google may use
what is sent on Gemini's free tier, as Settings notes on that connection.

**Which AI models does it use?** The ones you add in Settings → Models, tried
in your order: NVIDIA NIM, Google Gemini, any OpenAI-compatible API, Ollama
(local or cloud), or the Codex and Claude Code command lines. Chat shows which
model answered.

**How do I know an answer is right?** Every answer that uses evidence links
its sources, with when each was published. Prophet keeps the claims it relied
on and scores them when their outcome is known.

**Does it need my brokerage login?** No. It can read trade confirmations from
one Gmail label, import a CSV, or take transactions by hand. Linking a broker
through Plaid is optional.

## How it works

```mermaid
flowchart LR
    B["Your trades<br/>Gmail / CSV / manual"] --> P["Portfolio ledger"]
    R["Research<br/>filings / news / web / videos"] --> E["Evidence<br/>source, date, origin"]
    P --> X["Context"]
    E --> X
    X --> L["AI models you connect"]
    L --> D["Checked updates<br/>views, questions, risks"]
    D --> U["Today / Portfolio / Chat / Research / Review"]
    D --> S["Watches and paper experiments"]
    S --> E
```

The AI organizes evidence, proposes ideas and looks for weak points. Ordinary
code owns the portfolio, the calculations and the timestamps, so a model
cannot rewrite what you hold or promote an unsupported claim to a view.

More in [Architecture](docs/architecture.md) and
[Limitations](docs/limitations.md).

## Run it

You need Python 3.11–3.14, [Poetry](https://python-poetry.org/docs/#installation)
2.3.2, Node.js 24, and Docker (or an existing PostgreSQL 16 server).

```bash
python3 scripts/prophet.py            # Windows: py -3.11 scripts\prophet.py
```

The first run checks prerequisites, creates a private `.env`, starts the
database, installs pinned dependencies, applies migrations, builds the
frontend and opens [Prophet](http://127.0.0.1:3000). Later runs reuse all of
it. Prophet never installs a local model server. If you give a local
connection the command that starts its server, Prophet runs it while that
connection is on and stops it when it is off.

Then add at least one AI model in **Settings → Models**.

[Running locally](docs/running-locally.md) covers the desktop shortcut,
`status`, `restart` and `stop`, installing it as an app, search and video
sources, moving Prophet to another computer with `export` and `import`, and
troubleshooting.

## How it is checked

CI runs the backend tests on Linux and Windows (Python 3.11 and 3.14),
migrations, linting, a security scan, the frontend tests and build, browser
tests of the main journeys, and a start-and-stop of the real launcher. Gitleaks
scans the full history for secrets. All checks use synthetic data; they do not
measure model quality or live connectors.

The complete local check suite is in
[Running locally](docs/running-locally.md#checks).

## Documentation

- [Product vision](docs/product-vision.md): what Prophet is for
- [Architecture](docs/architecture.md): components, data flow and invariants
- [Limitations](docs/limitations.md): what it does not do well yet
- [Running locally](docs/running-locally.md): setup, operation, checks
- [Investor workflows](docs/investor-workflows.md): where each task lives
- [Private access](docs/private-access.md): using it from a phone, safely

The Python package keeps its early name, `investos`.

## License

**Copyright (c) 2026 Eric Wang. All rights reserved.** Prophet is a personal,
source-available project, not an open-source product or a commercial service.
You may inspect, clone, run and modify it locally for personal, non-commercial
evaluation, study and experimentation.

Commercial use, redistribution, resale, sublicensing, hosted services and
incorporation into other products need written permission. See
[LICENSE.md](LICENSE.md) for the terms, [CONTRIBUTING.md](CONTRIBUTING.md)
before proposing changes, and [SECURITY.md](SECURITY.md) for security
reporting.
