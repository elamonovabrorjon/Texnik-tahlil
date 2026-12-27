import os
import re
import time
import html
import hashlib
import sqlite3
import logging
import threading
import datetime
import asyncio
import urllib.request
import xml.etree.ElementTree as ET
from flask import Flask, request
from telegram import (
    Bot,
    KeyboardButton,
    ReplyKeyboardMarkup,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.constants import ParseMode
from google import genai

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("bbloomberg_uz_bot")

app = Flask(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
ADMIN_ID_STR = os.getenv("ADMIN_ID", "").strip()
ADMIN_ID = int(ADMIN_ID_STR) if ADMIN_ID_STR.isdigit() else 0
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_TEXT_MODEL = os.getenv("GEMINI_TEXT_MODEL", "gemini-3.5-flash-lite").strip()
PORT = int(os.getenv("PORT", "10000"))
CHANNEL_FOOTER = "Kanal: @bbloomberg_uz"
DB_PATH = os.getenv("SEEN_DB_PATH", "/tmp/seen_news.db")

BTN_PORTFOLIO = "Investorlar portfeli"
BTN_CONGRESS_TRADES = "Kongress savdolari"
BTN_MARKET_SUMMARY = "Bozor xulosasi"
BTN_LANG_TOGGLE = "Til / Тил (Lotin/Kirill)"
BTN_COMPETITORS = "Raqobat tahlili"
BTN_CONGRESS_MEMBERS = "Kongress ishtirokchilari"
BTN_VIP_PORTFOLIO = "Investorlar portfeli (VIP)"
BTN_VIP_TEACHER = "VIP Ustoz rejimi"
BTN_CHANNEL_POST = "📢 Kanalga yozish"
BTN_CANCEL = "❌ Bekor qilish"

USER_STATE = {}
DRAFT_POSTS = {}
STATE_LOCK = threading.Lock()
DB_LOCK = threading.Lock()
WORKER_LOCK = threading.Lock()

genai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

SKIP_PHRASES = [
    "my daughter", "my son", "forever home", "moneyist", "earns $",
    "lives rent-free", "401(k)", "retirement", "retired", "dear ",
    "vacation", "recipe", "diet", "exercise", "airfare",
]

BLOCKED_TITLE_PREFIXES = [
    "jobless claims fall to lowest level since mid-may",
    "bitcoin s government adoption came with a hefty price",
    "bitcoin’s government adoption came with a hefty price",
    "us crypto regulation the year in review",
    "eu s mica crypto register shows cracks",
    "lido operator launchnodes to exit ethereum validators",
    "don t worry too much about a broad stock market",
    "don’t worry too much about a broad stock-market",
]


def _init_db():
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS seen_news (news_key TEXT PRIMARY KEY, created_at TEXT)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS user_prefs (user_id INTEGER PRIMARY KEY, lang TEXT DEFAULT 'lat')"
            )
            conn.commit()
        finally:
            conn.close()


def _is_seen(key: str) -> bool:
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        try:
            cur = conn.execute("SELECT 1 FROM seen_news WHERE news_key = ?", (key,))
            return cur.fetchone() is not None
        finally:
            conn.close()


def _mark_seen(keys):
    if not keys:
        return
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        try:
            conn.executemany(
                "INSERT OR IGNORE INTO seen_news (news_key, created_at) VALUES (?, ?)",
                [(k, now) for k in keys],
            )
            conn.execute(
                """
                DELETE FROM seen_news
                WHERE news_key NOT IN (
                    SELECT news_key FROM seen_news ORDER BY rowid DESC LIMIT 1500
                )
                """
            )
            conn.commit()
        finally:
            conn.close()


def _get_user_lang(user_id: int) -> str:
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        try:
            cur = conn.execute("SELECT lang FROM user_prefs WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
            return row[0] if row else "lat"
        finally:
            conn.close()


def _toggle_user_lang(user_id: int) -> str:
    current = _get_user_lang(user_id)
    nxt = "cyr" if current == "lat" else "lat"
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        try:
            conn.execute(
                "INSERT INTO user_prefs (user_id, lang) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET lang = excluded.lang",
                (user_id, nxt),
            )
            conn.commit()
        finally:
            conn.close()
    return nxt


def _format_by_lang(text_lat: str, text_cyr: str, lang: str) -> str:
    return text_cyr if lang == "cyr" else text_lat


def _build_main_keyboard(is_admin: bool, lang: str = "lat") -> ReplyKeyboardMarkup:
    rows = [
        [
            KeyboardButton(_format_by_lang(BTN_PORTFOLIO, "Инвесторлар портфели", lang)),
            KeyboardButton(_format_by_lang(BTN_CONGRESS_TRADES, "Конгресс савдолари", lang)),
        ],
        [
            KeyboardButton(_format_by_lang(BTN_MARKET_SUMMARY, "Бозор хулосаси", lang)),
            KeyboardButton(BTN_LANG_TOGGLE),
        ],
        [
            KeyboardButton(_format_by_lang(BTN_COMPETITORS, "Рақобат таҳлили", lang)),
            KeyboardButton(_format_by_lang(BTN_CONGRESS_MEMBERS, "Конгресс иштирокчилари", lang)),
        ],
    ]
    if is_admin:
        rows.append([
            KeyboardButton(_format_by_lang(BTN_VIP_PORTFOLIO, "Инвесторлар портфели (VIP)", lang)),
            KeyboardButton(_format_by_lang(BTN_VIP_TEACHER, "VIP Устоз режими", lang)),
        ])
        rows.append([
            KeyboardButton(_format_by_lang(BTN_CHANNEL_POST, "📢 Каналга ёзиш", lang)),
        ])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def _build_cancel_keyboard(lang: str = "lat") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[KeyboardButton(_format_by_lang(BTN_CANCEL, "❌ Бекор қилиш", lang))]],
        resize_keyboard=True,
    )


