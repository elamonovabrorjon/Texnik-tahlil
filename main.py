import csv
import io
import json
import logging
import os
import re
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Final, List, Optional, Tuple

import requests
import schedule
import yfinance as yf
from flask import Flask
from google import genai
from google.genai import types as genai_types
from openpyxl import Workbook
from telebot import TeleBot, types

# Til nomlari
btn_names = {
    'UZ_LAT': [
        "🔍 Chuqur Tahlil", "📈 AI Signal",
        "📊 Grafik Skaner", "📖 Moliyaviy Lug‘at",
        "🛡️ Risk Menejment", "📝 Backtest",
        "🤖 AI Yordam", "📋 Bot Yo‘riqnomasi",
        "🌐 SEC Rasmiy", "🔥 Top Signallar",
        "💼 Investorlar Portfeli", "⚖️ Kongress Savdolari", "⚡ Bozor Xulosasi"
    ],
    'UZ_CYR': [
        "🔍 Чуқур Таҳлил", "📈 AI Сигнал",
        "📊 График Сканер", "📖 Молиявий Луғат",
        "🛡️ Риск Менежмент", "📝 Бэктест",
        "🤖 AI Ёрдам", "📋 Бот Йўриқномаси",
        "🌐 SEC Расмий", "🔥 Топ Сигналлар",
        "💼 Инвесторлар Портфели", "⚖️ Конгресс Савдолари", "⚡ Бозор Хулосаси"
    ],
    'RU': [
        "🔍 Глубокий Анализ", "📈 ИИ Сигналы",
        "📊 График Сканнер", "📖 Финансовый Словарь",
        "🛡️ Риск Менежмент", "📝 Бэктест",
        "🤖 ИИ Помощник", "📋 Инструкция по боту",
        "🌐 Официальный SEC", "🔥 Топ Сигналов",
        "💼 Портфель Инвесторов", "⚖️ Торговля Конгресса", "⚡ Обзор Рынка"
    ]
}

_ACTION_ORDER = [
    'deep', 'ai_signal', 'chart_scan', 'dict', 'risk', 'backtest',
    'ai_help', 'guide', 'sec', 'top', 'portfolio', 'congress', 'market',
]
BUTTON_ACTIONS: Dict[str, str] = {}
for _lang_buttons in btn_names.values():
    for _name, _action in zip(_lang_buttons, _ACTION_ORDER):
        BUTTON_ACTIONS[_name] = _action

LANG_CHOICES = {
    "O‘zbekcha (Lotin)": 'UZ_LAT',
    "Ўзбекча (Кирилл)": 'UZ_CYR',
    "Русский": 'RU',
}

LANG_NOTES = {
    'UZ_LAT': "O‘zbek tilida (Lotin)",
    'UZ_CYR': "Ўзбек тилида (Кирилл)",
    'RU': "На русском языке",
}

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

TOKEN: Final = os.getenv("BOT_TOKEN", "")
GEMINI_API_KEY: Final = os.getenv("GEMINI_API_KEY", "")
CHANNEL_ID = (os.getenv("CHANNEL_ID", "-1003705704983") or "").strip()
try:
    ADMIN_ID: Final[int] = int((os.getenv("ADMIN_ID", "745170275") or "745170275").strip())
except ValueError:
    ADMIN_ID = 745170275
SEC_USER_AGENT: Final = os.getenv("SEC_USER_AGENT", "MarketPulseBot contact@example.com")
CONGRESS_DATA_URL: Final = os.getenv("CONGRESS_DATA_URL", "").strip()

if not TOKEN or not GEMINI_API_KEY:
    raise SystemExit("BOT_TOKEN yoki GEMINI_API_KEY topilmadi! Iltimos, env ozgaruvchilarni sozlang.")

bot = TeleBot(TOKEN)
client = genai.Client(api_key=GEMINI_API_KEY)
MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

STATIC_CACHE: Dict[str, Any] = {}
USER_LANGUAGES: Dict[int, str] = {}
USER_STATES: Dict[int, Optional[str]] = {}
USER_CONGRESS_PAGE: Dict[int, int] = {}
WEEKLY_SIGNALS: Dict[str, List[str]] = {}
VIP_STATUS: Dict[int, bool] = {}

# Keshlar (TTL)
MARKET_CACHE_TTL = 120
TOP_CACHE_TTL = 90
SEC_CACHE_TTL = 900
CONGRESS_CACHE_TTL = 300

_MARKET_CACHE: Dict[str, Tuple[float, str]] = {}
_TOP_CACHE: Dict[str, Tuple[float, str]] = {}
_SEC_CACHE: Dict[str, Tuple[float, str]] = {}
_CONGRESS_CACHE: Tuple[float, List[Dict[str, Any]]] = (0.0, [])
_LAST_CONGRESS_RANKED: List[Dict[str, Any]] = []
_LAST_CONGRESS_SOURCE: str = ""
_STATE_LOCK = threading.Lock()

GLOSSARY_FOOTER = (
    "Izoh: Revenue - jami tushum. Net Income - sof foyda. "
    "Total Assets - jami aktivlar. B - milliard, M - million, K - ming. "
    "13F - yirik fondlar portfeli hisoboti. 10-K - yillik hisobot. "
    "10-Q - choraklik hisobot. 8-K - muhim voqealar. Form 4 - insayder savdosi."
)

# Raqobat tarmog'i (peer mapping)
COMPETITOR_PEERS: Dict[str, List[str]] = {
    "AAPL": ["MSFT", "GOOGL", "SSNLF", "SONY"],
    "MSFT": ["AAPL", "GOOGL", "AMZN", "ORCL"],
    "NVDA": ["AMD", "INTC", "AVGO", "QCOM"],
    "GOOGL": ["META", "MSFT", "AMZN", "SNAP"],
    "META": ["GOOGL", "SNAP", "PINS", "NFLX"],
    "AMZN": ["WMT", "SHOP", "MSFT", "GOOGL"],
    "TSLA": ["RIVN", "LCID", "F", "GM"],
    "AMD": ["NVDA", "INTC", "AVGO", "ARM"],
    "AVGO": ["NVDA", "QCOM", "TXN", "MRVL"],
    "JPM": ["BAC", "GS", "MS", "C"],
    "KO": ["PEP", "MNST", "KDP", "CELH"],
}


def is_admin_chat(chat_id: int) -> bool:
    return chat_id == ADMIN_ID


