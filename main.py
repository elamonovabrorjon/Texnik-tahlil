import os
import time
import threading
import logging
import requests
from flask import Flask
from typing import Final
import schedule
import yfinance as yf
from telebot import TeleBot, types
from google import genai
from google.genai import types as genai_types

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

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

TOKEN: Final = os.getenv("BOT_TOKEN", "")
GEMINI_API_KEY: Final = os.getenv("GEMINI_API_KEY", "")
CHANNEL_ID = os.getenv("CHANNEL_ID", "-1003705704983")
ADMIN_ID = int(os.getenv("ADMIN_ID", "745170275"))
SEC_USER_AGENT: Final = os.getenv("SEC_USER_AGENT", "MarketPulseBot contact@example.com")

if not TOKEN or not GEMINI_API_KEY:
    logging.error("BOT_TOKEN yoki GEMINI_API_KEY topilmadi!")

bot = TeleBot(TOKEN)
client = genai.Client(api_key=GEMINI_API_KEY)

MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")

STATIC_CACHE = {}
USER_LANGUAGES = {}   # chat_id -> 'UZ_LAT' | 'UZ_CYR' | 'RU'
USER_STATES = {}      # chat_id -> 'DEEP_ANALYSIS' | 'CHART_SCAN' | 'DICT' | 'RISK' | 'BACKTEST' | 'AI_HELP' | 'SEC_LOOKUP' | 'PORTFOLIO_LOOKUP' | 'CONGRESS_LOOKUP' | None
WEEKLY_SIGNALS = {}   # 'YYYY-MM-DD' -> list[str]
VIP_STATUS = {}       # chat_id -> bool

# Raqamlarni ixcham formatlash funksiyasi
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
_SEC_TICKER_MAP = None
_SEC_TICKER_MAP_TS = 0.0

def _sec_get_json(url: str, timeout: int = 20) -> dict:
    time.sleep(0.15)
    resp = sec_session.get(url, timeout=timeout)
    resp.raise_for_status()
    return resp.json()

def get_sec_ticker_map() -> dict:
    global _SEC_TICKER_MAP, _SEC_TICKER_MAP_TS
    now = time.time()
    if _SEC_TICKER_MAP is not None and (now - _SEC_TICKER_MAP_TS) < 86400:
        return _SEC_TICKER_MAP
    try:
        data = _sec_get_json("https://www.sec.gov/files/company_tickers.json")
        mapping = {}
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

def fetch_sec_report(ticker: str) -> str:
    ticker = ticker.upper().strip()
    ticker_map = get_sec_ticker_map()
    info = ticker_map.get(ticker)
    if not info:
        return f" `{ticker}` bo‘yicha SEC EDGAR'da kompaniya topilmadi."

    cik = info["cik"]
    company_name = info["title"]
    sub_url = f"https://data.sec.gov/submissions/CIK{cik}.json"
    sub = _sec_get_json(sub_url)

    recent = sub.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    dates = recent.get("filingDate", [])
    accs = recent.get("accessionNumber", [])
    docs = recent.get("primaryDocument", [])

    target_forms = {"10-K", "10-Q", "8-K", "4"}
    filings_lines = []
    for form, fdate, acc, doc in zip(forms, dates, accs, docs):
        if form in target_forms:
            acc_no_dash = acc.replace("-", "")
            cik_int = str(int(cik))
            doc_url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_no_dash}/{doc}"
            form_display = "Form 4" if form == "4" else form
            filings_lines.append(f"• *{form_display}* — {fdate} | [Hujjat]({doc_url})")
            if len(filings_lines) >= 8:
                break

    facts_lines = []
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
                facts_lines.append(
                    f"• {label}: {format_compact_number(latest['val'])} ({latest.get('form', '')}, {latest.get('end', '')})"
                )
    except Exception as e:
        logging.warning(f"SEC companyfacts xatosi ({ticker}): {e}")

    # SEC Hujjatlari haqida ma'lumot qismi
    sec_meanings = (
        "\n\n📚 *SEC Hujjatlari Tushuntirishi:*\n"
        "• *10-K:* Kompaniyaning yillik moliyaviy hisoboti. To‘liq audit qilingan moliyaviy ahvol va xatarlar.\n"
        "• *10-Q:* Har choraklik moliyaviy hisobot. Yillik hisobotga nisbatan qisqaroq va tezkor.\n"
        "• *8-K:* Muhim va shoshilinch korporativ voqealar (rahbariyat almashinuvi, bankrotlik, yirik bitimlar).\n"
        "• *Form 4:* Insayderlar (direktorlar, yirik aksiyadorlar) tomonidan kompaniya aksiyalarini sotib olish yoki sotish to‘g‘risidagi hisobot."
    )

    out = [
        f"🏛 *{company_name}* (`{ticker}`) — CIK: `{cik}`",
        "",
        "📄 *So‘nggi SEC hisobotlari:*",
        *(filings_lines or ["• Hujjatlar topilmadi"]),
    ]
    if facts_lines:
        out.extend(["", "📊 *XBRL so‘nggi ko‘rsatkichlar:*", *facts_lines])
    
    out.append(sec_meanings)
    return "\n".join(out)