def _build_quick_inline_keyboard(is_admin: bool, lang: str = "lat") -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                _format_by_lang("Portfel", "Портфел", lang),
                callback_data="sec:portfolio",
            ),
            InlineKeyboardButton(
                _format_by_lang("Bozor", "Бозор", lang),
                callback_data="sec:market",
            ),
        ],
        [
            InlineKeyboardButton(
                _format_by_lang("Kongress savdo", "Конгресс савдо", lang),
                callback_data="sec:congress_trades",
            ),
            InlineKeyboardButton(
                _format_by_lang("Raqobat", "Рақобат", lang),
                callback_data="sec:competitors",
            ),
        ],
        [
            InlineKeyboardButton(
                BTN_LANG_TOGGLE,
                callback_data="sec:lang",
            ),
        ],
    ]
    if is_admin:
        rows.append([
            InlineKeyboardButton(
                _format_by_lang(BTN_CHANNEL_POST, "📢 Каналга ёзиш", lang),
                callback_data="admin_post",
            ),
        ])
        rows.append([
            InlineKeyboardButton(
                _format_by_lang("VIP Portfel", "VIP Портфел", lang),
                callback_data="sec:vip_portfolio",
            ),
            InlineKeyboardButton(
                _format_by_lang("VIP Ustoz", "VIP Устоз", lang),
                callback_data="sec:vip_teacher",
            ),
        ])
    return InlineKeyboardMarkup(rows)


def _run_async(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _send_channel_text_async(text, reply_markup=None):
    if not BOT_TOKEN or not CHANNEL_ID:
        raise RuntimeError("BOT_TOKEN yoki CHANNEL_ID sozlanmagan.")
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.send_message(
            chat_id=CHANNEL_ID,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=reply_markup,
        )


async def _send_private_text_async(chat_id, text, reply_markup=None):
    if not BOT_TOKEN:
        return
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=reply_markup,
        )


