import os
import io
import re
import time
import html
import hashlib
import logging
import threading
import datetime
import asyncio
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import pytz
import yfinance as yf
from PIL import Image, ImageDraw, ImageFont
from flask import Flask
from telegram import Bot
from telegram.constants import ParseMode
from apscheduler.schedulers.background import BackgroundScheduler
from google import genai
from google.genai import types

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
logger = logging.getLogger("bbloomberg_uz_bot")

app = Flask(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_TEXT_MODEL = os.getenv("GEMINI_TEXT_MODEL", "gemini-2.5-flash").strip()
GEMINI_IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "imagen-3.0-generate-002").strip()
PORT = int(os.getenv("PORT", "10000"))
CHANNEL_FOOTER = "Kanal: @bbloomberg_uz"
TZ = pytz.timezone("Asia/Tashkent")

SEC_USER_AGENT = os.getenv(
    "SEC_USER_AGENT",
    "BbloombergUzBot/1.0 (contact@example.com)"
).strip()

MAJOR_FUNDS = (
    "blackrock",
    "vanguard",
    "berkshire hathaway",
    "fmr llc",
    "fidelity",
    "capital group",
    "state street",
    "jpmorgan",
    "morgan stanley",
    "goldman sachs",
    "citadel",
    "bridgewater",
    "pershing square",
)

LAST_NEWS_HASH = ""
LAST_SEC_HASH = ""
LAST_FUNDS_HASH = ""
_JOB_LOCK = threading.Lock()

genai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None


@app.route("/")
def health_check():
    return "Bot is running", 200


def _clean_html(raw_text):
    if not raw_text:
        return ""
    text = html.unescape(raw_text)
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.split())


def _fetch_xml(url, headers=None, timeout=15):
    req_headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read()


def extract_source_name(url):
    u = url.lower()
    if "cnbc" in u:
        return "CNBC"
    if "yahoo" in u:
        return "Yahoo Finance"
    if "marketwatch" in u:
        return "MarketWatch"
    if "cointelegraph" in u:
        return "CoinTelegraph"
    if "wsj" in u or "dowjones" in u:
        return "Wall Street Journal"
    if "bloomberg" in u:
        return "Bloomberg"
    if "investing" in u:
        return "Investing.com"
    return "Moliyaviy yangiliklar"


def classify_topic(text):
    t = text.lower()
    if any(w in t for w in ["nvidia", "nvda", "ai", "chip", "semiconductor", "apple", "microsoft", "tesla"]):
        return "Aksiya / Texnologiya"
    if any(w in t for w in ["etf", "fund", "blackrock", "vanguard", "inflow", "outflow"]):
        return "ETF"
    if any(w in t for w in ["bitcoin", "btc", "crypto", "ethereum", "eth", "solana"]):
        return "Kripto"
    if any(w in t for w in ["war", "sanction", "oil", "iran", "china", "russia", "geopolit", "middle east", "ceasefire"]):
        return "Geosiyosat"
    if any(w in t for w in ["fed", "rate", "inflation", "powell", "cpi", "ppi", "gdp", "jobs", "payroll", "tariff", "treasury"]):
        return "Iqtisodiy kalendar / Makro"
    return "Bozor"


