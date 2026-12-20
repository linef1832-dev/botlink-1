"""
🖼️ วาดรูปสรุปนับแชท (ส่งเข้า Telegram แทนข้อความตัวหนังสือ)

ใช้พื้นหลังสำเร็จรูป bot/assets/chatcount_bg.jpg (วาดจาก ChatGPT ไม่มีตัวหนังสือ)
แล้วบอทเขียนหัวข้อ รอบ เวลา และแถวเว็บทับลงไปเองทุกรอบ → ตัวเลขถูกต้องเสมอ
เว็บเยอะเกินกรอบ → ยืดกลางรูปให้สูงขึ้นเอง ไม่ต้องทำพื้นหลังใหม่

render_report_image(round_label, time_text, date_text, items, emojis) → bytes (JPEG)
    items = [(ชื่อเว็บ, จำนวน หรือ None ถ้ายังไม่ตอบ), ...] เรียงตามลำดับเว็บ
"""
from __future__ import annotations

import io
import os
import re

from PIL import Image, ImageDraw, ImageFilter, ImageFont

_HERE = os.path.dirname(os.path.abspath(__file__))
_BOLD = os.path.join(_HERE, "fonts", "Kanit_700Bold.ttf")
_MED = os.path.join(_HERE, "fonts", "Kanit_500Medium.ttf")
_ASSETS = os.path.join(_HERE, "assets")
_BG = os.path.join(_ASSETS, "chatcount_bg.jpg")
_CARD = os.path.join(_ASSETS, "card.png")          # การ์ดแถว (วาดจาก ChatGPT)
_NUMBOX = os.path.join(_ASSETS, "numbox.png")      # กล่องตัวเลข (วาดจาก ChatGPT)

S = 2                                   # วาดชั้นตัวหนังสือใหญ่ 2 เท่าแล้วย่อ → ขอบเนียน

# ตำแหน่งกรอบทองในรูปพื้นหลัง (วัดจากรูป 1536x1024)
BG_W = 1536
FRAME_TOP, FRAME_BOT = 252, 852
STRETCH_Y0, STRETCH_Y1 = 420, 700       # แถบกลางกรอบที่สีเรียบ ใช้ยืดเมื่อเว็บเยอะ
INNER_X0, INNER_X1 = 46, 1490

ROW_H, ROW_GAP = 100, 12
PANEL_PAD_Y = 26
COL_GAP = 30

# พื้นที่ว่างกลางหัวรูป (วัดจากพื้นหลัง: ไอคอนหูฟังซ้าย / ฟองแชทขวา) — ข้อความยาวกว่านี้ → ย่อฟอนต์ลง
TITLE_HALF_W = 440      # หัวข้อ: กว้างได้ ±440px จากกึ่งกลาง
PILLS_HALF_W = 410      # แถวป้าย วันที่|รอบ|เวลา: ±410px (ไอคอนแชทเหลืองซ้ายล่างกินเข้ามามากกว่า)

TITLE = "ตรวจสอบจำนวนแชท"
LINE_LABEL = "ไลน์หลัก"

GOLD = (255, 210, 60)
RED = (214, 18, 32)
INK = (28, 32, 48)

# จุดสี (emoji) → ไฟล์ป้ายเว็บใน assets/badges (วาดจาก ChatGPT) + สีตัวหนังสือ
_EMOJI_BADGE = {
    "🔵": "blue", "⚫": "black", "🟣": "purple", "🟡": "gold", "🔴": "red", "🔘": "silver",
    "🟤": "brown", "⚪": "white", "🩷": "pink", "🟢": "green", "🟠": "orange",
}
_DEFAULT_BADGE = "navy"                    # เว็บที่ไม่มีจุดสี/สีที่ไม่รู้จัก
_DARK_TEXT_BADGES = {"white"}               # ป้ายสีอ่อน → ใช้ตัวหนังสือสีเข้ม


def web_badge(emoji: str) -> str:
    e = (emoji or "").replace("\ufe0f", "").strip()   # ⚪️ มีตัวแปรท้าย → ตัดออกก่อน
    return _EMOJI_BADGE.get(e, _DEFAULT_BADGE)


_cache: dict[str, Image.Image] = {}


