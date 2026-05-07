"""
PLATFORM CLIENTS — Polymarket CLOB + Kalshi REST v2
Handles authentication, market data, order placement, and position tracking.
"""
import asyncio
import hashlib
import hmac
import json
import time
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import httpx

from config import (
    Platform, Credentials, FeeSchedule,
    POLY_CLOB_HOST, POLY_GAMMA_HOST, POLY_CHAIN_ID,
    KALSHI_API_HOST, KALSHI_DEMO_HOST,
)

logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════════════════════
# UNIFIED DATA MODELS
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class Market:
    """Normalized market representation across platforms."""
    platform: Platform
    market_id: str          # condition_id (Poly) or ticker (Kalshi)
    token_id: str           # token_id (Poly) or ticker (Kalshi)  
    question: str
    category: str
    yes_price: float        # best ask for YES
    no_price: float         # best ask for NO
    yes_bid: float          # best bid for YES
    no_bid: float           # best bid for NO
    volume_24h: float
    liquidity: float
    open_interest: float
    close_time: Optional[datetime] = None
    resolution_source: str = ""
    slug: str = ""
    raw: dict = field(default_factory=dict)

    @property
    def mid_price(self) -> float:
        return (self.yes_price + self.yes_bid) / 2 if self.yes_bid else self.yes_price

    @property
    def spread(self) -> float:
        return self.yes_price - self.yes_bid if self.yes_bid else 0.0

    @property
    def implied_prob(self) -> float:
        return self.mid_price

    @property
    def sum_price(self) -> float:
        """YES ask + NO ask. If < 1.0, intra-market arb exists."""
        return self.yes_price + self.no_price

    @property
    def hours_to_close(self) -> float:
        if not self.close_time:
            return 9999.0
        delta = self.close_time - datetime.now(timezone.utc)
        return max(0, delta.total_seconds() / 3600)


@dataclass
class Order:
    platform: Platform
    market_id: str
    token_id: str
    side: str           # "BUY" or "SELL"
    outcome: str        # "YES" or "NO"
    price: float
    size: float         # in dollars
    order_type: str     # "GTC", "FOK", "IOC"
    order_id: str = ""
    status: str = "pending"
    filled_size: float = 0.0
    filled_price: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class Position:
    platform: Platform
    market_id: str
    token_id: str
    question: str
    outcome: str
    size: float
    entry_price: float
    current_price: float = 0.0
    unrealized_pnl: float = 0.0
    strategy: str = ""
    entry_time: float = field(default_factory=time.time)


# ═══════════════════════════════════════════════════════════════════════════
# BASE CLIENT
# ═══════════════════════════════════════════════════════════════════════════

class BaseClient(ABC):
    def __init__(self, creds: Credentials, fees: FeeSchedule, demo: bool = False):
        self.creds = creds
        self.fees = fees
        self.demo = demo
        self.http = httpx.AsyncClient(timeout=10.0)
        self._rate_limiter = asyncio.Semaphore(8)

    @abstractmethod
    async def get_markets(self, category: str = "", limit: int = 100) -> list[Market]:
        pass

    @abstractmethod
    async def get_orderbook(self, market_id: str) -> dict:
        pass

    @abstractmethod
    async def place_order(self, order: Order) -> Order:
        pass

    @abstractmethod
    async def cancel_order(self, order_id: str) -> bool:
        pass

    @abstractmethod
    async def get_positions(self) -> list[Position]:
        pass

    @abstractmethod
    async def get_balance(self) -> float:
        pass

    async def close(self):
        await self.http.aclose()


# ═══════════════════════════════════════════════════════════════════════════
# POLYMARKET CLIENT
# ═══════════════════════════════════════════════════════════════════════════

