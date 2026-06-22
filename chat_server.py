"""
DhaneyBot Chat Server
=====================
Lightweight HTTP server that:
  1. Serves static files (replaces `py -m http.server 3000`)
  2. Exposes POST /api/chat for the dashboard prompt section
  3. Routes buy/sell commands through SimExecutor
  4. Forwards questions to Gemini Flash with full portfolio context
"""

import datetime
import json
import os
import re
import sys
import traceback
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse

# Fix Windows console encoding for emoji/unicode
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# ── Load environment ─────────────────────────────────────────────────────────
from dotenv import load_dotenv

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(PROJECT_ROOT, ".env"), override=True)

from google import genai

# ── Config ───────────────────────────────────────────────────────────────────
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
OPENROUTER_MODEL = os.getenv("CHAT_OPENROUTER_MODEL", "nvidia/nemotron-3-super-120b-a12b:free")
PORTFOLIO_STATE_FILE = os.path.join(PROJECT_ROOT, "portfolio_state_v4.json")
PERFORMANCE_FILE = os.path.join(PROJECT_ROOT, "performance_v4.json")
PORT = int(os.getenv("CHAT_SERVER_PORT", "3000"))

import requests

# ── Session state (pending confirmations) ────────────────────────────────────
pending_action = None  # Stores {"type": "buy"/"sell", "ticker": ..., "qty": ..., "price": ...}
chat_history = []      # Recent chat for AI context


# ══════════════════════════════════════════════════════════════════════════════
#  DATA LOADERS
# ══════════════════════════════════════════════════════════════════════════════

def load_portfolio_state() -> dict:
    """Load the current portfolio state from JSON."""
    try:
        if os.path.exists(PORTFOLIO_STATE_FILE):
            with open(PORTFOLIO_STATE_FILE, "r", encoding="utf-8-sig") as f:
                return json.load(f)
    except Exception as e:
        print(f"[CHAT] Error loading portfolio state: {e}")
    return {}


