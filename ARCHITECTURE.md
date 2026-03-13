Purpose

This document explains the intended architecture of the project.

Its goal is to help both humans and coding agents make good decisions while building the system.

This project is a minimal crypto trading assistant with:
	•	CoinGlass for market insights
	•	Hyperliquid for trading
	•	Telegram for notifications and control
	•	A tiny web UI for monitoring and settings

The architecture must stay:
	•	simple
	•	local-first
	•	safe
	•	easy to debug
	•	easy to evolve

⸻

System Goals

The system should do five things well:
	1.	Fetch market data
	2.	Generate simple trade ideas
	3.	Apply strict risk rules
	4.	Preview or execute trades
	5.	Keep the user informed through Telegram and the UI

This is not a full trading platform.

It is a small operator tool.

⸻

Design Priorities

When making design decisions, prioritize in this order:
	1.	Safety
	2.	Simplicity
	3.	Clarity
	4.	Reliability
	5.	Speed of iteration

If two designs are possible, choose the one with:
	•	fewer moving parts
	•	less hidden state
	•	easier debugging
	•	clearer logs

⸻

Architecture Summary

The system is a single Python application with a few clear modules.

Main parts:
	•	API/UI layer
	•	Telegram bot
	•	Market data integration
	•	Signal engine
	•	Risk engine
	•	Execution engine
	•	Persistence layer

Everything runs in one repo and one deployable app.

No microservices.
No distributed jobs.
No message broker.
No Kubernetes.

⸻

Request / Event Flow

Main trading flow

CoinGlass data
    ↓
Signal engine
    ↓
Risk engine
    ↓
Order preview
    ↓
Telegram/UI review
    ↓
Execution engine
    ↓
Hyperliquid

Monitoring flow

System state
    ↓
Stored in SQLite
    ↓
Shown in web UI
    ↓
Sent to Telegram as alerts


⸻

Main Modules

1. API and UI Layer

Responsibilities
	•	Serve the web dashboard
	•	Show current system status
	•	Show signals, orders, positions, and logs
	•	Expose simple control endpoints
	•	Manage settings updates

Notes

Keep the UI very small.

Prefer server-rendered HTML templates over a heavy frontend framework.

The UI is an operator console, not a product UI.

Suggested endpoints
	•	GET /
	•	GET /settings
	•	POST /settings
	•	GET /signals
	•	GET /positions
	•	GET /orders
	•	POST /control/pause
	•	POST /control/resume
	•	POST /control/kill

⸻

2. Telegram Bot

Responsibilities
	•	Send alerts
	•	Show mode and status
	•	Show positions
	•	Show latest signals
	•	Accept simple control commands
	•	Support manual approval flow

Bot commands
	•	/status
	•	/positions
	•	/signals
	•	/mode
	•	/pause
	•	/resume
	•	/kill

Notes

Telegram should act as a lightweight remote control.

Do not try to build a full chat interface.

Commands should be deterministic and short.

⸻

3. CoinGlass Integration

Responsibilities
	•	Fetch relevant market data
	•	Normalize raw API responses
	•	Provide clean data objects to strategy logic

Initial data to use

Only integrate a small subset first:
	•	current price or market snapshot
	•	funding rate
	•	open interest
	•	liquidation-related insight if easy
	•	taker flow / CVD if easy

Design rule

The integration layer should stay thin.

It should not contain strategy logic.

Bad:
	•	“if funding > X then signal long”

Good:
	•	“return funding data in normalized format”

⸻

4. Hyperliquid Integration

Responsibilities
	•	Fetch account state
	•	Fetch positions
	•	Fetch open orders
	•	Place orders
	•	Cancel orders

Design rule

This layer should also stay thin.

It should only translate between internal request models and Hyperliquid API calls.

It should not make strategy decisions.

It should not bypass risk checks.

⸻

5. Signal Engine

Responsibilities
	•	Consume normalized market data
	•	Produce simple trade candidates
	•	Explain why a signal exists

Initial strategy style

Start with a rules-based score.