def generate_ai_note(text, context="news"):
    t = text.lower()
    if context == "insider":
        if any(w in t for w in ["sell", "sale", "sold", "disposition", "s-"]):
            return "Salbiy signal: insayder ulushini kamaytirmoqda, qisqa muddatda sotuv bosimi bo'lishi mumkin."
        if any(w in t for w in ["buy", "purchase", "bought", "acquisition", "p-"]):
            return "Ijobiy signal: insayder kompaniya kelajagiga ishonch bildirib, ulushini oshirmoqda."
        return "Diqqat: yirik insayder harakati, tafsilotlarini tekshirish tavsiya etiladi."

    if context == "funds":
        if any(w in t for w in ["13d", "sc 13d"]):
            return "Faol ulush (13D): fond kompaniya boshqaruvi yoki strategiyasiga ta'sir ko'rsatishi mumkin."
        if any(w in t for w in ["13g", "sc 13g"]):
            return "Passiv institutsional ulush: yirik fond pozitsiyasini qayd etdi."
        return "Institutsional hisobot: choraklik portfel o'zgarishlari bozor likvidligiga ishora beradi."

    if any(w in t for w in ["nvidia", "nvda", "ai", "chip", "semiconductor"]):
        return "AI va yarimo'tkazgichlar sektorida kutilmalar kuchaymoqda, texnologik aksiyalarga ta'siri yuqori."
    if any(w in t for w in ["etf", "blackrock", "vanguard", "fund"]):
        return "Fondlar oqimi: institutsional kirish/chiqish likvidlik va narx impulsini belgilaydi."
    if any(w in t for w in ["bitcoin", "btc", "crypto", "ethereum", "eth"]):
        return "Kripto bozorida volatillik yuqori, likvidatsiya va leverage harakatlariga ehtiyot bo'ling."
    if any(w in t for w in ["war", "sanction", "oil", "iran", "china", "russia", "geopolit", "middle east"]):
        return "Geosiyosiy bosim: neft, oltin va dollar indeksida keskin tebranish ehtimoli bor."
    if any(w in t for w in ["fed", "rate", "inflation", "powell", "cpi", "tariff", "treasury"]):
        return "Makro kalendar: foiz stavkasi va daromadlilik egri chizig'i orqali bozorni qayta baholatadi."
    if any(w in t for w in ["surge", "jump", "rally", "gain", "beat", "record"]):
        return "Ijobiy fon: xaridorlar ustunligi saqlanmoqda."
    if any(w in t for w in ["drop", "fall", "plunge", "miss", "cut", "loss", "crash"]):
        return "Salbiy fon: risk-off kayfiyati kuchayishi mumkin."
    return "Neytral fon: bozor yangi tasdiq kutmoqda."


def generate_news_purpose(text):
    t = text.lower()
    if any(w in t for w in ["nvidia", "ai", "chip", "tech", "apple", "microsoft"]):
        return "Texnologik kompaniyalar atrofidagi o'zgarishlar va bozor kutilmalarini yoritish."
    if any(w in t for w in ["fed", "rate", "inflation", "cpi", "powell"]):
        return "Markaziy bank siyosati, foiz stavkalari va inflyatsiya signallarini ko'rsatish."
    if any(w in t for w in ["bitcoin", "crypto", "etf", "sec"]):
        return "Institutsional oqimlar va regulyativ qarorlarning kripto/ETF bozoriga ta'sirini baholash."
    if any(w in t for w in ["war", "oil", "geopolit", "sanction", "middle east"]):
        return "Geosiyosiy risklarning neft, oltin va global savdoga ta'sirini ko'rsatish."
    return "Global bozordagi muhim voqea va investorlar e'tibor qaratishi kerak bo'lgan nuqtani ko'rsatish."


def explain_news_with_gemini(title, desc, topic):
    """Yangilikning to'liq mazmuni, maqsadi va bozor tahlilini o'zbek tilida qaytaradi."""
    fallback_summary = desc[:260] if desc else "Tafsilotlar manbada keltirilgan."
    if not genai_client:
        return {
            "summary": fallback_summary,
            "purpose": generate_news_purpose(title),
            "ai_note": generate_ai_note(title, context="news"),
        }

    prompt = (
        "Quyidagi moliyaviy yangilikni o'zbek tilida (lotin yozuvida) oddiy, aniq va tushunarli qilib tushuntirib ber.\n"
        f"Sarlavha: {title}\n"
        f"Qisqa matn: {desc}\n"
        f"Kategoriya: {topic}\n\n"
        "Javobni FAQAT quyidagi 3 qator formatda qaytar (boshqa hech qanday gap, belgi yoki inglizcha jumla qo'shma):\n"
        "MAZMUH: [Yangilik aynan nima haqida? Kim nima qildi, qanday raqam/fakt bor? 2-3 gap]\n"
        "MAQSAD: [Bu xabar investor uchun nima uchun muhim? 1 gap]\n"
        "TAHLIL: [Bozor, aksiya, ETF, neft, oltin yoki kriptoga qanday ta'sir qilishi mumkin? 1-2 gap]"
    )

    try:
        resp = genai_client.models.generate_content(
            model=GEMINI_TEXT_MODEL,
            contents=prompt,
        )
        raw = (resp.text or "").strip()
        summary, purpose, ai_note = "", "", ""
        for line in raw.splitlines():
            clean = line.strip()
            upper = clean.upper()
            if upper.startswith("MAZMUH:") or upper.startswith("MAZMUNI:"):
                summary = clean.split(":", 1)[1].strip()
            elif upper.startswith("MAQSAD:") or upper.startswith("MAQSADI:"):
                purpose = clean.split(":", 1)[1].strip()
            elif upper.startswith("TAHLIL:") or upper.startswith("AI IZOH:"):
                ai_note = clean.split(":", 1)[1].strip()

        if summary:
            return {
                "summary": summary,
                "purpose": purpose or generate_news_purpose(title),
                "ai_note": ai_note or generate_ai_note(title, context="news"),
            }
    except Exception as exc:
        logger.error("Gemini matn tahlili xatosi: %s", exc)

    return {
        "summary": fallback_summary,
        "purpose": generate_news_purpose(title),
        "ai_note": generate_ai_note(title, context="news"),
    }


