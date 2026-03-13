Project Overview

This project builds a minimal crypto trading assistant.

The system will:
- Gather market insights from CoinGlass
- Generate simple trading signals
- Execute trades on Hyperliquid
- Send alerts and commands through Telegram
- Provide a tiny web UI for monitoring and control

This is not intended to be a complex trading platform.

The goal is a small, safe, understandable system that can evolve over time.

Core Philosophy

Always prefer:
- Simplicity
- Transparency
- Safety
- Minimal dependencies
- Easy debugging

Avoid:
- Over-engineering
- Premature abstractions
- Complex frameworks
- Unnecessary infrastructure

The entire system should run locally with one command.

Technology Stack

Use the following unless there is a very strong reason not to.

Backend:
- Python 3.11+

API:
- FastAPI

UI:
- Simple server-rendered HTML (Jinja templates)

Database:
- SQLite

Messaging:
- Telegram Bot API

Market Data:
- CoinGlass API (v4)

Trading:
- Hyperliquid API

Configuration:
- .env file
- Pydantic settings

Logging:
- Python structured logging

Background tasks:
- Async tasks inside FastAPI

No distributed queues.
No microservices.

High-Level Architecture

/app
    main.py

    /api
        routes for UI and system control

    /bot
        telegram bot handlers

    /integrations
        /coinglass
        /hyperliquid

    /strategy
        signal generation logic

    /risk
        risk checks

    /execution
        order preview and placement

    /services
        orchestration logic

    /db
        sqlite models and persistence

    /templates
        minimal html UI

    /static
        minimal css/js

/tests

/scripts

Functional Components

1. CoinGlass Integration

Responsibilities:
- Fetch market data
- Normalize responses
- Provide simple interface to strategy engine

First endpoints to support:
- price snapshot
- funding rate
- open interest
- liquidation data if easily available
- taker buy/sell volume if available

Do not attempt to integrate everything.

2. Hyperliquid Integration

Responsibilities:
- Account information
- Positions
- Open orders
- Place order
- Cancel order

All order requests must pass through:

risk engine
-> execution validation
-> order preview
-> execution

3. Signal Engine

Signals must remain very simple initially.

Possible signals:
- funding extreme
- open interest expansion
- price momentum
- taker imbalance
- liquidation cluster proximity

Signal output format:

{
  symbol
  direction
  confidence
  reasoning
  invalidation_price
  suggested_size
}

Signals must always include human-readable reasoning.

4. Risk Engine

This is mandatory before live trading.

Risk checks include:
- max position size
- leverage limit
- max open trades
- per trade risk
- max daily loss
- cooldown after stop
- allowed symbols
- global kill switch

If any rule fails -> block trade.

5. Execution Engine

Execution must support two modes.

Dry Run (default)

Simulate:
- order placement
- PnL
- position tracking

No real trades occur.

Live Mode

Only enabled if explicitly configured.

Before executing:
- validate config
- validate exchange status
- validate risk checks
- confirm kill switch is off

6. Telegram Bot

The Telegram bot must send:
- signal alerts
- trade previews
- executed trades
- errors
- system status

Supported commands:

/status
/positions
/signals
/mode
/pause
/resume
/kill

Manual approval should be possible through Telegram.

7. Web UI

The UI must remain very minimal.

Pages:

Dashboard

Display:
- bot status
- exchange connection
- latest signals
- current positions
- recent trades
- logs
- system mode

Settings

Allow editing:
- API keys
- risk limits
- allowed symbols
- execution mode
- telegram settings

Control

Buttons:
- kill switch
- pause trading
- resume trading

Safety Rules

The system must follow strict safety rules.

Default behavior:

mode = dry_run

Never place orders if:
- configuration is incomplete
- exchange API fails
- risk checks fail
- kill switch is active
- daily loss limit exceeded

Live trading must be explicitly enabled.

Ralph Loop Development Workflow

Development follows a small iterative loop.

Each iteration:
1. Plan next feature
2. Implement smallest working version
3. Test locally
4. Log results
5. Update project state

Persist state in:

/docs/progress.md
/docs/backlog.md

Prefer many small commits.

Coding Rules

Code should follow these rules:
- small functions
- clear naming
- strong typing
- minimal dependencies
- readable logic

Add docstrings for:
- integrations
- risk engine
- execution logic

Testing Strategy

Write tests for critical components:
- risk checks
- signal scoring
- execution validation

Do not aim for 100% coverage.

Focus on safety paths.

Local Development

The system should start with:

make run

or

python app/main.py

Required environment variables:

COINGLASS_API_KEY
HYPERLIQUID_PRIVATE_KEY
TELEGRAM_BOT_TOKEN
TELEGRAM_CHAT_ID
TRADING_MODE

Include .env.example.

Definition of Done

The project is usable when:
- server runs locally
- dashboard loads
- telegram bot responds
- coinglass data fetch works
- hyperliquid account fetch works
- dry-run order preview works
- signals appear
- risk engine blocks unsafe trades
- kill switch works

Non Goals (for now)

Do NOT implement:
- advanced charting
- multi exchange trading
- ML models
- portfolio optimization
- backtesting engines
- distributed systems

These may come later.

When Unsure

Follow this decision rule:

Choose the simpler design.

If a feature increases complexity significantly, delay it.