Example ingredients:
	•	funding extreme
	•	open interest growth
	•	price momentum
	•	taker imbalance
	•	liquidation setup

Output shape

Each signal should include:

symbol
direction
confidence
reasoning
entry_context
invalidation_price
suggested_size
timestamp

Notes

Signals must be understandable by a human.

Do not build black-box logic in v1.

⸻

6. Risk Engine

Responsibilities
	•	Validate whether a signal can become a trade
	•	Block dangerous actions
	•	Enforce system-wide limits

Example checks
	•	symbol allowlist
	•	max position size
	•	leverage cap
	•	per-trade risk cap
	•	max concurrent positions
	•	daily realized loss cap
	•	cooldown after recent stop
	•	kill switch active or not
	•	trading mode

Rule

All order placement must pass through the risk engine.

There should be no alternate path.

⸻

7. Execution Engine

Responsibilities
	•	Build order previews
	•	Simulate trades in dry-run mode
	•	Execute real trades in live mode
	•	Record all attempts and outcomes

Modes

Dry-run
Default mode.

No real trades.

The system should still:
	•	show what it would do
	•	store simulated actions
	•	send previews to Telegram/UI

Live
Only enabled by explicit configuration.

Before any live trade:
	•	confirm mode is live
	•	confirm all keys/settings exist
	•	confirm exchange connection works
	•	confirm risk checks passed
	•	confirm kill switch is off

Rule

Execution logic must be deterministic and auditable.

Every action should leave a record.

⸻

8. Persistence Layer

Responsibilities

Store the minimum operational state needed.

Use SQLite.

Suggested tables
	•	settings
	•	signals
	•	trade_previews
	•	orders
	•	positions_snapshot
	•	events / logs
	•	approvals
	•	daily_risk_state

Notes

Keep schema simple.

This is an operator tool, not a data warehouse.

Only store what helps operate, inspect, and debug the system.

⸻

Internal Data Contracts

Use a few clear internal models.

Examples:

Signal

id
symbol
direction
confidence
reasoning
invalidation_price
suggested_size
created_at
status

Order Preview

id
signal_id
symbol
side
size
price
mode
risk_check_passed
risk_notes
created_at
approval_status

Execution Result

id
order_preview_id
exchange
status
exchange_order_id
error_message
created_at

Position Snapshot

id
symbol
size
entry_price
unrealized_pnl
mode
captured_at

These do not need to be overly abstract. Plain Pydantic models plus simple DB models are enough.

⸻

State Management

There are only a few important states in the system:
	•	trading mode: dry_run or live
	•	bot state: running, paused, killed
	•	approval state: pending, approved, rejected
	•	signal state: new, reviewed, expired, executed

Keep state transitions explicit.

Do not hide them across many files.

⸻

Scheduling Model

The app likely needs recurring work, such as:
	•	polling CoinGlass
	•	refreshing positions
	•	checking open orders
	•	sending alerts

Use simple background loops or scheduled async tasks inside the main app.

Avoid:
	•	Celery
	•	Redis queues
	•	distributed schedulers

If polling intervals are needed, make them configurable.

⸻

Error Handling Philosophy

Errors should be:
	•	visible
	•	logged
	•	recoverable when reasonable
	•	blocking when safety is involved

Examples

Safe to retry
	•	temporary CoinGlass HTTP timeout
	•	temporary Hyperliquid read failure

Must block trading
	•	missing API key
	•	invalid private key
	•	failed risk calculation
	•	exchange health unknown
	•	DB write failure on order attempt

When safety is unclear, block the action.

⸻

Logging Philosophy

Logs should explain:
	•	what happened
	•	why it happened
	•	whether trading was blocked
	•	whether user action is needed

Important events to log:
	•	startup
	•	config validation
	•	API health
	•	signal creation
	•	risk rejection
	•	approval request
	•	execution attempt
	•	execution result
	•	kill switch activation
	•	pause/resume events

Logs should be human-readable first.

Structured JSON logging is fine if still easy to inspect locally.

⸻

Configuration Philosophy