def generate_gemini_news_image(title, topic):
    if not genai_client:
        return None

    prompt = (
        f"Editorial documentary photograph for a financial news story about: {title}. "
        f"Category: {topic}. Realistic lighting, authentic real-world scene, clean composition. "
        "Strict rules: NO candlestick charts, NO trading graphs, NO stock tickers, NO neon sci-fi effects, "
        "NO text overlays, NO watermarks, NO logos."
    )
    try:
        result = genai_client.models.generate_images(
            model=GEMINI_IMAGE_MODEL,
            prompt=prompt,
            config=types.GenerateImagesConfig(
                number_of_images=1,
                output_mime_type="image/jpeg",
                aspect_ratio="16:9",
            ),
        )
        if result.generated_images:
            img_bytes = result.generated_images[0].image.image_bytes
            buf = io.BytesIO(img_bytes)
            buf.seek(0)
            return buf
    except Exception as exc:
        logger.error("Gemini rasm yaratish xatosi: %s", exc)
    return None


def _wrap_text(text, max_chars):
    words = text.split()
    lines, line = [], ""
    for w in words:
        if len(line) + len(w) + 1 <= max_chars:
            line = (line + " " + w).strip()
        else:
            lines.append(line)
            line = w
    if line:
        lines.append(line)
    return lines


def create_card(header, title, summary, ai_note):
    width, height = 1080, 560
    img = Image.new("RGB", (width, height), color=(15, 23, 42))
    draw = ImageDraw.Draw(img)

    draw.rectangle([(24, 24), (width - 24, height - 24)], outline=(56, 189, 248), width=3)
    draw.line([(48, 106), (width - 48, 106)], fill=(51, 65, 85), width=2)
    draw.line([(48, height - 96), (width - 48, height - 96)], fill=(51, 65, 85), width=2)

    try:
        font_title = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 30)
        font_body = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 23)
        font_ai = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 21)
        font_foot = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 20)
    except Exception:
        font_title = font_body = font_ai = font_foot = ImageFont.load_default()

    draw.text((48, 48), header, font=font_title, fill=(56, 189, 248))

    y = 132
    for line in _wrap_text(title, 56)[:3]:
        draw.text((48, y), line, font=font_body, fill=(248, 250, 252))
        y += 34

    if summary:
        y += 10
        for line in _wrap_text(summary, 62)[:3]:
            draw.text((48, y), line, font=font_body, fill=(203, 213, 225))
            y += 32

    y = max(y + 16, 330)
    for line in _wrap_text("AI izoh: " + ai_note, 62)[:2]:
        draw.text((48, y), line, font=font_ai, fill=(250, 204, 21))
        y += 28

    now_str = datetime.datetime.now(TZ).strftime("%d.%m.%Y %H:%M TZ")
    foot_y = height - 68
    draw.text((48, foot_y), CHANNEL_FOOTER, font=font_foot, fill=(148, 163, 184))

    bbox = draw.textbbox((0, 0), now_str, font=font_foot)
    text_w = bbox[2] - bbox[0]
    draw.text((width - 48 - text_w, foot_y), now_str, font=font_foot, fill=(148, 163, 184))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _is_meaningful_insider(title, summary):
    t_low = title.lower()
    if "(reporting)" in t_low and not any(k in t_low for k in ["buy", "sell", "purchase", "sale", "sold", "bought"]):
        if not any(k in summary.lower() for k in ["purchase", "sale", "acquired", "disposed", "shares", "$"]):
            return False
    if re.search(r"\(\d{10}\)\s*\(reporting\)", t_low):
        return False
    return True