class PolymarketClient(BaseClient):
    """
    Polymarket CLOB API client.
    
    Architecture:
    - Gamma API (public): market discovery, metadata
    - CLOB API (authenticated): order book, trading
    - WebSocket: real-time price streams
    
    Auth: EIP-712 signed messages → API key + HMAC
    SDK: py_clob_client_v2 (pip install py-clob-client-v2)
    """

    def __init__(self, creds: Credentials, fees: FeeSchedule, demo: bool = False):
        super().__init__(creds, fees, demo)
        self.clob_client = None  # Initialized in connect()
        self.api_creds = None

    async def connect(self):
        """Initialize authenticated CLOB client."""
        try:
            # Using the official SDK for auth + signing
            # In production: from py_clob_client_v2 import ClobClient
            # client = ClobClient(host=POLY_CLOB_HOST, chain_id=POLY_CHAIN_ID,
            #                     key=self.creds.poly_private_key, 
            #                     funder=self.creds.poly_funder)
            # self.api_creds = client.create_or_derive_api_key()
            # self.clob_client = ClobClient(host=POLY_CLOB_HOST, chain_id=POLY_CHAIN_ID,
            #                               key=self.creds.poly_private_key,
            #                               creds=self.api_creds)
            logger.info("Polymarket client initialized (demo=%s)", self.demo)
        except Exception as e:
            logger.error("Polymarket connection failed: %s", e)
            raise

    async def get_markets(self, category: str = "", limit: int = 100) -> list[Market]:
        """Fetch markets from Gamma API (public, no auth needed)."""
        async with self._rate_limiter:
            params = {"limit": limit, "active": True, "closed": False}
            if category:
                params["tag_slug"] = category
                
            resp = await self.http.get(f"{POLY_GAMMA_HOST}/markets", params=params)
            resp.raise_for_status()
            data = resp.json()

        markets = []
        for m in data:
            try:
                tokens = m.get("tokens", [])
                yes_token = next((t for t in tokens if t.get("outcome") == "Yes"), {})
                no_token = next((t for t in tokens if t.get("outcome") == "No"), {})

                close_time = None
                if m.get("end_date_iso"):
                    close_time = datetime.fromisoformat(m["end_date_iso"].replace("Z", "+00:00"))

                market = Market(
                    platform=Platform.POLYMARKET,
                    market_id=m.get("condition_id", ""),
                    token_id=yes_token.get("token_id", ""),
                    question=m.get("question", ""),
                    category=m.get("group_slug", category),
                    yes_price=float(yes_token.get("price", 0)),
                    no_price=float(no_token.get("price", 0)),
                    yes_bid=float(yes_token.get("price", 0)) - 0.01,  # approximate
                    no_bid=float(no_token.get("price", 0)) - 0.01,
                    volume_24h=float(m.get("volume_num", 0)),
                    liquidity=float(m.get("liquidity", 0)),
                    open_interest=float(m.get("open_interest", 0)),
                    close_time=close_time,
                    resolution_source=m.get("resolution_source", ""),
                    slug=m.get("slug", ""),
                    raw=m,
                )
                markets.append(market)
            except (KeyError, ValueError, StopIteration) as e:
                logger.debug("Skipping malformed Polymarket market: %s", e)
                continue

        return markets

    async def get_orderbook(self, token_id: str) -> dict:
        """Fetch live order book from CLOB API."""
        async with self._rate_limiter:
            resp = await self.http.get(
                f"{POLY_CLOB_HOST}/book",
                params={"token_id": token_id}
            )
            resp.raise_for_status()
            return resp.json()

    async def place_order(self, order: Order) -> Order:
        """
        Place order via CLOB API.
        
        In production, use py_clob_client_v2:
            from py_clob_client_v2 import OrderArgs, OrderType, Side
            resp = self.clob_client.create_and_post_order(
                order_args=OrderArgs(
                    token_id=order.token_id,
                    price=order.price,
                    side=Side.BUY if order.side == "BUY" else Side.SELL,
                    size=order.size / order.price,  # convert $ to shares
                ),
                options=PartialCreateOrderOptions(tick_size="0.01"),
                order_type=OrderType.GTC,
            )
        """
        logger.info(
            "POLYMARKET ORDER: %s %s %s @ $%.2f | Size: $%.2f",
            order.side, order.outcome, order.token_id[:12], order.price, order.size
        )
        
        if self.demo:
            order.status = "filled"
            order.filled_size = order.size
            order.filled_price = order.price
            order.order_id = f"POLY-DEMO-{int(time.time()*1000)}"
            return order
        
        # Production requires a real CLOB client, durable order state, fill
        # reconciliation, and emergency unwind handling before this can safely
        # place money at risk.
        raise NotImplementedError("Live Polymarket execution is intentionally disabled")

    async def cancel_order(self, order_id: str) -> bool:
        if self.demo:
            return True
        raise NotImplementedError("Live Polymarket cancel is intentionally disabled")

    async def get_positions(self) -> list[Position]:
        if self.demo:
            return []
        raise NotImplementedError("Live Polymarket positions are intentionally disabled")

    async def get_balance(self) -> float:
        if self.demo:
            return 1000.0
        raise NotImplementedError("Live Polymarket balance is intentionally disabled")


