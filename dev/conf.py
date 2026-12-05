
# --- API Key ---
# Leave empty or unset to run on the free public API (REST fallback).
# Or set CG_API_KEY in your environment or in a .env file (see .env.example).
# A key enables Analyst REST (500 RPM) + real-time WebSocket.
API_KEY = ""

# --- Tracked Assets (CoinGecko IDs) ---
# Add any CoinGecko ID here; symbol and Solana contract are resolved automatically.
COINS = [
    "solana",
    "bitcoin",
    "ethereum",
]

# --- Risk Defaults ---
DEFAULT_SHOCK = 3.0
DEFAULT_LEV   = 8.0

# --- Endpoints ---
CG_PRO_REST  = "https://pro-api.coingecko.com/api/v3"
CG_PUB_REST  = "https://api.coingecko.com/api/v3"
GT_PUB_REST  = "https://api.geckoterminal.com/api/v2"
CG_PRO_WS    = "wss://stream.coingecko.com/v1"

ENDPOINTS = {
    "price":  "{base}/simple/price?ids={ids}&vs_currencies=usd",
    "derivs": "{base}/derivatives?coin_ids={ids}&contract_type=perpetual&order=open_interest_desc&per_page=250",
    "meta":   "{base}/coins/{id}?localization=false&tickers=false&market_data=false&community_data=false&developer_data=false",
    "tickers": "{base}/coins/{id}/tickers?depth=true&order=volume_desc&page={page}",
    "chart":  "{base}/coins/{id}/market_chart?vs_currency=usd&days=30&interval=daily",
}

# --- Venues & Solana ---
# Venues that pay funding every hour (the rest pay every 8 h).
HOURLY = ("hyperliquid", "dydx", "drift", "jupiter", "aevo", "vertex", "paradex", "bluefin")
# A perp that has not traded for this many seconds is treated as paused and skipped.
MAX_AGE = 3600
# Native SOL has no Solana platform entry; its pools trade wrapped SOL, listed as its own coin.
WSOL = "So11111111111111111111111111111111111111112"
TICKERS_ID = {"solana": "wrapped-solana"}

# Solana DEX depth: tickers pages read per coin (100 tickers each), refreshed every DEPTH_TTL s.
DEPTH_PAGES = 5
DEPTH_TTL = 300

# --- Local Storage ---
LOG_DIR    = "data/coins"
META_CACHE = "dev/.meta.json"