async def _answer_callback_async(callback_query_id, text=None, show_alert=False):
    if not BOT_TOKEN or not callback_query_id:
        return
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.answer_callback_query(
            callback_query_id=callback_query_id,
            text=text,
            show_alert=show_alert,
        )


def _normalize_button_action(text: str) -> str:
    t = (text or "").strip().lower()
    if t in {"til / тил (lotin/kirill)", "til", "тил"}:
        return "lang"
    if t in {"investorlar portfeli", "инвесторлар портфели"}:
        return "portfolio"
    if t in {"kongress savdolari", "конгресс савдолари"}:
        return "congress_trades"
    if t in {"bozor xulosasi", "бозор хулосаси"}:
        return "market"
    if t in {"raqobat tahlili", "рақобат таҳлили"}:
        return "competitors"
    if t in {"kongress ishtirokchilari", "конгресс иштирокчилари"}:
        return "congress_members"
    if t in {"investorlar portfeli (vip)", "инвесторлар портфели (vip)"}:
        return "vip_portfolio"
    if t in {"vip ustoz rejimi", "vip устоз режими"}:
        return "vip_teacher"
    if t in {"📢 kanalga yozish", "📢 каналга ёзиш", "kanalga yozish", "каналга ёзиш"}:
        return "admin_post"
    if t in {"❌ bekor qilish", "❌ бекор қилиш", "bekor qilish", "бекор қилиш"}:
        return "cancel"
    return ""


def _send_admin_post_prompt(chat_id: int, is_admin: bool, lang: str):
    kb = _build_main_keyboard(is_admin, lang)
    if not is_admin:
        msg = _format_by_lang(
            "Bu bo‘lim faqat admin uchun (ADMIN_ID ni tekshiring).",
            "Бу бўлим фақат админ учун (ADMIN_ID ни текширинг).",
            lang,
        )
        _run_async(_send_private_text_async(chat_id, msg, reply_markup=kb))
        return
    with STATE_LOCK:
        USER_STATE[chat_id] = "WAITING_POST_TEXT"
    msg = _format_by_lang(
        "📢 Kanalga yuboriladigan xabar matnini yozing.\nBekor qilish uchun <b>❌ Bekor qilish</b> yoki /start bosing.",
        "📢 Каналга юбориладиган хабар матнини ёзинг.\nБекор қилиш учун <b>❌ Бекор қилиш</b> ёки /start босинг.",
        lang,
    )
    _run_async(
        _send_private_text_async(
            chat_id,
            msg,
            reply_markup=_build_cancel_keyboard(lang),
        )
    )


