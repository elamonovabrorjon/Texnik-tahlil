from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 1920, 1080
BG_TOP = (11, 18, 33)
BG_BOTTOM = (5, 9, 18)
GRID_COLOR = (30, 58, 95)
CARD_BG = (15, 25, 45)
DIVIDER = (45, 65, 95)

TEXT_WHITE = (245, 248, 255)
TEXT_MUTED = (148, 163, 184)

RED_BAR = (239, 68, 68)
RED_TEXT = (251, 113, 133)
RED_BADGE_BG = (99, 13, 23)
RED_BADGE_BORDER = (190, 18, 60)

GREEN_BAR = (34, 197, 94)
GREEN_TEXT = (74, 222, 128)
GREEN_BADGE_BG = (5, 46, 22)
GREEN_BADGE_BORDER = (22, 101, 52)


def load_font(size, bold=False):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "arialbd.ttf" if bold else "arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def draw_gradient_bg(img):
    draw = ImageDraw.Draw(img)
    for y in range(HEIGHT):
        ratio = y / HEIGHT
        r = int(BG_TOP[0] + ratio * (BG_BOTTOM[0] - BG_TOP[0]))
        g = int(BG_TOP[1] + ratio * (BG_BOTTOM[1] - BG_TOP[1]))
        b = int(BG_TOP[2] + ratio * (BG_BOTTOM[2] - BG_TOP[2]))
        draw.line([(0, y), (WIDTH, y)], fill=(r, g, b))


def format_mln(val):
    sign = "+" if val > 0 else ""
    if abs(val) >= 0.01:
        return f"{sign}{val:,.2f} Mln $"
    return f"{sign}{val:.4f} Mln $"


def generate_infographic(title, subtitle, rows, output_path="sec_insider_infographic.png"):
    img = Image.new("RGB", (WIDTH, HEIGHT))
    draw_gradient_bg(img)
    draw = ImageDraw.Draw(img)

    for x in range(0, WIDTH, 80):
        draw.line([(x, 0), (x, HEIGHT)], fill=GRID_COLOR, width=1)
    for y in range(0, HEIGHT, 80):
        draw.line([(0, y), (WIDTH, y)], fill=GRID_COLOR, width=1)

    font_title = load_font(42, bold=True)
    font_sub = load_font(24)
    font_badge = load_font(20, bold=True)
    font_name = load_font(32, bold=True)
    font_role = load_font(22)
    font_val = load_font(30, bold=True)
    font_footer = load_font(18, bold=True)

    draw.text((60, 50), title, font=font_title, fill=TEXT_WHITE)
    draw.text((60, 110), subtitle, font=font_sub, fill=TEXT_MUTED)

    total_sum = sum(row["amount"] for row in rows)
    badge_text = f"UMUMIY: {format_mln(total_sum)}"
    is_neg = total_sum < 0
    bg_col = RED_BADGE_BG if is_neg else GREEN_BADGE_BG
    border_col = RED_BADGE_BORDER if is_neg else GREEN_BADGE_BORDER
    txt_col = RED_TEXT if is_neg else GREEN_TEXT

    bbox = font_badge.getbbox(badge_text)
    bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
    bx, by = WIDTH - bw - 100, 60
    draw.rounded_rectangle(
        [bx - 20, by - 12, bx + bw + 20, by + bh + 12],
        radius=16,
        fill=bg_col,
        outline=border_col,
        width=3,
    )
    draw.text((bx, by), badge_text, font=font_badge, fill=txt_col)

    table_top = 215
    table_bottom = HEIGHT - 120
    draw.rounded_rectangle(
        [60, table_top, WIDTH - 60, table_bottom],
        radius=20,
        fill=CARD_BG,
        outline=DIVIDER,
        width=2,
    )

    max_abs = max((abs(row["amount"]) for row in rows), default=1)
    max_abs = max(max_abs, 1)
    bar_max_w = 560
    row_h = (table_bottom - table_top - 40) // len(rows) if rows else 100

    for i, row in enumerate(rows):
        cy = table_top + 20 + i * row_h + row_h // 2
        is_sell = row["type"] == "SOTUV"
        s_bg = RED_BADGE_BG if is_sell else GREEN_BADGE_BG
        s_border = RED_BADGE_BORDER if is_sell else GREEN_BADGE_BORDER
        s_txt = RED_TEXT if is_sell else GREEN_TEXT

        draw.rounded_rectangle(
            [100, cy - 22, 220, cy + 22],
            radius=8,
            fill=s_bg,
            outline=s_border,
            width=2,
        )
        draw.text((120, cy - 14), row["type"], font=font_badge, fill=s_txt)

        draw.text((260, cy - 24), row["ticker"], font=font_name, fill=TEXT_WHITE)
        tw = font_name.getbbox(row["ticker"])[2] - font_name.getbbox(row["ticker"])[0]
        draw.text((265 + tw, cy - 12), row["company"], font=font_role, fill=TEXT_MUTED)

        draw.text((650, cy - 22), row["name"], font=font_name, fill=TEXT_WHITE)
        draw.text((650, cy + 12), f"{row['role']} • {row['date']}", font=font_role, fill=TEXT_MUTED)

        bar_w = int((abs(row["amount"]) / max_abs) * bar_max_w)
        bar_col = RED_BAR if is_sell else GREEN_BAR
        draw.rectangle([1200, cy - 8, 1200 + bar_w, cy + 8], fill=bar_col)

        val_str = format_mln(row["amount"])
        val_col = RED_TEXT if is_sell else GREEN_TEXT
        draw.text((1780, cy - 20), val_str, font=font_val, fill=val_col)

        if i < len(rows) - 1:
            draw.line(
                [(100, cy + row_h // 2), (WIDTH - 100, cy + row_h // 2)],
                fill=DIVIDER,
                width=1,
            )

    draw.text((60, HEIGHT - 70), "MARKET INSIGHTS • SEC DATA", font=font_footer, fill=TEXT_MUTED)
    img.save(output_path)
    print(f"Infografika saqlandi: {output_path}")


sample_data = [
    {"type": "SOTUV", "ticker": "#TSLA", "company": "Tesla", "name": "Zhu Xiaotong", "role": "SVP", "date": "2026-12-14", "amount": -12.023046},
    {"type": "SOTUV", "ticker": "#ISRG", "company": "Intuitive Surgical", "name": "Widman Fredrik", "role": "VP Corporate Control", "date": "2026-12-15", "amount": -2.365881},
    {"type": "SOTUV", "ticker": "#CDNS", "company": "Cadence", "name": "Teng Chin-Chi", "role": "SVP", "date": "2026-12-14", "amount": -1.074140},
    {"type": "SOTUV", "ticker": "#NVDA", "company": "NVIDIA", "name": "Teter Timothy S.", "role": "EVP, GC, Sec", "date": "2026-12-14", "amount": -3.915375},
    {"type": "SOTUV", "ticker": "#AVGO", "company": "Broadcom", "name": "Samueli Henry", "role": "Dir", "date": "2026-12-14", "amount": -225.005394},
]

if __name__ == "__main__":
    generate_infographic(
        "YIRIK FONDLAR VA INSAYDERLAR HARAKATI",
        "SEC 13D / 13G • FORM 4",
        sample_data,
    )
import os
import telebot
bot = telebot.TeleBot(os.getenv('TELEGRAM_BOT_TOKEN'))
bot.polling(none_stop=True)