def _asset(path: str) -> Image.Image:
    if path not in _cache:
        _cache[path] = Image.open(path).convert("RGBA")
    return _cache[path]


def _slice3(img: Image.Image, w: int, h: int) -> Image.Image:
    """ย่อ/ขยายรูปทรงแคปซูลโดยไม่ให้หัวท้ายเบี้ยว: คงปลายซ้าย-ขวา ยืดเฉพาะตรงกลาง"""
    w, h = int(w), int(h)
    sc = img.resize((max(1, round(img.width * h / img.height)), h), Image.LANCZOS)
    cap = int(h * 0.85)
    if w <= 2 * cap or sc.width <= 2 * cap:
        return sc.resize((w, h), Image.LANCZOS)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(sc.crop((0, 0, cap, h)), (0, 0))
    out.paste(sc.crop((cap, 0, sc.width - cap, h)).resize((w - 2 * cap, h), Image.LANCZOS), (cap, 0))
    out.paste(sc.crop((sc.width - cap, 0, sc.width, h)), (w - cap, 0))
    return out


def _font(path: str, size: float) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, int(size * S))


def _tw(d, text, font) -> float:
    return d.textlength(text, font=font)


def _fit(d, text, path, size, max_w):
    """ย่อฟอนต์จนพอดีความกว้าง (ชื่อเว็บ/ตัวเลขยาว)"""
    f = _font(path, size)
    while _tw(d, text, f) > max_w and size > 16:
        size -= 2
        f = _font(path, size)
    return f


def _fit_text(d, text, path, size, max_w, min_size=20):
    """ย่อฟอนต์ถึง min_size แล้วยังยาวเกิน → ตัดท้ายใส่ … (ใช้กับชื่อ ห้ามใช้กับตัวเลข)"""
    while True:
        f = _font(path, size)
        if _tw(d, text, f) <= max_w or size <= min_size:
            break
        size -= 2
    base = text
    while _tw(d, text, f) > max_w and len(base) > 1:
        base = base[:-1]
        text = base.rstrip() + "…"
    return f, text


_glyph_cache: dict = {}


def _has_glyph(ch: str) -> bool:
    """ฟอนต์ไทยไม่มีตัวนี้ (เช่น emoji) → วาดออกมาเป็นกล่องสี่เหลี่ยม ต้องตัดทิ้ง"""
    if ch not in _glyph_cache:
        def ink(c: str) -> bytes:
            im = Image.new("L", (80, 80), 0)
            ImageDraw.Draw(im).text((20, 10), c, font=_font(_BOLD, 20), fill=255)
            return im.tobytes()
        if "\uffff" not in _glyph_cache:
            _glyph_cache["\uffff"] = ink("\uffff")     # รูปกล่องของตัวที่ฟอนต์ไม่มี
        _glyph_cache[ch] = ch.isspace() or ink(ch) != _glyph_cache["\uffff"]
    return _glyph_cache[ch]


def clean_text(text) -> str:
    """ข้อความจากข้อมูล (ชื่อเว็บ/ชื่อรอบ/วันที่/เวลา): ตัดตัวที่ฟอนต์ไม่มี + ตัวควบคุม + ช่องว่างซ้อน"""
    t = "".join(ch for ch in str(text or "") if ch.isprintable() and _has_glyph(ch))
    return " ".join(t.split())


def _background(rows: int) -> Image.Image:
    bg = Image.open(_BG).convert("RGB")
    if bg.width != BG_W:
        bg = bg.resize((BG_W, round(bg.height * BG_W / bg.width)), Image.LANCZOS)
    need = 2 * PANEL_PAD_Y + rows * ROW_H + (rows - 1) * ROW_GAP
    extra = max(0, need - (FRAME_BOT - FRAME_TOP))
    if not extra:
        return bg
    # ยืดเฉพาะแถบกลางกรอบ (สีเรียบ) ให้สูงขึ้น หัว/ท้ายรูปคงเดิม
    top = bg.crop((0, 0, BG_W, STRETCH_Y0))
    mid = bg.crop((0, STRETCH_Y0, BG_W, STRETCH_Y1)).resize((BG_W, STRETCH_Y1 - STRETCH_Y0 + extra))
    bot = bg.crop((0, STRETCH_Y1, BG_W, bg.height))
    out = Image.new("RGB", (BG_W, bg.height + extra))
    out.paste(top, (0, 0))
    out.paste(mid, (0, STRETCH_Y0))
    out.paste(bot, (0, STRETCH_Y0 + mid.height))
    return out


