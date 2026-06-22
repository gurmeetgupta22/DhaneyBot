import json
import os
import sys
import time
import traceback
from typing import List, Optional, Tuple

try:
    from .alpha import AlphaEngine, Tier1Scanner
    from .council import CouncilOfFive
    from .execution import Executor, SimExecutor
    from .models import MarketRegime, ScoredStock
    from .regime import RegimeEngine
    from .reporting import SignalExporter, Tracker
    from .scheduler import SmartScheduler
    from .settings import CONFIG, PORTFOLIO_STATE_FILE, TIER2_UNIVERSE, TIER3_UNIVERSE, log
except ImportError:
    from alpha import AlphaEngine, Tier1Scanner
    from council import CouncilOfFive
    from execution import Executor, SimExecutor
    from models import MarketRegime, ScoredStock
    from regime import RegimeEngine
    from reporting import SignalExporter, Tracker
    from scheduler import SmartScheduler
    from settings import CONFIG, PORTFOLIO_STATE_FILE, TIER2_UNIVERSE, TIER3_UNIVERSE, log

class DhaneyBot:

    def __init__(self, mode: str = "full", budget: float = 1_000_000.0, run_mode: str = "discover"):
        self.bot_mode        = mode
        self.run_mode        = run_mode
        self.scanner         = Tier1Scanner()
        self.alpha           = AlphaEngine()
        self.regime_e        = RegimeEngine()
        self.council         = CouncilOfFive()
        self.execution_mode  = CONFIG["execution_mode"]
        self.executor        = SimExecutor(budget=budget) if self.execution_mode == "signals_only" else Executor(budget=budget)
        self.signal_exporter = SignalExporter(CONFIG["paper_signal_file"])
        self.scheduler       = SmartScheduler()
        self.tracker         = Tracker()
        self._regime_cache: Optional[MarketRegime] = None
        self._regime_ts      = 0.0

    def run(self):
        log.info("DHANEYBOT — Three-Tier Regime-Aware Agent")
        log.info(f"Mode: {'PAPER' if CONFIG['broker_paper'] else 'LIVE'}")
        log.info(f"Execution mode: {self.execution_mode}")
        log.info(f"Run mode: {self.run_mode}")
        log.info("Tiers: NSE momentum smallcaps | NSE midcaps | NSE bluechip/ETF")
        log.info(f"Trade goal: up to {CONFIG['desired_daily_trades']} quality trades/day, never forced")
        log.info("Capital: Dynamic — reads live Dhan balance every cycle")

        while True:
            try:
                secs, label, call_claude = self.scheduler.next_interval()
                log.info(f"[{self.scheduler.status()}] {label}")

                if not call_claude and secs >= 60:
                    # Sleep — but still monitor existing positions
                    self._monitor_positions_only()
                    self._chunked_sleep(secs)
                    continue

                self._run_cycle(call_claude=call_claude)
                if secs > 0 and call_claude:
                    self._chunked_sleep(secs)

            except KeyboardInterrupt:
                log.info("Stopped.")
                break
            except Exception as e:
                log.error(f"Cycle error: {e}\n{traceback.format_exc()}")
                time.sleep(60)

    def _monitor_positions_only(self):
        """During off-hours: just watch stop-losses, no scanning."""
        try:
            portfolio = self.executor.get_portfolio()
            if portfolio.positions:
                self.executor.enforce_risk(portfolio)
        except Exception as e:
            log.debug(f"Position monitor error: {e}")

    def _chunked_sleep(self, secs: int):
        slept = 0
        while slept < secs:
            chunk = min(60, secs - slept)
            time.sleep(chunk)
            slept += chunk

    def _run_cycle(self, call_claude: bool = True):
        # —— 1. Portfolio (always live, reflects any deposits) —————————————————
        portfolio = self.executor.get_portfolio()
        log.info(f"  Portfolio: Rs{portfolio.total_usd:,.2f} INR | "
                 f"Cash: Rs{portfolio.cash_usd:,.2f} | "
                 f"{portfolio.open_count} positions")

        # —— 2. Risk management ———————————————————————————————————————————————
        if portfolio.positions:
            self.executor.enforce_risk(portfolio)
            portfolio = self.executor.get_portfolio()

        # ── 3. Regime detection (cache for 30 min to save time) ───────────────
        now = time.time()
        if self._regime_cache is None or now - self._regime_ts > 1800:
            log.info("  Detecting market regime...")
            self._regime_cache = self.regime_e.detect()
            self._regime_ts    = now
            log.info(f"  Regime: {self._regime_cache.state} | "
                     f"Score:{self._regime_cache.score:.2f} | "
                     f"NIFTY {self._regime_cache.spy_trend} RSI:{self._regime_cache.spy_rsi:.0f} | "
                     f"IndiaVIX:{self._regime_cache.vix_level}")
            log.info(f"  Allocation: T1:{self._regime_cache.allocation['tier1']:.0%} "
                     f"T2:{self._regime_cache.allocation['tier2']:.0%} "
                     f"T3:{self._regime_cache.allocation['tier3']:.0%}")

        regime = self._regime_cache

        if not call_claude:
            log.info("  Pre-market scan complete — skipping Claude (market not open)")
            self.tracker.record(portfolio, regime, 0, self.executor)
            self.tracker.print_dashboard(portfolio, regime)
            return

        if hasattr(self.executor, "manage_existing_positions"):
            log.info("  Managing existing holdings before looking for new buys...")
            self.executor.manage_existing_positions(portfolio)
            portfolio = self.executor.get_portfolio()

        # ── Process queued manual buys ────────────────────────────────────────
        self._process_pending_manual_buys(portfolio, regime)
        portfolio = self.executor.get_portfolio()

        # —— 4. Scan candidates across all tiers —————————————————————————————
        if hasattr(self.executor, "risk"):
            risk_status = self.executor.risk.status(portfolio)
            if not risk_status["can_trade"]:
                log.warning(f"  Risk manager halted new entries: {', '.join(risk_status['reasons'])}")
                self.tracker.record(portfolio, regime, 0, self.executor)
                self.tracker.print_dashboard(portfolio, regime)
                return

        all_candidates: List[ScoredStock] = []

        # Tier 1 — only if regime allows it
        if regime.state != "CRASH" and regime.allocation["tier1"] > 0:
            log.info("  [T1] Scanning NSE Tier1 momentum basket...")
            t1_tickers = self.scanner.scan()
            t1_candidates = self._score_tickers(t1_tickers, tier=1, min_alpha=0.40)
            log.info(f"  [T1] {len(t1_candidates)} candidates (alpha >= 0.40)")
            all_candidates.extend(t1_candidates[:10])
        else:
            log.info(f"  [T1] Skipped — regime {regime.state} suppresses high-beta smallcaps")

        # Tier 2 — small caps
        if regime.state not in ("CRASH",) and regime.allocation["tier2"] > 0:
            log.info("  [T2] Scoring broad mid/small-cap universe...")
            t2_tickers = self.scanner.scan_tier2() if CONFIG.get("broad_market_scan", True) else []
            if not t2_tickers:
                t2_tickers = TIER2_UNIVERSE
            t2_candidates = self._score_tickers(t2_tickers, tier=2, min_alpha=0.45)
            log.info(f"  [T2] {len(t2_candidates)} candidates (alpha >= 0.45)")
            all_candidates.extend(t2_candidates[:8])

        # Tier 3 — blue chips & ETFs (always run)
        log.info("  [T3] Scoring broad large-cap / ETF universe...")
        t3_all = self.scanner.scan_tier3() if CONFIG.get("broad_market_scan", True) else []
        curated_t3 = [t for tickers in TIER3_UNIVERSE.values() for t in tickers]
        if not t3_all:
            t3_all = curated_t3
        else:
            t3_all = list(dict.fromkeys(t3_all + curated_t3))
        # In BEAR/CRASH, prioritise ETF hedges
        if regime.state in ("BEAR","CRASH"):
            t3_all = TIER3_UNIVERSE["etf_hedge"] + TIER3_UNIVERSE["etf_broad"] + \
                     TIER3_UNIVERSE["etf_sector"] + t3_all
        t3_candidates = self._score_tickers(t3_all, tier=3, min_alpha=0.42)
        log.info(f"  [T3] {len(t3_candidates)} candidates (alpha >= 0.42)")
        all_candidates.extend(t3_candidates[:8])

        # Sort all by alpha
        all_candidates.sort(key=lambda c: c.alpha_score, reverse=True)
        top = all_candidates[:18]

        if not top:
            log.info("  No candidates passed scoring — skipping Council")
            self.tracker.record(portfolio, regime, 0, self.executor)
            self.tracker.print_dashboard(portfolio, regime)
            return

        log.info(f"  Sending {len(top)} candidates to Council of Five...")
        for c in top[:6]:
            log.info(f"    T{c.tier} {c.ticker:6s} Rs{c.price:.4f} | "
                     f"alpha:{c.alpha_score:.2f} relVol:{c.rel_volume:.1f}x "
                     f"RSI:{c.rsi:.0f} {c.trend} | "
                     f"fund:{c.fundamental.overall_quality}/{c.fundamental.data_confidence}")

        # —— 5. Council votes —————————————————————————————————————————————————
        signals = self.council.vote(top, portfolio, regime)
        log.info(f"  Council approved {len(signals)} signals")
        for s in signals:
            log.info(f"    {s.action:4s} T{s.tier} {s.ticker:6s} | "
                     f"{s.consensus:.0%} | Rs{s.value_usd:.0f} | {s.strategy}")

        # —— 6. Execute —————————————————————————————————————————————————──────
        market_is_open = self.executor.market_open()
        if self.execution_mode == "signals_only":
            self.signal_exporter.export(
                signals=signals,
                regime=regime,
                market_open=market_is_open,
                cycle=self.tracker.cycle + 1,
            )
            log.info("  signals_only mode active - exporting latest signals to JSON")
            
        if signals and market_is_open:
            buys = sells = 0
            for signal in signals:
                is_add_to_existing = (
                    signal.action == "BUY"
                    and CONFIG.get("allow_add_to_existing_positions", False)
                    and signal.ticker in portfolio.positions
                )
                if (
                    signal.action == "BUY"
                    and not is_add_to_existing
                    and portfolio.open_count + buys >= CONFIG["max_open_positions"]
                ):
                    log.warning(f"  Max positions reached — skipping {signal.ticker}")
                    break
                if signal.action == "BUY":
                    if hasattr(self.executor, "risk") and not self.executor.risk.can_open(signal, portfolio):
                        continue
                    if self.executor.buy(signal):
                        buys += 1
                elif signal.action == "SELL":
                    if signal.ticker in portfolio.positions:
                        pos = portfolio.positions[signal.ticker]
                        if self.executor.sell(signal.ticker, pos.qty, f"Council SELL {signal.consensus:.0%}"):
                            sells += 1
            log.info(f"  Executed: {buys} buys, {sells} sells")
        elif not market_is_open:
            log.info("  Market closed — signals queued for next open")

        # —— 7. Record & dashboard ———————————————————————————————————————————
        portfolio = self.executor.get_portfolio()
        self.tracker.record(portfolio, regime, len(signals), self.executor)
        self.tracker.print_dashboard(portfolio, regime)

    def _score_tickers(self, tickers: List[str], tier: int,
                       min_alpha: float) -> List[ScoredStock]:
        results = []
        for ticker in tickers:
            c = self.alpha.score(ticker, tier)
            if c and tier >= 2:
                if c.strategy_setup == "orb_long_breakout":
                    pass
                elif c.fundamental.overall_quality == "WEAK":
                    log.debug(f"{ticker} tier{tier}: rejected by fundamental quality gate")
                    c = None
                elif c.fundamental.data_confidence == "VERY_LOW":
                    log.debug(f"{ticker} tier{tier}: rejected by fundamental data confidence")
                    c = None
            if c and c.alpha_score >= min_alpha:
                results.append(c)
            time.sleep(0.25)
        results.sort(key=lambda c: c.alpha_score, reverse=True)
        return results

    def _process_pending_manual_buys(self, portfolio, regime):
        """Read pending manual buys from JSON, evaluate latest prices, execute them, and clear the file."""
        PROJECT_ROOT = os.path.dirname(PORTFOLIO_STATE_FILE)
        queue_file = os.path.join(PROJECT_ROOT, "pending_manual_buys.json")
        if not os.path.exists(queue_file):
            return

        try:
            with open(queue_file, "r", encoding="utf-8") as f:
                buys = json.load(f)
        except Exception as e:
            log.warning(f"Failed to read pending manual buys: {e}")
            return

        if not buys:
            return

        log.info(f"Processing {len(buys)} pending manual buy order(s)...")
        updated_buys = []

        try:
            from .models import StockSignal
        except ImportError:
            from models import StockSignal

        for buy in buys:
            ticker = buy.get("ticker", "").upper()
            target_qty = int(buy.get("qty", 0))
            if not ticker or target_qty <= 0:
                continue

            log.info(f"  Processing manual buy: {target_qty}x {ticker}")

            # 1. Search for stock and score it to get a fresh price, tier, and alpha
            scored_stock = None
            for tier in (3, 2, 1):
                try:
                    scored = self.alpha.score(ticker, tier)
                    if scored:
                        scored_stock = scored
                        break
                except Exception:
                    pass

            # 2. Get price and calculate stops
            if scored_stock:
                price = scored_stock.price
                tier = scored_stock.tier
                alpha_score = scored_stock.alpha_score
                strategy = scored_stock.strategy_setup or "manual_chat_buy"
                
                # Fetch tier risk parameters
                sl_pct = CONFIG[f"tier{tier}_stop_loss"]
                tp_pct = self.council._adaptive_take_profit_pct(tier, 1.0, alpha_score)
                tr_pct = CONFIG[f"tier{tier}_trail_stop"]
                
                stop_loss = round(price * (1 - sl_pct), 4)
                take_profit = round(price * (1 + tp_pct), 4)
                trail_stop = round(price * (1 - tr_pct), 4)
                target_1 = scored_stock.strategy_target_1
                hard_exit_time = scored_stock.strategy_hard_exit_time
            else:
                # Fallback to direct price lookup or last known price
                try:
                    try:
                        from .market_data import plain_ticker, tradingview_scan
                    except ImportError:
                        from market_data import plain_ticker, tradingview_scan
                    rows = tradingview_scan([ticker], ["close"])
                    price = float(rows.get(plain_ticker(ticker), {}).get("close", 0))
                except Exception:
                    price = float(buy.get("price") or 0.0)

                if price <= 0:
                    log.error(f"  Cannot retrieve current price for {ticker} - skipping buy")
                    updated_buys.append(buy)
                    continue

                tier = 2
                alpha_score = 0.5
                strategy = "manual_chat_buy"
                sl_pct = CONFIG.get("tier2_stop_loss", 0.035)
                tp_pct = CONFIG.get("tier2_take_profit", 0.02)
                tr_pct = CONFIG.get("tier2_trail_stop", 0.008)

                stop_loss = round(price * (1 - sl_pct), 4)
                take_profit = round(price * (1 + tp_pct), 4)
                trail_stop = round(price * (1 - tr_pct), 4)
                target_1 = 0.0
                hard_exit_time = ""

            actual_value = round(target_qty * price, 2)
            
            # Refresh portfolio state to check cash before buy
            portfolio = self.executor.get_portfolio()
            if actual_value > portfolio.cash_usd:
                log.warning(f"  Insufficient cash to buy {target_qty}x {ticker} (Needs Rs{actual_value:,.2f}, Has Rs{portfolio.cash_usd:,.2f})")
                continue

            # 3. Build StockSignal
            signal = StockSignal(
                ticker=ticker,
                tier=tier,
                action="BUY",
                consensus=1.0,
                price=price,
                qty=target_qty,
                value_usd=actual_value,
                stop_loss=stop_loss,
                take_profit=take_profit,
                trail_stop=trail_stop,
                strategy=strategy,
                reasoning=f"User manual buy executed in bot cycle",
                alpha_score=alpha_score,
                fundamental_quality=scored_stock.fundamental.overall_quality if scored_stock else "DATA_UNAVAILABLE",
                data_confidence=scored_stock.fundamental.data_confidence if scored_stock else "VERY_LOW",
                target_1=round(target_1, 4) if scored_stock else 0.0,
                hard_exit_time=hard_exit_time if scored_stock else ""
            )

            # 4. Place order
            success = self.executor.buy(signal)
            if success:
                log.info(f"  ✅ Successfully executed manual buy: {target_qty}x {ticker} @ Rs {price:.2f}")
            else:
                log.error(f"  ❌ Manual buy execution failed for {ticker}")

        # Clear or rewrite queue file
        try:
            if updated_buys:
                temp_filepath = queue_file + ".tmp"
                with open(temp_filepath, "w", encoding="utf-8") as f:
                    json.dump(updated_buys, f, indent=2)
                if os.path.exists(queue_file):
                    os.remove(queue_file)
                os.rename(temp_filepath, queue_file)
            else:
                if os.path.exists(queue_file):
                    os.remove(queue_file)
        except Exception as e:
            log.warning(f"Failed to clear pending manual buys file: {e}")

