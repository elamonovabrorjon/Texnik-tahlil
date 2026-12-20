import asyncio
import datetime as dt
import html
import logging
import os
import re
from typing import Any, Optional
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv
from google import genai
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
)

load_dotenv()

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("finance_bot")


def _require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


TELEGRAM_BOT_TOKEN = _require_env("TELEGRAM_BOT_TOKEN")
FMP_API_KEY = _require_env("FMP_API_KEY")
GEMINI_API_KEY = _require_env("GEMINI_API_KEY")
TELEGRAM_CHANNEL_ID = _require_env("TELEGRAM_CHANNEL_ID")

TIMEZONE_NAME = os.getenv("TIMEZONE", "Asia/Tashkent").strip()
TZ = ZoneInfo(TIMEZONE_NAME)
BROADCAST_HOUR = int(os.getenv("BROADCAST_HOUR", "8"))
BROADCAST_MINUTE = int(os.getenv("BROADCAST_MINUTE", "0"))
SIGNALS_BROADCAST_HOUR = int(os.getenv("SIGNALS_BROADCAST_HOUR", "9"))
SIGNALS_BROADCAST_MINUTE = int(os.getenv("SIGNALS_BROADCAST_MINUTE", "30"))
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()

_raw_allowed = os.getenv("ALLOWED_USER_IDS", "").strip()
ALLOWED_USER_IDS: set[int] = {
    int(uid.strip()) for uid in _raw_allowed.split(",") if uid.strip().isdigit()
}

FMP_BASE = "https://financialmodelingprep.com/api/v3"
FMP_V4_BASE = "https://financialmodelingprep.com/api/v4"
TICKER_RE = re.compile(r"^[A-Z0-9.\-]{1,10}$")
CIK_RE = re.compile(r"^\d{1,10}$")
DEFAULT_BERKSHIRE_CIK = "0001067983"
MAX_TELEGRAM_LEN = 4000

gemini_client = genai.Client(api_key=GEMINI_API_KEY)


def is_authorized(update: Update) -> bool:
    if not ALLOWED_USER_IDS:
        return True
    user = update.effective_user
    return user is not None and user.id in ALLOWED_USER_IDS


def sanitize_ticker(raw: str) -> Optional[str]:
    ticker = raw.strip().upper()
    return ticker if TICKER_RE.fullmatch(ticker) else None


def sanitize_cik(raw: str) -> Optional[str]:
    raw_clean = raw.strip()
    if not raw_clean or not CIK_RE.fullmatch(raw_clean):
        return None
    return raw_clean.zfill(10)


def chunk_text(text: str, limit: int = MAX_TELEGRAM_LEN) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        if len(current) + len(line) > limit:
            if current:
                chunks.append(current.rstrip())
                current = ""
            while len(line) > limit:
                chunks.append(line[:limit])
                line = line[limit:]
        current += line
    if current.strip():
        chunks.append(current.rstrip())
    return chunks


async def send_safe_html(
    target_chat_id: int | str,
    text: str,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    for part in chunk_text(text):
        await context.bot.send_message(
            chat_id=target_chat_id,
            text=part,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )


async def fmp_get(
    path: str,
    params: Optional[dict[str, Any]] = None,
    *,
    v4: bool = False,
) -> Any:
    base = FMP_V4_BASE if v4 else FMP_BASE
    query = dict(params or {})
    query["apikey"] = FMP_API_KEY
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(f"{base}/{path.lstrip('/')}", params=query)
        resp.raise_for_status()
        return resp.json()


async def ask_gemini(prompt: str) -> str:
    def _call() -> str:
        response = gemini_client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
        )
        return (response.text or "Tahlil yaratilmadi.").strip()

    return await asyncio.to_thread(_call)


def _pct_change(new_val: float, old_val: float) -> float:
    if old_val == 0:
        return 0.0
    return ((new_val - old_val) / old_val) * 100.0


async def _fetch_historical_closes(symbol: str, days: int = 30) -> list[dict[str, Any]]:
    data = await fmp_get(f"historical-price-full/{symbol}", {"timeseries": days})
    if isinstance(data, dict):
        hist = data.get("historical") or []
        return hist if isinstance(hist, list) else []
    return []


