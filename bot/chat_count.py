"""
📊 นับแชท

การไหลของงาน
    1. K36 (แท็บ "นับแชท" หน้า Discord) ตั้งรอบเวลา + ติ๊กห้อง + เลือกเว็บ + ตั้งแพทเทิร์นข้อความ
       → ตาราง chatcount_schedules
    2. ถึงเวลา บอทสร้างรอบใน chatcount_rounds แล้วส่งข้อความคำถามเข้าทุกห้องที่ติ๊ก
       (กด "ส่งเลยตอนนี้" ในเว็บ = เว็บสร้างรอบเอง แล้วบอทส่งให้ภายในไม่กี่วินาที)
    3. พนักงานรีพลายข้อความคำถาม เช่น "MK8 15 JL69 3" → บอทแยกชื่อเว็บ+ตัวเลข เก็บลง chatcount_answers
       - ชื่อเว็บต้องตรงทุกตัวอักษร (รวมตัวพิมพ์ใหญ่/เล็ก) ถ้ามีชื่อไหนผิด → ไม่รับทั้งข้อความ แจ้งให้พิมพ์ใหม่
       - ไม่ผูกเว็บกับห้อง (เว็บย้ายห้องได้ทุกวัน) — นับความครบจาก "เว็บ"
       - ห้องเดิมตอบซ้ำ = แก้ค่า (ใช้อันล่าสุด)
       - เว็บเดียวกันถูกตอบจาก 2 ห้อง = ตอบซ้อน → รอแอดมินเลือกค่าที่ถูกในเว็บ
    4. ครบทุกเว็บ (หรือแอดมินกด "ส่งเท่าที่มี") → จัดข้อความตามแพทเทิร์น
       → ส่งเข้ากลุ่ม Telegram ผ่านบัญชี Telethon ตัวเดียวกับที่บอทใช้ดักเช็คอินอยู่แล้ว
    5. ส่ง Telegram สำเร็จ → ลบข้อความคำถาม + รีพลายของพนักงาน + ข้อความตอบกลับของบอท ออกจากห้อง Discord
       (บอทต้องมีสิทธิ์ Manage Messages ในห้อง ไม่งั้นลบได้แค่ข้อความของบอทเอง)
"""
from __future__ import annotations

import asyncio
import base64
import difflib
import io
import json
import logging
import re
import time as time_module
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Awaitable, Callable

import discord

logger = logging.getLogger("bot.chatcount")

TH_TZ = timezone(timedelta(hours=7))   # โซนเวลาไทย — main.py import จากที่นี่ (ประกาศที่เดียว)
SETTINGS_TABLE = "chatcount_settings"
SCHEDULES_TABLE = "chatcount_schedules"
ROUNDS_TABLE = "chatcount_rounds"
ANSWERS_TABLE = "chatcount_answers"
PREVIEW_TABLE = "chatcount_preview"   # รูปตัวอย่างล่าสุด 2 แถว (full/partial) เขียนทับ — หน้าแก้ไขรอบเวลา K36 ใช้แสดง
PREVIEW_RETRY = 600                   # วาด/บันทึกตัวอย่างไม่ได้ → รอ 10 นาทีค่อยลองใหม่
PREVIEW_WIDTH = 720
# ส่ง Telegram ไม่ได้เพราะยังไม่มีปลายทาง/ยังไม่เชื่อมต่อ → ส่งข้อความแทนก็ไม่ได้เหมือนกัน ไม่ต้องลองซ้ำ
_NO_TARGET_ERRORS = ("Telegram ยังไม่เชื่อมต่อ", "ยังไม่ได้เลือกกลุ่ม Telegram", "บัญชี Telegram นี้ไม่ได้อยู่ในกลุ่ม")

SYNC_INTERVAL = 15            # วินาที
FIRE_WINDOW = 10 * 60         # ถ้าบอทเพิ่งรีสตาร์ท ยังยิงรอบที่เลยเวลามาไม่เกิน 10 นาทีให้
CHANNEL_PUBLISH_EVERY = 300   # ส่งรายชื่อห้อง Discord ให้เว็บทุก 5 นาที (+ ส่งทันทีเมื่อมีห้องเพิ่ม/ลบ/เปลี่ยนชื่อ)
TG_GROUPS_PUBLISH_EVERY = 120 # ส่งรายชื่อกลุ่ม Telegram ที่บัญชีอยู่ให้เว็บทุก 2 นาที
ROUND_LOOKBACK_DAYS = 2       # รอบที่ยังเปิดอยู่ ย้อนหลังกี่วันที่ยังรับรีพลาย

DEFAULT_ASK = (
    "📊 **นับแชท {รอบ}** · {วันที่}\n"
    "รีพลายข้อความนี้ บอกชื่อเว็บ + จำนวนแชท\n"
    "ตัวอย่าง: `MK8 15`  `JL69 3`"
)
DEFAULT_REPORT = "ตรวจสอบจำนวนแชท{รอบ}\nเวลา {เวลา} น\n\n{รายการ}"
DEFAULT_LINE = "{สี}เว็บ {เว็บ}{สี}\nไลน์หลัก {จำนวน} แชท\n"
DEFAULT_MISSING = "{สี}เว็บ {เว็บ}{สี}\nไลน์หลัก ยังไม่ตอบ\n"

MessageableChannel = (discord.TextChannel, discord.VoiceChannel, discord.Thread)

# หัวข้อความที่บอทใช้ตอบรีพลายนับแชท (ใช้หาข้อความตอบกลับที่ข้อความต้นฉบับถูกลบไปแล้ว ตอนเก็บกวาด)
_BOT_REPLY_PREFIXES = (
    "✅ รับแล้ว", "❌ ชื่อเว็บไม่ถูกต้อง", "⚠️ ไม่เจอชื่อเว็บ", "⚠️ ไม่ได้อยู่ในรอบนี้",
    "❌ บันทึกไม่สำเร็จ", "ℹ️ รอบนี้",
)

# รูปแบบคำตอบ "ชื่อเว็บ + ตัวเลข": "MK8 15", "MK8:15", "MK8 = 15", "MK8 แชท 15", "MK8 15แชท", "J-88 15"
# ชื่อเว็บไม่ได้เดาจากรูปแบบแล้ว — เอารายชื่อเว็บจริงจาก K36 (ตั้งค่าระบบ → รายการเว็บ) มาหาในข้อความตรงๆ
# ชื่อจะเป็นแบบไหนก็ได้ (มีขีด / จุด / ขึ้นต้นด้วยตัวเลข) แต่ต้องพิมพ์ตรงทุกตัวอักษร รวมตัวพิมพ์ใหญ่/เล็ก
_NUM_AFTER_NAME = re.compile(r"\s*(?:[:=\-–]\s*)?(?:แชท|chat|Chat|CHAT)?\s*(?:[:=\-–]\s*)?(\d{1,5})")
# คำที่ "ติดกัน" เป็นก้อนเดียว (ใช้หาคำที่พิมพ์ชื่อเว็บผิด) — อักษรอังกฤษ/ตัวเลข/ขีด/จุด/ขีดล่าง
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*")
_WORD_NUM_GLUED = re.compile(r"^(.*[A-Za-z].*?)[-–](\d{1,5})$")   # "mk8-15" = ชื่อ mk8 + 15


def _is_name_char(c: str) -> bool:
    """ตัวอักษรที่ถือว่าเป็นส่วนหนึ่งของชื่อเว็บ (ใช้ดูว่าชื่อที่เจอ ไม่ได้เป็นแค่ท่อนหนึ่งของคำที่ยาวกว่า)"""
    return c.isascii() and (c.isalnum() or c in "_.")