INVESTOR_CIKS = {
    "BLACKROCK": ("BlackRock, Inc.", "0001364742"),
    "VANGUARD": ("The Vanguard Group, Inc.", "0000102909"),
    "BERKSHIRE": ("Berkshire Hathaway Inc.", "0001067983"),
    "OAKMARK": ("Harris Associates (Oakmark)", "0000810665"),
}

def fetch_13f_filings(query: str) -> str:
    q = query.upper().strip()
    matched_name, cik = None, None
    for key, (name, c) in INVESTOR_CIKS.items():
        if key in q or name.upper() in q:
            matched_name, cik = name, c
            break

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
                lines.append(f"• {form} — {fdate}: [Hujjat]({url})")
                if len(lines) >= 4:
                    break

        if not lines:
            return f"Fond: {matched_name} (CIK: {cik})\n13F hisobotlari topilmadi."
        return f"Fond: {matched_name} (CIK: {cik})\nOxirgi 13F hisobotlar:\n" + "\n".join(lines)
    except Exception as e:
        logging.error(f"13F olishda xato: {e}")
        return ""

GUIDES = {
    'UZ_LAT': {
        'welcome': "Xush kelibsiz! Kerakli bo‘limni tanlang:",
        'guide': (
            "BOT YO‘RIQNOMASI:\n"
            "1. Chuqur Tahlil - aksiya nomini yozing.\n"
            "2. AI Signal - bugungi grafik tahlillar arxivi.\n"
            "3. Grafik Skaner - grafik skrinshotini yuboring.\n"
            "4. Moliyaviy Lug‘at - atama yozing.\n"
            "5. Risk Menejment - 'TICKER BALANS FOIZ' ko‘rinishida yozing.\n"
            "6. Backtest - shart va muddat yozing.\n"
            "7. SEC Rasmiy - ticker yozing (10-K, 10-Q, 8-K, Form 4).\n"
            "8. Investorlar Portfeli - fund nomini yozing (13F).\n"
            "9. Kongress Savdolari - AQSH Kongressi a'zolarining aksiya operatsiyalari.\n"
            "10. Bozor Xulosasi - kunlik bozor tizimi.\n"
            "11. AI Yordam - erkin savol bering."
        ),
        'deep_prompt': "🔎 Chuqur Tahlil: Tahlil qilmoqchi bo‘lgan aksiya tickerini yozing.",
        'sec_prompt': "🌐 SEC EDGAR: Ticker yozing (masalan: AAPL, NVDA) — hisobotlar va XBRL ma'lumotlarini tushuntirish bilan olaman.",
        'portfolio_prompt': "💼 Investor/fond nomini yozing (masalan: BlackRock, Berkshire): 13F hisobot havolalari va tahlilini chiqaraman.",
        'congress_prompt': "⚖️ AQSH Kongressi savdolari tahlil qilinmoqda... Oxirgi 1 oydagi siyosatchilarning faolligi tekshirilmoqda.",
        'dict_prompt': "📖 Moliyaviy lug‘at: Tushuntirish kerak bo‘lgan ko‘rsatkich nomini yozing.",
        'risk_prompt': "🛡️ Risk menejment: 'TICKER BALANS FOIZ' ko‘rinishida yozing.",
        'backtest_prompt': "🧪 Backtest so‘rovi: [Aksiya] + [Shart/Indikator] + [Vaqt oralig‘i]",
        'ai_help': "🤖 AI Yordamchi: Portfel, bozor yoki savolingizni yozing."
    },
    'UZ_CYR': {
        'welcome': "Хуш келибсиз! Керакли бўлимни танланг:",
        'guide': (
            "БОТ ЙЎРИҚНОМАСИ:\n"
            "1. Чуқур Таҳлил - акция тикерини ёзинг.\n"
            "2. AI Signal - бугунги график таҳлиллар архиви.\n"
            "3. График Сканер - график расмини юборинг.\n"
            "4. Молиявий Луғат - атама ёзинг.\n"
            "5. Риск Менежмент - 'TICKER БАЛАНС ФОИЗ' кўринишида ёзинг.\n"
            "6. Backtest - шарт ва муддат ёзинг.\n"
            "7. SEC Расмий - тикер ёзинг.\n"
            "8. Инвесторлар Портфели - фонд номини ёзинг.\n"
            "9. Конгресс Савдолари - Конгресс аъзоларининг савдолари.\n"
            "10. Бозор Хулосаси - кунлик бозор таҳлили.\n"
            "11. AI Ёрдам - эркин савол беринг."
        ),
        'deep_prompt': "🔎 Чуқур Таҳлил: Акция тикерини ёзинг.",
        'sec_prompt': "🌐 SEC EDGAR: Тикер ёзинг.",
        'portfolio_prompt': "💼 Инвестор ёки фонд номини ёзинг.",
        'congress_prompt': "⚖️ Конгресс савдолари tahlil qilinmoqda.",
        'dict_prompt': "📖 Молиявий луғат: Кўрсаткич номини ёзинг.",
        'risk_prompt': "🛡️ Риск менеджмент: 'TICKER БАЛАНС ФОИЗ' кўринишида ёзинг.",
        'backtest_prompt': "🧪 Backtest сўрови: [Акция] + [Шарт/Индикатор] + [Вақт оралиғи].",
        'ai_help': "🤖 AI Ёрдамчи: Портфел ёки саволингизни ёзинг."
    },
    'RU': {
        'welcome': "Добро пожаловать! Выберите раздел:",
        'guide': (
            "ИНСТРУКЦИЯ ПО БОТУ:\n"
            "1. Глубокий Анализ - введите тикер акции.\n"
            "2. AI Signal - архив сегодняшних анализов графиков.\n"
            "3. График Сканнер - отправьте скриншот графика.\n"
            "4. Финансовый Словарь - введите термин.\n"
            "5. Риск Менежмент - 'TICKER БАЛАНС ПРОЦЕНТ'.\n"
            "6. Backtest - условие и период.\n"
            "7. Официальный SEC - введите тикер.\n"
            "8. Портфель Инвесторов - введите название фонда.\n"
            "9. Торговля Конгресса - сделки политиков США.\n"
            "10. Обзор Рынка - ежедневный обзор рынка.\n"
            "11. AI Помощник - задайте вопрос."
        ),
        'deep_prompt': "🔎 Глубокий Анализ: Введите тикер акции.",
        'sec_prompt': "🌐 SEC EDGAR: Введите тикер.",
        'portfolio_prompt': "💼 Введите название фонда или инвестора.",
        'congress_prompt': "⚖️ Торговля Конгресса анализируется...",
        'dict_prompt': "📖 Финансовый словарь: Введите название показателя.",
        'risk_prompt': "🛡️ Риск менеджмент: Введите 'TICKER БАЛАНС ПРОЦЕНТ'.",
        'backtest_prompt': "🧪 Запрос Backtest: [Акция] + [Условие] + [Период].",
        'ai_help': "🤖 AI Помощник: Напишите ваш вопрос по портфелю или рынку."
    }
}