async def build_morning_briefing() -> str:
    indices, sectors, news = await asyncio.gather(
        fmp_get("quote/^GSPC,^IXIC,^DJI"),
        fmp_get("sector-performance"),
        fmp_get("stock_news", {"limit": 8}),
        return_exceptions=True,
    )
    prompt = (
        "Uzbek tilida qisqa va aniq tonggi bozor sharhi yoz. "
        "1. Asosiy indekslar\n2. Kuchli va kuchsiz sektorlar\n"
        "3. Muhim yangiliklar\n4. Qisqa xavf/kuzatuv eslatmasi\n\n"
        f"Sana: {dt.datetime.now(TZ).strftime('%Y-%m-%d %H:%M %Z')}\n"
        f"Indekslar: {indices}\n"
        f"Sektorlar: {sectors}\n"
        f"Yangiliklar: {news}"
    )
    return await ask_gemini(prompt)


async def build_market_summary() -> str:
    indices, gainers, losers, actives = await asyncio.gather(
        fmp_get("quote/^GSPC,^IXIC,^DJI,^VIX"),
        fmp_get("stock_market/gainers"),
        fmp_get("stock_market/losers"),
        fmp_get("stock_market/actives"),
        return_exceptions=True,
    )
    prompt = (
        "Uzbek tilida AQSh fond bozori holatini qisqa sharhla: "
        "indekslar, VIX, eng ko'p o'sgan/tushgan aksiyalar va xulosa.\n\n"
        f"Indekslar: {indices}\n"
        f"Gainers: {gainers[:5] if isinstance(gainers, list) else gainers}\n"
        f"Losers: {losers[:5] if isinstance(losers, list) else losers}\n"
        f"Actives: {actives[:5] if isinstance(actives, list) else actives}"
    )
    return await ask_gemini(prompt)


async def build_portfolio_summary(cik: str) -> str:
    holdings = await fmp_get(f"form-thirteen/{cik}", {"limit": 10})
    if not isinstance(holdings, list) or not holdings:
        return f"CIK {cik} uchun 13F ma'lumot topilmadi."
    prompt = (
        f"Uzbek tilida CIK {cik} bo'yicha top 13F institutsional pozitsiyalarni tahlil qil:\n\n"
        f"{holdings[:10]}"
    )
    return await ask_gemini(prompt)


async def build_congress_trades(ticker: Optional[str] = None) -> str:
    params: dict[str, Any] = {"limit": 10}
    if ticker:
        params["symbol"] = ticker
    senate, house = await asyncio.gather(
        fmp_get("senate-trading", params, v4=True),
        fmp_get("house-disclosure", params, v4=True),
        return_exceptions=True,
    )
    prompt = (
        "Uzbek tilida AQSh Kongressi (Senat va Vakillar palatasi) savdolarini qisqa umumlashtir. "
        "Moliyaviy maslahat berma.\n\n"
        f"Ticker: {ticker or 'Barchasi'}\n"
        f"Senate: {senate[:8] if isinstance(senate, list) else senate}\n"
        f"House: {house[:8] if isinstance(house, list) else house}"
    )
    return await ask_gemini(prompt)


async def build_stock_analysis(ticker: str) -> str:
    quote, profile = await asyncio.gather(
        fmp_get(f"quote/{ticker}"),
        fmp_get(f"profile/{ticker}"),
        return_exceptions=True,
    )
    if not quote:
        return f"{ticker} uchun kotirovka topilmadi."
    prompt = (
        f"Uzbek tilida {ticker} aksiyasini tahlil qil: biznes, narx/ko'rsatkichlar, "
        "kuchli tomonlar, risklar. Oxirida moliyaviy maslahat emasligi yozilsin.\n\n"
        f"Quote: {quote}\nProfile: {profile}"
    )
    return await ask_gemini(prompt)


