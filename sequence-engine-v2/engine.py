#!/usr/bin/env python3
"""
SEQUENCE ENGINE — Prediction Market Infrastructure
Connects public + private feeds. Detects shifts. Analyzes. Executes.

Venues:  Polymarket (Gamma API + CLOB) | Kalshi (REST v2)
Models:  Cross-platform arb | Intra-market arb | NOAA weather | +EV sentiment | Mean reversion
Brain:   Claude API for market analysis + news synthesis
Data:    NOAA NWS | NewsAPI | RSS feeds

Usage:
    pip install httpx anthropic rich python-dotenv
    python engine.py                    # demo scan (read-only)
    python api.py                       # local paper-trading API
    python engine.py --analyze "BTC"    # analyze a specific market
"""

import asyncio
import json
import logging
import math
import os
import sqlite3
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

import httpx

# Optional: Claude API for analysis
try:
    import anthropic
    HAS_CLAUDE = True
except ImportError:
    HAS_CLAUDE = False

# Optional: rich for pretty terminal output
try:
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.layout import Layout
    from rich.live import Live
    console = Console()
    HAS_RICH = True
except ImportError:
    HAS_RICH = False
    class console:
        @staticmethod
        def print(*a, **kw): print(*a)

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-5s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("engine")

# ═══════════════════════════════════════════════════════════════════════════
# CONFIG
# ═══════════════════════════════════════════════════════════════════════════

POLY_GAMMA   = "https://gamma-api.polymarket.com"
POLY_CLOB    = "https://clob.polymarket.com"
KALSHI_API   = "https://trading-api.kalshi.com/trade-api/v2"
NOAA_API     = "https://api.weather.gov"
NEWSAPI      = "https://newsapi.org/v2"

POLY_KEY     = os.getenv("POLY_PRIVATE_KEY", "")
KALSHI_KEY   = os.getenv("KALSHI_API_KEY", "")
CLAUDE_KEY   = os.getenv("ANTHROPIC_API_KEY", "")
NEWS_KEY     = os.getenv("NEWSAPI_KEY", "")
TG_TOKEN     = os.getenv("TELEGRAM_BOT_TOKEN", "")
TG_CHAT      = os.getenv("TELEGRAM_CHAT_ID", "")

DB_PATH      = Path("engine_state.db")

# ═══════════════════════════════════════════════════════════════════════════
# DATA MODELS
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class Market:
    id: str
    question: str
    slug: str
    venue: str              # "polymarket" or "kalshi"
    category: str
    yes_price: float
    no_price: float
    best_bid: float
    best_ask: float
    spread: float
    volume_24h: float
    liquidity: float
    open_interest: float
    end_date: str
    description: str = ""
    token_ids: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    @property
    def sum_price(self) -> float:
        return self.yes_price + self.no_price

    @property
    def mid(self) -> float:
        return (self.best_bid + self.best_ask) / 2 if self.best_bid else self.yes_price

    @property
    def hours_left(self) -> float:
        try:
            end = datetime.fromisoformat(self.end_date.replace("Z", "+00:00"))
            return max(0, (end - datetime.now(timezone.utc)).total_seconds() / 3600)
        except:
            return 9999.0


@dataclass
class Signal:
    strategy: str
    venue: str
    market_id: str
    question: str
    side: str           # BUY / SELL
    outcome: str        # YES / NO
    price: float
    model_prob: float
    edge: float
    kelly: float
    size_usd: float
    ev: float
    score: int
    reasoning: str
    confidence: float = 0.0
    counter_venue: str = ""
    counter_id: str = ""
    counter_price: float = 0.0
    ts: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass
class NewsItem:
    title: str
    source: str
    url: str
    published: str
    relevance: float = 0.0
    sentiment: str = "neutral"
    market_ids: list = field(default_factory=list)


# ═══════════════════════════════════════════════════════════════════════════
# POLYMARKET CLIENT (Gamma API — public, free, no auth)
# ═══════════════════════════════════════════════════════════════════════════