def send_safe(chat_id: int, text: str, reply_markup=None, reply_to: types.Message = None):
    chunks = [text[i:i + 3900] for i in range(0, len(text), 3900)] or [""]
    last_msg = None
    for idx, chunk in enumerate(chunks):
        target_reply = reply_to if idx == 0 else None
        kb = reply_markup if idx == len(chunks) - 1 else None
        try:
            if target_reply:
                last_msg = bot.reply_to(target_reply, chunk, parse_mode='Markdown', reply_markup=kb, disable_web_page_preview=True)
            else:
                last_msg = bot.send_message(chat_id, chunk, parse_mode='Markdown', reply_markup=kb, disable_web_page_preview=True)
        except Exception:
            if target_reply:
                last_msg = bot.reply_to(target_reply, chunk, reply_markup=kb, disable_web_page_preview=True)
            else:
                last_msg = bot.send_message(chat_id, chunk, reply_markup=kb, disable_web_page_preview=True)
    return last_msg

def ask_gemini(prompt: str, system_instruction: str = None) -> str:
    config = genai_types.GenerateContentConfig(system_instruction=system_instruction) if system_instruction else None
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=prompt,
        config=config
    )
    return response.text or "Javob qaytarilmadi."

def get_keyboard(lang: str, mode: str = 'main', is_admin: bool = False, vip_active: bool = False):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    if mode == 'lang':
        markup.row("O‘zbekcha (Lotin)", "Ўзбекча (Кирилл)", "Русский")
        return markup

    if vip_active:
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