def load_performance() -> list:
    """Load the performance history."""
    try:
        if os.path.exists(PERFORMANCE_FILE):
            with open(PERFORMANCE_FILE, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
    except Exception as e:
        print(f"[CHAT] Error loading performance: {e}")
    return []


def get_portfolio_summary() -> dict:
    """Build a human-readable portfolio summary for AI context."""
    state = load_portfolio_state()
    perf = load_performance()
    last_perf = perf[-1] if perf else {}

    positions = state.get("positions", {})
    cash = float(state.get("cash_usd", 0))
    initial_budget = float(state.get("initial_budget", 0))
    wins = int(state.get("wins", 0))
    losses = int(state.get("losses", 0))
    closed_trades = state.get("closed_trades", [])
    order_history = state.get("order_history", [])

    # Calculate invested value
    invested = 0.0
    position_details = []
    for tkr, p in positions.items():
        qty = int(p.get("qty", 0))
        avg_cost = float(p.get("avg_cost", 0))
        current_price = float(p.get("current_price", 0))
        market_value = qty * current_price
        cost_basis = qty * avg_cost
        pnl = market_value - cost_basis
        pnl_pct = (pnl / cost_basis * 100) if cost_basis > 0 else 0
        invested += market_value
        position_details.append({
            "ticker": tkr,
            "qty": qty,
            "avg_cost": round(avg_cost, 2),
            "current_price": round(current_price, 2),
            "market_value": round(market_value, 2),
            "pnl": round(pnl, 2),
            "pnl_pct": round(pnl_pct, 2),
            "strategy": p.get("strategy", ""),
            "buy_date": p.get("buy_date", ""),
            "stop_loss": round(float(p.get("stop_loss", 0)), 2),
            "take_profit": round(float(p.get("take_profit", 0)), 2),
        })

    total = cash + invested
    total_trades = wins + losses
    win_rate = round(wins / total_trades * 100, 1) if total_trades > 0 else 0

    # Realized P&L
    realized_profit = sum(float(t.get("pnl", 0)) for t in closed_trades if float(t.get("pnl", 0)) > 0)
    realized_loss = sum(abs(float(t.get("pnl", 0))) for t in closed_trades if float(t.get("pnl", 0)) < 0)

    regime = last_perf.get("regime", "UNKNOWN")

    return {
        "total_value": round(total, 2),
        "cash": round(cash, 2),
        "invested": round(invested, 2),
        "initial_budget": round(initial_budget, 2),
        "separated_profit": round(max(0, total - initial_budget), 2) if initial_budget > 0 else 0,
        "positions": position_details,
        "position_count": len(positions),
        "wins": wins,
        "losses": losses,
        "total_trades": total_trades,
        "win_rate": win_rate,
        "realized_profit": round(realized_profit, 2),
        "realized_loss": round(realized_loss, 2),
        "regime": regime,
        "recent_orders": order_history[-20:],
        "recent_closed": closed_trades[-10:],
    }


def get_stock_price(ticker: str) -> float:
    """Try to get current price from portfolio state or TradingView scan."""
    state = load_portfolio_state()
    positions = state.get("positions", {})

    # Check if we hold this stock
    ticker_upper = ticker.upper()
    if ticker_upper in positions:
        return float(positions[ticker_upper].get("current_price", 0))

    # Try TradingView scan
    try:
        sys.path.insert(0, os.path.join(PROJECT_ROOT, "agent"))
        from market_data import plain_ticker, tradingview_scan
        rows = tradingview_scan([ticker_upper], ["close"])
        price = float(rows.get(plain_ticker(ticker_upper), {}).get("close", 0))
        if price > 0:
            return price
    except Exception as e:
        print(f"[CHAT] Price lookup failed for {ticker}: {e}")
    return 0.0

# ══════════════════════════════════════════════════════════════════════════════
#  TRADE INTEGRATION (Council Check & Bot Queue)
# ══════════════════════════════════════════════════════════════════════════════

PENDING_MANUAL_BUYS_FILE = os.path.join(PROJECT_ROOT, "pending_manual_buys.json")

def queue_buy(ticker: str, qty: int, price: float) -> dict:
    """Queue a manual buy order to be processed by the bot in the next cycle."""
    try:
        order = {
            "ticker": ticker.upper(),
            "qty": qty,
            "price": price,
            "timestamp": datetime.datetime.now().isoformat()
        }

        buys = []
        if os.path.exists(PENDING_MANUAL_BUYS_FILE):
            try:
                with open(PENDING_MANUAL_BUYS_FILE, "r", encoding="utf-8") as f:
                    buys = json.load(f)
            except Exception:
                buys = []

        buys.append(order)

        # Write safely
        temp_filepath = PENDING_MANUAL_BUYS_FILE + ".tmp"
        with open(temp_filepath, "w", encoding="utf-8") as f:
            json.dump(buys, f, indent=2)
        if os.path.exists(PENDING_MANUAL_BUYS_FILE):
            os.remove(PENDING_MANUAL_BUYS_FILE)
        os.rename(temp_filepath, PENDING_MANUAL_BUYS_FILE)

        return {
            "success": True,
            "message": f"✅ Buy order for **{qty}x {ticker.upper()}** @ Rs {price:.2f} (Total: Rs {qty * price:,.2f}) has been successfully queued! The bot will search for it and buy it in the next cycle.",
        }
    except Exception as e:
        print(f"[CHAT] Error queuing buy: {e}\n{traceback.format_exc()}")
        return {"success": False, "message": f"❌ Error queuing buy: {str(e)}"}


def run_council_check(ticker: str) -> dict:
    """
    Score the stock across tiers and run the Council of Five vote on it.
    """
    try:
        sys.path.insert(0, os.path.join(PROJECT_ROOT, "agent"))
        from alpha import AlphaEngine
        from council import CouncilOfFive
        from regime import RegimeEngine
        from execution import SimExecutor, Executor
        from settings import CONFIG

        # 1. Load portfolio
        execution_mode = CONFIG.get("execution_mode", "signals_only")
        if execution_mode == "signals_only":
            executor = SimExecutor(budget=0)
        else:
            executor = Executor(budget=0)
        portfolio = executor.get_portfolio()

        # 2. Detect regime
        print(f"[CHAT-COUNCIL] Detecting market regime...")
        regime_engine = RegimeEngine()
        regime = regime_engine.detect()

        # 3. Score stock
        print(f"[CHAT-COUNCIL] Scoring {ticker} with AlphaEngine...")
        alpha_engine = AlphaEngine()
        scored_stock = None
        for tier in (3, 2, 1):
            try:
                scored = alpha_engine.score(ticker, tier)
                if scored:
                    scored_stock = scored
                    break
            except Exception as e:
                print(f"[CHAT-COUNCIL] AlphaEngine scoring failed for {ticker} tier {tier}: {e}")

        if not scored_stock:
            return {
                "scored": False,
                "approved": False,
                "ticker": ticker.upper(),
                "error": f"Could not generate Alpha score for **{ticker}**. It may not meet minimum price, volume, or quality filters."
            }

        # 4. Vote
        print(f"[CHAT-COUNCIL] Running Council of Five vote for {ticker}...")
        council = CouncilOfFive()
        signals = council.vote([scored_stock], portfolio, regime)

        # Check if approved
        approved = False
        for s in signals:
            if s.ticker.upper() == ticker.upper() and s.action == "BUY":
                approved = True
                break

        # Extract local votes for detail printout
        consensus = council._local_edge_score(scored_stock, regime, portfolio)
        threshold = 0.56 if scored_stock.strategy_setup == "orb_long_breakout" else {
            "BULL": 0.62,
            "NEUTRAL": 0.66,
            "BEAR": 0.70,
            "CRASH": 0.76,
        }.get(regime.state, 0.58)

        # Apply learning and reliability adjustments
        learn_adj = council.learning.adjustment(scored_stock.ticker, scored_stock.strategy_setup or f"local_{regime.state.lower()}_alpha")
        reliability_penalty = council.learning.reliability_penalty(scored_stock.ticker, scored_stock.strategy_setup or f"local_{regime.state.lower()}_alpha")
        threshold += max(0.0, -learn_adj) + reliability_penalty

        votes = council._local_votes(
            scored_stock,
            consensus,
            f"Edge {consensus:.2f}, Threshold {threshold:.2f}",
            regime
        )

        return {
            "scored": True,
            "approved": approved,
            "ticker": ticker.upper(),
            "consensus_score": consensus,
            "threshold": threshold,
            "votes": votes,
            "scored_stock": scored_stock,
            "error": None
        }

    except Exception as e:
        print(f"[CHAT-COUNCIL] Council check failed for {ticker}: {e}\n{traceback.format_exc()}")
        return {
            "scored": False,
            "approved": False,
            "ticker": ticker.upper(),
            "error": f"Error running council check: {str(e)}"
        }


def execute_sell(ticker: str, qty: int = 0) -> dict:
    """Execute a sell order through SimExecutor."""
    try:
        sys.path.insert(0, os.path.join(PROJECT_ROOT, "agent"))
        from execution import SimExecutor

        executor = SimExecutor(budget=0)
        portfolio = executor.get_portfolio()

        ticker_upper = ticker.upper()
        if ticker_upper not in portfolio.positions:
            return {
                "success": False,
                "message": f"❌ You don't hold any {ticker_upper} shares.",
            }

        pos = portfolio.positions[ticker_upper]
        sell_qty = qty if qty > 0 else pos.qty
        sell_qty = min(sell_qty, pos.qty)

        success = executor.sell(ticker_upper, sell_qty, "User requested sell via chat prompt")
        if success:
            pnl = (pos.current_price - pos.avg_cost) * sell_qty
            portfolio = executor.get_portfolio()
            return {
                "success": True,
                "message": f"✅ Sold {sell_qty}x {ticker_upper} @ Rs {pos.current_price:.2f}. Realized P&L: Rs {pnl:+,.2f}. Cash now: Rs {portfolio.cash_usd:,.2f}",
            }
        else:
            return {"success": False, "message": f"❌ Sell failed for {ticker_upper}."}
    except Exception as e:
        print(f"[CHAT] Sell execution error: {e}\n{traceback.format_exc()}")
        return {"success": False, "message": f"❌ Error executing sell: {str(e)}"}


# ══════════════════════════════════════════════════════════════════════════════
#  INTENT DETECTION
# ══════════════════════════════════════════════════════════════════════════════

def detect_intent(message: str) -> dict:
    """
    Parse user message for buy/sell/question intent.
    Returns: {"intent": "buy"|"sell"|"confirm"|"cancel"|"question", ...}
    """
    msg = message.strip().lower()

    # Confirmation responses
    if msg in ("yes", "y", "confirm", "ok", "sure", "do it", "go ahead", "proceed"):
        return {"intent": "confirm"}
    if msg in ("no", "n", "cancel", "stop", "nevermind", "nah", "nope"):
        return {"intent": "cancel"}

    # Buy intent: "buy RELIANCE", "buy 10 TCS", "purchase 5 INFY"
    buy_match = re.match(
        r"(?:buy|purchase|get|acquire)\s+(?:(\d+)\s+)?([A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z]+)?)",
        msg, re.IGNORECASE
    )
    if buy_match:
        qty = int(buy_match.group(1)) if buy_match.group(1) else 0
        ticker = buy_match.group(2).upper()
        return {"intent": "buy", "ticker": ticker, "qty": qty}

    # Sell intent: "sell INFY", "sell 5 TCS", "sell all RELIANCE"
    sell_match = re.match(
        r"(?:sell|exit|dump|close)\s+(?:all\s+)?(?:(\d+)\s+)?([A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z]+)?)",
        msg, re.IGNORECASE
    )
    if sell_match:
        qty_str = sell_match.group(1)
        ticker = sell_match.group(2).upper()
        qty = int(qty_str) if qty_str else 0  # 0 = sell all
        if "all" in msg:
            qty = 0
        return {"intent": "sell", "ticker": ticker, "qty": qty}

    # Portfolio status keywords
    if any(kw in msg for kw in ["portfolio", "status", "balance", "holdings", "wallet", "how much"]):
        return {"intent": "status"}

    # Default: treat as a question for AI
    return {"intent": "question", "message": message}


# ══════════════════════════════════════════════════════════════════════════════
#  OPENROUTER CHAT
# ══════════════════════════════════════════════════════════════════════════════

SYSTEM_PROMPT = """You are DhaneyBot's AI assistant, integrated into a stock trading dashboard for the Indian stock market (NSE/BSE).

You help the user understand their portfolio, explain trade decisions, and give analysis on their holdings.

IMPORTANT RULES:
- You are NOT a financial advisor. Always add a brief disclaimer for investment advice.
- Be concise but helpful. Use bullet points and numbers.
- When discussing stocks, mention current P&L, buy price, current price, and holding period.
- If the user asks "why did you buy X?", look at the strategy and reasoning from the trade history.
- If asked "should I sell X?", analyze the P&L, trend, and give a balanced view.
- Use Rs (₹) for currency, not $.
- Keep responses under 200 words unless the user asks for detailed analysis.
- Be friendly and professional. You can use emojis sparingly (📊, 📈, 📉, ✅, ⚠️).

CURRENT PORTFOLIO STATE:
{portfolio_context}

RECENT TRADE HISTORY:
{trade_context}

Respond naturally to the user's question based on the above data."""


def ask_ai(user_message: str) -> str:
    """Send a question to OpenRouter AI with portfolio context."""
    if not OPENROUTER_API_KEY:
        return "⚠️ OpenRouter API key not configured. Add OPENROUTER_API_KEY to your .env file."

    try:
        summary = get_portfolio_summary()

        # Build portfolio context string
        portfolio_lines = [
            f"Total Portfolio Value: Rs {summary['total_value']:,.2f}",
            f"Cash Available: Rs {summary['cash']:,.2f}",
            f"Invested in Stocks: Rs {summary['invested']:,.2f}",
            f"Initial Budget: Rs {summary['initial_budget']:,.2f}",
            f"Separated Profit: Rs {summary['separated_profit']:,.2f}",
            f"Market Regime: {summary['regime']}",
            f"Win Rate: {summary['win_rate']}% ({summary['wins']}W / {summary['losses']}L)",
            f"Realized Profit: Rs {summary['realized_profit']:,.2f}",
            f"Realized Loss: Rs {summary['realized_loss']:,.2f}",
            f"Open Positions ({summary['position_count']}):",
        ]
        for p in summary["positions"]:
            portfolio_lines.append(
                f"  - {p['ticker']}: {p['qty']}x @ Rs {p['avg_cost']:.2f}, "
                f"Now Rs {p['current_price']:.2f}, P&L: Rs {p['pnl']:+,.2f} ({p['pnl_pct']:+.1f}%), "
                f"Strategy: {p['strategy']}, Bought: {p['buy_date']}, "
                f"SL: Rs {p['stop_loss']:.2f}, TP: Rs {p['take_profit']:.2f}"
            )
        portfolio_context = "\n".join(portfolio_lines)

        # Build trade history context
        trade_lines = []
        for o in summary["recent_orders"][-15:]:
            trade_lines.append(
                f"  {o.get('ts', '?')[:16]} | {o.get('event', '?')} {o.get('ticker', '?')} "
                f"x{o.get('qty', 0)} @ Rs {o.get('price', 0):.2f} | "
                f"PnL: Rs {o.get('pnl', 0):+,.2f} | {o.get('reason', o.get('strategy', ''))}"
            )
        trade_context = "\n".join(trade_lines) if trade_lines else "No recent trades."

        # Build the prompt
        system = SYSTEM_PROMPT.format(
            portfolio_context=portfolio_context,
            trade_context=trade_context,
        )

        messages = [{"role": "system", "content": system}]
        for h in chat_history[-6:]:
            messages.append(h)
        messages.append({"role": "user", "content": user_message})

        headers = {
            "Authorization": f"Bearer {OPENROUTER_API_KEY}",
            "HTTP-Referer": "http://localhost:3000",
            "X-Title": "DhaneyBot Chat",
        }
        
        payload = {
            "model": OPENROUTER_MODEL,
            "messages": messages,
        }
        
        response = requests.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=payload, timeout=20)
        response.raise_for_status()
        data = response.json()
        return data["choices"][0]["message"]["content"]

    except Exception as e:
        print(f"[CHAT] AI error: {e}\n{traceback.format_exc()}")
        return f"Warning: I couldn't reach the AI right now. Error: {str(e)}"