def get_sec_insider_trades(limit=2):
    feed_url = (
        "https://www.sec.gov/cgi-bin/browse-edgar"
        "?action=getcurrent&type=4&company=&dateb=&owner=only&start=0&count=25&output=atom"
    )
    trades = []
    try:
        xml_data = _fetch_xml(feed_url, headers={"User-Agent": SEC_USER_AGENT})
        root = ET.fromstring(xml_data)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall("atom:entry", ns):
            title_elem = entry.find("atom:title", ns)
            summary_elem = entry.find("atom:summary", ns)
            if title_elem is None or not title_elem.text:
                continue
            title = title_elem.text.strip()
            raw_sum = html.unescape(summary_elem.text.strip()) if summary_elem is not None and summary_elem.text else ""
            clean_sum = " ".join(
                raw_sum.replace("<br/>", " ").replace("<b>", "").replace("</b>", "").split()
            )
            if not _is_meaningful_insider(title, clean_sum):
                continue
            trades.append({"title": title, "summary": clean_sum[:210]})
            if len(trades) >= limit:
                break
    except Exception as exc:
        logger.error("SEC Form 4 xatosi: %s", exc)
    return trades


def get_sec_fund_filings(limit=3):
    """SEC EDGAR'dan 13F-HR, SC 13D va SC 13G fond hisobotlarini oladi."""
    forms = ["13F-HR", "SC 13D", "SC 13G"]
    filings = []
    ns = {"atom": "http://www.w3.org/2005/Atom"}

    for form in forms:
        if len(filings) >= limit:
            break
        feed_url = (
            "https://www.sec.gov/cgi-bin/browse-edgar"
            f"?action=getcurrent&type={urllib.parse.quote(form)}&company=&dateb=&owner=include&start=0&count=20&output=atom"
        )
        try:
            xml_data = _fetch_xml(feed_url, headers={"User-Agent": SEC_USER_AGENT})
            root = ET.fromstring(xml_data)
            for entry in root.findall("atom:entry", ns):
                title_elem = entry.find("atom:title", ns)
                updated_elem = entry.find("atom:updated", ns)
                if title_elem is None or not title_elem.text:
                    continue
                title = title_elem.text.strip()
                t_low = title.lower()
                is_major = any(f in t_low for f in MAJOR_FUNDS)
                if form == "13F-HR" and not is_major:
                    continue
                updated = updated_elem.text[:10] if updated_elem is not None and updated_elem.text else ""
                filings.append({
                    "form": form,
                    "title": title,
                    "updated": updated,
                    "major": is_major,
                })
                if len(filings) >= limit:
                    break
        except Exception as exc:
            logger.error("SEC %s xatosi: %s", form, exc)
    return filings


def get_global_news(limit=6):
    rss_urls = [
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrll0133&id=10000664",
        "https://finance.yahoo.com/news/rssindex",
        "https://www.marketwatch.com/rss/topstories",
        "https://cointelegraph.com/rss",
        "https://feeds.content.dowjones.io/public/rss/mw_marketpulse",
    ]
    skip_words = [
        "my daughter", "my son", "forever home", "moneyist",
        "i'm no warren buffett", "i’m no warren buffett",
        "live rent-free", "retirement", "dear "
    ]
    news = []
    for url in rss_urls:
        if len(news) >= limit:
            break
        try:
            xml_data = _fetch_xml(url)
            root = ET.fromstring(xml_data)
            for item in root.findall(".//channel/item"):
                title_elem = item.find("title")
                desc_elem = item.find("description")
                if title_elem is None or not title_elem.text:
                    continue
                title = title_elem.text.strip()
                desc = _clean_html(desc_elem.text) if desc_elem is not None else ""
                t_low = title.lower()
                if any(w in t_low for w in skip_words):
                    continue
                source_name = extract_source_name(url)
                if not any(n["title"] == title for n in news):
                    news.append({
                        "title": title,
                        "desc": desc[:600],
                        "topic": classify_topic(title + " " + desc),
                        "source": source_name,
                    })
                if len(news) >= limit:
                    break
        except Exception as exc:
            logger.error("RSS xatosi (%s): %s", url, exc)
    return news