_IGNORE_WORDS = {"chat"}   # คำที่ไม่ใช่ชื่อเว็บ เช่น "chat 15"


# ----------------------------------------------------------------------
# ตัวช่วยที่ใช้ร่วมกับ main.py
# ----------------------------------------------------------------------
_background_tasks: set[asyncio.Task] = set()


def spawn(coro) -> asyncio.Task:
    """asyncio.create_task แบบเก็บ reference ไว้ กัน task ถูก garbage collect กลางทาง"""
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


_BULK_DELETE_MAX_AGE = timedelta(days=13, hours=12)   # Discord ให้ bulk delete ได้เฉพาะข้อความอายุไม่เกิน 14 วัน


async def delete_messages_safely(ch, items) -> int:
    """ลบข้อความหลายอันในห้องเดียว คืนจำนวนที่ลบได้

    items = discord.Message หรือ discord.Object หรือ id (int) ปนกันได้
    ข้อความใหม่กว่า 14 วัน → bulk delete ครั้งละ 100 / เก่ากว่า หรือไม่มีสิทธิ์ Manage Messages → ลบทีละข้อความ
    (ข้อความของบอทเองลบได้เสมอ)"""
    ids: list[int] = []
    for x in items or []:
        try:
            i = int(getattr(x, "id", x))
        except (TypeError, ValueError):
            continue
        if i not in ids:
            ids.append(i)
    if not ids:
        return 0

    cut = datetime.now(timezone.utc) - _BULK_DELETE_MAX_AGE
    recent = [i for i in ids if discord.utils.snowflake_time(i) > cut]
    one_by_one = [i for i in ids if discord.utils.snowflake_time(i) <= cut]
    name = getattr(ch, "name", "")

    deleted = 0
    for k in range(0, len(recent), 100):                  # bulk delete ได้ครั้งละไม่เกิน 100
        chunk = recent[k:k + 100]
        try:
            await ch.delete_messages([discord.Object(id=i) for i in chunk])
            deleted += len(chunk)
            continue
        except discord.Forbidden:
            logger.warning(f"บอทไม่มีสิทธิ์ Manage Messages ใน #{name} → ลบได้เฉพาะข้อความของบอท")
        except discord.HTTPException as e:
            logger.warning(f"bulk delete ใน #{name} ไม่สำเร็จ ({e}) → ลบทีละข้อความ")
        one_by_one.extend(chunk)
    for i in one_by_one:
        try:
            await ch.get_partial_message(i).delete()
            deleted += 1
        except Exception:
            pass
    return deleted