def build_status_response() -> str:
    """Build a formatted portfolio status message."""
    summary = get_portfolio_summary()
    lines = [
        f"📊 **Portfolio Status**",
        f"",
        f"💰 Total Value: **Rs {summary['total_value']:,.2f}**",
        f"💵 Cash Available: Rs {summary['cash']:,.2f}",
        f"📈 Invested: Rs {summary['invested']:,.2f}",
        f"🏦 Initial Budget: Rs {summary['initial_budget']:,.2f}",
    ]
    if summary["separated_profit"] > 0:
        lines.append(f"🔒 Separated Profit: Rs {summary['separated_profit']:,.2f}")

    lines.append(f"")
    lines.append(f"📊 Win Rate: {summary['win_rate']}% ({summary['wins']}W / {summary['losses']}L out of {summary['total_trades']} trades)")
    lines.append(f"🟢 Realized Profit: Rs {summary['realized_profit']:,.2f}")
    lines.append(f"🔴 Realized Loss: Rs {summary['realized_loss']:,.2f}")
    lines.append(f"🌐 Market Regime: {summary['regime']}")
    lines.append(f"")

    if summary["positions"]:
        lines.append(f"📋 **Open Positions ({summary['position_count']})**:")
        for p in summary["positions"]:
            icon = "🟢" if p["pnl"] >= 0 else "🔴"
            lines.append(f"  {icon} {p['ticker']}: {p['qty']}x @ Rs {p['avg_cost']:.2f} → Rs {p['current_price']:.2f} ({p['pnl_pct']:+.1f}%)")
    else:
        lines.append("📋 No open positions.")

    return "\n".join(lines)