def _dispatch_section_action(chat_id: int, user_id: int, action: str, is_admin: bool, lang: str):
    kb = _build_main_keyboard(is_admin, lang)

    if action == "admin_post":
        _send_admin_post_prompt(chat_id, is_admin, lang)
        return

    if action == "cancel":
        with STATE_LOCK:
            USER_STATE.pop(chat_id, None)
            DRAFT_POSTS.pop(chat_id, None)
        out = _format_by_lang(
            "Amal bekor qilindi.",
            "Амал бекор қилинди.",
            lang,
        )
        _run_async(_send_private_text_async(chat_id, out, reply_markup=kb))
        return

    if action == "lang":
        new_lang = _toggle_user_lang(user_id)
        new_kb = _build_main_keyboard(is_admin, new_lang)
        reply = (
            "Кирилл режими ёқилди."
            if new_lang == "cyr"
            else "Lotin rejimi yoqildi."
        )
        _run_async(_send_private_text_async(chat_id, reply, reply_markup=new_kb))
        return

    if action == "portfolio":
        out = _format_by_lang(
            "<b>Investorlar portfeli</b>\n13F va institutsional kuzatuv bo‘limi faol.",
            "<b>Инвесторлар портфели</b>\n13F ва институционал кузатув бўлими фаол.",
            lang,
        )
    elif action == "congress_trades":
        out = _format_by_lang(
            "<b>Kongress savdolari</b>\nAQSh Kongressi a’zolarining oshkor etilgan bitimlari bo‘limi faol.",
            "<b>Конгресс савдолари</b>\nАҚШ Конгресси аъзоларининг ошкор этилган битимлари бўлими фаол.",
            lang,
        )
    elif action == "market":
        out = _format_by_lang(
            "<b>Bozor xulosasi</b>\nRSS + Gemini oqimi fon rejimida ishlamoqda. Darhol kanalga yuborish uchun <b>📢 Kanalga yozish</b> tugmasidan foydalaning.",
            "<b>Бозор хулосаси</b>\nRSS + Gemini оқими фон режимида ишламоқда. Дарҳол каналга юбориш учун <b>📢 Каналга ёзиш</b> тугмасидан фойдаланинг.",
            lang,
        )
    elif action == "competitors":
        out = _format_by_lang(
            "<b>Raqobat tahlili</b>\nSektor va raqobatchilar taqqoslash bo‘limi faol.",
            "<b>Рақобат таҳлили</b>\nСектор ва рақобатчилар таққослаш бўлими фаол.",
            lang,
        )
    elif action == "congress_members":
        out = _format_by_lang(
            "<b>Kongress ishtirokchilari</b>\nRo‘yxat va faollik monitoringi bo‘limi faol.",
            "<b>Конгресс иштирокчилари</b>\nРўйхат ва фаоллик мониторинги бўлими фаол.",
            lang,
        )
    elif action == "vip_portfolio":
        out = (
            _format_by_lang(
                "<b>VIP Investorlar portfeli</b>\nAdmin rejimi ochildi.",
                "<b>VIP Инвесторлар портфели</b>\nАдмин режими очилди.",
                lang,
            )
            if is_admin
            else _format_by_lang("Ruxsat yo‘q.", "Рухсат йўқ.", lang)
        )
    elif action == "vip_teacher":
        out = (
            _format_by_lang(
                "<b>VIP Ustoz rejimi</b>\nDars va tahlil rejimi faollashtirildi.",
                "<b>VIP Устоз режими</b>\nДарс ва таҳлил режими фаоллаштирилди.",
                lang,
            )
            if is_admin
            else _format_by_lang("Ruxsat yo‘q.", "Рухсат йўқ.", lang)
        )
    else:
        return

    _run_async(_send_private_text_async(chat_id, out, reply_markup=kb))