WHITE_GRAD = ((255, 255, 255), (196, 222, 255))      # ตัวหนังสือขาว ไล่ฟ้าอ่อนด้านล่าง
GOLD_GRAD = ((255, 242, 160), (246, 168, 18))        # ตัวหนังสือทอง ไล่เข้มด้านล่าง


def _grad_text(layer, xy, text, font, grad, stroke=None, anchor="lm"):
    """เขียนตัวหนังสือไล่สีบน→ล่าง + ขอบเข้มบางๆ ให้ดูนูน"""
    if not text.strip():
        return
    d = ImageDraw.Draw(layer)
    sw = 3 * S if stroke else 0
    x0, y0, x1, y1 = (int(v) for v in d.textbbox(xy, text, font=font, anchor=anchor, stroke_width=sw))
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    if stroke:
        d.text(xy, text, font=font, anchor=anchor, fill=stroke + (255,), stroke_width=sw, stroke_fill=stroke + (255,))
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).text((xy[0] - x0, xy[1] - y0), text, font=font, anchor=anchor, fill=255)
    top, bot = grad
    ramp = Image.linear_gradient("L").resize((w, h))
    fill = Image.composite(Image.new("RGBA", (w, h), bot + (255,)), Image.new("RGBA", (w, h), top + (255,)), ramp)
    fill.putalpha(mask)
    layer.alpha_composite(fill, (x0, y0))