def check():
    allowed_modes = {"broker", "signals_only"}
    if CONFIG["execution_mode"] not in allowed_modes:
        print(f"\nInvalid EXECUTION_MODE='{CONFIG['execution_mode']}'. Use one of: broker, signals_only")
        sys.exit(1)

    req = {}
    if CONFIG.get("council_mode") == "openrouter":
        req["OPENROUTER_API_KEY"] = CONFIG["openrouter_key"]
    if CONFIG["execution_mode"] == "broker":
        req["DHAN_CLIENT_ID"] = CONFIG["dhan_client_id"]
        req["DHAN_ACCESS_TOKEN"] = CONFIG["dhan_access_token"]
    missing = [k for k, v in req.items() if str(v).startswith("YOUR")]
    if missing:
        print("\nMissing API keys:")
        for m in missing: print(f"  set {m}=your_key_here")
        sys.exit(1)
    if CONFIG["execution_mode"] == "broker" and not CONFIG["broker_paper"]:
        print("\nLIVE TRADING MODE — real money.")
        if input("Type YES to confirm: ").strip().upper() != "YES":
            sys.exit(0)

def _saved_position_count() -> int:
    try:
        if not os.path.exists(PORTFOLIO_STATE_FILE):
            return 0
        with open(PORTFOLIO_STATE_FILE, "r", encoding="utf-8-sig") as f:
            state = json.load(f)
        return len(state.get("positions", {}) or {})
    except Exception:
        return 0

