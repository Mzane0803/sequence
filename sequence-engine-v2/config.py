"""
PREDICTION MARKET ARBITRAGE ENGINE — Configuration
Cross-platform: Polymarket (CLOB) × Kalshi (REST v2)
"""
import os
from dataclasses import dataclass, field
from enum import Enum

# ═══════════════════════════════════════════════════════════════════════════
# PLATFORM ENDPOINTS
# ═══════════════════════════════════════════════════════════════════════════

class Platform(Enum):
    POLYMARKET = "polymarket"
    KALSHI = "kalshi"

# Polymarket
POLY_CLOB_HOST = "https://clob.polymarket.com"
POLY_GAMMA_HOST = "https://gamma-api.polymarket.com"
POLY_WS_HOST = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
POLY_CHAIN_ID = 137  # Polygon mainnet

# Kalshi
KALSHI_API_HOST = "https://trading-api.kalshi.com/trade-api/v2"
KALSHI_WS_HOST = "wss://trading-api.kalshi.com/trade-api/ws/v2"
KALSHI_DEMO_HOST = "https://demo-api.kalshi.co/trade-api/v2"

# ═══════════════════════════════════════════════════════════════════════════
# CREDENTIALS (from environment variables — NEVER hardcode)
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class Credentials:
    # Polymarket
    poly_private_key: str = field(default_factory=lambda: os.getenv("POLY_PRIVATE_KEY", ""))
    poly_funder: str = field(default_factory=lambda: os.getenv("POLY_FUNDER_ADDRESS", ""))
    
    # Kalshi
    kalshi_api_key: str = field(default_factory=lambda: os.getenv("KALSHI_API_KEY", ""))
    kalshi_private_key_path: str = field(default_factory=lambda: os.getenv("KALSHI_RSA_KEY_PATH", ""))
    
    # Telegram alerts
    telegram_bot_token: str = field(default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", ""))
    telegram_chat_id: str = field(default_factory=lambda: os.getenv("TELEGRAM_CHAT_ID", ""))
    
    # NOAA (free, no key needed)
    noaa_base_url: str = "https://api.weather.gov"

# ═══════════════════════════════════════════════════════════════════════════
# RISK PARAMETERS
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class RiskConfig:
    # Capital
    initial_bankroll: float = 1000.0
    max_portfolio_risk: float = 0.30       # max 30% of bankroll at risk
    max_single_position: float = 25.0      # max $25 per position
    max_open_positions: int = 15
    
    # Kelly sizing
    kelly_divisor: float = 4.0             # quarter-Kelly for safety
    min_kelly_fraction: float = 0.02       # don't bother below 2%
    max_kelly_fraction: float = 0.25       # cap at 25% even if math says higher
    
    # Entry/Exit
    min_edge: float = 0.05                 # 5% minimum edge to enter
    min_confidence: float = 0.60           # 60% minimum model confidence
    exit_profit_pct: float = 0.50          # take profit at 50% of max
    stop_loss_pct: float = 2.0             # stop at 200% of premium (2x loss)
    
    # Arbitrage specific
    min_arb_spread: float = 0.03           # 3% minimum cross-platform spread
    min_arb_after_fees: float = 0.01       # 1% minimum after all fees
    max_arb_execution_ms: int = 5000       # kill arb if can't fill in 5s
    
    # Circuit breakers
    max_daily_loss: float = 100.0
    max_hourly_loss: float = 50.0
    max_consecutive_losses: int = 5
    cooldown_after_circuit_break_min: int = 60
    
    # Market filters
    min_market_volume_24h: float = 5000.0
    min_market_liquidity: float = 2000.0
    min_hours_to_resolution: float = 2.0   # don't trade within 2h of close
    max_hours_to_resolution: float = 720.0 # 30 days max

# ═══════════════════════════════════════════════════════════════════════════
# FEE STRUCTURES (as of March 2026)
# ═══════════════════════════════════════════════════════════════════════════

@dataclass 
class FeeSchedule:
    """Platform fee schedules. Taker fees vary by category on Polymarket."""
    
    # Polymarket — maker fees are 0%, taker fees by category (peak at p=0.50)
    poly_maker_fee: float = 0.0
    poly_taker_fees: dict = field(default_factory=lambda: {
        "crypto": 0.0180,
        "sports": 0.0075,
        "finance": 0.0100,
        "politics": 0.0100,
        "economics": 0.0150,
        "culture": 0.0125,
        "weather": 0.0125,
        "tech": 0.0100,
        "geopolitics": 0.0,     # fee-free
        "other": 0.0125,
    })
    
    # Kalshi — maker 0%, taker formula: 0.07 * p * (1-p)
    kalshi_maker_fee: float = 0.0
    kalshi_taker_fee_factor: float = 0.07  # max ~1.75% at p=0.50
    
    def poly_taker_fee(self, category: str, price: float) -> float:
        """Actual fee at a given price. Fee scales with p*(1-p)."""
        base = self.poly_taker_fees.get(category, 0.0125)
        # Fee is proportional to p*(1-p), maximized at 0.50
        return base * (price * (1 - price)) / 0.25  # normalized to peak
    
    def kalshi_taker_fee(self, price: float) -> float:
        """Kalshi fee: 0.07 * p * (1-p)"""
        return self.kalshi_taker_fee_factor * price * (1 - price)
    
    def net_arb_profit(self, poly_price: float, kalshi_price: float, 
                       category: str = "other", use_maker: bool = True) -> float:
        """
        Calculate net profit from cross-platform arb.
        Buy YES on cheaper platform, NO on the other.
        """
        total_cost = poly_price + kalshi_price
        gross_profit = 1.0 - total_cost
        
        if gross_profit <= 0:
            return gross_profit
        
        # Fees depend on whether we use maker (0%) or taker orders
        if use_maker:
            fees = 0.0  # both platforms have 0% maker fees
        else:
            fees = self.poly_taker_fee(category, poly_price) + self.kalshi_taker_fee(kalshi_price)
        
        return gross_profit - fees


# ═══════════════════════════════════════════════════════════════════════════
# STRATEGY CATEGORIES
# ═══════════════════════════════════════════════════════════════════════════

class Strategy(Enum):
    CROSS_PLATFORM_ARB = "cross_platform_arb"      # Polymarket vs Kalshi
    INTRA_MARKET_ARB = "intra_market_arb"           # YES+NO < $1 on same platform
    WEATHER_NOAA = "weather_noaa"                    # NOAA forecast vs market
    NEWS_SENTIMENT = "news_sentiment"                # news-driven +EV
    MEAN_REVERSION = "mean_reversion"                # overreaction fade
    MOMENTUM = "momentum"                            # trend following on high-vol events
    MARKET_MAKING = "market_making"                   # provide liquidity, earn spread


# ═══════════════════════════════════════════════════════════════════════════
# MARKET CATEGORIES TO SCAN
# ═══════════════════════════════════════════════════════════════════════════

SCAN_CATEGORIES = [
    "crypto", "politics", "sports", "weather", 
    "economics", "finance", "tech", "culture",
]

# Weather cities for NOAA strategy
WEATHER_CITIES = {
    "NYC": {"lat": 40.7128, "lon": -74.0060, "grid": "OKX/33,37"},
    "Chicago": {"lat": 41.8781, "lon": -87.6298, "grid": "LOT/76,73"},
    "Seattle": {"lat": 47.6062, "lon": -122.3321, "grid": "SEW/124,67"},
    "Atlanta": {"lat": 33.7490, "lon": -84.3880, "grid": "FFC/50,86"},
    "Dallas": {"lat": 32.7767, "lon": -96.7970, "grid": "FWD/76,76"},
    "Miami": {"lat": 25.7617, "lon": -80.1918, "grid": "MFL/75,55"},
}
