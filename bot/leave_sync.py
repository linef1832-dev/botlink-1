"""
📅 ซิงก์ตารางวันหยุดจาก Google Sheet → K36

ความต้องการ (คุยกับ BAILAY 4 ธ.ค. 2026)
    ชีตเป็นต้นทางจริง · K36 ตามชีตให้เหมือนกัน · ทำเงียบ ๆ ไม่แจ้งเตือนใคร

กติกา
    1. ไฟล์ชีตเปลี่ยนใหม่ทุกเดือน (ไอดีสุ่ม) → แอดมินวางลิงก์ที่หน้าตารางวันหยุดเดือนละครั้ง
       เก็บที่ settings.leave_sheet_YYYY-MM  เดือนไหนไม่มีลิงก์ = ไม่ซิงก์
    2. อ่านทั้งเล่มทีเดียวด้วย /export?format=xlsx (ชีตเปิดให้ "ใครมีลิงก์ก็ดูได้")
    3. อ่านเฉพาะแท็บที่เป็น "ตารางวันหยุด" จริง — ดูจากหัวคอลัมน์ว่ามี ชื่อ + แผนก + ตำแหน่ง
       และมีแถวเลขวันที่ 1-31  (แท็บ "(จำนวนคน)" เป็นตารางจัดกะ คนละโครง → ถูกตัดออกเอง)
    4. ตรวจเดือนจาก "ชื่อแท็บ" (เช่น เดือน12/2026-Jun88) ไม่ใช่จากช่องเลขเดือนในตาราง
       เพราะไฟล์ที่ก๊อปมามักลืมแก้เลขเดือนในแท็บลูก
    5. สนใจแค่ 6 รหัส: X TX KL KP X4 PN
       รหัสอื่น (XX, CL, NV, D, เช้า, ดึก ...) = มองไม่เห็น ไม่อ่าน ไม่แตะทั้งสองฝั่ง
    6. จับคู่ด้วย "ชื่อคน" ไม่ใช้แผนก · ชื่อที่หาไม่เจอใน K36 = ข้ามทั้งคน ไม่ลบอะไรของเขา
    7. ชื่อซ้ำหลายแท็บ → รวมกัน · วันไหนขัดกันจริง → ข้ามเฉพาะวันนั้น
    8. เบรกกันพัง: รอบไหนจะลบเยอะผิดปกติ (ชีตโดนล้าง/โหลดไม่ขึ้น) → ไม่เขียนอะไรเลย
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import urllib.request
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone

logger = logging.getLogger("bot.leavesync")

TH_TZ = timezone(timedelta(hours=7))

SETTING_PREFIX = "leave_sheet_"       # + YYYY-MM
STATUS_PREFIX = "leave_sheet_status_" # + YYYY-MM — ผลรอบล่าสุด ให้หน้าเว็บอ่านไปแสดง
SYNC_EVERY = 300                      # วินาที
MONTHS_AHEAD = 1                      # ซิงก์เดือนนี้ + เดือนหน้า (ถ้ามีลิงก์)
HTTP_TIMEOUT = 60

# รหัสที่ระบบมองเห็น — นอกจากนี้ไม่แตะ
CODES = ("X", "TX", "KL", "KP", "X4", "PN")

# เบรกกันพัง: ลบได้ไม่เกินนี้ต่อรอบ (ต้องเกินทั้งสองเงื่อนไขถึงจะเบรก)
BRAKE_MIN_ROWS = 10                   # ลบไม่ถึงเท่านี้ ไม่ต้องเบรก
BRAKE_RATIO = 0.30                    # ลบเกิน 30% ของรายการเดือนนั้น = ผิดปกติ

_NAME_HDR = ("ชื่อ", "姓名")
_DEPT_HDR = ("แผนก", "部门")
_ROLE_HDR = ("ตำแหน่ง", "职位")
HDR_SCAN_ROWS = 20                    # หาหัวตารางในกี่แถวแรก
MAX_ROWS = 800                        # อ่านไม่เกินกี่แถวต่อแท็บ (กันไฟล์บวม)
MAX_BYTES = 25 * 1024 * 1024          # ไฟล์ใหญ่กว่านี้ไม่แตะ


# ---------------------------------------------------------------- ตัวช่วยเล็ก ๆ
def _txt(v) -> str:
    return "" if v is None else str(v).strip()


def _words(v) -> list[str]:
    """ข้อความในช่องหนึ่ง แยกเป็นคำ ๆ — ช่องหัวตารางของจริงมักมีหลายบรรทัดในช่องเดียว
    เช่น "ชื่อ\n姓名" หรือมีช่องว่าง/อักขระมองไม่เห็นปนมา"""
    t = _txt(v).replace("\u200b", "").replace("\xa0", " ")
    out = []
    for part in re.split(r"[\n\r/|]+", t):
        w = part.strip().replace(" ", "")
        if w:
            out.append(w)
    return out


def _has(row: list, want: tuple) -> bool:
    return any(w in want for c in row for w in _words(c))


def sheet_id_of(url: str) -> str:
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", _txt(url))
    return m.group(1) if m else ""


def xlsx_url(url: str) -> str:
    sid = sheet_id_of(url)
    return f"https://docs.google.com/spreadsheets/d/{sid}/export?format=xlsx" if sid else ""


def month_of_tab(name: str) -> str:
    """ชื่อแท็บ 'เดือน12/2026-Jun88' → '2026-12' · ไม่ใช่รูปแบบนี้คืนค่าว่าง"""
    # Excel ห้าม "/" ในชื่อแท็บ ตอน Google ส่งออกเป็น xlsx มันลบทิ้งเฉย ๆ
    # เดือน12/2026-Jun88 (บนเว็บ) → เดือน122026-Jun88 (ในไฟล์) → ตัวคั่นต้องมีก็ได้ ไม่มีก็ได้
    m = re.search(r"เดือน\s*(\d{1,2})\s*[/／._\-]?\s*(20\d{2})", _txt(name))
    if not m:
        return ""
    mm, yy = int(m.group(1)), int(m.group(2))
    return f"{yy:04d}-{mm:02d}" if 1 <= mm <= 12 else ""


def _is_day_row(row: list) -> int:
    """แถวนี้เป็นแถวเลขวันที่ 1-31 ไหม → คืนคอลัมน์ที่เลข 1 อยู่ (0-based) ไม่ใช่คืน -1

    ต้องไล่หาตำแหน่งที่ 1,2,3,... เรียงติดกันจริง ไม่ใช่ดูว่ามีเลขนั้นอยู่ในแถว
    เพราะหัวตารางบางแท็บมีเลขอื่นปนอยู่ก่อน (เช่น ODOL เขียน 26 ไว้ที่ช่อง "เข้ากะ")
    """
    def num(v):
        """เลขวันในไฟล์จริงมาได้หลายแบบ — จำนวนเต็ม ทศนิยม (1.0) ข้อความ ("1", "1 ")
        หรือเป็นค่าวันที่ทั้งก้อนที่จัดรูปแบบให้โชว์แค่เลขวัน"""
        if isinstance(v, bool) or v is None:
            return None
        if isinstance(v, (datetime, date)):
            return v.day
        if isinstance(v, int):
            return v
        if isinstance(v, float):
            return int(v) if float(v).is_integer() else None
        t = _txt(v).replace(",", "")
        if t.isdigit():
            return int(t)
        try:
            f = float(t)
            return int(f) if f.is_integer() else None
        except ValueError:
            return None

    for i, v in enumerate(row):
        if num(v) != 1:
            continue
        run = 1
        while i + run < len(row) and num(row[i + run]) == run + 1:
            run += 1
        if run >= 28:
            return i
    return -1


# ---------------------------------------------------------------- อ่านชีต
def parse_workbook(data: bytes) -> tuple[dict[str, dict[int, str]], list[str], list[str]]:
    """คืน (ตารางวันหยุด, ชื่อแท็บที่อ่าน, เดือนที่เจอในชื่อแท็บ)

    ตารางวันหยุด = {ชื่อคนตัวใหญ่: {วันที่: รหัส}}  เฉพาะ 6 รหัสที่สนใจ
    """
    import openpyxl                            # นำเข้าตรงนี้ ให้โมดูลนี้โหลดได้แม้ยังไม่ติดตั้ง

    # read_only = สตรีมทีละแถว ใช้แรมน้อย — จำเป็นเพราะ Railway แรมจำกัด
    # โหมดเต็มไฟล์เคยทำให้โปรเซสถูกฆ่าทิ้ง (ชีตมีสี/dropdown/รูปแบบเยอะมาก)
    # ปัญหาเดิมของ read_only คือไฟล์จาก Google ประกาศขอบเขตตารางไม่ตรง
    # แก้ด้วย ws.reset_dimensions() ให้ไล่หาขอบเขตจากแถวจริง
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    people: dict[str, dict[int, str]] = {}
    clash: list[str] = []
    tabs: list[str] = []
    months: list[str] = []
    why: list[str] = []                         # แท็บไหนไม่ผ่านเพราะอะไร — ใช้บอกในสถานะ

    for ws in wb.worksheets:
        try:
            ws.reset_dimensions()               # ขอบเขตที่ Google เขียนมามักผิด
        except Exception:
            pass
        mo = month_of_tab(ws.title)
        if mo:
            months.append(mo)
        rows = []
        for i, r in enumerate(ws.iter_rows(min_row=1, max_row=HDR_SCAN_ROWS, values_only=True)):
            rows.append(list(r))
        name_col = None
        hdr_i = -1
        for i, r in enumerate(rows):
            nc = next((j for j, c in enumerate(r) if any(w in _NAME_HDR for w in _words(c))), None)
            if nc is None:
                continue
            if _has(r, _DEPT_HDR) and _has(r, _ROLE_HDR):
                name_col, hdr_i = nc, i
                break
        if name_col is None:
            why.append(f"{ws.title}: ไม่เจอหัว ชื่อ+แผนก+ตำแหน่ง")
            continue                            # ไม่ใช่ตารางวันหยุด (เช่น แท็บ "(จำนวนคน)")
        day_col = -1
        for i in range(max(0, hdr_i - 2), min(len(rows), hdr_i + 4)):
            c = _is_day_row(rows[i])
            if c >= 0:
                day_col = c
                break
        if day_col < 0:
            peek = []
            for i in range(max(0, hdr_i - 2), min(len(rows), hdr_i + 4)):
                vals = [_txt(c) for c in rows[i][:14]]
                peek.append(f"แถว{i + 1}[" + ",".join(v[:6] for v in vals) + "]")
            why.append(f"{ws.title}: เจอหัวแถว {hdr_i + 1} แต่ไม่เจอแถวเลขวัน · " + " ".join(peek))
            continue
        tabs.append(ws.title)

        for ri, r in enumerate(ws.iter_rows(min_row=1, max_row=MAX_ROWS, values_only=True)):
            if ri < hdr_i + 1:
                continue                        # read_only อ่านย้อนไม่ได้ → ไล่จากต้นแล้วข้าม
            row = list(r)
            if name_col >= len(row):
                continue
            nm = _txt(row[name_col]).upper()
            if not nm or nm == "0/0" or nm.replace(".", "").isdigit():
                continue
            if any(w in _NAME_HDR for w in _words(row[name_col])):
                continue                        # แถวหัวซ้ำ (ชื่อ / 姓名) ไม่ใช่คน
            got: dict[int, str] = {}
            for d in range(1, 32):
                j = day_col + d - 1
                if j >= len(row):
                    break
                code = _txt(row[j]).upper()
                if code in CODES:
                    got[d] = code
            if not got:
                people.setdefault(nm, {})
                continue
            cur = people.setdefault(nm, {})
            for d, code in got.items():
                if d in cur and cur[d] != code:
                    clash.append(f"{nm} วัน {d}: {cur[d]} / {code}")
                    cur[d] = ""                 # ขัดกันจริง → ทิ้งวันนั้น ไม่เดา
                elif d not in cur:
                    cur[d] = code
    for nm in people:
        people[nm] = {d: c for d, c in people[nm].items() if c}
    try:
        wb.close()
    except Exception:
        pass
    if clash:
        logger.warning(f"[LEAVE] ชื่อซ้ำและข้อมูลขัดกัน {len(clash)} จุด (ข้ามวันนั้น): {clash[:8]}")
    return people, tabs, months, why


def fetch_workbook(url: str) -> bytes:
    u = xlsx_url(url)
    if not u:
        raise ValueError("ลิงก์ชีตไม่ถูกต้อง")
    req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0 (botlink leave-sync)"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        data = r.read()
    if not data[:2] == b"PK":                   # ไม่ใช่ไฟล์ xlsx = โดนเด้งไปหน้าล็อกอิน
        raise ValueError("ดาวน์โหลดชีตไม่ได้ (ชีตอาจไม่ได้เปิดให้ 'ใครมีลิงก์ก็ดูได้')")
    if len(data) > MAX_BYTES:
        raise ValueError(f"ไฟล์ชีตใหญ่เกินไป ({len(data) // 1024 // 1024} MB)")
    return data


# ---------------------------------------------------------------- ตัวซิงก์
class LeaveSync:
    def __init__(self, supabase, sb):
        self.db = supabase
        self.sb = sb                            # ตัวรัน query ใน thread แยก (จาก main.py)
        self._warned: set[str] = set()          # เตือนเรื่องเดิมซ้ำ ๆ ครั้งเดียวพอ

    def _warn_once(self, key: str, msg: str) -> None:
        if key in self._warned:
            return
        self._warned.add(key)
        logger.warning(msg)

    async def _users(self) -> dict[str, str]:
        res = await self.sb(lambda: self.db.from_("users").select("id, username").execute())
        out: dict[str, str] = {}
        dup: set[str] = set()
        for u in res.data or []:
            nm = _txt(u.get("username")).upper()
            if not nm:
                continue
            if nm in out:
                dup.add(nm)
            out[nm] = str(u.get("id"))
        for nm in dup:
            out.pop(nm, None)                   # ชื่อซ้ำใน K36 → ไม่แตะคนกลุ่มนี้
        if dup:
            self._warn_once("dup:" + ",".join(sorted(dup)), f"[LEAVE] K36 มีชื่อซ้ำ ข้ามไป: {sorted(dup)}")
        return out

    async def _link(self, ym: str) -> tuple[str, bool]:
        """คืน (ลิงก์, เติมอย่างเดียว)

        ค่าที่เก็บรองรับ 2 แบบ — ข้อความลิงก์เฉย ๆ (ของเดิม) หรือ JSON
        {"url": "...", "add_only": true} ตอนติ๊ก "เติมอย่างเดียว" ในหน้าเว็บ
        """
        res = await self.sb(lambda: self.db.from_("settings").select("value")
                            .eq("key", SETTING_PREFIX + ym).limit(1).execute())
        rows = (res.data or []) if res else []
        raw = _txt(rows[0].get("value")) if rows else ""
        if raw.startswith("{"):
            try:
                o = json.loads(raw)
                return _txt(o.get("url")), bool(o.get("add_only"))
            except Exception:
                return "", False
        return raw, False

    async def _current(self, ym: str) -> list[dict]:
        y, m = int(ym[:4]), int(ym[5:7])
        last = monthrange(y, m)[1]
        res = await self.sb(lambda: self.db.from_("leave_requests")
                            .select("id, user_id, user_name, leave_date, reason")
                            .gte("leave_date", f"{ym}-01").lte("leave_date", f"{ym}-{last:02d}")
                            .execute())
        return res.data or []

    async def _log(self, action: str, uid: str, name: str, day: str) -> None:
        try:
            await self.sb(lambda: self.db.from_("leave_logs").insert({
                "action_type": action, "user_id": uid, "username": name,
                "actor_name": "ชีตวันหยุด", "leave_date": day, "department": "",
            }).execute())
        except Exception:
            pass                                # log พังไม่ควรทำให้การซิงก์ล้ม

    async def _status(self, ym: str, out: dict, extra: dict | None = None) -> None:
        """เขียนผลรอบล่าสุดลง settings ให้หน้า K36 อ่านไปแสดงได้ว่าซิงก์ไปถึงไหน ติดอะไร"""
        body = {"at": datetime.now(TH_TZ).strftime("%Y-%m-%d %H:%M"), **{k: v for k, v in out.items() if k != "month"}}
        if extra:
            body.update(extra)
        try:
            await self.sb(lambda: self.db.from_("settings").upsert(
                {"key": STATUS_PREFIX + ym, "value": json.dumps(body, ensure_ascii=False)}, on_conflict="key").execute())
        except Exception as e:
            logger.warning(f"[LEAVE] เขียนสถานะไม่ได้: {e}")

    async def sync_month(self, ym: str) -> dict:
        out = {"month": ym, "add": 0, "edit": 0, "del": 0, "skip": "", "people": 0, "mode": ""}
        url, add_only = await self._link(ym)
        if add_only:
            out["mode"] = "เติมอย่างเดียว"
        if not url:
            out["skip"] = "ไม่มีลิงก์"
            return out                          # ไม่เขียนสถานะ เดือนที่ไม่ได้ตั้งใจซิงก์
        try:
            data = await asyncio.to_thread(fetch_workbook, url)
            people, tabs, months, why = await asyncio.to_thread(parse_workbook, data)
        except Exception as e:
            self._warn_once(f"fetch:{ym}:{e}", f"[LEAVE] {ym} อ่านชีตไม่ได้: {e}")
            out["skip"] = f"อ่านชีตไม่ได้: {e}"
            await self._status(ym, out)
            return out
        if not tabs:
            out["skip"] = "ไม่เจอแท็บตารางวันหยุด"
            self._warn_once(f"notab:{ym}", f"[LEAVE] {ym} {out['skip']} · {why}")
            await self._status(ym, out, {"why": why[:10]})
            return out
        if not months:
            # ไม่มีแท็บไหนบอกเดือนเลย = ยืนยันไม่ได้ว่าไฟล์นี้ใช่เดือนนี้จริง → ไม่แตะ
            out["skip"] = "อ่านเดือนจากชื่อแท็บไม่ได้ (ต้องมีแท็บชื่อขึ้นต้นว่า เดือนMM/YYYY)"
            self._warn_once(f"nomon:{ym}:{tabs}", f"[LEAVE] {ym} {out['skip']} — ไม่ซิงก์")
            await self._status(ym, out, {"tabs": tabs})
            return out
        if ym not in months:
            out["skip"] = f"ชื่อแท็บเป็นเดือน {months[0]} ไม่ใช่ {ym}"
            self._warn_once(f"mon:{ym}:{months[0]}", f"[LEAVE] {out['skip']} — ไม่ซิงก์")
            await self._status(ym, out, {"tabs": tabs})
            return out

        users = await self._users()
        rows = await self._current(ym)
        y, m = int(ym[:4]), int(ym[5:7])
        last = monthrange(y, m)[1]

        # ของเดิมใน K36 เฉพาะรหัสที่เราดูแล → {(user_id, วันที่): แถว}
        cur: dict[tuple[str, int], dict] = {}
        twice: set[tuple[str, int]] = set()
        for r in rows:
            code = _txt(r.get("reason")).upper()
            if code not in CODES:
                continue                        # รหัสนอกขอบเขต (เช่น XX สลับกะ) ไม่แตะ
            d = _txt(r.get("leave_date"))[:10]
            try:
                dd = int(d[8:10])
            except ValueError:
                continue
            k = (str(r.get("user_id")), dd)
            if k in cur:
                twice.add(k)                    # ซ้ำใน K36 เอง → ไม่เดาว่าแถวไหนจริง ข้ามวันนั้น
            cur[k] = r
        if twice:
            self._warn_once(f"twice:{ym}:{len(twice)}",
                            f"[LEAVE] {ym} K36 มีวันซ้ำซ้อน {len(twice)} จุด (ข้ามวันนั้น)")

        adds, edits, dels = [], [], []
        seen_uid: set[str] = set()
        missing: list[str] = []
        for nm, days in people.items():
            uid = users.get(nm)
            if not uid:
                if days:
                    missing.append(nm)
                continue                        # ไม่เจอชื่อใน K36 → ข้ามทั้งคน
            seen_uid.add(uid)
            for d in range(1, last + 1):
                if (uid, d) in twice:
                    continue
                want = days.get(d, "")
                have = cur.get((uid, d))
                if want and not have:
                    adds.append((uid, nm, d, want))
                elif want and have and _txt(have.get("reason")).upper() != want:
                    edits.append((have, uid, nm, d, want))
                elif not want and have and not add_only:
                    dels.append((have, uid, nm, d))     # โหมดเติมอย่างเดียว = ไม่ลบอะไรเลย
        if missing:
            self._warn_once(f"miss:{ym}:{len(missing)}",
                            f"[LEAVE] {ym} หาชื่อใน K36 ไม่เจอ {len(missing)} คน (ข้ามไป): {sorted(missing)[:10]}")

        # ---- เบรกกันพัง ----
        base = len([1 for (u, _d) in cur if u in seen_uid])
        if len(dels) >= BRAKE_MIN_ROWS and base and len(dels) > base * BRAKE_RATIO:
            out["skip"] = f"เบรก: จะลบ {len(dels)} จาก {base} รายการ ({len(dels)/base:.0%})"
            logger.error(f"[LEAVE] {ym} {out['skip']} — ไม่เขียนอะไรเลย ตรวจชีตด่วน")
            await self._status(ym, out, {"tabs": tabs, "sheet_people": len(people), "missing": len(missing)})
            return out

        for have, uid, nm, d in dels:
            await self.sb(lambda i=have.get("id"): self.db.from_("leave_requests").delete().eq("id", i).execute())
            await self._log("ลบวันหยุด (ชีต)", uid, nm, f"{ym}-{d:02d}")
            out["del"] += 1
        for have, uid, nm, d, want in edits:
            await self.sb(lambda i=have.get("id"), w=want: self.db.from_("leave_requests")
                          .update({"reason": w}).eq("id", i).execute())
            await self._log("แก้วันหยุด (ชีต)", uid, nm, f"{ym}-{d:02d}")
            out["edit"] += 1
        if adds:
            payload = [{"user_id": uid, "user_name": nm, "leave_date": f"{ym}-{d:02d}",
                        "reason": code, "status": "approved"} for uid, nm, d, code in adds]
            for i in range(0, len(payload), 200):
                chunk = payload[i:i + 200]
                await self.sb(lambda c=chunk: self.db.from_("leave_requests").insert(c).execute())
            for uid, nm, d, _c in adds:
                await self._log("เพิ่มวันหยุด (ชีต)", uid, nm, f"{ym}-{d:02d}")
            out["add"] = len(adds)
        out["people"] = len(seen_uid)
        await self._status(ym, out, {"tabs": tabs, "sheet_people": len(people), "missing": len(missing),
                                     "missing_names": sorted(missing)[:20]})
        return out

    def months_to_sync(self) -> list[str]:
        today = datetime.now(TH_TZ).date()
        out = [f"{today.year:04d}-{today.month:02d}"]
        y, m = today.year, today.month
        for _ in range(MONTHS_AHEAD):
            m += 1
            if m > 12:
                m, y = 1, y + 1
            out.append(f"{y:04d}-{m:02d}")
        return out

    async def run_once(self) -> None:
        for ym in self.months_to_sync():
            try:
                r = await self.sync_month(ym)
            except Exception as e:
                logger.error(f"[LEAVE] {ym} ซิงก์ล้ม: {e}")
                try:
                    await self._status(ym, {"add": 0, "edit": 0, "del": 0, "people": 0, "mode": "",
                                            "skip": f"ซิงก์ล้ม: {e}"})
                except Exception:
                    pass
                continue
            if r["add"] or r["edit"] or r["del"]:
                logger.info(f"[LEAVE] {ym} เพิ่ม {r['add']} แก้ {r['edit']} ลบ {r['del']} ({r['people']} คน){' · ' + r['mode'] if r['mode'] else ''}")

    async def run(self) -> None:
        await asyncio.sleep(20)                 # ให้บอทตั้งตัวก่อน
        while True:
            try:
                await self.run_once()
            except Exception as e:
                logger.error(f"[LEAVE] loop error: {e}")
            await asyncio.sleep(SYNC_EVERY)