@app.route("/", methods=["GET", "POST"])
@app.route("/webhook", methods=["GET", "POST"])
def webhook():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}

        if "callback_query" in data:
            cq = data["callback_query"]
            cq_id = cq.get("id")
            from_id = cq.get("from", {}).get("id")
            chat_id = cq.get("message", {}).get("chat", {}).get("id")
            cb_data = (cq.get("data") or "").strip()
            is_admin = bool(ADMIN_ID and from_id == ADMIN_ID)
            lang = _get_user_lang(from_id or chat_id or 0)

            try:
                if cb_data == "admin_post":
                    _run_async(_answer_callback_async(cq_id, "Kanalga yozish rejimi"))
                    if chat_id:
                        _send_admin_post_prompt(chat_id, is_admin, lang)
                elif cb_data == "confirm_post" and chat_id:
                    if not is_admin:
                        _run_async(_answer_callback_async(cq_id, "Ruxsat yo‘q", show_alert=True))
                        return "ok", 200
                    with STATE_LOCK:
                        draft = DRAFT_POSTS.pop(chat_id, None)
                        USER_STATE.pop(chat_id, None)
                    if not draft:
                        _run_async(_answer_callback_async(cq_id, "Qoralama topilmadi"))
                        return "ok", 200
                    forward_text = (
                        f"<b>Admin xabari:</b>\n\n{html.escape(draft)}\n\n{CHANNEL_FOOTER}"
                    )
                    _run_async(_send_channel_text_async(forward_text))
                    _run_async(_answer_callback_async(cq_id, "Kanalga yuborildi!"))
                    done_msg = _format_by_lang(
                        "Xabar kanalga muvaffaqiyatli yuborildi.",
                        "Хабар каналга муваффақиятли юборилди.",
                        lang,
                    )
                    _run_async(
                        _send_private_text_async(
                            chat_id,
                            done_msg,
                            reply_markup=_build_main_keyboard(is_admin, lang),
                        )
                    )
                elif cb_data == "cancel_post" and chat_id:
                    with STATE_LOCK:
                        DRAFT_POSTS.pop(chat_id, None)
                        USER_STATE.pop(chat_id, None)
                    _run_async(_answer_callback_async(cq_id, "Bekor qilindi"))
                    _run_async(
                        _send_private_text_async(
                            chat_id,
                            _format_by_lang("Yuborish bekor qilindi.", "Юбориш бекор қилинди.", lang),
                            reply_markup=_build_main_keyboard(is_admin, lang),
                        )
                    )
                elif cb_data.startswith("sec:") and chat_id:
                    action = cb_data.split(":", 1)[1]
                    _run_async(_answer_callback_async(cq_id))
                    _dispatch_section_action(chat_id, from_id or chat_id, action, is_admin, lang)
                else:
                    _run_async(_answer_callback_async(cq_id))
            except Exception as exc:
                logger.error("Callback javob xatosi: %s", exc)
                try:
                    _run_async(_answer_callback_async(cq_id, f"Xato: {exc}", show_alert=True))
                except Exception:
                    pass
            return "ok", 200

        if "message" in data:
            msg = data["message"]
            chat_id = msg.get("chat", {}).get("id")
            from_id = msg.get("from", {}).get("id", chat_id)
            text = (msg.get("text") or "").strip()

            if not chat_id:
                return "ok", 200

            is_admin = bool(ADMIN_ID and from_id == ADMIN_ID)
            lang = _get_user_lang(from_id)
            kb = _build_main_keyboard(is_admin, lang)

            try:
                if text == "/start":
                    with STATE_LOCK:
                        USER_STATE.pop(chat_id, None)
                        DRAFT_POSTS.pop(chat_id, None)
                    greeting = _format_by_lang(
                        "Salom! Kerakli bo‘limni tanlang.",
                        "Салом! Керакли бўлимни танланг.",
                        lang,
                    )
                    inline_kb = _build_quick_inline_keyboard(is_admin, lang)
                    _run_async(_send_private_text_async(chat_id, greeting, reply_markup=kb))
                    _run_async(
                        _send_private_text_async(
                            chat_id,
                            _format_by_lang("Tezkor boshqaruv:", "Тезкор бошқарув:", lang),
                            reply_markup=inline_kb,
                        )
                    )
                    return "ok", 200

                action = _normalize_button_action(text)
                if action == "cancel":
                    _dispatch_section_action(chat_id, from_id, "cancel", is_admin, lang)
                    return "ok", 200

                if is_admin:
                    with STATE_LOCK:
                        state = USER_STATE.get(chat_id)
                    if state == "WAITING_POST_TEXT" and text and not action:
                        with STATE_LOCK:
                            USER_STATE.pop(chat_id, None)
                            DRAFT_POSTS[chat_id] = text
                        confirm_kb = InlineKeyboardMarkup([
                            [
                                InlineKeyboardButton(
                                    _format_by_lang("✅ Kanalga yuborish", "✅ Каналга юбориш", lang),
                                    callback_data="confirm_post",
                                ),
                                InlineKeyboardButton(
                                    _format_by_lang("❌ Bekor qilish", "❌ Бекор қилиш", lang),
                                    callback_data="cancel_post",
                                ),
                            ]
                        ])
                        preview = _format_by_lang(
                            f"<b>Tasdiqlang — kanalga yuborilsinmi?</b>\n\n{html.escape(text)}",
                            f"<b>Тасдиқланг — каналга юборилсинми?</b>\n\n{html.escape(text)}",
                            lang,
                        )
                        _run_async(_send_private_text_async(chat_id, preview, reply_markup=confirm_kb))
                        return "ok", 200

                if action:
                    _dispatch_section_action(chat_id, from_id, action, is_admin, lang)
            except Exception as exc:
                logger.error("Message handler xatosi: %s", exc)

    return "Bot is running", 200