def clean_text(text: str) -> str:
    if not text:
        return ""
    urls: List[str] = []

    def _stash(match: re.Match) -> str:
        urls.append(match.group(0))
        return f"@@URL{len(urls) - 1}@@"

    text = re.sub(r"https?://\S+", _stash, text)
    text = re.sub(r"[*_`~#<>()\[\]]", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    for i, url in enumerate(urls):
        text = text.replace(f"@@URL{i}@@", url)
    return text.strip()


def append_glossary(text: str) -> str:
    cleaned = clean_text(text)
    if "Izoh: Revenue" in cleaned:
        return cleaned
    return f"{cleaned}\n\n{GLOSSARY_FOOTER}".strip()


def format_compact_number(val: float) -> str:
    sign = "-" if val < 0 else ""
    num = abs(val)
    if num >= 1_000_000_000_000:
        return f"{sign}${num / 1_000_000_000_000:.2f}T"
    if num >= 1_000_000_000:
        return f"{sign}${num / 1_000_000_000:.2f}B"
    if num >= 1_000_000:
        return f"{sign}${num / 1_000_000:.2f}M"
    if num >= 1_000:
        return f"{sign}${num / 1_000:.2f}K"
    return f"{sign}${num:,.0f}"


# SEC EDGAR Klienti
sec_session = requests.Session()
sec_session.headers.update({
    "User-Agent": SEC_USER_AGENT,
    "Accept-Encoding": "gzip, deflate",
})
_SEC_TICKER_MAP: Optional[Dict[str, Dict[str, str]]] = None
_SEC_TICKER_MAP_TS = 0.0


def _sec_get_json(url: str, timeout: Tuple[float, float] = (4.0, 14.0)) -> dict:
    time.sleep(0.12)
    resp = sec_session.get(url, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def get_sec_ticker_map() -> Dict[str, Dict[str, str]]:
    global _SEC_TICKER_MAP, _SEC_TICKER_MAP_TS
    now = time.time()
    if _SEC_TICKER_MAP is not None and (now - _SEC_TICKER_MAP_TS) < 86400:
        return _SEC_TICKER_MAP
    try:
        data = _sec_get_json("https://www.sec.gov/files/company_tickers.json")
        mapping: Dict[str, Dict[str, str]] = {}
        for item in data.values():
            ticker = str(item.get("ticker", "")).upper()
            cik_str = str(item.get("cik_str", "")).zfill(10)
            if ticker:
                mapping[ticker] = {
                    "cik": cik_str,
                    "title": item.get("title", ticker),
                }
        _SEC_TICKER_MAP = mapping
        _SEC_TICKER_MAP_TS = now
        return mapping
    except Exception as e:
        logging.error(f"Ticker map xatosi: {e}")
        return {}


def fetch_sec_data(ticker: str) -> Dict[str, Any]:
    ticker = ticker.upper().strip()
    ticker_map = get_sec_ticker_map()
    info = ticker_map.get(ticker)
    if not info:
        return {"found": False, "ticker": ticker}

    cik = info["cik"]
    company_name = info["title"]
    sub = _sec_get_json(f"https://data.sec.gov/submissions/CIK{cik}.json")

    recent = sub.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    dates = recent.get("filingDate", [])
    accs = recent.get("accessionNumber", [])
    docs = recent.get("primaryDocument", [])

    target_forms = {"10-K", "10-Q", "8-K", "4"}
    filings: List[Tuple[str, str, str]] = []
    for form, fdate, acc, doc in zip(forms, dates, accs, docs):
        if form in target_forms:
            acc_no_dash = acc.replace("-", "")
            cik_int = str(int(cik))
            doc_url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_no_dash}/{doc}"
            form_display = "Form 4" if form == "4" else form
            filings.append((form_display, fdate, doc_url))
            if len(filings) >= 8:
                break

    facts_rows: List[Tuple[str, str, str, str]] = []
    try:
        facts = _sec_get_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
        us_gaap = facts.get("facts", {}).get("us-gaap", {})
        tags = [
            ("Revenues", ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax"]),
            ("Net Income", ["NetIncomeLoss"]),
            ("Total Assets", ["Assets"]),
        ]
        for label, tag_list in tags:
            latest = None
            for tag in tag_list:
                tag_obj = us_gaap.get(tag)
                if not tag_obj:
                    continue
                usd_items = tag_obj.get("units", {}).get("USD", [])
                if not usd_items:
                    continue
                cand = max(usd_items, key=lambda x: x.get("end", ""))
                if latest is None or cand.get("end", "") > latest.get("end", ""):
                    latest = cand
            if latest and isinstance(latest.get("val"), (int, float)):
                facts_rows.append((
                    label,
                    format_compact_number(latest["val"]),
                    str(latest.get("form", "")),
                    str(latest.get("end", "")),
                ))
    except Exception as e:
        logging.warning(f"SEC companyfacts xatosi ({ticker}): {e}")

    return {
        "found": True,
        "ticker": ticker,
        "cik": cik,
        "name": company_name,
        "filings": filings,
        "facts": facts_rows,
    }


def fetch_sec_report(ticker: str) -> str:
    t = ticker.upper().strip()
    now = time.monotonic()
    cached = _SEC_CACHE.get(t)
    if cached and (now - cached[0]) < SEC_CACHE_TTL:
        return cached[1]

    try:
        data = fetch_sec_data(t)
    except Exception as e:
        logging.error(f"SEC submissions xatosi ({t}): {e}")
        return append_glossary(f"{t} boyicha SEC hujjatlarini olishda xatolik yuz berdi.")

    if not data.get("found"):
        return append_glossary(f"{t} boyicha SEC EDGARda kompaniya topilmadi.")

    filings_lines = [f"- {f} - {d} | {u}" for f, d, u in data["filings"]]
    facts_lines = [f"- {lbl}: {val} ({frm}, {end})" for lbl, val, frm, end in data["facts"]]

    sec_meanings = (
        "SEC Hujjatlari Tushuntirishi:\n"
        "- 10-K: Kompaniyaning yillik moliyaviy hisoboti.\n"
        "- 10-Q: Har choraklik moliyaviy hisobot.\n"
        "- 8-K: Muhim va shoshilinch korporativ voqealar.\n"
        "- Form 4: Insayderlar savdosi hisoboti."
    )

    out = [
        f"{data['name']} ({t}) - CIK: {data['cik']}",
        "Songgi SEC hisobotlari:",
        *(filings_lines or ["- Hujjatlar topilmadi"]),
    ]
    if facts_lines:
        out.extend(["XBRL songgi korsatkichlar:", *facts_lines])
    out.append(sec_meanings)
    result = append_glossary("\n".join(out))
    _SEC_CACHE[t] = (now, result)
    return result


def build_sec_excel_bytes(ticker: str) -> Optional[Tuple[str, io.BytesIO]]:
    try:
        data = fetch_sec_data(ticker)
    except Exception:
        return None
    if not data.get("found"):
        return None

    wb = Workbook()
    ws_facts = wb.active
    ws_facts.title = "XBRL Metrics"
    ws_facts.append(["Company", "Ticker", "CIK", "Metric", "Value", "Form", "Period End"])
    for lbl, val, frm, end in data["facts"]:
        ws_facts.append([data["name"], data["ticker"], data["cik"], lbl, val, frm, end])

    ws_filings = wb.create_sheet("SEC Filings")
    ws_filings.append(["Form", "Filing Date", "URL"])
    for frm, fdate, url in data["filings"]:
        ws_filings.append([frm, fdate, url])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return f"{data['ticker'].lower()}_sec_report.xlsx", buf


# Yirik institutsional investorlar (13F)
INVESTOR_PORTFOLIOS: Dict[str, Dict[str, Any]] = {
    "BLACKROCK": {
        "name": "BlackRock, Inc.",
        "cik": "0001364742",
        "holdings": [
            {"issuer": "MICROSOFT CORP", "shares": 1058200000, "value_usd": 435000000000.0, "weight_pct": 6.4},
            {"issuer": "APPLE INC", "shares": 1020000000, "value_usd": 240000000000.0, "weight_pct": 3.5},
            {"issuer": "NVIDIA CORP", "shares": 680000000, "value_usd": 85000000000.0, "weight_pct": 1.2},
        ],
    },
    "VANGUARD": {
        "name": "The Vanguard Group, Inc.",
        "cik": "0000102909",
        "holdings": [
            {"issuer": "MICROSOFT CORP", "shares": 1100000000, "value_usd": 450000000000.0, "weight_pct": 8.0},
            {"issuer": "APPLE INC", "shares": 1500000000, "value_usd": 350000000000.0, "weight_pct": 7.1},
            {"issuer": "AMAZON COM INC", "shares": 980000000, "value_usd": 195000000000.0, "weight_pct": 4.0},
        ],
    },
    "BERKSHIRE": {
        "name": "Berkshire Hathaway Inc.",
        "cik": "0001067983",
        "holdings": [
            {"issuer": "APPLE INC", "shares": 400000000, "value_usd": 93000000000.0, "weight_pct": 42.0},
            {"issuer": "BANK OF AMERICA CORP", "shares": 1033000000, "value_usd": 39000000000.0, "weight_pct": 17.0},
            {"issuer": "AMERICAN EXPRESS CO", "shares": 151600000, "value_usd": 35000000000.0, "weight_pct": 14.0},
        ],
    },
    "OAKMARK": {
        "name": "Harris Associates (Oakmark)",
        "cik": "0000810665",
        "holdings": [
            {"issuer": "ALPHABET INC", "shares": 18500000, "value_usd": 3200000000.0, "weight_pct": 5.1},
            {"issuer": "BANK OF AMERICA CORP", "shares": 52000000, "value_usd": 2100000000.0, "weight_pct": 3.4},
        ],
    },
    "CAPITALGROUP": {
        "name": "Capital Research Global Investors",
        "cik": "0001422848",
        "holdings": [
            {"issuer": "BROADCOM INC", "shares": 24000000, "value_usd": 42000000000.0, "weight_pct": 5.2},
            {"issuer": "MICROSOFT CORP", "shares": 85000000, "value_usd": 35000000000.0, "weight_pct": 4.3},
        ],
    },
    "FIDELITY": {
        "name": "FMR LLC",
        "cik": "0000315066",
        "holdings": [
            {"issuer": "NVIDIA CORP", "shares": 310000000, "value_usd": 41000000000.0, "weight_pct": 4.8},
            {"issuer": "META PLATFORMS INC", "shares": 62000000, "value_usd": 36000000000.0, "weight_pct": 4.2},
        ],
    },
}

INVESTOR_ALIASES: Dict[str, List[str]] = {
    "BLACKROCK": ["BLACKROCK", "BLACK ROCK"],
    "VANGUARD": ["VANGUARD"],
    "BERKSHIRE": ["BERKSHIRE", "BUFFETT"],
    "OAKMARK": ["OAKMARK", "HARRIS ASSOCIATES"],
    "CAPITALGROUP": ["CAPITALGROUP", "CAPITAL GROUP", "CAPITAL RESEARCH"],
    "FIDELITY": ["FIDELITY", "FMR"],
}


def resolve_investor_key(query: str) -> Optional[str]:
    q = query.upper().strip()
    for key, info in INVESTOR_PORTFOLIOS.items():
        aliases = INVESTOR_ALIASES.get(key, [key])
        if any(a in q for a in aliases) or info["name"].upper() in q:
            return key
    return None


def format_investor_holdings_text(fund_key: str) -> str:
    info = INVESTOR_PORTFOLIOS.get(fund_key.upper())
    if not info:
        return ""
    lines = [f"{info['name']} (CIK: {info['cik']}) - 13F portfel (namuna/oxirgi qayd):"]
    for i, h in enumerate(info.get("holdings", []), start=1):
        lines.append(
            f"{i}. {h['issuer']} | {h['shares']:,} dona | "
            f"{format_compact_number(h['value_usd'])} | {h['weight_pct']}%"
        )
    return "\n".join(lines)


def fetch_13f_filings(query: str) -> str:
    q = query.upper().strip()
    matched_key = resolve_investor_key(q)
    matched_name, cik = None, None
    if matched_key:
        matched_name = INVESTOR_PORTFOLIOS[matched_key]["name"]
        cik = INVESTOR_PORTFOLIOS[matched_key]["cik"]

    if not cik:
        ticker_map = get_sec_ticker_map()
        info = ticker_map.get(q)
        if info:
            matched_name, cik = info["title"], info["cik"]

    if not cik:
        return ""

    try:
        sub = _sec_get_json(f"https://data.sec.gov/submissions/CIK{cik}.json")
        recent = sub.get("filings", {}).get("recent", {})
        lines = []
        for form, fdate, acc, doc in zip(
            recent.get("form", []),
            recent.get("filingDate", []),
            recent.get("accessionNumber", []),
            recent.get("primaryDocument", []),
        ):
            if form in {"13F-HR", "13F-HR/A"}:
                acc_no_dash = acc.replace("-", "")
                cik_int = str(int(cik))
                url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_no_dash}/{doc}"
                lines.append(f"- {form} - {fdate}: {url}")
                if len(lines) >= 4:
                    break
        if not lines:
            return f"Fond: {matched_name} (CIK: {cik})\n13F hisobotlari topilmadi."
        return f"Fond: {matched_name} (CIK: {cik})\nOxirgi 13F hisobotlar:\n" + "\n".join(lines)
    except Exception as e:
        logging.error(f"13F olishda xato: {e}")
        return ""


def build_13f_excel_bytes(fund_key: str) -> Optional[Tuple[str, io.BytesIO]]:
    info = INVESTOR_PORTFOLIOS.get(fund_key.upper())
    if not info:
        return None
    cik = info["cik"]
    name = info["name"]
    filing_date = "N/A"
    try:
        sub = _sec_get_json(f"https://data.sec.gov/submissions/CIK{cik}.json")
        recent = sub.get("filings", {}).get("recent", {})
        for form, fdate in zip(recent.get("form", []), recent.get("filingDate", [])):
            if form in {"13F-HR", "13F-HR/A"}:
                filing_date = fdate
                break
    except Exception:
        pass

    wb = Workbook()
    ws = wb.active
    ws.title = "13F Portfolio"
    ws.append(["Entity / Tashkilot", "CIK", "Report Date / Sana", "Issuer / Kompaniya", "Shares / Ulush", "Value USD / Qiymat", "Weight % / Ulush %"])
    for h in info.get("holdings", []):
        ws.append([name, cik.lstrip("0"), filing_date, h["issuer"], h["shares"], h["value_usd"], h["weight_pct"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return f"{fund_key.lower()}_13f.xlsx", buf


# Kongress savdolari (sahifalash + shaxsiy portfel + Excel)
FALLBACK_CONGRESS_TRADES: List[Dict[str, Any]] = [
    {"name": "Nancy Pelosi", "chamber": "House", "ticker": "NVDA", "action": "BUY", "amount_mid": 3000000, "date": "2026-11-18"},
    {"name": "Nancy Pelosi", "chamber": "House", "ticker": "MSFT", "action": "BUY", "amount_mid": 750000, "date": "2026-10-22"},
    {"name": "Tommy Tuberville", "chamber": "Senate", "ticker": "META", "action": "BUY", "amount_mid": 75000, "date": "2026-11-10"},
    {"name": "Tommy Tuberville", "chamber": "Senate", "ticker": "XOM", "action": "SELL", "amount_mid": 32500, "date": "2026-10-05"},
    {"name": "Dan Crenshaw", "chamber": "House", "ticker": "AAPL", "action": "BUY", "amount_mid": 32500, "date": "2026-11-02"},
    {"name": "Ro Khanna", "chamber": "House", "ticker": "GOOGL", "action": "BUY", "amount_mid": 75000, "date": "2026-11-05"},
    {"name": "Josh Gottheimer", "chamber": "House", "ticker": "AMZN", "action": "BUY", "amount_mid": 175000, "date": "2026-10-29"},
    {"name": "Markwayne Mullin", "chamber": "Senate", "ticker": "CVX", "action": "SELL", "amount_mid": 32500, "date": "2026-10-12"},
    {"name": "Michael McCaul", "chamber": "House", "ticker": "AVGO", "action": "BUY", "amount_mid": 175000, "date": "2026-11-12"},
    {"name": "Susan Collins", "chamber": "Senate", "ticker": "JNJ", "action": "BUY", "amount_mid": 32500, "date": "2026-10-18"},
    {"name": "Brian Higgins", "chamber": "House", "ticker": "MSFT", "action": "BUY", "amount_mid": 50000, "date": "2026-09-25"},
    {"name": "Shelley Moore Capito", "chamber": "Senate", "ticker": "PG", "action": "BUY", "amount_mid": 32500, "date": "2026-09-14"},
]


def parse_amount_mid(raw_val: Any) -> float:
    if raw_val is None:
        return 0.0
    if isinstance(raw_val, (int, float)):
        return float(raw_val)
    s = str(raw_val).upper().replace(",", "").strip()
    nums = re.findall(r"(\d+(?:\.\d+)?)\s*([KMB])?", s)
    if not nums:
        return 0.0
    mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}
    parsed = [float(val) * mult.get(unit or "", 1) for val, unit in nums]
    return sum(parsed) / len(parsed)


def normalize_congress_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    normalized = []
    for r in rows:
        name = str(r.get("name") or r.get("politician") or r.get("representative") or "").strip()
        ticker = str(r.get("ticker") or r.get("symbol") or "").strip().upper()
        if not name or not ticker:
            continue
        normalized.append({
            "name": name,
            "chamber": str(r.get("chamber") or "Congress").strip(),
            "ticker": ticker,
            "action": str(r.get("action") or r.get("type") or "TRADE").strip().upper(),
            "amount_mid": parse_amount_mid(r.get("amount_mid") or r.get("amount") or r.get("range")),
            "date": str(r.get("date") or r.get("transaction_date") or "N/A").strip(),
        })
    return normalized


def fetch_congress_trades_cached() -> Tuple[List[Dict[str, Any]], str]:
    global _CONGRESS_CACHE
    now = time.monotonic()
    if _CONGRESS_CACHE[1] and (now - _CONGRESS_CACHE[0]) < CONGRESS_CACHE_TTL:
        return _CONGRESS_CACHE[1], "cache"
    if not CONGRESS_DATA_URL:
        return FALLBACK_CONGRESS_TRADES, "fallback_no_url"
    try:
        resp = requests.get(CONGRESS_DATA_URL, timeout=(4.0, 10.0))
        resp.raise_for_status()
        ctype = (resp.headers.get("Content-Type") or "").lower()
        body = resp.text
        if "json" in ctype or body.lstrip().startswith(("{", "[")):
            payload = json.loads(body)
            raw_list = payload.get("data", payload) if isinstance(payload, dict) else payload
            rows = normalize_congress_rows(raw_list if isinstance(raw_list, list) else [])
        else:
            reader = csv.DictReader(io.StringIO(body))
            rows = normalize_congress_rows(list(reader))
        if not rows:
            return FALLBACK_CONGRESS_TRADES, "fallback_empty"
        _CONGRESS_CACHE = (now, rows)
        return rows, "live"
    except Exception:
        return FALLBACK_CONGRESS_TRADES, "fallback_error"


def rank_congress_traders(trades: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    grouped: Dict[str, Dict[str, Any]] = defaultdict(lambda: {
        "name": "", "chamber": "", "trade_count": 0, "volume_mid": 0.0,
        "buys": 0, "sells": 0, "tickers": set(), "trades": [],
    })
    for t in trades:
        g = grouped[t["name"].lower()]
        g["name"] = t["name"]
        g["chamber"] = t["chamber"]
        g["trade_count"] += 1
        g["volume_mid"] += float(t["amount_mid"])
        if "BUY" in t["action"] or "PURCHASE" in t["action"]:
            g["buys"] += 1
        elif "SELL" in t["action"] or "SALE" in t["action"]:
            g["sells"] += 1
        g["tickers"].add(t["ticker"])
        g["trades"].append(t)
    ranked = sorted(grouped.values(), key=lambda x: (x["volume_mid"], x["trade_count"]), reverse=True)
    for item in ranked:
        item["trades"].sort(key=lambda x: x["date"], reverse=True)
    return ranked


def format_congress_page(ranked: List[Dict[str, Any]], source: str, page: int = 0, page_size: int = 10) -> str:
    total = len(ranked)
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = max(0, min(page, total_pages - 1))
    start = page * page_size
    chunk = ranked[start:start + page_size]

    lines = [f"Kongress Savdolari (Sahifa {page + 1}/{total_pages}, manba: {source}):"]
    for idx, p in enumerate(chunk, start=1):
        lines.append(
            f"{idx}. {p['name']} ({p['chamber']}) - {p['trade_count']} bitim, "
            f"hajm ~{format_compact_number(p['volume_mid'])}, BUY {p['buys']}, SELL {p['sells']}"
        )
    lines.append(
        "\nSiyosatchi portfeliga kirish uchun raqamini (1..10) yoki ismini yozing. "
        "Keyingi 10 talik uchun 'next', oldingi uchun 'prev', Excel uchun 'congress excel'."
    )
    return "\n".join(lines)


def format_congress_portfolio(person: Dict[str, Any], source: str) -> str:
    lines = [
        f"{person['name']} ({person['chamber']}) - Shaxsiy bitimlar portfeli (manba: {source})",
        f"Jami bitim: {person['trade_count']} | Hajm: ~{format_compact_number(person['volume_mid'])} | BUY: {person['buys']} | SELL: {person['sells']}",
        "Bitimlar:",
    ]
    for t in person["trades"][:15]:
        lines.append(f"- {t['date']}: {t['action']} {t['ticker']} ~{format_compact_number(t['amount_mid'])}")
    return "\n".join(lines)


def build_congress_excel_bytes(ranked: List[Dict[str, Any]], source: str) -> io.BytesIO:
    wb = Workbook()
    ws = wb.active
    ws.title = "Congress Top"
    ws.append(["Rank", "Politician", "Chamber", "Trades", "BUYs", "SELLs", "Est Volume USD", "Source"])
    for idx, p in enumerate(ranked, start=1):
        ws.append([idx, p["name"], p["chamber"], p["trade_count"], p["buys"], p["sells"], p["volume_mid"], source])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


GUIDES = {
    'UZ_LAT': {
        'welcome': "Xush kelibsiz! Kerakli bolimni tanlang:",
        'guide': (
            "BOT YORIQNOMASI:\n"
            "1. Chuqur Tahlil - aksiya tickeri + sektor raqobati.\n"
            "2. AI Signal - AI ozi tanlagan numeratsiyalangan signallar.\n"
            "3. Grafik Skaner - grafik skrinshotini yuboring.\n"
            "4. Moliyaviy Lugat - atama yozing.\n"
            "5. Risk Menejment - TICKER BALANS FOIZ.\n"
            "6. Backtest - shart va muddat.\n"
            "7. SEC Rasmiy - 10-K, 10-Q, 8-K, Form 4 + Excel.\n"
            "8. Investorlar Portfeli - 13F portfel va Excel.\n"
            "9. Kongress Savdolari - 10 talik sahifalash va portfelga kirish.\n"
            "10. Bozor Xulosasi - kunlik bozor xulosasi.\n"
            "11. AI Yordam - erkin savol."
        ),
        'deep_prompt': "Chuqur Tahlil: Aksiya tickerini yozing (masalan AAPL, NVDA, TSLA).",
        'sec_prompt': "SEC EDGAR: Ticker yozing (hisobot + Excel chiqadi).",
        'portfolio_prompt': "Investor yoki fond nomini yozing (masalan BlackRock, Vanguard, Berkshire).",
        'congress_prompt': "Kongress savdolari yuklanmoqda...",
        'dict_prompt': "Moliyaviy lugat: Tushuntirish kerak bolgan korsatkich nomini yozing.",
        'risk_prompt': "Risk menejment: TICKER BALANS FOIZ korinishida yozing.",
        'backtest_prompt': "Backtest sorovi: Aksiya + Shart/Indikator + Vaqt oraligi",
        'ai_help': "AI Yordamchi: Portfel, bozor yoki savolingizni yozing."
    },
    'UZ_CYR': {
        'welcome': "Хуш келибсиз! Керакли бўлимни танланг:",
        'guide': "БОТ ЙЎРИҚНОМАСИ: 1-11 bo‘limlar bo‘yicha tahlil, SEC + Excel, 13F, Kongress 10 talik va AI Signal.",
        'deep_prompt': "Чуқур Таҳлил: Акция тикерини ёзинг.",
        'sec_prompt': "SEC EDGAR: Тикер ёзинг.",
        'portfolio_prompt': "Инвестор ёки фонд номини ёзинг.",
        'congress_prompt': "Конгресс савдолари юкланмоқда...",
        'dict_prompt': "Молиявий луғат: Кўрсаткич номини ёзинг.",
        'risk_prompt': "Риск менеджмент: TICKER БАЛАНС ФОИЗ.",
        'backtest_prompt': "Backtest сўрови: Акция + Шарт + Вақт оралиғи.",
        'ai_help': "AI Ёрдамчи: Портфел ёки саволингизни ёзинг."
    },
    'RU': {
        'welcome': "Добро пожаловать! Выберите раздел:",
        'guide': "ИНСТРУКЦИЯ ПО БОТУ: анализ, SEC + Excel, 13F, Конгресс (по 10) и ИИ Сигналы.",
        'deep_prompt': "Глубокий Анализ: Введите тикер акции.",
        'sec_prompt': "SEC EDGAR: Введите тикер.",
        'portfolio_prompt': "Введите название фонда или инвестора.",
        'congress_prompt': "Загрузка сделок Конгресса...",
        'dict_prompt': "Финансовый словарь: Введите название показателя.",
        'risk_prompt': "Риск менеджмент: Введите TICKER БАЛАНС ПРОЦЕНТ.",
        'backtest_prompt': "Запрос Backtest: Акция + Условие + Период.",
        'ai_help': "AI Помощник: Напишите ваш вопрос."
    }
}


def send_safe(chat_id: int, text: str, reply_markup=None, reply_to: Optional[types.Message] = None):
    safe_text = clean_text(text)
    chunks = [safe_text[i:i + 3900] for i in range(0, len(safe_text), 3900)] or [""]
    last_msg = None
    for idx, chunk in enumerate(chunks):
        target_reply = reply_to if idx == 0 else None
        kb = reply_markup if idx == len(chunks) - 1 else None
        try:
            if target_reply:
                last_msg = bot.reply_to(target_reply, chunk, reply_markup=kb, disable_web_page_preview=True)
            else:
                last_msg = bot.send_message(chat_id, chunk, reply_markup=kb, disable_web_page_preview=True)
        except Exception as e:
            logging.error(f"Xabar yuborish xatosi: {e}")
    return last_msg


def ask_gemini(prompt: str, system_instruction: Optional[str] = None) -> str:
    config = genai_types.GenerateContentConfig(system_instruction=system_instruction) if system_instruction else None
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=prompt,
        config=config
    )
    return clean_text(response.text or "Javob qaytarilmadi.")


def get_keyboard(lang: str, mode: str = 'main', is_admin: bool = False, vip_active: bool = False):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    if mode == 'lang':
        markup.row("O‘zbekcha (Lotin)", "Ўзбекча (Кирилл)", "Русский")
        return markup

    if is_admin and vip_active:
        markup.row("🔙 Oddiy rejimga qaytish")
        markup.row("💡 So‘rov yozish qoidasi")
        return markup

    b = btn_names.get(lang, btn_names['UZ_LAT'])
    markup.row(b[0], b[1], b[2])
    markup.row(b[3], b[4], b[5])
    markup.row(b[6], b[7], b[8])
    markup.row(b[9], b[10], b[11])
    markup.row(b[12])

    if is_admin:
        markup.row("👑 VIP Admin rejim")

    return markup


TOP_SIGNAL_TICKERS = ["NVDA", "AAPL", "MSFT", "AMZN", "GOOGL", "META", "TSLA", "AMD", "AVGO", "JPM"]


def get_price_snapshot(ticker: str) -> str:
    try:
        hist = yf.Ticker(ticker).history(period="5d")
        closes = hist['Close'].dropna() if not hist.empty else hist
        if closes.empty:
            return f"{ticker}: malumot topilmadi."
        last_close = float(closes.iloc[-1])
        prev_close = float(closes.iloc[-2]) if len(closes) > 1 else last_close
        change_pct = ((last_close - prev_close) / prev_close * 100) if prev_close else 0.0
        return f"Ticker: {ticker} | Narx: ${last_close:.2f} ({change_pct:+.2f}%)"
    except Exception as e:
        logging.warning(f"yfinance xatosi ({ticker}): {e}")
        return f"{ticker}: narx olinmadi."


def get_price_snapshots_parallel(tickers: List[str]) -> List[str]:
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(get_price_snapshot, tickers))


def build_autonomous_ai_signals(lang: str) -> str:
    note = LANG_NOTES.get(lang, LANG_NOTES['UZ_LAT'])
    snapshots = get_price_snapshots_parallel(TOP_SIGNAL_TICKERS)
    prompt = (
        f"{note}da javob bering.\n"
        "Foydalanuvchi hech qanday P/E yoki Market Cap cheklovi qo‘ymadi. "
        "O‘zingiz mustaqil tahlil qilib, quyidagi jonli narxlar asosida eng kuchli 4-5 ta aksiyani tanlang.\n"
        "Har birini 1., 2., 3. ... qilib raqamlang va quyidagilarni ochiq yozing:\n"
        "- Ticker va joriy dinamika\n"
        "- Nima uchun aynan shu qarorga keldingiz (momentum, trend, sektor)\n"
        "- Asosiy risk\n\n"
        + "\n".join(snapshots)
    )
    return ask_gemini(
        prompt,
        system_instruction="Siz mustaqil bozor tahlilchisisiz. Qaror sababini aniq va raqamlangan holda yozing."
    )


def build_deep_analysis_with_peers(ticker: str, lang: str) -> str:
    t = ticker.upper().strip()
    note = LANG_NOTES.get(lang, LANG_NOTES['UZ_LAT'])
    peers = COMPETITOR_PEERS.get(t, ["SPY", "QQQ"])
    peer_snaps = get_price_snapshots_parallel([t] + peers[:4])
    sec_ctx = ""
    try:
        sec_ctx = "\n\n" + fetch_sec_report(t)
    except Exception:
        pass

    prompt = (
        f"{note}da javob bering.\n"
        "Raqobat tarmogi va narxlar:\n" + "\n".join(peer_snaps) +
        f"{sec_ctx}\n\n"
        "Quyidagilarni qisqa va aniq yozing:\n"
        "1. Fundamental va texnik holat\n"
        "2. Raqobat tarmogi: kimlar bilan raqobatlashadi, o‘z sektorida taxminiy o‘rni va ustunligi\n"
        "3. Kimlar olyapti/sotyapti konteksti va asosiy risk"
    )
    return ask_gemini(prompt)


def run_risk_calc(chat_id: int, lang: str, is_admin: bool, ticker: str, balance: float, risk_percent: float):
    hist = yf.Ticker(ticker).history(period="5d")
    closes = hist['Close'].dropna() if not hist.empty else hist
    if closes.empty:
        send_safe(chat_id, f"{ticker} uchun narx topilmadi.", get_keyboard(lang, is_admin=is_admin))
        return
    close_price = float(closes.iloc[-1])
    risk_usd = balance * (risk_percent / 100.0)
    sl_price = close_price * 0.95
    tp1_price = close_price * 1.05
    shares_amount = int(risk_usd / (close_price * 0.05)) if close_price > 0 else 0
    response_text = (
        f"{ticker} - Risk Menejmenti\n"
        f"Balans: ${balance:.2f} | Xavf: {risk_percent}% (${risk_usd:.2f})\n"
        f"Kirish: ${close_price:.2f}\n"
        f"SL -5%: ${sl_price:.2f}\n"
        f"TP +5%: ${tp1_price:.2f}\n"
        f"Hajm: {shares_amount} dona"
    )
    send_safe(chat_id, response_text, get_keyboard(lang, is_admin=is_admin))


def do_top_signals(message: types.Message, chat_id: int, lang: str, is_admin: bool):
    now = time.monotonic()
    cached = _TOP_CACHE.get(lang)
    if cached and (now - cached[0]) < TOP_CACHE_TTL:
        send_safe(chat_id, cached[1], get_keyboard(lang, is_admin=is_admin), reply_to=message)
        return

    wait_msg = bot.reply_to(message, "Top signallar parallel tahlil qilinmoqda...", reply_markup=get_keyboard(lang, is_admin=is_admin))
    snapshots = get_price_snapshots_parallel(TOP_SIGNAL_TICKERS)
    current_day = time.strftime("%Y-%m-%d")
    with _STATE_LOCK:
        saved_signals = list(WEEKLY_SIGNALS.get(current_day, [])[-3:])

    note = LANG_NOTES.get(lang, LANG_NOTES['UZ_LAT'])
    prompt = (
        f"{note}da javob bering.\n"
        "Quyidagi jonli narx malumotlari asosida eng etiborli 3-5 ta aksiyani 1., 2., 3. qilib ajrating:\n"
        + "\n".join(snapshots)
    )
    if saved_signals:
        prompt += "\n\nBugungi grafik tahlillardan parchalar:\n" + "\n---\n".join(saved_signals)

    try:
        report = ask_gemini(prompt)
        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        final_text = f"Top Signallar {current_day}\n\n{report}"
        _TOP_CACHE[lang] = (now, final_text)
        send_safe(chat_id, final_text, get_keyboard(lang, is_admin=is_admin), reply_to=message)
    except Exception as e:
        logging.error(f"Top signallar xatosi: {e}")
        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        send_safe(chat_id, "Top signallarni shakllantirishda xatolik yuz berdi.", get_keyboard(lang, is_admin=is_admin), reply_to=message)


def do_congress(message: types.Message, chat_id: int, lang: str, is_admin: bool, page: int = 0):
    global _LAST_CONGRESS_RANKED, _LAST_CONGRESS_SOURCE
    with _STATE_LOCK:
        USER_STATES[chat_id] = 'CONGRESS_LOOKUP'
        USER_CONGRESS_PAGE[chat_id] = page

    trades, source = fetch_congress_trades_cached()
    ranked = rank_congress_traders(trades)
    with _STATE_LOCK:
        _LAST_CONGRESS_RANKED = ranked
        _LAST_CONGRESS_SOURCE = source

    send_safe(chat_id, format_congress_page(ranked, source, page=page, page_size=10), get_keyboard(lang, is_admin=is_admin), reply_to=message)


def do_market_review(message: types.Message, chat_id: int, lang: str, is_admin: bool):
    now = time.monotonic()
    cached = _MARKET_CACHE.get(lang)
    if cached and (now - cached[0]) < MARKET_CACHE_TTL:
        send_safe(chat_id, cached[1], get_keyboard(lang, is_admin=is_admin), reply_to=message)
        return

    wait_msg = bot.reply_to(message, "Bozor xulosasi shakllantirilmoqda...", reply_markup=get_keyboard(lang, is_admin=is_admin))
    indices = [("S&P 500", "^GSPC"), ("Nasdaq", "^IXIC"), ("Dow Jones", "^DJI"), ("VIX", "^VIX")]
    snaps = get_price_snapshots_parallel([t for _, t in indices])
    market_str = "\n".join(f"- {name}: {snap}" for (name, _), snap in zip(indices, snaps))

    note = LANG_NOTES.get(lang, LANG_NOTES['UZ_LAT'])
    prompt = f"{note}da javob bering.\nQuyidagi indekslar asosida qisqa bozor xulosasi yozing:\n{market_str}"
    try:
        report = ask_gemini(prompt)
        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        final_report = f"Bozor Xulosasi\n\n{report}"
        _MARKET_CACHE[lang] = (now, final_report)
        send_safe(chat_id, final_report, get_keyboard(lang, is_admin=is_admin), reply_to=message)
    except Exception as e:
        logging.error(f"Market review xatosi: {e}")
        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        send_safe(chat_id, "Bozor xulosasini olishda xatolik yuz berdi.", get_keyboard(lang, is_admin=is_admin), reply_to=message)


# Flask Server
app = Flask(__name__)


@app.route("/")
def health_check():
    return "Bot is running perfectly!", 200


def run_flask():
    port = int(os.getenv("PORT", 10000))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


def check_reset_weekly_archive():
    current_weekday = time.strftime("%A")
    current_week = time.strftime("%Y-%W")
    with _STATE_LOCK:
        if current_weekday == "Monday" and STATIC_CACHE.get("last_reset") != current_week:
            WEEKLY_SIGNALS.clear()
            STATIC_CACHE["last_reset"] = current_week
            logging.info("Haftalik signal arxivi tozalandi.")


# ---------- Bot handlerlari ----------

@bot.message_handler(commands=['start'])
def start(message: types.Message):
    chat_id = message.chat.id
    with _STATE_LOCK:
        USER_STATES[chat_id] = None
        VIP_STATUS[chat_id] = False
        USER_CONGRESS_PAGE[chat_id] = 0
    bot.send_message(chat_id, "Tilni tanlang / Тилни танланг / Выберите язык:", reply_markup=get_keyboard('', 'lang'))


@bot.message_handler(func=lambda m: m.text in LANG_CHOICES)
def set_lang(message: types.Message):
    chat_id = message.chat.id
    lang = LANG_CHOICES.get(message.text, 'UZ_LAT')
    with _STATE_LOCK:
        USER_LANGUAGES[chat_id] = lang
        USER_STATES[chat_id] = None
        VIP_STATUS[chat_id] = False
    is_admin = is_admin_chat(chat_id)
    bot.send_message(chat_id, GUIDES[lang]['welcome'], reply_markup=get_keyboard(lang, is_admin=is_admin))


@bot.message_handler(content_types=['photo'])
def handle_photo(message: types.Message):
    chat_id = message.chat.id
    lang = USER_LANGUAGES.get(chat_id, 'UZ_LAT')
    is_admin = is_admin_chat(chat_id)
    is_vip = is_admin and VIP_STATUS.get(chat_id, False)

    wait_msg = bot.send_message(chat_id, "Grafik tahlil qilinmoqda...")
    prompt = (
        "VIP USTOZ REJIMI: Ushbu grafikni chuqur va aniq tahlil qiling."
        if is_vip
        else "Siz professional bozor tahlilchisiz. Ushbu grafikni tahlil qiling."
    )
    prefix = "VIP Ustoz Tahlili:\n\n" if is_vip else "Grafik tahlili:\n\n"

    try:
        file_id = message.photo[-1].file_id
        file_info = bot.get_file(file_id)
        downloaded_file = bot.download_file(file_info.file_path)
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=[genai_types.Part.from_bytes(data=downloaded_file, mime_type='image/jpeg'), prompt]
        )
        analysis_result = clean_text(response.text or "Tahlil matni qaytarilmadi.")
        current_day = time.strftime("%Y-%m-%d")
        with _STATE_LOCK:
            WEEKLY_SIGNALS.setdefault(current_day, []).append(analysis_result[:600])
            USER_STATES[chat_id] = None
        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        send_safe(chat_id, prefix + analysis_result, get_keyboard(lang, is_admin=is_admin, vip_active=is_vip), reply_to=message)
    except Exception as e:
        logging.error(f"Rasm tahlili xatosi: {e}")
        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        send_safe(chat_id, "Rasmni tahlil qilishda xatolik yuz berdi.", get_keyboard(lang, is_admin=is_admin, vip_active=is_vip))


@bot.message_handler(content_types=['text'])
def router(message: types.Message):
    chat_id = message.chat.id
    lang = USER_LANGUAGES.get(chat_id, 'UZ_LAT')
    text = (message.text or "").strip()
    upper = text.upper()
    is_admin = is_admin_chat(chat_id)
    is_vip = is_admin and VIP_STATUS.get(chat_id, False)
    note = LANG_NOTES.get(lang, LANG_NOTES['UZ_LAT'])

    check_reset_weekly_archive()
    if not text:
        return

    # VIP tugmalar (faqat ADMIN_ID)
    if text == "👑 VIP Admin rejim":
        if is_admin:
            with _STATE_LOCK:
                VIP_STATUS[chat_id] = True
                USER_STATES[chat_id] = None
            send_safe(chat_id, "VIP Ustoz rejimi yoqildi. Savol bering yoki grafik rasmini yuboring.", get_keyboard(lang, is_admin=True, vip_active=True))
        else:
            send_safe(chat_id, "Bu bo‘lim faqat administrator uchun.", get_keyboard(lang, is_admin=False, vip_active=False))
        return

    if text == "🔙 Oddiy rejimga qaytish" and is_admin:
        with _STATE_LOCK:
            VIP_STATUS[chat_id] = False
            USER_STATES[chat_id] = None
        send_safe(chat_id, "Oddiy rejimga qaytildi.", get_keyboard(lang, is_admin=True, vip_active=False))
        return

    if text == "💡 So‘rov yozish qoidasi" and is_admin:
        send_safe(chat_id, "Aniq sorov formulasi: Aksiya/Ticker + Shart yoki korsatkich + Vaqt oraligi", get_keyboard(lang, is_admin=True, vip_active=is_vip))
        return

    if is_vip:
        wait_msg = bot.send_message(chat_id, "VIP Ustoz javob tayyorlamoqda...")
        try:
            ans = ask_gemini(f"{note}da javob bering.\n{text}", system_instruction="Siz shaxsiy VIP ustozisiz.")
            try:
                bot.delete_message(chat_id, wait_msg.message_id)
            except Exception:
                pass
            send_safe(chat_id, ans, get_keyboard(lang, is_admin=True, vip_active=True), reply_to=message)
        except Exception as e:
            logging.error(f"VIP suhbat xatosi: {e}")
            try:
                bot.delete_message(chat_id, wait_msg.message_id)
            except Exception:
                pass
            send_safe(chat_id, "VIP rejimda javob olishda xatolik yuz berdi.", get_keyboard(lang, is_admin=True, vip_active=True))
        return

    # Asosiy menyu tugmalari
    action = BUTTON_ACTIONS.get(text)
    if action:
        with _STATE_LOCK:
            if action in ('ai_signal', 'guide', 'top', 'market'):
                USER_STATES[chat_id] = None
            elif action == 'deep':
                USER_STATES[chat_id] = 'DEEP_ANALYSIS'
            elif action == 'chart_scan':
                USER_STATES[chat_id] = 'CHART_SCAN'
            elif action == 'dict':
                USER_STATES[chat_id] = 'DICT'
            elif action == 'risk':
                USER_STATES[chat_id] = 'RISK'
            elif action == 'backtest':
                USER_STATES[chat_id] = 'BACKTEST'
            elif action == 'ai_help':
                USER_STATES[chat_id] = 'AI_HELP'
            elif action == 'sec':
                USER_STATES[chat_id] = 'SEC_LOOKUP'
            elif action == 'portfolio':
                USER_STATES[chat_id] = 'PORTFOLIO_LOOKUP'

        if action == 'ai_signal':
            wait_msg = bot.reply_to(message, "AI mustaqil signallarni tayyorlamoqda...")
            try:
                sig = build_autonomous_ai_signals(lang)
                current_day = time.strftime("%Y-%m-%d")
                with _STATE_LOCK:
                    WEEKLY_SIGNALS.setdefault(current_day, []).append(sig[:600])
                try:
                    bot.delete_message(chat_id, wait_msg.message_id)
                except Exception:
                    pass
                send_safe(chat_id, f"AI Signallar ({current_day})\n\n{sig}", get_keyboard(lang, is_admin=is_admin), reply_to=message)
            except Exception as e:
                logging.error(f"AI signal xatosi: {e}")
                send_safe(chat_id, "AI signal yaratishda xatolik yuz berdi.", get_keyboard(lang, is_admin=is_admin))
        elif action == 'guide':
            send_safe(chat_id, GUIDES[lang]['guide'], get_keyboard(lang, is_admin=is_admin))
        elif action == 'top':
            do_top_signals(message, chat_id, lang, is_admin)
        elif action == 'congress':
            do_congress(message, chat_id, lang, is_admin, page=0)
        elif action == 'market':
            do_market_review(message, chat_id, lang, is_admin)
        else:
            prompt_map = {
                'deep': 'deep_prompt',
                'chart_scan': 'Iltimos, tahlil qilinadigan aksiya grafigi rasmini yuboring.',
                'dict': 'dict_prompt',
                'risk': 'risk_prompt',
                'backtest': 'backtest_prompt',
                'ai_help': 'ai_help',
                'sec': 'sec_prompt',
                'portfolio': 'portfolio_prompt',
            }
            val = prompt_map[action]
            msg_text = GUIDES[lang][val] if val in GUIDES[lang] else val
            send_safe(chat_id, msg_text, get_keyboard(lang, is_admin=is_admin), reply_to=message)
        return

    state = USER_STATES.get(chat_id)

    # Kongress Excel
    if ("CONGRESS EXCEL" in upper or "KONGRESS EXCEL" in upper) and state in (None, 'CONGRESS_LOOKUP'):
        trades, source = fetch_congress_trades_cached()
        ranked = _LAST_CONGRESS_RANKED or rank_congress_traders(trades)
        buf = build_congress_excel_bytes(ranked, source)
        bot.send_document(chat_id, buf, visible_file_name="congress_top.xlsx", caption=clean_text(f"Kongress Excel ({source})"))
        with _STATE_LOCK:
            USER_STATES[chat_id] = None
        return

    # 13F Excel
    if ("EXCEL" in upper or "13F" in upper) and state is None:
        fund_key = resolve_investor_key(upper) or "BLACKROCK"
        excel_res = build_13f_excel_bytes(fund_key)
        if excel_res:
            fname, buf = excel_res
            bot.send_document(chat_id, buf, visible_file_name=fname, caption=clean_text(f"{fund_key} 13F Excel"))
        return

    # Risk hisoblash
    risk_match = re.match(r"^([A-Za-z][A-Za-z.\-]{0,9})\s+(\d+(?:[.,]\d+)?)\s+(\d+(?:[.,]\d+)?)$", text)
    if risk_match and state in (None, 'RISK'):
        ticker = risk_match.group(1).upper()
        balance = float(risk_match.group(2).replace(',', '.'))
        risk_percent = float(risk_match.group(3).replace(',', '.'))
        if balance <= 0 or not (0 < risk_percent <= 100):
            send_safe(chat_id, "Balans 0 dan katta, foiz 0 dan 100 gacha bolishi kerak.", get_keyboard(lang, is_admin=is_admin))
            return
        run_risk_calc(chat_id, lang, is_admin, ticker, balance, risk_percent)
        with _STATE_LOCK:
            USER_STATES[chat_id] = None
        return

    if state == 'RISK':
        send_safe(chat_id, "Format: TICKER BALANS FOIZ (masalan: AAPL 10000 2).", get_keyboard(lang, is_admin=is_admin))
        return

    if state == 'CHART_SCAN':
        send_safe(chat_id, "Iltimos, grafik rasmini yuboring (matn emas).", get_keyboard(lang, is_admin=is_admin))
        return

    wait_msg = bot.send_message(chat_id, "Tahlil qilinmoqda...")

    try:
        if state == 'SEC_LOOKUP':
            ticker = re.split(r"\s+", upper)[0][:10]
            ans = fetch_sec_report(ticker)
            excel_res = build_sec_excel_bytes(ticker)
            if excel_res:
                fname, buf = excel_res
                bot.send_document(chat_id, buf, visible_file_name=fname, caption=clean_text(f"{ticker} SEC Excel"))
            with _STATE_LOCK:
                USER_STATES[chat_id] = None

        elif state == 'PORTFOLIO_LOOKUP':
            fund_key = resolve_investor_key(upper)
            holdings_txt = ""
            if fund_key:
                holdings_txt = format_investor_holdings_text(fund_key)
                excel_res = build_13f_excel_bytes(fund_key)
                if excel_res:
                    fname, buf = excel_res
                    bot.send_document(chat_id, buf, visible_file_name=fname, caption=clean_text(f"{fund_key} 13F Excel"))
            sec_13f = fetch_13f_filings(text)
            prompt = (
                f"{note}da javob bering.\nInvestor/fond: {text}\n"
                f"{holdings_txt}\n{sec_13f}\nStrategiya, asosiy pozitsiyalar va risklarni qisqa yozing."
            )
            ans = ask_gemini(prompt)
            with _STATE_LOCK:
                USER_STATES[chat_id] = None

        elif state == 'CONGRESS_LOOKUP':
            trades, source = fetch_congress_trades_cached()
            ranked = rank_congress_traders(trades)
            page = USER_CONGRESS_PAGE.get(chat_id, 0)
            cmd = upper.replace(" ", "")
            if cmd in ("NEXT", "KEYINGI"):
                page += 1
                with _STATE_LOCK:
                    USER_CONGRESS_PAGE[chat_id] = page
                ans = format_congress_page(ranked, source, page=page, page_size=10)
            elif cmd in ("PREV", "OLDINGI"):
                page = max(0, page - 1)
                with _STATE_LOCK:
                    USER_CONGRESS_PAGE[chat_id] = page
                ans = format_congress_page(ranked, source, page=page, page_size=10)
            elif cmd.isdigit():
                idx = int(cmd) - 1
                page_items = ranked[page * 10:(page + 1) * 10]
                if 0 <= idx < len(page_items):
                    ans = format_congress_portfolio(page_items[idx], source)
                else:
                    ans = format_congress_page(ranked, source, page=page, page_size=10)
            else:
                matched = [p for p in ranked if upper in p["name"].upper()]
                if matched:
                    ans = format_congress_portfolio(matched[0], source)
                else:
                    ans = format_congress_page(ranked, source, page=page, page_size=10)

        elif state == 'DICT':
            ans = ask_gemini(f"{note}da javob bering.\nMoliyaviy atamani oddiy tushuntiring, formula va misol keltiring: {text}")
            with _STATE_LOCK:
                USER_STATES[chat_id] = None

        elif state == 'BACKTEST':
            ans = ask_gemini(f"{note}da javob bering.\nQuyidagi backtest sorovini tahlil qiling: {text}")
            with _STATE_LOCK:
                USER_STATES[chat_id] = None

        elif state == 'DEEP_ANALYSIS' or (state is None and len(text) <= 8 and text.isalpha()):
            ticker = re.split(r"\s+", upper)[0][:10]
            ans = build_deep_analysis_with_peers(ticker, lang)
            with _STATE_LOCK:
                USER_STATES[chat_id] = None

        else:
            ans = ask_gemini(f"{note}da javob bering.\n{text}")
            with _STATE_LOCK:
                USER_STATES[chat_id] = None

        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        send_safe(chat_id, ans, get_keyboard(lang, is_admin=is_admin), reply_to=message)
    except Exception as e:
        logging.error(f"Router xatosi: {e}")
        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        send_safe(chat_id, "Sorovni bajarishda xatolik yuz berdi.", get_keyboard(lang, is_admin=is_admin))


@bot.message_handler(content_types=['audio', 'document', 'sticker', 'video', 'video_note', 'voice', 'location', 'contact', 'poll', 'dice'])
def unsupported_content(message: types.Message):
    chat_id = message.chat.id
    lang = USER_LANGUAGES.get(chat_id, 'UZ_LAT')
    is_admin = is_admin_chat(chat_id)
    send_safe(
        chat_id,
        "Men hozircha faqat matn va grafik rasmni qabul qilaman.",
        get_keyboard(lang, is_admin=is_admin, vip_active=(is_admin and VIP_STATUS.get(chat_id, False)))
    )


def send_morning_digest():
    prompt = "Bugungi kun uchun makroiqtisodiy holat, bozor kayfiyati va risk ogohlantirishini qisqa yozing."
    try:
        digest_text = clean_text(f"Ertalabki Bozor Dayjesti\n\n{ask_gemini(prompt)}")
        if CHANNEL_ID and CHANNEL_ID != "@your_channel":
            target_channel: Any = int(CHANNEL_ID) if re.fullmatch(r"-?\d+", CHANNEL_ID) else CHANNEL_ID
            for i in range(0, len(digest_text), 3900):
                bot.send_message(target_channel, digest_text[i:i + 3900], disable_web_page_preview=True)
            logging.info(f"Dayjest kanalga yuborildi: {target_channel}")
    except Exception as e:
        logging.error(f"Dayjest xatosi: {e}")


def run_scheduler():
    schedule.every().day.at("09:00").do(send_morning_digest)
    while True:
        schedule.run_pending()
        time.sleep(60)


if __name__ == '__main__':
    threading.Thread(target=run_flask, daemon=True).start()
    threading.Thread(target=run_scheduler, daemon=True).start()
    while True:
        try:
            bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=20)
        except Exception as e:
            logging.error(f"Polling xatosi: {e}")
            time.sleep(5)