async def screen_signals(
    min_volume_spike: float = 1.5,
    min_rel_strength: float = 2.0,
    max_candidates: int = 25,
    top_n: int = 5,
) -> list[dict[str, Any]]:
    spy_hist, actives, gainers = await asyncio.gather(
        _fetch_historical_closes("SPY", 30),
        fmp_get("stock_market/actives"),
        fmp_get("stock_market/gainers"),
        return_exceptions=True,
    )

    spy_ret_20d = 0.0
    if isinstance(spy_hist, list) and len(spy_hist) >= 21:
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
                    if len(symbols) >= max_candidates:
                        break
        if len(symbols) >= max_candidates:
            break

    if not symbols:
        return []

    quotes_raw = await fmp_get(f"quote/{','.join(symbols)}")
    quotes: dict[str, dict[str, Any]] = {}
    if isinstance(quotes_raw, list):
        for q in quotes_raw:
            sym = str(q.get("symbol", "")).upper()
            if sym:
                quotes[sym] = q

    qualifying: list[dict[str, Any]] = []
    sem = asyncio.Semaphore(5)

    async def _evaluate(sym: str) -> None:
        q = quotes.get(sym)
        if not q:
            return
        price = float(q.get("price") or 0)
        if price < 5.0:
            return
        async with sem:
            try:
                hist = await _fetch_historical_closes(sym, 30)
            except Exception:
                return
        if len(hist) < 21:
            return

        closes = [float(d["close"]) for d in hist[:21]]
        volumes = [float(d.get("volume") or 0) for d in hist[:21]]
        avg_vol_20 = sum(volumes[1:21]) / 20.0
        cur_vol = float(q.get("volume") or volumes[0])
        vol_spike = (cur_vol / avg_vol_20) if avg_vol_20 > 0 else 0.0

        ret_5d = _pct_change(closes[0], closes[5])
        ret_10d = _pct_change(closes[0], closes[10])
        ret_20d = _pct_change(closes[0], closes[20])
        sma_20 = sum(closes[:20]) / 20.0
        rel_strength = ret_20d - spy_ret_20d

        above_sma20 = price > sma_20
        has_momentum = above_sma20 and (ret_5d > 0 or ret_10d > 2.0)
        if vol_spike >= min_volume_spike and rel_strength >= min_rel_strength and has_momentum:
            score = (vol_spike * 2.0) + rel_strength + (ret_5d * 0.5)
            qualifying.append({
                "symbol": sym,
                "name": q.get("name", sym),
                "price": round(price, 2),
                "volume_spike": round(vol_spike, 2),
                "ret_5d": round(ret_5d, 2),
                "ret_10d": round(ret_10d, 2),
                "ret_20d": round(ret_20d, 2),
                "sma_20": round(sma_20, 2),
                "rel_strength_vs_spy": round(rel_strength, 2),
                "score": round(score, 2),
            })

    await asyncio.gather(*(_evaluate(s) for s in symbols))
    qualifying.sort(key=lambda x: x["score"], reverse=True)
    return qualifying[:top_n]


async def generate_signals_report() -> str:
    candidates = await screen_signals()
    if not candidates:
        return (
            "<b>AI Savdo Signallari</b>\n\n"
            "Hozircha filtrdan o'tgan aksiya topilmadi "
            "(Hajm >= 1.5x, SPY ga nisbatan kuch >= +2.0%, Narx &gt; SMA20)."
        )

    lines = [
        f"- {c['symbol']} (${c['price']}): Vol {c['volume_spike']}x, "
        f"RS {c['rel_strength_vs_spy']:+.2f}%, 5d={c['ret_5d']:+.2f}%, SMA20=${c['sma_20']}"
        for c in candidates
    ]
    prompt = (
        "Uzbek tilida qisqa savdo signallari ber (BUY/WATCH/AVOID, sabab, taxminiy kirish/maqsad/stop, ishonch). "
        "Moliyaviy maslahat emas.\n\n" + "\n".join(lines)
    )
    ai_text = await ask_gemini(prompt)
    return (
        "<b>Avtomatik AI Savdo Signallari</b>\n\n"
        + html.escape(ai_text)
        + "\n\n<i>Eslatma: bu moliyaviy maslahat emas.</i>"
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update) or not update.effective_chat:
        return
    msg = (
        "<b>Bot tayyor</b>\n"
        "/signals - AI signallar\n"
        "/signals broadcast - Signallarni kanalga yuborish\n"
        "/market - Bozor xulosasi\n"
        "/news - Tonggi yangiliklar\n"
        "/portfolio [CIK] - 13F portfel\n"
        "/congress [TICKER] - Kongress savdolari\n"
        "/analyze TICKER - Aksiya tahlili"
    )
    await send_safe_html(update.effective_chat.id, msg, context)


async def cmd_market(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update) or not update.effective_chat:
        return
    await update.effective_chat.send_action("typing")
    try:
        report = await build_market_summary()
    except Exception:
        logger.exception("Market summary error")
        report = "Bozor xulosasini olishda xatolik."
    await send_safe_html(update.effective_chat.id, html.escape(report), context)


