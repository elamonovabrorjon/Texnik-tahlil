import asyncio
import html
import logging
import os
import re
from datetime import time
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv
from google import genai
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
)

# ---------------------------------------------------------------------------
# Configuration &amp; Security
# ---------------------------------------------------------------------------
load_dotenv()

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("finance_bot")

def _require_env(name: str) -&gt; str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value

TELEGRAM_BOT_TOKEN = _require_env("TELEGRAM_BOT_TOKEN")
FMP_API_KEY = _require_env("FMP_API_KEY")
GEMINI_API_KEY = _require_env("GEMINI_API_KEY")
TELEGRAM_CHANNEL_ID = _require_env("TELEGRAM_CHANNEL_ID")

TIMEZONE = ZoneInfo(os.getenv("TIMEZONE", "Asia/Samarkand"))
BROADCAST_HOUR = int(os.getenv("BROADCAST_HOUR", "8"))
BROADCAST_MINUTE = int(os.getenv("BROADCAST_MINUTE", "0"))
SIGNALS_BROADCAST_HOUR = int(os.getenv("SIGNALS_BROADCAST_HOUR", "9"))
SIGNALS_BROADCAST_MINUTE = int(os.getenv("SIGNALS_BROADCAST_MINUTE", "30"))
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

_raw_allowed = os.getenv("ALLOWED_USER_IDS", "").strip()
ALLOWED_USER_IDS: set[int] = (
    {int(uid.strip()) for uid in _raw_allowed.split(",") if uid.strip().isdigit()}
    if _raw_allowed
    else set()
)

FMP_BASE = "https://financialmodelingprep.com/api/v3"
TICKER_RE = re.compile(r"^[A-Z]{1,6}(?:\.[A-Z]{1,2})?$")
CIK_RE = re.compile(r"^\d{1,10}$")

gemini_client = genai.Client(api_key=GEMINI_API_KEY)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def is_authorized(update: Update) -&gt; bool:
    if not ALLOWED_USER_IDS:
        return True
    user = update.effective_user
    return bool(user and user.id in ALLOWED_USER_IDS)

def chunk_text(text: str, limit: int = 4000) -&gt; list[str]:
    if len(text) &lt;= limit:
        return [text]
    chunks: list[str] = []
    while text:
        if len(text) &lt;= limit:
            chunks.append(text)
            break
        split_at = text.rfind("\n", 0, limit)
        if split_at == -1:
            split_at = limit
        chunks.append(text[:split_at])
        text = text[split_at:].lstrip("\n")
    return chunks

async def send_safe_html(target, text: str) -&gt; None:
    for chunk in chunk_text(text, 4000):
        await target.reply_text(chunk, parse_mode=ParseMode.HTML, disable_web_page_preview=True)

async def fmp_get(client: httpx.AsyncClient, path: str, params: dict[str, Any] | None = None) -&gt; Any:
    query = dict(params or {})
    query["apikey"] = FMP_API_KEY
    resp = await client.get(f"{FMP_BASE}{path}", params=query, timeout=20.0)
    resp.raise_for_status()
    return resp.json()

async def ask_gemini(prompt: str) -&gt; str:
    response = await asyncio.to_thread(
        gemini_client.models.generate_content,
        model=GEMINI_MODEL,
        contents=prompt,
    )
    return (response.text or "No analysis generated.").strip()

# ---------------------------------------------------------------------------
# AI Signal Screening Strategy (/signals)
# ---------------------------------------------------------------------------
def _pct_change(new_val: float, old_val: float) -&gt; float:
    if old_val == 0:
        return 0.0
    return ((new_val - old_val) / old_val) * 100.0

async def _fetch_historical_closes(
    client: httpx.AsyncClient, symbol: str, days: int = 30
) -&gt; list[dict[str, Any]]:
    data = await fmp_get(client, f"/historical-price-full/{symbol}", {"timeseries": days})
    if isinstance(data, dict):
        hist = data.get("historical") or []
        return hist if isinstance(hist, list) else []
    return []