def _clean_html(raw_text):
    if not raw_text:
        return ""
    text = html.unescape(raw_text)
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.split())


def _news_keys(title: str, link: str = ""):
    words = re.findall(r"[a-z0-9]+", (title or "").lower())
    prefix = " ".join(words[:6])
    full = " ".join(words)
    keys = [
        hashlib.sha1(full.encode("utf-8")).hexdigest(),
        hashlib.sha1(prefix.encode("utf-8")).hexdigest(),
    ]
    if link:
        keys.append(hashlib.sha1(link.strip().lower().encode("utf-8")).hexdigest())
    return keys


def _is_blocked_title(title: str) -> bool:
    norm = " ".join(re.findall(r"[a-z0-9]+", (title or "").lower()))
    return any(norm.startswith(p) for p in BLOCKED_TITLE_PREFIXES)


def _fetch_xml(url, timeout=15):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Accept": "application/atom+xml,application/xml,text/xml,*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read()


def extract_source_name(url):
    u = url.lower()
    if "cnbc" in u:
        return "CNBC"
    if "marketwatch" in u:
        return "MarketWatch"
    if "cointelegraph" in u:
        return "CoinTelegraph"
    if "wsj" in u or "dowjones" in u:
        return "Wall Street Journal"
    if "yahoo" in u:
        return "Yahoo Finance"
    return "Moliyaviy yangiliklar"


def classify_topic(text):
    t = text.lower()
    if any(w in t for w in ["nvidia", "nvda", "ai ", "chip", "apple", "microsoft", "tesla"]):
        return "Aksiya / Texnologiya"
    if any(w in t for w in ["etf", "blackrock", "vanguard", "inflow", "outflow"]):
        return "ETF"
    if any(w in t for w in ["bitcoin", "btc", "crypto", "ethereum", "eth", "mica", "solana"]):
        return "Kripto"
    if any(w in t for w in ["war", "sanction", "oil", "iran", "china", "russia", "geopolit"]):
        return "Geosiyosat"
    if any(w in t for w in ["fed", "rate", "inflation", "powell", "cpi", "gdp"]):
        return "Makroiqtisodiyot"
    return "Bozor"


def explain_news_with_gemini(title, desc, topic):
    fallback = {
        "title_uz": title,
        "summary": desc[:260] if desc else "Tafsilotlar manbada keltirilgan.",
        "ai_note": "Bozor ishtirokchilari ushbu xabarning narxlar, foyda kutilmalari va risklarga ta'sirini baholamoqda.",
    }
    if not genai_client:
        return fallback

    prompt = (
        "Sen moliyaviy muharrirsan. Quyidagi inglizcha xabarni o'zbek tilida (lotin alifbosida) "
        "to'liq va tabiiy tarjima qil hamda investorlar uchun qisqa, amaliy izoh yoz. "
        "Inglizcha so'zlarni qoldirma (faqat rasmiy ticker yoki brend nomlari mumkin).\n"
        f"Kategoriya: {topic}\n"
        f"Sarlavha: {title}\n"
        f"Matn: {desc}\n\n"
        "FAQAT 3 qator qaytar:\n"
        "SARLAVHA: ...\n"
        "MAZMUNI: ...\n"
        "IZOH: ..."
    )
    try:
        resp = genai_client.models.generate_content(
            model=GEMINI_TEXT_MODEL,
            contents=prompt,
        )
        raw = (resp.text or "").strip()
        out = {"title_uz": "", "summary": "", "ai_note": ""}
        for line in raw.splitlines():
            clean_line = line.strip().lstrip("-*• ").strip()
            up = clean_line.upper()
            if up.startswith(("SARLAVHA:", "TITLE:")):
                out["title_uz"] = clean_line.split(":", 1)[1].strip()
            elif up.startswith(("MAZMUH:", "MAZMUNI:", "QISQACHA:")):
                out["summary"] = clean_line.split(":", 1)[1].strip()
            elif up.startswith(("IZOH:", "TAHLIL:", "AI IZOH:")):
                out["ai_note"] = clean_line.split(":", 1)[1].strip()

        if out["title_uz"] and out["summary"]:
            out["ai_note"] = out["ai_note"] or fallback["ai_note"]
            return out
    except Exception as exc:
        logger.error("Gemini matn xatosi (%s): %s", GEMINI_TEXT_MODEL, exc)
    return fallback