class PolymarketClient:
    """Connects to the real Polymarket Gamma API. No auth required for reads."""

    def __init__(self):
        self.http = httpx.AsyncClient(
            timeout=15.0,
            headers={"Accept": "application/json"},
        )

    async def get_markets(self, limit=100, order="volume24hr", category=None) -> list[Market]:
        """Fetch active markets sorted by volume."""
        params = {
            "active": "true",
            "closed": "false",
            "limit": str(limit),
            "order": order,
            "ascending": "false",
        }
        if category:
            params["tag_slug"] = category

        resp = await self.http.get(f"{POLY_GAMMA}/markets", params=params)
        resp.raise_for_status()
        raw_markets = resp.json()

        markets = []
        for m in raw_markets:
            try:
                prices = json.loads(m.get("outcomePrices", "[]"))
                token_ids = json.loads(m.get("clobTokenIds", "[]"))
                yes_p = float(prices[0]) if prices else 0
                no_p = float(prices[1]) if len(prices) > 1 else 1 - yes_p
                bid = float(m.get("bestBid", 0))
                ask = float(m.get("bestAsk", 0))

                markets.append(Market(
                    id=m.get("conditionId", m.get("id", "")),
                    question=m.get("question", ""),
                    slug=m.get("slug", ""),
                    venue="polymarket",
                    category=self._infer_category(m),
                    yes_price=yes_p,
                    no_price=no_p,
                    best_bid=bid,
                    best_ask=ask,
                    spread=round(ask - bid, 4) if ask and bid else 0,
                    volume_24h=float(m.get("volume24hr", 0)),
                    liquidity=float(m.get("liquidityNum", 0)),
                    open_interest=float(m.get("openInterest", 0) or 0),
                    end_date=m.get("endDate", ""),
                    description=m.get("description", "")[:500],
                    token_ids=token_ids,
                    raw=m,
                ))
            except (ValueError, KeyError, json.JSONDecodeError) as e:
                log.debug("Skip malformed market: %s", e)
        return markets

    async def get_orderbook(self, token_id: str) -> dict:
        """Fetch live order book from CLOB (public endpoint)."""
        resp = await self.http.get(f"{POLY_CLOB}/book", params={"token_id": token_id})
        resp.raise_for_status()
        return resp.json()

    async def search_markets(self, query: str, limit=20) -> list[Market]:
        """Search markets by keyword."""
        # Gamma doesn't have a search endpoint, so fetch all and filter
        all_markets = await self.get_markets(limit=200)
        q = query.lower()
        return [m for m in all_markets if q in m.question.lower() or q in m.description.lower()][:limit]

    def _infer_category(self, m: dict) -> str:
        q = (m.get("question", "") + " " + m.get("slug", "")).lower()
        if any(w in q for w in ("bitcoin", "btc", "eth", "crypto", "solana")): return "crypto"
        if any(w in q for w in ("fed", "gdp", "cpi", "unemployment", "rate")): return "economics"
        if any(w in q for w in ("temp", "rain", "weather", "snow", "hurricane")): return "weather"
        if any(w in q for w in ("trump", "biden", "election", "president", "senate")): return "politics"
        if any(w in q for w in ("win", "game", "match", "nba", "nfl", "fifa", "laker")): return "sports"
        if any(w in q for w in ("s&p", "stock", "earnings", "gold", "oil", "nasdaq")): return "finance"
        if any(w in q for w in ("iran", "war", "airspace", "strait", "nato")): return "geopolitics"
        return "other"

    async def close(self):
        await self.http.aclose()


# ═══════════════════════════════════════════════════════════════════════════
# KALSHI CLIENT (REST v2 — needs auth for trading, public for reads)
# ═══════════════════════════════════════════════════════════════════════════