# ═══════════════════════════════════════════════════════════════════════════
# KALSHI CLIENT
# ═══════════════════════════════════════════════════════════════════════════

class KalshiClient(BaseClient):
    """
    Kalshi REST API v2 client.
    
    Auth: RSA-PSS signed requests (4096-bit key)
    Base: https://trading-api.kalshi.com/trade-api/v2
    Rate: 10 req/s (basic), up to 400/s (prime tier)
    """

    def __init__(self, creds: Credentials, fees: FeeSchedule, demo: bool = False):
        super().__init__(creds, fees, demo)
        self.base_url = KALSHI_DEMO_HOST if demo else KALSHI_API_HOST
        self._rsa_key = None

    async def connect(self):
        """Load RSA key and verify connection."""
        try:
            # In production:
            # from cryptography.hazmat.primitives import serialization, hashes
            # from cryptography.hazmat.primitives.asymmetric import padding
            # with open(self.creds.kalshi_private_key_path, "rb") as f:
            #     self._rsa_key = serialization.load_pem_private_key(f.read(), password=None)
            logger.info("Kalshi client initialized (demo=%s, base=%s)", self.demo, self.base_url)
        except Exception as e:
            logger.error("Kalshi connection failed: %s", e)
            raise

    def _sign_request(self, method: str, path: str) -> dict:
        """
        RSA-PSS request signing for Kalshi API.
        
        Sign: timestamp + method + path
        Headers: KALSHI-ACCESS-KEY, KALSHI-ACCESS-SIGNATURE, KALSHI-ACCESS-TIMESTAMP
        """
        ts = str(int(time.time() * 1000))
        message = ts + method.upper() + path
        
        # In production:
        # signature = self._rsa_key.sign(
        #     message.encode(), padding.PSS(...), hashes.SHA256()
        # )
        # return {
        #     "KALSHI-ACCESS-KEY": self.creds.kalshi_api_key,
        #     "KALSHI-ACCESS-SIGNATURE": base64.b64encode(signature).decode(),
        #     "KALSHI-ACCESS-TIMESTAMP": ts,
        # }
        
        return {"KALSHI-ACCESS-KEY": "demo", "KALSHI-ACCESS-TIMESTAMP": ts}

    async def get_markets(self, category: str = "", limit: int = 100) -> list[Market]:
        """Fetch markets from Kalshi REST API."""
        async with self._rate_limiter:
            path = "/markets"
            params = {"limit": limit, "status": "open"}
            if category:
                params["series_ticker"] = category

            headers = self._sign_request("GET", f"/trade-api/v2{path}")
            resp = await self.http.get(
                f"{self.base_url}{path}",
                params=params, headers=headers
            )
            
            if resp.status_code == 401 and self.demo:
                # Demo mode — return synthetic data
                return self._generate_demo_markets(category, limit)
            
            resp.raise_for_status()
            data = resp.json()

        markets = []
        for m in data.get("markets", []):
            try:
                close_time = None
                if m.get("close_time"):
                    close_time = datetime.fromisoformat(m["close_time"].replace("Z", "+00:00"))
                    
                yes_ask = float(m.get("yes_ask", 0)) / 100 if m.get("yes_ask", 0) > 1 else float(m.get("yes_ask", 0))
                yes_bid = float(m.get("yes_bid", 0)) / 100 if m.get("yes_bid", 0) > 1 else float(m.get("yes_bid", 0))
                
                market = Market(
                    platform=Platform.KALSHI,
                    market_id=m.get("ticker", ""),
                    token_id=m.get("ticker", ""),
                    question=m.get("title", ""),
                    category=m.get("category", category),
                    yes_price=yes_ask,
                    no_price=1.0 - yes_bid if yes_bid else 1.0 - yes_ask,
                    yes_bid=yes_bid,
                    no_bid=1.0 - yes_ask if yes_ask else 0.0,
                    volume_24h=float(m.get("volume_24h", 0)),
                    liquidity=float(m.get("open_interest", 0)),
                    open_interest=float(m.get("open_interest", 0)),
                    close_time=close_time,
                    slug=m.get("ticker", ""),
                    raw=m,
                )
                markets.append(market)
            except (KeyError, ValueError) as e:
                logger.debug("Skipping malformed Kalshi market: %s", e)
                continue

        return markets

    async def get_orderbook(self, ticker: str) -> dict:
        async with self._rate_limiter:
            path = f"/markets/{ticker}/orderbook"
            headers = self._sign_request("GET", f"/trade-api/v2{path}")
            resp = await self.http.get(f"{self.base_url}{path}", headers=headers)
            resp.raise_for_status()
            return resp.json()

    async def place_order(self, order: Order) -> Order:
        """
        Place order via Kalshi REST API.
        
        POST /trade-api/v2/portfolio/orders
        Body: { "ticker", "action" (buy/sell), "side" (yes/no),
                "type" (limit/market), "count", "yes_price_dollars" }
        """
        logger.info(
            "KALSHI ORDER: %s %s %s @ $%.2f | Size: $%.2f",
            order.side, order.outcome, order.market_id, order.price, order.size
        )
        
        if self.demo:
            order.status = "filled"
            order.filled_size = order.size
            order.filled_price = order.price
            order.order_id = f"KALSHI-DEMO-{int(time.time()*1000)}"
            return order

        count = int(order.size / order.price)
        body = {
            "ticker": order.market_id,
            "action": order.side.lower(),
            "side": order.outcome.lower(),
            "type": "limit",
            "count": count,
            "yes_price_dollars": f"{order.price:.4f}",
        }
        
        path = "/portfolio/orders"
        headers = self._sign_request("POST", f"/trade-api/v2{path}")
        headers["Content-Type"] = "application/json"
        resp = await self.http.post(f"{self.base_url}{path}", json=body, headers=headers)
        resp.raise_for_status()
        
        result = resp.json().get("order", {})
        order.order_id = result.get("order_id", "")
        order.status = result.get("status", "open")
        return order

    async def cancel_order(self, order_id: str) -> bool:
        if self.demo:
            return True
        path = f"/portfolio/orders/{order_id}"
        headers = self._sign_request("DELETE", f"/trade-api/v2{path}")
        resp = await self.http.delete(f"{self.base_url}{path}", headers=headers)
        return resp.status_code == 200

    async def get_positions(self) -> list[Position]:
        if self.demo:
            return []
        path = "/portfolio/positions"
        headers = self._sign_request("GET", f"/trade-api/v2{path}")
        resp = await self.http.get(f"{self.base_url}{path}", headers=headers)
        resp.raise_for_status()
        return []  # Parse response into Position objects

    async def get_balance(self) -> float:
        if self.demo:
            return 1000.0
        path = "/portfolio/balance"
        headers = self._sign_request("GET", f"/trade-api/v2{path}")
        resp = await self.http.get(f"{self.base_url}{path}", headers=headers)
        resp.raise_for_status()
        return float(resp.json().get("balance", 0))

    def _generate_demo_markets(self, category: str, limit: int) -> list[Market]:
        """Generate synthetic markets for demo/testing."""
        import random
        markets = []
        templates = [
            ("Will BTC be above $100K on Friday?", "crypto"),
            ("Will unemployment rise above 4.5%?", "economics"),
            ("Will it rain in NYC tomorrow?", "weather"),
            ("Will the Fed cut rates in June?", "finance"),
            ("Will Lakers win tonight?", "sports"),
        ]
        for q, cat in templates[:limit]:
            p = random.uniform(0.15, 0.85)
            markets.append(Market(
                platform=Platform.KALSHI,
                market_id=f"DEMO-{cat.upper()}-{random.randint(1000,9999)}",
                token_id=f"DEMO-{cat.upper()}-{random.randint(1000,9999)}",
                question=q, category=cat,
                yes_price=round(p + 0.01, 2), no_price=round(1 - p + 0.01, 2),
                yes_bid=round(p - 0.01, 2), no_bid=round(1 - p - 0.01, 2),
                volume_24h=random.uniform(5000, 50000),
                liquidity=random.uniform(10000, 100000),
                open_interest=random.uniform(5000, 50000),
            ))
        return markets