def fetch_and_post_single_news():
    if not WORKER_LOCK.acquire(blocking=False):
        return
    try:
        rss_urls = [
            "https://feeds.finance.yahoo.com/rss/2.0/headline?s=^GSPC,^IXIC,BTC-USD&region=US&lang=en-US",
            "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrll0133&id=10000664",
            "https://feeds.content.dowjones.io/public/rss/mw_marketpulse",
            "https://www.marketwatch.com/rss/topstories",
            "https://cointelegraph.com/rss",
        ]

        found_item = None
        for url in rss_urls:
            try:
                xml_data = _fetch_xml(url)
                root = ET.fromstring(xml_data)
                for item in root.findall(".//channel/item"):
                    t_el = item.find("title")
                    d_el = item.find("description")
                    l_el = item.find("link")
                    if t_el is None or not t_el.text:
                        continue
                    title = t_el.text.strip()
                    if _is_blocked_title(title):
                        continue
                    link = (l_el.text or "").strip() if l_el is not None else ""
                    desc = _clean_html(d_el.text) if d_el is not None else ""
                    low = (title + " " + desc).lower()
                    if any(p in low for p in SKIP_PHRASES):
                        continue
                    keys = _news_keys(title, link)
                    if any(_is_seen(k) for k in keys):
                        continue

                    found_item = {
                        "keys": keys,
                        "title": title,
                        "desc": desc[:600],
                        "topic": classify_topic(title + " " + desc),
                        "source": extract_source_name(url),
                    }
                    break
            except Exception as exc:
                logger.error("RSS xatosi (%s): %s", url, exc)
            if found_item:
                break

        if not found_item:
            return

        item = found_item
        _mark_seen(item["keys"])
        analysis = explain_news_with_gemini(item["title"], item["desc"], item["topic"])

        lines = [
            f"<b>EN: {html.escape(item['title'])}</b>\n",
            f"<b>UZ: {html.escape(analysis['title_uz'])}</b>\n",
            f"<b>[{html.escape(item['topic'])}] Qisqacha:</b> {html.escape(analysis['summary'])}",
            f"<b>Izoh:</b> {html.escape(analysis['ai_note'])}",
            f"\n<i>Manba: {html.escape(item['source'])}</i>\n",
            f"<b>{CHANNEL_FOOTER}</b>",
        ]
        formatted_message = "\n".join(lines).strip()[:4090]
        _run_async(_send_channel_text_async(formatted_message))
    finally:
        WORKER_LOCK.release()


def continuous_news_worker():
    while True:
        try:
            if BOT_TOKEN and CHANNEL_ID:
                fetch_and_post_single_news()
        except Exception as exc:
            logger.error("Worker xatosi: %s", exc)
        time.sleep(30)


_init_db()

if __name__ == "__main__":
    logger.info("Bot v6 ishga tushmoqda, PORT=%s, ADMIN_ID=%s", PORT, ADMIN_ID)
    threading.Thread(target=continuous_news_worker, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT)