# Handlerlar
@bot.message_handler(func=lambda message: message.text in [
    name for sublist in btn_names.values() for name in sublist if "SEC" in name or "Rasmiy" in name
])
def sec_handler(message: types.Message):
    lang = USER_LANGUAGES.get(message.chat.id, 'UZ_LAT')
    is_admin = (message.chat.id == ADMIN_ID)
    USER_STATES[message.chat.id] = 'SEC_LOOKUP'
    send_safe(message.chat.id, GUIDES[lang]['sec_prompt'], get_keyboard(lang, is_admin=is_admin), reply_to=message)

TOP_SIGNAL_TICKERS = ["NVDA", "AAPL", "MSFT", "AMZN", "GOOGL", "META", "TSLA"]

def get_price_snapshot(ticker: str) -> str:
    try:
        hist = yf.Ticker(ticker).history(period="1mo")
        if hist.empty:
            return f"{ticker}: ma'lumot topilmadi."
        last_close = float(hist['Close'].iloc[-1])
        prev_close = float(hist['Close'].iloc[-2]) if len(hist) > 1 else last_close
        change_pct = ((last_close - prev_close) / prev_close * 100) if prev_close else 0.0
        return f"Ticker: {ticker} | Narx: ${last_close:.2f} ({change_pct:+.2f}%)"
    except Exception as e:
        logging.warning(f"yfinance xatosi ({ticker}): {e}")
        return f"{ticker}: narx olinmadi."

@bot.message_handler(func=lambda message: message.text in [
    name for sublist in btn_names.values() for name in sublist if "Top" in name or "Сигнал" in name
])
def top_signals_handler(message: types.Message):
    chat_id = message.chat.id
    lang = USER_LANGUAGES.get(chat_id, 'UZ_LAT')
    is_admin = (chat_id == ADMIN_ID)

    wait_msg = bot.reply_to(
        message,
        "🔥 Top signallar tahlil qilinmoqda...",
        reply_markup=get_keyboard(lang, is_admin=is_admin)
    )

    snapshots = [get_price_snapshot(t) for t in TOP_SIGNAL_TICKERS]
    current_day = time.strftime("%Y-%m-%d")
    saved_signals = WEEKLY_SIGNALS.get(current_day, [])[-3:]

    lang_note = {
        'UZ_LAT': "O‘zbek tilida (Lotin)",
        'UZ_CYR': "Ўзбек тилида (Кирилл)",
        'RU': "На русском языке",
    }.get(lang, "O‘zbek tilida (Lotin)")

    prompt = (
        f"{lang_note}da javob bering.\n"
        "Quyidagi jonli narx ma'lumotlari asosida eng e'tiborli 3–5 ta aksiyani ajrating (kafolatlangan daromad emas, faqat texnik/impuls ehtimoli):\n"
        + "\n".join(snapshots)
    )
    if saved_signals:
        prompt += "\n\nBugungi grafik tahlillardan parchalar:\n" + "\n---\n".join(saved_signals)
    prompt += "\n\nHar biri uchun: ticker, yo‘nalish, qisqa sabab va risk eslatmasi. Oxirida moliyaviy maslahat emasligini yozing."

    try:
        report = ask_gemini(prompt)
        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        send_safe(
            chat_id,
            f"🔥 *Top Signallar ({current_day})*\n\n{report}",
            reply_markup=get_keyboard(lang, is_admin=is_admin),
            reply_to=message
        )
    except Exception as e:
        logging.error(f"Top signallar xatosi: {e}")
        send_safe(
            chat_id,
            "❌ Top signallarni shakllantirishda xatolik yuz berdi.",
            reply_markup=get_keyboard(lang, is_admin=is_admin),
            reply_to=message
        )

