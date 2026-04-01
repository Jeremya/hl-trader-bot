# Backlog

Priority order within each phase. Add new items to the appropriate phase.

---

## Phase 2 – Integrations + Data

- [ ] Test CoinGlass endpoints against live API – adjust response parsing
- [ ] Test Hyperliquid read endpoints – verify field names from live response
- [ ] Add `/api/positions` JSON endpoint for UI refresh without page reload
- [ ] Settings page: allow editing risk limits via POST (persist to SQLite settings table)
- [ ] Dashboard auto-refresh status cards every 30s via JS fetch
- [ ] Hyperliquid portfolio summary card on dashboard
- [ ] Add BTC price display to dashboard header
- [ ] Manual signal creation form (for testing approval flow without waiting for CG data)

## Phase 3 – Signal + Approval Flow

- [ ] Telegram inline keyboard buttons for approve/reject signal
- [ ] /approve_{id} and /reject_{id} command handlers
- [ ] UI approval buttons on signals page
- [ ] Approval status updates reflected in signals table
- [ ] Dry-run order auto-created when signal is approved
- [ ] Dry-run order preview shown in Telegram before execution
- [ ] Add liquidation data to CoinGlass client (if endpoint available)
- [ ] Improve signal scoring – add price momentum check

## Phase 4 – Execution

- [ ] Implement Hyperliquid EIP-712 order signing (eth_account)
- [ ] Live order placement tested on testnet first
- [ ] Order status polling after placement
- [ ] Position update after order fill
- [ ] Daily PnL tracking (update daily_risk_state.realized_pnl)
- [ ] Cooldown trigger on stop-loss hit
- [ ] Order cancel endpoint + Telegram command

## Signal Expiry – Deferred

- [ ] Document all valid signal statuses (new, processing, approved, rejected, blocked, failed, expired) in Signal model or database.py — currently 'processing' is a string literal only visible in handlers.py; future maintainers querying the DB won't know it's intentional

- [ ] Make signal expiry TTL configurable via settings UI/DB (currently hardcoded `SIGNAL_EXPIRY_HOURS = 1` in orchestrator.py — tune based on observed signal timing before making configurable)
- [ ] Filter expired/rejected signals from default signals list view (low priority until signal volume grows enough to cause list noise)

## Phase 5 – Polish + Hardening

- [ ] Tighten degraded-data signal policy: when taker data is unavailable, require stronger 4h OI + funding alignment and raise the degraded trend confidence threshold to reduce false positives
- [ ] Structured JSON logging option
- [ ] Log rotation
- [ ] Error alerting to Telegram (on exception in background loops)
- [ ] Docker / systemd run instructions
- [ ] Rate-limit protection on CoinGlass/Hyperliquid calls
- [ ] Retry with backoff on transient API errors
- [ ] Full README with screenshots
- [ ] CI: pytest on push
