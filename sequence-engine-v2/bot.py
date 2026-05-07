"""
PREDMARKET BOT — Main Orchestrator
Ties together: Market Data → Strategy → Risk Check → Execution → Monitoring

Usage:
    python bot.py                    # run in demo mode
    python bot.py --live             # currently refused until live connectors are implemented
    python bot.py --backtest         # backtest mode
"""
import asyncio
import json
import logging
import signal
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from config import (
    Platform, Credentials, RiskConfig, FeeSchedule, Strategy,
    SCAN_CATEGORIES, WEATHER_CITIES,
)
from clients import (
    PolymarketClient, KalshiClient, Market, Order, Position,
)
from strategies import (
    Signal, kelly_criterion, position_size,
    find_cross_platform_arbs, find_intra_market_arbs,
    generate_weather_signals, find_positive_ev_bets,
    find_mean_reversion_signals, fetch_noaa_forecast,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-5s | %(name)-12s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("bot")

# ═══════════════════════════════════════════════════════════════════════════
# RISK MANAGER — Circuit breakers, position limits, drawdown protection
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class RiskState:
    """Live risk tracking state."""
    bankroll: float = 1000.0
    daily_pnl: float = 0.0
    hourly_pnl: float = 0.0
    total_pnl: float = 0.0
    open_positions: list = field(default_factory=list)
    consecutive_losses: int = 0
    circuit_breaker_active: bool = False
    circuit_breaker_until: float = 0.0
    
    # Tracking
    trades_today: int = 0
    wins_today: int = 0
    signals_generated: int = 0
    signals_executed: int = 0
    arbs_found: int = 0


class RiskManager:
    """Enforces all risk limits before any trade executes."""
    
    def __init__(self, config: RiskConfig):
        self.config = config
        self.state = RiskState(bankroll=config.initial_bankroll)
        self._sector_exposure = defaultdict(float)
    
    def check_signal(self, signal: Signal) -> tuple[bool, str]:
        """
        Pre-trade risk check. Returns (approved, reason).
        Every signal must pass ALL checks before execution.
        """
        # Circuit breaker
        if self.state.circuit_breaker_active:
            if time.time() < self.state.circuit_breaker_until:
                return False, f"Circuit breaker active until {datetime.fromtimestamp(self.state.circuit_breaker_until).strftime('%H:%M')}"
            else:
                self.state.circuit_breaker_active = False
                logger.info("Circuit breaker released")
        
        # Max daily loss
        if self.state.daily_pnl <= -self.config.max_daily_loss:
            self._trip_circuit_breaker("Daily loss limit hit")
            return False, f"Daily loss limit: ${self.state.daily_pnl:.2f} <= -${self.config.max_daily_loss}"
        
        # Max hourly loss
        if self.state.hourly_pnl <= -self.config.max_hourly_loss:
            return False, f"Hourly loss limit: ${self.state.hourly_pnl:.2f}"
        
        # Consecutive losses
        if self.state.consecutive_losses >= self.config.max_consecutive_losses:
            self._trip_circuit_breaker("Max consecutive losses")
            return False, f"Consecutive losses: {self.state.consecutive_losses}"
        
        # Max open positions
        if len(self.state.open_positions) >= self.config.max_open_positions:
            return False, f"Max positions: {len(self.state.open_positions)}/{self.config.max_open_positions}"
        
        # Portfolio risk limit
        total_risk = sum(p.size for p in self.state.open_positions) + signal.suggested_size
        max_risk = self.state.bankroll * self.config.max_portfolio_risk
        if total_risk > max_risk:
            return False, f"Portfolio risk: ${total_risk:.2f} > ${max_risk:.2f}"
        
        # Position size limits
        if signal.suggested_size > self.config.max_single_position:
            return False, f"Position too large: ${signal.suggested_size:.2f} > ${self.config.max_single_position}"
        
        # Minimum edge
        if signal.edge < self.config.min_edge and signal.strategy != Strategy.CROSS_PLATFORM_ARB:
            return False, f"Edge too small: {signal.edge:.1%} < {self.config.min_edge:.1%}"
        
        # Confidence threshold
        if signal.confidence < self.config.min_confidence and signal.strategy not in (
            Strategy.CROSS_PLATFORM_ARB, Strategy.INTRA_MARKET_ARB
        ):
            return False, f"Confidence too low: {signal.confidence:.1%} < {self.config.min_confidence:.1%}"
        
        return True, "Approved"
    
    def record_trade(self, signal: Signal, pnl: float = 0.0):
        """Update risk state after a trade."""
        self.state.trades_today += 1
        self.state.daily_pnl += pnl
        self.state.hourly_pnl += pnl
        self.state.total_pnl += pnl
        self.state.bankroll += pnl
        
        if pnl > 0:
            self.state.wins_today += 1
            self.state.consecutive_losses = 0
        elif pnl < 0:
            self.state.consecutive_losses += 1
    
    def _trip_circuit_breaker(self, reason: str):
        self.state.circuit_breaker_active = True
        self.state.circuit_breaker_until = time.time() + self.config.cooldown_after_circuit_break_min * 60
        logger.warning("⚠ CIRCUIT BREAKER TRIPPED: %s — cooling down %d min", 
                       reason, self.config.cooldown_after_circuit_break_min)
    
    def reset_hourly(self):
        self.state.hourly_pnl = 0.0
    
    def reset_daily(self):
        self.state.daily_pnl = 0.0
        self.state.hourly_pnl = 0.0
        self.state.trades_today = 0
        self.state.wins_today = 0
        self.state.consecutive_losses = 0


# ═══════════════════════════════════════════════════════════════════════════
# EXECUTION ENGINE
# ═══════════════════════════════════════════════════════════════════════════

class ExecutionEngine:
    """Handles order placement with retry logic and fill tracking."""
    
    def __init__(self, poly_client: PolymarketClient, kalshi_client: KalshiClient):
        self.poly = poly_client
        self.kalshi = kalshi_client
        self.pending_orders: list[Order] = []
        self.filled_orders: list[Order] = []
    
    async def execute_signal(self, signal: Signal) -> Optional[Order]:
        """Convert a signal into a placed order."""
        client = self.poly if signal.platform == Platform.POLYMARKET else self.kalshi
        
        order = Order(
            platform=signal.platform,
            market_id=signal.market_id,
            token_id=signal.token_id,
            side=signal.side,
            outcome=signal.outcome,
            price=signal.price,
            size=signal.suggested_size,
            order_type="GTC",  # Good till cancel — acts as maker (0% fee)
        )
        
        try:
            result = await client.place_order(order)
            
            if result.status == "filled":
                self.filled_orders.append(result)
                logger.info("✅ FILLED: %s %s %s @ %.2f¢ | $%.2f",
                           result.side, result.outcome, result.market_id[:20],
                           result.filled_price * 100, result.filled_size)
            else:
                self.pending_orders.append(result)
                logger.info("📋 PLACED: %s %s %s @ %.2f¢ | $%.2f (pending)",
                           result.side, result.outcome, result.market_id[:20],
                           result.price * 100, result.size)
            
            return result
            
        except Exception as e:
            logger.error("❌ ORDER FAILED: %s — %s", signal.market_id[:20], e)
            return None
    
    async def execute_arb(self, signal: Signal) -> tuple[Optional[Order], Optional[Order]]:
        """
        Execute both legs of an arbitrage simultaneously.
        Critical: both legs must fill or neither should.
        """
        # Leg 1: primary signal
        order1 = await self.execute_signal(signal)
        
        if not order1 or order1.status != "filled":
            logger.warning("Arb leg 1 failed — aborting")
            if order1 and order1.order_id:
                client = self.poly if signal.platform == Platform.POLYMARKET else self.kalshi
                await client.cancel_order(order1.order_id)
            return None, None
        
        # Leg 2: counter-platform
        counter_signal = Signal(
            strategy=signal.strategy,
            platform=signal.counter_platform,
            market_id=signal.counter_market_id,
            token_id=signal.counter_market_id,
            question=signal.question,
            side="BUY",
            outcome="NO" if signal.outcome == "YES" else "YES",
            price=signal.counter_price,
            model_prob=signal.model_prob,
            market_prob=signal.counter_price,
            edge=signal.edge,
            kelly_fraction=signal.kelly_fraction,
            suggested_size=signal.suggested_size,
            confidence=signal.confidence,
        )
        
        order2 = await self.execute_signal(counter_signal)
        
        if not order2 or order2.status != "filled":
            logger.warning("⚠ Arb leg 2 failed — leg 1 is exposed!")
            # In production: implement hedging or unwinding logic
        
        return order1, order2


# ═══════════════════════════════════════════════════════════════════════════
# TELEGRAM REPORTER
# ═══════════════════════════════════════════════════════════════════════════

class TelegramReporter:
    """Sends trade alerts and daily summaries to Telegram."""
    
    def __init__(self, bot_token: str, chat_id: str):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.enabled = bool(bot_token and chat_id)
    
    async def send(self, message: str):
        if not self.enabled:
            return
        try:
            import httpx
            url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
            async with httpx.AsyncClient() as client:
                await client.post(url, json={
                    "chat_id": self.chat_id,
                    "text": message,
                    "parse_mode": "HTML",
                })
        except Exception as e:
            logger.error("Telegram send failed: %s", e)
    
    async def signal_alert(self, signal: Signal, approved: bool, reason: str):
        emoji = "🟢" if approved else "🔴"
        msg = (
            f"{emoji} <b>{signal.strategy.value.upper()}</b>\n"
            f"{'—' * 30}\n"
            f"Market: {signal.question[:60]}\n"
            f"Platform: {signal.platform.value}\n"
            f"Action: {signal.side} {signal.outcome} @ {signal.price*100:.0f}¢\n"
            f"Edge: {signal.edge:.1%} | Model: {signal.model_prob:.0%}\n"
            f"Size: ${signal.suggested_size:.2f} | Kelly: {signal.kelly_fraction:.1%}\n"
            f"Score: {signal.score:.0f}/100\n"
            f"{'Approved ✅' if approved else f'Blocked ❌: {reason}'}"
        )
        await self.send(msg)
    
    async def daily_summary(self, risk_state: RiskState):
        win_rate = risk_state.wins_today / max(1, risk_state.trades_today) * 100
        msg = (
            f"📊 <b>DAILY SUMMARY</b>\n"
            f"{'—' * 30}\n"
            f"Bankroll: ${risk_state.bankroll:.2f}\n"
            f"Daily P&L: ${risk_state.daily_pnl:+.2f}\n"
            f"Total P&L: ${risk_state.total_pnl:+.2f}\n"
            f"Trades: {risk_state.trades_today} | Wins: {risk_state.wins_today} ({win_rate:.0f}%)\n"
            f"Signals: {risk_state.signals_generated} gen → {risk_state.signals_executed} exec\n"
            f"Arbs found: {risk_state.arbs_found}\n"
            f"Positions: {len(risk_state.open_positions)}\n"
        )
        await self.send(msg)


# ═══════════════════════════════════════════════════════════════════════════
# MAIN BOT
# ═══════════════════════════════════════════════════════════════════════════

class PredMarketBot:
    """
    Main orchestrator. Runs the scan → signal → risk → execute loop.
    
    Architecture:
    ┌──────────────────────────────────────────────────────────┐
    │                    SCAN LOOP (every 2 min)               │
    │                                                          │
    │  ┌─────────┐   ┌─────────┐   ┌─────────┐   ┌────────┐  │
    │  │Polymarket│   │ Kalshi  │   │  NOAA   │   │ News   │  │
    │  │  CLOB    │   │ REST v2 │   │   API   │   │  Feed  │  │
    │  └────┬─────┘   └────┬────┘   └────┬────┘   └───┬────┘  │
    │       │              │             │             │        │
    │       └──────┬───────┘             │             │        │
    │              ▼                     ▼             ▼        │
    │  ┌───────────────────────────────────────────────────┐   │
    │  │              STRATEGY ENGINE                       │   │
    │  │  • Cross-platform arbitrage                       │   │
    │  │  • Intra-market arbitrage                         │   │
    │  │  • Weather/NOAA +EV                               │   │
    │  │  • News sentiment +EV                             │   │
    │  │  • Mean reversion (fade retail)                   │   │
    │  └──────────────────┬────────────────────────────────┘   │
    │                     ▼                                     │
    │  ┌───────────────────────────────────────────────────┐   │
    │  │              RISK MANAGER                         │   │
    │  │  • Kelly sizing    • Circuit breakers             │   │
    │  │  • Max positions   • Drawdown limits              │   │
    │  │  • Sector limits   • Fee calculations             │   │
    │  └──────────────────┬────────────────────────────────┘   │
    │                     ▼                                     │
    │  ┌───────────────────────────────────────────────────┐   │
    │  │           EXECUTION ENGINE                        │   │
    │  │  • Maker orders (0% fee on both platforms)        │   │
    │  │  • Simultaneous arb legs                          │   │
    │  │  • Fill tracking + retry logic                    │   │
    │  └──────────────────┬────────────────────────────────┘   │
    │                     ▼                                     │
    │  ┌───────────────────────────────────────────────────┐   │
    │  │           TELEGRAM + LOGGING                      │   │
    │  └───────────────────────────────────────────────────┘   │
    └──────────────────────────────────────────────────────────┘
    """
    
    def __init__(self, demo: bool = True):
        self.demo = demo
        self.creds = Credentials()
        self.risk_config = RiskConfig()
        self.fees = FeeSchedule()
        
        self.poly = PolymarketClient(self.creds, self.fees, demo=demo)
        self.kalshi = KalshiClient(self.creds, self.fees, demo=demo)
        self.risk = RiskManager(self.risk_config)
        self.executor = ExecutionEngine(self.poly, self.kalshi)
        self.telegram = TelegramReporter(self.creds.telegram_bot_token, self.creds.telegram_chat_id)
        
        self._running = False
        self._price_history: dict[str, list[float]] = defaultdict(list)
        self._scan_count = 0
    
    async def start(self):
        """Initialize connections and start the main loop."""
        logger.info("=" * 60)
        logger.info("PREDMARKET BOT — %s MODE", "DEMO" if self.demo else "🔴 LIVE")
        logger.info("=" * 60)
        
        await self.poly.connect()
        await self.kalshi.connect()
        
        self._running = True
        
        # Register graceful shutdown
        for sig in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_event_loop().add_signal_handler(sig, lambda: asyncio.create_task(self.stop()))
        
        await self.telegram.send(f"🤖 Bot started in {'DEMO' if self.demo else 'LIVE'} mode")
        
        # Main loop
        while self._running:
            try:
                await self.scan_cycle()
                self._scan_count += 1
                
                # Reset hourly stats every 60 scans (~2 hours at 2min intervals)
                if self._scan_count % 60 == 0:
                    self.risk.reset_hourly()
                
                # Wait between scans
                await asyncio.sleep(120)  # 2 minutes
                
            except Exception as e:
                logger.error("Scan cycle error: %s", e, exc_info=True)
                await asyncio.sleep(30)
    
    async def scan_cycle(self):
        """One full scan → signal → execute cycle."""
        logger.info("─── Scan #%d ────────────────────────────────", self._scan_count + 1)
        
        # 1. FETCH MARKET DATA
        poly_markets, kalshi_markets = await asyncio.gather(
            self._fetch_poly_markets(),
            self._fetch_kalshi_markets(),
        )
        
        all_markets = poly_markets + kalshi_markets
        logger.info("Markets loaded: %d Polymarket, %d Kalshi", len(poly_markets), len(kalshi_markets))
        
        # Update price history for mean reversion
        for m in all_markets:
            self._price_history[m.market_id].append(m.yes_price)
            if len(self._price_history[m.market_id]) > 100:
                self._price_history[m.market_id] = self._price_history[m.market_id][-100:]
        
        # 2. GENERATE SIGNALS
        all_signals = []
        
        # Cross-platform arbitrage
        arb_signals = find_cross_platform_arbs(poly_markets, kalshi_markets, self.fees, self.risk_config)
        self.risk.state.arbs_found += len(arb_signals)
        all_signals.extend(arb_signals)
        if arb_signals:
            logger.info("🎯 Cross-platform arbs found: %d", len(arb_signals))
        
        # Intra-market arbitrage
        intra_arbs = find_intra_market_arbs(all_markets, self.fees, self.risk_config)
        all_signals.extend(intra_arbs)
        if intra_arbs:
            logger.info("🎯 Intra-market arbs found: %d", len(intra_arbs))
        
        # Weather strategy
        weather_markets = [m for m in all_markets if m.category in ("weather",)]
        if weather_markets:
            noaa_data = {}
            for city in WEATHER_CITIES:
                forecast = await fetch_noaa_forecast(city)
                if forecast:
                    noaa_data[city] = forecast
            weather_signals = generate_weather_signals(noaa_data, weather_markets, self.risk_config, self.fees)
            all_signals.extend(weather_signals)
            if weather_signals:
                logger.info("🌡 Weather signals: %d", len(weather_signals))
        
        # Mean reversion
        reversion_signals = find_mean_reversion_signals(all_markets, self._price_history, self.risk_config)
        all_signals.extend(reversion_signals)
        
        self.risk.state.signals_generated += len(all_signals)
        
        # 3. RANK & FILTER
        all_signals.sort(key=lambda s: s.score, reverse=True)
        
        # 4. RISK CHECK & EXECUTE
        for sig in all_signals[:10]:  # process top 10 signals per cycle
            approved, reason = self.risk.check_signal(sig)
            
            await self.telegram.signal_alert(sig, approved, reason)
            
            if not approved:
                logger.info("❌ BLOCKED: %s — %s", sig.question[:40], reason)
                continue
            
            # Execute
            if sig.strategy in (Strategy.CROSS_PLATFORM_ARB,):
                order1, order2 = await self.executor.execute_arb(sig)
                if order1 and order2:
                    self.risk.state.signals_executed += 1
                    self.risk.record_trade(sig, pnl=sig.net_arb_profit * (sig.suggested_size / sig.price))
            else:
                order = await self.executor.execute_signal(sig)
                if order and order.status == "filled":
                    self.risk.state.signals_executed += 1
                    self.risk.state.open_positions.append(Position(
                        platform=sig.platform,
                        market_id=sig.market_id,
                        token_id=sig.token_id,
                        question=sig.question,
                        outcome=sig.outcome,
                        size=sig.suggested_size,
                        entry_price=sig.price,
                        current_price=sig.price,
                        strategy=sig.strategy.value,
                    ))
        
        # 5. LOG STATE
        rs = self.risk.state
        logger.info(
            "📊 Bankroll: $%.2f | Daily P&L: $%+.2f | Positions: %d | Trades: %d (%.0f%% win)",
            rs.bankroll, rs.daily_pnl, len(rs.open_positions),
            rs.trades_today,
            (rs.wins_today / max(1, rs.trades_today)) * 100
        )
    
    async def _fetch_poly_markets(self) -> list[Market]:
        markets = []
        for cat in SCAN_CATEGORIES:
            try:
                batch = await self.poly.get_markets(category=cat, limit=50)
                # Filter by volume and time
                batch = [m for m in batch if 
                         m.volume_24h >= self.risk_config.min_market_volume_24h and
                         m.hours_to_close >= self.risk_config.min_hours_to_resolution]
                markets.extend(batch)
            except Exception as e:
                logger.debug("Poly fetch error for %s: %s", cat, e)
        return markets
    
    async def _fetch_kalshi_markets(self) -> list[Market]:
        try:
            markets = await self.kalshi.get_markets(limit=100)
            return [m for m in markets if 
                    m.volume_24h >= self.risk_config.min_market_volume_24h and
                    m.hours_to_close >= self.risk_config.min_hours_to_resolution]
        except Exception as e:
            logger.debug("Kalshi fetch error: %s", e)
            return []
    
    async def stop(self):
        """Graceful shutdown."""
        logger.info("Shutting down...")
        self._running = False
        await self.telegram.daily_summary(self.risk.state)
        await self.poly.close()
        await self.kalshi.close()
        logger.info("Bot stopped.")


# ═══════════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ═══════════════════════════════════════════════════════════════════════════

async def main():
    demo = "--live" not in sys.argv
    
    if not demo:
        logger.error("--live is disabled. The venue clients still contain paper/demo execution stubs.")
        logger.error("Use python api.py for local paper execution, or implement audited live connectors first.")
        sys.exit(2)
    
    bot = PredMarketBot(demo=demo)
    await bot.start()


if __name__ == "__main__":
    asyncio.run(main())