@bot.message_handler(func=lambda message: message.text in [
    name for sublist in btn_names.values() for name in sublist if "Portfel" in name or "Портфель" in name
])
def portfolio_handler(message: types.Message):
    chat_id = message.chat.id
    lang = USER_LANGUAGES.get(chat_id, 'UZ_LAT')
    is_admin = (chat_id == ADMIN_ID)
    USER_STATES[chat_id] = 'PORTFOLIO_LOOKUP'
    send_safe(chat_id, GUIDES[lang]['portfolio_prompt'], get_keyboard(lang, is_admin=is_admin), reply_to=message)

@bot.message_handler(func=lambda message: message.text in [
    name for sublist in btn_names.values() for name in sublist if "Kongress" in name or "Торговля" in name
])
def congress_handler(message: types.Message):
    chat_id = message.chat.id
    lang = USER_LANGUAGES.get(chat_id, 'UZ_LAT')
    is_admin = (chat_id == ADMIN_ID)
    USER_STATES[chat_id] = 'CONGRESS_LOOKUP'
    send_safe(chat_id, "⚖️ So‘rov qabul qilindi. AQSH Kongressi a'zolarining oxirgi 1 oydagi aksiya savdolari umumiy tahlili tayyorlanmoqda...", get_keyboard(lang, is_admin=is_admin), reply_to=message)

@bot.message_handler(func=lambda message: message.text in [
    name for sublist in btn_names.values() for name in sublist if "Bozor" in name or "Обзор" in name
])
def market_review_handler(message: types.Message):
    chat_id = message.chat.id
    lang = USER_LANGUAGES.get(chat_id, 'UZ_LAT')
    is_admin = (chat_id == ADMIN_ID)
    wait_msg = bot.reply_to(message, "⚡ Bozor xulosasi shakllantirilmoqda...", reply_markup=get_keyboard(lang, is_admin=is_admin))

    indices = {
        "S&P 500": "^GSPC",
        "Nasdaq": "^IXIC",
        "Dow Jones": "^DJI",
        "VIX (Qo‘rquv indeksi)": "^VIX"
    }
    market_str = ""
    for name, ticker in indices.items():
        try:
             hist = yf.Ticker(ticker).history(period="5d")
             if not hist.empty:
                 curr = hist['Close'].iloc[-1]
                 prev = hist['Close'].iloc[-2]
                 chg = (curr - prev) / prev * 100
                 market_str += f"• {name}: {curr:,.2f} ({chg:+.2f}%)\n"
        except Exception:
            pass

    lang_note = {
        'UZ_LAT': "O‘zbek tilida (Lotin)",
        'UZ_CYR': "Ўзбек тилида (Кирилл)",
        'RU': "На русском языке",
    }.get(lang, "O‘zbek tilida (Lotin)")

    prompt = (
        f"{lang_note}da javob bering.\n"
        "Quyidagi asosiy bozor indekslari ma'lumotlari va joriy iqtisodiy vaziyat asosida makroiqtisodiy xulosa va bozor kayfiyatini qisqa va tushunarli bayon qiling:\n"
        + market_str
    )
    try:
        report = ask_gemini(prompt)
        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        send_safe(chat_id, f"⚡ *Bozor Xulosasi*\n\n{report}", reply_markup=get_keyboard(lang, is_admin=is_admin), reply_to=message)
    except Exception as e:
        logging.error(f"Market review xatosi: {e}")
        send_safe(chat_id, "asini olishda xatolik yuz berdi.", reply_markup=get_keyboard(lang, is_admin=is_admin), reply_to=message)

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
    if current_weekday == "Monday" and STATIC_CACHE.get("last_reset") != current_week:
        WEEKLY_SIGNALS.clear()
        STATIC_CACHE["last_reset"] = current_week
        logging.info("Haftalik signal arxivi tozalandi.")

