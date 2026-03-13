# Trading Assistant (Ralph)

A minimal crypto trading assistant with CoinGlass signals, Hyperliquid execution,
Telegram alerts, and a tiny web UI.

Safe by default. Dry-run mode always on unless explicitly overridden.

---

## Quick start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Create your config
cp .env.example .env
# Edit .env with your API keys

# 3. Run
make run
# or: python app/main.py

# 4. Open http://localhost:8000
```

---

## Required environment variables

| Variable | Description |
|---|---|
| `COINGLASS_API_KEY` | CoinGlass v4 API key |
| `HYPERLIQUID_PRIVATE_KEY` | Your wallet private key (never commit) |
| `HYPERLIQUID_ADDRESS` | Your wallet address |
| `TELEGRAM_BOT_TOKEN` | From @BotFather |
| `TELEGRAM_CHAT_ID` | Your personal chat ID |
| `TRADING_MODE` | `dry_run` (default) or `live` |

See `.env.example` for all options.

---

## Telegram commands

| Command | Action |
|---|---|
| `/status` | System status, mode, kill switch state |
| `/positions` | Open positions from Hyperliquid |
| `/signals` | Recent signals |
| `/mode` | Current trading mode |
| `/pause` | Pause signal processing |
| `/resume` | Resume signal processing |
| `/kill` | Activate kill switch – halts all trading immediately |

---

## Safety model

- Default mode is `dry_run` – no real orders are placed
- `TRADING_MODE=live` must be explicitly set
- Every order attempt passes through the risk engine
- Kill switch blocks all trading immediately
- Daily loss limit halts trading for the rest of the day
- Symbol allowlist prevents trading unsupported assets
- Missing credentials block live trading at startup

---

## Architecture

```
app/
  main.py                     FastAPI app + startup/shutdown
  config.py                   pydantic-settings from .env
  api/routes.py               Web UI routes
  bot/handlers.py             Telegram bot
  integrations/
    coinglass/client.py       CoinGlass API v4
    hyperliquid/client.py     Hyperliquid info + exchange
  strategy/signals.py         Rules-based signal scoring
  risk/engine.py              Risk checks + kill switch
  execution/engine.py         Dry-run + live order execution
  services/orchestrator.py    Background polling loops
  db/
    database.py               SQLite helpers
    models.py                 Pydantic models
  templates/                  Jinja2 HTML pages
  static/style.css            Minimal dark CSS
tests/
  test_risk.py
  test_signals.py
  test_execution.py
docs/
  progress.md
  backlog.md
```

---

## Running tests

```bash
make test
# or: pytest tests/ -v
```

---

## Development phases

- **Phase 1** (done): scaffold, config, DB, dashboard, Telegram bot skeleton, CG + HL clients, signal engine, risk engine
- **Phase 2**: test live integrations, settings edit via UI, approval flow
- **Phase 3**: full signal → approval → dry-run execution loop
- **Phase 4**: live order signing and placement
- **Phase 5**: polish, hardening, better test coverage
