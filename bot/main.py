import asyncio
import re
import os
import json
import unicodedata
import sys
import logging
import time as time_module
from collections import defaultdict
from datetime import datetime, timezone, timedelta

from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import AuthKeyDuplicatedError
import discord
from supabase import create_client, Client as SupabaseClient

from chat_count import ChatCount, spawn, delete_messages_safely, merge_team_emojis, TH_TZ
from adjust import AdjustRefs
import nick as nickname

# เวลาใน log เป็นเวลาไทย (เดิมเป็นเวลา server = UTC) และพิมพ์ออก stdout
# (Railway ระบายแดงทุกบรรทัดที่ออก stderr ทำให้ INFO ธรรมดาดูเหมือน error)
logging.Formatter.converter = staticmethod(lambda ts: datetime.fromtimestamp(ts, TH_TZ).timetuple())
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("bot")
# 🔒 ปิด log ระดับ INFO ของไลบรารีที่พิมพ์ API key ของ Supabase ออกมา (realtime พิมพ์ URL ที่มี apikey เต็มๆ)
#    และ httpx ที่พิมพ์ทุก request (นับแชทเช็คทุก 15 วิ ทำให้ log รก) — error/warning ยังแสดงตามปกติ
for _noisy in ("realtime", "realtime._async.client", "httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

# 🧹 ลบข้อความแจ้งพักใน Discord หลัง "กลับที่นั่ง" กี่วินาที (ลบทั้งข้อความ "ไป..." และ "กลับที่นั่งแล้ว")
#    ค่าเริ่มต้น 7200 = 2 ชั่วโมง (ให้หัวหน้าเลื่อนดูได้ว่าใครกลับมาแล้ว / ใครยังไม่กลับ)
#    ตั้งผ่าน env BREAK_MSG_DELETE_AFTER — 0 = ลบทันที, -1 = ไม่ลบเลย
#    ข้อความ "ไป..." ที่ยังไม่กดกลับ จะไม่ถูกลบ (เห็นตลอดว่าใครยังไม่กลับ)
try:
    BREAK_MSG_DELETE_AFTER = float(os.environ.get("BREAK_MSG_DELETE_AFTER", "7200"))
except ValueError:
    BREAK_MSG_DELETE_AFTER = 7200.0

# ---------------------------------------------------------------------------
# Supabase client
# ---------------------------------------------------------------------------
_supabase_url = os.environ.get("SUPABASE_URL", "")
_supabase_key = os.environ.get("SUPABASE_KEY", "")
supabase: SupabaseClient | None = create_client(_supabase_url, _supabase_key) if _supabase_url and _supabase_key else None
if supabase:
    logger.info("[Supabase] Client initialized")
else:
    logger.warning("[Supabase] SUPABASE_URL or SUPABASE_KEY not set — break tracking disabled")


async def sb(fn):
    """[FIX] ไลบรารี supabase เป็นแบบ sync → รันใน thread แยก ไม่ให้บล็อก event loop
    (เดิมเรียกตรงๆ ทำให้ Discord heartbeat / รับข้อความ Telegram / นับแชท ค้างทุกครั้งที่ยิง DB)"""
    return await asyncio.to_thread(fn)

# ---------------------------------------------------------------------------
# EMPLOYEES โหลดจาก Supabase K36 แทน hardcode
# ---------------------------------------------------------------------------
EMPLOYEES: dict[str, dict] = {}  # telegram_id → {name, discord_id, allowed_shift}
# ดัชนีค้นกลับ — สร้างใหม่ทุกครั้งที่โหลดพนักงาน (เดิมสร้าง map ใหม่ซ้ำๆ หลายที่)
NAME_BY_DISCORD: dict[str, str] = {}   # discord_id → ชื่อ
TID_BY_NAME: dict[str, str] = {}       # ชื่อ → telegram_id


def staff_name_by_discord(discord_id) -> str | None:
    return NAME_BY_DISCORD.get(str(discord_id))

async def load_employees_from_supabase() -> None:
    """โหลดข้อมูลพนักงานจาก Supabase K36 ตาราง users"""
    global EMPLOYEES, NAME_BY_DISCORD, TID_BY_NAME
    if not supabase:
        logger.warning("[EMPLOYEES] Supabase ไม่พร้อม — ใช้ข้อมูลเดิม")
        return
    try:
        res = await sb(lambda: supabase.from_("users")
                       .select("username, discord_id, telegram_id, allowed_shift, department")
                       .not_.is_("telegram_id", "null")
                       .not_.is_("discord_id", "null")
                       .execute())
        if not res.data:
            logger.warning("[EMPLOYEES] ไม่พบข้อมูลพนักงานใน Supabase")
            return
        new_map = {}
        for u in res.data:
            tid = str(u.get("telegram_id") or "").strip()
            did = str(u.get("discord_id") or "").strip()
            name = str(u.get("username") or "").strip().upper()
            shift = str(u.get("allowed_shift") or "").strip()
            dept = str(u.get("department") or "").strip()
            if tid and did and name:
                new_map[tid] = {
                    "name": name,
                    "discord_id": did,
                    "allowed_shift": shift,
                    "department": dept,
                }
        if new_map == EMPLOYEES:
            return                              # เหมือนเดิม → ไม่ต้องทำอะไร (ไม่เขียน log ซ้ำทุกนาที)
        NICK_SYNC_NOW.set()                     # ข้อมูลพนักงานเปลี่ยน (เช่น แก้ Discord ID) → ปรับชื่อทันที ไม่ต้องรอรอบ
        EMPLOYEES = new_map
        NAME_BY_DISCORD = {v["discord_id"]: v["name"] for v in new_map.values()}
        TID_BY_NAME = {v["name"]: k for k, v in new_map.items()}
        logger.info(f"[EMPLOYEES] โหลดสำเร็จ {len(EMPLOYEES)} คน จาก Supabase K36")
        # Discord ID ซ้ำกันหลายคน → บอทแยกไม่ออกว่าใครเป็นใคร (สี/การแจ้งพักจะไปผิดคน)
        by_did: dict[str, list[str]] = {}
        for v in new_map.values():
            by_did.setdefault(v["discord_id"], []).append(v["name"])
        dups = {d: n for d, n in by_did.items() if len(n) > 1}
        for d, names in dups.items():
            logger.warning(f"[EMPLOYEES] ⚠️ Discord ID {d} ซ้ำกัน {len(names)} คน: {', '.join(names)} "
                           f"— แก้ใน K36 ให้แต่ละคนเป็น ID ของตัวเอง")
    except Exception as e:
        logger.error(f"[EMPLOYEES] load error: {e}")

# ---------------------------------------------------------------------------
# กลุ่ม Telegram — โหลดทั้งหมดจาก Supabase ตาราง telegram_groups
# ไม่มีชื่อกลุ่ม / sound id / การจับคู่ hardcode ไว้ในไฟล์นี้อีกแล้ว
# แก้ค่าทุกอย่างได้จากหน้าเว็บ แล้วบอทรีโหลดเองผ่าน realtime
# ---------------------------------------------------------------------------
GROUPS_BY_CHAT: dict[str, dict] = {}        # chat_id (normalize แล้ว) -> ข้อมูลกลุ่ม
SHIFT_CHAT_IDS: set[str] = set()            # chat_id ของกลุ่มประเภท shift (ใช้เพื่อ "ข้าม" ไม่ประมวลผล)
_seen_unknown_chats: set[str] = set()       # กัน log ซ้ำสำหรับกลุ่มที่ยังไม่ได้ตั้งค่า

# ปิดเสียง log ของกลุ่มที่ไม่ได้ตั้งค่าไว้ (ค่าเริ่มต้น = ปิด เพื่อไม่ให้ log รก)
# ตอนจะหา chat_id ของกลุ่มใหม่ ให้ตั้ง env LOG_UNKNOWN_GROUPS=1 แล้วรีสตาร์ทบอท
LOG_UNKNOWN_GROUPS = os.environ.get("LOG_UNKNOWN_GROUPS", "0").strip().lower() in ("1", "true", "yes", "on")


def norm_chat_id(value) -> str:
    """ทำให้ chat id รูปแบบต่างๆ เทียบกันได้

    Telethon คืน 1234567890 แต่ Bot API / ลิงก์ คืน -1001234567890
    ทั้งคู่คือกลุ่มเดียวกัน ฟังก์ชันนี้ตัดเครื่องหมายลบและ prefix 100 ออกให้เหลือแกนเดียวกัน
    จะได้ไม่ต้องมานั่งเดาว่าต้องกรอกแบบไหนในหน้าเว็บ
    """
    s = str(value or "").strip()
    if not s:
        return ""
    s = s.lstrip("-")
    if not s.isdigit():
        return ""
    if s.startswith("100") and len(s) > 10:
        s = s[3:]
    return s


def parse_group_activities(raw) -> list[dict]:
    """telegram_groups.activities (ตั้งจากหน้าเว็บ K36) → [{"name": str, "limit": int(นาที, 0 = ไม่จำกัด)}]"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    if not isinstance(raw, list):
        return []
    out = []
    for a in raw:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "").strip()
        if not name:
            continue
        try:
            limit = int(a.get("limit") or 0)
        except (TypeError, ValueError):
            limit = 0
        move = str(a.get("move_channel") or "").strip()
        if not move.isdigit():
            move = ""                                   # ต้องเป็น Discord channel ID (ตัวเลข) เท่านั้น
        out.append({"name": name, "limit": max(0, limit), "move_channel": move})
    return out


async def load_target_groups() -> None:
    """โหลดกลุ่ม Telegram จาก Supabase ตาราง telegram_groups"""
    global GROUPS_BY_CHAT, SHIFT_CHAT_IDS
    if not supabase:
        return
    try:
        res = await sb(lambda: supabase.from_("telegram_groups")
                       .select("group_name, group_type, chat_id, activities")
                       .eq("active", True)
                       .execute())

        groups: dict[str, dict] = {}
        shifts: set[str] = set()
        missing_id: list[str] = []

        for r in (res.data or []):
            cid = norm_chat_id(r.get("chat_id"))
            if not cid:
                missing_id.append(r.get("group_name") or "(ไม่มีชื่อ)")
                continue

            groups[cid] = {
                "name": r.get("group_name") or "",
                "type": r.get("group_type") or "checkin",
                "activities": parse_group_activities(r.get("activities")),
            }
            if groups[cid]["type"] == "shift":
                shifts.add(cid)

        changed = groups != GROUPS_BY_CHAT or shifts != SHIFT_CHAT_IDS
        GROUPS_BY_CHAT = groups
        SHIFT_CHAT_IDS = shifts
        if not changed:
            return                              # เหมือนเดิม → ไม่ต้องเขียน log ซ้ำทุกนาที
        _seen_unknown_chats.clear()

        logger.info(f"[GROUPS] โหลดแล้ว {len(groups)} กลุ่ม (กะ {len(shifts)} กลุ่ม)")
        for cid, g in groups.items():
            acts = ", ".join(f"{a['name']}={a['limit'] or '∞'}{' →#' + a['move_channel'] if a['move_channel'] else ''}"
                             for a in g["activities"]) or "(ยังไม่ตั้งกิจกรรม)"
            logger.info(f"[GROUPS]   chat_id={cid} · {g['name']} · {g['type']} · {acts}")
        if missing_id:
            logger.warning(f"[GROUPS] ข้าม {len(missing_id)} กลุ่ม เพราะยังไม่ได้ใส่ Chat ID: {missing_id}")
        if not groups:
            logger.warning("[GROUPS] ไม่มีกลุ่มที่ใช้งานได้เลย — บอทจะไม่ดักข้อความจากที่ไหน")
    except Exception as e:
        logger.error(f"[GROUPS] load error: {e}")


async def log_unknown_chat(event, chat_id: str) -> None:
    """พิมพ์ chat_id ของกลุ่มที่ยังไม่ได้ตั้งค่า ครั้งเดียวต่อกลุ่ม

    เอาไว้ให้แอดมินเปิด log แล้วก๊อป chat_id ไปใส่ในหน้าเว็บได้เลย
    ดึงชื่อกลุ่มเฉพาะตอนเจอกลุ่มใหม่ครั้งแรกเท่านั้น ไม่ใช่ทุกข้อความ
    """
    if not LOG_UNKNOWN_GROUPS:
        return
    if not chat_id or chat_id in _seen_unknown_chats:
        return
    _seen_unknown_chats.add(chat_id)
    title = ""
    try:
        chat = await event.get_chat()
        title = getattr(chat, "title", "") or ""
    except Exception:
        pass
    logger.info(f"[GROUPS] พบกลุ่มที่ยังไม่ได้ตั้งค่า → chat_id={chat_id} · ชื่อ: {title!r}")


RETURN_KEYWORDS = ["กลับที่นั่ง", "กลับที่นัง", "回座"]
# รหัสผู้ใช้ — รองรับทั้ง "รหัสผู้ใช้：12345" และ "**รหัสผู้ใช้：** `12345`"
TID_RE = re.compile(r"รหัสผู้ใช้[：:][^\d]*(\d+)")

_currently_out: dict[str, str] = {}   # telegram_id → chat_id ของกลุ่มที่กดเช็คอินมา
# telegram_id → {"name", "discord_id", "activity", "start": datetime ไทย,
#                "alerts": เตือนไปแล้วกี่ครั้ง, "last_alert": เวลาเตือนล่าสุด}
# ใช้แจ้งเตือนพักเกินเวลา (ข้อมูลชุดเดียวกับ _currently_out แต่มีเวลาเริ่มพักด้วย)
OUT_INFO: dict[str, dict] = {}

# ── ⏰ แจ้งเตือนพักเกินเวลา ── เวลาจำกัดของแต่ละกิจกรรมตั้งจากหน้าเว็บ K36 → ตั้งค่ากลุ่ม → แก้ไข
# (ไม่มีตัวเลขฝังในโค้ดอีกแล้ว — กิจกรรมที่ไม่ได้ตั้งในกลุ่ม = ไม่เตือน) / ปิดทั้งหมดด้วย OVERDUE_ALERT=0
OVERDUE_ALERT_ENABLED = os.environ.get("OVERDUE_ALERT", "1").strip() != "0"
OVERDUE_CHECK_EVERY = 5           # เช็คทุกกี่วินาที (ดูแค่รายชื่อคนที่พักอยู่ในหน่วยความจำ ไม่หนัก)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


OVERDUE_REPEAT_MINUTES = _env_int("OVERDUE_REPEAT_MINUTES", 5)   # ยังไม่กลับ → เตือนซ้ำทุกกี่นาที
OVERDUE_MAX_ALERTS = _env_int("OVERDUE_MAX_ALERTS", 0)           # เตือนสูงสุดกี่ครั้ง (0 = ไม่จำกัด เตือนจนกว่าจะกดกลับ)
OVERDUE_PREWARN_MINUTES = _env_int("OVERDUE_PREWARN_MINUTES", 1)  # เตือนล่วงหน้าก่อนครบเวลากี่นาที (0 = ไม่เตือนล่วงหน้า)
def activity_core(text: str) -> str:
    """แก่นของชื่อกิจกรรม = เหลือแค่ตัวอักษร/ตัวเลข ตัดอีโมจิ ช่องว่าง จุด ฯลฯ ทิ้ง แล้วทำตัวเล็ก
    "🚽 ปวดหนัก" → "ปวดหนัก" · "ปวดน้อย.สูบบุหรี่" → "ปวดน้อยสูบบุหรี่" · "🚬 ปวดน้อย" → "ปวดน้อย"
    ใช้เทียบชื่อที่ตั้งในเว็บ K36 กับชื่อที่แกะจาก Telegram โดยไม่สนว่าใส่อีโมจิหรือไม่"""
    # เก็บเฉพาะตัวอักษร (L) ตัวเลข (N) และสระ/วรรณยุกต์ (M — จำเป็นสำหรับภาษาไทย)
    return "".join(c for c in str(text or "") if unicodedata.category(c)[0] in "LNM").lower()


def find_group_activity(chat_id, activity: str) -> dict | None:
    """หากิจกรรมที่ตั้งไว้ใน "ตั้งค่ากลุ่ม" (K36) ที่ตรงกับชื่อที่กดใน Telegram

    เทียบด้วยแก่นของคำ: ชื่อในเว็บ (ตัดอีโมจิแล้ว) ต้องอยู่ในชื่อจาก Telegram (ตัดอีโมจิ/จุดแล้ว)
    ดูกลุ่มที่กดมาก่อน (ตาม chat_id) ไม่รู้กลุ่ม → ไล่หาในทุกกลุ่มเช็คอิน · ชื่อยาวกว่าชนะ (เจาะจงกว่า)"""
    act = activity_core(activity)
    if not act:
        return None
    cid = norm_chat_id(chat_id)
    if cid in GROUPS_BY_CHAT:
        groups = [GROUPS_BY_CHAT[cid]]
    else:
        groups = [g for g in GROUPS_BY_CHAT.values() if g.get("type") == "checkin"]
    best: dict | None = None
    for g in groups:
        for a in g.get("activities", []):
            core = activity_core(a["name"])
            if core and core in act and (best is None or len(core) > len(activity_core(best["name"]))):
                best = a
        if best:
            break
    return best


def group_activity_limit(chat_id, activity: str) -> int | None:
    """เวลาพักสูงสุด (นาที) ตามที่ตั้งในเว็บ — ไม่เจอชื่อ / ตั้ง 0 → None = ไม่แจ้งเตือน"""
    a = find_group_activity(chat_id, activity)
    return (a["limit"] or None) if a else None


# ── 📺 เตือนคนไม่แชร์จอ ── พนักงานที่มีหน้างานวันนี้ อยู่ห้องทำงาน (ไม่ได้พัก) แต่ไม่ได้ "ถ่ายทอดสด"
# ปิดได้ด้วย env STREAM_ALERT=0
STREAM_ALERT_ENABLED = os.environ.get("STREAM_ALERT", "1").strip() != "0"
STREAM_GRACE_SEC = 0              # ไม่แชร์จอกี่วินาทีถึงเตือน (0 = เจอปุ๊บเตือนเลย ในรอบตรวจถัดไป ≤10 วิ)
STREAM_REPEAT_MIN = 5             # ยังไม่แชร์ → เตือนซ้ำทุกกี่นาที (ไม่จำกัดครั้ง จนกว่าจะแชร์)
# เพิ่งกดกลับที่นั่ง / เพิ่งเข้าห้องทำงาน → ให้เวลาเปิดแชร์จอก่อนกี่วินาที (กันแท็กคนที่เพิ่งกลับมานั่ง)
STREAM_AFTER_RETURN_SEC = 60
RETURNED_AT: dict[str, float] = {}  # discord_id → เวลาที่กดกลับที่นั่งล่าสุด
STREAM_CHECK_EVERY = 10           # เช็คทุกกี่วินาที (ดูสถานะห้องเสียงในหน่วยความจำ ไม่ได้ถาม Discord/ฐานข้อมูล ไม่หนัก)
# คนที่ไม่ต้องเตือน — ติ๊กในเว็บ K36 หน้า Discord → "เตือนแชร์จอ" (settings key stream_alert_exempt = [username,...])
STREAM_EXEMPT_KEY = "stream_alert_exempt"
STREAM_EXEMPT: set[str] = set()   # username ตัวพิมพ์เล็ก
# ห้องเสียงที่ไม่ต้องเตือน — เลือกในหน้าเดียวกัน (stream_alert_rooms = [channel_id,...]) · บอทส่งรายชื่อห้องให้เว็บใน stream_alert_room_list
STREAM_ROOMS_KEY = "stream_alert_rooms"
STREAM_ROOM_LIST_KEY = "stream_alert_room_list"
STREAM_EXEMPT_ROOMS: set[str] = set()


def parse_id_set(raw, old: set[str]) -> set[str]:
    """JSON array → set ของข้อความ · อ่านไม่ออก → ใช้ค่าเดิม (กันเตือนผิดเพราะค่าพัง)"""
    try:
        lst = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return old
    return {str(x).strip() for x in lst} if isinstance(lst, list) else set()


def info_limit(info: dict) -> int | None:
    """เวลาจำกัด (นาที) ของการพักครั้งนี้ ตามที่ตั้งไว้ในหน้าเว็บ K36"""
    return group_activity_limit(info.get("chat_id", ""), info.get("activity", ""))


def _overdue_names() -> set[str]:
    return {i["name"] for i in OUT_INFO.values()}


def activity_label(activity: str) -> str:
    """"🚽 ปวดหนัก" (break_reason จาก K36) → "ปวดหนัก" / "ปวดหนัก" → "ปวดหนัก" """
    a = (activity or "พัก").strip()
    head, _, rest = a.partition(" ")
    return rest if rest and not any(c.isalnum() for c in head) else a


def overdue_minutes(info: dict, end: datetime) -> tuple[int, int, int] | None:
    """(ใช้ไปกี่นาที, กำหนดกี่นาที, เกินกี่นาที) — ยังไม่เกิน/ไม่มีกำหนด คืน None
    นับเป็นวินาที: เกินไม่ถึงนาทีก็นับเป็น "เกิน 1 นาที" (นอกนั้นนับเต็มนาที)"""
    limit = info_limit(info)
    if limit is None or not info.get("start"):
        return None
    over_sec = (end - info["start"]).total_seconds() - limit * 60
    if over_sec <= 0:
        return None
    late = max(1, int(over_sec // 60))
    return limit + late, limit, late

# อีโมจิของกิจกรรม (ข้อความแจ้งพักใน Discord + หน้าชื่อเล่น) — ไม่ฝังในโค้ดแล้ว
# ใช้อีโมจิที่พิมพ์นำหน้าชื่อกิจกรรมใน "ตั้งค่ากลุ่ม" ของหน้าเว็บ K36 (เช่น "🚽 ปวดหนัก") → ดู activity_emoji()
BREAK_EMOJI_FALLBACK = "🚶"            # กิจกรรมที่ไม่ได้ตั้ง / ตั้งแล้วแต่ไม่ได้ใส่อีโมจิ
LEGACY_BREAK_EMOJIS = {"🍚", "🚽", "🚾", "🚬", "🚶"}   # อีโมจิรุ่นเก่า — ให้ยังล้างออกจากชื่อเล่นที่ค้างอยู่ได้


def leading_emoji(text: str) -> str:
    """อีโมจินำหน้าชื่อ: "🚽 ปวดหนัก" → "🚽" · "ปวดหนัก" → "" (รองรับอีโมจิหลายตัว/แบบมี variation selector)"""
    out = []
    for c in str(text or "").lstrip():
        cat = unicodedata.category(c)
        if c in ("\ufe0e", "\ufe0f", "\u200d"):           # variation selector / ZWJ เป็นส่วนหนึ่งของอีโมจิ
            out.append(c)
            continue
        if cat[0] in "LNM" or c.isspace():
            break
        if cat[0] in ("S", "C") or cat in ("Po", "Pd"):   # สัญลักษณ์/อีโมจิ + ตัวเชื่อม (ZWJ, VS16)
            out.append(c)
        else:
            break
    return "".join(out).strip()


def activity_emoji(activity: str, chat_id: str = "") -> str:
    """อีโมจิของกิจกรรมตามที่ตั้งในเว็บ (กลุ่มที่กดมาก่อน) — ไม่มี → 🚶"""
    a = find_group_activity(chat_id, activity)
    return (leading_emoji(a["name"]) if a else "") or BREAK_EMOJI_FALLBACK


def all_break_emojis() -> set[str]:
    """อีโมจิพักทั้งหมดที่บอทอาจเคยใส่หน้าชื่อ (ที่ตั้งในเว็บทุกกลุ่ม + รุ่นเก่า) — ใช้ตอนแกะ/ล้างชื่อเล่น"""
    out = set(LEGACY_BREAK_EMOJIS)
    for g in GROUPS_BY_CHAT.values():
        for a in g.get("activities", []):
            e = leading_emoji(a["name"])
            if e:
                out.add(e)
    return out


# ---------------------------------------------------------------------------
# กิจกรรม → ย้ายไปห้องเสียง Discord อัตโนมัติ
# ไม่ฝังในโค้ดแล้ว — ตั้ง "ห้องปลายทาง" (Discord channel ID) ต่อกิจกรรม ได้จากหน้าเว็บ K36 → ตั้งค่ากลุ่ม → แก้ไข
# เว้นว่าง = กิจกรรมนั้นไม่ย้ายห้อง
# ---------------------------------------------------------------------------
def destination_channel_ids() -> set[str]:
    """ห้องปลายทางทั้งหมดที่ตั้งไว้ในเว็บ (ทุกกลุ่ม) — ไม่นับเป็นห้องทำงาน"""
    return {a["move_channel"] for g in GROUPS_BY_CHAT.values()
            for a in g.get("activities", []) if a.get("move_channel")}


def activity_move_channel(activity: str, chat_id: str = "") -> str:
    """channel ID ที่ต้องย้ายไปเมื่อกดกิจกรรมนี้ (ตามที่ตั้งในกลุ่มที่กดมา) — ไม่ตั้ง → "" """
    a = find_group_activity(chat_id, activity)
    return (a.get("move_channel") or "") if a else ""


def is_destination(channel_id) -> bool:
    """ห้องปลายทาง (ห้องกินข้าว) — ไม่นับเป็นห้องทำงาน"""
    return str(channel_id) in destination_channel_ids()


# ── 🏷️ ชื่อเล่นพนักงาน = [อีโมจิพัก][สีเว็บวันนี้][ชื่อเดิม] ── เช่น "🚽🟣👑 LAYLA" (รายละเอียดใน nick.py)
# บอทต้องมีสิทธิ์ Manage Nicknames และ role สูงกว่าพนักงาน
# NICK_STATUS=0 → ปิดอีโมจิพัก / WEB_NICK=0 → ปิดสีเว็บ
NICK_STATUS_ENABLED = os.environ.get("NICK_STATUS", "1").strip() != "0"
WEB_NICK_ENABLED = os.environ.get("WEB_NICK", "1").strip() != "0"
# ปรับสีชื่อ "ตอนมีเหตุ" ไม่ใช่วนเช็ค: แอดมินกดบันทึกในเว็บ (Realtime ตาราง settings / users / chatcount_settings)
# หรือถึงเวลาเปลี่ยนกะ (นาฬิกาปลุกจากเวลาเปิด-ปิดกะในหน้าตั้งค่าระบบ) — ตัวเลขนี้คือ "สำรอง" เผื่อสัญญาณหลุด
WEB_NICK_SYNC_EVERY = 300         # วินาที (เดิม 15 = วนถามฐานข้อมูล 4 ครั้ง/นาที)
# ถูก set เมื่อข้อมูลพนักงานเปลี่ยน → รอบปรับชื่อทำงานทันที (ไม่ต้องรอครบ 1 นาที)
NICK_SYNC_NOW = asyncio.Event()
NICK_RETRY_AFTER = 300            # เปลี่ยนชื่อไม่ได้ → รอกี่วินาทีค่อยลองใหม่
# อีโมจิหน้าชื่อใส่ทุกกิจกรรม (รวมกิจกรรมที่ย้ายห้อง เช่น กินข้าว) ตามอีโมจิที่ตั้งในเว็บ

WEB_EMOJI: dict[str, str] = nickname.web_emoji_map([])   # ชื่อเว็บ(ตัวเล็ก) → สี
REGISTRY_DIRTY = True             # ทะเบียนกะ/เว็บ/แผนกในหน้าตั้งค่าระบบเปลี่ยน → โหลดใหม่รอบถัดไป
# อีโมจิสีเว็บ "ทุกตัวที่เคยใช้" — ตอนแอดมินเปลี่ยนสี (🟡→🟧) ต้องยังรู้จักตัวเก่าเพื่อถอดออกจากชื่อ
# ไม่งั้นบอทคิดว่า 🟡 เป็นส่วนหนึ่งของชื่อ แล้วแปะ 🟧 เพิ่มข้างหน้า → เห็น 2 อัน  (เก็บลง settings ให้รีสตาร์ทแล้วไม่ลืม)
WEB_EMOJI_HISTORY: set[str] = set()
WEB_EMOJI_HISTORY_KEY = "botlink_web_emoji_history"
_web_emoji_history_loaded = False


async def sync_web_emoji_history() -> None:
    """รวมอีโมจิชุดปัจจุบันเข้าประวัติ และบันทึกลง settings เมื่อมีตัวใหม่"""
    global _web_emoji_history_loaded
    if not supabase:
        return
    if not _web_emoji_history_loaded:
        try:
            res = await sb(lambda: supabase.from_("settings").select("value").eq("key", WEB_EMOJI_HISTORY_KEY).execute())
            raw = ((res.data or [{}])[0] or {}).get("value")
            old = json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw or [])
            WEB_EMOJI_HISTORY.update(str(x) for x in old if x)
            _web_emoji_history_loaded = True
        except Exception as e:
            logger.warning(f"[WEB_NICK] โหลดประวัติอีโมจิไม่ได้: {e}")
    before = set(WEB_EMOJI_HISTORY)
    WEB_EMOJI_HISTORY.update(v for v in WEB_EMOJI.values() if v)
    if WEB_EMOJI_HISTORY != before and _web_emoji_history_loaded:
        try:
            await sb(lambda: supabase.from_("settings").upsert(
                {"key": WEB_EMOJI_HISTORY_KEY, "value": json.dumps(sorted(WEB_EMOJI_HISTORY), ensure_ascii=False)},
                on_conflict="key").execute())
            logger.info(f"[WEB_NICK] จำอีโมจิสีเว็บเพิ่ม: {''.join(sorted(WEB_EMOJI_HISTORY - before))}")
        except Exception as e:
            logger.warning(f"[WEB_NICK] บันทึกประวัติอีโมจิไม่ได้: {e}")


def known_web_emojis() -> set[str]:
    return nickname.all_web_emojis(WEB_EMOJI) | WEB_EMOJI_HISTORY


async def load_registry_from_k36() -> None:
    """ทะเบียนกะ / เว็บ / แผนก จากหน้า "ตั้งค่าระบบ" ของ K36 (ตาราง settings) — โหลดเฉพาะตอนมีการบันทึกใหม่"""
    global REGISTRY_DIRTY
    if not supabase:
        return
    try:
        res = await sb(lambda: supabase.from_("settings").select("key, value")
                       .or_("key.in.(" + ",".join(nickname.REGISTRY_KEYS) + "),key.like.open_time_*,key.like.close_time_*")
                       .execute())
    except Exception as e:
        logger.warning(f"[REGISTRY] โหลดทะเบียนกะ/เว็บ/แผนกไม่ได้ ใช้ค่าเดิม: {e}")
        return
    rows = {r["key"]: r.get("value") for r in (res.data or [])}
    reg = nickname.load_registry(rows)
    nickname.set_registry(reg)
    REGISTRY_DIRTY = False
    logger.info(f"[REGISTRY] กะ {list(reg.shift_ids)} · เว็บ {len(reg.teams)} · แผนก {list(reg.depts)}")
# discord_id → [เว็บงานหลัก, (งานรอง / เว็บอื่นที่ตั้งรวม)] ([] = ไม่มีสี: ไม่ได้จัดหน้าที่ / ไม่มีชื่อ)
# ไม่มี key = ยังโหลดตารางไม่ได้ (เช่น เพิ่งเปิดบอท / ฐานข้อมูลล่ม) → ไม่แตะสีเดิม
TODAY_WEB: dict[str, list[str]] = {}


async def load_today_webs() -> None:
    """อ่านสีเว็บ + ตารางหน้าที่ของวันนี้จาก K36 แล้วคำนวณว่าใครทำเว็บไหน"""
    global WEB_EMOJI, TODAY_WEB, STREAM_EXEMPT, STREAM_EXEMPT_ROOMS
    if not supabase or not EMPLOYEES:
        return
    if REGISTRY_DIRTY:
        await load_registry_from_k36()
    try:
        # อ่านสดทุกครั้ง (รอบนี้มาเพราะมีคนกดบันทึก — ค่าที่ระบบนับแชทจำไว้อาจยังเก่า)
        res = await sb(lambda: supabase.from_("chatcount_settings").select("webs").eq("id", 1).execute())
        webs = ((res.data or [{}])[0] or {}).get("webs")
        # จุดสี: ตั้งค่าระบบ → รายการเว็บ (team_list[].emoji) ก่อน · ยังไม่เคยตั้งที่นั่น → ค่าเดิมในหน้านับแชท
        # อ่าน team_list ไม่ได้ → ใช้แค่ค่าจากหน้านับแชท (เหมือนเดิม)
        team_raw = None
        try:
            tl = await sb(lambda: supabase.from_("settings").select("value").eq("key", "team_list").execute())
            team_raw = ((tl.data or [{}])[0] or {}).get("value")
        except Exception as e:
            logger.warning(f"[WEB_NICK] อ่านจุดสีจากรายการเว็บไม่ได้ ใช้ค่าจากหน้านับแชท: {e}")
        WEB_EMOJI = nickname.web_emoji_map(merge_team_emojis(team_raw, webs))
        await sync_web_emoji_history()
    except Exception as e:
        logger.warning(f"[WEB_NICK] โหลดสีเว็บไม่ได้ ใช้ค่าเดิม: {e}")
    now = get_thai_time()
    keys = sorted({k for emp in EMPLOYEES.values() for k in nickname.roster_keys(emp, now)} | {STREAM_EXEMPT_KEY, STREAM_ROOMS_KEY})
    try:
        res = await sb(lambda: supabase.from_("settings").select("key, value").in_("key", keys).execute())
    except Exception as e:
        logger.warning(f"[WEB_NICK] โหลดตารางหน้าที่ไม่ได้: {e}")
        return
    rows = {r["key"]: r.get("value") for r in (res.data or [])}
    try:
        lst = json.loads(rows.pop(STREAM_EXEMPT_KEY, None) or "[]")
        exempt = {str(x).strip().lower() for x in lst} if isinstance(lst, list) else set()
    except (TypeError, ValueError):
        exempt = STREAM_EXEMPT
    if exempt != STREAM_EXEMPT:
        logger.info(f"[STREAM] ไม่ต้องเตือนแชร์จอ {len(exempt)} คน: {', '.join(sorted(exempt)) or '-'}")
        STREAM_EXEMPT = exempt
    rooms = parse_id_set(rows.pop(STREAM_ROOMS_KEY, None), STREAM_EXEMPT_ROOMS)
    if rooms != STREAM_EXEMPT_ROOMS:
        logger.info(f"[STREAM] ห้องที่ไม่ต้องเตือนแชร์จอ {len(rooms)} ห้อง")
        STREAM_EXEMPT_ROOMS = rooms
    sources: dict[str, str] = {}
    new = nickname.resolve_today_webs(EMPLOYEES, rows, now, sources)
    # log เฉพาะคนที่เว็บเปลี่ยน (บอกด้วยว่าเอามาจากตารางไหน — ไว้ตรวจเวลาสีไม่ตรง)
    if TODAY_WEB:
        for did in sorted(set(new) | set(TODAY_WEB), key=lambda d: NAME_BY_DISCORD.get(d, d)):
            if new.get(did) != TODAY_WEB.get(did) and did in new:
                webs = "+".join(new[did]) or "ไม่มีเว็บ"
                logger.info(f"[WEB_NICK] {NAME_BY_DISCORD.get(did, did)}: {webs}"
                            + (f" (จาก {sources[did]})" if did in sources else ""))
    elif new:
        logger.info(f"[WEB_NICK] โหลดหน้าที่วันนี้แล้ว: มีเว็บ {sum(1 for v in new.values() if v)} คน")
    TODAY_WEB = new


def web_emoji_for(team: str) -> str:
    return WEB_EMOJI.get((team or "").strip().lower(), "")


def web_prefix_for(teams: list[str]) -> str:
    """สีหน้าชื่อ เช่น ["PG688", "F168"] → "🟣🟠" (สีซ้ำ/ไม่มีสี ตัดทิ้ง)"""
    out = []
    for t in teams or []:
        e = web_emoji_for(t)
        if e and e not in out:
            out.append(e)
    return "".join(out)


def get_emoji(activity: str, is_return: bool, chat_id: str = "") -> str:
    if is_return:
        return "✅"
    return activity_emoji(activity, chat_id)


def get_break_reason(activity: str) -> str:
    """break_reason ที่บันทึกลง K36 = ชื่อกิจกรรมตามที่กดใน Telegram (ไม่ใส่อีโมจิ)
    หน้าเว็บจะเอาชื่อนี้ไปเทียบกับ "ตั้งค่ากลุ่ม" เพื่อดูเวลาจำกัด"""
    return (activity or "พัก").strip()


# โซนเวลา
#   TG_TZ = โซนของเวลาที่บอทเช็คอินฝั่ง Telegram พิมพ์มาในข้อความ = เวลาไทย (UTC+7)
#           (ตรวจกับข้อความจริงแล้ว: ข้อความส่ง 23:11 ไทย เวลาในข้อความก็ 23:11 → ไม่ต้องแปลงโซน)
#   TH_TZ = โซนไทย (UTC+7) ที่ใช้เก็บลง DB และแสดงใน Discord
# ถ้าวันหนึ่งบอทต้นทางเปลี่ยนไปใช้โซนอื่น ตั้ง env TELEGRAM_TZ_OFFSET ได้เลย (เช่น 8 = เวลาจีน) ไม่ต้องแก้โค้ด
# (TH_TZ import มาจาก chat_count.py — ประกาศไว้ที่เดียว)
try:
    _TG_OFFSET_HOURS = float(os.environ.get("TELEGRAM_TZ_OFFSET", "7"))
except ValueError:
    _TG_OFFSET_HOURS = 7.0
TG_TZ = timezone(timedelta(hours=_TG_OFFSET_HOURS))


def get_thai_time() -> datetime:
    """คืน datetime ปัจจุบันในโซนเวลาไทย (UTC+7)"""
    return datetime.now(TH_TZ)


def get_break_date_from_time(dt: datetime) -> str:
    """คืน break_date จาก datetime — ถ้าก่อน 08:00 ไทย ถือว่าเป็นวันก่อนหน้า (กะดึกที่เริ่มเมื่อวาน)"""
    if dt.hour < 8:
        dt = dt - timedelta(days=1)
    return dt.strftime("%Y-%m-%d")


def parse_telegram_timestamp(ts_str: str | None) -> datetime | None:
    """แปลง timestamp จากข้อความ Telegram ("dd/mm HH:MM:SS" ในโซน TG_TZ) เป็น datetime ไทย (UTC+7)

    ข้อความไม่มีปีมาด้วย และบางทีเป็น dd/mm บางทีเป็น mm/dd
    → ลองทุกแบบ (ปีที่แล้ว/ปีนี้/ปีหน้า × dd/mm/mm/dd) แล้วเลือกอันที่ใกล้เวลาปัจจุบันที่สุด
    [FIX] เดิมใช้ปีปัจจุบันอย่างเดียว ข้อความ 31/12 ที่ประมวลผลหลังเที่ยงคืนปีใหม่จะกลายเป็นปลายปีหน้า"""
    if not ts_str:
        return None
    try:
        parts = ts_str.strip().split()
        date_part, time_part = parts[0], parts[1]
        a, b = map(int, date_part.split('/'))
        h, m, s = map(int, time_part.split(':'))
        today = datetime.now(TG_TZ)                      # เทียบในโซนเดียวกับข้อความ

        best: datetime | None = None
        best_diff = float("inf")
        for year in (today.year - 1, today.year, today.year + 1):
            for month, day in ((b, a), (a, b)):          # dd/mm ก่อน (ถ้าใกล้เท่ากันใช้ dd/mm)
                try:
                    dt = datetime(year, month, day, h, m, s, tzinfo=TG_TZ)
                except ValueError:
                    continue
                diff = abs((dt - today).total_seconds())
                if diff < best_diff:
                    best, best_diff = dt, diff

        if best is None:
            return None
        best = best.astimezone(TH_TZ)                    # แปลงเป็นเวลาไทย (ถ้า TG_TZ = +7 อยู่แล้ว ค่าไม่เปลี่ยน)
        logger.info(f"[parse_timestamp] {ts_str!r} (UTC{_TG_OFFSET_HOURS:+g}) → {best.strftime('%Y-%m-%d %H:%M:%S')} ไทย")
        return best
    except Exception as e:
        logger.warning(f"[parse_telegram_timestamp] parse failed: {ts_str!r} — {e}")
        return None


# ตารางที่บันทึกการพัก
#   break_logs     = ตารางหลัก บันทึกโดย botlink คนเดียว → K36 ดึงไปแสดง
#   break_sessions = ตารางเดิม เขียนสำเนาไว้ให้ checkin-bot-render ใช้แจ้งเตือนพักนานต่อได้
BREAK_TABLES = ["break_logs", "break_sessions"]


# ล็อก "ต่อคน" — งานของคนเดียวกัน (บันทึก DB + แจ้ง/ย้ายห้อง Discord) ทำทีละอย่างตามลำดับที่กด
# เช่น กด "ไปกินข้าว" แล้ว "กลับที่นั่ง" ติดๆ กัน → ต้องย้ายไปห้องกินข้าวให้เสร็จก่อน แล้วค่อยย้ายกลับ
# (คนละคนทำพร้อมกันได้ ไม่ต้องรอคิวกัน — ตอนเปลี่ยนกะที่กดพร้อมกันหลายคน จะไม่ช้า)
_person_locks: dict[str, asyncio.Lock] = {}


def person_lock(key: str) -> asyncio.Lock:
    lock = _person_locks.get(key)
    if lock is None:
        lock = _person_locks[key] = asyncio.Lock()
    return lock


def _find_open_break_ids(table: str, staff_name: str, now: datetime) -> list:
    """id ของ record พักที่ยังไม่ปิดของคนนี้ (วันนี้ + เมื่อวาน)"""
    break_date = get_break_date_from_time(now)
    prev_date = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    res = supabase.from_(table) \
        .select("id") \
        .eq("staff_name", staff_name) \
        .in_("break_date", [break_date, prev_date]) \
        .is_("break_end", "null") \
        .execute()
    return [r["id"] for r in (res.data or [])]


def _close_break_ids(table: str, ids: list, now: datetime) -> None:
    supabase.from_(table) \
        .update({"break_end": now.isoformat()}) \
        .in_("id", ids) \
        .execute()


def _open_break_in(table: str, staff_name: str, reason: str, now: datetime, chat_id: str = "") -> None:
    break_date = get_break_date_from_time(now)

    # ลองใหม่หลังครั้งก่อนบันทึกได้จริงแต่ตอบกลับหลุด → มีแล้ว ไม่ต้องเพิ่มซ้ำ (และห้ามไปปิดของตัวเอง)
    have = supabase.from_(table).select("id").eq("staff_name", staff_name) \
        .eq("break_start", now.isoformat()).limit(1).execute()
    if have.data:
        logger.info(f"[{table}] {staff_name} มี record เริ่มพักเวลานี้อยู่แล้ว → ข้าม")
        return

    # ถ้ายังมี record ที่ยังไม่ปิดอยู่ → ปิดก่อนแล้วเปิดใหม่ (กรณีบอท Telegram รีเซทข้ามตี 1)
    ids = _find_open_break_ids(table, staff_name, now)
    if ids:
        _close_break_ids(table, ids, now)
        logger.info(f"[{table}] {staff_name} มี record ค้าง {len(ids)} รายการ → ปิดแล้วเปิดใหม่")

    row = {
        "staff_name": staff_name,
        "break_start": now.isoformat(),
        "break_date": break_date,
        "break_reason": reason,
    }
    if table == BREAK_TABLES[0] and chat_id:
        row["chat_id"] = chat_id            # กลุ่มที่กดมา → K36 ใช้แยกเวลาจำกัดต่อกลุ่ม (เฉพาะ break_logs)
    supabase.from_(table).insert(row).execute()
    logger.info(f"[{table}] {staff_name} เริ่มพัก ({reason}) break_date={break_date} เวลา={now.strftime('%H:%M:%S')}")


def _close_break_in(table: str, staff_name: str, now: datetime) -> None:
    ids = _find_open_break_ids(table, staff_name, now)
    if not ids:
        logger.info(f"[{table}] {staff_name} ไม่มี record พักที่เปิดอยู่")
        return
    _close_break_ids(table, ids, now)
    logger.info(f"[{table}] {staff_name} กลับแล้ว ปิด {len(ids)} record เวลา={now.strftime('%H:%M:%S')}")


async def supabase_open_break(staff_name: str, activity: str, timestamp_str: str | None = None,
                              chat_id: str = "") -> None:
    """บันทึกเริ่มพักลงทุกตารางใน BREAK_TABLES (ตารางหนึ่งพัง อีกตารางยังบันทึกได้)"""
    if not supabase:
        return
    now = parse_telegram_timestamp(timestamp_str) or get_thai_time()
    reason = get_break_reason(activity)
    cid = norm_chat_id(chat_id)
    for table in BREAK_TABLES:
        await _break_write(table, staff_name, "เริ่มพัก",
                           lambda t=table: _open_break_in(t, staff_name, reason, now, cid))


async def _break_logged(staff_name: str, timestamp_str: str | None) -> bool:
    """มี record การพักของคนนี้ที่เริ่มเวลานี้อยู่แล้วไหม (ใช้กันลงซ้ำตอนเก็บตกข้อความหลังรีสตาร์ท)"""
    if not supabase:
        return False
    start = parse_telegram_timestamp(timestamp_str)
    if not start:
        return False
    try:
        res = await sb(lambda: supabase.from_(BREAK_TABLES[0]).select("id")
                       .eq("staff_name", staff_name).eq("break_start", start.isoformat()).limit(1).execute())
        return bool(res.data)
    except Exception as e:
        logger.warning(f"[REPLAY] เช็ค record พักไม่ได้: {e}")
        return True          # เช็คไม่ได้ → ไม่เสี่ยงลงซ้ำ


BREAK_WRITE_TRIES = 3                 # บันทึกพักไม่สำเร็จ (เน็ต/ฐานข้อมูลสะดุด) → ลองใหม่กี่ครั้ง
BREAK_WRITE_BACKOFF = (1, 3)          # รอกี่วินาทีก่อนลองครั้งที่ 2, 3


async def _break_write(table: str, staff_name: str, what: str, fn) -> None:
    """เขียนพักลงตารางเดียว: พลาด → ลองใหม่ · ลองครบแล้วยังไม่ได้ → แจ้งห้องสถานะบอท (ไม่งั้นรายการค้างเงียบๆ)"""
    for attempt in range(BREAK_WRITE_TRIES):
        try:
            await sb(fn)
            if attempt:
                logger.info(f"[{table}] {what}ของ {staff_name} สำเร็จในครั้งที่ {attempt + 1}")
            return
        except Exception as e:
            err = e
            logger.warning(f"[{table}] {what}ของ {staff_name} ไม่สำเร็จ (ครั้งที่ {attempt + 1}): {e}")
            if attempt < BREAK_WRITE_TRIES - 1:
                await asyncio.sleep(BREAK_WRITE_BACKOFF[min(attempt, len(BREAK_WRITE_BACKOFF) - 1)])
    logger.error(f"[{table}] {what}ของ {staff_name} ไม่สำเร็จ ลอง {BREAK_WRITE_TRIES} ครั้งแล้ว: {err}")
    try:
        await discord_bot.send_status(f"⚠️ {what}ของ **{staff_name}** ลงตาราง `{table}` ไม่สำเร็จ "
                                      f"(ลอง {BREAK_WRITE_TRIES} ครั้ง) — ตรวจรายการพักของคนนี้ใน K36\n"
                                      f"`{type(err).__name__}: {str(err)[:150]}`")
    except Exception:
        pass


async def supabase_close_break(staff_name: str, timestamp_str: str | None = None) -> None:
    """ปิด break_end ให้ record ที่ยังเปิดอยู่ของคนนี้ ในทุกตารางใน BREAK_TABLES"""
    if not supabase:
        return
    now = parse_telegram_timestamp(timestamp_str) or get_thai_time()
    for table in BREAK_TABLES:
        # ปิดซ้ำได้ปลอดภัย: หา record ที่ยังเปิดอยู่ใหม่ทุกครั้ง
        await _break_write(table, staff_name, "ปิดพัก", lambda t=table: _close_break_in(t, staff_name, now))


def parse_message(text: str, group_name: str, chat_id: str = "") -> dict | None:
    if not text:
        return None

    # Skip error/failed messages (❌ with ไม่สามารถ)
    if "❌" in text and ("ไม่สามารถ" in text or "失败" in text):
        return None

    # Extract Telegram ID — supports both plain and markdown-wrapped:
    # "รหัสผู้ใช้：12345"  or  "**รหัสผู้ใช้：** `12345`"
    tid_match = TID_RE.search(text)
    if not tid_match:
        return None

    activity = None

    # Format A: check-in success with backticks  "✅ **ลงทะเบียนสำเร็จ：** `ปวดหนัก`"
    a_match = re.search(r"ลงทะเบียนสำเร็จ[：:][^`]*`([^`]+)`", text)
    if a_match:
        activity = a_match.group(1).strip()

    # Format A2: check-in success without backticks  "✅ ลงทะเบียนสำเร็จ：ปวดหนัก 06/09 16:14:07"
    if not activity:
        a2_match = re.search(r"ลงทะเบียนสำเร็จ[：:]\s*([^\s\d/][^\s\d/]*)", text)
        if a2_match:
            activity = a2_match.group(1).strip()

    # Format B: กลับที่นั่ง  "ลงทะเบียนสำหรับ กลับที่นั่ง สำเร็จ"
    if not activity:
        b_match = re.search(r"ลงทะเบียนสำหรับ\s+(.+?)\s+สำเร็จ", text)
        if b_match:
            activity = b_match.group(1).strip()

    # Format C: plain  "ลงทะเบียนสำหรับ <activity>" without สำเร็จ
    if not activity:
        c_match = re.search(r"ลงทะเบียนสำหรับ\s+(\S+)", text)
        if c_match:
            activity = c_match.group(1).strip()

    if not activity:
        return None

    # Strip location suffix e.g. "ปวดน้อย.สูบบุหรี่" → "ปวดน้อย"
    activity = activity.split(".")[0].strip()

    is_return = any(kw in activity for kw in RETURN_KEYWORDS)

    ts_match = re.search(r"(\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})", text)
    # ไม่มีเวลาในข้อความ → ใช้เวลาปัจจุบัน "ในโซนเดียวกับข้อความ Telegram" (จะถูกแปลงเป็นไทยทีหลังเหมือนกัน)
    timestamp = ts_match.group(1) if ts_match else datetime.now(TG_TZ).strftime("%d/%m %H:%M:%S")

    dur_match = re.search(r"เวลากิจกรรมนี้[：:][^`]*`([^`]+)`", text)
    duration = dur_match.group(1) if dur_match else None

    # เวลาจำกัดที่บอทเช็คอินบอกมาในข้อความ เช่น "เวลาจำกัดสำหรับกิจกรรมครั้งนี้：6 นาที" (ใช้แทนค่าในโค้ดถ้ามี)
    lim_match = re.search(r"เวลาจำกัด[^：:\n]*[：:]\s*(\d+)\s*นาที", text)
    limit = int(lim_match.group(1)) if lim_match else None

    return {
        "telegram_id": tid_match.group(1),
        "activity": "กลับที่นั่ง" if is_return else activity,
        "is_return": is_return,
        "timestamp": timestamp,
        "duration": duration,
        "limit": limit,
        "group_name": group_name,
        "chat_id": chat_id,
    }


# ข้อความแจ้งพักของบอทใน Discord:  "{emoji} **ชื่อ** ไป...\n> 🕐 HH:MM"
#                                   "✅ **ชื่อ** กลับที่นั่งแล้ว\n> 🕐 HH:MM"
# (ข้อความรุ่นเก่ามี " · 📌 ชื่อกลุ่ม" ต่อท้าย — ยังจับได้ เพื่อให้ลบข้อความเก่าที่ค้างอยู่ได้ด้วย)
# ต้องตรงทั้งข้อความ ไม่ใช่แค่บางส่วน — กันไปจับข้อความอื่นของบอท (สถานะ / นับแชท)
_BREAK_MSG_RE = re.compile(
    r"[^\s*]+ \*\*(.+?)\*\* (กลับที่นั่งแล้ว|ไป)[^\n]*\n> 🕐 \d{1,2}:\d{2}(?: · 📌 [^\n]*)?"
)


_OVERDUE_RE = re.compile(r"[⏰⏳] <@!?\d+> \*\*(.+?)\*\* .* (?:เกินเวลาแล้ว|ใกล้ครบเวลา)")
_STREAM_RE = re.compile(r"📺 <@!?\d+> \*\*(.+?)\*\* ยังไม่ได้แชร์จอ")
_LATE_RE = re.compile(r"⏰ <@!?\d+> \*\*(.+?)\*\* .* กลับช้าไป \d+ นาที")
# แจ้ง "แชทรอคำตอบถูกโยน" จากบอทกระจายแชท K36 (ตอบใต้ "ไป..." หรือส่งเป็น **ชื่อ** ⚠️ ...)
_SS_NOTICE_RE = re.compile(r"(?:\*\*\S+\*\* )?⚠️ มีลูกค้ารอคำตอบ")
SS_NOTICE_MAX_AGE = 6 * 3600   # พักนานสุดที่บอทกระจายแชทถือว่ายังพัก (6 ชม.) — เกินนี้ + เวลาลบ ถือว่าค้าง


def parse_break_message(m, bot_user_id) -> tuple[str, str] | None:
    """ถ้าเป็นข้อความแจ้งพักของบอท คืน (ชื่อ, "กลับที่นั่งแล้ว" หรือ "ไป") ไม่ใช่คืน None
    ใช้ร่วมกันทั้งตัวเก็บกวาดอัตโนมัติ และคำสั่ง /clear_break_messages"""
    if bot_user_id is None or m.author.id != bot_user_id:
        return None
    mt = _BREAK_MSG_RE.fullmatch((m.content or "").strip())   # ไม่ตรงรูปแบบ = ไม่ใช่ข้อความแจ้งพัก
    return (mt.group(1), mt.group(2)) if mt else None


# ---------------------------------------------------------------------------
# Discord bot
# ---------------------------------------------------------------------------
_out_restored = False     # โหลดรายชื่อคนที่ยังพักอยู่จาก K36 เสร็จแล้วหรือยัง (ก่อนนั้นห้ามคืนชื่อ)
STATUS_CHANNEL_ID = int(os.environ.get("DISCORD_STATUS_CHANNEL_ID", "0") or "0")


class ActivityBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.voice_states = True
        # 📊 นับแชท ต้องอ่านข้อความรีพลาย → ต้องเปิด MESSAGE CONTENT INTENT ใน Discord Developer Portal ด้วย
        intents.message_content = True
        super().__init__(intents=intents)
        self._ready_event = asyncio.Event()
        self.tree = discord.app_commands.CommandTree(self)

        # ระบบจำห้องทำงานแบบนับเวลา รายชั่วโมง
        # member_id → (channel_id, join_timestamp) — ห้องที่กำลังอยู่ตอนนี้
        self._voice_join_time: dict[int, tuple[int, float]] = {}
        # member_id → {channel_id: วินาทีที่อยู่} — สะสมไว้ตลอดชั่วโมงนี้
        self._hour_time: dict[int, dict[int, float]] = defaultdict(lambda: defaultdict(float))
        # ชั่วโมงปัจจุบัน (0-23) เพื่อรู้เมื่อขึ้นชั่วโมงใหม่
        self._current_hour: int = get_thai_time().hour
        # member_id → channel_id ห้องที่แจ้งกิจกรรมล่าสุด (ใช้สำหรับ "กลับที่นั่ง")
        self._last_notified_channel: dict[int, int] = {}
        # member_id → discord.Message ของกิจกรรมล่าสุด (ใช้สำหรับ reply ตอนกลับที่นั่ง)
        self._last_activity_message: dict[int, discord.Message] = {}
        # member_id → ข้อความ "แชทที่ยังไม่ได้ตอบถูกโยน" (จากบอทกระจายแชท K36) — ลบพร้อมชุดข้อความพักตอนกลับ
        self._ss_notice_msgs: dict[int, list] = {}
        # ── ห้องที่ต้องย้ายกลับ ──
        # [FIX] เดิมใช้ "ห้องที่อยู่นานสุดในชั่วโมงนี้" อย่างเดียว ซึ่งถูกล้างทุกต้นชั่วโมง
        #       → กินข้าวข้ามชั่วโมง (เช่น ไป 12:50 กลับ 13:10) บอทหาห้องเดิมไม่เจอ ไม่ย้ายกลับ
        #       → และถ้าชั่วโมงนั้นย้ายห้องมา ก็ย้ายกลับผิดห้อง
        # member_id → ห้องที่อยู่ "ตอนบอทย้ายไปห้องกินข้าว" (ห้องเดิมจริงๆ)
        self._return_channel: dict[int, int] = {}
        # member_id → ห้องทำงานล่าสุดที่อยู่ (ไม่นับห้องกินข้าว) — ไม่ถูกล้างรายชั่วโมง
        self._last_work_channel: dict[int, int] = {}
        # ── เตือนไม่แชร์จอ ── member_id → {"since", "last", "count"}
        self._no_stream: dict[int, dict] = {}
        # ── แจ้งเตือนพักเกินเวลา ── member_id → ข้อความแจ้งเตือนที่ส่งไป (ลบทิ้งตอนกดกลับ)
        # member_id → ข้อความเตือนทั้งหมดของการพักครั้งนี้ (ค้างไว้ให้เห็นภาพรวม แล้วลบพร้อมชุดไป-กลับหลัง 2 ชม.)
        self._overdue_msgs: dict[int, list] = {}
        # ── ชื่อเล่น ── member_id → อีโมจิพักที่ต้องแสดง (None = ไม่ได้พัก / กลับแล้ว)
        self._break_emoji: dict[int, str | None] = {}
        # เปลี่ยนชื่อไม่ได้ (role สูงกว่าบอท) → member_id: เวลาที่ลองล่าสุด
        # พักไว้ 5 นาทีค่อยลองใหม่ (ถ้าแอดมินแก้ลำดับ role แล้ว จะใช้ได้เองโดยไม่ต้องรีสตาร์ทบอท)
        self._nick_forbidden: dict[int, float] = {}
        # channel_id → เวลาที่แจ้งกลับที่นั่งล่าสุด (ตัวเก็บกวาดตรวจเฉพาะห้องเหล่านี้)
        self._sweep_channels: dict[int, float] = {}

    async def setup_hook(self):
        self._commands_synced = False

    async def _sync_commands(self):
        """ลงทะเบียน slash command แบบ "ต่อเซิร์ฟเวอร์" → ขึ้นในเมนู / ทันที (แบบ global อาจรอนาน)
        แล้วล้างชุด global เก่าทิ้ง กันคำสั่งขึ้นซ้ำ 2 อัน"""
        if self._commands_synced:
            return
        self._commands_synced = True
        try:
            for g in self.guilds:
                self.tree.copy_global_to(guild=g)
                cmds = await self.tree.sync(guild=g)
                logger.info(f"[COMMANDS] ลงทะเบียน {len(cmds)} คำสั่งในเซิร์ฟเวอร์ '{g.name}': {', '.join('/' + c.name for c in cmds)}")
            self.tree.clear_commands(guild=None)
            await self.tree.sync()
        except discord.Forbidden:
            logger.error("[COMMANDS] ลงทะเบียนคำสั่งไม่ได้ — ต้องเชิญบอทใหม่ด้วย scope 'applications.commands'")
        except Exception as e:
            logger.error(f"[COMMANDS] ลงทะเบียนคำสั่งไม่สำเร็จ: {e}")

    async def on_ready(self):
        logger.info(f"Discord bot ready: {self.user}")
        now = time_module.time()
        count = 0
        for guild in self.guilds:
            for channel in guild.voice_channels:
                for member in channel.members:
                    if not is_destination(channel.id):
                        # on_ready เกิดซ้ำได้ตอน Discord reconnect → ถ้ายังอยู่ห้องเดิม ไม่ต้องรีเซ็ตเวลาที่นับไว้
                        prev = self._voice_join_time.get(member.id)
                        if prev is None or prev[0] != channel.id:
                            self._voice_join_time[member.id] = (channel.id, now)
                        self._last_work_channel[member.id] = channel.id
                        count += 1
        if count:
            logger.info(f"Snapshot: found {count} member(s) already in voice channels")
        self._ready_event.set()          # ⚠️ ต้องถึงบรรทัดนี้เสมอ — งาน Telegram/นับแชท รอสัญญาณนี้อยู่
        await self._sync_commands()
        if STREAM_ALERT_ENABLED and not getattr(self, "_stream_started", False):
            self._stream_started = True
            spawn(self._stream_loop())
        if OVERDUE_ALERT_ENABLED and not getattr(self, "_overdue_started", False):
            self._overdue_started = True
            spawn(self._overdue_loop())
        if (WEB_NICK_ENABLED or NICK_STATUS_ENABLED) and not getattr(self, "_nick_sync_started", False):
            self._nick_sync_started = True
            spawn(self._nick_sync_loop())
        if BREAK_MSG_DELETE_AFTER >= 0 and not getattr(self, "_sweeper_started", False):
            self._sweeper_started = True
            spawn(self._break_sweeper())

    SWEEP_EVERY = 120          # วินาที
    # ห้องที่มีคนกลับที่นั่ง จะถูกตรวจต่อไปจนเลยเวลาลบ + 30 นาที (ต้องนานกว่าเวลาลบ ไม่งั้นตามลบไม่ทัน)
    SWEEP_KEEP = max(BREAK_MSG_DELETE_AFTER, 0) + 30 * 60
    SWEEP_HISTORY = 200        # ย้อนดูกี่ข้อความต่อห้อง (รอ 2 ชม. ห้องที่คุยเยอะข้อความจะดันขึ้นไปไกล)

    async def _break_sweeper(self):
        """🧹 เก็บกวาดข้อความ "กลับที่นั่งแล้ว" ที่ค้าง ทุก 2 นาที
        การลบหลังหน่วงเวลา (ค่าเริ่มต้น 2 ชม.) เป็นงานในความจำ ถ้าบอทรีสตาร์ท/deploy ระหว่างรอ งานลบจะหาย → ตัวนี้ตามลบให้
        (ลบทั้งข้อความกลับที่นั่ง + ข้อความ "ไป..." ที่มันรีพลายอยู่)

        [FIX] เดิมอ่านประวัติทุกห้องทุก 2 นาที เปลือง API มาก
        ตอนนี้: รอบแรกหลังเปิดบอทตรวจทุกห้อง (เก็บของที่ค้างจากก่อนรีสตาร์ท)
                รอบต่อไปตรวจเฉพาะห้องที่ยังมีข้อความกลับที่นั่งรอลบอยู่"""
        await asyncio.sleep(30)
        full = True
        while True:
            try:
                removed = await self._sweep_once(full)
                full = False
                if removed:
                    logger.info(f"[SWEEP] ลบข้อความกลับที่นั่งที่ค้าง {removed} ชุด")
            except Exception as e:
                logger.warning(f"[SWEEP] error: {e}")
            await asyncio.sleep(self.SWEEP_EVERY)

    def desired_nick(self, member: discord.Member) -> str | None:
        """ชื่อเล่นที่ควรเป็นตอนนี้ (None = ไม่ตั้งชื่อเล่น ใช้ชื่อบัญชี)"""
        did = str(member.id)
        web_cur, base, brk_cur = nickname.parse_nick(member.nick, known_web_emojis(),
                                                     all_break_emojis())
        base_text = base or member.global_name or member.name

        web = web_cur                                   # ไม่รู้ตารางวันนี้ → คงสีเดิม
        if WEB_NICK_ENABLED and did in TODAY_WEB:
            web = web_prefix_for(TODAY_WEB[did])

        if not NICK_STATUS_ENABLED:
            brk = ""
        elif member.id in self._break_emoji:
            brk = self._break_emoji[member.id] or ""
        elif not _out_restored:
            brk = brk_cur                               # ยังไม่รู้ว่าใครพักอยู่ (เพิ่งเปิดบอท) → คงไว้ก่อน
        else:
            out_ids = {EMPLOYEES[t]["discord_id"] for t in _currently_out if t in EMPLOYEES}
            brk = brk_cur if did in out_ids else ""     # บอทรีสตาร์ทระหว่างพัก → คงอีโมจิเดิมจนกว่าจะกดกลับ

        if not web and not brk and (not base or base in (member.global_name, member.name)):
            return None                                 # ไม่มีอะไรต้องเติม และชื่อเท่าชื่อบัญชี → ไม่ต้องตั้งชื่อเล่น
        return nickname.build_nick(base_text, web, brk)

    async def apply_nick(self, member: discord.Member) -> bool:
        """เปลี่ยนชื่อเล่นให้ตรงกับที่ควรเป็น คืน True ถ้ามีการเปลี่ยนจริง"""
        if member.id == getattr(member.guild, "owner_id", None):
            return False                                # Discord ไม่ให้บอทเปลี่ยนชื่อเจ้าของเซิร์ฟเวอร์
        last_fail = self._nick_forbidden.get(member.id)
        if last_fail is not None and time_module.time() - last_fail < NICK_RETRY_AFTER:
            return False
        new = self.desired_nick(member)
        if (new or None) == (member.nick or None):
            return False
        try:
            await member.edit(nick=new, reason="สีเว็บ/สถานะพัก (botlink)")
        except discord.Forbidden:
            self._nick_forbidden[member.id] = time_module.time()
            top = getattr(getattr(member, "top_role", None), "name", "?")
            logger.warning(f"[NICK] เปลี่ยนชื่อ {member} ไม่ได้ — role สูงสุดของคนนี้คือ '{top}' "
                           f"ต้องลาก role ของบอทให้อยู่เหนือ role นี้ (และเปิดสิทธิ์ Manage Nicknames)")
            return False
        except discord.HTTPException as e:
            logger.warning(f"[NICK] เปลี่ยนชื่อ {member} ไม่สำเร็จ: {e}")
            return False
        self._nick_forbidden.pop(member.id, None)
        return True

    async def set_break_nick(self, member: discord.Member, emoji: str | None) -> None:
        """ไปพัก → ใส่อีโมจิหน้าชื่อ / กลับ (emoji=None) → เอาออก"""
        self._break_emoji[member.id] = emoji
        try:
            await self.apply_nick(member)
        finally:
            if emoji is None:
                self._break_emoji.pop(member.id, None)

    async def sync_all_nicks(self) -> int:
        """ปรับชื่อพนักงานทุกคนให้ตรงกับเว็บวันนี้ + สถานะพัก"""
        changed = 0
        no_color: list[str] = []                        # คนที่อยู่ห้องเสียงแต่ไม่ได้สี + เหตุผล (ไว้ดูใน log)
        info_by_did = {e["discord_id"]: e for e in EMPLOYEES.values()}
        for g in self.guilds:
            # คนที่อยู่ห้องเสียง (คนที่หัวหน้าเห็นอยู่) ทำก่อน แล้วค่อยคนที่ออฟไลน์
            # (ไม่ต้องหน่วงเอง — discord.py รอตาม rate limit ของ Discord ให้อัตโนมัติ)
            members = sorted(g.members, key=lambda mm: not (mm.voice and mm.voice.channel))
            for m in members:
                did = str(m.id)
                if did not in NAME_BY_DISCORD:
                    continue                            # ไม่ใช่พนักงานในระบบ → ไม่แตะชื่อ
                if await self.apply_nick(m):
                    changed += 1
                if WEB_NICK_ENABLED and m.voice and m.voice.channel and not is_destination(m.voice.channel.id):
                    e = info_by_did.get(did, {})
                    if nickname.is_trainer_dept(e.get("department", "")):
                        continue                        # ผู้สอนไม่มีสีอยู่แล้ว (ปกติ) → ไม่ต้องรายงาน
                    who = f"{NAME_BY_DISCORD[did]}({e.get('department') or '-'}/{e.get('allowed_shift') or '-'})"
                    if m.id == getattr(g, "owner_id", None):
                        no_color.append(f"{who}=เจ้าของเซิร์ฟ")
                    elif m.id in self._nick_forbidden:
                        no_color.append(f"{who}=role สูงกว่าบอท")
                    elif did not in TODAY_WEB:
                        no_color.append(f"{who}=ไม่เจอตารางหน้าที่")
                    elif not web_prefix_for(TODAY_WEB[did]):
                        no_color.append(f"{who}=ไม่มีชื่อในตาราง" if not TODAY_WEB[did]
                                        else f"{who}=เว็บ {'/'.join(TODAY_WEB[did])} ไม่มีสี")
        summary = ", ".join(sorted(no_color))
        if summary != getattr(self, "_last_no_color", None):
            self._last_no_color = summary
            if no_color:
                logger.info(f"[NICK] อยู่ห้องเสียงแต่ไม่มีสีเว็บ {len(no_color)} คน: {summary[:1500]}")
        return changed

    async def _nick_sync_loop(self):
        """ปรับชื่อทุกคนเมื่อมีเหตุ: แอดมินกดบันทึก (Realtime) / ถึงเวลาเปลี่ยนกะ / สำรองทุก 5 นาที
        (ข้ามวัน/เปลี่ยนกะ/แอดมินแก้หน้าที่ → ชื่อเปลี่ยนตามเอง)"""
        await asyncio.sleep(20)                         # รอโหลดพนักงาน + รายชื่อคนที่พักอยู่ก่อน
        NICK_SYNC_NOW.clear()                           # รอบแรกจะโหลดใหม่อยู่แล้ว
        while True:
            try:
                if WEB_NICK_ENABLED:
                    await load_today_webs()
                n = await self.sync_all_nicks()
                if n:
                    logger.info(f"[NICK] ปรับชื่อ {n} คน (สีเว็บวันนี้ {sum(1 for v in TODAY_WEB.values() if v)} คน)")
            except Exception as e:
                logger.warning(f"[NICK] sync error: {e}")
            # รอ "เหตุ": แอดมินกดบันทึก (Realtime) / ถึงเวลาเปลี่ยนกะ / ครบเวลาสำรอง — อันไหนมาก่อน
            try:
                now = get_thai_time()
                until_shift = (nickname.next_shift_boundary(now) - now).total_seconds() + 2
                await asyncio.wait_for(NICK_SYNC_NOW.wait(), timeout=max(5, min(WEB_NICK_SYNC_EVERY, until_shift)))
                await asyncio.sleep(1.5)                # แอดมินลากหลายคนติดกัน → รวบเป็นรอบเดียว
            except asyncio.TimeoutError:
                pass
            NICK_SYNC_NOW.clear()

    async def _stream_loop(self):
        """📺 ทุก 10 วิ: ใครมีหน้างาน อยู่ห้องทำงาน แต่ไม่แชร์จอเกิน 1 นาที → แท็กเตือนในห้องนั้น"""
        await asyncio.sleep(45)                         # รอโหลดหน้าที่ + รายชื่อคนที่พักอยู่ก่อน
        while True:
            try:
                await self.publish_stream_rooms()
                await self.stream_tick(time_module.time())
            except Exception as e:
                logger.warning(f"[STREAM] error: {e}")
            await asyncio.sleep(STREAM_CHECK_EVERY)

    async def publish_stream_rooms(self) -> None:
        """ส่งรายชื่อห้องเสียง (ไม่รวมห้องกินข้าว) ให้เว็บ K36 ใช้เลือก — เขียนเฉพาะตอนรายชื่อเปลี่ยน"""
        rooms = [{"id": str(ch.id), "name": ch.name} for g in self.guilds for ch in g.voice_channels if not is_destination(ch.id)]
        if not supabase or not rooms or rooms == getattr(self, "_stream_rooms_sent", None):
            return
        val = json.dumps(rooms, ensure_ascii=False)
        await sb(lambda: supabase.from_("settings").upsert({"key": STREAM_ROOM_LIST_KEY, "value": val}, on_conflict="key").execute())
        self._stream_rooms_sent = rooms

    def must_stream(self, member) -> bool:
        """ต้องแชร์จอไหม: พนักงานที่มีหน้างาน (มีสีเว็บ) + อยู่ห้องทำงาน + ไม่ได้พัก"""
        did = str(member.id)
        if member.bot or not TODAY_WEB.get(did):
            return False                                # ไม่มีหน้างาน / ผู้สอน / ยังไม่ออกหน้าที่
        if (NAME_BY_DISCORD.get(did) or "").lower() in STREAM_EXEMPT:
            return False                                # ติ๊ก "ไม่ต้องเตือน" ไว้ในเว็บ K36
        ch = member.voice.channel if member.voice else None
        if ch is None or is_destination(ch.id):
            return False                                # ไม่อยู่ห้องเสียง / อยู่ห้องกินข้าว
        if str(ch.id) in STREAM_EXEMPT_ROOMS:
            return False                                # ห้องนี้ตั้ง "ไม่ต้องเตือน" ไว้ในเว็บ K36
        if any(i.get("discord_id") == did for i in OUT_INFO.values()):
            return False                                # กำลังพัก
        return True

    async def stream_tick(self, now: float) -> None:
        seen: set[int] = set()
        for g in self.guilds:
            for ch in g.voice_channels:
                for m in ch.members:
                    if not self.must_stream(m) or m.voice.self_stream:
                        continue                        # ไม่ต้องแชร์ / แชร์อยู่แล้ว
                    # เพิ่งกลับจากพัก / เพิ่งเข้าห้องนี้ → รอให้เปิดแชร์จอก่อน ยังไม่นับ
                    joined = (self._voice_join_time.get(m.id) or (None, 0))[1]
                    if now - max(RETURNED_AT.get(str(m.id), 0), joined) < STREAM_AFTER_RETURN_SEC:
                        continue
                    seen.add(m.id)
                    st = self._no_stream.setdefault(m.id, {"since": now, "last": None, "count": 0})
                    if now - st["since"] < STREAM_GRACE_SEC:
                        continue
                    if st["last"] is not None and now - st["last"] < STREAM_REPEAT_MIN * 60:
                        continue
                    st["last"], st["count"] = now, st["count"] + 1
                    await self.send_stream_alert(m, ch, int((now - st["since"]) // 60), st["count"])
        for mid in list(self._no_stream):               # แชร์แล้ว / ออกจากห้อง / ไปพัก → เริ่มนับใหม่
            if mid not in seen:
                self._no_stream.pop(mid, None)

    async def send_stream_alert(self, member, ch, mins: int, nth: int) -> None:
        name = NAME_BY_DISCORD.get(str(member.id), member.display_name)
        since = f"ไม่ได้แชร์มา {mins} นาที · " if mins >= 1 else ""
        text = (f"📺 {member.mention} **{name}** ยังไม่ได้แชร์จอ\n"
                f"> {since}เตือนครั้งที่ {nth}")
        try:
            msg = await ch.send(text, allowed_mentions=discord.AllowedMentions(
                users=[member], roles=False, everyone=False))
            self._sweep_channels[ch.id] = time_module.time()
            if BREAK_MSG_DELETE_AFTER >= 0:
                await msg.delete(delay=BREAK_MSG_DELETE_AFTER)       # ค้างให้เห็นภาพรวม แล้วลบหลัง 2 ชม.
            logger.info(f"[STREAM] {name} ไม่ได้แชร์จอ ({mins} นาที) ครั้งที่ {nth} → #{ch.name}")
        except Exception as e:
            logger.warning(f"[STREAM] เตือน {name} ไม่สำเร็จ: {e}")

    async def _overdue_loop(self):
        """⏰ ทุก 30 วิ: ใครพักเกินเวลาที่กำหนด แต่ยังไม่กดกลับ → แจ้งเตือนในห้อง
        เตือนซ้ำทุก 5 นาทีไปเรื่อยๆ จนกว่าจะกดกลับ (ข้อความเตือนค้างไว้ให้เห็นทุกอัน แล้วลบพร้อมชุดไป-กลับหลัง 2 ชม.)"""
        await asyncio.sleep(30)                         # รอโหลดรายชื่อคนที่พักอยู่ก่อน
        while True:
            try:
                await self.overdue_tick(get_thai_time())
            except Exception as e:
                logger.warning(f"[OVERDUE] error: {e}")
            await asyncio.sleep(OVERDUE_CHECK_EVERY)

    async def overdue_tick(self, now: datetime) -> None:
        for info in list(OUT_INFO.values()):
            n = info.get("alerts", 0)
            if OVERDUE_MAX_ALERTS > 0 and n >= OVERDUE_MAX_ALERTS:
                continue                                # เตือนครบตามที่กำหนดแล้ว
            if n == 0 and not info.get("prewarned") and OVERDUE_PREWARN_MINUTES > 0:
                limit = info_limit(info)
                if limit is not None and limit > OVERDUE_PREWARN_MINUTES and info.get("start"):
                    used_sec = (now - info["start"]).total_seconds()
                    if (limit - OVERDUE_PREWARN_MINUTES) * 60 <= used_sec < limit * 60:
                        info["prewarned"] = True
                        await self.send_prewarn(info, int(used_sec // 60), limit)
                        continue
            last = info.get("last_alert")
            if n and last and (now - last).total_seconds() < OVERDUE_REPEAT_MINUTES * 60:
                continue                                # ยังไม่ถึงรอบเตือนซ้ำ
            od = overdue_minutes(info, now)
            if od:
                info["alerts"], info["last_alert"] = n + 1, now
                await self.send_overdue_alert(info, od[0], od[1], n + 1)

    async def send_overdue_alert(self, info: dict, mins: int, limit: int, nth: int = 1) -> None:
        """⏰ เกินเวลาแล้ว + แท็ก (เตือนซ้ำได้ — ส่งใหม่ทุกครั้งเพื่อให้แจ้งเตือนเด้ง แล้วลบอันก่อน)"""
        if OVERDUE_MAX_ALERTS > 0:
            times = f" · เตือนครั้งที่ {nth}/{OVERDUE_MAX_ALERTS}" if OVERDUE_MAX_ALERTS > 1 else ""
        else:
            times = f" · เตือนครั้งที่ {nth}"
        activity = activity_label(info.get("activity", ""))
        await self._post_break_alert(
            info, f"⏰ {{mention}} **{info['name']}** {activity} เกินเวลาแล้ว\n"
                  f"> ออกไป {mins} นาที · กำหนด {limit} นาที{times}",
            log=f"[OVERDUE] {info['name']} {activity} เกินเวลา ({mins}/{limit} นาที) ครั้งที่ {nth}")

    async def _post_break_alert(self, info: dict, template: str, log: str) -> None:
        """ส่งข้อความเตือน (รีพลายข้อความ "ไป..." ของคนนั้น ไม่เจอ → ส่งในห้องที่เขาอยู่) + แท็ก
        ข้อความเตือนทุกอันค้างไว้ให้เห็นภาพรวม แล้วลบพร้อมชุดไป-กลับหลัง 2 ชม."""
        name = info["name"]
        guild, member = await self.find_member(info.get("discord_id", ""))
        if member is None:
            logger.warning(f"[OVERDUE] {name}: หาบัญชี Discord ไม่เจอ")
            return
        ref = self._last_activity_message.get(member.id)
        if ref is None and guild is not None:
            ref = await self._find_activity_msg_anywhere(guild, name)       # บอทรีสตาร์ท → หาจากประวัติห้อง
        ch = ref.channel if ref is not None else None
        if ch is None:
            ch_id = self._last_notified_channel.get(member.id)
            ch = await self.find_voice_channel_by_id(str(ch_id)) if ch_id else None
        if ch is None and member.voice and member.voice.channel:
            ch = member.voice.channel
        if ch is None:
            logger.warning(f"[OVERDUE] {name}: หาห้องที่จะแจ้งไม่เจอ")
            return
        text = template.replace("{mention}", member.mention)
        try:
            mentions = discord.AllowedMentions(users=[member], roles=False, everyone=False, replied_user=False)
            if ref is not None:
                msg = await ref.reply(text, allowed_mentions=mentions)
            else:
                msg = await ch.send(text, allowed_mentions=mentions)
            self._overdue_msgs.setdefault(member.id, []).append(msg)     # เก็บไว้ทุกอัน ไม่ลบรอบก่อน
            self._sweep_channels[ch.id] = time_module.time()
            logger.info(f"{log} → แจ้งใน #{ch.name}")
        except Exception as e:
            logger.warning(f"[OVERDUE] ส่งแจ้งเตือน {name} ไม่สำเร็จ: {e}")

    async def _expire_alerts(self, member_id: int) -> None:
        """ตั้งเวลาลบข้อความเตือนของคนนี้ (เท่ากับเวลาลบชุดไป-กลับ) แล้วลืมไป"""
        for msg in self._overdue_msgs.pop(member_id, []):
            try:
                if BREAK_MSG_DELETE_AFTER >= 0:
                    await msg.delete(delay=BREAK_MSG_DELETE_AFTER)
            except Exception:
                pass

    async def send_prewarn(self, info: dict, used: int, limit: int) -> None:
        """⏳ เตือนล่วงหน้า 1 นาทีก่อนครบเวลา (ครั้งเดียวต่อการพัก) + แท็ก"""
        left = max(1, limit - used)
        await self._post_break_alert(
            info, f"⏳ {{mention}} **{info['name']}** {activity_label(info.get('activity', ''))} "
                  f"ใกล้ครบเวลา เหลืออีก {left} นาที",
            log=f"[OVERDUE] {info['name']} ใกล้ครบเวลา ({used}/{limit} นาที)")

    async def finish_overdue(self, member, name: str, info: dict | None, timestamp: str | None,
                             reply_to=None, channel=None) -> None:
        """กดกลับแล้ว: ข้อความเตือนทั้งหมดของรอบนี้ → ลบพร้อมชุดไป-กลับ (หลัง 2 ชม.)
        ถ้ากลับช้า → รีพลายข้อความกลับที่นั่ง + แท็ก บอกว่าช้าไปกี่นาที"""
        await self._expire_alerts(member.id)
        if not OVERDUE_ALERT_ENABLED or not info:
            return
        end = parse_telegram_timestamp(timestamp) or get_thai_time()
        od = overdue_minutes(info, end)
        if not od:
            return
        used, limit, late = od
        n_alerts = info.get("alerts", 0)
        warned = f" · เตือนไป {n_alerts} ครั้ง" if n_alerts else ""
        text = (f"⏰ {member.mention} **{name}** {activity_label(info.get('activity', ''))} กลับช้าไป {late} นาที\n"
                f"> ใช้ไป {used} นาที · กำหนด {limit} นาที{warned}")
        mentions = discord.AllowedMentions(users=[member], roles=False, everyone=False, replied_user=False)
        try:
            if reply_to is not None:
                msg = await reply_to.reply(text, allowed_mentions=mentions)
            elif channel is not None:
                msg = await channel.send(text, allowed_mentions=mentions)
            else:
                logger.info(f"[OVERDUE] {name} กลับช้า {late} นาที แต่ไม่มีห้องให้แจ้ง")
                return
            self._sweep_channels[msg.channel.id] = time_module.time()
            if BREAK_MSG_DELETE_AFTER >= 0:
                await msg.delete(delay=BREAK_MSG_DELETE_AFTER)           # ลบพร้อมชุดไป-กลับ
            logger.info(f"[OVERDUE] {name} กลับช้าไป {late} นาที ({used}/{limit})")
        except Exception as e:
            logger.warning(f"[OVERDUE] แจ้งกลับช้าของ {name} ไม่สำเร็จ: {e}")

    async def _sweep_once(self, full: bool) -> int:
        min_age = max(BREAK_MSG_DELETE_AFTER, 0) + 10
        now = datetime.now(timezone.utc)
        cutoff = time_module.time() - self.SWEEP_KEEP
        self._sweep_channels = {cid: t for cid, t in self._sweep_channels.items() if t >= cutoff}
        me_id = self.user.id if self.user else None
        removed = 0
        for g in self.guilds:
            for ch in [*g.voice_channels, *g.text_channels]:
                if not full and ch.id not in self._sweep_channels:
                    continue
                perms = ch.permissions_for(g.me)
                if not (perms.view_channel and perms.read_message_history):
                    continue
                try:
                    async for m in ch.history(limit=self.SWEEP_HISTORY):
                        mine = bool(me_id) and m.author.id == me_id
                        if mine and (_LATE_RE.match(m.content or "") or _STREAM_RE.match(m.content or "")):
                            if (now - m.created_at).total_seconds() >= min_age:
                                try:
                                    await m.delete()                # แจ้ง "กลับช้า" ลบตามเวลาเดียวกับชุดไป-กลับ
                                except Exception:
                                    pass
                            else:
                                self._sweep_channels[ch.id] = time_module.time()
                            continue
                        if mine and _SS_NOTICE_RE.match(m.content or ""):
                            # [FIX] บอทรีสตาร์ท → รายการรอลบในความจำหาย ข้อความแจ้งค้างถาวร
                            # ลบเมื่อข้อความ "ไป..." ที่มันตอบอยู่ถูกลบไปแล้ว (ชุดไป-กลับครบเวลา) หรือเก่าเกิน 6 ชม. + เวลาลบ
                            ref = m.reference
                            orphan = bool(ref and ref.message_id) and isinstance(ref.resolved, discord.DeletedReferencedMessage)
                            if orphan or (now - m.created_at).total_seconds() >= SS_NOTICE_MAX_AGE + min_age:
                                try:
                                    await m.delete()
                                except Exception:
                                    pass
                            else:
                                self._sweep_channels[ch.id] = time_module.time()   # ยังรออยู่ → ตามดูห้องนี้ต่อ
                            continue
                        od = _OVERDUE_RE.match(m.content or "") if mine else None
                        if od:
                            if not _out_restored or od.group(1) in _overdue_names():
                                self._sweep_channels[ch.id] = time_module.time()   # ยังพักอยู่ → เก็บไว้
                            elif (now - m.created_at).total_seconds() >= min_age:
                                try:
                                    await m.delete()                # กลับแล้ว + เกิน 2 ชม. → ลบ (ตามลบหลังรีสตาร์ท)
                                except Exception:
                                    pass
                            else:
                                self._sweep_channels[ch.id] = time_module.time()
                            continue
                        parsed = parse_break_message(m, me_id)
                        if parsed is None or parsed[1] != "กลับที่นั่งแล้ว":
                            continue
                        if (now - m.created_at).total_seconds() < min_age:
                            # ยังไม่ถึงเวลาลบ → จำห้องนี้ไว้ ตรวจซ้ำรอบหน้า (สำคัญตอนเพิ่งรีสตาร์ท บอทจะยังตามลบให้)
                            self._sweep_channels[ch.id] = time_module.time()
                            continue
                        if m.reference and m.reference.message_id:
                            try:
                                await ch.get_partial_message(m.reference.message_id).delete()
                            except Exception:
                                pass
                        try:
                            await m.delete()
                            removed += 1
                        except Exception:
                            pass
                except Exception:
                    continue
        return removed

    async def send_status(self, message: str):
        """ส่งข้อความสถานะไปยัง DISCORD_STATUS_CHANNEL_ID ถ้ากำหนดไว้ + บันทึกลง K36 (settings.botlink_status)"""
        try:
            await bot_status_event(message)
        except Exception:
            pass
        if not STATUS_CHANNEL_ID:
            return
        try:
            channel = self.get_channel(STATUS_CHANNEL_ID)
            if channel:
                now = get_thai_time().strftime("%d/%m %H:%M")
                await channel.send(f"{message}\n> 🕐 {now}")
        except Exception as e:
            logger.error(f"Failed to send status message: {e}")

    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        now = time_module.time()
        current_hour = get_thai_time().hour

        # ขึ้นชั่วโมงใหม่ → reset สถิติทั้งหมด
        if current_hour != self._current_hour:
            self._current_hour = current_hour
            self._hour_time.clear()
            logger.info(f"New hour slot {current_hour:02d}:00 — resetting work channel stats")

        # บันทึกเวลาที่อยู่ในห้องก่อนหน้า
        if member.id in self._voice_join_time:
            prev_ch_id, join_ts = self._voice_join_time[member.id]
            duration = now - join_ts
            if not is_destination(prev_ch_id):
                self._hour_time[member.id][prev_ch_id] += duration

        # บันทึกห้องใหม่ที่เข้า
        if after.channel:
            self._voice_join_time[member.id] = (after.channel.id, now)
        else:
            self._voice_join_time.pop(member.id, None)

        # จำห้องทำงานล่าสุด (ห้องที่อยู่ตอนนี้ หรือห้องที่เพิ่งออกมา ถ้าไม่ใช่ห้องกินข้าว)
        if after.channel and not is_destination(after.channel.id):
            self._last_work_channel[member.id] = after.channel.id
        elif before.channel and not is_destination(before.channel.id):
            self._last_work_channel[member.id] = before.channel.id

    async def wait_until_ready_event(self):
        await self._ready_event.wait()

    # ห้อง Discord เพิ่ม/ลบ/เปลี่ยนชื่อ → ส่งรายชื่อห้องใหม่ให้หน้าเว็บนับแชททันที
    async def on_guild_role_update(self, before, after):
        self._nick_forbidden.clear()        # แอดมินแก้ role/ลำดับ role → ลองเปลี่ยนชื่อใหม่ได้ทันที

    async def on_member_update(self, before, after):
        if self.user and after.id == self.user.id and before.roles != after.roles:
            self._nick_forbidden.clear()    # บอทได้ role ใหม่

    async def on_guild_channel_create(self, channel):
        if chat_count is not None:
            chat_count.request_channel_publish()

    async def on_guild_channel_delete(self, channel):
        if chat_count is not None:
            chat_count.request_channel_publish()

    async def on_guild_channel_update(self, before, after):
        if chat_count is not None and (before.name != after.name or before.category_id != after.category_id
                                       or before.position != after.position):
            chat_count.request_channel_publish()

    async def on_message(self, message: discord.Message):
        # 📊 นับแชท — รับรีพลายตอบข้อความคำถาม (ดู bot/chat_count.py)
        if chat_count is None:
            return
        try:
            await chat_count.handle_message(message)
        except Exception as e:
            logger.error(f"[CHATCOUNT] on_message error: {e}")

    async def find_member(self, discord_user_id: str) -> tuple[discord.Guild, discord.Member] | tuple[None, None]:
        for guild in self.guilds:
            try:
                member = guild.get_member(int(discord_user_id))
                if member is None:
                    member = await guild.fetch_member(int(discord_user_id))
                if member:
                    return guild, member
            except Exception:
                continue
        return None, None

    async def is_in_destination(self, discord_user_id: str) -> bool:
        """ตอนนี้คนนี้นั่งอยู่ในห้องกินข้าวหรือเปล่า"""
        _, member = await self.find_member(discord_user_id)
        ch = member.voice.channel if member is not None and member.voice else None
        return ch is not None and is_destination(ch.id)

    async def _pick_return_channel(self, candidates: list) -> discord.VoiceChannel | None:
        """เลือกห้องที่จะย้ายกลับ: ตัวแรกในรายการที่ยังมีอยู่จริง และไม่ใช่ห้องกินข้าว"""
        for c in candidates:
            if c is None:
                continue
            vc = c if isinstance(c, discord.VoiceChannel) else await self.find_voice_channel_by_id(str(c))
            if vc is not None and not is_destination(vc.id):
                return vc
        return None

    async def find_voice_channel_by_id(self, channel_id: str) -> discord.VoiceChannel | None:
        try:
            channel = self.get_channel(int(channel_id))
            if isinstance(channel, discord.VoiceChannel):
                return channel
        except Exception as e:
            logger.error(f"Failed to find channel by ID {channel_id}: {e}")
        return None

    def get_move_channel_id(self, activity: str, chat_id: str = "") -> str:
        return activity_move_channel(activity, chat_id)

    def channel_time_this_hour(self, member_id: int) -> dict[int, float]:
        """{channel_id: วินาที} ที่อยู่ในแต่ละห้องชั่วโมงนี้ = เวลาที่สะสมไว้ + session ที่กำลังอยู่ตอนนี้ (ไม่นับห้องปลายทาง)"""
        time_by_ch: dict[int, float] = dict(self._hour_time.get(member_id) or {})
        if member_id in self._voice_join_time:
            cur_ch_id, join_ts = self._voice_join_time[member_id]
            if not is_destination(cur_ch_id):
                time_by_ch[cur_ch_id] = time_by_ch.get(cur_ch_id, 0) + (time_module.time() - join_ts)
        return time_by_ch

    def get_work_channel_id(self, member_id: int) -> int | None:
        """คืน channel_id ที่อยู่นานสุดในชั่วโมงนี้ (ไม่นับห้องปลายทาง)"""
        time_by_ch = self.channel_time_this_hour(member_id)
        if not time_by_ch:
            return None
        return max(time_by_ch, key=lambda ch: time_by_ch[ch])

    async def _find_activity_msg_anywhere(self, guild, name: str):
        """หาข้อความ "**ชื่อ** ไป..." ล่าสุดที่ยังไม่มีคู่กลับที่นั่ง จากทุกห้องในเซิร์ฟเวอร์ (ย้อนหลัง 6 ชม.)"""
        if guild is None:
            return None
        since = datetime.now(timezone.utc) - timedelta(hours=6)
        sem = asyncio.Semaphore(5)              # ค้นหลายห้องพร้อมกัน (เดิมทีละห้อง ช้ามากตอนห้องเยอะ)

        async def search(ch):
            async with sem:
                return await self._find_last_activity_msg(ch, name, after=since, limit=60)

        chans = []
        for ch in [*guild.voice_channels, *guild.text_channels]:
            if is_destination(ch.id):
                continue
            perms = ch.permissions_for(guild.me)
            if perms.view_channel and perms.read_message_history:
                chans.append(ch)
        best = None
        for m in await asyncio.gather(*(search(ch) for ch in chans)):
            if m is not None and (best is None or m.created_at > best.created_at):
                best = m
        return best

    async def _find_last_activity_msg(self, channel, name: str, after=None, limit: int = 100):
        """หาข้อความแจ้ง "**ชื่อ** ไป..." ล่าสุดของบอทในห้อง (ใช้ตอนบอทรีสตาร์ทแล้วไม่มีข้อมูลในความจำ)"""
        needle = f"**{name}** ไป"
        try:
            async for m in channel.history(limit=limit, after=after, oldest_first=False):
                if m.author.id == self.user.id and needle in (m.content or ""):
                    return m
                if m.author.id == self.user.id and f"**{name}** กลับที่นั่งแล้ว" in (m.content or ""):
                    return None   # เจอข้อความกลับที่นั่งก่อน = ข้อความไปล่าสุดถูกจับคู่ไปแล้ว
        except Exception as e:
            logger.warning(f"ค้นข้อความแจ้งพักของ {name} ไม่ได้: {e}")
        return None

    async def send_notification(self, discord_user_id: str, name: str, activity: str,
                                 is_return: bool, group_name: str, timestamp: str | None = None,
                                 break_info: dict | None = None, chat_id: str = "") -> tuple[bool, str | None]:
        emoji = get_emoji(activity, is_return, chat_id)
        action = f"**{name}** กลับที่นั่งแล้ว" if is_return else f"**{name}** ไป{activity}"
        # อ่านเวลาจากข้อความ Telegram เป็นเวลาไทย (ตัวเดียวกับที่เก็บลง DB)
        th_dt = parse_telegram_timestamp(timestamp) if timestamp else None
        if th_dt is not None:
            time_part = th_dt.strftime("%H:%M")
        elif timestamp:
            time_part = timestamp.split(" ")[-1][:5]   # อ่านไม่ออก → แสดงตามข้อความเดิม
        else:
            time_part = get_thai_time().strftime("%H:%M")
        message = f"{emoji} {action}\n> 🕐 {time_part}"           # (ตัดชื่อกลุ่มออก ให้ข้อความสั้นลง)

        guild, member = await self.find_member(discord_user_id)
        if member is None:
            logger.warning(f"No member found for {name} ({discord_user_id})")
            return False, None

        # 🏷️ อีโมจิหน้าชื่อ: ไป → ใส่ (ทุกกิจกรรม รวมกินข้าว) / กลับ → คืนชื่อเดิม (พังก็ไม่กระทบการแจ้ง/ย้ายห้อง)
        try:
            nick_emoji = None if (is_return or not NICK_STATUS_ENABLED) else emoji
            await self.set_break_nick(member, nick_emoji)
        except Exception as e:
            logger.warning(f"[NICK] {name}: {e}")

        # ห้องทำงาน = ห้องที่อยู่นานสุดในชั่วโมงนี้
        work_ch_id = self.get_work_channel_id(member.id)
        work_vc = await self.find_voice_channel_by_id(str(work_ch_id)) if work_ch_id else None

        # ห้องที่ member อยู่ตอนนี้ (fallback ถ้ายังไม่มีสถิติ)
        current_ch = None
        if member.voice and member.voice.channel:
            ch = member.voice.channel
            if not is_destination(ch.id):
                current_ch = ch

        found_ref = None
        fallback_vc = None
        if is_return and member.id not in self._last_activity_message and member.id not in self._last_notified_channel:
            # บอทรีสตาร์ทระหว่างที่คนนี้พักอยู่ (ความจำหาย) → ไล่หาข้อความ "ไป..." ล่าสุดของเขาจากทุกห้อง
            # ห้องที่เจอ = ห้องที่แจ้งตอนไป (= ห้องทำงาน) ใช้ทั้งเป็นที่แจ้งกลับและห้องที่ย้ายกลับ
            found_ref = await self._find_activity_msg_anywhere(guild, name)
            if found_ref is not None:
                fallback_vc = found_ref.channel
                logger.info(f"[RESTORE] เจอข้อความไปของ {name} ใน #{fallback_vc.name} (หลังบอทรีสตาร์ท)")

        move_target = None
        if is_return:
            # กลับที่นั่ง → ย้ายกลับเมื่อ "ตอนนี้อยู่ในห้องกินข้าว" เท่านั้น
            # (ถ้าเดินกลับห้องเองแล้ว หรือออกจากห้องเสียงไปแล้ว ไม่ต้องย้าย)
            mem_vc = member.voice.channel if member.voice else None
            if mem_vc is not None and is_destination(mem_vc.id):
                if (member.id not in self._return_channel and member.id not in self._last_work_channel
                        and work_vc is None and fallback_vc is None):
                    # ไม่มีข้อมูลในความจำเลย (บอทรีสตาร์ทระหว่างกินข้าว) → หาห้องจากข้อความ "ไป..." ล่าสุด
                    found_ref = await self._find_activity_msg_anywhere(guild, name)
                    if found_ref is not None:
                        fallback_vc = found_ref.channel
                        logger.info(f"[RESTORE] เจอข้อความไปของ {name} ใน #{fallback_vc.name} (หลังบอทรีสตาร์ท)")
                # ลำดับความสำคัญ: ห้องที่อยู่ตอนถูกย้ายไปกินข้าว → ห้องทำงานล่าสุด → ห้องที่อยู่นานสุดชั่วโมงนี้
                #                 → ห้องที่แจ้ง "ไป..." (กรณีบอทรีสตาร์ท)
                move_target = await self._pick_return_channel([
                    self._return_channel.get(member.id),
                    self._last_work_channel.get(member.id),
                    work_vc,
                    fallback_vc if isinstance(fallback_vc, discord.VoiceChannel) else None,
                ])
                if move_target:
                    try:
                        await member.move_to(move_target)
                        logger.info(f"Moved {name} back → #{move_target.name}")
                    except discord.Forbidden:
                        logger.error(f"No permission to move {name} — bot needs 'Move Members' permission")
                    except Exception as e:
                        logger.error(f"Failed to move {name} back: {e}")
                else:
                    logger.warning(f"No work channel found for {name}, skipping return move")
            elif mem_vc is None:
                logger.info(f"{name} is not in a voice channel — skipping return move")
            else:
                logger.info(f"{name} is not in the dining room — skipping return move")
            self._return_channel.pop(member.id, None)

            # แจ้งในห้องที่เคยแจ้งกิจกรรมล่าสุด (ไม่มี → ห้องที่ย้ายกลับไป / ห้องที่อยู่ตอนนี้)
            last_ch_id = self._last_notified_channel.get(member.id)
            last_vc = await self.find_voice_channel_by_id(str(last_ch_id)) if last_ch_id else None
            notify_vc = last_vc or fallback_vc or move_target or current_ch

        else:
            target_channel_id = self.get_move_channel_id(activity, chat_id)

            if target_channel_id:
                # กินข้าว / ทานข้าว → แจ้งในห้องทำงาน แล้วย้ายไป Dining
                notify_vc = work_vc or current_ch or await self._pick_return_channel(
                    [self._last_work_channel.get(member.id)])
                target_vc = await self.find_voice_channel_by_id(target_channel_id)
                if target_vc:
                    mem_vc = member.voice.channel if member.voice else None
                    if mem_vc is None:
                        # [FIX] ไม่ได้อยู่ห้องเสียง → ย้ายไม่ได้ (เดิมยิง move แล้ว error ทุกครั้ง)
                        logger.info(f"{name} is not in a voice channel, skipping move")
                    elif mem_vc.id == target_vc.id:
                        logger.info(f"{name} already in target channel '{target_vc.name}', skipping move")
                    else:
                        try:
                            await member.move_to(target_vc)
                            if not is_destination(mem_vc.id):
                                self._return_channel[member.id] = mem_vc.id   # จำห้องเดิมไว้ย้ายกลับ
                            logger.info(f"Moved {name} → #{target_vc.name} (ห้องเดิม #{mem_vc.name})")
                        except discord.Forbidden:
                            logger.error(f"No permission to move {name} — bot needs 'Move Members' permission")
                        except Exception as e:
                            logger.error(f"Failed to move {name}: {e}")
                else:
                    logger.warning(f"Target channel ID '{target_channel_id}' not found")
            else:
                # ปวดน้อย / ปวดหนัก / พัก → แจ้งห้องที่นั่งอยู่ตอนนี้เลย
                notify_vc = current_ch
                if notify_vc is None:
                    logger.warning(f"{name} is not in any voice channel — notification skipped")

        # ส่งแจ้งเตือน + บันทึกห้องที่แจ้ง (เพื่อใช้ตอนกลับที่นั่ง)
        if notify_vc:
            try:
                if is_return:
                    # reply กลับไปที่ message กิจกรรมล่าสุด (ถ้ามี)
                    ref_msg = self._last_activity_message.get(member.id) or found_ref
                    if ref_msg is None:
                        # บอทเพิ่งรีสตาร์ท (ความจำหาย) → หาข้อความ "ไป..." ล่าสุดของคนนี้จากประวัติห้อง
                        ref_msg = await self._find_last_activity_msg(notify_vc, name)
                    if ref_msg and ref_msg.channel.id == notify_vc.id:
                        sent_msg = await ref_msg.reply(message)
                    else:
                        sent_msg = await notify_vc.send(message)
                    self._last_activity_message.pop(member.id, None)
                    self._last_notified_channel.pop(member.id, None)   # จับคู่ไป-กลับครบแล้ว
                    # ⏰ เอาแจ้งเตือนเกินเวลาออก / กลับช้า → แจ้งว่าช้าไปกี่นาที + แท็ก
                    await self.finish_overdue(member, name, break_info, timestamp, reply_to=sent_msg)
                    self._sweep_channels[notify_vc.id] = time_module.time()   # ให้ตัวเก็บกวาดตามดูห้องนี้
                    # 🧹 กลับที่นั่งแล้ว → ลบชุดข้อความ (แจ้งไป + แจ้งกลับ) ออกจากห้อง หลังหน่วงเวลาให้เห็นสักครู่
                    if BREAK_MSG_DELETE_AFTER >= 0:
                        for msg in (ref_msg, sent_msg, *self._ss_notice_msgs.pop(member.id, [])):
                            if msg is not None:
                                try:
                                    await msg.delete(delay=BREAK_MSG_DELETE_AFTER)
                                except Exception as e:
                                    logger.warning(f"ลบข้อความแจ้งพักไม่สำเร็จ: {e}")
                else:
                    await self._expire_alerts(member.id)       # กดไปรอบใหม่โดยไม่กดกลับ → เตือนรอบก่อนลบตามเวลาปกติ
                    sent_msg = await notify_vc.send(message)
                    self._last_notified_channel[member.id] = notify_vc.id
                    self._last_activity_message[member.id] = sent_msg
                logger.info(f"Sent to voice channel #{notify_vc.name}: {name} - {activity}")
                return True, notify_vc.name
            except Exception as e:
                logger.error(f"Failed to send to voice channel #{notify_vc.name}: {e}")
        elif not is_return:
            logger.warning(f"No work channel found for {name} ({discord_user_id}) — notification skipped")
        if is_return:
            # แจ้งกลับที่นั่งไม่ได้ (ไม่อยู่ห้องเสียง) → ยังต้องเอาแจ้งเตือนเกินเวลาออก / แจ้งกลับช้าในห้องที่เคยแจ้ง
            last = self._last_notified_channel.get(member.id)
            await self.finish_overdue(member, name, break_info, timestamp,
                                      channel=await self.find_voice_channel_by_id(str(last)) if last else None)

        return False, None


discord_bot = ActivityBot()

# Telethon client ที่ต่ออยู่ตอนนี้ (ใช้ส่งสรุปนับแชทเข้ากลุ่ม Telegram ด้วยบัญชีเดียวกัน)
TG_CLIENT: TelegramClient | None = None

# 📊 นับแชท — ตั้งค่าในหน้า K36 แท็บ "นับแชท"
chat_count: ChatCount | None = (
    ChatCount(discord_bot, supabase, lambda: EMPLOYEES, lambda: TG_CLIENT,
              norm_chat_id, load_employees_from_supabase, staff_name_by_discord)
    if supabase else None
)

# 💰 ปรับยอดเข้าบริษัท — ตั้งค่าในหน้า K36 ยอด & ตรวจสอบ → ปรับยอดเข้าบริษัท (ดู bot/adjust.py)
adjust_refs: AdjustRefs | None = (
    AdjustRefs(discord_bot, supabase, lambda: TG_CLIENT, norm_chat_id,
               get_today_web=lambda: TODAY_WEB, get_employees=lambda: EMPLOYEES,
               is_on_break=lambda did: any(i.get("discord_id") == str(did) for i in OUT_INFO.values()),
               is_destination=is_destination, staff_name=staff_name_by_discord,
               status_event=lambda m: bot_status_event(m))
    if supabase else None
)


# ── 🧹 ล้างข้อความแจ้งพักเก่า ─────────────────────────────────────────
KEEP_OPEN_BREAK_HOURS = 3   # ข้อความ "ไป..." ที่ยังไม่มีคู่ "กลับที่นั่ง" และใหม่กว่านี้ = อาจยังพักอยู่ → เก็บไว้


async def _purge_break_messages(channel, since: datetime) -> int:
    """ลบข้อความแจ้งพักของบอทในห้องเดียว คืนจำนวนที่ลบ"""
    me = discord_bot.user
    now = datetime.now(timezone.utc)
    returned: set[str] = set()
    to_delete: list[discord.Message] = []
    me_id = me.id if me else None
    async for m in channel.history(after=since, limit=None, oldest_first=False):   # ใหม่ → เก่า (since=None = ทั้งหมด)
        parsed = parse_break_message(m, me_id)
        if parsed is None:
            continue
        name, kind = parsed
        if kind == "กลับที่นั่งแล้ว":
            to_delete.append(m)
            returned.add(name)
        elif name in returned:                         # "ไป..." ที่กลับมาแล้ว
            to_delete.append(m)
            returned.discard(name)
        elif (now - m.created_at).total_seconds() > KEEP_OPEN_BREAK_HOURS * 3600:
            to_delete.append(m)                        # ค้างนานแล้ว ถือว่าจบไปแล้ว
        # นอกนั้น = อาจยังพักอยู่ → ไม่ลบ

    return await delete_messages_safely(channel, to_delete)


_purge_running = False
# role ที่ใช้ /clear_break_messages ได้ (ชื่อ role คั่นด้วย , ไม่สนตัวพิมพ์ใหญ่/เล็ก)
CLEAR_ALLOWED_ROLES = {x.strip().lower() for x in os.environ.get("CLEAR_ALLOWED_ROLES", "PTT").split(",") if x.strip()}


@discord_bot.tree.command(name="clear_break_messages", description="ลบข้อความแจ้งพัก (ไป.../กลับที่นั่งแล้ว) ของบอทในทุกห้อง")
@discord.app_commands.describe(days="ย้อนหลังกี่วัน — เว้นว่าง = ลบทั้งหมดตั้งแต่แรก")
async def clear_break_messages_command(interaction: discord.Interaction, days: int = 0):
    global _purge_running
    # สิทธิ์: role ที่ตั้งใน env CLEAR_ALLOWED_ROLES (ค่าเริ่มต้น "PTT") หรือคนที่มีสิทธิ์ Manage Messages
    member = interaction.user if isinstance(interaction.user, discord.Member) else None
    role_names = {r.name.strip().lower() for r in (member.roles if member else [])}
    allowed_by_role = bool(role_names & CLEAR_ALLOWED_ROLES)
    allowed_by_perm = bool(member and member.guild_permissions.manage_messages)
    if not (allowed_by_role or allowed_by_perm):
        await interaction.response.send_message(
            "❌ คำสั่งนี้ใช้ได้เฉพาะ role " + ", ".join(sorted(CLEAR_ALLOWED_ROLES)).upper() + " หรือคนที่มีสิทธิ์จัดการข้อความ",
            ephemeral=True,
        )
        return
    if _purge_running:
        await interaction.response.send_message("⏳ กำลังลบรอบก่อนหน้าอยู่ รอให้เสร็จก่อนครับ", ephemeral=True)
        return
    days = max(0, int(days))
    since = datetime.now(timezone.utc) - timedelta(days=days) if days else None
    scope = f"ย้อนหลัง {days} วัน" if days else "ทั้งหมดตั้งแต่แรก"
    await interaction.response.send_message(
        f"🧹 เริ่มลบข้อความแจ้งพัก ({scope}) ในทุกห้องแล้ว\n"
        f"ข้อความเก่ากว่า 14 วัน Discord ให้ลบได้ทีละข้อความ อาจใช้เวลานาน — เสร็จแล้วบอทจะแจ้งในห้องนี้",
        ephemeral=True,
    )
    _purge_running = True
    spawn(_run_purge(interaction, since, scope))


async def _run_purge(interaction: discord.Interaction, since, scope: str):
    global _purge_running
    started = time_module.time()
    total, rooms, skipped = 0, 0, 0
    sem = asyncio.Semaphore(4)                         # ลบพร้อมกันได้หลายห้อง (rate limit ของ Discord แยกตามห้อง)

    async def one(ch, me_member):
        nonlocal total, rooms, skipped
        perms = ch.permissions_for(me_member)
        if not (perms.view_channel and perms.read_message_history):
            skipped += 1
            return
        async with sem:
            try:
                n = await _purge_break_messages(ch, since)
            except Exception as e:
                logger.warning(f"[CLEAR] #{ch.name}: {e}")
                skipped += 1
                return
        if n:
            total += n
            rooms += 1
            logger.info(f"[CLEAR] ลบข้อความแจ้งพัก {n} ข้อความใน #{ch.name}")

    try:
        guilds = [interaction.guild] if interaction.guild else discord_bot.guilds
        jobs = [one(ch, g.me) for g in guilds for ch in [*g.text_channels, *g.voice_channels]]
        await asyncio.gather(*jobs)
    finally:
        _purge_running = False

    mins = (time_module.time() - started) / 60
    msg = (f"🧹 ลบข้อความแจ้งพักเสร็จแล้ว ({scope}): **{total}** ข้อความ จาก {rooms} ห้อง · ใช้เวลา {mins:.1f} นาที\n"
           f"ข้อความ \"ไป...\" ที่ยังไม่กลับที่นั่งภายใน {KEEP_OPEN_BREAK_HOURS} ชม.ล่าสุด เก็บไว้ให้")
    if skipped:
        msg += f"\n⚠️ ข้าม {skipped} ห้องที่บอทอ่านประวัติไม่ได้"
    logger.info(f"[CLEAR] เสร็จ: {total} ข้อความ {rooms} ห้อง {mins:.1f} นาที")
    try:
        if time_module.time() - started < 14 * 60:
            await interaction.followup.send(msg, ephemeral=True)     # token ของคำสั่งใช้ได้ 15 นาที
        elif interaction.channel is not None:
            await interaction.channel.send(f"{interaction.user.mention} {msg}", delete_after=600)
    except Exception as e:
        logger.warning(f"[CLEAR] แจ้งผลไม่สำเร็จ: {e}")


@discord_bot.tree.command(name="status", description="ดูสถานะบอทและห้องทำงานของพนักงาน")
async def status_command(interaction: discord.Interaction):
    # จำกัดให้ใช้ได้เฉพาะ status channel เท่านั้น
    if STATUS_CHANNEL_ID and interaction.channel_id != STATUS_CHANNEL_ID:
        await interaction.response.send_message(
            "❌ คำสั่งนี้ใช้ได้เฉพาะใน status channel เท่านั้น", ephemeral=True
        )
        return

    th_now = get_thai_time()
    now = th_now.strftime("%d/%m %H:%M:%S")
    hour = th_now.hour
    lines = [f"🟢 **Bot Status** — `{now}`",
             f"⏱ Hour slot: `{hour:02d}:00 – {(hour+1)%24:02d}:00`",
             ""]

    # รวบรวมข้อมูลห้องทำงานของทุกคนที่มีสถิติ
    work_info: list[tuple[str, str, float]] = []  # (name, channel_name, seconds)
    # ทุกคนที่มีสถิติชั่วโมงนี้ + คนที่อยู่ในห้องเสียงตอนนี้ (รวม session ที่กำลังอยู่)
    member_ids = set(discord_bot._hour_time) | set(discord_bot._voice_join_time)
    for member_id in member_ids:
        total = discord_bot.channel_time_this_hour(member_id)
        if not total:
            continue

        best_ch_id = max(total, key=lambda c: total[c])
        best_secs = total[best_ch_id]

        # หาชื่อห้องและชื่อพนักงาน
        ch_obj = discord_bot.get_channel(best_ch_id)
        ch_name = f"#{ch_obj.name}" if ch_obj else f"ID:{best_ch_id}"
        disc_id = str(member_id)
        name = staff_name_by_discord(disc_id) or disc_id
        work_info.append((name, ch_name, best_secs))

    if work_info:
        work_info.sort(key=lambda x: x[1])  # เรียงตามห้อง
        lines.append(f"**ห้องทำงาน ({len(work_info)} คน):**")
        for name, ch_name, secs in work_info:
            mins = int(secs // 60)
            lines.append(f"• **{name}** → {ch_name} ({mins} นาที)")
    else:
        lines.append("_ยังไม่มีข้อมูลห้องทำงาน (รอพนักงานเข้า voice channel)_")

    await interaction.response.send_message("\n".join(lines))


# ---------------------------------------------------------------------------
# Telegram userbot
# ---------------------------------------------------------------------------
async def supabase_restore_open_breaks() -> None:
    """ตอน startup โหลดการพักที่ยังเปิดอยู่ (จากตารางหลัก break_logs) กลับเข้า _currently_out"""
    global _out_restored
    if not supabase:
        _out_restored = True
        return
    try:
        now = get_thai_time()
        break_date = get_break_date_from_time(now)
        prev_date = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        def _q(cols: str):
            return supabase.from_(BREAK_TABLES[0]) \
                .select(cols) \
                .in_("break_date", [break_date, prev_date]) \
                .is_("break_end", "null") \
                .execute()
        try:
            res = await sb(lambda: _q("staff_name, break_start, break_reason, chat_id"))
        except Exception:
            # คอลัมน์ chat_id ยังไม่ได้เพิ่มในฐานข้อมูล → โหลดแบบไม่มี chat_id (หาเวลาจำกัดจากทุกกลุ่มแทน)
            res = await sb(lambda: _q("staff_name, break_start, break_reason"))
        if not res.data:
            logger.info("[Supabase] ไม่มี open break sessions ค้างอยู่")
            _out_restored = True
            return
        restored = 0
        stale: list[str] = []
        for r in res.data:
            tid = TID_BY_NAME.get(r["staff_name"])
            chat_id = str(r.get("chat_id") or "")
            try:
                st = datetime.fromisoformat(str(r.get("break_start"))).astimezone(TH_TZ)
            except (TypeError, ValueError):
                st = None
            if st is not None and now - st > timedelta(hours=STALE_BREAK_HOURS):
                # พักค้างนานผิดปกติ (น่าจะปิดไม่สำเร็จ) → ไม่นับว่ายังพัก: ไม่เตือนซ้ำ ไม่ลากเก็บตกย้อน 3 ชม.
                stale.append(f"{r['staff_name']} ({st:%d/%m %H:%M} · {r.get('break_reason') or '-'})")
                continue
            if tid and tid not in _currently_out:
                _currently_out[tid] = chat_id
                restored += 1
            if tid and tid not in OUT_INFO:
                try:
                    start = datetime.fromisoformat(str(r.get("break_start"))).astimezone(TH_TZ)
                except (TypeError, ValueError):
                    start = now
                activity = str(r.get("break_reason") or "")
                limit = group_activity_limit(chat_id, activity)
                over = (now - start).total_seconds() / 60 - (limit or 0)
                OUT_INFO[tid] = {
                    "name": r["staff_name"], "discord_id": EMPLOYEES.get(tid, {}).get("discord_id", ""),
                    "activity": activity, "start": start, "chat_id": chat_id,
                    # เกินเวลามานานแล้วตอนบอทปิดอยู่ → น่าจะเตือนครบแล้ว ไม่เตือนซ้ำ
                    # บอทรีสตาร์ทระหว่างพัก: เกินเวลาอยู่แล้ว → เตือนต่อทันที (นับครั้งต่อจากที่ควรเตือนไปแล้ว)
                    "alerts": (1 + int(over // OVERDUE_REPEAT_MINUTES)) if (limit is not None and over > 0
                                                                           and OVERDUE_REPEAT_MINUTES > 0) else 0,
                    "last_alert": None,
                    # ใกล้ครบ/เกินเวลาแล้วตอนบอทเปิด → ไม่ต้องเตือนล่วงหน้า
                    "prewarned": limit is None or over > -OVERDUE_PREWARN_MINUTES,
                }
        logger.info(f"[Supabase] Restored {restored} open break sessions → _currently_out")
        if stale:
            logger.warning(f"[Supabase] ข้ามพักค้างเกิน {STALE_BREAK_HOURS} ชม.: {', '.join(stale)}")
            spawn(_notify_stale_breaks(stale))
        _out_restored = True
    except Exception as e:
        logger.error(f"[Supabase] supabase_restore_open_breaks error: {e}")


async def _notify_stale_breaks(stale: list[str]) -> None:
    try:
        await discord_bot.wait_until_ready_event()
        await discord_bot.send_status(f"⚠️ มีรายการพักค้างเกิน {STALE_BREAK_HOURS} ชม. (ยังไม่มีเวลากลับ) — บอทไม่นับว่ายังพัก "
                                      f"ตรวจใน K36:\n" + "\n".join(f"• {x}" for x in stale[:15]))
    except Exception:
        pass


_bg_started = False


def start_background_sync() -> None:
    """เริ่มงานเบื้องหลังที่ต้องมีแค่ชุดเดียว (เรียกซ้ำได้ จะไม่สร้างซ้ำ)"""
    global _bg_started
    if _bg_started or not supabase:
        return
    _bg_started = True
    spawn(watch_realtime_forever())
    spawn(poll_ss_notices_forever())
    spawn(poll_data_forever())
    spawn(bot_status_heartbeat())


async def reload_all_data() -> None:
    global REGISTRY_DIRTY
    await load_employees_from_supabase()
    await load_target_groups()
    REGISTRY_DIRTY = True                       # เผื่อพลาดสัญญาณตอนหลุด → ทะเบียน/สีโหลดใหม่รอบถัดไป
    NICK_SYNC_NOW.set()


DATA_POLL_EVERY = 300     # วินาที — สำรองเผื่อ Realtime หลุด (เดิม 60; ข้อมูลหลักมาทาง Realtime ตอนกดบันทึก)


async def poll_data_forever() -> None:
    """⏱️ กันเหนียว: รีโหลดพนักงาน+กลุ่ม+ทะเบียนทุก 5 นาที "เสมอ" — แม้ Realtime ต่อได้แต่ไม่มี event วิ่งมา
    (เช่น ตาราง users ยังไม่ถูก add เข้า publication supabase_realtime ฝั่ง K36)
    ข้อมูลจะตามทันภายใน 5 นาทีโดยไม่ต้องรีสตาร์ทบอท (ถ้า Realtime ทำงาน จะเห็นทันทีที่กดบันทึก)
    query เล็กมาก (พนักงาน ~150 แถว + กลุ่มไม่กี่แถว) จึงไม่หนักทั้งบอทและฐานข้อมูล"""
    while True:
        await asyncio.sleep(DATA_POLL_EVERY)
        try:
            await reload_all_data()
        except Exception as e:
            logger.error(f"[Poll] reload error: {e}")


REALTIME_DOWN_LIMIT = 60   # หลุดนานเกินกี่วินาที (หลังไลบรารีลองต่อเองแล้ว) ถึงสร้าง connection ใหม่


def _rt_key(args) -> str:
    """ดึงค่า key ของแถวที่เปลี่ยนจาก payload ของ Realtime (รูปแบบต่างกันตามเวอร์ชันไลบรารี)"""
    try:
        p = args[0] if args else {}
        if hasattr(p, "data"):
            p = p.data
        if isinstance(p, dict):
            for k in ("record", "new", "old_record", "old"):
                r = p.get(k) or (p.get("data") or {}).get(k)
                if isinstance(r, dict) and r.get("key"):
                    return str(r["key"])
    except Exception:
        pass
    return str(args[:1])


SS_NOTICE_EVERY = 15   # วินาที — เช็คข้อความแจ้งจากบอทกระจายแชท SaleSmartly (K36)


async def poll_ss_notices_forever() -> None:
    """บอทกระจายแชท (K36) โยนแชทที่ลูกค้ารอคำตอบของคนที่กดพักไปให้คนอื่น → ฝากข้อความไว้ที่ Supabase
    ตัวนี้รับข้อความแล้วตอบใต้ข้อความ "ไป..." ของคนนั้น ในห้องเดียวกับที่แจ้งพัก
    แยกเป็นอิสระ: พัง/ไม่มีฟังก์ชันใน Supabase ก็ไม่กระทบการแจ้งพัก ย้ายห้อง นับแชท"""
    missing_logged = False
    while True:
        await asyncio.sleep(SS_NOTICE_EVERY)
        try:
            res = await sb(lambda: supabase.rpc("botlink_take_ss_notices").execute())
            rows = res.data if isinstance(res.data, list) else []
        except Exception as e:
            if not missing_logged:
                logger.warning(f"[SS-NOTICE] อ่านข้อความแจ้งไม่ได้: {type(e).__name__}: {str(e)[:150]}")
                missing_logged = True
            continue
        missing_logged = False
        for row in rows:
            try:
                await deliver_ss_notice(row)
            except Exception as e:
                logger.warning(f"[SS-NOTICE] ส่งไม่สำเร็จ {row.get('staff_name')}: {e}")


async def deliver_ss_notice(row: dict) -> None:
    name = str(row.get("staff_name") or "").strip().upper()
    text = str(row.get("text") or "").strip()
    if not name or not text:
        return
    emp = EMPLOYEES.get(TID_BY_NAME.get(name, ""))
    if not emp:
        logger.info(f"[SS-NOTICE] ไม่พบ {name} ในรายชื่อพนักงาน — ข้าม")
        return
    _guild, member = await discord_bot.find_member(emp["discord_id"])
    if member is None:
        logger.info(f"[SS-NOTICE] ไม่พบ {name} ใน Discord — ข้าม")
        return
    ref = discord_bot._last_activity_message.get(member.id)
    sent = None
    if ref is not None:
        sent = await ref.reply(text)                       # ตอบใต้ข้อความ "ไป..." ของคนนั้น
    else:
        ch_id = discord_bot._last_notified_channel.get(member.id)
        ch = await discord_bot.find_voice_channel_by_id(str(ch_id)) if ch_id else None
        if ch is not None:
            sent = await ch.send(f"**{name}** {text}")
    if sent is None:
        logger.info(f"[SS-NOTICE] {name} ไม่มีข้อความพักที่จะตอบ (อาจกลับที่นั่งแล้ว/บอทรีสตาร์ท) — ข้าม")
        return
    discord_bot._ss_notice_msgs.setdefault(member.id, []).append(sent)
    discord_bot._sweep_channels[sent.channel.id] = time_module.time()   # ให้ตัวเก็บกวาดตามลบ ถ้าบอทรีสตาร์ท
    logger.info(f"[SS-NOTICE] {name}: {text}")


async def watch_realtime_forever() -> None:
    """ดักการเปลี่ยนแปลงตาราง users และ telegram_groups ผ่าน Supabase Realtime → รีโหลดทันที

    [FIX] เดิมแยกเป็น 2 ฟังก์ชันที่เขียนไม่เหมือนกัน: ตัว users จับไม่ได้ว่าหลุด (วน sleep เฉยๆ)
    ตัว telegram_groups ไม่มี reconnect เลย — ตอนนี้ใช้ connection เดียว ฟัง 2 ตาราง
    และเช็คสถานะทุก 5 วิ ถ้าหลุดนานเกินกำหนดจะต่อใหม่ แล้วรีโหลดข้อมูลชดเชย event ที่พลาดไป"""
    try:
        from realtime import AsyncRealtimeClient
    except ImportError:
        logger.warning("[EMPLOYEES] ไม่มี realtime library → poll ทุก 30 วินาที")
        while True:
            await asyncio.sleep(30)
            await load_employees_from_supabase()

    realtime_url = _supabase_url.replace("https://", "wss://") + "/realtime/v1"
    loop = asyncio.get_running_loop()

    # callback ต้องเป็นฟังก์ชันธรรมดา ไม่ใช่ async def
    # ไลบรารี realtime เรียกแบบ binding.callback(payload, ref) เฉยๆ ไม่ได้ await
    def make_callback(log_msg: str, reload_fn):
        def callback(*_args, **_kwargs):
            logger.info(log_msg)
            asyncio.run_coroutine_threadsafe(reload_fn(), loop)
        return callback

    first = True
    while True:
        rt_client = None
        try:
            rt_client = AsyncRealtimeClient(realtime_url, _supabase_key)
            await rt_client.connect()
            await rt_client.channel("users-changes").on_postgres_changes(
                event="*", schema="public", table="users",
                callback=make_callback("[EMPLOYEES] Realtime: ตรวจพบการเปลี่ยนแปลง → รีโหลด",
                                       load_employees_from_supabase),
            ).subscribe()
            await rt_client.channel("groups-changes").on_postgres_changes(
                event="*", schema="public", table="telegram_groups",
                callback=make_callback("[GROUPS] Realtime: ตรวจพบการเปลี่ยนแปลงใน telegram_groups → รีโหลดทันที",
                                       load_target_groups),
            ).subscribe()
            # ตารางหน้าที่ (settings key duty_roster_*) เปลี่ยน → ปรับสีชื่อทันที
            # (ถ้าตาราง settings ไม่ได้เปิด Realtime ใน Supabase ก็ไม่เป็นไร — บอทเช็คเองทุก 15 วิอยู่แล้ว)
            def on_settings_change(*args, **_kw):
                global REGISTRY_DIRTY
                key = _rt_key(args)
                if key.startswith("duty_roster_") or key in (STREAM_EXEMPT_KEY, STREAM_ROOMS_KEY):
                    loop.call_soon_threadsafe(NICK_SYNC_NOW.set)
                elif key in nickname.REGISTRY_KEYS or key.startswith(("open_time_", "close_time_")):
                    logger.info(f"[REGISTRY] Realtime: {key} เปลี่ยน → โหลดทะเบียนใหม่")
                    REGISTRY_DIRTY = True
                    loop.call_soon_threadsafe(NICK_SYNC_NOW.set)
            await rt_client.channel("settings-changes").on_postgres_changes(
                event="*", schema="public", table="settings", callback=on_settings_change,
            ).subscribe()
            # สีเว็บ (หน้านับแชท → ตั้งค่าเว็บ) เปลี่ยน → ปรับสีชื่อทันที
            await rt_client.channel("chatcount-changes").on_postgres_changes(
                event="*", schema="public", table="chatcount_settings",
                callback=lambda *_a, **_k: loop.call_soon_threadsafe(NICK_SYNC_NOW.set),
            ).subscribe()
            logger.info("[REALTIME] กำลัง watch users + telegram_groups + settings(ตารางหน้าที่/ทะเบียน) + chatcount_settings(สีเว็บ)")
            if not first:
                await reload_all_data()          # ระหว่างหลุดอาจพลาด event ไป → โหลดใหม่ให้ทันข้อมูลล่าสุด
            first = False

            down_since = None
            while True:
                await asyncio.sleep(5)
                if rt_client.is_connected:
                    down_since = None
                    continue
                down_since = down_since or time_module.time()
                if time_module.time() - down_since > REALTIME_DOWN_LIMIT:
                    raise ConnectionError(f"หลุดเกิน {REALTIME_DOWN_LIMIT} วินาที")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[REALTIME] disconnected: {e} → reconnect in 10s")
        finally:
            if rt_client is not None:
                try:
                    await rt_client.close()
                except Exception:
                    pass
        await asyncio.sleep(10)


async def start_telegram(on_activity):
    api_id = int(os.environ.get("TELEGRAM_API_ID", "0"))
    api_hash = os.environ.get("TELEGRAM_API_HASH", "")
    phone = os.environ.get("TELEGRAM_PHONE", "")
    session_str = os.environ.get("TELEGRAM_SESSION", "")

    if not api_id or not api_hash or not phone:
        logger.warning("Missing TELEGRAM_API_ID / TELEGRAM_API_HASH / TELEGRAM_PHONE. Telegram bot disabled.")
        return

    if not session_str:
        logger.error(
            "TELEGRAM_SESSION is not set. "
            "Run 'python bot/auth.py' in the Shell to authenticate and get the session string, "
            "then save it as TELEGRAM_SESSION environment variable."
        )
        return

    session = StringSession(session_str)
    client = TelegramClient(session, api_id, api_hash)

    # กัน session ชนกันตอน deploy (Railway เปิดตัวใหม่ก่อนปิดตัวเก่า): รอให้ตัวเก่าปิด Telegram ก่อนค่อยล็อกอิน
    # (ใช้ session เดียวจาก 2 ที่พร้อมกัน → Telegram เพิกถอน key ต้อง auth ใหม่)
    await wait_for_other_instance()
    await client.start(phone=phone)

    saved = client.session.save()
    if saved != session_str:
        logger.info("=" * 60)
        logger.info("NEW SESSION STRING — save as TELEGRAM_SESSION secret:")
        logger.info(saved)
        logger.info("=" * 60)

    me = await client.get_me()
    logger.info(f"Telegram connected as: {me.username or me.first_name}")
    global TG_CLIENT
    TG_CLIENT = client
    await discord_bot.wait_until_ready_event()
    # โหลดกลุ่ม Telegram จาก Supabase K36
    await load_target_groups()
    # โหลดพนักงานจาก Supabase K36
    await load_employees_from_supabase()
    await supabase_restore_open_breaks()
    await discord_bot.send_status(f"🟢 **Bot online** — Telegram + Discord connected{f' · build `{BOT_BUILD}`' if BOT_BUILD else ''}")

    # Realtime + poll สำรอง เริ่มครั้งเดียวตลอดอายุโปรแกรม
    # [FIX] เดิมสร้างใหม่ทุกครั้งที่ Telegram reconnect โดยไม่ปิดตัวเก่า → connection/poller ซ้อนกันเรื่อยๆ
    start_background_sync()

    @client.on(events.NewMessage())
    async def handler(event):
        try:
            # ตัดจบตั้งแต่บรรทัดแรก — event.chat_id มีมาให้ในตัว event อยู่แล้ว
            # ไม่ต้องเรียก get_chat() (ซึ่งบางครั้งต้องยิงถาม Telegram กลับไป) ทุกข้อความ
            chat_id = norm_chat_id(getattr(event, "chat_id", None))

            # 💰 กลุ่มของเว็บ (ปรับยอดเข้าบริษัท) — ทำแยก ไม่ให้ช้า/พังไปถึงระบบเช็คอิน
            is_adjust = adjust_refs is not None and adjust_refs.is_group(chat_id)
            if is_adjust:
                spawn(adjust_refs.on_new_message(event.message, event.chat_id))

            group = GROUPS_BY_CHAT.get(chat_id)
            if not group:
                if not is_adjust and not getattr(event, "is_private", False):
                    await log_unknown_chat(event, chat_id)
                return

            text = event.message.text or ""
            sender = getattr(event.message.sender, "username", None) or getattr(event.message.sender, "first_name", "unknown") if event.message.sender else "unknown"
            logger.info(f"[Jun88] from {sender}: {text[:120]!r}")
            handled = await handle_group_text(chat_id, group["name"], text)
            await tg_mark_seen(getattr(event.message, "date", None), flush=handled)
        except Exception as e:
            logger.error(f"Error handling Telegram message: {e}")

    @client.on(events.MessageEdited())
    async def edited_handler(event):
        try:
            if adjust_refs is not None and adjust_refs.is_group(norm_chat_id(getattr(event, "chat_id", None))):
                await adjust_refs.on_edited_message(event.message, event.chat_id)
        except Exception as e:
            logger.error(f"[ADJUST] Error handling edited message: {e}")

    @client.on(events.MessageDeleted())
    async def deleted_handler(event):
        try:
            if adjust_refs is not None and (adjust_refs.groups or adjust_refs.dests):
                await adjust_refs.on_deleted(getattr(event, "chat_id", None), list(getattr(event, "deleted_ids", []) or []))
        except Exception as e:
            logger.error(f"[ADJUST] Error handling deleted message: {e}")

    # ข้อความที่พลาดไประหว่างบอทรีสตาร์ท/deploy (เช่น กด "กลับที่นั่ง" ตอนบอทปิดอยู่) → เก็บตกให้ก่อนเริ่มฟังของใหม่
    try:
        await replay_missed_telegram(client)
    except Exception as e:
        logger.warning(f"[REPLAY] เก็บตกข้อความไม่สำเร็จ: {e}")
        try:
            await discord_bot.send_status(f"⚠️ เก็บตกข้อความไม่สำเร็จ: `{type(e).__name__}: {str(e)[:200]}`")
        except Exception:
            pass

    logger.info(f"[GROUPS] เริ่มฟัง {len(GROUPS_BY_CHAT)} กลุ่ม (จับคู่ด้วย chat_id)")
    if not LOG_UNKNOWN_GROUPS:
        logger.info("[GROUPS] ปิด log กลุ่มที่ไม่ได้ตั้งค่าไว้ — ถ้าจะหา chat_id ใหม่ ตั้ง env LOG_UNKNOWN_GROUPS=1 แล้วรีสตาร์ท")
    try:
        await client.run_until_disconnected()
    finally:
        if TG_CLIENT is client:
            TG_CLIENT = None
        try:
            await client.disconnect()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# ประมวลผลข้อความในกลุ่มเช็คอิน (ใช้ทั้งข้อความสด และข้อความที่เก็บตกหลังรีสตาร์ท)
# ---------------------------------------------------------------------------
def _tg_stamp(msg_dt: datetime) -> str:
    """เวลาของข้อความ Telegram → รูปแบบเดียวกับเวลาในข้อความ ("dd/mm HH:MM:SS" ในโซน TG_TZ)"""
    if msg_dt.tzinfo is None:
        msg_dt = msg_dt.replace(tzinfo=timezone.utc)
    return msg_dt.astimezone(TG_TZ).strftime("%d/%m %H:%M:%S")


def _before_current_break(tid: str, msg_dt: datetime | None) -> bool:
    """ข้อความนี้ส่งมาก่อน (หรือพร้อม) เวลาเริ่มพักรอบปัจจุบันของคนนี้ไหม"""
    start = (OUT_INFO.get(tid) or {}).get("start")
    if start is None or msg_dt is None:
        return False
    if msg_dt.tzinfo is None:
        msg_dt = msg_dt.replace(tzinfo=timezone.utc)
    if start.tzinfo is None:
        start = start.replace(tzinfo=TH_TZ)
    return msg_dt <= start


async def handle_group_text(chat_id: str, group_name: str, text: str, replay: bool = False, msg_dt=None) -> bool:
    """คืน True ถ้าข้อความนี้เป็นเช็คอิน/กลับที่นั่ง/เตือน ที่บอทสนใจ

    replay=True = ข้อความเก่าที่พลาดไปตอนบอทปิดอยู่ → ทำเฉพาะที่ยังค้าง:
      - "กลับที่นั่ง" เฉพาะคนที่ระบบยังจำว่าพักอยู่ (ไม่งั้นแปลว่าจัดการไปแล้วก่อนรีสตาร์ท)
      - เช็คอินออก เฉพาะคนที่ยังไม่ได้อยู่ในรายชื่อคนพัก
      - ไม่เตือนล่วงหน้าซ้ำ"""
    # กลุ่มกะงาน → ข้าม ไม่ประมวลผล
    if chat_id in SHIFT_CHAT_IDS:
        return False
    parsed = parse_message(text, group_name, chat_id)
    if parsed is None and is_telegram_prewarn(text):
        if replay:
            return True
        # บอทเช็คอินเตือน "เหลือเวลาไม่ถึง 1 นาที" → เตือนใน Discord พร้อมกันทันที
        tid_match = TID_RE.search(text)
        if tid_match:
            await telegram_prewarn(tid_match.group(1), text)
        return True
    if parsed:
        tid = parsed["telegram_id"]
        if replay:
            # ข้อความเก็บตก: ถ้าในข้อความไม่มีเวลา ให้ใช้เวลาของข้อความ Telegram (ไม่ใช่เวลาตอนนี้)
            if msg_dt is not None and not re.search(r"\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2}", text):
                parsed["timestamp"] = _tg_stamp(msg_dt)
            if _before_current_break(tid, msg_dt):
                return True              # ข้อความเก่ากว่าการพักรอบปัจจุบัน (เป็นของรอบก่อน) → ไม่เกี่ยวแล้ว
            if parsed["is_return"] and tid not in _currently_out:
                return True
            if not parsed["is_return"]:
                if tid in _currently_out:
                    return True
                emp = EMPLOYEES.get(tid)
                # เคยบันทึกการพักรอบนี้ไปแล้วก่อนรีสตาร์ท (เวลาเริ่มตรงกัน) → ไม่ลงซ้ำ
                if emp and await _break_logged(emp["name"], parsed.get("timestamp")):
                    return True
            logger.info(f"[REPLAY] เก็บตก {parsed['activity']} ของ id={tid} ({parsed.get('timestamp')})")
        else:
            logger.info(f"[PARSE OK] id={tid} activity={parsed['activity']}")
        await on_activity(parsed)
        return True
    if "รหัสผู้ใช้" in text:
        # กรณีกลับที่นั่งล้มเหลวเพราะบอทเทเลแกรมรีเซท
        is_failed_return = any(kw in text for kw in RETURN_KEYWORDS) and "ไม่มีกิจกรรม" in text
        if is_failed_return:
            tid_match = TID_RE.search(text)
            if tid_match:
                tid = tid_match.group(1)
                emp = EMPLOYEES.get(tid)
                # [FIX] เก็บตก: กดกลับ "ก่อน" เริ่มพักรอบนี้ → ห้ามปิดพักรอบที่กำลังพักอยู่ (29/12 GRACIE/XANDER/MELIE)
                if replay and _before_current_break(tid, msg_dt):
                    return True
                if emp and (not replay or tid in _currently_out):
                    # ปิด break session ใน Supabase เสมอ ไม่ว่าจะอยู่ใน _currently_out หรือไม่
                    # (กรณีบอท Telegram รีเซทข้ามตี 1 ทำให้ _currently_out ว่าง)
                    async with person_lock(emp["name"]):
                        # เก็บตก → ใช้เวลาที่กดจริง ไม่ใช่เวลาที่บอทเพิ่งมาอ่านเจอ
                        await _handle_failed_return(tid, emp, group_name,
                                                    _tg_stamp(msg_dt) if replay and msg_dt else None)
            return True
        if not replay:
            logger.warning(f"[PARSE FAIL] Has รหัสผู้ใช้ but parse failed. Full text: {text!r}")
    return False


# เวลาข้อความ Telegram ล่าสุดที่บอทเห็น (เก็บใน settings) → หลังรีสตาร์ทรู้ว่าต้องเก็บตกตั้งแต่เมื่อไหร่
TG_LAST_SEEN_KEY = "botlink_tg_last_seen"
STALE_BREAK_HOURS = 12            # ตอนรีสตาร์ท: พักที่ยังไม่ปิดนานกว่านี้ = ค้างผิดปกติ ไม่นับว่ายังพัก
REPLAY_MAX_PER_GROUP = 3000       # เก็บตกอ่านได้สูงสุดกี่ข้อความต่อกลุ่ม (นับจากล่าสุดย้อนไป)
REPLAY_MAX_MINUTES = 180          # เก็บตกย้อนหลังได้ไม่เกินกี่นาที (บอทปิดนานกว่านี้ = ถือว่าตกไปแล้ว)
REPLAY_DEFAULT_MINUTES = 120      # ไม่รู้ว่าปิดตั้งแต่เมื่อไหร่ (ครั้งแรก) → ย้อนดูเท่านี้ (ปลอดภัย เพราะเช็คกับฐานข้อมูลก่อนทำซ้ำ)
_tg_last_seen: datetime | None = None
_tg_last_seen_saved = 0.0


async def tg_mark_seen(dt, flush: bool = False) -> None:
    """จำเวลาข้อความล่าสุด และบันทึกลง settings (ทันทีถ้าเป็นข้อความสำคัญ ไม่งั้นไม่ถี่กว่า 20 วิ)"""
    global _tg_last_seen, _tg_last_seen_saved
    if dt is None or not supabase:
        return
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if _tg_last_seen is None or dt > _tg_last_seen:
        _tg_last_seen = dt
    if not flush and time_module.time() - _tg_last_seen_saved < 20:
        return
    _tg_last_seen_saved = time_module.time()
    val = _tg_last_seen.isoformat()
    try:
        await sb(lambda: supabase.from_("settings").upsert({"key": TG_LAST_SEEN_KEY, "value": val}, on_conflict="key").execute())
    except Exception as e:
        logger.warning(f"[REPLAY] บันทึกเวลาข้อความล่าสุดไม่ได้: {e}")


async def replay_missed_telegram(client) -> None:
    """ตอนเริ่มบอท: อ่านข้อความในกลุ่มเช็คอินที่เข้ามาระหว่างบอทปิดอยู่ แล้วทำต่อให้ (เรียงตามเวลา)
    กันเคสพนักงานกด "กลับที่นั่ง" ตอน deploy/รีสตาร์ท แล้วบอทไม่รู้ → เตือนพักเกินเวลาซ้ำๆ ทั้งที่กลับแล้ว"""
    global _tg_last_seen
    if not supabase or not GROUPS_BY_CHAT:
        try:
            await discord_bot.send_status("⚠️ ไม่ได้เก็บตกข้อความ: ยังไม่มีรายชื่อกลุ่ม Telegram" if supabase else "⚠️ ไม่ได้เก็บตกข้อความ: ไม่มี Supabase")
        except Exception:
            pass
        return
    now = datetime.now(timezone.utc)
    since = None
    try:
        res = await sb(lambda: supabase.from_("settings").select("value").eq("key", TG_LAST_SEEN_KEY).execute())
        raw = ((res.data or [{}])[0] or {}).get("value")
        if raw:
            since = datetime.fromisoformat(str(raw))
            if since.tzinfo is None:
                since = since.replace(tzinfo=timezone.utc)
    except Exception as e:
        logger.warning(f"[REPLAY] อ่านเวลาข้อความล่าสุดไม่ได้: {e}")
    if since is None:
        since = now - timedelta(minutes=REPLAY_DEFAULT_MINUTES)
    # คนที่ยังพักค้างอยู่ (โหลดจากฐานข้อมูล) → ย้อนไปถึงตอนเขาเริ่มพักด้วย เผื่อ "กลับที่นั่ง" ของเขาหลุดไปก่อนหน้านั้น
    for info in OUT_INFO.values():
        st = info.get("start")
        if st is not None:
            st_utc = st.astimezone(timezone.utc) if st.tzinfo else st.replace(tzinfo=timezone.utc)
            if st_utc < since:
                since = st_utc
    if now - since > timedelta(minutes=REPLAY_MAX_MINUTES):
        since = now - timedelta(minutes=REPLAY_MAX_MINUTES)
    msgs = []
    if since is not None:
        async def find_entity(chat_id: str):
            for cand in (int("-100" + chat_id), -int(chat_id), int(chat_id)):
                try:
                    return await client.get_input_entity(cand)
                except Exception:
                    continue
            return None
        dialogs_loaded = False
        truncated: list[str] = []
        for chat_id, group in list(GROUPS_BY_CHAT.items()):
            if chat_id in SHIFT_CHAT_IDS:
                continue
            entity = await find_entity(chat_id)
            if entity is None and not dialogs_loaded:
                # session ยังไม่รู้จักกลุ่ม (เพิ่งเปิด/เปลี่ยนเครื่อง) → โหลดรายชื่อแชทให้รู้จักก่อน แล้วลองใหม่
                dialogs_loaded = True
                try:
                    await client.get_dialogs(limit=300)
                except Exception as e:
                    logger.warning(f"[REPLAY] โหลดรายชื่อแชทไม่ได้: {e}")
                entity = await find_entity(chat_id)
            if entity is None:
                logger.warning(f"[REPLAY] หา entity ของกลุ่ม {group.get('name')} ({chat_id}) ไม่เจอ")
                continue
            try:
                n0 = len(msgs)
                # อ่านจาก "ใหม่ → เก่า" จนถึงเวลาเริ่ม · เกินเพดาน = ตัดฝั่งเก่าทิ้ง (ข้อความล่าสุดสำคัญสุด เช่น กลับที่นั่ง)
                # (เดิมอ่านเก่า → ใหม่ limit 300 → ย้อนไกลแล้วข้อความล่าสุดหาย: 20/12 THEE/BRANT/GARETH/TEEMEE)
                seen_n, hit_since = 0, False
                async for m in client.iter_messages(entity, limit=REPLAY_MAX_PER_GROUP):
                    seen_n += 1
                    if m.date and m.date <= since:
                        hit_since = True
                        break
                    if m.date and (m.text or ""):
                        msgs.append((m.date, chat_id, group["name"], m.text))
                if seen_n >= REPLAY_MAX_PER_GROUP and not hit_since:
                    truncated.append(group.get("name") or chat_id)
                logger.info(f"[REPLAY] {group.get('name')}: {len(msgs) - n0} ข้อความหลัง {since.astimezone(TH_TZ):%H:%M:%S}")
            except Exception as e:
                logger.warning(f"[REPLAY] อ่านข้อความกลุ่ม {group.get('name')} ไม่ได้: {e}")
        msgs.sort(key=lambda x: x[0])
        done = 0
        replayed: list[str] = []
        for dt, chat_id, gname, text in msgs:
            try:
                before = dict(_currently_out)
                if await handle_group_text(chat_id, gname, text, replay=True, msg_dt=dt):
                    done += 1
                    for tid in set(before) ^ set(_currently_out):
                        nm = EMPLOYEES.get(tid, {}).get("name", tid)
                        replayed.append(f"• {nm} {'กลับที่นั่ง' if tid in before else 'ออกพัก'} ({dt.astimezone(TH_TZ):%H:%M})")
            except Exception as e:
                logger.warning(f"[REPLAY] ประมวลผลข้อความเก่าไม่สำเร็จ: {e}")
        logger.info(f"[REPLAY] เก็บตกตั้งแต่ {since.astimezone(TH_TZ):%H:%M:%S}: อ่าน {len(msgs)} ข้อความ · เกี่ยวข้อง {done}")
        # รายงานในห้องสถานะบอท (ดูได้โดยไม่ต้องเปิด Railway)
        try:
            await discord_bot.send_status(f"🔁 เก็บตกข้อความระหว่างรีสตาร์ท ตั้งแต่ {since.astimezone(TH_TZ):%H:%M}: อ่าน {len(msgs)} · ทำต่อ {done}"
                                          + ("\n" + "\n".join(replayed[:10]) if replayed else "")
                                          + (f"\n⚠️ ข้อความเกิน {REPLAY_MAX_PER_GROUP} ต่อกลุ่ม อ่านเฉพาะล่าสุด: {', '.join(truncated)}"
                                             if truncated else ""))
        except Exception:
            pass
    # ตั้งจุดเริ่มใหม่เป็น "ตอนนี้" เสมอ (ไม่ให้รีสตาร์ทรอบหน้าย้อนไปซ้ำ)
    _tg_last_seen = None
    await tg_mark_seen(now, flush=True)


# ---------------------------------------------------------------------------
# สถานะบอทใน K36 — settings.botlink_status (หน้า บอท Discord อ่านแบบเรียลไทม์ ไม่ต้องเปิด Railway)
#   {online, build, started, updated, events:[{t, msg}]}  · updated ขยับทุก BOT_STATUS_EVERY วิ (เกิน 3 นาที = ออฟไลน์)
# ---------------------------------------------------------------------------
BOT_STATUS_KEY = "botlink_status"
BOT_STATUS_EVERY = 60
BOT_BUILD = (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or os.environ.get("SOURCE_COMMIT") or "")[:7]
_bot_started_at = get_thai_time()
_bot_events: list[dict] = []


async def bot_status_write(online: bool = True) -> None:
    if not supabase:
        return
    payload = {
        "online": online, "build": BOT_BUILD,
        "started": _bot_started_at.isoformat(), "updated": get_thai_time().isoformat(),
        "events": _bot_events[-20:],
    }
    try:
        # timeout กันเขียนค้าง (ถ้า HTTP แฮงค์ heartbeat จะหยุดทั้งที่บอทยังทำงาน → K36 โชว์ "ไม่ตอบสนอง" ผิดๆ)
        await asyncio.wait_for(sb(lambda: supabase.from_("settings").upsert(
            {"key": BOT_STATUS_KEY, "value": json.dumps(payload, ensure_ascii=False)}, on_conflict="key").execute()), timeout=20)
    except asyncio.TimeoutError:
        logger.warning("[STATUS] บันทึกสถานะลง K36 ค้างเกิน 20 วิ → ข้ามรอบนี้")
    except Exception as e:
        logger.warning(f"[STATUS] บันทึกสถานะลง K36 ไม่ได้: {e}")


async def bot_status_event(msg: str) -> None:
    """จดเหตุการณ์ (ข้อความเดียวกับที่ส่งห้องสถานะ Discord) แล้วอัปเดตทันที"""
    _bot_events.append({"t": get_thai_time().isoformat(), "msg": str(msg)[:400]})
    del _bot_events[:-20]
    await bot_status_write(True)


async def wait_for_other_instance(max_wait: int = 240) -> None:
    """ถ้ามี instance อื่นยังรายงานว่าออนไลน์ (heartbeat ไม่เกิน 100 วิ และ started ไม่ใช่ของเรา) → รอจนมันปิด"""
    if not supabase:
        return
    waited = 0
    told = False
    while waited < max_wait:
        try:
            res = await sb(lambda: supabase.from_("settings").select("value").eq("key", BOT_STATUS_KEY).execute())
            raw = ((res.data or [{}])[0] or {}).get("value")
            st = json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw or {})
        except Exception:
            return
        if not st or st.get("online") is False or st.get("started") == _bot_started_at.isoformat():
            return
        try:
            age = (get_thai_time() - datetime.fromisoformat(str(st.get("updated"))).astimezone(TH_TZ)).total_seconds()
        except (TypeError, ValueError):
            return
        if age > 100:
            return
        if not told:
            told = True
            logger.info(f"[STATUS] มี instance เก่า (build {st.get('build')}) ยังออนไลน์ → รอให้ปิด Telegram ก่อน")
            _bot_events.append({"t": get_thai_time().isoformat(), "msg": f"⏳ รอ instance เก่า (build {st.get('build') or '?'}) ปิดก่อน ค่อยต่อ Telegram"})
        await asyncio.sleep(5)
        waited += 5
    logger.warning("[STATUS] รอ instance เก่านานเกินกำหนด → ต่อ Telegram เลย")


_shutting_down = False


async def graceful_shutdown(sig_name: str = "SIGTERM") -> None:
    """Railway สั่งปิด (deploy ใหม่) → ตัด Telegram ทันที + บอก K36 ว่าออฟไลน์ ให้ตัวใหม่ต่อได้โดยไม่ชน"""
    global _shutting_down
    if _shutting_down:
        return
    _shutting_down = True
    logger.info(f"[STATUS] ได้รับ {sig_name} → ปิดบอทอย่างเรียบร้อย")
    try:
        if TG_CLIENT is not None:
            await asyncio.wait_for(TG_CLIENT.disconnect(), timeout=8)
    except Exception:
        pass
    try:
        _bot_events.append({"t": get_thai_time().isoformat(), "msg": f"🛑 ปิดบอท ({sig_name}) — กำลัง deploy ตัวใหม่"})
        await asyncio.wait_for(bot_status_write(False), timeout=8)
    except Exception:
        pass
    try:
        await asyncio.wait_for(discord_bot.close(), timeout=8)
    except Exception:
        pass
    for t in asyncio.all_tasks():
        if t is not asyncio.current_task():
            t.cancel()


async def bot_status_heartbeat() -> None:
    while True:
        await asyncio.sleep(BOT_STATUS_EVERY)
        try:
            await bot_status_write(True)
        except Exception as e:
            logger.warning(f"[STATUS] heartbeat error: {e}")


# ---------------------------------------------------------------------------
# Main orchestrator
# ---------------------------------------------------------------------------
async def on_activity(parsed: dict):
    emp = EMPLOYEES.get(parsed["telegram_id"])
    if not emp:
        logger.warning(f"Unknown Telegram ID: {parsed['telegram_id']}")
        return

    async with person_lock(emp["name"]):
        await _handle_activity(emp, parsed)


async def _handle_activity(emp: dict, parsed: dict) -> None:
    tid = parsed["telegram_id"]

    # Track activity state
    break_info = None
    if parsed["is_return"]:
        RETURNED_AT[str(emp["discord_id"])] = time_module.time()   # ให้เวลาเปิดแชร์จอหลังกลับ
        _currently_out.pop(tid, None)
        break_info = OUT_INFO.pop(tid, None)
        # ปิด break session ใน Supabase ด้วยเวลาจาก Telegram
        await supabase_close_break(emp["name"], parsed.get("timestamp"))
    else:
        _currently_out[tid] = parsed.get("chat_id", "")
        OUT_INFO[tid] = {
            "name": emp["name"], "discord_id": emp["discord_id"], "activity": parsed["activity"],
            "start": parse_telegram_timestamp(parsed.get("timestamp")) or get_thai_time(),
            "alerts": 0, "last_alert": None, "prewarned": False,
            "chat_id": parsed.get("chat_id", ""),   # กลุ่มที่กดมา → ใช้หาเวลาจำกัดจาก "ตั้งค่ากลุ่ม" ใน K36
        }
        # เปิด break session ใน Supabase ด้วยเวลาจาก Telegram
        await supabase_open_break(emp["name"], parsed["activity"], parsed.get("timestamp"),
                                  parsed.get("chat_id", ""))

    await discord_bot.wait_until_ready_event()
    sent, channel = await discord_bot.send_notification(
        emp["discord_id"],
        emp["name"],
        parsed["activity"],
        parsed["is_return"],
        parsed["group_name"],
        parsed.get("timestamp"),
        break_info,
        parsed.get("chat_id", ""),
    )
    status = f"sent to #{channel}" if sent else "not sent (not in voice channel)"
    logger.info(f"{emp['name']} [{parsed['activity']}] → Discord {status}")


def is_telegram_prewarn(text: str) -> bool:
    """ข้อความเตือนจากบอทเช็คอิน: "⚠️ คำเตือน：คุณเหลือเวลาไม่ถึง 1 นาที..." / "还有不到 1 分钟超时" """
    return ("คำเตือน" in text and "เหลือเวลาไม่ถึง" in text) or "还有不到" in text


async def telegram_prewarn(tid: str, text: str = "") -> None:
    """เตือนล่วงหน้าใน Discord ตามจังหวะเดียวกับ Telegram (ถ้ายังไม่ได้เตือน)
    Telegram คือตัวจริง → ถึงบอทจะไม่มีข้อมูลการพักของคนนี้ (เช่น รีสตาร์ทแล้วโหลดไม่ทัน) ก็ยังเตือนให้"""
    if not OVERDUE_ALERT_ENABLED:
        return
    emp = EMPLOYEES.get(tid)
    info = OUT_INFO.get(tid)
    if info is None:
        if not emp:
            logger.warning(f"[OVERDUE] Telegram เตือนรหัส {tid} แต่ไม่รู้จักพนักงานคนนี้ใน K36")
            return
        m = re.search(r"เวลาจำกัดสำหรับ\s*([^\s.]+)", text)
        info = OUT_INFO[tid] = {
            "name": emp["name"], "discord_id": emp["discord_id"], "activity": m.group(1) if m else "พัก",
            "start": None, "alerts": 0, "last_alert": None, "prewarned": False, "chat_id": "",
        }
    if info.get("prewarned") or info.get("alerts", 0):
        return                                          # ตัวนับเวลาของบอทเตือนไปก่อนแล้ว
    info["prewarned"] = True
    limit = info_limit(info)
    used = int((get_thai_time() - info["start"]).total_seconds() // 60) if info.get("start") else None
    logger.info(f"[OVERDUE] Telegram เตือน {info['name']} ใกล้ครบเวลา → เตือนใน Discord")
    await discord_bot.wait_until_ready_event()
    await discord_bot.send_prewarn(info, used if used is not None else (limit or 1) - 1, limit or 1)


async def _handle_failed_return(tid: str, emp: dict, group_name: str, timestamp: str | None = None) -> None:
    """กด "กลับที่นั่ง" แต่บอทเช็คอินฝั่ง Telegram ตอบว่าไม่มีกิจกรรม (บอท Telegram รีเซท)
    timestamp = เวลาที่กดจริง (ตอนเก็บตก) · None = ข้อความสด ใช้เวลาตอนนี้"""
    await supabase_close_break(emp["name"], timestamp)
    # [FIX] เดิมย้ายกลับ/แจ้งเฉพาะคนที่อยู่ใน _currently_out
    #       ถ้าบอทจำไม่ได้ แต่คนนั้นยังนั่งอยู่ห้องกินข้าว → ก็ต้องย้ายกลับด้วย
    await discord_bot.wait_until_ready_event()
    if tid in _currently_out or await discord_bot.is_in_destination(emp["discord_id"]):
        _currently_out.pop(tid, None)
        RETURNED_AT[str(emp["discord_id"])] = time_module.time()
        info = OUT_INFO.pop(tid, None)
        await discord_bot.send_notification(emp["discord_id"], emp["name"], "กลับที่นั่ง", True, group_name,
                                            timestamp, info)
    logger.info(f"[FAILED RETURN] {emp['name']} — closed break session (bot reset case)")


async def start_telegram_with_reconnect(on_activity):
    """Wrap start_telegram with auto-reconnect on disconnect."""
    backoff = 5
    first_run = True
    while True:
        try:
            await start_telegram(on_activity)
            # Telegram disconnected cleanly
            await discord_bot.send_status(f"🟡 **Telegram disconnected** — reconnecting in {backoff}s...")
            logger.warning("Telegram disconnected — reconnecting in %ds...", backoff)
        except AuthKeyDuplicatedError:
            # Session ถูกใช้จาก 2 IP พร้อมกัน (Railway overlap) — รอให้ instance เก่าตายก่อน
            wait = 120
            dup_count = globals().get("_dup_count", 0) + 1
            globals()["_dup_count"] = dup_count
            await discord_bot.send_status(
                f"🔴 **Telegram error** — `AuthKeyDuplicatedError` (session conflict) ครั้งที่ {dup_count}\n"
                + (f"> รอ {wait}s ให้ instance เก่าตายก่อน..." if dup_count < 3 else
                   f"> ❌ ชนซ้ำ {dup_count} ครั้ง — Telegram น่าจะเพิกถอน session แล้ว ต้องล็อกอินใหม่: รัน `python bot/auth.py` แล้วใส่ TELEGRAM_SESSION ใหม่ใน Railway (ยังลองต่อทุก {wait}s)")
            )
            logger.error("AuthKeyDuplicatedError — waiting %ds for old instance to die...", wait)
            await asyncio.sleep(wait)
            backoff = 5  # reset backoff หลังจาก conflict หาย
            await discord_bot.send_status("🔄 **Telegram reconnecting...**")
            continue
        except Exception as e:
            await discord_bot.send_status(f"🔴 **Telegram error** — `{type(e).__name__}` reconnecting in {backoff}s...")
            logger.error("Telegram error: %s — reconnecting in %ds...", e, backoff)
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 300)  # cap at 5 minutes
        if not first_run:
            await discord_bot.send_status("🔄 **Telegram reconnecting...**")
        first_run = False


def _reset_discord_client() -> None:
    """[FIX] ทำให้ client ที่ close ไปแล้วกลับมา start() ใหม่ได้
    เดิมเรียก start() ซ้ำกับ client ที่ปิดแล้ว → จบทันทีโดยไม่ต่อจริง บอทตายถาวรแต่ log วนบอกว่ากำลัง reconnect
    clear() อย่างเดียวไม่พอ ต้องทิ้ง connector ที่ปิดแล้ว และคืนค่า loop ให้ login() ตั้งค่าใหม่ด้วย"""
    from discord.utils import MISSING
    discord_bot.clear()
    connector = getattr(discord_bot.http, "connector", MISSING)
    if connector is not MISSING and getattr(connector, "closed", False):
        discord_bot.http.connector = MISSING
    if discord_bot.loop is MISSING:
        discord_bot.loop = discord.client._loop


async def start_discord_with_reconnect(token: str):
    """Wrap discord bot start with auto-reconnect on disconnect."""
    backoff = 5
    while True:
        try:
            if discord_bot.is_closed():
                _reset_discord_client()
            await discord_bot.start(token)
            logger.warning("Discord disconnected — reconnecting in %ds...", backoff)
        except Exception as e:
            logger.error("Discord error: %s — reconnecting in %ds...", e, backoff)
            try:
                await discord_bot.close()       # ปิด session เดิมให้สะอาดก่อนต่อใหม่ (กัน connection รั่ว)
            except Exception:
                pass
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 300)


async def main():
    discord_token = os.environ.get("DISCORD_BOT_TOKEN", "")
    if not discord_token:
        logger.warning("Missing DISCORD_BOT_TOKEN. Discord bot disabled.")
        # [FIX] ปลดล็อกให้ Telegram ทำงานต่อได้ (บันทึกพักลง Supabase) — เดิมค้างรอ Discord ตลอดไป
        discord_bot._ready_event.set()
        discord_task = asyncio.create_task(asyncio.sleep(0))
    else:
        discord_task = asyncio.create_task(start_discord_with_reconnect(discord_token))

    telegram_task = asyncio.create_task(start_telegram_with_reconnect(on_activity))

    tasks = [discord_task, telegram_task]
    try:
        import signal
        loop = asyncio.get_running_loop()
        for _sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(_sig, lambda n=_sig.name: asyncio.ensure_future(graceful_shutdown(n)))
    except Exception as e:
        logger.warning(f"[STATUS] ตั้ง signal handler ไม่ได้: {e}")
    if discord_token and chat_count is not None:
        tasks.append(asyncio.create_task(chat_count.run()))
    if discord_token and adjust_refs is not None:
        tasks.append(asyncio.create_task(adjust_refs.run()))
    else:
        logger.warning("[CHATCOUNT] นับแชทปิดอยู่ (ต้องมีทั้ง DISCORD_BOT_TOKEN และ SUPABASE_URL/KEY)")

    await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