def run_risk_calc(chat_id: int, lang: str, is_admin: bool, parts: list):
    ticker = parts[0].upper()
    balance = float(parts[1])
    risk_percent = float(parts[2])
    hist = yf.Ticker(ticker).history(period="1mo")
    if hist.empty:
        send_safe(chat_id, f"❌ `{ticker}` uchun narx topilmadi.", get_keyboard(lang, is_admin=is_admin))
        return
    close_price = float(hist['Close'].iloc[-1])
    risk_usd = balance * (risk_percent / 100.0)
    sl_price = close_price * 0.95
    tp1_price = close_price * 1.05
    shares_amount = int(risk_usd / (close_price * 0.05)) if close_price > 0 else 0
    response_text = (
        f"🛡️ *{ticker} - Risk Menejmenti*\n"
        f"💰 Balans: ${balance:.2f} | Xavf: {risk_percent}% (${risk_usd:.2f})\n"
        f"🟢 Kirish: ${close_price:.2f}\n"
        f"🔴 SL (-5%): ${sl_price:.2f}\n"
        f"🎯 TP (+5%): ${tp1_price:.2f}\n"
        f"📊 Hajm: {shares_amount} dona"
    )
    send_safe(chat_id, response_text, get_keyboard(lang, is_admin=is_admin))

@bot.message_handler(commands=['start'])
def start(message: types.Message):
    USER_STATES[message.chat.id] = None
    bot.send_message(
        message.chat.id,
        "Tilni tanlang / Тилни танланг / Выберите язык:",
        reply_markup=get_keyboard('', 'lang')
    )

@bot.message_handler(func=lambda m: m.text in ["O‘zbekcha (Lotin)", "Ўзбекча (Кирилл)", "Русский"])
def set_lang(message: types.Message):
    lang_map = {"O‘zbekcha (Lotin)": 'UZ_LAT', "Ўзбекча (Кирилл)": 'UZ_CYR', "Русский": 'RU'}
    lang = lang_map.get(message.text, 'UZ_LAT')
    USER_LANGUAGES[message.chat.id] = lang
    USER_STATES[message.chat.id] = None
    is_admin = (message.chat.id == ADMIN_ID)
    bot.send_message(message.chat.id, GUIDES[lang]['welcome'], reply_markup=get_keyboard(lang, is_admin=is_admin))

@bot.message_handler(content_types=['photo'])
def handle_photo(message: types.Message):
    chat_id = message.chat.id
    lang = USER_LANGUAGES.get(chat_id, 'UZ_LAT')
    is_admin = (chat_id == ADMIN_ID)
    is_vip = VIP_STATUS.get(chat_id, False)

    file_id = message.photo[-1].file_id
    file_info = bot.get_file(file_id)
    downloaded_file = bot.download_file(file_info.file_path)

    wait_msg = bot.send_message(chat_id, "📊 Grafik tahlil qilinmoqda...")

    if is_vip:
        prompt = (
            "👑 VIP USTOZ REJIMI: Ushbu grafikni chuqur va aniq tahlil qiling. "
            "Trend, qo‘llab-quvvatlash/qarshilik zonalari, likvidlik, xavf va foyda nisbatini ko‘rsating."
        )
        prefix = "📊 *VIP Ustoz Tahlili*:\n\n"
    else:
        prompt = (
            "Siz professional bozor tahlilchisiz. Ushbu grafikni tahlil qiling: "
            "trend yo‘nalishi, qo‘llab-quvvatlash va qarshilik zonalari, indikator/sham signallari hamda kirish/chiqish darajalari."
        )
        prefix = "📊 *Grafik tahlili*:\n\n"

    try:
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=[genai_types.Part.from_bytes(data=downloaded_file, mime_type='image/jpeg'), prompt]
        )
        analysis_result = response.text or "Tahlil matni qaytarilmadi."
        current_day = time.strftime("%Y-%m-%d")
        WEEKLY_SIGNALS.setdefault(current_day, []).append(analysis_result[:600])
        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        send_safe(chat_id, prefix + analysis_result, get_keyboard(lang, is_admin=is_admin, vip_active=is_vip), reply_to=message)
    except Exception as e:
        logging.error(f"Rasm tahlili xatosi: {e}")
        send_safe(chat_id, "❌ Rasmni tahlil qilishda xatolik yuz berdi.", get_keyboard(lang, is_admin=is_admin, vip_active=is_vip))