def get_market_movers():
    tickers = [
        "NVDA", "AAPL", "MSFT", "TSLA",
        "SPY", "QQQ", "GLD", "TLT",
        "BTC-USD", "ETH-USD", "CL=F"
    ]
    movers = []
    try:
        data = yf.download(tickers, period="5d", group_by="ticker", progress=False, threads=False)
        for t in tickers:
            try:
                df = data[t] if t in data else None
                if df is None or df.empty:
                    continue
                close = df["Close"].dropna()
                if len(close) < 2:
                    continue
                price = float(close.iloc[-1])
                prev = float(close.iloc[-2])
                if prev == 0:
                    continue
                chg = ((price - prev) / prev) * 100
                label = "WTI" if t == "CL=F" else t.replace("-USD", "")
                fmt_price = round(price, 2) if price >= 1 else round(price, 4)
                movers.append({"ticker": label, "price": fmt_price, "change": round(chg, 2)})
            except Exception:
                continue
    except Exception as exc:
        logger.error("yfinance xatosi: %s", exc)
    movers.sort(key=lambda x: abs(x["change"]), reverse=True)
    return movers[:6]


async def _send_text(text):
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.send_message(
            chat_id=CHANNEL_ID,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )


async def _send_photo(photo_buf, caption):
    bot = Bot(token=BOT_TOKEN)
    async with bot:
        await bot.send_photo(
            chat_id=CHANNEL_ID,
            photo=photo_buf,
            caption=caption,
            parse_mode=ParseMode.HTML,
        )


def job_news_and_movers(force=False):
    global LAST_NEWS_HASH
    if not _JOB_LOCK.acquire(blocking=False):
        return
    try:
        if not BOT_TOKEN or not CHANNEL_ID:
            return

        news = get_global_news(limit=3)
        movers = get_market_movers()
        if not news and not movers:
            return

        now_str = datetime.datetime.now(TZ).strftime("%d.%m.%Y %H:%M")
        lines = [
            "<b>BOZOR, ETF, KRIPTO VA GEOSIYOSAT</b>",
            f"<i>{now_str} (Toshkent)</i>",
            ""
        ]

        if movers:
            lines.append("<b>Aktivlar harakati:</b>")
            for m in movers:
                icon = "🟢" if m["change"] >= 0 else "🔴"
                lines.append(f"{icon} <b>{m['ticker']}</b>: ${m['price']} ({m['change']:+}%)")
            lines.append("")

        analyzed_news = []
        if news:
            lines.append("<b>Asosiy yangiliklar:</b>")
            for n in news:
                title_words = n["title"].split()
                eng_header = " ".join(title_words[:10]) + ("..." if len(title_words) > 10 else "")
                analysis = explain_news_with_gemini(n["title"], n.get("desc", ""), n["topic"])
                analyzed_news.append((n, analysis))

                safe_topic = html.escape(n["topic"])
                safe_source = html.escape(n["source"])

                lines.append(f"• <i>{html.escape(eng_header)}</i>")
                lines.append(f"  <b>[{safe_topic}] Mazmuni:</b> {html.escape(analysis['summary'])}")
                lines.append(f"  <b>Maqsadi:</b> {html.escape(analysis['purpose'])}")
                lines.append(f"  <b>AI izoh:</b> {html.escape(analysis['ai_note'])}")
                lines.append(f"  <i>Manba: {safe_source}</i>")
                lines.append("")

        lines.append(f"<b>{CHANNEL_FOOTER}</b>")
        message = "\n".join(lines).strip()[:4090]

        msg_hash = hashlib.md5(message.encode("utf-8")).hexdigest()
        if not force and msg_hash == LAST_NEWS_HASH:
            return

        if analyzed_news:
            lead, lead_analysis = analyzed_news[0]
            img_buf = generate_gemini_news_image(lead["title"], lead["topic"])
            if img_buf:
                short_caption = (
                    f"<b>{html.escape(lead['title'][:180])}</b>\n"
                    f"<b>Mazmuni:</b> {html.escape(lead_analysis['summary'][:320])}\n"
                    f"<b>AI izoh:</b> {html.escape(lead_analysis['ai_note'][:220])}\n"
                    f"<i>Manba: {html.escape(lead['source'])}</i>\n"
                    f"<b>{CHANNEL_FOOTER}</b>"
                )[:1020]
                asyncio.run(_send_photo(img_buf, short_caption))
                time.sleep(1)

        asyncio.run(_send_text(message))
        LAST_NEWS_HASH = msg_hash
    except Exception as exc:
        logger.error("job_news_and_movers xatosi: %s", exc)
    finally:
        _JOB_LOCK.release()


