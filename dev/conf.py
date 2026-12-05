
# --- API Key ---
# Leave empty or unset to run on the free public API (REST fallback).
# Or set CG_API_KEY in your environment or in a .env file (see .env.example).
# A key enables Analyst REST (500 RPM) + real-time WebSocket.
API_KEY = "CG-Gb9FBtDvtK2kwsJAryVUnczL"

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
LONG_SHARE    = 0.35   # share of open interest assumed to be leveraged longs (an assumption, not data)

# --- Endpoints ---
CG_PRO_REST  = "https://pro-api.coingecko.com/api/v3"
CG_PUB_REST  = "https://api.coingecko.com/api/v3"
GT_PUB_REST  = "https://api.geckoterminal.com/api/v2"
CG_PRO_WS    = "wss://stream.coingecko.com/v1"

ENDPOINTS = {
    "price":  "{base}/simple/price?ids={ids}&vs_currencies=usd",
    "derivs": "{base}/derivatives?coin_ids={ids}&contract_type=perpetual&order=open_interest_desc&per_page=250",
    "meta":   "{base}/coins/{id}?localization=false&tickers=false&market_data=false&community_data=false&developer_data=false",
    "pools":  "{onchain}/networks/solana/tokens/{mint}/pools?sort=h24_volume_usd_desc",
    "tickers": "{base}/coins/{id}/tickers?depth=true&order=volume_desc",
    "wallet": "{base}/onchain/wallets/{address}/balances?networks=solana&per_page=100&value_usd_min=1",
}

# --- Venues & Solana ---
# Venues that pay funding every hour (the rest pay every 8 h).
HOURLY = ("hyperliquid", "dydx", "drift", "jupiter", "aevo", "vertex", "paradex", "bluefin")
# A perp that has not traded for this many seconds is treated as paused and skipped.
MAX_AGE = 3600
# Native SOL has no Solana platform entry; its pools trade wrapped SOL.
WSOL = "So11111111111111111111111111111111111111112"
JUP_MINT = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"   # used by --verify

# Solana DEX liquidity: top 20 pools by 24h volume, refreshed every DEPTH_TTL s. A pool whose 24h
# volume is under MIN_TURNOVER of its reserve is dropped (inflated reserves that barely trade).
MIN_TURNOVER = 0.01
DEPTH_TTL = 300

# Bridged/wrapped tokens on Solana track their underlying, so they use its perp market.
UNDERLYING = {
    "wrapped-solana": "solana",
    "ethereum-wormhole": "ethereum",
    "weth": "ethereum",
    "coinbase-wrapped-btc": "bitcoin",
    "wrapped-bitcoin": "bitcoin",
}

# --- Scenario ---
WALLET_MAX = 12   # largest wallet holdings analysed
DEMO_PORTFOLIO = "solana=10000,jupiter-exchange-solana=5000,bonk=2000,usd-coin=3000"   # when none is given
ALIASES = {        # short names accepted in --portfolio and in the scenario prompt
    "sol": "solana", "btc": "bitcoin", "eth": "ethereum", "jup": "jupiter-exchange-solana", "bonk": "bonk",
    "wif": "dogwifcoin", "usdc": "usd-coin", "usdt": "tether", "pyth": "pyth-network",
    "jto": "jito-governance-token", "ray": "raydium", "orca": "orca", "pump": "pump-fun",
    "trump": "official-trump", "popcat": "popcat", "render": "render-token",
}

# --- Local Storage ---
LOG_DIR    = "data/coins"
HISTORY_DIR  = "data/history"   # --record: CoinGecko snapshots, one gzipped file per UTC day
HISTORY_DAYS = 30               # rolling window kept on disk
META_CACHE = "dev/.meta.json"
VOL_CACHE  = "dev/.vol.json"
SCENARIO_DIR = "data/scenarios"