@bot.message_handler(func=lambda m: True)
def router(message: types.Message):
    chat_id = message.chat.id
    lang = USER_LANGUAGES.get(chat_id, 'UZ_LAT')
    text = (message.text or "").strip()
    is_admin = (chat_id == ADMIN_ID)
    is_vip = VIP_STATUS.get(chat_id, False)

    check_reset_weekly_archive()

    if not text:
        return

    if text == "👑 VIP Admin rejim" and is_admin:
        VIP_STATUS[chat_id] = True
        USER_STATES[chat_id] = None
        send_safe(
            chat_id,
            "👑 VIP Ustoz rejimi yoqildi. Savol bering yoki grafik rasmini yuboring.",
            get_keyboard(lang, is_admin=is_admin, vip_active=True)
        )
        return

    if text == "🔙 Oddiy rejimga qaytish" and is_admin:
        VIP_STATUS[chat_id] = False
        USER_STATES[chat_id] = None
        send_safe(chat_id, "Oddiy rejimga qaytildi.", get_keyboard(lang, is_admin=is_admin, vip_active=False))
        return

    if text == "💡 So‘rov yozish qoidasi":
        send_safe(
            chat_id,
            "📌 *Aniq so‘rov formulasi:*\n"
            "`[Aksiya/Ticker]` + `[Shart yoki ko‘rsatkich]` + `[Vaqt oralig‘i]`",
            get_keyboard(lang, is_admin=is_admin, vip_active=is_vip)
        )
        return

    if is_vip:
        wait_msg = bot.send_message(chat_id, "⏳ VIP Ustoz javob tayyorlamoqda...")
        system_instruction = (
            "Siz foydalanuvchining shaxsiy VIP ustozisiz. Javoblarni aniq, tushunarli va amaliy bering. "
            "Foydalanuvchi qaysi tilda yozsa, o‘sha tilda javob qaytaring."
        )
        try:
            ans = ask_gemini(text, system_instruction=system_instruction)
            try:
                bot.delete_message(chat_id, wait_msg.message_id)
            except Exception:
                pass
            send_safe(chat_id, ans, get_keyboard(lang, is_admin=is_admin, vip_active=True), reply_to=message)
        except Exception as e:
            logging.error(f"VIP suhbat xatosi: {e}")
            send_safe(chat_id, "❌ VIP rejimda javob olishda xatolik yuz berdi.", get_keyboard(lang, is_admin=is_admin, vip_active=True))
        return

    if "Chuqur Tahlil" in text or "Чуқур Таҳлил" in text or "Глубокий Анализ" in text:
        USER_STATES[chat_id] = 'DEEP_ANALYSIS'
        send_safe(chat_id, GUIDES[lang]['deep_prompt'], get_keyboard(lang, is_admin=is_admin))
        return

    if "Grafik Skaner" in text or "График Сканер" in text:
        USER_STATES[chat_id] = 'CHART_SCAN'
        send_safe(chat_id, "📊 Iltimos, tahlil qilinadigan aksiya grafigi rasmini yuboring.", get_keyboard(lang, is_admin=is_admin))
        return

    if "Yo‘riqnoma" in text or "Йўриқнома" in text or "Инструкция" in text:
        USER_STATES[chat_id] = None
        send_safe(chat_id, GUIDES[lang]['guide'], get_keyboard(lang, is_admin=is_admin))
        return

    if "Lug‘at" in text or "Луғат" in text or "Словарь" in text:
        USER_STATES[chat_id] = 'DICT'
        send_safe(chat_id, GUIDES[lang]['dict_prompt'], get_keyboard(lang, is_admin=is_admin))
        return

    if "Menejment" in text or "Менежмент" in text:
        USER_STATES[chat_id] = 'RISK'
        send_safe(chat_id, GUIDES[lang]['risk_prompt'], get_keyboard(lang, is_admin=is_admin))
        return

    if "Backtest" in text:
        USER_STATES[chat_id] = 'BACKTEST'
        send_safe(chat_id, GUIDES[lang]['backtest_prompt'], get_keyboard(lang, is_admin=is_admin))
        return

    if "Yordam" in text or "Ёрдам" in text or "Помощник" in text:
        USER_STATES[chat_id] = 'AI_HELP'
        send_safe(chat_id, GUIDES[lang]['ai_help'], get_keyboard(lang, is_admin=is_admin))
        return

    if "AI Signal" in text or "AI Сигнал" in text or "ИИ Сигналы" in text:
        current_day = time.strftime("%Y-%m-%d")
        signals = WEEKLY_SIGNALS.get(current_day, [])
        if not signals:
            report = "📡 Bugun uchun hali grafik signallari qayd etilmadi. Rasm yuboring yoki tahlil qiling."
        else:
            report = f"📡 *{current_day} signallar arxivi*:\n\n" + "\n\n---\n\n".join(signals[-3:])
        send_safe(chat_id, report, get_keyboard(lang, is_admin=is_admin))
        return

    parts = text.split()
    if len(parts) >= 3 and parts[1].replace('.', '', 1).isdigit() and parts[2].replace('.', '', 1).isdigit():
        try:
            run_risk_calc(chat_id, lang, is_admin, parts)
            USER_STATES[chat_id] = None
            return
        except Exception as e:
            logging.error(f"Risk hisoblash xatosi: {e}")

    state = USER_STATES.get(chat_id)
    wait_msg = bot.send_message(chat_id, "⏳ Tahlil qilinmoqda...")

    try:
        if state == 'SEC_LOOKUP':
            ans = fetch_sec_report(text)
        elif state == 'PORTFOLIO_LOOKUP':
            sec_13f = fetch_13f_filings(text)
            lang_note = {
                'UZ_LAT': "O‘zbek tilida (Lotin)",
                'UZ_CYR': "Ўзбек тилида (Кирилл)",
                'RU': "На русском языке",
            }.get(lang, "O‘zbek tilida (Lotin)")

            prompt = (
                f"{lang_note}da javob bering.\n"
                f"Investor/fond: {text}\n"
                f"{sec_13f}\n\n"
                "Aniq 13F pozitsiyalar ro‘yxati berilmagan bo‘lsa, aniq pozitsiyalarni o‘ylab topmang. "
                "Quyidagilarni qisqa yozing: fondning strategiyasi, asosiy yo‘nalishlari va risklar."
            )
            ans = ask_gemini(prompt)
        elif state == 'CONGRESS_LOOKUP':
            lang_note = {
                'UZ_LAT': "O‘zbek tilida (Lotin)",
                'UZ_CYR': "Ўзбек тилида (Кирилл)",
                'RU': "На русском языке",
            }.get(lang, "O‘zbek tilida (Lotin)")

            prompt = (
                f"{lang_note}da javob bering.\n"
                "So‘nggi 1 oy ichida AQSH Kongressi a'zolari (Senatorlar va Kongressmenlar) tomonidan amalga oshirilgan "
                "aksiyalar oldi-sotdi faoliyatini umumlashtiring. Qaysi sektorlar yoki taniqli kompaniyalar (masalan, texnologiya, energetika) "
                "ko‘proq sotib olinmoqda yoki sotilmoqda? Siyosatchilarning insayder savdo tendentsiyalari va bozorga ta'sirini qisqa tahlil qiling."
            )
            ans = ask_gemini(prompt)
        elif state == 'DICT':
            prompt = f"Moliyaviy atamani oddiy va aniq tushuntirib bering, formula va amaliy misol keltiring: {text}"
            ans = ask_gemini(prompt)
        elif state == 'BACKTEST':
            prompt = f"Quyidagi backtest so‘rovini tahlil qiling: '{text}'. Shart qanday tekshirilishini va ehtimoliy ssenariylarni aniq yozing."
            ans = ask_gemini(prompt)
        elif state == 'DEEP_ANALYSIS' or (len(text) <= 8 and text.isalpha()):
            ticker = text.upper()
            snap = get_price_snapshot(ticker)
            sec_ctx = ""
            try:
                sec_ctx = "\n\n" + fetch_sec_report(ticker)
            except Exception:
                pass
            prompt = f"{snap}{sec_ctx}\nShu aksiya bo‘yicha qisqa va aniq fundamental + texnik tahlil yozing."
            ans = ask_gemini(prompt)
        else:
            ans = ask_gemini(text)

        USER_STATES[chat_id] = None
        try:
            bot.delete_message(chat_id, wait_msg.message_id)
        except Exception:
            pass
        send_safe(chat_id, ans, get_keyboard(lang, is_admin=is_admin), reply_to=message)
    except Exception as e:
        logging.error(f"Router xatosi: {e}")
        send_safe(chat_id, "‘rovni bajarishda xatolik yuz berdi.", get_keyboard(lang, is_admin=is_admin))

def send_morning_digest():
    prompt = "Bugungi kun uchun makroiqtisodiy holat, bozor kayfiyati va risk ogohlantirishini qisqa va aniq yozing."
    try:
        digest_text = ask_gemini(prompt)
        if CHANNEL_ID and CHANNEL_ID != "@your_channel":
            bot.send_message(CHANNEL_ID, f"🌅 *Ertalabki Bozor Dayjesti*\n\n{digest_text}", parse_mode='Markdown')
        logging.info("Dayjest yuborildi.")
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