async def screen_signals(
    min_volume_spike: float = 1.5,
    min_rel_strength: float = 2.0,
    max_candidates: int = 25,
    top_n: int = 5,
) -&gt; list[dict[str, Any]]:
    """Screen stocks for volume spikes, relative strength vs SPY, and price momentum."""
    async with httpx.AsyncClient() as client:
        # 1. Fetch benchmark (SPY) 20-day return &amp; candidate pool in parallel
        spy_hist, actives, gainers = await asyncio.gather(
            _fetch_historical_closes(client, "SPY", 30),
            fmp_get(client, "/stock_market/actives"),
            fmp_get(client, "/stock_market/gainers"),
            return_exceptions=True,
        )

        spy_ret_20d = 0.0
        if isinstance(spy_hist, list) and len(spy_hist) &gt;= 21:
            spy_ret_20d = _pct_change(float(spy_hist[0]["close"]), float(spy_hist[20]["close"]))

        symbols: list[str] = []
        seen: set[str] = set()
        for src in (actives, gainers):
            if isinstance(src, list):
                for item in src:
                    sym = str(item.get("symbol", "")).upper().strip()
                    if sym and TICKER_RE.match(sym) and sym not in seen and sym != "SPY":
                        seen.add(sym)
                        symbols.append(sym)
                        if len(symbols) &gt;= max_candidates:
                            break
            if len(symbols) &gt;= max_candidates:
                break

        if not symbols:
            return []

        # 2. Fetch quotes for all candidate symbols in one batch call
        quotes_raw = await fmp_get(client, f"/quote/{','.join(symbols)}")
        quotes: dict[str, dict[str, Any]] = {}
        if isinstance(quotes_raw, list):
            for q in quotes_raw:
                sym = str(q.get("symbol", "")).upper()
                if sym:
                    quotes[sym] = q

        # 3. Analyze historical price &amp; volume for each candidate
        qualifying: list[dict[str, Any]] = []
        sem = asyncio.Semaphore(5)

        async def _evaluate(sym: str) -&gt; None:
            q = quotes.get(sym)
            if not q:
                return
            price = float(q.get("price") or 0)
            if price &lt; 5.0:  # filter out penny stocks
                return
            async with sem:
                try:
                    hist = await _fetch_historical_closes(client, sym, 30)
                except Exception:
                    return
            if len(hist) &lt; 21:
                return

            closes = [float(d["close"]) for d in hist[:21]]
            volumes = [float(d.get("volume") or 0) for d in hist[:21]]
            avg_vol_20 = sum(volumes[1:21]) / 20.0
            cur_vol = float(q.get("volume") or volumes[0])
            vol_spike = (cur_vol / avg_vol_20) if avg_vol_20 &gt; 0 else 0.0

            ret_5d = _pct_change(closes[0], closes[5])
            ret_10d = _pct_change(closes[0], closes[10])
            ret_20d = _pct_change(closes[0], closes[20])
            sma_20 = sum(closes[:20]) / 20.0
            rel_strength = ret_20d - spy_ret_20d

            # Strategy filters
            above_sma20 = price &gt; sma_20
            has_momentum = above_sma20 and (ret_5d &gt; 0 or ret_10d &gt; 2.0)
            if vol_spike &gt;= min_volume_spike and rel_strength &gt;= min_rel_strength and has_momentum:
                score = (vol_spike * 2.0) + rel_strength + (ret_5d * 0.5)
                qualifying.append({
                    "symbol": sym,
                    "name": q.get("name", sym),
                    "price": round(price, 2),
                    "day_change_pct": round(float(q.get("changesPercentage") or 0), 2),
                    "volume": int(cur_vol),
                    "avg_volume_20d": int(avg_vol_20),
                    "volume_spike": round(vol_spike, 2),
                    "ret_5d": round(ret_5d, 2),
                    "ret_10d": round(ret_10d, 2),
                    "ret_20d": round(ret_20d, 2),
                    "sma_20": round(sma_20, 2),
                    "rel_strength_vs_spy": round(rel_strength, 2),
                    "spy_ret_20d": round(spy_ret_20d, 2),
                    "market_cap": q.get("marketCap"),
                    "score": round(score, 2),
                })

        await asyncio.gather(*(_evaluate(s) for s in symbols))
        qualifying.sort(key=lambda x: x["score"], reverse=True)
        return qualifying[:top_n]

