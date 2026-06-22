# Changelog

All notable changes to DhaneyBot Trading Platform are documented here.
Format: [version] - date - description

---

## [v1.1.0] - 2026-04-13

### Changed
- **watchdog_ntfy.py** — Complete rewrite with smart market-hours awareness

### Fixed
- False "no activity" alerts during after-hours (6 AM – 1 AM AEST)
- False "no activity" alerts on weekends
- Removed duplicate stale-log alerts when agent is deliberately sleeping

### Added
- **Daily heartbeat notification** at 1:00 AM AEST every day
  - If you don't receive it, your PC or internet is down
- **Market open notification** — Mon–Fri at 1:30 AM AEST when trading starts
- **Market closed notification** — Mon–Fri at 6:00 AM AEST with day summary prompt
- **Watchdog stopped notification** — alerts you if watchdog is manually stopped
- MarketClock class — agent knows US market hours and pre-market windows
- Stale log check now only runs during active trading periods
- Notification tags and priorities tuned per alert type

### Notifications now sent
| Event | When | Priority |
|---|---|---|
| Watchdog started | PC boot / service restart | Normal |
| Daily check-in | Every day 1:00 AM AEST | Low |
| Market open | Mon-Fri 1:30 AM AEST | Normal |
| Market closed | Mon-Fri 6:00 AM AEST | Low |
| Agent crashed | Any time | Urgent |
| Agent restarted | After auto-restart | Normal |
| Agent frozen | Market hours only | High |
| Too many crashes | 10+ restarts in one day | Urgent |
| Watchdog stopped | Manual stop | High |

### Notifications removed
- "No activity for 20 minutes" during after-hours
- "No activity for 20 minutes" on weekends
- Duplicate alerts within 5-minute cooldown window

---

## [v1.0.0] - 2026-04-12

### Initial release
- trader_v4.py — Three-tier autonomous AI trading agent
  - Tier 1: Penny stocks ($0.50–$10) via live Finviz scanner
  - Tier 2: Small caps ($10–$50) fixed universe of 30 growth stocks
  - Tier 3: Blue chip / ETF ($50+) including SPY, QQQ, GLD, AAPL, NVDA
- Regime engine — BULL / NEUTRAL / BEAR / CRASH market detection
- Council of Five — Claude AI as 5 investor personas (Buffett, Simons, Tudor Jones, Lynch, Soros)
- 8-signal alpha scoring engine
- Smart scheduler — market hours only, 5-min power open/close, 15-min mid-session
- Dynamic capital — reads live Alpaca balance every cycle
- Per-tier risk rules (stop-loss, take-profit, trailing stop)
- watchdog_ntfy.py — crash monitor with phone alerts via ntfy.sh
- dashboard_v5.html — live trading dashboard with login, P&L by day/week/month
- install_service_nssm.py — Windows Service installer using NSSM
- SYSTEM_OVERVIEW.html — complete system documentation