class KalshiClient:
    """Kalshi REST v2. Markets endpoint is semi-public."""

    def __init__(self):
        self.http = httpx.AsyncClient(timeout=15.0)
        self.base = KALSHI_API

    async def get_markets(self, limit=100, status="open") -> list[Market]:
        """Fetch Kalshi markets. May require auth for full access."""
        try:
            resp = await self.http.get(
                f"{self.base}/markets",
                params={"limit": limit, "status": status},
            )
            if resp.status_code != 200:
                log.debug("Kalshi markets fetch returned %d", resp.status_code)
                return []
            data = resp.json()
            markets = []
            for m in data.get("markets", []):
                yes_bid = float(m.get("yes_bid", 0))
                yes_ask = float(m.get("yes_ask", 0))
                # Kalshi prices can be in cents or dollars depending on version
                if yes_bid > 1:
                    yes_bid /= 100
                    yes_ask /= 100
                markets.append(Market(
                    id=m.get("ticker", ""),
                    question=m.get("title", ""),
                    slug=m.get("ticker", ""),
                    venue="kalshi",
                    category=m.get("category", "other"),
                    yes_price=yes_ask,
                    no_price=1 - yes_bid if yes_bid else 1 - yes_ask,
                    best_bid=yes_bid,
                    best_ask=yes_ask,
                    spread=round(yes_ask - yes_bid, 4),
                    volume_24h=float(m.get("volume_24h", 0)),
                    liquidity=float(m.get("open_interest", 0)),
                    open_interest=float(m.get("open_interest", 0)),
                    end_date=m.get("close_time", ""),
                    raw=m,
                ))
            return markets
        except Exception as e:
            log.debug("Kalshi fetch error: %s", e)
            return []

    async def close(self):
        await self.http.aclose()


# ═══════════════════════════════════════════════════════════════════════════
# NEWS AGGREGATOR
# ═══════════════════════════════════════════════════════════════════════════

class NewsAggregator:
    """Pulls news relevant to active markets from multiple sources."""

    def __init__(self):
        self.http = httpx.AsyncClient(timeout=10.0)

    async def search_news(self, query: str, limit=5) -> list[NewsItem]:
        """Search NewsAPI for relevant articles."""
        if not NEWS_KEY:
            return await self._fallback_search(query, limit)
        try:
            resp = await self.http.get(f"{NEWSAPI}/everything", params={
                "q": query, "sortBy": "publishedAt", "pageSize": limit,
                "apiKey": NEWS_KEY, "language": "en",
            })
            resp.raise_for_status()
            articles = resp.json().get("articles", [])
            return [NewsItem(
                title=a.get("title", ""),
                source=a.get("source", {}).get("name", ""),
                url=a.get("url", ""),
                published=a.get("publishedAt", ""),
            ) for a in articles[:limit]]
        except Exception as e:
            log.debug("NewsAPI error: %s", e)
            return []

    async def _fallback_search(self, query: str, limit=5) -> list[NewsItem]:
        """Fallback: use a free RSS feed or return empty."""
        return []

    async def get_market_news(self, market: Market) -> list[NewsItem]:
        """Extract keywords from market question and search for news."""
        # Extract meaningful keywords
        stopwords = {"will", "the", "by", "on", "in", "a", "an", "to", "of", "is", "be", "or"}
        words = [w.strip("?,.!") for w in market.question.lower().split() if len(w) > 2 and w not in stopwords]
        query = " ".join(words[:5])
        items = await self.search_news(query, limit=5)
        for item in items:
            item.market_ids.append(market.id)
        return items

    async def close(self):
        await self.http.aclose()


# ═══════════════════════════════════════════════════════════════════════════
# CLAUDE ANALYST — AI-powered market analysis
# ═══════════════════════════════════════════════════════════════════════════