async def cmd_news(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update) or not update.effective_chat:
        return
    await update.effective_chat.send_action("typing")
    try:
        report = await build_morning_briefing()
    except Exception:
        logger.exception("News error")
        report = "Yangiliklarni olishda xatolik."
    await send_safe_html(update.effective_chat.id, html.escape(report), context)


async def cmd_portfolio(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update) or not update.effective_chat:
        return
    raw_cik = context.args[0] if context.args else DEFAULT_BERKSHIRE_CIK
    cik = sanitize_cik(raw_cik)
    if not cik:
        await send_safe_html(update.effective_chat.id, "CIK noto'g'ri.", context)
        return
    await update.effective_chat.send_action("typing")
    try:
        report = await build_portfolio_summary(cik)
    except Exception:
        logger.exception("Portfolio error")
        report = "13F ma'lumotini olishda xatolik."
    await send_safe_html(update.effective_chat.id, html.escape(report), context)


async def cmd_congress(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update) or not update.effective_chat:
        return
    ticker = sanitize_ticker(context.args[0]) if context.args else None
    await update.effective_chat.send_action("typing")
    try:
        report = await build_congress_trades(ticker)
    except Exception:
        logger.exception("Congress error")
        report = "Kongress ma'lumotini olishda xatolik."
    await send_safe_html(update.effective_chat.id, html.escape(report), context)


async def cmd_analyze(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update) or not update.effective_chat:
        return
    if not context.args:
        await send_safe_html(update.effective_chat.id, "Misol: /analyze AAPL", context)
        return
    ticker = sanitize_ticker(context.args[0])
    if not ticker:
        await send_safe_html(update.effective_chat.id, "Ticker noto'g'ri.", context)
        return
    await update.effective_chat.send_action("typing")
    try:
        report = await build_stock_analysis(ticker)
    except Exception:
        logger.exception("Analyze error")
        report = f"{ticker} tahlilida xatolik."
    await send_safe_html(update.effective_chat.id, html.escape(report), context)


async def cmd_signals(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update) or not update.message:
        return
    should_broadcast = bool(context.args and context.args[0].lower() == "broadcast")
    status_msg = await update.message.reply_text("Signallar tayyorlanmoqda...")
    try:
        report = await generate_signals_report()
        if should_broadcast:
            await send_safe_html(TELEGRAM_CHANNEL_ID, report, context)
            await status_msg.edit_text("Signallar kanalga yuborildi.")
        else:
            await status_msg.delete()
            await send_safe_html(update.message.chat_id, report, context)
    except Exception:
        logger.exception("Signals error")
        await status_msg.edit_text("Signallarni yaratishda xatolik.")


async def morning_broadcast_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        briefing = await build_morning_briefing()
        header = f"<b>Tonggi bozor sharhi ({dt.datetime.now(TZ).strftime('%Y-%m-%d')})</b>\n\n"
        await send_safe_html(TELEGRAM_CHANNEL_ID, header + html.escape(briefing), context)
    except Exception:
        logger.exception("Morning broadcast failed")


async def scheduled_signals_broadcast(context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        report = await generate_signals_report()
        await send_safe_html(TELEGRAM_CHANNEL_ID, report, context)
    except Exception:
        logger.exception("Signals broadcast failed")


def main() -> None:
    app: Application = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_start))
    app.add_handler(CommandHandler("market", cmd_market))
    app.add_handler(CommandHandler("news", cmd_news))
    app.add_handler(CommandHandler("portfolio", cmd_portfolio))
    app.add_handler(CommandHandler("congress", cmd_congress))
    app.add_handler(CommandHandler("analyze", cmd_analyze))
    app.add_handler(CommandHandler("signals", cmd_signals))

    if app.job_queue is None:
        raise RuntimeError("JobQueue mavjud emas. python-telegram-bot[job-queue] o'rnating.")

    app.job_queue.run_daily(
        morning_broadcast_job,
        time=dt.time(hour=BROADCAST_HOUR, minute=BROADCAST_MINUTE, tzinfo=TZ),
        name="morning_news_broadcast",
    )
    app.job_queue.run_daily(
        scheduled_signals_broadcast,
        time=dt.time(hour=SIGNALS_BROADCAST_HOUR, minute=SIGNALS_BROADCAST_MINUTE, tzinfo=TZ),
        name="daily_ai_signals",
    )

    logger.info("Bot ishga tushdi.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
