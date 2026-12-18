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
GROUPS_TABLE = "adjust_groups"
PREFIX_KEY = "adjust_prefixes"
BUCKET = "adjust-images"
DEFAULT_PREFIXES = ["BD", "MKD"]

MIN_BODY_LEN = 8                  # หลังตัวขึ้นต้นต้องมีตัวอักษร/ตัวเลขติดกันอย่างน้อยเท่านี้ (BD เฉยๆ / BD 123 ไม่นับ)
CONFIG_EVERY = 30                 # วินาที — โหลดกลุ่ม/ตัวขึ้นต้นใหม่
ASSIGN_EVERY = 10                 # วินาที — ดูงานที่เพิ่งกดมอบหมาย
WAIT_RETRY = 60                   # วินาที — ยังไม่มีคนว่าง ลองหาใหม่ทุกเท่านี้
REMIND_BEFORE_MIN = 10            # เตือนก่อนเลิกกะกี่นาที
IMAGE_KEEP_DAYS = 7
CLEAN_EVERY = 3600                # วินาที
BACKFILL_HOURS = 3                # เปิดบอทใหม่ → ไล่เก็บข้อความย้อนหลังกี่ชั่วโมง
RECHECK_HOURS = 24                # เปิดบอทใหม่ → ตรวจว่าข้อความที่เก็บไว้ถูกแก้/ลบระหว่างบอทปิดไหม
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

        self.groups: dict[str, dict] = {}            # chat_id (normalize) → {web, name, raw}
        self.prefixes: list[str] = list(DEFAULT_PREFIXES)
        self.ref_re = build_ref_re(self.prefixes)
        self.config_loaded = False
        self._rr_last: dict[str, float] = {}         # discord_id → เวลาที่ได้งานล่าสุด (วนกันไป)
        self._wait_tried: dict[int, float] = {}      # ref id → เวลาที่ลองหาคนล่าสุด
        self._reminded: set[tuple[str, str]] = set() # (กะ, วันที่) ที่เตือนก่อนเลิกกะแล้ว
        self._remind_pending: dict[tuple[str, str], set[str]] = {}   # (กะ, วันที่) → เว็บที่ยังเตือนไม่ได้ (ไม่มีคนว่าง)
        self._lock = asyncio.Lock()
        self._msg_locks: dict[tuple[str, int], asyncio.Lock] = {}
        self._backfilled_for = None

    # ---------------- ตัวช่วย ----------------
    async def _db(self, fn):
        return await asyncio.to_thread(fn)

    def is_group(self, chat_id: str) -> bool:
        return bool(chat_id) and chat_id in self.groups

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
            g = await self._db(lambda: self.db.from_(GROUPS_TABLE).select("web, chat_id, name, active").execute())
            p = await self._db(lambda: self.db.from_("settings").select("value").eq("key", PREFIX_KEY).execute())
        except Exception as e:
            if not self.config_loaded:
                logger.warning(f"[ADJUST] โหลดตั้งค่าไม่ได้ (ยังไม่ได้สร้างตาราง?): {e}")
            return
        groups: dict[str, dict] = {}
        for r in g.data or []:
            if r.get("active") is False:
                continue
            cid = self.norm(r.get("chat_id"))
            web = str(r.get("web") or "").strip()
            if cid and web:
                groups[cid] = {"web": web, "name": r.get("name") or "", "raw": str(r.get("chat_id") or "").strip()}
        raw = ((p.data or [{}])[0] or {}).get("value") if p.data else None
        prefixes = parse_prefixes(raw) if raw is not None else list(DEFAULT_PREFIXES)
        if groups != self.groups or prefixes != self.prefixes or not self.config_loaded:
            logger.info(f"[ADJUST] ฟัง {len(groups)} กลุ่ม · ตัวขึ้นต้น {', '.join(prefixes) or '-'}")
        self.groups, self.prefixes = groups, prefixes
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
        g = self.groups.get(chat_id)
        if not g or msg is None:
            return 0
        text = self._msg_text(msg)
        found = extract_refs(text, self.ref_re)
        if not found:
            return 0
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
            path, url = await self._upload_image(msg, chat_id)
            dt = getattr(msg, "date", None)
            base = {
                "web": g["web"], "chat_id": chat_id, "message_id": int(msg.id),
                "group_name": g.get("name") or None, "sender_name": sender_name or None,
                "sender_tg_id": sender_id or None, "text": text[:4000],
                "order_no": extract_order_no(text, refs),
                "msg_link": tg_link(peer_id(str(raw_chat_id), chat_id), msg.id),
                "msg_time": dt.isoformat() if dt else None,
                "image_path": path, "image_url": url,
            }
            rows = [{**base, "ref": r, "prefix": p} for r, p in todo]
            try:
                await self._db(lambda: self.db.from_(REFS_TABLE).upsert(
                    rows, on_conflict="ref", ignore_duplicates=True).execute())
            except Exception as e:
                logger.error(f"[ADJUST] บันทึกเลขไม่สำเร็จ {refs}: {e}")
                return 0
            logger.info(f"[ADJUST] {g['web']} · {', '.join(r for r, _ in todo)}"
                        f"{' (มีรูป)' if url else ''} จาก {sender_name or sender_id or '?'}")
            return len(rows)

    async def _rows_of_message(self, chat_id: str, msg_id: int) -> list[dict]:
        res = await self._db(lambda: self.db.from_(REFS_TABLE).select("*")
                             .eq("chat_id", chat_id).eq("message_id", int(msg_id)).order("id").execute())
        return list(res.data or [])

    async def on_edited_message(self, msg, raw_chat_id) -> None:
        chat_id = self.norm(raw_chat_id)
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
        if not await self._patch(row["id"], patch):
            return
        old = row["ref"]
        logger.info(f"[ADJUST] ✏️ {row.get('web')} {old} → {new_ref or '(ไม่มีเลขแล้ว)'} (สถานะเดิม {row.get('status')})")
        if row.get("status") == "assigned":
            await self._notify_edit_after_assign(row, new_ref)

    async def on_deleted(self, raw_chat_id, msg_ids: list[int]) -> None:
        ids = [int(i) for i in (msg_ids or []) if i]
        if not ids:
            return
        chat_id = self.norm(raw_chat_id) if raw_chat_id is not None else ""
        if chat_id and chat_id not in self.groups:
            return
        try:
            q = self.db.from_(REFS_TABLE).select("id, ref, chat_id, msg_link").in_("message_id", ids).eq("deleted", False)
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
        if client is None or not self.groups:
            return
        if self._backfilled_for is client:
            return
        self._backfilled_for = client
        since = datetime.now(timezone.utc) - timedelta(hours=BACKFILL_HOURS)
        added = 0
        for chat_id, g in list(self.groups.items()):
            ent = peer_id(g.get("raw"), chat_id)
            try:
                async for m in client.iter_messages(ent, limit=500):
                    if m.date and m.date < since:
                        break
                    added += await self.on_new_message(m, ent)
            except Exception as e:
                logger.warning(f"[ADJUST] เก็บตกกลุ่ม {g.get('name') or chat_id} ไม่ได้: {e}")
        # ข้อความเก่าที่ถูกแก้/ลบตอนบอทปิด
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
        except Exception as e:
            logger.warning(f"[ADJUST] ตรวจข้อความที่ถูกแก้/ลบย้อนหลังไม่ได้: {e}")
        if added or edited or deleted:
            logger.info(f"[ADJUST] เก็บตก: เลขใหม่ {added} · ถูกแก้ {edited} · ถูกลบ {deleted}")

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

    def duty_people(self, web: str) -> list[str]:
        """discord_id ของคนที่ดูแลเว็บนี้ในกะปัจจุบัน (จากตารางหน้าที่)"""
        w = (web or "").strip().lower()
        return [did for did, webs in (self.get_today_web() or {}).items()
                if any(str(x).strip().lower() == w for x in (webs or []))]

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
    def _assign_text(self, row: dict, member) -> str:
        lines = [f"📌 {member.mention} มีงาน **ปรับยอดเข้าบริษัท** · เว็บ **{row.get('web') or '-'}**",
                 f"เลข: `{row['ref']}`"]
        if row.get("order_no"):
            lines.append(f"ออเดอร์: `{row['order_no']}`")
        if row.get("msg_link"):
            lines.append(f"🔗 ข้อความต้นทาง: <{row['msg_link']}>")
        return "\n".join(lines)

    async def process_assignments(self) -> None:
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
            await self._assign_one(row)

    async def _assign_one(self, row: dict) -> None:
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
            chosen = pick_person(self.candidates(web), self._rr_last)
            note = (f"ยังไม่มีคนว่างที่ดูแลเว็บ {web} (ต้องอยู่ห้องทำงาน · ไม่ได้พัก · แชร์จออยู่)"
                    if self.duty_people(web) else f"ไม่มีใครถูกจัดหน้าที่เว็บ {web} ในกะนี้")
        if chosen is None:
            if row["status"] != "waiting" or row.get("assign_note") != note:
                await self._patch(row["id"], {"status": "waiting", "assign_note": note})
                logger.info(f"[ADJUST] ⏳ {row['ref']}: {note}")
            return
        member, ch = chosen["member"], chosen["channel"]
        embed = None
        if row.get("image_url") and not row.get("image_expired"):
            embed = discord.Embed().set_image(url=row["image_url"])
        try:
            sent = await ch.send(self._assign_text(row, member), embed=embed,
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
        did = str(row.get("assigned_to") or "")
        try:
            ch = self.bot.get_channel(int(row.get("assigned_channel_id") or 0))
        except (TypeError, ValueError):
            ch = None
        if ch is None:
            return
        mention = f"<@{did}>" if did else ""
        change = f"~~{row['ref']}~~ → **{new_ref}** ใช้เลขใหม่นี้แทน" if new_ref else \
            f"~~{row['ref']}~~ → ข้อความต้นทางไม่มีเลขนี้แล้ว ตรวจสอบก่อนส่งต่อ"
        text = f"⚠️ {mention} เลขถูกแก้ไข (เว็บ {row.get('web') or '-'}): {change}"
        am = discord.AllowedMentions(users=[discord.Object(int(did))] if did.isdigit() else [], roles=False, everyone=False)
        try:
            ref_msg = None
            if row.get("assigned_message_id"):
                try:
                    ref_msg = await ch.fetch_message(int(row["assigned_message_id"]))
                except Exception:
                    ref_msg = None
            if ref_msg is not None:
                await ref_msg.reply(text, allowed_mentions=am, mention_author=False)
            else:
                await ch.send(text, allowed_mentions=am)
        except Exception as e:
            logger.warning(f"[ADJUST] แจ้งเลขถูกแก้ ({row['ref']}) ไม่สำเร็จ: {e}")

    # ---------------- เตือนก่อนเลิกกะ ----------------
    async def remind_tick(self, now: datetime) -> None:
        for s in list(nickname.REG.shifts):
            end = shift_end_near(s, now, REMIND_BEFORE_MIN)
            if end is None:
                continue
            key = (s["id"], end.strftime("%Y-%m-%d %H:%M"))
            if key in self._reminded and not self._remind_pending.get(key):
                continue
            first = key not in self._reminded
            self._reminded.add(key)
            if len(self._reminded) > 200:
                self._reminded = {key}
            try:
                res = await self._db(lambda: self.db.from_(REFS_TABLE).select("ref, web, msg_time")
                                     .eq("status", "pending").eq("deleted", False).order("msg_time").execute())
            except Exception as e:
                logger.warning(f"[ADJUST] อ่านเลขที่รอตรวจไม่ได้: {e}")
                continue
            by_web: dict[str, list[str]] = {}
            for r in res.data or []:
                by_web.setdefault(r.get("web") or "", []).append(r["ref"])
            todo = set(by_web) if first else (self._remind_pending.get(key, set()) & set(by_web))
            left: set[str] = set()
            for web in sorted(todo):
                refs = by_web[web]
                who = pick_person(self.candidates(web, prefer_shift=s["id"]), self._rr_last)
                if who is None:
                    left.add(web)
                    continue
                shown = "\n".join(f"`{x}`" for x in refs[:10]) + (f"\n… และอีก {len(refs) - 10} รายการ" if len(refs) > 10 else "")
                text = (f"⏰ {who['member'].mention} อีกไม่ถึง {REMIND_BEFORE_MIN} นาทีจะเลิก{s['id']} — "
                        f"เว็บ **{web}** ยังมีเลขปรับยอด **รอตรวจ {len(refs)} รายการ**\n{shown}\n"
                        f"ตรวจที่ K36 → ยอด & ตรวจสอบ → ปรับยอดเข้าบริษัท")
                try:
                    await who["channel"].send(text, allowed_mentions=discord.AllowedMentions(
                        users=[who["member"]], roles=False, everyone=False))
                    logger.info(f"[ADJUST] ⏰ เตือน {who['name']} เว็บ {web} รอตรวจ {len(refs)}")
                except Exception as e:
                    logger.warning(f"[ADJUST] เตือนก่อนเลิกกะ ({web}) ไม่สำเร็จ: {e}")
                    left.add(web)
            self._remind_pending[key] = left               # ไม่มีคนว่าง → ลองใหม่รอบถัดไปจนกว่าจะเลิกกะ
            if left and first:
                logger.info(f"[ADJUST] ⏰ ยังเตือนไม่ได้ (ไม่มีคนว่าง): {', '.join(sorted(left))}")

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
        last_cfg = last_clean = last_remind = 0.0
        loop = asyncio.get_running_loop()
        while True:
            try:
                t = loop.time()
                if t - last_cfg >= CONFIG_EVERY:
                    last_cfg = t
                    await self.load_config()
                if self.config_loaded and self.get_tg_client() is not None and self._backfilled_for is not self.get_tg_client():
                    await self.backfill()
                if self.config_loaded:
                    async with self._lock:
                        await self.process_assignments()
                    if t - last_remind >= 30:
                        last_remind = t
                        await self.remind_tick(datetime.now(TH_TZ))
                    if t - last_clean >= CLEAN_EVERY:
                        last_clean = t
                        await self.clean_images()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"[ADJUST] loop error: {e}")
            await asyncio.sleep(ASSIGN_EVERY)