class ClaudeAnalyst:
    """Uses Claude API to analyze markets, generate probability estimates, synthesize news."""

    def __init__(self):
        self.client = anthropic.Anthropic(api_key=CLAUDE_KEY) if HAS_CLAUDE and CLAUDE_KEY else None

    def analyze_market(self, market: Market, news: list[NewsItem] = None) -> dict:
        """
        Ask Claude for a probability estimate + reasoning.
        Returns: {probability, confidence, reasoning, factors}
        """
        if not self.client:
            return {"probability": market.yes_price, "confidence": 0.3, "reasoning": "No Claude API key — using market price as baseline", "factors": []}

        news_context = ""
        if news:
            news_context = "\n\nRecent news:\n" + "\n".join(f"- {n.title} ({n.source}, {n.published[:10]})" for n in news[:5])

        prompt = f"""Analyze this prediction market and estimate the true probability of the outcome.

Market: {market.question}
Current YES price: {market.yes_price:.3f} (market implies {market.yes_price:.1%} probability)
Current NO price: {market.no_price:.3f}
24h Volume: ${market.volume_24h:,.0f}
Liquidity: ${market.liquidity:,.0f}
Resolution: {market.end_date[:10] if market.end_date else 'Unknown'}
Description: {market.description[:300]}
{news_context}

Respond in this exact JSON format only:
{{"probability": 0.XX, "confidence": 0.XX, "reasoning": "...", "factors": ["factor1", "factor2", "factor3"]}}

probability = your estimated true probability (0.01 to 0.99)
confidence = how confident you are in your estimate (0.3 to 0.95)
reasoning = 2-3 sentence explanation
factors = key factors driving your estimate"""

        try:
            response = self.client.messages.create(
                model="claude-sonnet-4-20250514",
                max_tokens=500,
                messages=[{"role": "user", "content": prompt}],
            )
            text = response.content[0].text.strip()
            # Parse JSON from response
            if "```" in text:
                text = text.split("```")[1].replace("json", "").strip()
            return json.loads(text)
        except Exception as e:
            log.warning("Claude analysis failed: %s", e)
            return {"probability": market.yes_price, "confidence": 0.3, "reasoning": f"Analysis failed: {e}", "factors": []}

    def synthesize_news_for_market(self, market: Market, news: list[NewsItem]) -> str:
        """Generate a news summary relevant to a specific market."""
        if not self.client or not news:
            return "No news synthesis available."

        prompt = f"""Summarize how these news items relate to this prediction market in 2-3 sentences.

Market: {market.question}
Current price: {market.yes_price:.1%}

News:
{chr(10).join(f'- {n.title} ({n.source})' for n in news[:5])}

Be specific about how each piece of news might move the probability up or down."""

        try:
            response = self.client.messages.create(
                model="claude-sonnet-4-20250514",
                max_tokens=300,
                messages=[{"role": "user", "content": prompt}],
            )
            return response.content[0].text.strip()
        except:
            return "News synthesis unavailable."


# ═══════════════════════════════════════════════════════════════════════════
# QUANT MODELS
# ═══════════════════════════════════════════════════════════════════════════

def kelly(prob: float, price: float, divisor: float = 4.0) -> float:
    """Quarter-Kelly fraction for binary market."""
    if price <= 0 or price >= 1 or prob <= 0: return 0.0
    b = (1.0 / price) - 1.0
    f = (prob * b - (1 - prob)) / b
    return max(0, f / divisor)


def expected_value(prob: float, price: float) -> float:
    """EV per dollar: prob * payout - 1."""
    if price <= 0: return 0
    return prob * (1.0 / price) - 1.0


def score_signal(edge: float, ev: float, kelly_f: float, confidence: float, is_arb: bool) -> int:
    """Composite score 0-99."""
    s = min(30, edge * 150) + min(25, max(0, ev * 50)) + min(20, kelly_f * 100) + confidence * 15
    if is_arb: s += 10
    return max(0, min(99, int(s)))