def job_insider_trades(force=False):
    global LAST_SEC_HASH
    if not _JOB_LOCK.acquire(blocking=False):
        return
    try:
        if not BOT_TOKEN or not CHANNEL_ID:
            return

        trades = get_sec_insider_trades(limit=1)
        if not trades:
            logger.info("Filtrdan o'tgan mazmunli Form 4 topilmadi, post yuborilmadi.")
            return

        t = trades[0]
        raw_hash = hashlib.md5(t["title"].encode("utf-8")).hexdigest()
        if not force and raw_hash == LAST_SEC_HASH:
            return

        ai_note = generate_ai_note(t["title"] + " " + t["summary"], context="insider")
        card = create_card("SEC FORM 4: INSAYDER SAVDOSI", t["title"], t["summary"], ai_note)

        caption = (
            f"<b>SEC Form 4 Insayder Operatsiyasi</b>\n"
            f"• {html.escape(t['title'])}\n"
            f"<i>{html.escape(t['summary'][:160])}</i>\n\n"
            f"<b>AI izoh:</b> {html.escape(ai_note)}\n"
            f"<i>Manba: SEC EDGAR</i>\n"
            f"<b>{CHANNEL_FOOTER}</b>"
        )[:1020]

        asyncio.run(_send_photo(card, caption))
        LAST_SEC_HASH = raw_hash
    except Exception as exc:
        logger.error("job_insider_trades xatosi: %s", exc)
    finally:
        _JOB_LOCK.release()


def job_fund_filings(force=False):
    global LAST_FUNDS_HASH
    if not _JOB_LOCK.acquire(blocking=False):
        return
    try:
        if not BOT_TOKEN or not CHANNEL_ID:
            return

        filings = get_sec_fund_filings(limit=3)
        if not filings:
            return

        now_str = datetime.datetime.now(TZ).strftime("%d.%m.%Y %H:%M")
        lines = [
            "<b>FONDLAR VA INSTITUTSIONAL HISOBOTLAR (13F / 13D / 13G)</b>",
            f"<i>{now_str} (Toshkent)</i>",
            ""
        ]
        for f in filings:
            ai_note = generate_ai_note(f"{f['form']} {f['title']}", context="funds")
            tag = "Yirik fond" if f["major"] else "Ulush hisoboti"
            lines.append(f"• <b>[{html.escape(f['form'])}]</b> {html.escape(f['title'])} ({tag})")
            if f["updated"]:
                lines.append(f"  <i>Sana: {html.escape(f['updated'])}</i>")
            lines.append(f"  <b>AI izoh:</b> {html.escape(ai_note)}")
            lines.append("")

        lines.append("<i>Manba: SEC EDGAR</i>")
        lines.append(f"<b>{CHANNEL_FOOTER}</b>")
        message = "\n".join(lines).strip()[:4090]

        msg_hash = hashlib.md5(message.encode("utf-8")).hexdigest()
        if not force and msg_hash == LAST_FUNDS_HASH:
            return

        lead = filings[0]
        ai_lead = generate_ai_note(f"{lead['form']} {lead['title']}", context="funds")
        card = create_card(f"SEC {lead['form']}: FOND HISOBOTI", lead["title"], lead["updated"], ai_lead)

        asyncio.run(_send_photo(card, f"<b>{html.escape(lead['form'])}</b>\n<b>{CHANNEL_FOOTER}</b>"))
        time.sleep(1)
        asyncio.run(_send_text(message))
        LAST_FUNDS_HASH = msg_hash
    except Exception as exc:
        logger.error("job_fund_filings xatosi: %s", exc)
    finally:
        _JOB_LOCK.release()


def _start_background_jobs():
    scheduler = BackgroundScheduler(timezone=TZ)
    scheduler.add_job(job_news_and_movers, "interval", hours=2, id="news_job", replace_existing=True)
    scheduler.add_job(job_insider_trades, "interval", minutes=30, id="sec_job", replace_existing=True)
    scheduler.add_job(job_fund_filings, "interval", hours=6, id="funds_job", replace_existing=True)
    scheduler.start()

    time.sleep(3)
    job_news_and_movers(force=True)
    time.sleep(2)
    job_insider_trades(force=True)
    time.sleep(2)
    job_fund_filings(force=True)


if __name__ == "__main__":
    logger.info("Bot ishga tushmoqda, PORT=%s", PORT)
    threading.Thread(target=_start_background_jobs, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT)