# ══════════════════════════════════════════════════════════════════════════════
#  CHAT MESSAGE HANDLER
# ══════════════════════════════════════════════════════════════════════════════

def handle_chat_message(message: str) -> dict:
    """
    Process a chat message and return a response.
    Returns: {"reply": str, "action": None|dict}
    """
    global pending_action

    intent = detect_intent(message)

    # ── Handle confirmation of pending action ────────────────────────────────
    if intent["intent"] == "confirm" and pending_action:
        action = pending_action
        pending_action = None

        if action["type"] == "buy":
            result = queue_buy(action["ticker"], action["qty"], action["price"])
            reply = result["message"]
            chat_history.append({"role": "user", "content": message})
            chat_history.append({"role": "assistant", "content": reply})
            return {"reply": reply, "action": {"type": "buy", "success": result["success"]}}

        elif action["type"] == "sell":
            result = execute_sell(action["ticker"], action["qty"])
            reply = result["message"]
            chat_history.append({"role": "user", "content": message})
            chat_history.append({"role": "assistant", "content": reply})
            return {"reply": reply, "action": {"type": "sell", "success": result["success"]}}

    elif intent["intent"] == "cancel":
        if pending_action:
            action_desc = f"{pending_action['type']} {pending_action['ticker']}"
            pending_action = None
            reply = f"❌ Cancelled {action_desc}. No action taken."
        else:
            reply = "Nothing to cancel."
        chat_history.append({"role": "user", "content": message})
        chat_history.append({"role": "assistant", "content": reply})
        return {"reply": reply, "action": None}

    # Clear any stale pending action if user sends a new command
    if intent["intent"] in ("buy", "sell"):
        pending_action = None

    # ── BUY intent ───────────────────────────────────────────────────────────
    if intent["intent"] == "buy":
        ticker = intent["ticker"]
        qty = intent["qty"]
        price = get_stock_price(ticker)

        if price <= 0:
            reply = f"⚠️ Could not fetch price for **{ticker}**. Make sure the ticker symbol is correct (NSE format, e.g., RELIANCE, TCS, INFY)."
            chat_history.append({"role": "user", "content": message})
            chat_history.append({"role": "assistant", "content": reply})
            return {"reply": reply, "action": None}

        state = load_portfolio_state()
        cash = float(state.get("cash_usd", 0))

        if qty == 0:
            # Ask for quantity
            max_qty = int(cash // price) if price > 0 else 0
            reply = (
                f"📈 **{ticker}** is trading at **Rs {price:.2f}**.\n\n"
                f"💰 Your wallet has **Rs {cash:,.2f}** available.\n"
                f"You can buy up to **{max_qty}** shares.\n\n"
                f"How many shares would you like to buy? (type a number)"
            )
            pending_action = {"type": "buy_qty", "ticker": ticker, "price": price}
            chat_history.append({"role": "user", "content": message})
            chat_history.append({"role": "assistant", "content": reply})
            return {"reply": reply, "action": None}

        # We have quantity — validate wallet
        total_cost = qty * price
        if total_cost > cash:
            reply = (
                f"❌ **Insufficient funds!**\n\n"
                f"{qty}x {ticker} @ Rs {price:.2f} = **Rs {total_cost:,.2f}**\n"
                f"But your wallet only has **Rs {cash:,.2f}**.\n\n"
                f"Maximum you can buy: **{int(cash // price)}** shares."
            )
            chat_history.append({"role": "user", "content": message})
            chat_history.append({"role": "assistant", "content": reply})
            return {"reply": reply, "action": None}

        # ── COUNCIL CHECK ────────────────────────────────────────────────────
        check_res = run_council_check(ticker)

        if not check_res["scored"]:
            reply = (
                f"⚠️ **Council Check Unavailable**\n"
                f"{check_res.get('error', 'Could not retrieve score.')}\n\n"
                f"Do you still want to buy **{qty}x {ticker}** @ Rs {price:.2f}?\n"
                f"Total cost: **Rs {total_cost:,.2f}**\n"
                f"Remaining cash after buy: Rs {cash - total_cost:,.2f}\n\n"
                f"Reply **'yes'** to confirm and queue the trade, or **'no'** to cancel."
            )
            pending_action = {"type": "buy", "ticker": ticker, "qty": qty, "price": price}
        elif check_res["approved"]:
            reply = (
                f"🧠 **Council of Five: APPROVED** (Consensus: {check_res['consensus_score']*100:.0f}% vs Threshold: {check_res['threshold']*100:.0f}%)\n"
                f"The Council has voted to **BUY** {ticker}.\n\n"
                f"🛒 **Confirm Buy Order**\n"
                f"**{qty}x {ticker}** @ Rs {price:.2f}\n"
                f"Total cost: **Rs {total_cost:,.2f}**\n"
                f"Remaining cash after buy: Rs {cash - total_cost:,.2f}\n\n"
                f"Reply **'yes'** to confirm and queue the trade, or **'no'** to cancel."
            )
            pending_action = {"type": "buy", "ticker": ticker, "qty": qty, "price": price}
        else:
            votes_text = []
            minds_icons = {
                "buffett": "👴 Warren Buffett",
                "simons": "📐 Jim Simons",
                "tudor": "🌊 Paul Tudor Jones",
                "lynch": "📈 Peter Lynch",
                "soros": "🔮 George Soros"
            }
            for vote in check_res.get("votes", []):
                mind_name = minds_icons.get(vote["mind"], vote["mind"].capitalize())
                m_action = "BUY" if vote["conviction"] >= check_res["threshold"] else "SKIP"
                color_tag = "**" if m_action == "BUY" else ""
                votes_text.append(f"- {mind_name}: {color_tag}{m_action}{color_tag} (conviction: {vote['conviction']*100:.0f}%) - {vote['reasoning']}")

            votes_block = "\n".join(votes_text)
            reply = (
                f"❌ **Council of Five: NOT APPROVED** (Consensus: {check_res['consensus_score']*100:.0f}% vs Threshold: {check_res['threshold']*100:.0f}%)\n"
                f"The Council did not approve buying **{ticker}**.\n\n"
                f"**Minds' Votes:**\n"
                f"{votes_block}\n\n"
                f"⚠️ **Do you still want to buy the stock and override the Council?**\n"
                f"Reply **'yes'** to override and queue the trade, or **'no'** to cancel."
            )
            pending_action = {"type": "buy", "ticker": ticker, "qty": qty, "price": price}

        chat_history.append({"role": "user", "content": message})
        chat_history.append({"role": "assistant", "content": reply})
        return {"reply": reply, "action": None}

    # ── Handle quantity response for pending buy_qty ──────────────────────────
    if pending_action and pending_action.get("type") == "buy_qty":
        try:
            qty = int(message.strip())
            if qty <= 0:
                raise ValueError()
        except ValueError:
            reply = "Please enter a valid number of shares (e.g., 5, 10, 20)."
            chat_history.append({"role": "user", "content": message})
            chat_history.append({"role": "assistant", "content": reply})
            return {"reply": reply, "action": None}

        ticker = pending_action["ticker"]
        price = pending_action["price"]
        total_cost = qty * price
        state = load_portfolio_state()
        cash = float(state.get("cash_usd", 0))

        if total_cost > cash:
            pending_action = None
            reply = (
                f"❌ **Insufficient funds!**\n\n"
                f"{qty}x {ticker} @ Rs {price:.2f} = **Rs {total_cost:,.2f}**\n"
                f"But your wallet only has **Rs {cash:,.2f}**.\n\n"
                f"Maximum you can buy: **{int(cash // price)}** shares."
            )
            chat_history.append({"role": "user", "content": message})
            chat_history.append({"role": "assistant", "content": reply})
            return {"reply": reply, "action": None}

        # ── COUNCIL CHECK ────────────────────────────────────────────────────
        check_res = run_council_check(ticker)

        if not check_res["scored"]:
            reply = (
                f"⚠️ **Council Check Unavailable**\n"
                f"{check_res.get('error', 'Could not retrieve score.')}\n\n"
                f"Do you still want to buy **{qty}x {ticker}** @ Rs {price:.2f}?\n"
                f"Total cost: **Rs {total_cost:,.2f}**\n"
                f"Remaining cash after buy: Rs {cash - total_cost:,.2f}\n\n"
                f"Reply **'yes'** to confirm and queue the trade, or **'no'** to cancel."
            )
            pending_action = {"type": "buy", "ticker": ticker, "qty": qty, "price": price}
        elif check_res["approved"]:
            reply = (
                f"🧠 **Council of Five: APPROVED** (Consensus: {check_res['consensus_score']*100:.0f}% vs Threshold: {check_res['threshold']*100:.0f}%)\n"
                f"The Council has voted to **BUY** {ticker}.\n\n"
                f"🛒 **Confirm Buy Order**\n"
                f"**{qty}x {ticker}** @ Rs {price:.2f}\n"
                f"Total cost: **Rs {total_cost:,.2f}**\n"
                f"Remaining cash after buy: Rs {cash - total_cost:,.2f}\n\n"
                f"Reply **'yes'** to confirm and queue the trade, or **'no'** to cancel."
            )
            pending_action = {"type": "buy", "ticker": ticker, "qty": qty, "price": price}
        else:
            votes_text = []
            minds_icons = {
                "buffett": "👴 Warren Buffett",
                "simons": "📐 Jim Simons",
                "tudor": "🌊 Paul Tudor Jones",
                "lynch": "📈 Peter Lynch",
                "soros": "🔮 George Soros"
            }
            for vote in check_res.get("votes", []):
                mind_name = minds_icons.get(vote["mind"], vote["mind"].capitalize())
                m_action = "BUY" if vote["conviction"] >= check_res["threshold"] else "SKIP"
                color_tag = "**" if m_action == "BUY" else ""
                votes_text.append(f"- {mind_name}: {color_tag}{m_action}{color_tag} (conviction: {vote['conviction']*100:.0f}%) - {vote['reasoning']}")

            votes_block = "\n".join(votes_text)
            reply = (
                f"❌ **Council of Five: NOT APPROVED** (Consensus: {check_res['consensus_score']*100:.0f}% vs Threshold: {check_res['threshold']*100:.0f}%)\n"
                f"The Council did not approve buying **{ticker}**.\n\n"
                f"**Minds' Votes:**\n"
                f"{votes_block}\n\n"
                f"⚠️ **Do you still want to buy the stock and override the Council?**\n"
                f"Reply **'yes'** to override and queue the trade, or **'no'** to cancel."
            )
            pending_action = {"type": "buy", "ticker": ticker, "qty": qty, "price": price}

        chat_history.append({"role": "user", "content": message})
        chat_history.append({"role": "assistant", "content": reply})
        return {"reply": reply, "action": None}

    # ── SELL intent ──────────────────────────────────────────────────────────
    if intent["intent"] == "sell":
        ticker = intent["ticker"]
        qty = intent["qty"]
        state = load_portfolio_state()
        positions = state.get("positions", {})

        if ticker not in positions:
            reply = f"❌ You don't hold any **{ticker}** shares. Cannot sell."
            chat_history.append({"role": "user", "content": message})
            chat_history.append({"role": "assistant", "content": reply})
            return {"reply": reply, "action": None}

        pos = positions[ticker]
        held_qty = int(pos.get("qty", 0))
        avg_cost = float(pos.get("avg_cost", 0))
        current_price = float(pos.get("current_price", 0))
        sell_qty = qty if qty > 0 else held_qty
        sell_qty = min(sell_qty, held_qty)
        pnl = (current_price - avg_cost) * sell_qty
        pnl_pct = ((current_price - avg_cost) / avg_cost * 100) if avg_cost > 0 else 0
        pnl_icon = "🟢" if pnl >= 0 else "🔴"

        reply = (
            f"📤 **Confirm Sell Order**\n\n"
            f"You hold **{held_qty}x {ticker}** @ avg Rs {avg_cost:.2f}\n"
            f"Current price: **Rs {current_price:.2f}**\n"
            f"Selling: **{sell_qty} shares**\n"
            f"{pnl_icon} Expected P&L: **Rs {pnl:+,.2f}** ({pnl_pct:+.1f}%)\n\n"
            f"Reply **'yes'** to confirm or **'no'** to cancel."
        )
        pending_action = {"type": "sell", "ticker": ticker, "qty": sell_qty}
        chat_history.append({"role": "user", "content": message})
        chat_history.append({"role": "assistant", "content": reply})
        return {"reply": reply, "action": None}

    # ── STATUS intent ────────────────────────────────────────────────────────
    if intent["intent"] == "status":
        reply = build_status_response()
        chat_history.append({"role": "user", "content": message})
        chat_history.append({"role": "assistant", "content": reply})
        return {"reply": reply, "action": None}

    # ── QUESTION intent → AI ─────────────────────────────────────────────
    chat_history.append({"role": "user", "content": message})
    reply = ask_ai(message)
    chat_history.append({"role": "assistant", "content": reply})

    # Keep chat history manageable
    if len(chat_history) > 40:
        chat_history[:] = chat_history[-30:]

    return {"reply": reply, "action": None}


# ══════════════════════════════════════════════════════════════════════════════
#  HTTP SERVER
# ══════════════════════════════════════════════════════════════════════════════

class ChatHandler(SimpleHTTPRequestHandler):
    """HTTP handler: serves static files + chat API."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=PROJECT_ROOT, **kwargs)

    def do_POST(self):
        parsed = urlparse(self.path)

        if parsed.path == "/api/chat":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)

            try:
                data = json.loads(body.decode("utf-8"))
                message = data.get("message", "").strip()

                if not message:
                    self._json_response(400, {"error": "Empty message"})
                    return

                print(f"[CHAT] User: {message}")
                result = handle_chat_message(message)
                print(f"[CHAT] Bot: {result['reply'][:100]}...")
                self._json_response(200, result)

            except json.JSONDecodeError:
                self._json_response(400, {"error": "Invalid JSON"})
            except Exception as e:
                print(f"[CHAT] Error: {e}\n{traceback.format_exc()}")
                self._json_response(500, {"error": str(e)})
        else:
            self._json_response(404, {"error": "Not found"})

    def _json_response(self, status: int, data: dict):
        response = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(response)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(response)

    def do_OPTIONS(self):
        """Handle CORS preflight."""
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def log_message(self, format, *args):
        """Suppress default access logs for static files, keep API logs."""
        if "/api/" in str(args[0]) if args else False:
            super().log_message(format, *args)


# ══════════════════════════════════════════════════════════════════════════════
#  MAIN
# ══════════════════════════════════════════════════════════════════════════════

def main():
    print(f"\n{'='*60}")
    print(f"  DhaneyBot Chat Server")
    print(f"{'='*60}")
    print(f"  Serving files from: {PROJECT_ROOT}")
    print(f"  Dashboard: http://localhost:{PORT}/dashboard/dashboard_v6.html")
    print(f"  Chat API:  POST http://localhost:{PORT}/api/chat")
    print(f"  AI:        {'[OK] Configured' if OPENROUTER_API_KEY else '[!] No API key'}")
    print(f"  Model:     {OPENROUTER_MODEL}")
    print(f"{'='*60}\n")

    server = ThreadingHTTPServer(("0.0.0.0", PORT), ChatHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[CHAT] Server stopped.")
        server.server_close()


if __name__ == "__main__":
    main()
