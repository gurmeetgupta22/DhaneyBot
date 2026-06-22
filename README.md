# DhaneyBot — Autonomous AI Trading Agent v4

DhaneyBot is a premium, fully autonomous algorithmic trading system designed for the Indian Stock Market (NSE). It scans markets for opportunities, scores candidates using multi-signal quantitative metrics, uses an AI Council of Five investor personas (Buffett, Simons, Tudor Jones, Lynch, and Soros) to critique and vote on candidate setups, and executes orders automatically via the Dhan API.

The platform is designed to run 24/7 as a Windows Service, featuring a dynamic regime-based capital allocator, strict multi-layered risk management, SQLite-backed ledger tracking, feedback-driven reinforcement learning, and a real-time web dashboard with an interactive AI chat interface.

---

## Core Capabilities

- **Regime-Aware Capital Allocation**: Detects current market regimes (BULL / NEUTRAL / BEAR / CRASH) based on broad-market indices (NIFTY 50 trend, RSI, India VIX) and dynamically redistributes cash reserves across three separate asset tiers.
- **Three-Tier Universe Strategy**:
  - **Tier 1 (Momentum Smallcaps)**: Scans NSE momentum gainers in the Rs 20–Rs 250 price corridor.
  - **Tier 2 (Growth Midcaps)**: Trades liquid midcaps in the Rs 250–Rs 1,500 price corridor.
  - **Tier 3 (Blue Chips & ETFs)**: Trades liquid large caps and sectors/ETFs (NIFTYBEES, ITBEES, GOLDBEES) for defensive hedging.
- **Council of Five AI Vetting**: Evaluates trade entries by simulating five legendary investment styles. Supported modes include:
  - `dual`: Computes local rules, queries OpenRouter models (e.g., Gemini 2.5 Flash), and compares outcomes.
  - `local`: Offline, deterministic rules using structural technical and trend inputs.
  - `openrouter`: Full LLM voting engine with API-driven reasoning.
- **Opening Range Breakout (ORB) Strategy**: A specialized intraday breakout model that monitors early-morning price candles (9:15–9:45 IST) and executes long breakouts with strict technical confirmations (VWAP, ATR expansion, volume triggers, and EMA filters).
- **SQLite Ledger & Performance Learning**:
  - Records every trade event, side, quantity, price, P&L, strategy, and execution reasoning into a local database (`trade_log.sqlite3`).
  - Implements a feedback loop via `LearningEngine` to track performance metrics by ticker and strategy, dynamically raising/lowering AI conviction voting thresholds.
- **Premium Live Dashboard**:
  - Serves real-time positions, system status, cash reserves, equity curves, win rates, and drawdowns.
  - Features an interactive chat panel connected to a lightweight server (`chat_server.py`) to query portfolio statistics, audit trading decisions, or manually queue buy/sell override commands.
- **Automated Windows Services**: Configured with NSSM to start automatically at PC boot without requiring a user login.

---

## File Structure & Modules

```
DhaneyBot/
├── agent/
│   ├── trader_v4.py          # Compatibility launcher / Entry point
│   ├── bot.py                # Main orchestration loop (scans, scores, calls council, executes)
│   ├── alpha.py              # Scanners, 8-signal alpha scoring, and fundamental quality filters
│   ├── regime.py             # Market regime detection engine (Nifty SMA, RSI, VIX levels)
│   ├── council.py            # AI council simulation and multi-mind voting logic
│   ├── orb.py                # Intraday Opening Range Breakout (ORB) strategy implementation
│   ├── risk.py               # RiskManager (safeguards), AlertManager, LearningEngine, and TradeLedger
│   ├── execution.py          # Live execution client (Dhan API wrapper) & SimExecutor (paper simulator)
│   ├── scheduler.py          # Market-hours time scheduler (IST-based)
│   ├── reporting.py          # Performance tracker & live dashboard signal exporter
│   ├── models.py             # Shared data models (Portfolio, Position, ScoredStock, StockSignal)
│   ├── settings.py           # Configuration parser, logging handler, and universes
│   ├── market_data.py        # TradingView scanner helper methods and symbol normalization
│   └── watchdog_ntfy.py      # Health watchdog that monitors the agent and sends push notifications
├── dashboard/
│   └── dashboard_v6.html     # Premium live trading dashboard template v6
├── services/
│   └── install_service_nssm.py # Windows Service installer utility using NSSM
├── scripts/
│   ├── save_password.py      # Secure credential utility
│   └── test_email.py         # SMTP email notifications test utility
├── docs/
│   └── SYSTEM_OVERVIEW.html  # In-depth system documentation and visual workflows
├── .env.example              # Environment variables template
├── requirements.txt          # Python dependencies manifest
├── symbol_map.json           # Map of NSE ticker symbols to Dhan security IDs
└── README.md                 # System overview and usage guide (this file)
```

---

## Setup & Installation