def _pill(w: int, h: int) -> Image.Image:
    """ป้ายหัวรูป: น้ำเงินเข้มไล่สี + แสงมันครึ่งบน + ขอบฟ้า"""
    ramp = Image.linear_gradient("L").resize((w, h))
    img = Image.composite(Image.new("RGBA", (w, h), (4, 20, 62, 245)), Image.new("RGBA", (w, h), (22, 64, 140, 245)), ramp)
    shine = Image.new("L", (w, h), 0)
    ImageDraw.Draw(shine).rounded_rectangle((int(h * 0.3), int(h * 0.08), w - int(h * 0.3), int(h * 0.45)),
                                            radius=h // 4, fill=45)
    img = Image.composite(Image.new("RGBA", (w, h), (255, 255, 255, 255)), img, shine)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=h // 2, fill=255)
    img.putalpha(mask)
    ImageDraw.Draw(img).rounded_rectangle((1, 1, w - 2, h - 2), radius=h // 2, outline=(130, 205, 255, 255), width=3 * S)
    return img


def _check_thai_layout() -> None:
    """ไม่มีตัวจัดสระไทย (libraqm + fribidi) → วรรณยุกต์ซ้อนหาย เช่น "ที่" เป็น "ที"
    ยอมล้มเพื่อให้บอทส่งเป็นข้อความแทน ดีกว่าส่งรูปที่ภาษาไทยเพี้ยน"""
    from PIL import features
    if not features.check("raqm"):
        raise RuntimeError("Pillow ไม่มี raqm/fribidi (จัดสระไทยไม่ได้) — ติดตั้ง libfribidi0 ใน Dockerfile")


def render_report_image(round_label: str, time_text: str, date_text: str,
                        items: list[tuple[str, int | None]], emojis: dict | None = None) -> bytes:
    _check_thai_layout()
    emojis = emojis or {}
    round_label, time_text, date_text = clean_text(round_label), clean_text(time_text), clean_text(date_text)
    n = len(items)
    rows = max(1, (n + 1) // 2)
    bg = _background(rows)
    W, H = bg.size

    layer = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    shadow = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    glow_img = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    sd = ImageDraw.Draw(shadow)
    glow = ImageDraw.Draw(glow_img)

    # ---------- หัว: "ตรวจสอบจำนวนแชท กะเช้า" ----------
    words = (round_label or "").split()
    shift = words[0] if words else ""
    rnd = " ".join(words[1:])
    t2 = f" {shift}" if shift else ""
    size = 76
    while True:                                   # ชื่อกะยาว → ย่อหัวข้อ ไม่ให้ทับไอคอน
        f_title = _font(_BOLD, size)
        w1, w2 = _tw(d, TITLE, f_title), _tw(d, t2, f_title)
        if w1 + w2 <= 2 * TITLE_HALF_W * S or size <= 48:
            break
        size -= 2
    base = t2
    while w1 + w2 > 2 * TITLE_HALF_W * S and len(base) > 2:   # ย่อสุดแล้วยังยาว → ตัดชื่อกะใส่ …
        base = base[:-1]
        t2 = base.rstrip() + "…"
        w2 = _tw(d, t2, f_title)
    x0, ty = (W * S - w1 - w2) / 2, 76 * S
    sd.text((x0, ty + 6 * S), TITLE + t2, font=f_title, fill=(0, 0, 0, 200), anchor="lm")
    glow.text((x0, ty), TITLE, font=f_title, fill=(60, 140, 255, 150), anchor="lm")
    glow.text((x0 + w1, ty), t2, font=f_title, fill=(255, 180, 40, 150), anchor="lm")
    _grad_text(layer, (x0, ty), TITLE, f_title, WHITE_GRAD, stroke=(8, 26, 72))
    if t2:
        _grad_text(layer, (x0 + w1, ty), t2, f_title, GOLD_GRAD, stroke=(96, 52, 0))

    # ---------- ป้าย: วันที่ | รอบที่ N | เวลา ----------
    # แต่ละป้าย = รายการ (ข้อความ, ฟอนต์, สีไล่) ต่อกัน
    def build_pills(k: float, rnd_text: str):
        f_lbl_t, f_val_t = _font(_MED, 38 * k), _font(_BOLD, 44 * k)
        m = re.match(r"^(.*?)(\d+)\s*$", rnd_text)
        out = []
        if date_text:
            out.append([(date_text, f_val_t, WHITE_GRAD)])
        if rnd_text:
            out.append([(m.group(1), f_lbl_t, WHITE_GRAD), (m.group(2), f_val_t, GOLD_GRAD)] if m
                       else [(rnd_text, f_val_t, WHITE_GRAD)])
        if time_text:
            out.append([("เวลา ", f_lbl_t, WHITE_GRAD), (f"{time_text} น.", f_val_t, GOLD_GRAD)])
        pad_, gap_ = 30 * S * k, 22 * S * k
        ws = [sum(_tw(d, t, f) for t, f, _ in parts) + 2 * pad_ for parts in out]
        return out, ws, pad_, gap_, sum(ws) + gap_ * (len(out) - 1)

    # ข้อความยาว (เช่น "รอบที่ 2 (สำเนา)") → ย่อทั้งแถวลงทีละนิด · ย่อสุดแล้วยังไม่พอ → ตัดชื่อรอบใส่ …
    limit = 2 * PILLS_HALF_W * S
    k, rnd_fit = 1.0, rnd
    pills, widths, pad, gap, total = build_pills(k, rnd_fit)
    while total > limit and k > 0.62:
        k -= 0.04
        pills, widths, pad, gap, total = build_pills(k, rnd_fit)
    base = rnd
    while total > limit and len(base) > 1:
        base = base[:-1]
        rnd_fit = base.rstrip() + "…"
        pills, widths, pad, gap, total = build_pills(k, rnd_fit)
    px = (W * S - sum(widths) - gap * (len(pills) - 1)) / 2
    py0, py1 = 138 * S, 212 * S
    cy = (py0 + py1) / 2
    for parts, pw in zip(pills, widths):
        sd.rounded_rectangle((px, py0 + 6 * S, px + pw, py1 + 6 * S), radius=37 * S, fill=(0, 0, 0, 150))
        glow.rounded_rectangle((px, py0, px + pw, py1), radius=37 * S, outline=(80, 170, 255, 200), width=6 * S)
        layer.alpha_composite(_pill(int(pw), int(py1 - py0)), (int(px), int(py0)))
        tx = px + pad
        for t, f, g in parts:
            _grad_text(layer, (tx, cy), t, f, g, stroke=(4, 18, 52))
            tx += _tw(d, t, f)
        px += pw + gap

    # ---------- แถวเว็บ ----------
    col_w = (INNER_X1 - INNER_X0 - COL_GAP) / 2
    content_h = rows * ROW_H + (rows - 1) * ROW_GAP
    frame_h = FRAME_BOT - FRAME_TOP + (H - 1024)              # กรอบหลังยืดแล้ว
    y_start = FRAME_TOP + max(PANEL_PAD_Y, (frame_h - content_h) / 2)   # จัดแถวไว้กลางกรอบ
    f_lbl = _font(_MED, 34)
    f_unit = _font(_MED, 30)
    f_miss = _font(_BOLD, 30)
    tag_w, box_w = 228, 196
    card_img = _slice3(_asset(_CARD), col_w * S, ROW_H * S)
    box_img = _slice3(_asset(_NUMBOX), box_w * S, (ROW_H - 18) * S)
    for i, (web, cnt) in enumerate(items):
        col, row = i % 2, i // 2                      # เรียงซ้าย→ขวา ทีละแถว
        x = (INNER_X0 + col * (col_w + COL_GAP)) * S
        y = (y_start + row * (ROW_H + ROW_GAP)) * S
        cw, rh = col_w * S, ROW_H * S

        # การ์ดแถว (มีเงาใต้การ์ด)
        sd.rounded_rectangle((x + 10 * S, y + 10 * S, x + cw - 10 * S, y + rh + 6 * S), radius=rh / 2,
                             fill=(0, 0, 0, 130))
        layer.alpha_composite(card_img, (int(x), int(y)))

        # ป้ายชื่อเว็บ
        badge = web_badge(emojis.get(web, ""))
        fg = INK if badge in _DARK_TEXT_BADGES else (255, 255, 255)
        tx0, ty0 = x + 12 * S, y + 9 * S
        th = rh - 18 * S
        tag = _slice3(_asset(os.path.join(_ASSETS, "badges", f"{badge}.png")), tag_w * S, th)
        layer.alpha_composite(tag, (int(tx0), int(ty0)))
        f_web, web = _fit_text(d, clean_text(web) or "-", _BOLD, 42, (tag_w - 44) * S, min_size=22)
        tcx, tcy = tx0 + tag_w * S / 2, ty0 + th / 2
        d.text((tcx, tcy), web, font=f_web, fill=fg, anchor="mm",
               stroke_width=2 * S if fg != INK else 0, stroke_fill=(0, 0, 0, 90))

        # เส้นคั่น + "ไลน์หลัก"
        lx = tx0 + (tag_w + 20) * S
        d.line((lx, y + 28 * S, lx, y + rh - 28 * S), fill=(120, 140, 190), width=3 * S)
        d.text((lx + 20 * S, y + rh / 2), LINE_LABEL, font=f_lbl, fill=(58, 74, 120), anchor="lm")

        # กล่องจำนวน
        bx0, by0 = x + cw - (box_w + 16) * S, y + 9 * S
        layer.alpha_composite(box_img, (int(bx0), int(by0)))
        bcx, bcy = bx0 + box_img.width / 2, by0 + box_img.height / 2
        if cnt is None:
            d.text((bcx, bcy), "ยังไม่ตอบ", font=f_miss, fill=(196, 96, 0), anchor="mm",
                   stroke_width=2 * S, stroke_fill=(255, 255, 255))
        else:
            num = str(cnt)
            uw = _tw(d, " แชท", f_unit)
            f_num = _fit(d, num, _BOLD, 60, box_img.width - 40 * S - uw)
            nw = _tw(d, num, f_num)
            sx = bcx - (nw + uw) / 2
            sd.text((sx, bcy + 3 * S), num, font=f_num, fill=(120, 0, 20, 150), anchor="lm")
            d.text((sx, bcy), num, font=f_num, fill=RED, anchor="lm",
                   stroke_width=3 * S, stroke_fill=(255, 255, 255))
            d.text((sx + nw, bcy + 4 * S), " แชท", font=f_unit, fill=(70, 70, 100), anchor="lm")

    shadow = shadow.filter(ImageFilter.GaussianBlur(8 * S))
    shadow.alpha_composite(glow_img.filter(ImageFilter.GaussianBlur(10 * S)))
    shadow.alpha_composite(layer)
    over = shadow.resize((W, H), Image.LANCZOS)
    out = bg.convert("RGBA")
    out.alpha_composite(over)
    buf = io.BytesIO()
    out.convert("RGB").save(buf, "JPEG", quality=92)
    return buf.getvalue()
