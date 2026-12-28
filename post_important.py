import hashlib
import html
import json
import os
import requests

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
CHANNEL_HANDLE = os.environ.get("CHANNEL_HANDLE", "@bbloomberg_uz").strip()
STATE_FILE = "sent_hashes.json"

CATEGORY_LABELS = {
    "market": "Bozor",
    "crypto": "Kripto",
    "macro": "Makro",
    "earnings": "Hisobot",
    "general": "Xabar",
}


def load_seen() -> set[str]:
    if not os.path.exists(STATE_FILE):
        return set()
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    except Exception:
        return set()


def save_seen(seen: set[str]) -> None:
    trimmed = list(seen)[-500:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(trimmed, f)


def make_fingerprint(category: str, key: str) -> str:
    raw = f"{category}:{key}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def generate_uz_fields_with_gemini(en_title: str, category_label: str, source: str) -> dict:
    if not GEMINI_API_KEY:
        return {}

    prompt = (
        "Quyidagi inglizcha moliyaviy yangilik sarlavhasi uchun faqat JSON qaytaring "
        "(markdown ``` belgisisiz):\n"
        '{"uz_title": "...", "summary": "...", "comment": "..."}\n'
        "Qoidalar:\n"
        "- uz_title: tabiiy o'zbekcha tarjima\n"
        "- summary: 1-2 jumlalik qisqacha ma'no (bozor/investor nuqtayi nazaridan)\n"
        "- comment: 1 jumlalik amaliy izoh\n"
        f"Kategoriya: {category_label}\n"
        f"Manba: {source}\n"
        f"EN: {en_title}"
    )

    url = (
        "[https://generativelanguage.googleapis.com/v1beta/models/](https://generativelanguage.googleapis.com/v1beta/models/)"
        f"gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    )
    try:
        resp = requests.post(
            url,
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=25,
        )
        resp.raise_for_status()
        data = resp.json()
        raw_text = (
            data["candidates"][0]["content"]["parts"][0]["text"]
            .strip()
            .removeprefix("```json")
            .removeprefix("```")
            .removesuffix("```")
            .strip()
        )
        parsed = json.loads(raw_text)
        return parsed if isinstance(parsed, dict) else {}
    except Exception as e:
        print(f"Gemini formatlashda ogohlantirish: {e}")
        return {}


def format_post(item: dict) -> str:
    category_raw = str(item.get("category", "general")).lower()
    category_label = CATEGORY_LABELS.get(category_raw, item.get("category", "Xabar"))

    en_title = (item.get("en_title") or item.get("title") or item.get("text") or "").strip()
    source = (item.get("source") or "Yahoo Finance").strip()
    channel = (item.get("channel") or CHANNEL_HANDLE).strip()
    if channel and not channel.startswith("@"):
        channel = f"@{channel}"

    ai_fields = generate_uz_fields_with_gemini(en_title, category_label, source)

    uz_title = (item.get("uz_title") or ai_fields.get("uz_title") or en_title).strip()
    summary = (
        item.get("summary")
        or ai_fields.get("summary")
        or "Bozor ishtirokchilari uchun muhim yangilik."
    ).strip()
    comment = (
        item.get("comment")
        or ai_fields.get("comment")
        or "Risklarni boshqarish va manbani qo'shimcha tekshirish tavsiya etiladi."
    ).strip()

    lines = [
        f"EN: {html.escape(en_title)}",
        "",
        f"UZ: {html.escape(uz_title)}",
        "",
        f"[{html.escape(category_label)}] Qisqacha: {html.escape(summary)}",
        f"Izoh: {html.escape(comment)}",
        "",
        f"Manba: {html.escape(source)}",
        "",
        f"Kanal: {html.escape(channel)}",
    ]
    return "\n".join(lines)


def send_telegram(text: str) -> None:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    resp = requests.post(
        url,
        json={
            "chat_id": CHANNEL_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=20,
    )
    resp.raise_for_status()


def publish_important_alerts(alerts: list[dict]) -> int:
    seen = load_seen()
    sent_count = 0

    for item in alerts:
        if not item.get("important"):
            continue

        fp = make_fingerprint(item["category"], item["key"])
        if fp in seen:
            continue

        try:
            message = format_post(item)
            send_telegram(message)
            seen.add(fp)
            sent_count += 1
        except Exception as e:
            print(f"Xatolik yuz berdi: {e}")

    if sent_count:
        save_seen(seen)
    return sent_count


if __name__ == "__main__":
    sample_alerts = [
        {
            "category": "market",
            "key": "2027-healthcare-crash-test",
            "important": True,
            "en_title": "If a Stock Market Crash Hits in 2027, These Healthcare Stocks Have History on Their Side",
            "uz_title": "Agar 2027-yilda fond bozori qulasa, bu tibbiyot aksiyalari tarixiy sinovdan o'tgan",
            "summary": "Sog'liqni saqlash sektori biznes sikli davomida turg'unlikni saqlab qolishga moyil bo'lib, bozor qulaganda uni xavfsiz boshpana variantiga aylantiradi.",
            "comment": "Inqiroz davrida barqaror daromad olish uchun tibbiyot va farmatsevtika yo'nalishidagi ishonchli kompaniyalar aksiyalarini portfelga kiritish tavsiya etiladi.",
            "source": "Yahoo Finance",
            "channel": "@bbloomberg_uz",
        }
    ]
    count = publish_important_alerts(sample_alerts)
    print(f"Yuborildi: {count} ta yangi xabar.")