### Requirements
- Python 3.10+
- Windows 10/11 (for service daemons)
- Dhan Trading Account (Client ID and API Access Token)
- [OpenRouter API Key](https://openrouter.ai)
- [ntfy app](https://ntfy.sh) installed on your phone (for mobile notifications)
- [NSSM](https://nssm.cc/download) (Win64 build, place `nssm.exe` in the root folder)

### 1. Install Dependencies
```cmd
py -3.11 -m pip install -r requirements.txt
```

### 2. Configure Environment
Rename `.env.example` to `.env` and configure the following variables:
```ini
# --- Broker Configuration ---
DHAN_CLIENT_ID=your_client_id
DHAN_ACCESS_TOKEN=your_access_token
BROKER_PAPER=true               # Set to true for paper testing, false for live trading
EXECUTION_MODE=broker           # broker (executes orders) or signals_only (exports JSON only)
PAPER_SIGNAL_FILE=paper_signals.json

# --- AI & LLM Settings ---
COUNCIL_MODE=dual               # dual (compares local + remote), local, or openrouter
OPENROUTER_API_KEY=your_key
OPENROUTER_MODEL=nvidia/nemotron-3-super-120b-a12b:free
CHAT_OPENROUTER_MODEL=nvidia/nemotron-3-super-120b-a12b:free

# --- Risk Parameters ---
MAX_DAILY_LOSS=8000             # Max loss in Rs before halting trades for the day
WEEKLY_DRAWDOWN_LIMIT=0.10      # Max 10% drawdown from peak weekly equity
MAX_CONSECUTIVE_LOSSES=3        # Cooldown trigger on consecutive losses
LOSS_COOLDOWN_MINUTES=20        # Length of cooldown period

# --- Notifications ---
NTFY_TOPIC=your-unique-topic-name
TELEGRAM_BOT_TOKEN=             # Optional
TELEGRAM_CHAT_ID=               # Optional
```

### 3. Initialize Symbol Map
Dhan requires order placements to use numerical `security_id` mappings instead of raw symbols. Create or update `symbol_map.json` in the root folder containing the securities you plan to trade:
```json
{
  "RELIANCE": "2885",
  "TCS": "11536",
  "INFY": "1594",
  "NIFTYBEES": "10576",
  "GOLDBEES": "14451"
}
```

---

## Intelligent Scheduling (IST)

The agent operates in accordance with National Stock Exchange of India (NSE) market hours:

| Session | Time Range (IST) | Cycle Interval | AI Council Vetting |
|---|---|---|---|
| **Weekend** | Saturday – Sunday | Sleep | No |
| **Pre-Market** | 9:00 AM – 9:15 AM | Runs once | No |
| **Power Open** | 9:15 AM – 10:45 AM | Every 5 mins | Yes |
| **Mid-Session** | 10:45 AM – 3:00 PM | Every 15 mins | Yes |
| **Power Close** | 3:00 PM – 3:30 PM | Every 5 mins | Yes |
| **After Hours** | 3:30 PM+ | Sleep | No |

---

## Risk Management & Rules

DhaneyBot features a multi-tiered safety system to protect capital:
- **Intraday Limits**: If daily realized losses exceed `MAX_DAILY_LOSS` or the system encounters `MAX_CONSECUTIVE_LOSSES`, trading is halted.
- **Drawdown Guards**: A weekly drawdown of `WEEKLY_DRAWDOWN_LIMIT` (default 10%) from peak weekly equity halts all new entries.
- **Re-Entry Protection**: Ticker-specific loss exits activate a cooldown (default 1 day), blocking immediate re-entries on that ticker.
- **Dynamic Sizing**: Automatically adjusts position size percentages depending on the account's total wallet size.
- **Multi-Stage Exit Policies**:
  - **Hard Stop-Loss**: Triggered if the stock falls past its tier threshold (e.g. T1 -8%, T2 -3.5%, T3 -2.5%).
  - **Fast-Loss Exit**: Evaluates trend health. Exit triggers if a position loses more than 1.5% and the trend is weakening.
  - **Max Losing Hold Days**: Exits losing positions held longer than 1 day to free up capital.
  - **Trailing Stop**: Locks in gains when a stock reverses from its peak price.

---

## Running the Platform

### Option A: Manual Terminal Execution
1. **Launch the Agent Loop**:
   ```cmd
   py -3.11 agent/trader_v4.py
   ```
2. **Launch the Chat & Static Server**:
   ```cmd
   py -3.11 chat_server.py
   ```
3. **Open the Dashboard**:
   Open `dashboard/dashboard_v6.html` or navigate to `http://localhost:3000` in your browser.

### Option B: Running as Windows Services (Recommended)
```cmd
py -3.11 services/install_service_nssm.py install
```

---

## Interactive AI Chat Panel

The live dashboard's prompt section allows you to interact directly with the agent. You can:
- **Query Status**: Type `portfolio` or `status` for a formatted breakdown of holdings, P&L, win rates, and current market regime.
- **Ask AI Questions**: Ask open-ended questions like `"Why did we buy RELIANCE?"` or `"Should I sell TCS?"`.
- **Manual Overrides**:
  - Buy orders: Type `buy 10 TCS` or `buy RELIANCE`.
  - Sell orders: Type `sell TCS` or `sell 5 INFY`.

---

## Disclaimer
This system is an autonomous AI trading agent. Algorithmic trading involves substantial financial risk. Start with a mock/paper trading account (`BROKER_PAPER=true`) for at least 2–4 weeks before committing real capital.