Configuration should live in:
	•	.env for secrets and core settings
	•	SQLite or simple settings persistence for editable UI settings

Examples of config:
	•	API keys
	•	Telegram bot token
	•	Telegram chat ID
	•	default mode
	•	allowed symbols
	•	max daily loss
	•	max leverage
	•	polling intervals

Rule:
	•	secrets stay out of source code
	•	sensible defaults where safe
	•	live mode never as a silent default

⸻

Security Philosophy

This project deals with trading credentials.

Basic security requirements:
	•	never hardcode secrets
	•	never log private keys
	•	mask secrets in UI
	•	keep live trading off by default
	•	require explicit opt-in for auto-execution
	•	validate all external input

This is not enterprise security, but it must be careful enough for a personal trading tool.

⸻

UI Philosophy

The UI is not the product.

It is a control panel.

It should answer:
	•	Is the system healthy?
	•	Is trading enabled?
	•	What signals exist?
	•	What positions are open?
	•	What happened recently?
	•	Can I stop the system right now?

Good UI sections:
	•	status banner
	•	latest signals
	•	current positions
	•	recent orders
	•	recent logs
	•	settings
	•	control buttons

Avoid fancy visuals unless they materially help.

⸻

Telegram Philosophy

Telegram is for:
	•	important alerts
	•	simple commands
	•	approvals
	•	lightweight remote visibility

Telegram is not for:
	•	deep analytics
	•	large tables
	•	complex workflows

Keep messages concise and useful.

Example signal alert:

BTC long signal
Confidence: 72
Reason: funding extreme + OI expansion + momentum confirmation
Mode: dry_run
Approve? yes/no


⸻

Development Workflow

The project should evolve in small vertical slices.

Recommended build order

Phase 1
	•	repo scaffold
	•	config management
	•	FastAPI app
	•	SQLite setup
	•	minimal dashboard
	•	Telegram bot skeleton

Phase 2
	•	CoinGlass client
	•	Hyperliquid read-only client
	•	settings page
	•	health checks

Phase 3
	•	signal engine
	•	risk engine
	•	dry-run order preview
	•	signals view
	•	Telegram alerts

Phase 4
	•	approvals
	•	execution engine
	•	order history
	•	kill switch
	•	pause/resume

Phase 5
	•	optional live mode
	•	polish
	•	hardening
	•	better test coverage

⸻

Testing Strategy

Focus testing where failure matters most.

Highest-priority tests:
	•	risk engine blocks unsafe trade
	•	live order blocked when mode is dry_run
	•	live order blocked when kill switch is on
	•	live order blocked when limits exceeded
	•	signal scoring behaves as expected
	•	execution records success/failure correctly

Lower-priority tests:
	•	HTML rendering details
	•	low-value wrapper code

⸻

What Not To Build Yet

Do not build these in early versions:
	•	advanced backtesting
	•	strategy optimization engines
	•	ML signal generation
	•	multi-user auth
	•	role permissions
	•	multiple exchanges
	•	complex chart dashboards
	•	plugin systems
	•	event sourcing
	•	CQRS
	•	message buses

These all add complexity too early.

⸻

Decision Rules for Agents

When building or changing the system, follow these rules:

Rule 1

If there is a simpler way, use it.

Rule 2

Do not create abstractions until repetition clearly exists.

Rule 3

Keep integrations thin and business logic centralized.

Rule 4

Never bypass the risk engine.

Rule 5

Default to dry-run and manual approval.

Rule 6

If safety is uncertain, block the trade.

Rule 7

Prefer a working small feature over a half-finished grand design.

⸻

Definition of Good Architecture Here

Good architecture for this project means:
	•	a new developer can understand it quickly
	•	an agent can extend it safely
	•	a bug can be traced quickly
	•	a failed trade can be explained clearly
	•	a dangerous trade is blocked before execution
	•	the whole app can run locally without operational pain

⸻

Final Principle

This project should feel like a small, disciplined trading tool.

Not a startup platform.
Not a quant lab.
Not an enterprise system.

Keep it lean.
Keep it safe.
Keep it understandable.

⸻
