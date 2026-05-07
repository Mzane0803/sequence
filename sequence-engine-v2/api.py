#!/usr/bin/env python3
"""
Sequence API - local paper-trading backend for the React demo.

This intentionally exposes read/analyze/paper-execute endpoints only. Live
venue execution remains fenced until the venue clients have real auth, signing,
fill handling, and unwind logic.
"""

import argparse
import asyncio
import json
import logging
import os
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from engine import (
    ClaudeAnalyst,
    KalshiClient,
    Market,
    NewsAggregator,
    PolymarketClient,
    QuantEngine,
    expected_value,
    kelly,
)

log = logging.getLogger("sequence-api")
DEFAULT_ALLOWED_ORIGIN = os.getenv("SEQUENCE_ALLOWED_ORIGIN", "*")


def _market_to_dict(market: Market) -> dict[str, Any]:
    data = asdict(market)
    data.pop("raw", None)
    data["hours_left"] = market.hours_left
    data["sum_price"] = market.sum_price
    data["mid"] = market.mid
    return data


def _signal_to_dict(signal) -> dict[str, Any]:
    return asdict(signal)


class PaperBroker:
    """In-memory paper execution for UI and strategy workflow testing."""

    def __init__(self, bankroll: float = 1000.0):
        self.bankroll = bankroll
        self.orders: list[dict[str, Any]] = []

    def execute(self, payload: dict[str, Any]) -> dict[str, Any]:
        price = float(payload.get("price", 0))
        size = float(payload.get("size_usd", payload.get("size", 0)))
        if price <= 0 or price >= 1:
            raise ValueError("price must be between 0 and 1")
        if size <= 0:
            raise ValueError("size_usd must be positive")
        if size > self.bankroll:
            raise ValueError("paper order exceeds available bankroll")

        order = {
            "order_id": f"PAPER-{int(time.time() * 1000)}",
            "status": "filled",
            "mode": "paper",
            "venue": payload.get("venue", "polymarket"),
            "market_id": payload.get("market_id", ""),
            "question": payload.get("question", ""),
            "side": payload.get("side", "BUY"),
            "outcome": payload.get("outcome", "YES"),
            "price": price,
            "size_usd": size,
            "shares": round(size / price, 4),
            "filled_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        self.bankroll -= size
        self.orders.append(order)
        return {"order": order, "bankroll": round(self.bankroll, 2), "orders": self.orders[-25:]}


class SequenceService:
    def __init__(self):
        self.poly = PolymarketClient()
        self.kalshi = KalshiClient()
        self.news = NewsAggregator()
        self.analyst = ClaudeAnalyst()
        self.quant = QuantEngine(bankroll=1000)
        self.paper = PaperBroker(bankroll=1000)
        self._markets_cache: list[Market] = []
        self._cache_ts = 0.0

    async def close(self):
        await self.poly.close()
        await self.kalshi.close()
        await self.news.close()

    async def markets(self, limit: int = 25) -> dict[str, Any]:
        if self._markets_cache and time.time() - self._cache_ts < 20:
            markets = self._markets_cache[:limit]
        else:
            poly_markets, kalshi_markets = await asyncio.gather(
                self.poly.get_markets(limit=limit),
                self.kalshi.get_markets(limit=min(limit, 50)),
            )
            open_markets = [m for m in poly_markets + kalshi_markets if m.hours_left > 0]
            markets = sorted(
                open_markets,
                key=lambda m: m.volume_24h,
                reverse=True,
            )
            self._markets_cache = markets
            self._cache_ts = time.time()

        return {
            "markets": [_market_to_dict(m) for m in markets[:limit]],
            "count": min(limit, len(markets)),
            "mode": "paper",
        }

    async def analyze(self, payload: dict[str, Any]) -> dict[str, Any]:
        market = self._payload_to_market(payload.get("market", payload))
        news_items = await self.news.get_market_news(market)
        analysis = self.analyst.analyze_market(market, news_items)
        prob = float(analysis.get("probability", market.yes_price))
        prob = max(0.01, min(0.99, prob))
        edge = prob - market.yes_price
        yes_ev = expected_value(prob, market.yes_price)
        no_ev = expected_value(1 - prob, market.no_price)
        recommendation = "NO TRADE"
        if edge >= 0.05 and yes_ev > 0:
            recommendation = "BUY YES"
        elif edge <= -0.05 and no_ev > 0:
            recommendation = "BUY NO"

        return {
            "market": _market_to_dict(market),
            "probability": prob,
            "confidence": float(analysis.get("confidence", 0.3)),
            "edge": edge,
            "direction": "YES" if edge > 0.02 else "NO" if edge < -0.02 else "NEUTRAL",
            "recommendation": recommendation,
            "reasoning": analysis.get("reasoning", ""),
            "news_summary": self.analyst.synthesize_news_for_market(market, news_items),
            "factors": analysis.get("factors", []),
            "kelly_yes": kelly(prob, market.yes_price),
            "kelly_no": kelly(1 - prob, market.no_price),
            "ev_yes": yes_ev,
            "ev_no": no_ev,
            "news": [asdict(item) for item in news_items],
            "mode": "paper",
        }

    async def signals(self, limit: int = 15) -> dict[str, Any]:
        markets_payload = await self.markets(limit=max(50, limit))
        markets = [self._payload_to_market(m) for m in markets_payload["markets"]]
        poly = [m for m in markets if m.venue == "polymarket"]
        kalshi = [m for m in markets if m.venue == "kalshi"]
        signals = self.quant.run_all(poly, kalshi, {})
        return {"signals": [_signal_to_dict(s) for s in signals[:limit]], "mode": "paper"}

    def execute_paper(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.paper.execute(payload)

    def _payload_to_market(self, data: dict[str, Any]) -> Market:
        return Market(
            id=str(data.get("id") or data.get("market_id") or ""),
            question=str(data.get("question") or ""),
            slug=str(data.get("slug") or ""),
            venue=str(data.get("venue") or "polymarket"),
            category=str(data.get("category") or "other"),
            yes_price=float(data.get("yes_price") or data.get("price") or 0),
            no_price=float(data.get("no_price") or (1 - float(data.get("yes_price") or data.get("price") or 0))),
            best_bid=float(data.get("best_bid") or data.get("yes_bid") or 0),
            best_ask=float(data.get("best_ask") or data.get("yes_price") or data.get("price") or 0),
            spread=float(data.get("spread") or 0),
            volume_24h=float(data.get("volume_24h") or 0),
            liquidity=float(data.get("liquidity") or 0),
            open_interest=float(data.get("open_interest") or 0),
            end_date=str(data.get("end_date") or ""),
            description=str(data.get("description") or ""),
            token_ids=list(data.get("token_ids") or []),
        )


SERVICE = SequenceService()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_OPTIONS(self):
        self._send_json({"ok": True})

    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        try:
            if parsed.path == "/health":
                self._send_json({"ok": True, "mode": "paper"})
            elif parsed.path == "/markets":
                limit = int(qs.get("limit", ["25"])[0])
                self._send_json(asyncio.run(SERVICE.markets(limit=limit)))
            elif parsed.path == "/signals":
                limit = int(qs.get("limit", ["15"])[0])
                self._send_json(asyncio.run(SERVICE.signals(limit=limit)))
            elif parsed.path == "/orders":
                self._send_json({"bankroll": SERVICE.paper.bankroll, "orders": SERVICE.paper.orders[-25:]})
            else:
                self._send_json({"error": "not found"}, status=404)
        except Exception as exc:
            log.exception("GET %s failed", parsed.path)
            self._send_json({"error": str(exc)}, status=500)

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            payload = self._read_json()
            if parsed.path == "/analyze":
                self._send_json(asyncio.run(SERVICE.analyze(payload)))
            elif parsed.path == "/execute-paper":
                self._send_json(SERVICE.execute_paper(payload))
            else:
                self._send_json({"error": "not found"}, status=404)
        except Exception as exc:
            log.exception("POST %s failed", parsed.path)
            self._send_json({"error": str(exc)}, status=400)

    def log_message(self, fmt, *args):
        log.info("%s - %s", self.address_string(), fmt % args)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _send_json(self, payload: dict[str, Any], status: int = 200):
        body = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", DEFAULT_ALLOWED_ORIGIN)
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser(description="Run the local Sequence paper-trading API")
    parser.add_argument("--host", default=os.getenv("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8765")))
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-5s %(name)s %(message)s")
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    log.info("Sequence API running at http://%s:%d (paper mode)", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        asyncio.run(SERVICE.close())
        server.server_close()


if __name__ == "__main__":
    main()
