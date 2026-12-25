"""💰 ปรับยอดเข้าบริษัท — ดักเลขอ้างอิง (BD… / MKD… / ตัวขึ้นต้นที่ตั้งเอง) จากกลุ่ม Telegram ของแต่ละเว็บ

ตั้งค่าที่ K36 → ยอด & ตรวจสอบ → ปรับยอดเข้าบริษัท
  • ตัวขึ้นต้นของเลข  → settings.adjust_prefixes  (JSON ["BD","MKD"])
  • กลุ่มของแต่ละเว็บ → ตาราง adjust_groups        (เว็บละหลายกลุ่ม)

การทำงาน
  1) ข้อความใหม่ในกลุ่มที่ตั้งไว้ มีเลขที่ขึ้นต้นตามที่ตั้ง → บันทึก adjust_refs (+ รูปที่มากับข้อความ ถ้ามี)
  2) ข้อความถูกแก้ → อัปเดตเลข (แก้หลัง "ตรวจสอบแล้ว" → กลับเป็นรอตรวจ · แก้หลังมอบหมาย → แจ้งคนเดิมใน Discord)
     ข้อความถูกลบ → ติดป้าย "ข้อความถูกลบ" (เลข/รูปยังเก็บไว้)
  3) K36 กด "มอบหมายงาน" (status = assign) → บอทหาคนว่างที่ดูแลเว็บนั้นในกะนี้
     (อยู่ห้องเสียงห้องทำงาน · ไม่ได้พัก · แชร์จออยู่) → ส่งเข้าห้องที่คนนั้นอยู่ + แท็ก
     ยังไม่มีคนว่าง → status = waiting (⏳ รอคนว่าง) แล้วลองใหม่ทุก 1 นาที
  4) 10 นาทีก่อนเลิกกะ → เลขที่ยังรอตรวจ เตือนคนรับผิดชอบเว็บนั้นในห้องที่เขาอยู่
  5) รูปอายุเกิน 7 วัน → ลบจาก storage อัตโนมัติ (ข้อความ/เลขเก็บถาวร)
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable

import discord

import nick as nickname

logger = logging.getLogger("adjust")

REFS_TABLE = "adjust_refs"
DEST_TABLE = "adjust_dest_seen"
GROUPS_TABLE = "adjust_groups"
PREFIX_KEY = "adjust_prefixes"
# สั่งย้อนเก็บครั้งเดียว: ใส่ settings.adjust_catchup_from = เวลา ISO (เช่น 2026-12-18T08:00:00+07:00)
# → บอทลบคำสั่งทิ้งก่อน แล้วย้อนเก็บทุกกลุ่มตั้งแต่เวลานั้น 1 รอบ (ปกติบอทไม่ย้อนเกิน 3 ชม.)
CATCHUP_KEY = "adjust_catchup_from"
CATCHUP_MAX_MSGS = 5000           # กันอ่านย้อนเยอะเกินในกลุ่มที่แชทเยอะมาก
BUCKET = "adjust-images"
DEFAULT_PREFIXES = ["BD", "MKD"]

MIN_BODY_LEN = 8                  # หลังตัวขึ้นต้นต้องมีตัวอักษร/ตัวเลขติดกันอย่างน้อยเท่านี้ (BD เฉยๆ / BD 123 ไม่นับ)
CONFIG_EVERY = 30                 # วินาที — โหลดกลุ่ม/ตัวขึ้นต้นใหม่
ASSIGN_EVERY = 10                 # วินาที — ดูงานที่เพิ่งกดมอบหมาย
WAIT_RETRY = 60                   # วินาที — ยังไม่มีคนว่าง ลองหาใหม่ทุกเท่านี้
REMIND_BEFORE_MIN = 10            # ก่อนเลิกกะกี่นาที → มอบหมายงานที่ค้างอัตโนมัติ (ให้คนกะที่กำลังจะเลิกก่อน)
DEPTS_KEY = "adjust_depts"        # แผนกที่รับงานปรับยอด (JSON list) · ว่าง/ไม่มี = ทุกแผนก
SHIFT_END_BY = "บอท (ก่อนเลิกกะ)"
IMAGE_KEEP_DAYS = 7
CLEAN_EVERY = 3600                # วินาที
BACKFILL_HOURS = 3                # เปิดบอทใหม่ → ไล่เก็บข้อความย้อนหลังกี่ชั่วโมง
RECHECK_HOURS = 24                # เปิดบอทใหม่ → ตรวจว่าข้อความที่เก็บไว้ถูกแก้/ลบระหว่างบอทปิดไหม
RECHECK_KEY = "adjust_recheck_min"   # ไล่เช็คข้อความถูกแก้/ลบทุกกี่นาที (Telegram ไม่ส่งแจ้งลบ/แก้ของกลุ่มใหญ่มาให้เสมอ) · 0 = ปิด
RECHECK_DEFAULT_MIN = 10
SHIFTS_KEY = "adjust_shifts"         # กะที่เปิดใช้งานระบบปรับยอด (JSON list ชื่อกะ) · ว่าง/ไม่มี = ทุกกะ
MISSED_KEY = "adjust_missed_days"    # ตามเก็บ Forward ที่พลาด ย้อนหลังกี่วัน · 0 = ปิด
MISSED_DEFAULT_DAYS = 3
MISSED_MAX_PER_ROUND = 30            # ค้นได้สูงสุดกี่เลขต่อรอบ (กันยิง Telegram ถี่)
MISSED_RETRY_MIN = 10                # ไม่ค้นเลขเดิมซ้ำภายในกี่นาที
MISSED_STATUSES = ("pending", "assign", "waiting", "assigned")   # ที่ยังไม่จบ (ไม่แตะ checked ที่หัวหน้าปิดเอง)
MAX_IMAGE_BYTES = 10 * 1024 * 1024
TH_TZ = timezone(timedelta(hours=7))

ACTIVE_STATUSES = ("assign", "waiting")

# เลขออเดอร์ที่มักอยู่ในข้อความเดียวกัน (ไว้ค้นหา/ดูประกอบ)
_ORDER_RE = re.compile(r"(?:商户订单号|订单号|Order\s*ID|คำสั่งซื้อ)[^：:\n]{0,40}[：:]\s*([A-Za-z0-9]{6,})", re.I)


# ---------------------------------------------------------------- ฟังก์ชันล้วน (ทดสอบได้) ----
def parse_prefixes(raw) -> list[str]:
    """settings.adjust_prefixes → ["MKD","BD"] (ยาวก่อน · ตัดว่าง/ซ้ำ · เว้นวรรคในตัวขึ้นต้นใช้ไม่ได้)"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else None
        except ValueError:
            raw = None
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for p in raw:
        p = str(p or "").strip()
        if p and not re.search(r"\s", p) and p not in out:
            out.append(p)
    return sorted(out, key=len, reverse=True)


def build_ref_re(prefixes: list[str]) -> re.Pattern | None:
    if not prefixes:
        return None
    alt = "|".join(re.escape(p) for p in sorted(prefixes, key=len, reverse=True))
    # ตัวขึ้นต้นต้องเป็นต้นคำ (หน้าไม่ใช่อักษร/ตัวเลข) และเลขต้องจบคำ — ไม่ตัดกลางคำ
    return re.compile(rf"(?<![A-Za-z0-9])({alt})([A-Za-z0-9]{{{MIN_BODY_LEN},}})(?![A-Za-z0-9])")


def extract_refs(text: str, ref_re: re.Pattern | None) -> list[tuple[str, str]]:
    """[(เลขเต็ม, ตัวขึ้นต้น)] ตามลำดับที่เจอ ไม่ซ้ำ"""
    if not text or ref_re is None:
        return []
    out: list[tuple[str, str]] = []
    for m in ref_re.finditer(text):
        ref = m.group(1) + m.group(2)
        if all(ref != r for r, _ in out):
            out.append((ref, m.group(1)))
    return out


def extract_order_no(text: str, refs: list[str] | None = None) -> str | None:
    for m in _ORDER_RE.finditer(text or ""):
        v = m.group(1)
        if v not in (refs or []):
            return v
    return None


def tg_link(raw_chat_id, message_id) -> str | None:
    """ลิงก์เด้งไปข้อความ — ทำได้เฉพาะ supergroup (chat id ขึ้นต้น -100)"""
    s = str(raw_chat_id or "").strip()
    if s.startswith("-100") and len(s) > 4 and s[4:].isdigit() and message_id:
        return f"https://t.me/c/{s[4:]}/{int(message_id)}"
    return None


def plan_edit(rows: list[dict], new_refs: list[str]) -> tuple[list[tuple[dict, str]], list[dict], list[str]]:
    """ข้อความถูกแก้ → จับคู่แถวเดิมกับเลขใหม่
    คืน (แถวที่เลขเปลี่ยน [(row, เลขใหม่)], แถวที่เลขหายไปจากข้อความ, เลขใหม่ที่ต้องเพิ่มแถว)"""
    keep = {r["ref"] for r in rows if r["ref"] in new_refs}
    stale = [r for r in rows if r["ref"] not in new_refs]
    fresh = [x for x in new_refs if x not in keep]
    changed = list(zip(stale, fresh))
    gone = stale[len(changed):]
    added = fresh[len(changed):]
    return changed, gone, added