class QuantEngine:
    """Runs all 5 strategies against market data."""

    def __init__(self, bankroll=1000, max_position=25, min_edge=0.05, kelly_div=4):
        self.bankroll = bankroll
        self.max_position = max_position
        self.min_edge = min_edge
        self.kelly_div = kelly_div
        self.price_history = defaultdict(list)

    def run_all(self, poly_markets: list[Market], kalshi_markets: list[Market],
                model_probs: dict[str, float] = None) -> list[Signal]:
        """Run all strategies and return ranked signals."""
        signals = []
        signals.extend(self._cross_platform_arb(poly_markets, kalshi_markets))
        signals.extend(self._intra_market_arb(poly_markets + kalshi_markets))
        if model_probs:
            signals.extend(self._positive_ev(poly_markets + kalshi_markets, model_probs))
        signals.extend(self._mean_reversion(poly_markets + kalshi_markets))

        # Update price history
        for m in poly_markets + kalshi_markets:
            self.price_history[m.id].append(m.yes_price)
            if len(self.price_history[m.id]) > 200:
                self.price_history[m.id] = self.price_history[m.id][-200:]

        signals.sort(key=lambda s: s.score, reverse=True)
        return signals

    def _cross_platform_arb(self, poly: list[Market], kalshi: list[Market]) -> list[Signal]:
        """Find cross-venue arbitrage opportunities."""
        signals = []
        # Normalize questions for matching
        def norm(q): return q.lower().strip().replace("?", "").replace("will ", "")
        k_map = {norm(m.question): m for m in kalshi}

        for pm in poly:
            km = k_map.get(norm(pm.question))
            if not km: continue

            # Check: Poly YES + Kalshi NO < 1.0
            cost = pm.yes_price + km.no_price
            profit = 1.0 - cost
            if profit > 0.01:
                k = kelly(1.0, cost, self.kelly_div)
                sz = min(self.max_position, self.bankroll * max(0.02, min(0.25, k)))
                signals.append(Signal(
                    strategy="XARB", venue="polymarket", market_id=pm.id, question=pm.question,
                    side="BUY", outcome="YES", price=pm.yes_price,
                    model_prob=1.0, edge=profit, kelly=k, size_usd=sz,
                    ev=profit / cost, score=score_signal(profit, profit/cost, k, 0.99, True),
                    reasoning=f"Poly YES {pm.yes_price:.3f} + Kalshi NO {km.no_price:.3f} = {cost:.3f} < $1. Profit: ${profit:.4f}/contract",
                    confidence=0.99, counter_venue="kalshi", counter_id=km.id, counter_price=km.no_price,
                ))
        return signals

    def _intra_market_arb(self, markets: list[Market]) -> list[Signal]:
        """Find YES + NO < 1.0 on single venue."""
        signals = []
        for m in markets:
            gap = 1.0 - m.sum_price
            if gap > 0.01:
                k = kelly(1.0, m.sum_price, self.kelly_div)
                sz = min(self.max_position, self.bankroll * max(0.02, min(0.25, k)))
                signals.append(Signal(
                    strategy="IARB", venue=m.venue, market_id=m.id, question=m.question,
                    side="BUY", outcome="YES+NO", price=m.sum_price,
                    model_prob=1.0, edge=gap, kelly=k, size_usd=sz,
                    ev=gap / m.sum_price, score=score_signal(gap, gap/m.sum_price, k, 0.99, True),
                    reasoning=f"YES {m.yes_price:.3f} + NO {m.no_price:.3f} = {m.sum_price:.3f}. Gap: {gap:.4f}",
                    confidence=0.99,
                ))
        return signals

    def _positive_ev(self, markets: list[Market], model_probs: dict[str, float]) -> list[Signal]:
        """Find +EV bets where model disagrees with market."""
        signals = []
        for m in markets:
            mp = model_probs.get(m.id)
            if mp is None: continue

            # YES side
            yes_edge = mp - m.yes_price
            if yes_edge >= self.min_edge:
                k = kelly(mp, m.yes_price, self.kelly_div)
                sz = min(self.max_position, self.bankroll * max(0.02, min(0.25, k)))
                ev = expected_value(mp, m.yes_price)
                signals.append(Signal(
                    strategy="+EV", venue=m.venue, market_id=m.id, question=m.question,
                    side="BUY", outcome="YES", price=m.yes_price,
                    model_prob=mp, edge=yes_edge, kelly=k, size_usd=sz, ev=ev,
                    score=score_signal(yes_edge, ev, k, 0.7, False),
                    reasoning=f"Model: {mp:.1%} vs Market: {m.yes_price:.1%}. Edge: {yes_edge:.1%}",
                    confidence=0.7,
                ))

            # NO side
            no_edge = (1 - mp) - m.no_price
            if no_edge >= self.min_edge:
                k = kelly(1 - mp, m.no_price, self.kelly_div)
                sz = min(self.max_position, self.bankroll * max(0.02, min(0.25, k)))
                ev = expected_value(1 - mp, m.no_price)
                signals.append(Signal(
                    strategy="+EV", venue=m.venue, market_id=m.id, question=m.question,
                    side="BUY", outcome="NO", price=m.no_price,
                    model_prob=1-mp, edge=no_edge, kelly=k, size_usd=sz, ev=ev,
                    score=score_signal(no_edge, ev, k, 0.7, False),
                    reasoning=f"Model NO: {1-mp:.1%} vs Market: {m.no_price:.1%}. Edge: {no_edge:.1%}",
                    confidence=0.7,
                ))
        return signals

    def _mean_reversion(self, markets: list[Market]) -> list[Signal]:
        """Fade retail overreaction using z-score."""
        signals = []
        for m in markets:
            hist = self.price_history.get(m.id, [])
            if len(hist) < 15: continue
            mean = sum(hist) / len(hist)
            std = (sum((p - mean) ** 2 for p in hist) / len(hist)) ** 0.5
            if std < 0.02: continue
            z = (m.yes_price - mean) / std

            if z > 2.0:
                target = mean + std
                edge = m.yes_price - target
                k = kelly(1 - target, m.no_price, self.kelly_div * 2)
                sz = min(self.max_position * 0.5, self.bankroll * max(0.01, min(0.15, k)))
                signals.append(Signal(
                    strategy="RVRT", venue=m.venue, market_id=m.id, question=m.question,
                    side="BUY", outcome="NO", price=m.no_price,
                    model_prob=1-target, edge=edge, kelly=k, size_usd=sz,
                    ev=expected_value(1-target, m.no_price), score=score_signal(edge, edge, k, 0.55, False),
                    reasoning=f"Z-score: {z:.1f}. Mean: {mean:.3f}, Current: {m.yes_price:.3f}. Fade overreaction.",
                    confidence=0.55,
                ))
            elif z < -2.0:
                target = mean - std
                edge = target - m.yes_price
                k = kelly(target, m.yes_price, self.kelly_div * 2)
                sz = min(self.max_position * 0.5, self.bankroll * max(0.01, min(0.15, k)))
                signals.append(Signal(
                    strategy="RVRT", venue=m.venue, market_id=m.id, question=m.question,
                    side="BUY", outcome="YES", price=m.yes_price,
                    model_prob=target, edge=edge, kelly=k, size_usd=sz,
                    ev=expected_value(target, m.yes_price), score=score_signal(edge, edge, k, 0.55, False),
                    reasoning=f"Z-score: {z:.1f}. Mean: {mean:.3f}, Current: {m.yes_price:.3f}. Buy the dip.",
                    confidence=0.55,
                ))
        return signals