# ----------------------------------------------------------------------
# ฟังก์ชันล้วน (ไม่ยุ่งกับ Discord/DB) — ทดสอบแยกได้
# ----------------------------------------------------------------------
def team_list_names(raw) -> list[str]:
    """รายชื่อเว็บจาก K36 → ตั้งค่าระบบ → รายการเว็บ (settings.team_list = JSON [{name, system, aliases}])
    อ่านไม่ได้ / ว่าง → [] (ให้ผู้เรียกใช้รายชื่อสำรอง)"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else None
        except ValueError:
            raw = None
    if not isinstance(raw, list):
        return []
    return web_name_list(raw)


def merge_team_emojis(team_raw, cc_webs) -> list[dict]:
    """จุดสีประจำเว็บ [{name, emoji}] — ตั้งค่าระบบ → รายการเว็บ (team_list[].emoji) ก่อน
    เว็บที่ยังไม่มีช่อง emoji ในรายการเว็บ (ยังไม่เคยตั้งที่นั่น) → ใช้ค่าเดิมจากหน้านับแชท (chatcount_settings.webs)
    emoji = "" แปลว่าตั้งใจไม่ใส่สี"""
    out: list[dict] = []
    for w in cc_webs or []:
        if isinstance(w, dict) and str(w.get("name") or "").strip():
            out.append({"name": str(w["name"]).strip(), "emoji": str(w.get("emoji") or "").strip()})
    if isinstance(team_raw, str):
        try:
            team_raw = json.loads(team_raw) if team_raw.strip() else None
        except ValueError:
            team_raw = None
    for t in team_raw if isinstance(team_raw, list) else []:
        if not isinstance(t, dict) or t.get("emoji") is None:
            continue
        name = str(t.get("name") or "").strip()
        if not name:
            continue
        emo = str(t.get("emoji") or "").strip()
        hit = next((x for x in out if x["name"].lower() == name.lower()), None)
        if hit:
            hit["name"], hit["emoji"] = name, emo
        else:
            out.append({"name": name, "emoji": emo})
    return out


def web_name_list(webs: list) -> list[str]:
    out = []
    for w in webs or []:
        name = str((w.get("name") if isinstance(w, dict) else w) or "").strip()
        if name and name not in out:
            out.append(name)
    return out


def parse_reply(text: str, web_names: list[str]) -> tuple[dict[str, int], list[tuple[str, str | None]]]:
    """แยก "ชื่อเว็บ ตัวเลข" ออกจากข้อความรีพลาย — ชื่อต้องตรงทุกตัวอักษร

    คืน (found {ชื่อเว็บ: จำนวน}, invalid [(คำที่พิมพ์มา, ชื่อที่น่าจะหมายถึง หรือ None)])
    """
    text = text or ""
    found: dict[str, int] = {}
    invalid: list[tuple[str, str | None]] = []
    names = sorted({n for n in web_names if n}, key=len, reverse=True)   # ยาวก่อน: K188 ต้องถูกลองก่อน K18
    by_lower = {n.lower(): n for n in web_names if n}

    # 1) หาชื่อเว็บจริง (ตรงทุกตัวอักษร) ที่ตามด้วยตัวเลข — ไล่จากซ้ายไปขวา
    used = [False] * len(text)                     # ตัวอักษรที่ถูกใช้เป็นคำตอบที่ถูกต้องแล้ว
    i = 0
    while i < len(text):
        prev = text[i - 1] if i else ""
        if prev and (_is_name_char(prev) or prev in "-–"):
            i += 1                                 # อยู่กลางคำ → ไม่ใช่จุดเริ่มชื่อ
            continue
        hit = None
        for n in names:
            if not text.startswith(n, i):
                continue
            end = i + len(n)
            if end < len(text) and _is_name_char(text[end]):
                continue                           # เป็นแค่ท่อนหน้าของคำที่ยาวกว่า เช่น K18 ใน K188X
            m = _NUM_AFTER_NAME.match(text, end)
            if m:
                hit = (n, int(m.group(1)), m.end())
                break
        if hit:
            n, num, stop = hit
            found[n] = num                         # ชื่อเดิมซ้ำในข้อความเดียว → ใช้ตัวหลังสุด
            for k in range(i, stop):
                used[k] = True
            i = stop
        else:
            i += 1

    # 2) ส่วนที่เหลือ: คำที่ตามด้วยตัวเลข แต่ไม่ตรงกับชื่อเว็บไหนเลย = พิมพ์ชื่อผิด
    rest = "".join(" " if used[k] else c for k, c in enumerate(text))
    for w in _WORD_RE.finditer(rest):
        token, start = w.group(0), w.start()
        if start and rest[start - 1] in "-–":
            continue
        if not _NUM_AFTER_NAME.match(rest, w.end()):
            glued = _WORD_NUM_GLUED.match(token)
            if not glued:
                continue                           # ไม่มีตัวเลขตาม → ไม่ใช่คำตอบ (ข้อความทั่วไป)
            token = glued.group(1)                 # "mk8-15" → ชื่อ "mk8"
        if not any(c.isalpha() for c in token) or token.lower() in _IGNORE_WORDS:
            continue                               # ตัวเลขล้วน / คำว่า chat → ไม่ใช่ชื่อเว็บ
        guess = by_lower.get(token.lower())
        if not guess:
            close = difflib.get_close_matches(token.upper(), [n.upper() for n in web_names if n], n=1, cutoff=0.6)
            guess = by_lower.get(close[0].lower()) if close else None
        if all(t != token for t, _ in invalid):
            invalid.append((token, guess))
    return found, invalid


def web_emoji_map(webs: list) -> dict[str, str]:
    """{ชื่อเว็บ: อีโมจิประจำเว็บ} ใช้แทน {สี} ในแพทเทิร์น"""
    out = {}
    for w in webs or []:
        if isinstance(w, dict) and w.get("name"):
            out[str(w["name"]).strip()] = str(w.get("emoji") or "").strip()
    return out


def thai_time(t) -> str:
    """'12:00' → '12.00' (รูปแบบเวลาแบบไทย)"""
    return str(t or "").replace(":", ".")


def render(template: str, values: dict) -> str:
    out = template or ""
    for k, v in values.items():
        out = out.replace("{" + k + "}", str(v))
    return out


def thai_date(d) -> str:
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return f"{d.day:02d}/{d.month:02d}/{d.year + 543}"


def evaluate_round(rnd: dict, answers: list[dict]) -> dict:
    """คำนวณสถานะรอบจากคำตอบทั้งหมด

    คืน {values: {เว็บ: answer}, conflicts: {เว็บ: [answer,...]}, missing: [เว็บ], complete: bool}
    """
    latest: dict[tuple[str, str], dict] = {}
    for a in sorted(answers, key=lambda x: (str(x.get("created_at") or ""), int(x.get("id") or 0))):
        latest[(a["web"], str(a.get("channel_id") or ""))] = a   # ห้องเดิมตอบซ้ำ → ใช้อันล่าสุด

    per_web: dict[str, list[dict]] = defaultdict(list)
    for (web, _ch), a in latest.items():
        per_web[web].append(a)

    resolved = rnd.get("resolved") or {}
    values: dict[str, dict] = {}
    conflicts: dict[str, list[dict]] = {}
    for web, lst in per_web.items():
        if len(lst) == 1:
            values[web] = lst[0]
            continue
        pick = next((a for a in lst if str(a.get("channel_id")) == str(resolved.get(web))), None)
        if pick:
            values[web] = pick
        else:
            conflicts[web] = lst

    expected = list(rnd.get("expected_webs") or [])
    missing = [w for w in expected if w not in values and w not in conflicts]
    complete = bool(expected) and not missing and not any(w in conflicts for w in expected)
    return {"values": values, "conflicts": conflicts, "missing": missing, "complete": complete}


def report_answers(rnd: dict, ev: dict, force: bool) -> list[tuple[str, dict | None]]:
    """[(เว็บ, คำตอบที่ใช้ หรือ None ถ้ายังไม่ตอบ)] ตามลำดับเว็บ — ใช้ร่วมกันทั้งข้อความและรูป"""
    out = []
    for web in rnd.get("expected_webs") or []:
        a = ev["values"].get(web)
        if a is None and force and web in ev["conflicts"]:
            # ส่งเท่าที่มีทั้งที่ยังตอบซ้อน → ใช้คำตอบล่าสุด
            a = max(ev["conflicts"][web], key=lambda x: str(x.get("created_at") or ""))
        out.append((web, a))
    return out


def build_report(rnd: dict, ev: dict, force: bool, emojis: dict | None = None) -> str:
    emojis = emojis or {}
    expected = list(rnd.get("expected_webs") or [])
    line_t = rnd.get("line_template") or DEFAULT_LINE
    miss_t = rnd.get("missing_template") or DEFAULT_MISSING

    lines: list[str] = []
    total = 0
    answered = 0
    still_missing: list[str] = []
    for web, a in report_answers(rnd, ev, force):
        if a is not None:
            cnt = int(a.get("count") or 0)
            total += cnt
            answered += 1
            lines.append(render(line_t, {
                "เว็บ": web,
                "สี": emojis.get(web, ""),
                "จำนวน": cnt,
                "ห้อง": a.get("channel_name") or "",
                "ผู้ตอบ": a.get("staff_name") or a.get("discord_name") or "",
            }))
        else:
            still_missing.append(web)
            if miss_t.strip():
                lines.append(render(miss_t, {"เว็บ": web, "สี": emojis.get(web, "")}))

    return render(rnd.get("report_template") or DEFAULT_REPORT, {
        "วันที่": thai_date(rnd["round_date"]),
        "รอบ": rnd.get("label") or rnd.get("round_time") or "",
        "เวลา": thai_time(rnd.get("round_time")),
        "รายการ": "\n".join(lines),
        "รวม": total,
        "ตอบแล้ว": answered,
        "ทั้งหมด": len(expected),
        "ยังไม่ตอบ": ", ".join(still_missing) or "-",
    }).strip()


def build_report_image(rnd: dict, ev: dict, force: bool, emojis: dict | None = None) -> bytes:
    """รูปสรุป (JPEG) — ตัวเลขชุดเดียวกับ build_report"""
    from chat_image import render_report_image   # import ตอนใช้: Pillow มีปัญหา → ล้มแค่รูป ข้อความยังส่งได้
    items = [(web, None if a is None else int(a.get("count") or 0)) for web, a in report_answers(rnd, ev, force)]
    return render_report_image(
        rnd.get("label") or rnd.get("round_time") or "",
        thai_time(rnd.get("round_time")),
        thai_date(rnd["round_date"]),
        items,
        emojis,
    )


PREVIEW_COUNTS = (2, 0, 9, 3, 7, 1, 0, 4, 5, 3)   # เลขสมมติชุดเดียวกับตัวอย่างข้อความใน K36


def build_preview_images(names: list[str], emojis: dict, day: date) -> dict[str, bytes]:
    """รูปตัวอย่าง 2 แบบ: full = ตอบครบ · partial = ส่งเท่าที่มี (2 เว็บท้ายยังไม่ตอบ) — เหมือนพรีวิวข้อความใน K36"""
    from PIL import Image
    from chat_image import render_report_image
    out = {}
    for mode in ("full", "partial"):
        miss = set(names[-2:]) if mode == "partial" else set()
        items = [(w, None if w in miss else PREVIEW_COUNTS[i % len(PREVIEW_COUNTS)]) for i, w in enumerate(names)]
        raw = render_report_image("กะเช้า รอบที่ 1", "12.00", thai_date(day), items, emojis)
        im = Image.open(io.BytesIO(raw))
        im = im.resize((PREVIEW_WIDTH, round(im.height * PREVIEW_WIDTH / im.width)), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=82)
        out[mode] = buf.getvalue()
    return out


SEND_MODES = ("image", "image_text", "text")      # รูป / รูป+ข้อความ / ข้อความ (ตั้งในหน้าแก้ไขรอบเวลา K36)
CAPTION_MAX = 1024                                # Telegram จำกัดข้อความใต้รูป


def normalize_send_mode(v) -> str:
    return v if v in SEND_MODES else "image"


def build_ask(rnd: dict) -> str:
    return render(rnd.get("ask_template") or DEFAULT_ASK, {
        "รอบ": rnd.get("label") or rnd.get("round_time") or "",
        "วันที่": thai_date(rnd["round_date"]),
        "เวลา": thai_time(rnd.get("round_time")),
        "เว็บทั้งหมด": ", ".join(rnd.get("expected_webs") or []),
    }).strip()[:1900]


# ----------------------------------------------------------------------
# ตัวจัดการหลัก
# ----------------------------------------------------------------------
class ChatCount:
    def __init__(
        self,
        bot: discord.Client,
        supabase,
        get_employees: Callable[[], dict],
        get_tg_client: Callable[[], object | None],
        norm_chat_id: Callable[[object], str],
        load_employees: Callable[[], Awaitable[None]] | None = None,
        find_staff_name: Callable[[object], str | None] | None = None,
    ):
        self.bot = bot
        self.db = supabase
        self.get_employees = get_employees
        self.get_tg_client = get_tg_client
        self.norm_chat_id = norm_chat_id
        self.load_employees = load_employees
        self.find_staff_name = find_staff_name

        self.webs: list = []
        self.web_names: list[str] = []
        self.color_webs: list[dict] = []          # [{name, emoji}] จุดสีที่ใช้แทน {สี} ในรายงาน
        self.rounds: dict[int, dict] = {}
        self.msg_map: dict[int, int] = {}          # message_id คำถาม + สายรีพลาย → round_id
        # [FIX] สายรีพลาย (คำตอบพนักงาน / ข้อความ ✅ ของบอท) เก็บแยกไว้ ไม่ให้หายตอนสร้าง msg_map ใหม่ทุก 15 วิ
        self._chain_map: dict[int, int] = {}
        # [FIX] รอบที่ส่ง Telegram สำเร็จแล้ว (กันส่งซ้ำ ถ้าบันทึกสถานะลง DB ไม่สำเร็จ)
        self._sent_rounds: dict[int, str] = {}    # round_id → ข้อความสรุปที่ส่งไปแล้ว
        self._fired: set[tuple[int, str]] = set()  # (schedule_id, วันที่) ที่สร้างรอบแล้ว
        self._send_lock = asyncio.Lock()
        self._caught_up: set[int] = set()          # รอบที่ไล่เก็บรีพลายตกหล่นแล้ว (ทำครั้งเดียวต่อการเปิดบอท)
        self._last_channel_publish = 0.0
        self._last_tg_publish = 0.0
        self._last_tg_groups: list = []
        self._publish_lock = asyncio.Lock()
        self._last_channels: list = []
        self._tg_cache: dict[str, object] = {}
        self._tg_cache_owner = None
        self._preview_sig: str | None = None        # ชุดเว็บ+สี+วันที่ ที่วาดตัวอย่างไปแล้ว
        self._preview_task: asyncio.Task | None = None
        self._preview_retry_at = 0.0

    # ---------------- ตัวช่วย ----------------
    async def _db(self, fn):
        """supabase เป็นแบบ sync → รันใน thread แยก กันบอท Discord ค้าง"""
        return await asyncio.to_thread(fn)

    def _resolve_channel(self, channel_id):
        try:
            ch = self.bot.get_channel(int(str(channel_id).strip()))
        except (TypeError, ValueError):
            return None
        return ch if isinstance(ch, MessageableChannel) else None

    def _staff_name(self, discord_id) -> str | None:
        if self.find_staff_name is not None:
            return self.find_staff_name(discord_id)   # ใช้ดัชนีของ main.py (ไม่ต้องวนหาทุกครั้ง)
        did = str(discord_id)
        for emp in (self.get_employees() or {}).values():
            if str(emp.get("discord_id")) == did:
                return emp.get("name")
        return None

    async def _update_round(self, rid: int, patch: dict) -> bool:
        try:
            await self._db(lambda: self.db.from_(ROUNDS_TABLE).update(patch).eq("id", rid).execute())
            return True
        except Exception as e:
            logger.error(f"[CHATCOUNT] update round {rid} error: {e}")
            return False

    def _remember(self, message_id, rid: int) -> None:
        """จำว่าข้อความนี้อยู่ในสายรีพลายของรอบไหน (อยู่รอดข้ามการสร้าง msg_map ใหม่)"""
        mid = int(message_id)
        self._chain_map[mid] = rid
        self.msg_map[mid] = rid

    async def _fetch_answers(self, rid: int) -> list[dict]:
        res = await self._db(lambda: self.db.from_(ANSWERS_TABLE).select("*").eq("round_id", rid)
                             .order("created_at").execute())
        return res.data or []

    async def _reply_chain(self, ch, qid: int, limit: int | None,
                           accept: Callable[[discord.Message], bool] | None = None,
                           extra: Callable[[discord.Message, int], bool] | None = None,
                           out: list | None = None) -> list[discord.Message]:
        """ไล่ข้อความหลังคำถาม เก็บทุกข้อความที่ "รีพลายต่อกันเป็นสาย" จากคำถาม (ใช้ร่วมกันระหว่าง catch-up กับเก็บกวาด)
            accept(m)      = เงื่อนไขเพิ่มว่าข้อความในสายนี้นับไหม
            extra(m, ref)  = เก็บข้อความที่ไม่ได้อยู่ในสายด้วย ถ้าเงื่อนไขนี้จริง
            out            = ส่ง list มาเอง ถ้าอยากได้ข้อความที่เก็บได้ก่อนเจอ error ด้วย
        error อ่านห้องไม่ได้ (Forbidden/HTTPException) ส่งต่อให้ผู้เรียกจัดการ"""
        chain: set[int] = {qid}
        if out is None:
            out = []
        async for m in ch.history(after=discord.Object(id=qid), limit=limit, oldest_first=True):
            ref = m.reference.message_id if m.reference else None
            if ref is None:
                continue
            if (ref in chain and (accept is None or accept(m))) or (extra is not None and extra(m, ref)):
                chain.add(m.id)
                out.append(m)
        return out

    # ---------------- ลูปหลัก ----------------
    async def run(self) -> None:
        if hasattr(self.bot, "wait_until_ready_event"):
            await self.bot.wait_until_ready_event()
        else:
            await self.bot.wait_until_ready()
        logger.info(f"[CHATCOUNT] เริ่มทำงาน (เช็คทุก {SYNC_INTERVAL} วินาที)")
        while True:
            try:
                await self.sync_once()
            except Exception as e:
                logger.error(f"[CHATCOUNT] sync error: {e}")
            await asyncio.sleep(SYNC_INTERVAL)

    async def sync_once(self) -> None:
        if self.load_employees and not self.get_employees():
            await self.load_employees()

        # สีเว็บ ({สี} ในรายงาน) → หน้านับแชท → แท็บเว็บ (chatcount_settings.webs) เหมือนเดิม
        res = await self._db(lambda: self.db.from_(SETTINGS_TABLE).select("webs").eq("id", 1).execute())
        self.webs = (res.data or [{}])[0].get("webs") or []
        # รายชื่อเว็บ → ตั้งค่าระบบ → รายการเว็บ (settings.team_list) ตัวจริงที่เดียวกับหน้าเว็บ K36
        # (ไม่พึ่งสำเนาในหน้านับแชท ที่อาจคัดลอกไม่สำเร็จ) — อ่านไม่ได้/ว่าง → ใช้รายชื่อจากหน้านับแชทแทน
        names: list[str] = []
        team_raw = None
        try:
            tl = await self._db(lambda: self.db.from_("settings").select("value").eq("key", "team_list").execute())
            team_raw = ((tl.data or [{}])[0] or {}).get("value")
            names = team_list_names(team_raw)
        except Exception as e:
            logger.warning(f"[CHATCOUNT] อ่านรายการเว็บจากตั้งค่าระบบไม่ได้ ({e}) → ใช้รายชื่อจากหน้านับแชท")
        if not names:
            names = web_name_list(self.webs)
        if names != self.web_names:
            logger.info(f"[CHATCOUNT] รายชื่อเว็บ ({len(names)}): {', '.join(names)}")
        self.web_names = names
        # จุดสี {สี}: ตั้งค่าระบบ → รายการเว็บ ก่อน · ยังไม่เคยตั้งที่นั่น → ค่าเดิมในหน้านับแชท
        self.color_webs = merge_team_emojis(team_raw, self.webs)
        self._maybe_preview()

        if time_module.time() - self._last_channel_publish > CHANNEL_PUBLISH_EVERY:
            await self.publish_channels()
        if time_module.time() - self._last_tg_publish > TG_GROUPS_PUBLISH_EVERY:
            await self.publish_tg_groups()

        await self._schedule_tick()

        since = (datetime.now(TH_TZ).date() - timedelta(days=ROUND_LOOKBACK_DAYS)).isoformat()
        res = await self._db(lambda: self.db.from_(ROUNDS_TABLE).select("*").eq("status", "open")
                             .gte("round_date", since).execute())
        rows = res.data or []
        self.rounds = {int(r["id"]): r for r in rows}
        self._rebuild_msg_map()

        for r in rows:
            if not r.get("posted"):
                await self._post_round(r)
        for r in rows:
            if r.get("posted") and int(r["id"]) not in self._caught_up:
                self._caught_up.add(int(r["id"]))
                try:
                    await self._catch_up(r)
                except Exception as e:
                    logger.error(f"[CHATCOUNT] catch-up round {r.get('id')} error: {e}")
        for r in rows:
            if r.get("posted"):
                await self.evaluate_and_send(int(r["id"]))

    def _rebuild_msg_map(self) -> None:
        # ทิ้งสายรีพลายของรอบที่ปิดไปแล้ว (กันหน่วยความจำโต) เก็บของรอบที่ยังเปิด
        self._chain_map = {mid: rid for mid, rid in self._chain_map.items() if rid in self.rounds}
        m: dict[int, int] = dict(self._chain_map)
        for rid, r in self.rounds.items():
            for msg in r.get("messages") or []:
                try:
                    m[int(msg["message_id"])] = rid
                except (KeyError, TypeError, ValueError):
                    pass
        self.msg_map = m

    def request_channel_publish(self) -> None:
        """เรียกจาก event ของ Discord ตอนมีห้องเพิ่ม/ลบ/เปลี่ยนชื่อ → ส่งรายชื่อใหม่ให้เว็บทันที"""
        spawn(self.publish_channels())

    async def publish_channels(self) -> None:
        async with self._publish_lock:
            await self._publish_channels()

    async def _publish_channels(self) -> None:
        """ส่งรายชื่อห้อง Discord ไปให้หน้าเว็บใช้ทำช่องติ๊ก"""
        chans = []
        for g in self.bot.guilds:
            for ch in g.channels:
                if not isinstance(ch, (discord.TextChannel, discord.VoiceChannel)):
                    continue
                cat = ch.category
                chans.append({
                    "id": str(ch.id),
                    "name": ch.name,
                    "type": "voice" if isinstance(ch, discord.VoiceChannel) else "text",
                    "category": cat.name if cat else "",
                    "cat_pos": cat.position if cat else -1,
                    "pos": ch.position,
                    "guild": g.name,
                })
        chans.sort(key=lambda c: (c["guild"], c["cat_pos"], c["type"] == "voice", c["pos"]))
        self._last_channel_publish = time_module.time()
        if chans == self._last_channels:
            return
        try:
            now = datetime.now(timezone.utc).isoformat()
            await self._db(lambda: self.db.from_(SETTINGS_TABLE)
                           .update({"channels": chans, "channels_updated_at": now}).eq("id", 1).execute())
            self._last_channels = chans
            logger.info(f"[CHATCOUNT] อัปเดตรายชื่อห้อง {len(chans)} ห้อง")
        except Exception as e:
            logger.error(f"[CHATCOUNT] publish channels error: {e}")

    async def publish_tg_groups(self) -> None:
        """ส่งรายชื่อกลุ่ม Telegram ทั้งหมดที่บัญชี Telethon อยู่ ไปให้หน้าเว็บเลือกปลายทาง"""
        client = self.get_tg_client()
        if client is None:
            return                      # Telegram ยังไม่ต่อ → ลองใหม่รอบหน้า
        self._last_tg_publish = time_module.time()
        groups = []
        try:
            if self._tg_cache_owner is not client:
                self._tg_cache, self._tg_cache_owner = {}, client
            async for d in client.iter_dialogs():
                self._tg_cache[self.norm_chat_id(d.id)] = d.entity     # ใช้ส่งข้อความได้เลยไม่ต้องค้นซ้ำ
                if d.is_group:
                    groups.append({"id": str(d.id), "name": d.name or str(d.id)})
        except Exception as e:
            logger.error(f"[CHATCOUNT] read telegram dialogs error: {e}")
            return
        groups.sort(key=lambda g: g["name"].lower())
        if groups == self._last_tg_groups:
            return
        try:
            now = datetime.now(timezone.utc).isoformat()
            await self._db(lambda: self.db.from_(SETTINGS_TABLE)
                           .update({"tg_groups": groups, "tg_groups_updated_at": now}).eq("id", 1).execute())
            self._last_tg_groups = groups
            logger.info(f"[CHATCOUNT] อัปเดตรายชื่อกลุ่ม Telegram {len(groups)} กลุ่ม")
        except Exception as e:
            logger.error(f"[CHATCOUNT] publish telegram groups error: {e} (รัน chatcount_v2.sql แล้วหรือยัง?)")

    # ---------------- ตั้งเวลา ----------------
    async def _auto_round_exists(self, sid: int, round_date: str) -> bool:
        """มีรอบอัตโนมัติของตารางนี้ในวันนั้นแล้วหรือยัง (กันสร้างซ้ำหลังบอทรีสตาร์ท โดยไม่ต้องพึ่ง unique index)"""
        try:
            res = await self._db(lambda: self.db.from_(ROUNDS_TABLE).select("id")
                                 .eq("schedule_id", sid).eq("round_date", round_date).eq("trigger", "auto")
                                 .limit(1).execute())
            return bool(res.data)
        except Exception as e:
            logger.warning(f"[CHATCOUNT] เช็ครอบซ้ำไม่ได้ ({e}) → ให้ unique index ใน DB กันแทน")
            return False

    async def _schedule_tick(self) -> None:
        now = datetime.now(TH_TZ)
        today = now.date()
        keep = {today.isoformat(), (today - timedelta(days=1)).isoformat()}
        self._fired = {k for k in self._fired if k[1] in keep}   # ล้างของวันก่อนๆ ทิ้ง
        res = await self._db(lambda: self.db.from_(SCHEDULES_TABLE).select("*").eq("active", True).execute())
        for s in res.data or []:
            sid = int(s["id"])
            try:
                hh, mm = map(int, str(s.get("time") or "").split(":")[:2])
            except ValueError:
                continue
            # ส่งทุกวันเสมอ (ไม่ใช้ช่อง days แล้ว)
            # เช็คทั้งรอบของวันนี้และเมื่อวาน — [FIX] รอบใกล้เที่ยงคืน (เช่น 23:55) ที่บอทรีสตาร์ทข้ามวันพอดี
            # เดิมจะหลุดไปเลย เพราะเทียบกับเวลาของ "วันนี้" อย่างเดียว
            for day in (today, today - timedelta(days=1)):
                round_date = day.isoformat()
                if (sid, round_date) in self._fired:
                    continue
                due = datetime(day.year, day.month, day.day, hh, mm, tzinfo=TH_TZ)
                delta = (now - due).total_seconds()
                if not (0 <= delta < FIRE_WINDOW):
                    continue
                self._fired.add((sid, round_date))
                if await self._auto_round_exists(sid, round_date):
                    continue                          # สร้างไปแล้วก่อนบอทรีสตาร์ท
                row = self.round_from_schedule(s, round_date, "auto")
                try:
                    ins = await self._db(lambda: self.db.from_(ROUNDS_TABLE).insert(row).execute())
                    logger.info(f"[CHATCOUNT] เริ่มรอบ '{row['label']}' ({round_date}) id={(ins.data or [{}])[0].get('id')}")
                except Exception as e:
                    # ชน unique index = มีรอบของวันนี้แล้ว (เช่น บอทรีสตาร์ท) → ข้าม
                    if "duplicate" not in str(e).lower() and "23505" not in str(e):
                        logger.error(f"[CHATCOUNT] create round error: {e}")

    def round_from_schedule(self, s: dict, round_date: str, trigger: str) -> dict:
        all_webs = list(self.web_names)            # รายการเว็บจากตั้งค่าระบบ K36 (ตัวเดียวกับที่ใช้รับคำตอบ)
        row = {
            "schedule_id": int(s["id"]),
            "trigger": trigger,
            "label": s.get("name") or f"รอบ {s.get('time')}",
            "round_date": round_date,
            "round_time": s.get("time"),
            "channel_ids": s.get("channel_ids") or [],
            "expected_webs": all_webs,              # ถามทุกเว็บเสมอ (ใช้รายชื่อเว็บล่าสุดตอนเริ่มรอบ)
            "telegram_chat_id": s.get("telegram_chat_id"),
            "ask_template": s.get("ask_template"),
            "report_template": s.get("report_template"),
            "line_template": s.get("line_template"),
            "missing_template": s.get("missing_template"),
        }
        if "send_mode" in s:                       # มีคอลัมน์แล้วเท่านั้น (ก่อนรัน sql/chatcount_send_mode.sql ใส่ไม่ได้)
            row["send_mode"] = normalize_send_mode(s.get("send_mode"))
        return row

    # ---------------- รูปตัวอย่างในหน้าแก้ไขรอบเวลา ----------------
    def _maybe_preview(self) -> None:
        """รายชื่อเว็บ/จุดสี/วันเปลี่ยน → วาดตัวอย่างใหม่เบื้องหลัง (ไม่หน่วงรอบ sync)"""
        if not self.web_names:
            return
        emojis = web_emoji_map(self.color_webs or self.webs)
        day = datetime.now(TH_TZ).date()
        sig = json.dumps([[w, emojis.get(w, "")] for w in self.web_names] + [day.isoformat()], ensure_ascii=False)
        if sig == self._preview_sig or time_module.time() < self._preview_retry_at:
            return
        if self._preview_task is not None and not self._preview_task.done():
            return
        self._preview_task = spawn(self._publish_preview(sig, list(self.web_names), emojis, day))

    async def _publish_preview(self, sig: str, names: list[str], emojis: dict, day: date) -> None:
        try:
            imgs = await asyncio.to_thread(build_preview_images, names, emojis, day)
            now = datetime.now(timezone.utc).isoformat()
            rows = [{"mode": m, "image": "data:image/jpeg;base64," + base64.b64encode(b).decode(), "updated_at": now}
                    for m, b in imgs.items()]
            await self._db(lambda: self.db.from_(PREVIEW_TABLE).upsert(rows, on_conflict="mode").execute())
            self._preview_sig = sig
            logger.info(f"[CHATCOUNT] อัปเดตรูปตัวอย่าง ({len(names)} เว็บ, "
                        f"{' + '.join(f'{len(b) // 1024}KB' for b in imgs.values())})")
        except Exception as e:
            self._preview_retry_at = time_module.time() + PREVIEW_RETRY
            logger.warning(f"[CHATCOUNT] อัปเดตรูปตัวอย่างไม่ได้ (ลองใหม่ใน 10 นาที): {type(e).__name__}: {e}")

    # ---------------- ส่งคำถามเข้าห้อง ----------------
    async def _post_round(self, r: dict) -> None:
        rid = int(r["id"])
        content = build_ask(r)
        messages, errors = [], []
        for cid in r.get("channel_ids") or []:
            ch = self._resolve_channel(cid)
            if ch is None:
                errors.append(f"{cid}: ไม่พบห้อง (บอทไม่อยู่ในห้องนี้)")
                continue
            try:
                m = await ch.send(content, allowed_mentions=discord.AllowedMentions.none())
                messages.append({"channel_id": str(cid), "channel_name": ch.name, "message_id": str(m.id)})
            except discord.Forbidden:
                errors.append(f"#{ch.name}: บอทไม่มีสิทธิ์ส่งข้อความ")
            except discord.HTTPException as e:
                errors.append(f"#{ch.name}: {e.text or e.status}")
        r.update({"posted": True, "messages": messages, "post_errors": errors})
        await self._update_round(rid, {"posted": True, "messages": messages, "post_errors": errors})
        self._rebuild_msg_map()
        logger.info(f"[CHATCOUNT] ส่งคำถามรอบ #{rid} แล้ว {len(messages)} ห้อง" + (f" · ผิดพลาด {errors}" if errors else ""))

    async def _catch_up(self, rnd: dict) -> None:
        """ไล่เก็บรีพลายที่ส่งมาตอนบอทออฟไลน์ (deploy/รีสตาร์ท) — Discord ไม่ส่งข้อความย้อนหลังให้บอท
        ข้อความไหนบอทเคยตอบไปแล้ว (มีข้อความบอทรีพลายมันอยู่) หรือบันทึกไปแล้ว = ข้าม"""
        rid = int(rnd["id"])
        answers = await self._fetch_answers(rid)
        done_ids = {str(a.get("message_id")) for a in answers}
        me = self.bot.user
        picked = 0
        for msg in rnd.get("messages") or []:
            ch = self._resolve_channel(msg.get("channel_id"))
            if ch is None:
                continue
            try:
                qid = int(msg["message_id"])
            except (KeyError, TypeError, ValueError):
                continue
            def is_mine(m) -> bool:
                return me is not None and m.author.id == me.id
            try:
                # ในสาย = ข้อความของบอทเรา + ข้อความของคน (ไม่นับบอทตัวอื่น)
                chain_msgs = await self._reply_chain(ch, qid, 500, accept=lambda m: is_mine(m) or not m.author.bot)
            except (discord.Forbidden, discord.HTTPException) as e:
                logger.warning(f"[CHATCOUNT] catch-up อ่านห้อง #{getattr(ch, 'name', '')} ไม่ได้: {e}")
                continue
            replied_by_bot = {m.reference.message_id for m in chain_msgs if is_mine(m)}
            candidates = [m for m in chain_msgs if not is_mine(m)]
            for m in chain_msgs:
                if is_mine(m):
                    self._remember(m.id, rid)
            for m in candidates:
                self._remember(m.id, rid)
                if m.id in replied_by_bot or str(m.id) in done_ids:
                    continue
                await self.handle_message(m)
                picked += 1
        if picked:
            logger.info(f"[CHATCOUNT] รอบ #{rid} เก็บรีพลายที่ตกหล่นตอนบอทออฟไลน์ {picked} ข้อความ")

    # ---------------- รับรีพลาย ----------------
    async def _round_from_chain(self, message: discord.Message) -> int | None:
        """ไล่สายรีพลายขึ้นไป (สูงสุด 3 ทอด) หาคำถามของรอบ
        เช่น พนักงานรีพลายข้อความ "❌ ชื่อเว็บไม่ถูกต้อง" ของบอท → ข้อความผิดของเขา → คำถาม
        ใช้ได้แม้บอทเพิ่งรีสตาร์ท (ความจำหาย) — ดึงข้อความจาก Discord เฉพาะตอนที่ทอดบนเป็นข้อความตอบของบอทเท่านั้น"""
        ref = message.reference
        target = ref.resolved if isinstance(getattr(ref, "resolved", None), discord.Message) else None
        me = self.bot.user
        for _ in range(3):
            if target is None:
                return None
            if target.id in self.msg_map:
                return self.msg_map[target.id]
            nxt = target.reference.message_id if target.reference else None
            if not nxt:
                return None
            if nxt in self.msg_map:
                return self.msg_map[nxt]
            is_our_reply = me is not None and target.author.id == me.id and (target.content or "").startswith(_BOT_REPLY_PREFIXES)
            if not is_our_reply:
                return None                       # รีพลายเรื่องอื่น (เช่น ข้อความแจ้งพัก) → ไม่เกี่ยว
            try:
                target = await message.channel.fetch_message(nxt)
            except Exception:
                return None
        return None

    async def handle_message(self, message: discord.Message) -> bool:
        if message.author.bot or not message.reference or not message.reference.message_id:
            return False
        rid = self.msg_map.get(int(message.reference.message_id))
        if not rid:
            # ไม่ได้รีพลายคำถามตรงๆ → อาจรีพลายข้อความตอบกลับของบอท (✅ รับแล้ว / ❌ ชื่อเว็บผิด) หรือคำตอบของเพื่อน
            rid = await self._round_from_chain(message)
            if not rid:
                return False
        self._remember(message.id, rid)          # คนอื่นรีพลายต่อข้อความนี้ ก็นับเข้ารอบเดียวกัน
        rnd = self.rounds.get(rid)
        if not rnd or rnd.get("status") != "open":
            # ข้อความคำถามถูกลบไปแล้วหลังส่งสรุป → แจ้งสั้นๆ แล้วลบตัวเองทิ้งใน 10 วินาที
            try:
                await message.reply("ℹ️ รอบนี้ส่งสรุปไปแล้วครับ", mention_author=False, delete_after=10)
            except Exception:
                pass
            return True

        # ชื่อที่รับได้ = รายการเว็บตอนนี้ + เว็บที่รอบนี้ถาม (เผื่อเปลี่ยนชื่อเว็บระหว่างรอบ)
        known = list(dict.fromkeys([*self.web_names, *(rnd.get("expected_webs") or [])]))
        found, invalid = parse_reply(message.content or "", known)
        names_hint = " ".join(f"`{w}`" for w in (rnd.get("expected_webs") or self.web_names))

        if invalid:
            # มีชื่อเว็บผิดแม้แต่ตัวเดียว → ไม่รับทั้งข้อความ กันนับครึ่งๆ กลางๆ
            wrong = ", ".join(f"`{t}`" + (f" (หมายถึง `{g}` ?)" if g else "") for t, g in invalid)
            await message.reply(
                f"❌ ชื่อเว็บไม่ถูกต้อง: {wrong}\n"
                f"ข้อความนี้ยังไม่ถูกบันทึก กรุณารีพลายใหม่ โดยพิมพ์ชื่อเว็บให้ตรงทุกตัวอักษร\n"
                f"ชื่อที่ใช้ได้: {names_hint}",
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return True

        if not found:
            if re.search(r"\d", message.content or ""):
                await message.reply(
                    f"⚠️ ไม่เจอชื่อเว็บในข้อความ กรุณาพิมพ์ชื่อเว็บนำหน้าตัวเลข เช่น `MK8 15`\n"
                    f"ชื่อที่ใช้ได้: {names_hint}",
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            return True

        expected = set(rnd.get("expected_webs") or [])
        ch_id = str(message.channel.id)
        staff = self._staff_name(message.author.id)
        rows, accepted, skipped = [], [], []
        for web, count in found.items():
            if web not in expected:
                skipped.append(web)
                continue
            accepted.append(web)
            rows.append({
                "round_id": rid,
                "web": web,
                "count": count,
                "channel_id": ch_id,
                "channel_name": getattr(message.channel, "name", ""),
                "discord_id": str(message.author.id),
                "discord_name": getattr(message.author, "display_name", None) or message.author.name,
                "staff_name": staff,
                "message_id": str(message.id),
                "raw_text": (message.content or "")[:500],
            })

        if rows:
            try:
                await self._db(lambda: self.db.from_(ANSWERS_TABLE).insert(rows).execute())
            except Exception as e:
                logger.error(f"[CHATCOUNT] save answers error: {e}")
                await message.reply("❌ บันทึกไม่สำเร็จ ลองรีพลายใหม่อีกครั้งครับ", mention_author=False)
                return True

        lines = []
        if accepted:
            lines.append("✅ รับแล้ว: " + ", ".join(f"{w} = {found[w]}" for w in accepted))
        if skipped:
            lines.append("⚠️ ไม่ได้อยู่ในรอบนี้: " + ", ".join(skipped))

        answers = await self._fetch_answers(rid) if rows else []
        resolved = rnd.get("resolved") or {}
        clash = sorted({a["web"] for a in answers
                        if a["web"] in accepted and str(a.get("channel_id")) != ch_id and a["web"] not in resolved})
        if clash:
            lines.append("⚠️ " + ", ".join(clash) + " มีคำตอบจากห้องอื่นด้วย — รอแอดมินตรวจในเว็บก่อนส่งสรุป")

        try:
            if accepted:
                await message.add_reaction("✅")
            ack = await message.reply("\n".join(lines), mention_author=False,
                                      allowed_mentions=discord.AllowedMentions.none())
            self._remember(ack.id, rid)          # รีพลายตอบข้อความ ✅ ของบอทได้เลย ไม่ต้องเลื่อนหาคำถาม
        except Exception as e:
            logger.warning(f"[CHATCOUNT] reply error: {e}")

        logger.info(f"[CHATCOUNT] รอบ #{rid} {staff or message.author} → {found}")
        if rows:
            await self.evaluate_and_send(rid)
        return True

    # ---------------- ตรวจครบ + ส่ง Telegram ----------------
    async def evaluate_and_send(self, rid: int) -> None:
        async with self._send_lock:
            res = await self._db(lambda: self.db.from_(ROUNDS_TABLE).select("*").eq("id", rid).execute())
            if not res.data:
                return
            rnd = res.data[0]
            self.rounds[rid] = rnd
            if rnd.get("status") != "open":
                self._sent_rounds.pop(rid, None)
                return
            if not rnd.get("posted"):
                return

            force = bool(rnd.get("force_send"))
            if rid in self._sent_rounds:
                # [FIX] ส่ง Telegram ไปแล้ว แต่รอบก่อนบันทึกสถานะลง DB ไม่สำเร็จ → บันทึกอย่างเดียว ไม่ส่งซ้ำ
                text = self._sent_rounds[rid]
                logger.warning(f"[CHATCOUNT] รอบ #{rid} ส่ง Telegram ไปแล้ว → ลองบันทึกสถานะ sent ใหม่ (ไม่ส่งซ้ำ)")
            else:
                answers = await self._fetch_answers(rid)
                ev = evaluate_round(rnd, answers)
                if not ev["complete"] and not force:
                    return

                emojis = web_emoji_map(self.color_webs or self.webs)
                text = build_report(rnd, ev, force, emojis)
                ok, err = await self._send_report(rid, rnd, ev, force, emojis, text)
                if not ok:
                    if rnd.get("send_error") != err:
                        await self._update_round(rid, {"send_error": err, "report_text": text})
                        logger.warning(f"[CHATCOUNT] รอบ #{rid} ส่ง Telegram ไม่ได้: {err}")
                    return
                self._sent_rounds[rid] = text
                logger.info(f"[CHATCOUNT] รอบ #{rid} ส่งสรุปเข้า Telegram แล้ว ({'ส่งเท่าที่มี' if force else 'ครบ'})")

            patch = {
                "status": "sent",
                "report_text": text,
                "send_error": None,
                "sent_at": datetime.now(timezone.utc).isoformat(),
            }
            if not await self._update_round(rid, patch):
                return                            # บันทึกไม่ได้ → รอบหน้า (15 วิ) ลองบันทึกใหม่ โดยไม่ส่ง Telegram ซ้ำ
            self._sent_rounds.pop(rid, None)
            rnd["status"] = "sent"

        try:
            await self._cleanup_discord(rnd)
        except Exception as e:
            logger.error(f"[CHATCOUNT] cleanup discord error: {e}")

    async def _cleanup_discord(self, rnd: dict) -> None:
        """ลบข้อความคำถาม + รีพลายของพนักงาน + ข้อความตอบกลับของบอท ของรอบนี้ออกจากทุกห้อง"""
        me = self.bot.user
        total = 0
        this_rid = int(rnd.get("id") or 0)
        # ข้อความที่รู้แน่ว่าเป็นของ "รอบอื่น" ที่ยังเปิดอยู่ → ห้ามลบ (กรณีมี 2 รอบในห้องเดียวกัน)
        other_ids = {mid for mid, r in self.msg_map.items() if r != this_rid}
        for msg in rnd.get("messages") or []:
            ch = self._resolve_channel(msg.get("channel_id"))
            if not ch:
                continue
            try:
                qid = int(msg["message_id"])
            except (KeyError, TypeError, ValueError):
                continue
            ids = [qid]
            found: list[discord.Message] = []      # ลบเท่าที่ไล่เจอ แม้อ่านประวัติไม่จบ

            def orphan_bot_reply(m, ref) -> bool:
                return (me is not None and m.author.id == me.id and ref not in other_ids
                        and m.id not in other_ids and (m.content or "").startswith(_BOT_REPLY_PREFIXES))
            try:
                # ไล่ข้อความหลังคำถาม เก็บทุกข้อความที่ "รีพลายต่อกันเป็นสาย" จากคำถาม
                #   คำถาม ← รีพลายพนักงาน ← บอทตอบ (✅/❌) ← พนักงานตอบบอทต่อ ...
                # + ข้อความตอบกลับของบอทที่ "ข้อความต้นฉบับถูกลบไปแล้ว" (เช่น พนักงานลบข้อความที่พิมพ์ผิดเอง)
                #   ดูจากหัวข้อความ เพื่อไม่ไปลบข้อความแจ้งเตือนอื่นของบอทในห้องเดียวกัน
                await self._reply_chain(ch, qid, None, extra=orphan_bot_reply, out=found)
            except (discord.Forbidden, discord.HTTPException) as e:
                logger.warning(f"[CHATCOUNT] อ่านประวัติห้อง #{getattr(ch, 'name', '')} ไม่ได้: {e}")
            total += await self._delete_many(ch, ids + [m.id for m in found])
        logger.info(f"[CHATCOUNT] รอบ #{rnd.get('id')} ลบข้อความใน Discord แล้ว {total} ข้อความ")

    async def _delete_many(self, ch, ids: list[int]) -> int:
        return await delete_messages_safely(ch, ids)

    async def _send_report(self, rid, rnd, ev, force, emojis, text) -> tuple[bool, str]:
        """ส่งตาม send_mode ของรอบ · วาดหรือส่งรูปไม่ได้ → ส่งข้อความแบบเดิมแทน (กันรอบหาย)"""
        chat_id = rnd.get("telegram_chat_id")
        mode = normalize_send_mode(rnd.get("send_mode"))
        if mode == "text":
            return await self._send_telegram(chat_id, text)
        try:
            t0 = time_module.monotonic()
            img = await asyncio.to_thread(build_report_image, rnd, ev, force, emojis)   # วาดเบื้องหลัง ไม่บล็อกบอท
            logger.info(f"[CHATCOUNT] รอบ #{rid} วาดรูปสรุป {len(img) // 1024}KB ใช้ {time_module.monotonic() - t0:.2f} วิ")
        except Exception as e:
            logger.error(f"[CHATCOUNT] รอบ #{rid} วาดรูปไม่ได้ → ส่งเป็นข้อความแทน: {type(e).__name__}: {e}")
            return await self._send_telegram(chat_id, text)
        with_text = mode == "image_text"
        caption = text if with_text and len(text) <= CAPTION_MAX else None
        ok, err = await self._send_telegram(chat_id, text, image=img, caption=caption)
        if ok and with_text and caption is None:
            # ข้อความยาวเกินใต้รูป → ส่งตามเป็นข้อความแยก (รูปส่งไปแล้ว ไม่ส่งรูปซ้ำ)
            ok2, err2 = await self._send_telegram(chat_id, text)
            if not ok2:
                logger.warning(f"[CHATCOUNT] รอบ #{rid} ส่งรูปแล้ว แต่ส่งข้อความตามไม่ได้: {err2}")
            return True, ""
        if ok or err.startswith(_NO_TARGET_ERRORS):
            return ok, err
        logger.error(f"[CHATCOUNT] รอบ #{rid} ส่งรูปไม่ได้ → ส่งเป็นข้อความแทน: {err}")
        return await self._send_telegram(chat_id, text)

    async def _send_telegram(self, chat_id, text: str, image: bytes | None = None,
                             caption: str | None = None) -> tuple[bool, str]:
        client = self.get_tg_client()
        if client is None:
            return False, "Telegram ยังไม่เชื่อมต่อ (บอทจะลองส่งใหม่เอง)"
        target = self.norm_chat_id(chat_id)
        if not target:
            return False, "ยังไม่ได้เลือกกลุ่ม Telegram ปลายทาง"

        if self._tg_cache_owner is not client:
            self._tg_cache, self._tg_cache_owner = {}, client
        entity = self._tg_cache.get(target)
        try:
            if entity is None:
                async for d in client.iter_dialogs():
                    self._tg_cache[self.norm_chat_id(d.id)] = d.entity
                entity = self._tg_cache.get(target)
            if entity is None:
                return False, f"บัญชี Telegram นี้ไม่ได้อยู่ในกลุ่ม {chat_id}"
            if image is not None:
                f = io.BytesIO(image)
                f.name = "chatcount.jpg"                 # Telethon ดูชนิดไฟล์จากชื่อ → ส่งเป็นรูป
                await client.send_file(entity, f, force_document=False, caption=caption or None,
                                       parse_mode=None)
            else:
                await client.send_message(entity, text, parse_mode=None, link_preview=False)
            return True, ""
        except Exception as e:
            self._tg_cache.pop(target, None)
            return False, f"ส่ง Telegram ไม่สำเร็จ: {type(e).__name__}: {e}"[:300]