def edit_patch(row: dict, new_ref: str | None, now_iso: str) -> dict:
    """patch ของแถวที่ข้อความถูกแก้ · new_ref = None แปลว่าเลขหายไปจากข้อความ (ไม่มีเลขแล้ว)
    กติกา: แก้ตอนรอตรวจ → แค่อัปเดตเลข · แก้หลัง "ตรวจสอบแล้ว" → กลับเป็นรอตรวจ
           แก้หลังมอบหมาย → คงสถานะ (บอทแจ้งคนเดิมใน Discord) · แก้กลับเป็นเลขเดิม → ลบป้ายแก้ไข"""
    st = row.get("status") or "pending"
    orig = row.get("edited_from") or row["ref"]
    patch: dict = {"edited_at": now_iso}
    if new_ref and new_ref == orig:
        patch.update(ref=new_ref, edited=False, edited_from=None, edited_after=None)
    else:
        patch.update(edited=True, edited_from=orig,
                     edited_after=st if st in ("checked", "assigned") else row.get("edited_after"))
        if new_ref:
            patch["ref"] = new_ref
    if st == "checked":
        patch.update(status="pending", checked_by=None, checked_at=None)
    return patch


def shift_end_near(shift: dict, now: datetime, before_min: int = 10) -> datetime | None:
    """ถ้าตอนนี้อยู่ในช่วง before_min นาทีสุดท้ายก่อนเลิกกะนี้ → คืนเวลาเลิกกะ ไม่งั้น None"""
    c = shift.get("close")
    if c is None:
        return None
    c %= 1440
    base = now.replace(hour=c // 60, minute=c % 60, second=0, microsecond=0)
    for end in (base, base + timedelta(days=1)):
        if end - timedelta(minutes=before_min) <= now < end:
            return end
    return None


def parse_depts(v) -> set[str]:
    """settings.adjust_depts (JSON list ของรหัสแผนก) → set ตัวเล็ก · ว่าง/อ่านไม่ออก = ทุกแผนก"""
    try:
        lst = json.loads(v) if isinstance(v, str) else v
    except (TypeError, ValueError):
        return set()
    if not isinstance(lst, list):
        return set()
    return {str(x).strip().lower() for x in lst if str(x).strip()}


def parse_shifts(v) -> set[str]:
    """settings.adjust_shifts (JSON list ชื่อกะ) → set · ว่าง/อ่านไม่ออก = ทุกกะ"""
    try:
        lst = json.loads(v) if isinstance(v, str) else v
    except (TypeError, ValueError):
        return set()
    if not isinstance(lst, list):
        return set()
    return {str(x).strip() for x in lst if str(x).strip()}


def parse_missed_days(v) -> int:
    """settings.adjust_missed_days → วัน (ไม่ใส่/อ่านไม่ออก = ค่าเริ่มต้น · 0 = ปิด · สูงสุด 30)"""
    try:
        n = int(float(str(v).strip().strip('"')))
    except (TypeError, ValueError):
        return MISSED_DEFAULT_DAYS
    return 0 if n <= 0 else min(n, 30)


def parse_recheck_min(v) -> int:
    """settings.adjust_recheck_min → นาที (ไม่ใส่/อ่านไม่ออก = ค่าเริ่มต้น · 0 = ปิด · ต่ำสุด 2 นาที สูงสุด 1 วัน)"""
    try:
        n = int(float(str(v).strip().strip('"')))
    except (TypeError, ValueError):
        return RECHECK_DEFAULT_MIN
    return 0 if n <= 0 else max(2, min(n, 1440))


def wrong_patch(seen: dict) -> dict:
    """ข้อมูลส่งผิดกลุ่ม: ไปกลุ่มไหน (ของเว็บไหน) · ใครส่ง · เมื่อไหร่ · ลิงก์"""
    return {"wrong_web": seen.get("web"), "wrong_by": seen.get("sender_name"), "wrong_link": seen.get("msg_link"),
            "wrong_at": seen.get("seen_at") or datetime.now(timezone.utc).isoformat(),
            "wrong_chat_id": seen.get("chat_id"), "wrong_message_id": seen.get("message_id"), "wrong_deleted_at": None}


def same_web(a, b) -> bool:
    """กลุ่มปลายทางเป็นของเว็บเดียวกับเลขไหม (ไม่รู้เว็บของเลข = ถือว่าใช่ ไม่ตัดสินแทน)"""
    if not a or not b:
        return True
    return str(a).strip().lower() == str(b).strip().lower()


def peer_id(raw: str, core: str) -> int | str:
    """chat id ที่ใช้เรียก Telegram — กรอกมาแบบ -100… / -… ใช้ตามนั้น · กรอกเลขล้วน = supergroup (-100 + เลข)"""
    s = str(raw or "").strip()
    if s.startswith("-") and s[1:].isdigit():
        return int(s)
    return int(f"-100{core}") if core.isdigit() else s


def pick_person(candidates: list[dict], rr_last: dict[str, float]) -> dict | None:
    """คนว่างหลายคน → วนกันไป (คนที่ได้งานล่าสุดนานที่สุดก่อน)"""
    if not candidates:
        return None
    return sorted(candidates, key=lambda c: (rr_last.get(c["did"], 0.0), c.get("name") or ""))[0]


# ---------------------------------------------------------------- ตัวระบบ ----
class AdjustRefs:
    def __init__(
        self,
        bot: discord.Client,
        supabase,
        get_tg_client: Callable[[], object | None],
        norm_chat_id: Callable[[object], str],
        get_today_web: Callable[[], dict],
        get_employees: Callable[[], dict],
        is_on_break: Callable[[str], bool],
        is_destination: Callable[[object], bool],
        staff_name: Callable[[object], str | None],
        status_event: Callable[[str], object] | None = None,
    ):
        self.bot = bot
        self.db = supabase
        self.get_tg_client = get_tg_client
        self.norm = norm_chat_id
        self.get_today_web = get_today_web
        self.get_employees = get_employees
        self.is_on_break = is_on_break
        self.is_destination = is_destination
        self.staff_name = staff_name
        self.status_event = status_event

        self.groups: dict[str, dict] = {}            # กลุ่มต้นทาง: chat_id (normalize) → {web, name, raw}
        self.dests: dict[str, dict] = {}             # กลุ่มปลายทาง (Forward ไปทำรายการ): chat_id → {web, name, raw}
        self.prefixes: list[str] = list(DEFAULT_PREFIXES)
        self.ref_re = build_ref_re(self.prefixes)
        self.config_loaded = False
        self._rr_last: dict[str, float] = {}         # discord_id → เวลาที่ได้งานล่าสุด (วนกันไป)
        self._wait_tried: dict[int, float] = {}      # ref id → เวลาที่ลองหาคนล่าสุด
        self.depts: set[str] = set()          # แผนกที่รับงาน (ว่าง = ทุกแผนก)
        self._lock = asyncio.Lock()
        self._msg_locks: dict[tuple[str, int], asyncio.Lock] = {}
        self._backfilled_for = None
        self._catchup_task = None
        self._recheck_task = None
        self.recheck_min = RECHECK_DEFAULT_MIN
        self.shifts: set[str] = set()         # กะที่เปิดใช้งาน (ว่าง = ทุกกะ)
        self.missed_days = MISSED_DEFAULT_DAYS
        self._missed_tried: dict[str, float] = {}    # ref → เวลาที่ค้นในกลุ่มปลายทางล่าสุด

    # ---------------- ตัวช่วย ----------------
    async def _db(self, fn):
        return await asyncio.to_thread(fn)

    def is_group(self, chat_id: str) -> bool:
        return bool(chat_id) and (chat_id in self.groups or chat_id in self.dests)

    def _msg_lock(self, chat_id: str, msg_id: int) -> asyncio.Lock:
        k = (chat_id, int(msg_id))
        lk = self._msg_locks.get(k)
        if lk is None:
            if len(self._msg_locks) > 2000:
                self._msg_locks.clear()
            lk = self._msg_locks[k] = asyncio.Lock()
        return lk

    async def _status(self, msg: str) -> None:
        if self.status_event is None:
            return
        try:
            r = self.status_event(msg)
            if asyncio.iscoroutine(r):
                await r
        except Exception:
            pass

    # ---------------- ตั้งค่า ----------------
    async def load_config(self) -> None:
        if not self.db:
            return
        try:
            g = await self._db(lambda: self.db.from_(GROUPS_TABLE).select("web, chat_id, name, active, kind").execute())
            p = await self._db(lambda: self.db.from_("settings").select("key, value").in_("key", [PREFIX_KEY, RECHECK_KEY, DEPTS_KEY, SHIFTS_KEY, MISSED_KEY]).execute())
        except Exception as e:
            if not self.config_loaded:
                logger.warning(f"[ADJUST] โหลดตั้งค่าไม่ได้ (ยังไม่ได้สร้างตาราง?): {e}")
            return
        groups: dict[str, dict] = {}
        dests: dict[str, dict] = {}
        for r in g.data or []:
            if r.get("active") is False:
                continue
            cid = self.norm(r.get("chat_id"))
            web = str(r.get("web") or "").strip()
            if cid and web:
                info = {"web": web, "name": r.get("name") or "", "raw": str(r.get("chat_id") or "").strip()}
                (dests if r.get("kind") == "dest" else groups)[cid] = info
        conf = {r.get("key"): r.get("value") for r in p.data or []}
        raw = conf.get(PREFIX_KEY)
        prefixes = parse_prefixes(raw) if raw is not None else list(DEFAULT_PREFIXES)
        self.recheck_min = parse_recheck_min(conf.get(RECHECK_KEY))
        depts = parse_depts(conf.get(DEPTS_KEY))
        if depts != self.depts:
            logger.info(f"[ADJUST] แผนกที่รับงานปรับยอด: {', '.join(sorted(depts)) or 'ทุกแผนก'}")
        self.depts = depts
        shifts = parse_shifts(conf.get(SHIFTS_KEY))
        if shifts != self.shifts:
            logger.info(f"[ADJUST] กะที่เปิดใช้งาน: {', '.join(sorted(shifts)) or 'ทุกกะ'}")
        self.shifts = shifts
        self.missed_days = parse_missed_days(conf.get(MISSED_KEY))
        if groups != self.groups or dests != self.dests or prefixes != self.prefixes or not self.config_loaded:
            logger.info(f"[ADJUST] ฟังกลุ่มต้นทาง {len(groups)} · ปลายทาง {len(dests)} · ตัวขึ้นต้น {', '.join(prefixes) or '-'}")
        self.groups, self.dests, self.prefixes = groups, dests, prefixes
        self.ref_re = build_ref_re(prefixes)
        self.config_loaded = True

    # ---------------- ข้อความ Telegram ----------------
    @staticmethod
    def _msg_text(msg) -> str:
        return getattr(msg, "message", None) or getattr(msg, "raw_text", None) or ""

    @staticmethod
    def _has_image(msg) -> bool:
        if getattr(msg, "photo", None):
            return True
        doc = getattr(msg, "document", None)
        return bool(doc and str(getattr(doc, "mime_type", "") or "").startswith("image/"))

    async def _sender(self, msg) -> tuple[str, str]:
        try:
            s = await msg.get_sender()
        except Exception:
            s = None
        if s is None:
            return "", str(getattr(msg, "sender_id", "") or "")
        name = " ".join(x for x in (getattr(s, "first_name", None), getattr(s, "last_name", None)) if x) \
            or getattr(s, "title", None) or getattr(s, "username", None) or ""
        return name, str(getattr(s, "id", "") or "")

    async def _upload_image(self, msg, chat_id: str) -> tuple[str | None, str | None]:
        client = self.get_tg_client()
        if client is None or not self._has_image(msg):
            return None, None
        try:
            data = await client.download_media(msg, file=bytes)
            if not data or len(data) > MAX_IMAGE_BYTES:
                return None, None
            mime = "image/jpeg"
            doc = getattr(msg, "document", None)
            if doc is not None and getattr(doc, "mime_type", None):
                mime = doc.mime_type
            ext = {"image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(mime, "jpg")
            day = (getattr(msg, "date", None) or datetime.now(timezone.utc)).astimezone(TH_TZ).strftime("%Y-%m-%d")
            path = f"{day}/{chat_id}_{msg.id}_{uuid.uuid4().hex[:12]}.{ext}"
            await self._db(lambda: self.db.storage.from_(BUCKET).upload(
                path, data, {"content-type": mime, "upsert": "true"}))
            url = self.db.storage.from_(BUCKET).get_public_url(path)
            return path, url
        except Exception as e:
            logger.warning(f"[ADJUST] เก็บรูปไม่สำเร็จ ({chat_id}/{getattr(msg, 'id', '?')}): {e}")
            return None, None

    async def on_new_message(self, msg, raw_chat_id) -> int:
        """ข้อความใหม่ (สด หรือเก็บตกย้อนหลัง) → คืนจำนวนเลขที่บันทึกใหม่"""
        chat_id = self.norm(raw_chat_id)
        if chat_id in self.dests:
            await self.on_dest_message(msg, raw_chat_id)
            return 0
        g = self.groups.get(chat_id)
        if not g or msg is None:
            return 0
        text = self._msg_text(msg)
        found = extract_refs(text, self.ref_re)
        if not found:
            return 0
        n = await self._save_source(msg, raw_chat_id, chat_id, g, text, found)
        if n:
            await self._apply_dest_seen([r for r, _ in found])    # เคย Forward ไปปลายทางก่อนแล้ว → ดำเนินการแล้วเลย
        return n

    async def _save_source(self, msg, raw_chat_id, chat_id: str, g: dict, text: str, found) -> int:
        async with self._msg_lock(chat_id, msg.id):
            refs = [r for r, _ in found]
            try:
                ex = await self._db(lambda: self.db.from_(REFS_TABLE).select("ref").in_("ref", refs).execute())
                have = {r["ref"] for r in (ex.data or [])}
            except Exception as e:
                logger.warning(f"[ADJUST] เช็คเลขซ้ำไม่ได้: {e}")
                have = set()
            todo = [(r, p) for r, p in found if r not in have]
            if not todo:
                return 0
            sender_name, sender_id = await self._sender(msg)
            dt = getattr(msg, "date", None)
            base = {
                "web": g["web"], "chat_id": chat_id, "message_id": int(msg.id),
                "group_name": g.get("name") or None, "sender_name": sender_name or None,
                "sender_tg_id": sender_id or None, "text": text[:4000],
                "order_no": extract_order_no(text, refs),
                "msg_link": tg_link(peer_id(str(raw_chat_id), chat_id), msg.id),
                "msg_time": dt.isoformat() if dt else None,
            }
            rows = [{**base, "ref": r, "prefix": p} for r, p in todo]
            try:                                       # บันทึกเลขก่อน (ขึ้นใน K36 ทันที) แล้วค่อยใส่รูปตามหลัง
                await self._db(lambda: self.db.from_(REFS_TABLE).upsert(
                    rows, on_conflict="ref", ignore_duplicates=True).execute())
            except Exception as e:
                logger.error(f"[ADJUST] บันทึกเลขไม่สำเร็จ {refs}: {e}")
                return 0
            path, url = await self._upload_image(msg, chat_id)
            if path:
                new_refs = [r for r, _ in todo]
                try:
                    await self._db(lambda: self.db.from_(REFS_TABLE).update({"image_path": path, "image_url": url})
                                   .in_("ref", new_refs).execute())
                except Exception as e:
                    logger.warning(f"[ADJUST] ใส่รูปให้ {new_refs} ไม่สำเร็จ: {e}")
            logger.info(f"[ADJUST] {g['web']} · {', '.join(r for r, _ in todo)}"
                        f"{' (มีรูป)' if url else ''} จาก {sender_name or sender_id or '?'}")
            return len(rows)

    async def _rows_of_message(self, chat_id: str, msg_id: int) -> list[dict]:
        res = await self._db(lambda: self.db.from_(REFS_TABLE).select("*")
                             .eq("chat_id", chat_id).eq("message_id", int(msg_id)).order("id").execute())
        return list(res.data or [])

    async def on_edited_message(self, msg, raw_chat_id) -> None:
        chat_id = self.norm(raw_chat_id)
        if chat_id in self.dests and msg is not None:
            await self.on_dest_message(msg, raw_chat_id)     # แก้ข้อความในกลุ่มปลายทางแล้วมีเลข = นับว่าส่งแล้ว
            return
        if chat_id not in self.groups or msg is None:
            return
        async with self._msg_lock(chat_id, msg.id):
            try:
                rows = [r for r in await self._rows_of_message(chat_id, msg.id) if not r.get("deleted")]
            except Exception as e:
                logger.warning(f"[ADJUST] อ่านเลขของข้อความที่ถูกแก้ไม่ได้: {e}")
                return
            text = self._msg_text(msg)
            new_refs = [r for r, _ in extract_refs(text, self.ref_re)]
            changed, gone, added = plan_edit(rows, new_refs)
            now_iso = datetime.now(timezone.utc).isoformat()
            touched = {c[0]["id"] for c in changed} | {r["id"] for r in gone}
            for row in rows:                           # เลขเดิมยังอยู่ แต่ข้อความรอบๆ ถูกแก้ → เก็บข้อความใหม่
                if row["id"] not in touched and row.get("text") != text[:4000]:
                    await self._patch(row["id"], {"text": text[:4000]})
            for row, new_ref in changed:
                await self._apply_edit(row, new_ref, text, now_iso)
            for row in gone:
                await self._apply_edit(row, None, text, now_iso)
        if added:                                      # เลขที่เพิ่งเพิ่มเข้ามาตอนแก้ (หรือเดิมไม่มีเลขเลย) = รายการใหม่
            await self.on_new_message(msg, raw_chat_id)

    async def _apply_edit(self, row: dict, new_ref: str | None, text: str, now_iso: str) -> None:
        patch = edit_patch(row, new_ref, now_iso)
        patch["text"] = text[:4000]
        if new_ref:
            try:
                dup = await self._db(lambda: self.db.from_(REFS_TABLE).select("id").eq("ref", new_ref).execute())
                if any(d["id"] != row["id"] for d in (dup.data or [])):
                    patch.pop("ref", None)             # เลขใหม่ซ้ำกับรายการอื่นที่มีอยู่แล้ว → ไม่ย้ายเลข แค่ติดป้ายแก้ไข
                    patch["assign_note"] = f"ข้อความถูกแก้เป็น {new_ref} ซึ่งมีในรายการอื่นแล้ว"
            except Exception:
                pass
        final_ref = patch.get("ref", row["ref"])
        reopened = row.get("status") == "done" and final_ref != row["ref"]
        if reopened:
            # แก้เลขหลังดำเนินการแล้ว: เลขใหม่ยังไม่เคย Forward ไปกลุ่มที่ถูก → ยังไม่ดำเนินการ
            # (done_* เดิมเก็บไว้ให้ K36 บอกว่าเลขเดิม Forward ไปแล้ว · ถ้าเลขใหม่เคย Forward แล้ว ด้านล่างจะกลับเป็น done เอง)
            # เคยมอบหมายให้ใคร → งานกลับไปที่คนเดิม (แจ้งด้านล่าง) · ไม่เคย → รอตรวจ
            patch.update(status="assigned" if row.get("assigned_to") else "pending", edited_after="done", assign_note=None)
        if not await self._patch(row["id"], patch):
            return
        old = row["ref"]
        logger.info(f"[ADJUST] ✏️ {row.get('web')} {old} → {new_ref or '(ไม่มีเลขแล้ว)'} (สถานะเดิม {row.get('status')})")
        if row.get("status") == "assigned":
            await self._notify_edit_after_assign(row, new_ref)
        if final_ref != row["ref"]:                    # เลขใหม่เคยถูก Forward ไว้แล้ว → ดำเนินการแล้ว / ส่งผิดกลุ่ม
            await self._apply_dest_seen([final_ref])
        if reopened and row.get("assigned_to"):
            await self._notify_reopened(row["id"], row["ref"])

    async def _notify_reopened(self, rid: int, old_ref: str) -> None:
        """เลขถูกแก้หลังทำรายการแล้ว และเลขใหม่ยังไม่ได้ Forward → แท็กคนรับงานเดิม (ข้อความนี้เป็นข้อความงานใหม่ของเลขนี้)
        ส่งหาคนเดิมไม่ได้ → ให้บอทมอบหมายอัตโนมัติให้คนว่างแทน"""
        try:
            res = await self._db(lambda: self.db.from_(REFS_TABLE).select("*").eq("id", rid).execute())
        except Exception:
            return
        row = (res.data or [None])[0]
        if not row or row.get("status") == "done":
            return                                     # เลขใหม่เคย Forward แล้ว → จบ ไม่ต้องแจ้ง
        did = str(row.get("assigned_to") or "")
        text = self._assign_text(row, f"<@{did}>", orig_ref=old_ref,
                                 extra=f"⚠️ **เลขถูกแก้หลังทำรายการแล้ว** — `{old_ref}` ทำไปแล้ว แต่ข้อความต้นทางเปลี่ยนเป็น `{row['ref']}` ต้องตรวจและ Forward เลขใหม่")
        ch, sent = await self._send_to_assignee(row, text, reply=False)
        if sent is not None:
            await self._patch(rid, {"assigned_channel_id": str(ch.id), "assigned_message_id": str(sent.id),
                                    "assigned_at": datetime.now(timezone.utc).isoformat()})
            logger.info(f"[ADJUST] ✏️ แจ้ง {row.get('assigned_name') or did}: {old_ref} → {row['ref']} หลังทำรายการแล้ว")
        else:
            await self._patch(rid, {"status": "assign", "assign_to": None, "assign_by": "บอท (เลขถูกแก้หลังทำรายการ)",
                                    "assign_at": datetime.now(timezone.utc).isoformat()})

    async def on_deleted(self, raw_chat_id, msg_ids: list[int]) -> None:
        ids = [int(i) for i in (msg_ids or []) if i]
        if not ids:
            return
        chat_id = self.norm(raw_chat_id) if raw_chat_id is not None else ""
        if chat_id in self.dests or not chat_id:
            await self.on_dest_deleted(chat_id, ids)
        if chat_id and chat_id not in self.groups:
            return
        try:
            q = self.db.from_(REFS_TABLE).select("*").in_("message_id", ids).eq("deleted", False)
            if chat_id:
                q = q.eq("chat_id", chat_id)
            res = await self._db(lambda: q.execute())
        except Exception as e:
            logger.warning(f"[ADJUST] เช็คข้อความที่ถูกลบไม่ได้: {e}")
            return
        rows = res.data or []
        if not chat_id:
            # กลุ่มธรรมดา (ไม่ใช่ supergroup) Telegram ไม่บอกว่าลบจากกลุ่มไหน — เลขข้อความในบัญชีเดียวกันไม่ซ้ำกัน
            rows = [r for r in rows if r.get("chat_id") in self.groups and not r.get("msg_link")]
        now_iso = datetime.now(timezone.utc).isoformat()
        for r in rows:
            if await self._patch(r["id"], {"deleted": True, "deleted_at": now_iso}):
                logger.info(f"[ADJUST] 🗑️ ข้อความของ {r['ref']} ถูกลบ")
                if r.get("status") == "assigned" and r.get("assigned_to"):
                    # มอบหมายแล้วแต่ข้อความต้นทางถูกลบ → แจ้งคนรับงาน (ตอบใต้ข้อความมอบหมายงาน)
                    did = str(r["assigned_to"])
                    ch, msg = await self._send_to_assignee(
                        r, f"⚠️ <@{did}> ข้อความต้นทางของเลข `{r['ref']}` (เว็บ {r.get('web') or '-'}) ถูกลบ — ตรวจกับคนส่งก่อนทำ")
                    await self._track_notice(r, ch, msg)

    # ---------------- กลุ่มปลายทาง (✅ ดำเนินการแล้ว) ----------------
    async def on_dest_message(self, msg, raw_chat_id) -> int:
        """ข้อความในกลุ่มปลายทาง (ปกติ Forward มา) ที่มีเลข → บันทึกว่าเห็น + เลขนั้นเป็น ✅ ดำเนินการแล้ว"""
        chat_id = self.norm(raw_chat_id)
        g = self.dests.get(chat_id)
        if not g or msg is None:
            return 0
        found = extract_refs(self._msg_text(msg), self.ref_re)
        if not found:
            return 0
        sender_name, _ = await self._sender(msg)
        dt = getattr(msg, "date", None)
        seen = {"web": g["web"], "chat_id": chat_id, "message_id": int(msg.id), "sender_name": sender_name or None,
                "msg_link": tg_link(peer_id(str(raw_chat_id), chat_id), msg.id),
                "seen_at": dt.isoformat() if dt else datetime.now(timezone.utc).isoformat()}
        rows = [{**seen, "ref": r} for r, _ in found]

        async def record():
            try:
                await self._db(lambda: self.db.from_(DEST_TABLE).upsert(
                    rows, on_conflict="chat_id,message_id,ref", ignore_duplicates=True).execute())
            except Exception as e:
                logger.warning(f"[ADJUST] บันทึกเลขในกลุ่มปลายทางไม่สำเร็จ: {e}")
        # บันทึกว่าเห็น + เปลี่ยนสถานะ ทำพร้อมกัน (ไม่ต้องรอกัน → ✅ ขึ้นเร็วขึ้น)
        res = await asyncio.gather(record(), *[self._mark_done(r, {**seen, "ref": r}) for r, _ in found])
        return sum(res[1:])

    async def _apply_dest_seen(self, refs: list[str]) -> None:
        try:
            res = await self._db(lambda: self.db.from_(DEST_TABLE).select("*").in_("ref", refs)
                                 .eq("deleted", False).order("id").execute())
        except Exception as e:
            logger.warning(f"[ADJUST] เช็คกลุ่มปลายทางไม่ได้: {e}")
            return
        by_ref: dict[str, list[dict]] = {}
        for d in res.data or []:
            by_ref.setdefault(d["ref"], []).append(d)
        webs = await self._ref_webs(list(by_ref))
        for ref, ds in by_ref.items():
            ok = [d for d in ds if same_web(d.get("web"), webs.get(ref))]
            bad = [d for d in ds if not same_web(d.get("web"), webs.get(ref))]
            if bad:                                    # จดประวัติส่งผิดกลุ่ม (ล่าสุด) ก่อน
                await self._mark_done(ref, bad[-1])
            if ok:                                     # มีส่งถูกกลุ่ม → ดำเนินการแล้ว
                await self._mark_done(ref, ok[0])

    async def _ref_webs(self, refs: list[str]) -> dict[str, str]:
        try:
            res = await self._db(lambda: self.db.from_(REFS_TABLE).select("ref, web").in_("ref", refs).execute())
            return {r["ref"]: r.get("web") for r in res.data or []}
        except Exception:
            return {}

    async def _mark_done(self, ref: str, seen: dict) -> int:
        try:
            res = await self._db(lambda: self.db.from_(REFS_TABLE).select("*").eq("ref", ref).execute())
        except Exception as e:
            logger.warning(f"[ADJUST] อ่านเลข {ref} ไม่ได้: {e}")
            return 0
        rows = res.data or []
        if not rows or rows[0].get("status") == "done":
            return 0                                   # ยังไม่เคยเห็นในกลุ่มต้นทาง (จะจับคู่ตอนเห็น) / ดำเนินการแล้ว
        row = rows[0]
        if not same_web(seen.get("web"), row.get("web")):
            await self._mark_wrong(row, seen)          # Forward ไปกลุ่มของเว็บอื่น → ยังไม่นับว่าดำเนินการ
            return 0
        patch = {"status": "done", "done_at": seen.get("seen_at") or datetime.now(timezone.utc).isoformat(),
                 "done_by": seen.get("sender_name"), "done_link": seen.get("msg_link"),
                 "done_chat_id": seen.get("chat_id"), "done_message_id": seen.get("message_id"),
                 "done_web": seen.get("web"), "assign_note": None}   # ประวัติส่งผิดกลุ่ม (wrong_*) เก็บไว้ ไม่ลบ
        if not await self._patch(row["id"], patch):
            return 0
        self._wait_tried.pop(row["id"], None)
        logger.info(f"[ADJUST] ✅ {ref} ดำเนินการแล้ว (Forward โดย {seen.get('sender_name') or '?'})")
        if row.get("assigned_message_id") or row.get("notice_message_ids"):
            await self._cleanup_discord(row)           # ดำเนินการแล้ว → ลบข้อความงานนี้ใน Discord
        return 1

    async def _mark_wrong(self, row: dict, seen: dict) -> None:
        """จดว่าเลขนี้ถูก Forward ไปกลุ่มปลายทางของเว็บอื่น (สถานะเดิมไม่เปลี่ยน — ยังต้องส่งให้ถูกกลุ่ม)"""
        if (str(row.get("wrong_chat_id") or "") == str(seen.get("chat_id") or "")
                and int(row.get("wrong_message_id") or 0) == int(seen.get("message_id") or 0)):
            return
        patch = wrong_patch(seen)
        if await self._patch(row["id"], patch):
            logger.info(f"[ADJUST] ⚠️ {row['ref']} ส่งผิดกลุ่ม: เลขของ {row.get('web')} แต่ Forward ไปกลุ่มของ {seen.get('web')} — ยังไม่นับว่าดำเนินการ")

    async def on_dest_deleted(self, chat_id: str, ids: list[int]) -> None:
        """ข้อความในกลุ่มปลายทางถูกลบ → ถ้าเป็นข้อความที่ทำให้เลข "ดำเนินการแล้ว" และไม่มีข้อความอื่นของเลขนั้นเหลือ → กลับเป็นรอตรวจ"""
        try:
            q = self.db.from_(DEST_TABLE).select("*").in_("message_id", ids).eq("deleted", False)
            if chat_id:
                q = q.eq("chat_id", chat_id)
            res = await self._db(lambda: q.execute())
        except Exception as e:
            logger.warning(f"[ADJUST] เช็คข้อความที่ถูกลบในกลุ่มปลายทางไม่ได้: {e}")
            return
        seen = [d for d in (res.data or []) if chat_id or (d.get("chat_id") in self.dests and not d.get("msg_link"))]
        if not seen:
            return
        try:
            await self._db(lambda: self.db.from_(DEST_TABLE).update({"deleted": True})
                           .in_("id", [d["id"] for d in seen]).execute())
        except Exception as e:
            logger.warning(f"[ADJUST] บันทึกข้อความปลายทางที่ถูกลบไม่สำเร็จ: {e}")
            return
        for ref in sorted({d["ref"] for d in seen}):
            try:
                r = await self._db(lambda: self.db.from_(REFS_TABLE).select("*").eq("ref", ref).execute())
                rest = await self._db(lambda: self.db.from_(DEST_TABLE).select("*").eq("ref", ref)
                                      .eq("deleted", False).order("id").execute())
            except Exception:
                continue
            row = (r.data or [None])[0]
            if not row:
                continue
            left = rest.data or []
            if row.get("wrong_chat_id") and not row.get("wrong_deleted_at") and any(
                    str(d["chat_id"]) == str(row["wrong_chat_id"]) and int(d["message_id"]) == int(row.get("wrong_message_id") or 0) for d in seen):
                bad = [d for d in left if not same_web(d.get("web"), row.get("web"))]
                if bad:                                # ยังมีอีกข้อความที่ส่งผิดกลุ่ม → ชี้ไปอันนั้น
                    await self._patch(row["id"], wrong_patch(bad[0]))
                else:                                  # ข้อความที่ส่งผิดถูกลบ → เก็บประวัติไว้ + จดเวลาที่ลบ
                    await self._patch(row["id"], {"wrong_deleted_at": datetime.now(timezone.utc).isoformat()})
                    logger.info(f"[ADJUST] 🗑️ {ref}: ข้อความที่ส่งผิดไปกลุ่มของ {row.get('wrong_web')} ถูกลบ")
                continue
            if row.get("status") != "done":
                continue
            gone_here = any(str(d["chat_id"]) == str(row.get("done_chat_id")) and int(d["message_id"]) == int(row.get("done_message_id") or 0) for d in seen)
            if not gone_here:
                continue
            other = next((d for d in left if same_web(d.get("web"), row.get("web"))), None)
            if other:                                  # ยังมีอีกข้อความในกลุ่มปลายทาง → ชี้ไปอันนั้นแทน
                await self._patch(row["id"], {"done_by": other.get("sender_name"), "done_link": other.get("msg_link"),
                                              "done_chat_id": other.get("chat_id"), "done_message_id": other.get("message_id"),
                                              "done_web": other.get("web"), "done_at": other.get("seen_at")})
                continue
            await self._patch(row["id"], {"status": "pending", "done_at": None, "done_by": None, "done_link": None,
                                          "done_chat_id": None, "done_message_id": None, "done_web": None,
                                          "assign_note": "ข้อความที่ Forward ไปกลุ่มปลายทางถูกลบ — อาจยังไม่ได้ทำรายการ ตรวจอีกครั้ง"})
            logger.info(f"[ADJUST] ↩️ {ref}: ข้อความในกลุ่มปลายทางถูกลบ → กลับเป็นรอตรวจ")

    async def _patch(self, rid: int, patch: dict) -> bool:
        try:
            await self._db(lambda: self.db.from_(REFS_TABLE).update(patch).eq("id", rid).execute())
            return True
        except Exception as e:
            logger.error(f"[ADJUST] อัปเดตรายการ {rid} ไม่สำเร็จ: {e}")
            return False

    # ---------------- เปิดบอทใหม่: เก็บตก ----------------
    async def backfill(self) -> None:
        """ข้อความใหม่ระหว่างบอทปิด + ข้อความเก่าที่ถูกแก้/ลบระหว่างบอทปิด"""
        client = self.get_tg_client()
        if client is None or not (self.groups or self.dests):
            return
        if self._backfilled_for is client:
            return
        self._backfilled_for = client
        since = datetime.now(timezone.utc) - timedelta(hours=BACKFILL_HOURS)
        added = 0
        # กลุ่มต้นทางก่อน แล้วค่อยกลุ่มปลายทาง (เลขที่เพิ่งเห็นจะได้จับคู่กับที่ Forward ไปแล้วทันที)
        for chat_id, g in [*self.groups.items(), *self.dests.items()]:
            ent = peer_id(g.get("raw"), chat_id)
            try:
                async for m in client.iter_messages(ent, limit=500):
                    if m.date and m.date < since:
                        break
                    added += await self.on_new_message(m, ent)
            except Exception as e:
                logger.warning(f"[ADJUST] เก็บตกกลุ่ม {g.get('name') or chat_id} ไม่ได้: {e}")
        # ข้อความเก่าที่ถูกแก้/ลบตอนบอทปิด
        edited, deleted = await self.recheck_changes(client)
        try:
            await self.recheck_missed_forwards(client)     # Forward ที่เข้ามาตอนบอทปิด (เก่ากว่าช่วงเก็บตก)
        except Exception as e:
            logger.warning(f"[ADJUST] ตามเก็บ Forward ที่พลาดไม่ได้: {e}")
        if added or edited or deleted:
            logger.info(f"[ADJUST] เก็บตก: เลขใหม่ {added} · ถูกแก้ {edited} · ถูกลบ {deleted}")

    async def _safe_recheck(self) -> None:
        try:
            t0 = asyncio.get_running_loop().time()
            e, d = await self.recheck_changes()
            took = asyncio.get_running_loop().time() - t0
            logger.info(f"[ADJUST] ตรวจข้อความถูกแก้/ลบ: {took:.1f} วิ · ถูกแก้ {e} · ถูกลบ {d}")
            await self.recheck_missed_forwards()           # ตามเก็บ Forward ที่บอทพลาด
        except Exception as e:
            logger.warning(f"[ADJUST] ตรวจข้อความที่ถูกแก้/ลบไม่ได้: {e}")

    async def recheck_changes(self, client=None) -> tuple[int, int]:
        """ไล่เช็คข้อความเลข (ต้นทาง + ปลายทาง) ของ RECHECK_HOURS ล่าสุดว่าถูกแก้/ลบไหม
        Telegram ไม่ค่อยส่งแจ้ง "ข้อความถูกลบ/แก้" ของกลุ่มใหญ่มาให้ → ต้องไล่เช็คเอง (ตอนเปิดบอท + ทุก settings.adjust_recheck_min นาที)"""
        client = client or self.get_tg_client()
        if client is None or not self.db:
            return 0, 0
        edited = deleted = 0
        try:
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=RECHECK_HOURS)).isoformat()
            res = await self._db(lambda: self.db.from_(REFS_TABLE).select("chat_id, message_id, text")
                                 .eq("deleted", False).gte("msg_time", cutoff).execute())
            by_chat: dict[str, dict[int, str]] = {}
            for r in res.data or []:
                by_chat.setdefault(r["chat_id"], {})[int(r["message_id"])] = r.get("text") or ""
            for chat_id, msgs in by_chat.items():
                g = self.groups.get(chat_id)
                if not g:
                    continue
                ent = peer_id(g.get("raw"), chat_id)
                ids = list(msgs)
                try:
                    for i in range(0, len(ids), 100):
                        part = ids[i:i + 100]
                        got = await client.get_messages(ent, ids=part)
                        gone = []
                        for mid, m in zip(part, got):
                            if m is None:
                                gone.append(mid)
                            elif self._msg_text(m)[:4000] != msgs[mid]:
                                await self.on_edited_message(m, ent)
                                edited += 1
                        if gone:
                            await self.on_deleted(ent, gone)
                            deleted += len(gone)
                except Exception as e:                 # กลุ่มนี้เช็คไม่ได้ (บอทไม่อยู่ในกลุ่ม ฯลฯ) → ข้าม ไปกลุ่มอื่นต่อ
                    if type(e).__name__ == "FloodWaitError":
                        raise
                    logger.warning(f"[ADJUST] ตรวจกลุ่ม {g.get('name') or chat_id} ไม่ได้: {e}")
            # ข้อความในกลุ่มปลายทางที่ถูกลบตอนบอทปิด
            res = await self._db(lambda: self.db.from_(DEST_TABLE).select("chat_id, message_id")
                                 .eq("deleted", False).gte("seen_at", cutoff).execute())
            dmap: dict[str, set[int]] = {}
            for r in res.data or []:
                dmap.setdefault(r["chat_id"], set()).add(int(r["message_id"]))
            for chat_id, mids in dmap.items():
                g = self.dests.get(chat_id)
                if not g:
                    continue
                ent = peer_id(g.get("raw"), chat_id)
                ids = sorted(mids)
                try:
                    for i in range(0, len(ids), 100):
                        part = ids[i:i + 100]
                        got = await client.get_messages(ent, ids=part)
                        gone = [mid for mid, m in zip(part, got) if m is None]
                        if gone:
                            await self.on_dest_deleted(chat_id, gone)
                            deleted += len(gone)
                except Exception as e:                 # กลุ่มนี้เช็คไม่ได้ → ข้าม ไปกลุ่มอื่นต่อ
                    if type(e).__name__ == "FloodWaitError":
                        raise
                    logger.warning(f"[ADJUST] ตรวจกลุ่ม {g.get('name') or chat_id} ไม่ได้: {e}")
        except Exception as e:
            if type(e).__name__ == "FloodWaitError":   # Telegram ขอให้ช้าลง → หยุดรอบนี้ทันที รอบหน้าค่อยลองใหม่
                logger.warning(f"[ADJUST] Telegram ขอให้รอ {getattr(e, 'seconds', '?')} วิ → หยุดตรวจรอบนี้")
            else:
                logger.warning(f"[ADJUST] ตรวจข้อความที่ถูกแก้/ลบย้อนหลังไม่ได้: {e}")
        return edited, deleted

    async def recheck_missed_forwards(self, client=None) -> int:
        """เลขที่ยังไม่ดำเนินการ → ค้นหาเลขนั้นในกลุ่มปลายทางของเว็บมันโดยตรง

        บอทจับ Forward จากข้อความสด ถ้ารอบไหนพลาด (รีสตาร์ท · อัปเดตหลุด · Telegram สั่งรอ)
        จะไม่มีอะไรตามเก็บ → งานค้างถาวรทั้งที่ Forward ไปแล้ว ตัวนี้คือตาข่ายรองรับ
        เจอแล้วส่งเข้า on_dest_message เส้นทางเดิม (ตรวจเว็บ · ลงสมุด · ปิดงาน · เก็บกวาด Discord)"""
        client = client or self.get_tg_client()
        if client is None or not self.db or not self.dests or self.missed_days <= 0:
            return 0
        try:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=self.missed_days)).isoformat()
            res = await self._db(lambda: self.db.from_(REFS_TABLE).select("ref, web")
                                 .in_("status", list(MISSED_STATUSES)).eq("deleted", False)
                                 .gte("msg_time", cutoff).order("msg_time", desc=True)
                                 .limit(MISSED_MAX_PER_ROUND * 5).execute())
        except Exception as e:
            logger.warning(f"[ADJUST] อ่านเลขที่ยังไม่ดำเนินการไม่ได้: {e}")
            return 0
        rows = res.data or []
        if not rows:
            return 0
        now = asyncio.get_running_loop().time()
        if len(self._missed_tried) > 500:                  # กันโตไม่หยุด
            self._missed_tried = {k: v for k, v in self._missed_tried.items() if now - v < 86400}
        by_web = {str(g.get("web") or "").strip().lower(): (cid, g) for cid, g in self.dests.items()}
        found = tried = 0
        for r in rows:
            if tried >= MISSED_MAX_PER_ROUND:
                break
            ref = r.get("ref")
            dest = by_web.get(str(r.get("web") or "").strip().lower())
            if not ref or dest is None:
                continue                                   # เว็บนี้ยังไม่ได้ตั้งกลุ่มปลายทาง
            last = self._missed_tried.get(ref)
            if last is not None and now - last < MISSED_RETRY_MIN * 60:
                continue                                   # เพิ่งค้นไป ยังไม่ถึงรอบ
            chat_id, g = dest
            self._missed_tried[ref] = now
            tried += 1
            ent = peer_id(g.get("raw"), chat_id)
            try:
                async for m in client.iter_messages(ent, search=ref, limit=3):
                    if await self.on_dest_message(m, ent):
                        found += 1
                        break
            except Exception as e:
                if type(e).__name__ == "FloodWaitError":    # Telegram ขอให้ช้าลง → หยุดรอบนี้ รอบหน้าค่อยลองใหม่
                    logger.warning(f"[ADJUST] Telegram ขอให้รอ {getattr(e, 'seconds', '?')} วิ → หยุดตามเก็บรอบนี้")
                    break
                logger.warning(f"[ADJUST] ค้นเลข {ref} ในกลุ่ม {g.get('name') or chat_id} ไม่ได้: {e}")
        if found:
            logger.info(f"[ADJUST] ตามเก็บ Forward ที่พลาด: ค้น {tried} เลข · เจอและปิดงาน {found}")
        return found

    # ---------------- ย้อนเก็บครั้งเดียว (สั่งผ่าน settings) ----------------
    async def check_catchup_request(self) -> None:
        if not self.db or not self.config_loaded or self.get_tg_client() is None:
            return
        if self._catchup_task is not None and not self._catchup_task.done():
            return
        try:
            res = await self._db(lambda: self.db.from_("settings").select("value").eq("key", CATCHUP_KEY).execute())
        except Exception:
            return
        if not res.data:
            return
        raw = str((res.data[0] or {}).get("value") or "").strip().strip('"')
        try:                                           # ลบคำสั่งก่อน → ทำแค่ครั้งเดียวแน่นอน (ลบไม่ได้ = ไม่ทำ กันวนซ้ำ)
            await self._db(lambda: self.db.from_("settings").delete().eq("key", CATCHUP_KEY).execute())
        except Exception as e:
            logger.warning(f"[ADJUST] ลบคำสั่งย้อนเก็บไม่ได้ → ข้าม: {e}")
            return
        try:
            since = datetime.fromisoformat(raw)
            if since.tzinfo is None:
                since = since.replace(tzinfo=TH_TZ)
        except ValueError:
            logger.warning(f"[ADJUST] คำสั่งย้อนเก็บ: เวลาไม่ถูกต้อง {raw!r} → ข้าม")
            return
        self._catchup_task = asyncio.create_task(self.catchup(since))

    async def catchup(self, since: datetime) -> int:
        """ย้อนเก็บทุกกลุ่ม (ต้นทางก่อน แล้วปลายทาง) ตั้งแต่ since · เลขที่มีแล้วข้าม · Forward ที่นับแล้วข้าม"""
        client = self.get_tg_client()
        if client is None:
            return 0
        since = since.astimezone(timezone.utc)
        label = since.astimezone(TH_TZ).strftime("%d/%m %H:%M")
        logger.info(f"[ADJUST] ย้อนเก็บครั้งเดียว ตั้งแต่ {label} · ต้นทาง {len(self.groups)} · ปลายทาง {len(self.dests)}")
        added = read = done = 0
        bad = []
        for chat_id, g in [*self.groups.items(), *self.dests.items()]:
            is_dest = chat_id in self.dests
            ent = peer_id(g.get("raw"), chat_id)
            try:
                async for m in client.iter_messages(ent, limit=CATCHUP_MAX_MSGS):
                    if m.date and m.date < since:
                        break
                    read += 1
                    if is_dest:
                        done += await self.on_dest_message(m, ent)
                    else:
                        added += await self.on_new_message(m, ent)
            except Exception as e:
                bad.append(g.get("name") or chat_id)
                logger.warning(f"[ADJUST] ย้อนเก็บกลุ่ม {g.get('name') or chat_id} ไม่ได้ (บอทอยู่ในกลุ่มไหม / Chat ID ถูกไหม): {e}")
        msg = (f"💰 ย้อนเก็บเลขปรับยอดตั้งแต่ {label} เสร็จ — อ่าน {read} ข้อความ · เลขใหม่ {added} · ดำเนินการแล้ว {done}"
               + (f" · อ่านไม่ได้: {', '.join(bad)}" if bad else ""))
        logger.info(f"[ADJUST] {msg}")
        await self._status(msg)
        return added

    # ---------------- หาคนรับงาน ----------------
    def _employee_by_did(self, did: str) -> dict:
        for e in (self.get_employees() or {}).values():
            if str(e.get("discord_id") or "") == did:
                return e
        return {}

    def _member_state(self, did: str):
        """(member, voice channel) ของคนนี้ ถ้าอยู่ห้องเสียง"""
        try:
            uid = int(did)
        except (TypeError, ValueError):
            return None, None
        for gld in getattr(self.bot, "guilds", []) or []:
            m = gld.get_member(uid)
            if m is not None and m.voice and m.voice.channel:
                return m, m.voice.channel
        return None, None

    def duty_people(self, web: str, all_depts: bool = False) -> list[str]:
        """discord_id ของคนที่ดูแลเว็บนี้ในกะปัจจุบัน (จากตารางหน้าที่) · กรองเฉพาะแผนกที่รับงานปรับยอด (ถ้าตั้งไว้)"""
        w = (web or "").strip().lower()
        out = [did for did, webs in (self.get_today_web() or {}).items()
               if any(str(x).strip().lower() == w for x in (webs or []))]
        if self.depts and not all_depts:
            out = [d for d in out if str(self._employee_by_did(d).get("department") or "").strip().lower() in self.depts]
        return out

    def available(self, did: str, need_stream: bool = True) -> tuple[object, object] | None:
        m, ch = self._member_state(did)
        if m is None or ch is None or self.is_destination(ch.id):
            return None                                  # ไม่อยู่ห้องเสียง / อยู่ห้องกินข้าว
        if self.is_on_break(did):
            return None
        if need_stream and not getattr(m.voice, "self_stream", False):
            return None
        return m, ch

    def candidates(self, web: str, prefer_shift: str | None = None) -> list[dict]:
        out = []
        for did in self.duty_people(web):
            st = self.available(did)
            if st:
                emp = self._employee_by_did(did)
                out.append({"did": did, "member": st[0], "channel": st[1],
                            "name": self.staff_name(did) or getattr(st[0], "display_name", did),
                            "shift": emp.get("allowed_shift")})
        if prefer_shift and any(c["shift"] == prefer_shift for c in out):
            out = [c for c in out if c["shift"] == prefer_shift]
        return out

    # ---------------- มอบหมายงาน ----------------
    def _assign_text(self, row: dict, mention: str, orig_ref: str | None = None, gone: bool = False,
                     extra: str | None = None) -> str:
        """ข้อความมอบหมายงาน · orig_ref = เลขเดิมก่อนถูกแก้ (ขีดฆ่า) · gone = ข้อความต้นทางไม่มีเลขนี้แล้ว"""
        lines = [f"📌 {mention} มีงาน **ปรับยอดเข้าบริษัท** · เว็บ **{row.get('web') or '-'}**"]
        if gone:
            lines.append(f"เลข: ~~`{orig_ref or row['ref']}`~~ ⚠️ ข้อความต้นทางไม่มีเลขนี้แล้ว — ตรวจกับคนส่งก่อนทำ")
        elif orig_ref and orig_ref != row["ref"]:
            lines.append(f"เลข: ~~`{orig_ref}`~~ → `{row['ref']}` ✏️ เลขถูกแก้ ใช้เลขใหม่นี้")
        else:
            lines.append(f"เลข: `{row['ref']}`")
        if row.get("order_no"):
            lines.append(f"ออเดอร์: `{row['order_no']}`")
        if row.get("msg_link"):
            lines.append(f"🔗 ข้อความต้นทาง: <{row['msg_link']}>")
        if extra:
            lines.append(extra)
        return "\n".join(lines)

    # ---------------- ข้อความใน Discord ของงานแต่ละเลข ----------------
    @staticmethod
    def _notices(row: dict) -> list[tuple[int, int]]:
        out = []
        for part in str(row.get("notice_message_ids") or "").split(","):
            c, _, m = part.strip().partition(":")
            if c.isdigit() and m.isdigit():
                out.append((int(c), int(m)))
        return out

    async def _fetch(self, cid, mid):
        try:
            ch = self.bot.get_channel(int(cid or 0))
            if ch is None or not mid:
                return ch, None
            return ch, await ch.fetch_message(int(mid))
        except Exception:
            return None, None

    async def _send_to_assignee(self, row: dict, text: str, reply: bool = True):
        """ส่งข้อความหาคนรับงาน: ตอบใต้ข้อความมอบหมายงาน (ถ้ายังอยู่) · ไม่งั้นส่งเข้าห้องที่เขาอยู่ตอนนี้ / ห้องเดิม
        คืน (ห้อง, ข้อความ) หรือ (None, None)"""
        did = str(row.get("assigned_to") or "")
        am = discord.AllowedMentions(users=[discord.Object(int(did))] if did.isdigit() else [], roles=False, everyone=False)
        try:
            if reply and row.get("assigned_message_id"):
                ch, msg = await self._fetch(row.get("assigned_channel_id"), row.get("assigned_message_id"))
                if msg is not None:
                    return ch, await msg.reply(text, allowed_mentions=am, mention_author=False)
            ch = None
            if did:
                _, vc = self._member_state(did)
                if vc is not None and not self.is_destination(vc.id):
                    ch = vc
            if ch is None and row.get("assigned_channel_id"):
                ch = self.bot.get_channel(int(row["assigned_channel_id"]))
            if ch is None:
                return None, None
            return ch, await ch.send(text, allowed_mentions=am)
        except Exception as e:
            logger.warning(f"[ADJUST] ส่งข้อความหาคนรับงาน ({row.get('ref')}) ไม่สำเร็จ: {e}")
            return None, None

    async def _track_notice(self, row: dict, ch, msg) -> None:
        if ch is None or msg is None:
            return
        ids = [f"{c}:{m}" for c, m in self._notices(row)] + [f"{ch.id}:{msg.id}"]
        row["notice_message_ids"] = ",".join(ids[-20:])
        await self._patch(row["id"], {"notice_message_ids": row["notice_message_ids"]})

    async def _cleanup_discord(self, row: dict) -> None:
        """งานจบ (ดำเนินการแล้ว / ตรวจสอบแล้ว / มอบหมายใหม่) → ลบข้อความมอบหมายงาน + ข้อความแจ้งของเลขนี้ใน Discord"""
        targets = self._notices(row)
        if row.get("assigned_message_id") and str(row.get("assigned_channel_id") or "").isdigit():
            targets.append((int(row["assigned_channel_id"]), int(row["assigned_message_id"])))
        if not targets:
            return
        for cid, mid in targets:
            _, msg = await self._fetch(cid, mid)
            if msg is not None:
                try:
                    await msg.delete()
                except Exception as e:
                    logger.debug(f"[ADJUST] ลบข้อความ Discord ({row.get('ref')}) ไม่ได้: {e}")
        row["assigned_message_id"] = row["notice_message_ids"] = None
        await self._patch(row["id"], {"assigned_message_id": None, "notice_message_ids": None})

    async def cleanup_closed(self) -> None:
        """งานที่ปิดจาก K36 (ตรวจสอบแล้ว) หรือเสร็จแล้วแต่ยังมีข้อความค้างใน Discord → ลบให้"""
        rows: dict[int, dict] = {}
        for col in ("assigned_message_id", "notice_message_ids"):
            try:
                res = await self._db(lambda: self.db.from_(REFS_TABLE).select("*").in_("status", ["checked", "done"])
                                     .not_.is_(col, "null").limit(100).execute())
            except Exception as e:
                logger.debug(f"[ADJUST] หาข้อความค้างใน Discord ไม่ได้: {e}")
                return
            for r in res.data or []:
                rows[r["id"]] = r
        for r in rows.values():
            await self._cleanup_discord(r)

    async def process_assignments(self, now_th: datetime | None = None) -> None:
        try:
            res = await self._db(lambda: self.db.from_(REFS_TABLE).select("*")
                                 .in_("status", list(ACTIVE_STATUSES)).eq("deleted", False).order("id").execute())
        except Exception as e:
            logger.warning(f"[ADJUST] อ่านงานที่รอมอบหมายไม่ได้: {e}")
            return
        now = asyncio.get_running_loop().time()
        for row in res.data or []:
            rid = row["id"]
            if row["status"] == "waiting" and now - self._wait_tried.get(rid, -1e9) < WAIT_RETRY:
                continue
            self._wait_tried[rid] = now
            await self._assign_one(row, now_th)

    async def _assign_one(self, row: dict, now_th: datetime | None = None) -> None:
        web = row.get("web") or ""
        chosen = None
        want = str(row.get("assign_to") or "").strip()
        if want:
            st = self.available(want, need_stream=False)     # เลือกคนเอง → แค่ต้องอยู่ห้องทำงานและไม่ได้พัก
            if st:
                chosen = {"did": want, "member": st[0], "channel": st[1],
                          "name": self.staff_name(want) or getattr(st[0], "display_name", want)}
            note = f"{self.staff_name(want) or want} ไม่ได้อยู่ห้องทำงาน หรือกำลังพัก — รอให้กลับมา"
        else:
            chosen = pick_person(self.candidates(web, prefer_shift=self.ending_shift(now_th or datetime.now(TH_TZ))), self._rr_last)
            if not self.duty_people(web, all_depts=True):
                note = f"ไม่มีใครถูกจัดหน้าที่เว็บ {web} ในกะนี้"
            elif not self.duty_people(web):
                note = f"คนที่ดูแลเว็บ {web} ในกะนี้ ไม่ได้อยู่แผนกที่รับงานปรับยอด"
            else:
                note = f"ยังไม่มีคนว่างที่ดูแลเว็บ {web} (ต้องอยู่ห้องทำงาน · ไม่ได้พัก · แชร์จออยู่)"
        if chosen is None:
            if row["status"] != "waiting" or row.get("assign_note") != note:
                await self._patch(row["id"], {"status": "waiting", "assign_note": note})
                logger.info(f"[ADJUST] ⏳ {row['ref']}: {note}")
            return
        member, ch = chosen["member"], chosen["channel"]
        if row.get("assigned_message_id") or row.get("notice_message_ids"):
            await self._cleanup_discord(row)           # มอบหมายใหม่ → ลบข้อความงานเดิมใน Discord
        embed = None
        if row.get("image_url") and not row.get("image_expired"):
            embed = discord.Embed().set_image(url=row["image_url"])
        try:
            orig = row.get("edited_from") if row.get("edited") else None
            sent = await ch.send(self._assign_text(row, member.mention, orig_ref=orig), embed=embed,
                                 allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False))
        except Exception as e:
            note = f"ส่งเข้าห้อง {getattr(ch, 'name', '?')} ไม่สำเร็จ: {str(e)[:120]}"
            await self._patch(row["id"], {"status": "waiting", "assign_note": note})
            logger.warning(f"[ADJUST] {row['ref']}: {note}")
            return
        self._rr_last[chosen["did"]] = asyncio.get_running_loop().time()
        self._wait_tried.pop(row["id"], None)
        await self._patch(row["id"], {
            "status": "assigned", "assigned_to": chosen["did"], "assigned_name": chosen["name"],
            "assigned_channel_id": str(ch.id), "assigned_message_id": str(sent.id),
            "assigned_at": datetime.now(timezone.utc).isoformat(), "assign_note": None})
        logger.info(f"[ADJUST] ✅ {row['ref']} → {chosen['name']} (#{getattr(ch, 'name', ch.id)})")

    async def _notify_edit_after_assign(self, row: dict, new_ref: str | None) -> None:
        """เลขถูกแก้หลังมอบหมาย → แก้ข้อความมอบหมายงานเดิมเป็น ~~เลขเดิม~~ → เลขใหม่ (ไม่ส่งข้อความใหม่)
        ข้อความเดิมหาไม่เจอ → ส่งข้อความมอบหมายงานใหม่ (พร้อมเลขที่ถูกต้อง) แทน"""
        did = str(row.get("assigned_to") or "")
        orig = row.get("edited_from") or row["ref"]
        cur = dict(row, ref=new_ref or row["ref"])
        text = self._assign_text(cur, f"<@{did}>" if did else "", orig_ref=orig, gone=not new_ref)
        _, msg = await self._fetch(row.get("assigned_channel_id"), row.get("assigned_message_id"))
        if msg is not None:
            try:
                await msg.edit(content=text)
                logger.info(f"[ADJUST] ✏️ แก้ข้อความมอบหมายงาน {orig} → {new_ref or '(ไม่มีเลขแล้ว)'}")
                return
            except Exception as e:
                logger.warning(f"[ADJUST] แก้ข้อความมอบหมายงาน ({orig}) ไม่ได้ → ส่งใหม่: {e}")
        ch, sent = await self._send_to_assignee(dict(row, assigned_message_id=None), text, reply=False)
        if sent is not None:
            await self._patch(row["id"], {"assigned_channel_id": str(ch.id), "assigned_message_id": str(sent.id)})

    # ---------------- ก่อนเลิกกะ: มอบหมายงานที่ค้างอัตโนมัติ ----------------
    def shift_on(self, shift: str | None) -> bool:
        """กะนี้เปิดใช้งานระบบปรับยอดไหม (ไม่ได้ตั้งไว้ = ทุกกะ)"""
        return not self.shifts or str(shift or "").strip() in self.shifts

    def ending_shift(self, now: datetime) -> str | None:
        """กะที่จะเลิกภายใน REMIND_BEFORE_MIN นาที (None = ไม่อยู่ในช่วงก่อนเลิกกะ)"""
        for s in list(nickname.REG.shifts):
            if shift_end_near(s, now, REMIND_BEFORE_MIN) is not None:
                return s["id"]
        return None

    async def remind_tick(self, now: datetime) -> int:
        """ช่วง 10 นาทีก่อนเลิกกะ: เลขที่ยัง "รอตรวจ" ทุกเลข (ค้างมาก่อน + เข้ามาใหม่ระหว่างนั้น) → มอบหมายงานอัตโนมัติ
        (ส่งต่อให้ process_assignments เลือกคน — ช่วงนี้เลือกคนของกะที่กำลังจะเลิกก่อน)"""
        shift = self.ending_shift(now)
        if shift is None:
            return 0
        if not self.shift_on(shift):
            return 0        # กะนี้ปิดใช้งานระบบปรับยอด → ไม่มอบหมายอัตโนมัติ (ไปรอรอบของกะถัดไปที่เปิดไว้)
        try:
            res = await self._db(lambda: self.db.from_(REFS_TABLE).select("id, ref, web")
                                 .eq("status", "pending").eq("deleted", False).execute())
        except Exception as e:
            logger.warning(f"[ADJUST] อ่านเลขที่รอตรวจไม่ได้: {e}")
            return 0
        n = 0
        now_iso = datetime.now(timezone.utc).isoformat()
        for r in res.data or []:
            ok = await self._patch(r["id"], {"status": "assign", "assign_to": None, "assign_by": SHIFT_END_BY,
                                             "assign_at": now_iso, "assign_note": None})
            if ok:
                n += 1
                logger.info(f"[ADJUST] ⏰ ก่อนเลิก{shift}: มอบหมาย {r.get('web')} {r['ref']} อัตโนมัติ")
        return n

    # ---------------- ลบรูปเก่า ----------------
    async def clean_images(self) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=IMAGE_KEEP_DAYS)).isoformat()
        try:
            res = await self._db(lambda: self.db.from_(REFS_TABLE).select("id, image_path")
                                 .eq("image_expired", False).lt("msg_time", cutoff)
                                 .not_.is_("image_path", "null").limit(200).execute())
        except Exception as e:
            logger.warning(f"[ADJUST] หารูปเก่าไม่ได้: {e}")
            return
        rows = res.data or []
        if not rows:
            return
        paths = sorted({r["image_path"] for r in rows if r.get("image_path")})
        try:
            await self._db(lambda: self.db.storage.from_(BUCKET).remove(paths))
        except Exception as e:
            logger.warning(f"[ADJUST] ลบรูปเก่าไม่สำเร็จ: {e}")
            return
        ids = [r["id"] for r in rows]
        try:
            await self._db(lambda: self.db.from_(REFS_TABLE).update(
                {"image_expired": True, "image_url": None}).in_("id", ids).execute())
        except Exception as e:
            logger.warning(f"[ADJUST] อัปเดตสถานะรูปเก่าไม่สำเร็จ: {e}")
            return
        logger.info(f"[ADJUST] 🧹 ลบรูปอายุเกิน {IMAGE_KEEP_DAYS} วัน {len(paths)} รูป")

    # ---------------- วนทำงาน ----------------
    async def run(self) -> None:
        if not self.db:
            return
        if hasattr(self.bot, "wait_until_ready_event"):
            await self.bot.wait_until_ready_event()
        else:
            await self.bot.wait_until_ready()
        logger.info("[ADJUST] เริ่มทำงาน")
        last_cfg = last_clean = last_closed = 0.0
        last_recheck = asyncio.get_running_loop().time()   # รอบแรกทำตอนเปิดบอทอยู่แล้ว (backfill)
        loop = asyncio.get_running_loop()
        while True:
            try:
                t = loop.time()
                if t - last_cfg >= CONFIG_EVERY:
                    last_cfg = t
                    await self.load_config()
                    await self.check_catchup_request()    # มีคำสั่งย้อนเก็บครั้งเดียวไหม
                if (self.recheck_min > 0 and t - last_recheck >= self.recheck_min * 60 and self.config_loaded and self._backfilled_for is not None
                        and (self._recheck_task is None or self._recheck_task.done())):
                    last_recheck = t                   # ทำเบื้องหลัง ไม่ให้การส่งงานรอ
                    self._recheck_task = asyncio.create_task(self._safe_recheck())
                if self.config_loaded and self.get_tg_client() is not None and self._backfilled_for is not self.get_tg_client():
                    await self.backfill()
                if self.config_loaded:
                    async with self._lock:
                        await self.process_assignments()
                    now_th = datetime.now(TH_TZ)
                    if await self.remind_tick(now_th):          # ก่อนเลิกกะ → มอบหมายอัตโนมัติ แล้วส่งเลยรอบนี้
                        async with self._lock:
                            await self.process_assignments(now_th)
                    if t - last_closed >= 60:
                        last_closed = t
                        await self.cleanup_closed()     # ปิดงานจาก K36 → ลบข้อความงานใน Discord
                    if t - last_clean >= CLEAN_EVERY:
                        last_clean = t
                        await self.clean_images()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"[ADJUST] loop error: {e}")
            await asyncio.sleep(ASSIGN_EVERY)