# ═══════════════════════════════════════════════════════════════════════════
# TELEGRAM REPORTER
# ═══════════════════════════════════════════════════════════════════════════

async def telegram_send(msg: str):
    if not TG_TOKEN or not TG_CHAT: return
    try:
        async with httpx.AsyncClient() as http:
            await http.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                            json={"chat_id": TG_CHAT, "text": msg, "parse_mode": "HTML"})
    except: pass


# ═══════════════════════════════════════════════════════════════════════════
# STATE PERSISTENCE
# ═══════════════════════════════════════════════════════════════════════════

def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT, strategy TEXT, venue TEXT, market_id TEXT, question TEXT,
            side TEXT, outcome TEXT, price REAL, model_prob REAL, edge REAL,
            kelly REAL, size_usd REAL, ev REAL, score INTEGER, reasoning TEXT
        );
        CREATE TABLE IF NOT EXISTS scans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT, poly_markets INTEGER, kalshi_markets INTEGER,
            signals_generated INTEGER, signals_approved INTEGER
        );
    """)
    conn.close()

def save_signal(sig: Signal):
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "INSERT INTO signals (ts, strategy, venue, market_id, question, side, outcome, price, model_prob, edge, kelly, size_usd, ev, score, reasoning) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (sig.ts, sig.strategy, sig.venue, sig.market_id, sig.question, sig.side, sig.outcome, sig.price, sig.model_prob, sig.edge, sig.kelly, sig.size_usd, sig.ev, sig.score, sig.reasoning)
    )
    conn.commit()
    conn.close()


# ═══════════════════════════════════════════════════════════════════════════
# MAIN ENGINE
# ═══════════════════════════════════════════════════════════════════════════

async def scan_cycle(poly: PolymarketClient, kalshi: KalshiClient, news: NewsAggregator,
                     analyst: ClaudeAnalyst, quant: QuantEngine, scan_num: int):
    """One full scan → analyze → signal → report cycle."""

    log.info("━━━ Scan #%d ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━", scan_num)

    # 1. Fetch markets
    poly_markets = await poly.get_markets(limit=100)
    kalshi_markets = await kalshi.get_markets(limit=50)

    log.info("Markets: %d Polymarket, %d Kalshi", len(poly_markets), len(kalshi_markets))

    # 2. Claude analysis on top markets (rate-limited to top 5)
    model_probs = {}
    top_markets = sorted(poly_markets, key=lambda m: m.volume_24h, reverse=True)[:5]

    for market in top_markets:
        market_news = await news.get_market_news(market)
        analysis = analyst.analyze_market(market, market_news)
        prob = analysis.get("probability", market.yes_price)
        conf = analysis.get("confidence", 0.3)
        model_probs[market.id] = prob

        if abs(prob - market.yes_price) > 0.05:
            log.info("  AI: %s → Model: %.1f%% vs Market: %.1f%% (conf: %.0f%%)",
                     market.question[:50], prob*100, market.yes_price*100, conf*100)

    # 3. Run quant models
    signals = quant.run_all(poly_markets, kalshi_markets, model_probs)
    approved = [s for s in signals if s.score >= 30 and s.edge >= 0.04]

    log.info("Signals: %d generated, %d approved (score≥30, edge≥4%%)", len(signals), len(approved))

    # 4. Display
    if HAS_RICH and signals:
        table = Table(title=f"Top Signals — Scan #{scan_num}", show_lines=False, padding=(0, 1))
        table.add_column("Strat", style="cyan", width=5)
        table.add_column("Venue", width=5)
        table.add_column("Market", max_width=45)
        table.add_column("Side", width=4)
        table.add_column("Price", justify="right", width=6)
        table.add_column("Model", justify="right", width=6)
        table.add_column("Edge", justify="right", width=6)
        table.add_column("Kelly", justify="right", width=6)
        table.add_column("Size", justify="right", width=6)
        table.add_column("EV", justify="right", width=7)
        table.add_column("Score", justify="right", width=5)

        for s in signals[:20]:
            edge_color = "green" if s.edge > 0.1 else "yellow" if s.edge > 0.05 else "dim"
            score_color = "green" if s.score > 60 else "yellow" if s.score > 35 else "dim"
            table.add_row(
                s.strategy,
                "POLY" if s.venue == "polymarket" else "KLSH",
                s.question[:44],
                f"[green]{s.side[0]}[/green]" if s.side == "BUY" else f"[red]{s.side[0]}[/red]",
                f"{s.price*100:.0f}¢",
                f"{s.model_prob*100:.0f}%",
                f"[{edge_color}]{s.edge*100:.1f}%[/{edge_color}]",
                f"{s.kelly*100:.1f}%",
                f"${s.size_usd:.0f}",
                f"[green]+{s.ev*100:.1f}%[/green]" if s.ev > 0 else f"[red]{s.ev*100:.1f}%[/red]",
                f"[{score_color}]{s.score}[/{score_color}]",
            )
        console.print(table)
    elif signals:
        for s in signals[:10]:
            print(f"  {s.strategy:<5} {s.venue[:4]:<5} {s.question[:40]:<40} {s.side[0]} {s.price*100:>5.0f}¢ "
                  f"Model:{s.model_prob*100:>4.0f}% Edge:{s.edge*100:>5.1f}% K:{s.kelly*100:>4.1f}% "
                  f"${s.size_usd:>5.0f} EV:{s.ev*100:>+5.1f}% Score:{s.score:>3}")

    # 5. Save & alert
    for s in approved[:5]:
        save_signal(s)
        await telegram_send(
            f"{'🟢' if s.score>60 else '🟡'} <b>{s.strategy}</b> | {s.question[:50]}\n"
            f"{s.side} {s.outcome} @ {s.price*100:.0f}¢ | Edge: {s.edge*100:.1f}% | Score: {s.score}\n"
            f"${s.size_usd:.2f} | {s.reasoning[:100]}"
        )

    return signals


async def analyze_market_deep(query: str):
    """Deep-dive analysis on a specific market."""
    poly = PolymarketClient()
    news_agg = NewsAggregator()
    analyst = ClaudeAnalyst()

    log.info("Searching for: %s", query)
    markets = await poly.search_markets(query)

    if not markets:
        log.warning("No markets found for '%s'", query)
        await poly.close()
        return

    for market in markets[:3]:
        console.print(f"\n[bold]{'='*60}[/bold]" if HAS_RICH else f"\n{'='*60}")
        console.print(f"[bold]{market.question}[/bold]" if HAS_RICH else market.question)
        console.print(f"YES: {market.yes_price*100:.1f}¢  NO: {market.no_price*100:.1f}¢  "
                      f"Vol24h: ${market.volume_24h:,.0f}  Liq: ${market.liquidity:,.0f}")

        # Fetch news
        market_news = await news_agg.get_market_news(market)
        if market_news:
            console.print(f"\n[dim]Recent News:[/dim]" if HAS_RICH else "\nRecent News:")
            for n in market_news[:5]:
                console.print(f"  • {n.title} ({n.source})")

        # Claude analysis
        analysis = analyst.analyze_market(market, market_news)
        console.print(f"\n[bold cyan]AI Analysis:[/bold cyan]" if HAS_RICH else "\nAI Analysis:")
        console.print(f"  Probability: {analysis.get('probability', 0)*100:.1f}%")
        console.print(f"  Confidence:  {analysis.get('confidence', 0)*100:.0f}%")
        console.print(f"  Reasoning:   {analysis.get('reasoning', 'N/A')}")

        edge = analysis.get("probability", market.yes_price) - market.yes_price
        if abs(edge) > 0.05:
            direction = "YES is underpriced" if edge > 0 else "YES is overpriced"
            console.print(f"  [bold green]Edge: {edge*100:+.1f}% — {direction}[/bold green]" if HAS_RICH
                          else f"  Edge: {edge*100:+.1f}% — {direction}")

        # Orderbook
        if market.token_ids:
            try:
                book = await poly.get_orderbook(market.token_ids[0])
                bids = book.get("bids", [])[:3]
                asks = book.get("asks", [])[:3]
                console.print(f"\n[dim]Order Book (YES token):[/dim]" if HAS_RICH else "\nOrder Book:")
                for b in bids:
                    console.print(f"  BID {float(b.get('price',0))*100:.1f}¢  x {b.get('size','?')}")
                for a in asks:
                    console.print(f"  ASK {float(a.get('price',0))*100:.1f}¢  x {a.get('size','?')}")
            except:
                pass

    await poly.close()
    await news_agg.close()


async def main():
    init_db()

    # Mode: analyze specific market
    if "--analyze" in sys.argv:
        idx = sys.argv.index("--analyze")
        query = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else "bitcoin"
        await analyze_market_deep(query)
        return

    # Mode: scan loop
    poly = PolymarketClient()
    kalshi = KalshiClient()
    news_agg = NewsAggregator()
    analyst = ClaudeAnalyst()
    quant = QuantEngine(bankroll=1000)

    if "--live" in sys.argv:
        log.error("--live is disabled in engine.py. This engine scans and analyzes only.")
        log.error("Use api.py for paper trading. Implement audited venue connectors before enabling real execution.")
        sys.exit(2)

    scan_num = 0
    try:
        while True:
            scan_num += 1
            await scan_cycle(poly, kalshi, news_agg, analyst, quant, scan_num)
            log.info("Next scan in 120s...")
            await asyncio.sleep(120)
    except KeyboardInterrupt:
        log.info("Shutting down.")
    finally:
        await poly.close()
        await kalshi.close()
        await news_agg.close()


if __name__ == "__main__":
    asyncio.run(main())
