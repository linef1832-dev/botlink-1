"""ชื่อเล่น Discord ของพนักงาน = [อีโมจิพัก][สีเว็บวันนี้][ชื่อเดิม]

    🟣👑 LAYLA        ← วันนี้ทำเว็บ PG688 (สีม่วง)
    🚽🟣👑 LAYLA      ← กำลังไปห้องน้ำ
    🟣🟠👑 KAI        ← งานหลัก PG688 + งานรอง F168 (แผนกที่เปิดงานรอง) หรือดูหลายเว็บ (ตั้งรวม)

- สีเว็บอยู่หน้าชื่อ → Discord เรียงรายชื่อตามตัวอักษร คนเว็บเดียวกันเลยอยู่ติดกัน
- อีโมจิพักอยู่ "หน้าสุด" → เห็นทันทีแม้ชื่อยาวจนถูกตัดเป็น "..." (ถ้าไว้ท้ายชื่อจะโดนตัดหาย)
- "ชื่อเดิม" คือทุกอย่างที่เหลือ (รวม 👑 🍀 ที่ตั้งกันเอง) บอทไม่แตะ

ไฟล์นี้มีแต่ฟังก์ชันล้วน (ไม่ยุ่งกับ Discord/DB) — ทดสอบแยกได้
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

NICK_MAX = 32                      # Discord จำกัดชื่อเล่นไม่เกิน 32 ตัวอักษร (นับแบบ UTF-16)

# ---------------------------------------------------------------------------
# ทะเบียนกะ / เว็บ / แผนก — อ่านจากหน้า "ตั้งค่าระบบ" ของ K36 (ตาราง settings) ไม่ฝังในโค้ดอีก
#   settings.shifts        = [{id, label, short, order, color, icon, active}]
#   settings.open_time_<suffix> / close_time_<suffix>  = "HH:MM" (suffix = id ตัด "กะ" หน้า)
#   settings.team_list     = [{name, system}]
#   settings.departments   = [{id, label, kind: ops|trainer|other, mode: am|od, family, multi, perm, order}]
#   settings.roster_tabs   = [{label, dept, hide, secondary, multi}]   (หน้าจัดหน้าที่ใหม่)
# ค่าด้านล่างเป็น "ค่าเริ่มต้น" ใช้เฉพาะตอนยังโหลดทะเบียนไม่ได้ (เพิ่งเปิดบอท / ฐานข้อมูลล่ม)
# ---------------------------------------------------------------------------
REGISTRY_KEYS = ("shifts", "team_list", "departments", "roster_tabs")

_DEFAULT_SHIFTS = [
    {"id": "กะเช้า", "open": "08:00", "close": "20:00"},
    {"id": "กะกลาง", "open": "12:00", "close": "00:00"},
    {"id": "กะดึก", "open": "20:00", "close": "08:00"},
]
_DEFAULT_DEPTS = [
    {"id": "AM", "label": "AM", "kind": "ops", "mode": "am", "family": "AM", "order": 1},
    {"id": "OD", "label": "OD", "kind": "ops", "mode": "od", "family": "OD", "order": 2},
    {"id": "AMQL", "label": "ผู้สอน AM", "kind": "trainer", "mode": "am", "family": "AM", "order": 3},
    {"id": "ODQL", "label": "ผู้สอน OD", "kind": "trainer", "mode": "od", "family": "OD", "order": 4},
]
DEPT_LEGACY_ALIAS = {"TRAINER": "AMQL", "TRAINER_AM": "AMQL", "TRAINER_OD": "ODQL"}   # ชื่อเก่า → รหัสในทะเบียน


def _to_min(v) -> int | None:
    """'HH:MM' → นาทีตั้งแต่เที่ยงคืน (None = ไม่ได้ตั้ง)"""
    m = re.match(r"^\s*(\d{1,2}):(\d{2})", str(v or ""))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def _json(v, default):
    if isinstance(v, (list, dict)):
        return v
    try:
        out = json.loads(v) if isinstance(v, str) and v.strip() else None
    except (TypeError, ValueError):
        out = None
    return out if isinstance(out, type(default)) else default


class Registry:
    """ทะเบียนที่บอทใช้ตัดสินใจ — สร้างจากแถวในตาราง settings (ดู load_registry)"""

    def __init__(self, shifts: list[dict], depts: list[dict], teams: list[str], tabs: list[dict]):
        self.shifts: list[dict] = shifts            # [{id, open, close (นาที), night}] เรียงตาม order
        self.depts: dict[str, dict] = {d["id"]: d for d in depts}
        self.teams: list[str] = teams
        self.tabs: list[dict] = tabs

    # ---- กะ ----
    @property
    def shift_ids(self) -> tuple[str, ...]:
        return tuple(s["id"] for s in self.shifts)

    def shift(self, sid: str) -> dict | None:
        for s in self.shifts:
            if s["id"] == sid:
                return s
        return None

    def shift_hours(self, sid: str) -> tuple[int, int]:
        """(ชั่วโมงเริ่ม, ชั่วโมงจบ) — ใช้ต่อกับโค้ดเดิม"""
        s = self.shift(sid)
        if not s or s["open"] is None or s["close"] is None:
            return (0, 24)
        return (s["open"] // 60, s["close"] // 60 or 24)

    def is_night(self, sid: str) -> bool:
        s = self.shift(sid)
        return bool(s and s["night"])

    def boundaries(self) -> set[int]:
        """นาทีที่มีกะเริ่ม/จบ — ใช้ตั้งนาฬิกาปลุกให้ปรับสีตอนเปลี่ยนกะ"""
        out = set()
        for s in self.shifts:
            for k in ("open", "close"):
                if s[k] is not None:
                    out.add(s[k] % 1440)
        return out

    # ---- แผนก ----
    def dept(self, code: str) -> dict | None:
        return self.depts.get(code)

    @property
    def default_dept(self) -> str:
        for d in self.depts.values():
            if d["kind"] == "ops":
                return d["id"]
        return next(iter(self.depts), "AM")

    def norm_dept(self, code: str) -> str:
        """รหัสแผนกตามทะเบียน (รับชื่อเก่า TRAINER / ว่าง / ตัวเล็ก)"""
        c = (code or "").strip()
        if not c:
            return self.default_dept
        if c in self.depts:
            return c
        c2 = DEPT_LEGACY_ALIAS.get(c.upper(), c.upper())
        if c2 in self.depts:
            return c2
        for d in self.depts.values():
            if d["id"].upper() == c.upper():
                return d["id"]
        return c

    def is_trainer(self, code: str) -> bool:
        d = self.dept(self.norm_dept(code))
        if d:
            return d["kind"] == "trainer"
        return code.strip().upper().startswith("TRAINER") if code else False

    def with_secondary(self, code: str) -> bool:
        """แผนกนี้โชว์สีงานรองไหม: แท็บในหน้าจัดหน้าที่ใหม่เปิด "งานรอง" หรือทะเบียนตั้งรูปแบบ OD"""
        c = self.norm_dept(code)
        for t in self.tabs:
            if str(t.get("dept") or "") == c and "secondary" in t:
                return bool(t.get("secondary")) and not t.get("multi")
        d = self.dept(c)
        return bool(d and d.get("mode") == "od")


def _norm_shift(raw: dict, rows: dict) -> dict | None:
    sid = str((raw or {}).get("id") or "").strip()
    if not sid or raw.get("active") is False:
        return None
    suf = sid[2:] if sid.startswith("กะ") else sid
    o = _to_min(rows.get(f"open_time_{suf}", raw.get("open")))
    c = _to_min(rows.get(f"close_time_{suf}", raw.get("close")))
    night = (c <= o) if (o is not None and c is not None) else ("ดึก" in sid)
    return {"id": sid, "open": o, "close": c, "night": night, "order": raw.get("order") or 0}


def load_registry(rows: dict | None) -> Registry:
    """สร้างทะเบียนจาก {key: value} ของตาราง settings — key ไหนไม่มี/พัง ใช้ค่าเริ่มต้นของส่วนนั้น"""
    rows = rows or {}
    shifts_raw = _json(rows.get("shifts"), [])
    if not shifts_raw:
        shifts_raw = [dict(s) for s in _DEFAULT_SHIFTS]
        for k in rows:                                   # กะที่มีแค่ open_time_ (ระบบเก่า)
            if k.startswith("open_time_") and not any(s["id"] == "กะ" + k[10:] for s in shifts_raw):
                shifts_raw.append({"id": "กะ" + k[10:]})
    shifts = [x for x in (_norm_shift(s, rows) for s in shifts_raw if isinstance(s, dict)) if x]
    shifts.sort(key=lambda s: (s["order"] or 0))
    depts_raw = _json(rows.get("departments"), []) or [dict(d) for d in _DEFAULT_DEPTS]
    depts = []
    for d in depts_raw:
        if isinstance(d, dict) and str(d.get("id") or "").strip():
            depts.append({"id": str(d["id"]).strip(), "label": d.get("label") or d["id"],
                          "kind": d.get("kind") or "ops", "mode": d.get("mode") or "am",
                          "family": d.get("family") or d["id"], "order": d.get("order") or 0})
    depts.sort(key=lambda d: d["order"])
    teams_raw = _json(rows.get("team_list"), [])
    teams = [str(t.get("name") if isinstance(t, dict) else t).strip() for t in teams_raw]
    teams = [t for t in teams if t] or list(DEFAULT_WEB_EMOJI)
    tabs = [t for t in _json(rows.get("roster_tabs"), []) if isinstance(t, dict)]
    return Registry(shifts, depts, teams, tabs)


# สีประจำเว็บ (ค่าเริ่มต้นเดียวกับหน้าเว็บ K36) — ถ้าตั้งไว้ในเว็บ K36 หน้านับแชท จะใช้ค่าจากเว็บแทน
DEFAULT_WEB_EMOJI = {
    "Jun88": "🔵", "MK8": "⚫️", "PG688": "🟣", "F168": "🟠", "JL69": "🟡",
    "NM9": "🔴", "VV72": "🔘", "TH26": "🟤", "K188": "🩷", "BT678": "⚪️",
}

# อีโมจิที่ Discord แสดงในชื่อไม่ได้ (ขึ้นเป็นกล่อง □) → ใช้ตัวอื่นแทน เฉพาะในชื่อ
# 🩷 (K188 สีชมพู) เป็นอีโมจิใหม่ Unicode 15 และไม่มีวงกลมสีชมพู → ใช้ ⭕ ให้กลมเหมือนเว็บอื่น
# (ในข้อความ Telegram ยังใช้ 🩷 ตามที่ตั้งในเว็บได้ปกติ)
NICK_EMOJI_FALLBACK = {"🩷": "⭕", "🩵": "💙", "🩶": "🤍"}
# สีที่บอทเคยใส่ในชื่อรุ่นก่อน → ยังต้องรู้จัก เพื่อเอาออกจากชื่อเก่าได้
LEGACY_NICK_WEB_EMOJIS = {"💗"}
# อีโมจิ "รูปทรงสี" ที่แอดมินมักเลือกเป็นสีเว็บ — ถือเป็นสีเว็บเสมอ (แม้ไม่อยู่ในชุดปัจจุบัน/ประวัติ)
# เพื่อให้ถอดสีเก่าที่ค้างในชื่อออกได้ เช่น เปลี่ยน 🟧→🟡 ก่อนบอทเริ่มจำประวัติ (👑 🍀 ของพนักงานไม่อยู่ในชุดนี้)
COLOR_SHAPE_EMOJIS = set(
    "🔴🟠🟡🟢🔵🟣🟤⚫⚪🔘⭕"          # วงกลม
    "🟥🟧🟨🟩🟦🟪🟫⬛⬜🔲🔳▪▫◾◽◼◻"  # สี่เหลี่ยม
    "🔶🔷🔸🔹🔺🔻💠"                # ข้าวหลามตัด/สามเหลี่ยม
    "❤🧡💛💚💙💜🖤🤍🤎💗💖💓💞💕❣🩷🩵🩶"  # หัวใจ
    "⭐🌟✨💫🌕🌑🌙"                 # ดาว/ดวงจันทร์
)

VS16 = "\ufe0f"                    # ตัวแปรรูปอีโมจิ (⚫️ = ⚫ + VS16) — พิมพ์มาบ้างไม่มาบ้าง ต้องรับทั้งคู่

REG: Registry = load_registry({})          # ค่าเริ่มต้น — main.py จะแทนด้วยทะเบียนจริงเมื่อโหลดได้


def set_registry(reg: Registry) -> None:
    global REG
    REG = reg




def u16len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def _variants(emojis) -> list[tuple[str, str]]:
    """[(แบบที่อาจเจอในชื่อ, แบบมาตรฐาน)] เรียงยาวก่อน — ⚫️ ต้องเช็คก่อน ⚫"""
    out = {}
    for e in emojis:
        e = str(e or "").strip()
        if not e:
            continue
        for v in (e, e.replace(VS16, "")):
            if v:
                out.setdefault(v, e)
    return sorted(out.items(), key=lambda kv: len(kv[0]), reverse=True)


def parse_nick(nick: str | None, web_emojis, break_emojis) -> tuple[str, str, str]:
    """แยกชื่อเล่นเป็น (สีเว็บทั้งหมดที่อยู่หน้าชื่อ, ชื่อเดิม, อีโมจิพัก)

    รับได้ทั้งอีโมจิพักที่อยู่หน้าชื่อ (แบบปัจจุบัน) และท้ายชื่อ (แบบรุ่นก่อน) แล้วจัดใหม่ให้"""
    s = nick or ""
    web_v, brk_v = _variants(web_emojis), _variants(break_emojis)
    web = brk = ""
    changed = True
    while s and changed:                                   # ตัดหัว: อีโมจิพัก / สีเว็บ (ลำดับไหนก็ได้)
        changed = False
        if s.startswith(VS16):
            s, changed = s[len(VS16):], True
            continue
        for v, canon in web_v:
            if s.startswith(v):
                web += canon                                 # เก็บทุกสี (OD มีได้ 2 สี)
                s, changed = s[len(v):], True
                break
        else:
            for v, canon in brk_v:
                if s.startswith(v):
                    brk = brk or canon
                    s, changed = s[len(v):], True
                    break
    changed = True
    while s and changed:                                   # ตัดท้าย: อีโมจิพัก (แบบรุ่นก่อน)
        changed = False
        t = s.rstrip()
        for v, canon in brk_v:
            if t.endswith(v):
                brk = brk or canon
                s, changed = t[: -len(v)].rstrip(), True
                break
    return web, s, brk


def build_nick(base: str, web: str = "", brk: str = "") -> str:
    """ประกอบชื่อ [พัก][สีเว็บ][ชื่อเดิม] (ตัดท้ายชื่อเดิมถ้ายาวเกินที่ Discord รับ — อีโมจิไม่โดนตัด)"""
    head = f"{brk or ''}{web or ''}"
    base = base or ""
    while base and u16len(head + base) > NICK_MAX:
        base = base[:-1]
    return f"{head}{base}"


def web_emoji_map(webs) -> dict[str, str]:
    """{ชื่อเว็บตัวเล็ก: สี} — ค่าจากเว็บ K36 (chatcount_settings.webs) ทับค่าเริ่มต้น"""
    out = {k.lower(): v for k, v in DEFAULT_WEB_EMOJI.items()}
    for w in webs or []:
        if isinstance(w, dict) and w.get("name"):
            # เว็บที่ตั้งไว้ในหน้านับแชท ใช้ค่านั้นเสมอ — เว้นว่าง = ไม่ใส่สี (ไม่เติมค่าเริ่มต้นกลับ)
            out[str(w["name"]).strip().lower()] = str(w.get("emoji") or "").strip()
    out = {k: v for k, v in out.items() if v}
    return {k: NICK_EMOJI_FALLBACK.get(v, v) for k, v in out.items()}


def all_web_emojis(web_map: dict[str, str]) -> set[str]:
    """สีเว็บทั้งหมดที่อาจอยู่ในชื่อ (รวมตัวเดิมก่อนแทน เช่น 🩷 — เพื่อให้ลบออกจากชื่อเก่าได้)"""
    return (set(web_map.values()) | set(DEFAULT_WEB_EMOJI.values()) | set(NICK_EMOJI_FALLBACK)
            | set(NICK_EMOJI_FALLBACK.values()) | LEGACY_NICK_WEB_EMOJIS | COLOR_SHAPE_EMOJIS)


def work_date(shift: str, now: datetime) -> str:
    """วันที่ของตารางหน้าที่ที่ "กำลังทำอยู่ตอนนี้" (กฎเดียวกับเว็บ K36: กะข้ามคืนก่อนเวลาเลิกงาน = ตารางของเมื่อวาน)"""
    d = now
    s = REG.shift(shift)
    if s and s["night"]:
        close = s["close"] if s["close"] is not None else 8 * 60
        if now.hour * 60 + now.minute < close:
            d = now - timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def duty_dept(dept: str) -> str:
    """รหัสแผนกที่ใช้เป็นชื่อตารางหน้าที่ (ตามทะเบียนแผนกของ K36)"""
    return REG.norm_dept(dept)


def is_trainer_dept(dept: str) -> bool:
    """ผู้สอน (แผนกประเภท trainer ในทะเบียน) — ไม่ได้ทำเว็บ จึงไม่ใส่สีเว็บ เว้นแต่ถูกจัดลงตารางของแผนกตัวเอง"""
    return REG.is_trainer(dept)


def shift_active(shift: str, now: datetime) -> bool:
    """ตอนนี้อยู่ในเวลาทำงานของกะนี้ไหม (เวลาเปิด-ปิดจากหน้าตั้งค่าระบบ)"""
    s = REG.shift(shift)
    if not s or s["open"] is None or s["close"] is None:
        return True
    m = now.hour * 60 + now.minute
    o, c = s["open"], s["close"] % 1440
    return o <= m < c if o < c else (m >= o or m < c)


def _roster_key(emp: dict, shift: str, now: datetime) -> str:
    return f"duty_roster_{duty_dept(emp.get('department', ''))}_{work_date(shift, now)}_{shift}"


def roster_keys(emp: dict, now: datetime) -> list[str]:
    """key ในตาราง settings ของตารางหน้าที่ที่คนนี้อาจอยู่ เรียงตามลำดับที่ควรเชื่อ:
        1) กะที่ "กำลังทำงานอยู่ตอนนี้" (คนสลับกะ/ถูกดึงข้ามกะก็เจอ)
        2) กะประจำของตัวเอง (เผื่อเข้าห้องก่อนเวลากะเริ่ม)
    ไม่ดูกะที่เลิกไปแล้ว/ยังไม่เริ่มของคนอื่น — เคยไปเจอตารางของกะ/วันอื่นแล้วใส่สีผิด"""
    own = (emp.get("allowed_shift") or "").strip()
    all_shifts = list(REG.shift_ids)
    shifts = [s for s in all_shifts if shift_active(s, now) or s == own]
    if not shifts:
        shifts = all_shifts
    shifts.sort(key=lambda s: (not shift_active(s, now), s != own))
    return [_roster_key(emp, s, now) for s in shifts]


def next_shift_boundary(now: datetime) -> datetime:
    """เวลาถัดไปที่มีกะเริ่ม/จบ (ใช้ตั้งนาฬิกาปลุกให้ปรับสีชื่อ โดยไม่ต้องวนเช็ค)"""
    cur = now.hour * 60 + now.minute
    cands = sorted(REG.boundaries()) or [0]
    for b in cands:
        if b > cur:
            return now.replace(hour=b // 60, minute=b % 60, second=0, microsecond=0)
    b = cands[0]
    return (now + timedelta(days=1)).replace(hour=b // 60, minute=b % 60, second=0, microsecond=0)


def find_teams(roster: dict, username: str, with_secondary: bool = False) -> list[str]:
    """หาว่าคนนี้อยู่เว็บไหน → [เว็บทุกช่องที่มีชื่อ (ตั้งรวม = หลายช่อง), (+ งานรอง ถ้า with_secondary)]
    ไม่เจอคืน []"""
    want = (username or "").strip().lower()
    teams: list[str] = []
    secs: list[str] = []
    for team, members in (roster or {}).items():
        for u in members or []:
            name = str((u or {}).get("username") or "")
            if name and "ขาดคน" not in name and name.strip().lower() == want:
                if str(team) not in teams:
                    teams.append(str(team))
                sec = str((u or {}).get("secondary_team") or "").strip()
                if with_secondary and sec and sec not in secs:
                    secs.append(sec)
    for sec in secs:
        if sec.lower() not in [t.lower() for t in teams]:
            teams.append(sec)
    return teams


def resolve_today_webs(employees: dict, rows: dict[str, str], now: datetime,
                       sources: dict[str, str] | None = None) -> dict[str, list[str]]:
    """{discord_id: [เว็บงานหลัก, (เว็บงานรอง / เว็บอื่นที่ตั้งรวม)] หรือ [] = ไม่มีสี}

    กฎ: มีชื่อในตารางหน้าที่ของกะที่กำลังทำงาน (หรือกะประจำ) → ใส่สีเว็บนั้น
        ไม่มีชื่อ / ยังไม่ได้จัดหน้าที่ / ตารางถูกลบ → ไม่มีสี (ผู้สอนก็มีสีได้ ถ้าถูกจัดลงตารางของแผนกตัวเอง)
    employees = EMPLOYEES จาก main.py / rows = {key: value(JSON)} จากตาราง settings
    sources = (ถ้าส่ง dict มา) จะใส่ {discord_id: key ของตารางที่เจอชื่อ} ไว้ดูใน log ว่าเอาสีมาจากตารางไหน"""
    parsed: dict[str, dict | None] = {}
    for k, v in (rows or {}).items():
        try:
            parsed[k] = json.loads(v) if isinstance(v, str) else (v or {})
        except (TypeError, ValueError):
            parsed[k] = None
    out: dict[str, list[str]] = {}
    for emp in (employees or {}).values():
        did = str(emp.get("discord_id") or "")
        if not did or out.get(did):
            continue                            # Discord ID ซ้ำกับคนก่อนหน้าที่เจอเว็บแล้ว → ไม่ทับ (main.py เตือนใน log)
        with_sec = REG.with_secondary(emp.get("department", ""))
        teams, src = [], ""
        for k in roster_keys(emp, now):
            r = parsed.get(k)
            if isinstance(r, dict) and (t := find_teams(r, emp.get("name", ""), with_sec)):
                teams, src = t, k
                break
        out[did] = teams                        # ไม่เจอ (ยังไม่จัด/ไม่มีชื่อ/ถูกลบ) → [] = ไม่มีสี
        if teams and sources is not None:
            sources[did] = src
    return out