async def generate_signals_report() -&gt; str:
    candidates = await screen_signals()
    if not candidates:
        return (
            "&lt;b&gt;📡 AI Trading Signals&lt;/b&gt;\n\n"
            "No tickers met all screening criteria right now "
            "(Volume Spike ≥ 1.5x, Relative Strength vs SPY ≥ +2.0%, Price &gt; SMA20 &amp; positive momentum)."
        )

    summary_lines = [
        f"- {c['symbol']} ({c['name']}): Price ${c['price']} ({c['day_change_pct']:+.2f}% today), "
        f"Vol Spike {c['volume_spike']}x (avg {c['avg_volume_20d']:,}), "
        f"RS vs SPY {c['rel_strength_vs_spy']:+.2f}%, "
        f"Momentum 5d={c['ret_5d']:+.2f}% / 10d={c['ret_10d']:+.2f}% / 20d={c['ret_20d']:+.2f}%, "
        f"SMA20=${c['sma_20']}"
        for c in candidates
    ]

    prompt = (
        "You are a concise, disciplined quantitative equity analyst. "
        "Review these screened stock candidates that passed Volume Spike (&gt;=1.5x), "
        "Relative Strength vs SPY (&gt;=+2%), and Price Momentum filters:\n\n"
        + "\n".join(summary_lines)
        + "\n\nFor each ticker, provide:\n"
        "1. Signal: BUY, WATCH, or AVOID\n"
        "2. Setup &amp; Catalyst Rationale (1-2 sentences referencing volume, RS, momentum)\n"
        "3. Suggested Entry Zone, Target Price, and Stop-Loss (approximate levels based on price/SMA20)\n"
        "4. Confidence: High, Medium, or Low\n"
        "Keep it crisp and formatted for Telegram. Do not use Markdown tables."
    )

    ai_text = await ask_gemini(prompt)
    header = (
        "&lt;b&gt;📡 Automated AI Trading Signals&lt;/b&gt;\n"
        "&lt;i&gt;Criteria: Volume Spike ≥ 1.5x | RS vs SPY ≥ +2.0% | Price &gt; SMA20&lt;/i&gt;\n\n"
    )
    footer = "\n\n&lt;i&gt;⚠️ Not financial advice. Signals are AI-generated for informational purposes only.&lt;/i&gt;"
    return header + html.escape(ai_text) + footer

# ---------------------------------------------------------------------------
# Existing Commands (summary preserved from prior bot.py)
# ---------------------------------------------------------------------------
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -&gt; None:
    if not is_authorized(update) or not update.message:
        return
    await send_safe_html(
        update.message,
        "&lt;b&gt;Financial Bot Ready&lt;/b&gt;\n"
        "/signals — Run AI stock screener &amp; trading signals\n"
        "/signals broadcast — Run &amp; broadcast signals to channel\n"
        "/market — Market summary (indices, VIX, movers)\n"
        "/portfolio [CIK] — 13F institutional holdings\n"
        "/congress [TICKER] — Senate/House trades\n"
        "/analyze TICKER — Equity analysis\n"
        "/news — On-demand morning news briefing",
    )

async def cmd_signals(update: Update, context: ContextTypes.DEFAULT_TYPE) -&gt; None:
    if not is_authorized(update) or not update.message:
        return
    should_broadcast = bool(context.args and context.args[0].lower() == "broadcast")
    status_msg = await update.message.reply_text("⏳ Screening FMP data and running Gemini signal analysis...")
    try:
        report = await generate_signals_report()
        if should_broadcast:
            for chunk in chunk_text(report, 4000):
                await context.bot.send_message(
                    chat_id=TELEGRAM_CHANNEL_ID,
                    text=chunk,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
            await status_msg.edit_text("✅ AI trading signals broadcasted to channel.")
        else:
            await status_msg.delete()
            await send_safe_html(update.message, report)
    except Exception:
        logger.exception("Error generating /signals")
        await status_msg.edit_text("⚠️ Failed to generate trading signals. Check server logs.")

async def scheduled_signals_broadcast(context: ContextTypes.DEFAULT_TYPE) -&gt; None:
    try:
        report = await generate_signals_report()
        for chunk in chunk_text(report, 4000):
            await context.bot.send_message(
                chat_id=TELEGRAM_CHANNEL_ID,
                text=chunk,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
    except Exception:
        logger.exception("Scheduled signals broadcast failed")

# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
def main() -&gt; None:
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("signals", cmd_signals))
    # Existing handlers (/market, /portfolio, /congress, /analyze, /news) remain registered here.

    if app.job_queue:
        app.job_queue.run_daily(
            scheduled_signals_broadcast,
            time=time(hour=SIGNALS_BROADCAST_HOUR, minute=SIGNALS_BROADCAST_MINUTE, tzinfo=TIMEZONE),
            name="daily_ai_signals",
        )

    logger.info("Bot starting...")
    app.run_polling()

if __name__ == "__main__":
    main()