def _saved_initial_budget(default_budget: float) -> float:
    try:
        if not os.path.exists(PORTFOLIO_STATE_FILE):
            return default_budget
        with open(PORTFOLIO_STATE_FILE, "r", encoding="utf-8-sig") as f:
            state = json.load(f)
        return float(state.get("initial_budget") or default_budget)
    except Exception:
        return default_budget

def startup_prompt() -> Tuple[str, float]:
    default_budget = float(os.getenv("TRADING_BUDGET", "0"))
    run_mode = "discover"
    if not sys.stdin.isatty():
        return "discover", default_budget

    saved_positions = _saved_position_count()
    print("\nDhaneyBot startup")
    print(f"Saved bot positions found: {saved_positions}")
    print("Combined mode: manage existing holdings first, then scan for new buys.")

    budget = default_budget
    raw = input(
        f"Total trading wallet cap in rupees [default Rs{default_budget:,.0f}; "
        "0 = keep remaining saved wallet; enter full total, not added cash]: "
    ).strip()
    if raw:
        try:
            budget = max(0.0, float(raw.replace(",", "")))
        except ValueError:
            print("Invalid amount; using default.")
            budget = default_budget
    print(f"Wallet cap set to Rs{budget:,.2f}. This is the total cap, not an added deposit.")
    return run_mode, budget
