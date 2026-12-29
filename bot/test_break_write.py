"""เทสต์บันทึกพัก: ลองใหม่เมื่อพลาด · ไม่เพิ่มซ้ำ · แจ้งห้องสถานะ · ข้ามพักค้างเกิน 12 ชม. ตอนรีสตาร์ท

รัน: python3 bot/test_break_write.py
"""
import asyncio
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import main as M  # noqa: E402

passed = failed = 0


def check(name, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {name}: got {got!r} want {want!r}")


class Q:
    def __init__(self, db, t):
        self.db, self.t, self.f, self.op, self.payload, self.ins = db, t, {}, "select", None, None

    def select(self, *_):
        return self

    def eq(self, k, v):
        self.f[k] = ("eq", v)
        return self

    def in_(self, k, v):
        self.f[k] = ("in", list(v))
        return self

    def is_(self, k, v):
        self.f[k] = ("null", None)
        return self

    def limit(self, _):
        return self

    def update(self, p):
        self.op, self.payload = "update", p
        return self

    def insert(self, row):
        self.op, self.payload = "insert", row
        return self

    def _match(self, r):
        for k, (kind, v) in self.f.items():
            if kind == "eq" and str(r.get(k)) != str(v):
                return False
            if kind == "in" and r.get(k) not in v:
                return False
            if kind == "null" and r.get(k) is not None:
                return False
        return True

    def execute(self):
        db = self.db
        key = (self.t, self.op)
        if db.fail.get(key, 0) > 0:
            db.fail[key] -= 1
            if db.fail_after_write.get(key):          # บันทึกจริงแล้ว แต่ตอบกลับหลุด
                self._do()
            raise ConnectionError(f"{self.t} {self.op} timeout")
        return self._do()

    def _do(self):
        rows = self.db.tables.setdefault(self.t, [])
        if self.op == "insert":
            r = dict(self.payload)
            r["id"] = f"{self.t}-{len(rows) + 1}"
            rows.append(r)
            return type("R", (), {"data": [r]})()
        if self.op == "update":
            hit = [r for r in rows if self._match(r)]
            for r in hit:
                r.update(self.payload)
            return type("R", (), {"data": hit})()
        return type("R", (), {"data": [r for r in rows if self._match(r)]})()


class DB:
    def __init__(self):
        self.tables, self.fail, self.fail_after_write = {}, {}, {}

    def from_(self, t):
        return Q(self, t)


status_msgs = []


class FakeBot:
    async def send_status(self, m):
        status_msgs.append(m)

    async def wait_until_ready_event(self):
        return None


async def no_sleep(_):
    return None


async def direct_sb(fn):
    return fn()


M.discord_bot = FakeBot()
M.sb = direct_sb
real_sleep = asyncio.sleep
M.asyncio.sleep = no_sleep            # ไม่ต้องรอ 1-3 วิจริงในเทสต์
TS = "20/12 18:30:14"


def open_rows(db, t):
    return [r for r in db.tables.get(t, []) if r.get("break_end") is None]


async def flow():
    global status_msgs
    # 1) ปกติ: เริ่มพัก + กลับ → ทั้ง 2 ตารางเปิดแล้วปิด
    db = DB()
    M.supabase = db
    await M.supabase_open_break("MOMO", "กินข้าว", TS, "-100123")
    check("open both", [len(db.tables.get(t, [])) for t in M.BREAK_TABLES], [1, 1])
    await M.supabase_close_break("MOMO", "20/12 18:53:19")
    check("close both", [len(open_rows(db, t)) for t in M.BREAK_TABLES], [0, 0])
    check("no status on success", status_msgs, [])

    # 2) ปิด break_logs พลาด 2 ครั้ง → ครั้งที่ 3 สำเร็จ (เคส MOMO 19/12)
    db = DB()
    M.supabase = db
    await M.supabase_open_break("MOMO", "กินข้าว", TS)
    db.fail[("break_logs", "update")] = 2
    await M.supabase_close_break("MOMO", "20/12 18:53:19")
    check("retry closes break_logs", len(open_rows(db, "break_logs")), 0)
    check("sessions closed too", len(open_rows(db, "break_sessions")), 0)
    check("no status when retry ok", status_msgs, [])

    # 3) พลาดทุกครั้ง → แจ้งห้องสถานะ 1 ครั้ง · ตารางอื่นยังปิดได้
    db = DB()
    M.supabase = db
    await M.supabase_open_break("MOMO", "กินข้าว", TS)
    db.fail[("break_logs", "update")] = 99
    await M.supabase_close_break("MOMO", "20/12 18:53:19")
    check("logs still open", len(open_rows(db, "break_logs")), 1)
    check("sessions closed", len(open_rows(db, "break_sessions")), 0)
    check("status alert once", len(status_msgs), 1)
    check("status names person+table", "MOMO" in status_msgs[0] and "break_logs" in status_msgs[0], True)
    status_msgs = []

    # 4) เริ่มพัก: insert บันทึกได้จริงแต่ตอบกลับหลุด → ลองใหม่ต้องไม่เพิ่มซ้ำ/ไม่ปิดของตัวเอง
    db = DB()
    M.supabase = db
    db.fail[("break_logs", "insert")] = 1
    db.fail_after_write[("break_logs", "insert")] = True
    await M.supabase_open_break("MOMO", "กินข้าว", TS)
    check("no duplicate open", len(db.tables["break_logs"]), 1)
    check("own record still open", len(open_rows(db, "break_logs")), 1)
    check("no status", status_msgs, [])

    # 5) insert พลาดก่อนบันทึก → ลองใหม่แล้วได้ 1 แถว
    db = DB()
    M.supabase = db
    db.fail[("break_sessions", "insert")] = 1
    await M.supabase_open_break("MOMO", "กินข้าว", TS)
    check("retry insert once", len(db.tables["break_sessions"]), 1)

    # 6) รีสตาร์ท: พักค้างเกิน 12 ชม. ไม่ถูกนับ + แจ้งห้องสถานะ · พักปกติยังนับ
    db = DB()
    M.supabase = db
    now = M.get_thai_time()
    bd = M.get_break_date_from_time(now)
    prev = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    db.tables["break_logs"] = [
        {"id": 1, "staff_name": "OLD", "break_date": prev, "break_reason": "กินข้าว",
         "break_start": (now - timedelta(hours=24)).isoformat(), "break_end": None, "chat_id": ""},
        {"id": 2, "staff_name": "NEW", "break_date": bd, "break_reason": "กินข้าว",
         "break_start": (now - timedelta(minutes=10)).isoformat(), "break_end": None, "chat_id": ""},
    ]
    M.TID_BY_NAME.clear()
    M.TID_BY_NAME.update({"OLD": "111", "NEW": "222"})
    M._currently_out.clear()
    M.OUT_INFO.clear()
    await M.supabase_restore_open_breaks()
    await real_sleep(0.05)
    check("stale not out", "111" in M._currently_out or "111" in M.OUT_INFO, False)
    check("recent still out", "222" in M._currently_out and "222" in M.OUT_INFO, True)
    check("stale status", len(status_msgs) == 1 and "OLD" in status_msgs[0], True)
    oldest = min(i["start"] for i in M.OUT_INFO.values())
    check("replay window not dragged back", (now - oldest) < timedelta(hours=1), True)


asyncio.run(flow())


# ---------------- เก็บตกหลังรีสตาร์ท: อ่านใหม่ → เก่า ไม่ทิ้งข้อความล่าสุด ----------------
from datetime import datetime, timezone  # noqa: E402


class Msg:
    def __init__(self, i, dt):
        self.id, self.date, self.text = i, dt, f"m{i}"


class TG:
    def __init__(self, msgs):
        self.msgs = msgs                 # เก่า → ใหม่

    async def get_input_entity(self, cand):
        return "ENT"

    async def get_dialogs(self, limit=0):
        return []

    async def iter_messages(self, entity, limit=None, **kw):
        for m in list(reversed(self.msgs))[:limit]:   # Telethon ปกติ = ใหม่ → เก่า
            yield m


async def replay_case(n_msgs, minutes_back):
    global status_msgs
    status_msgs = []
    now = datetime.now(timezone.utc)
    since = now - timedelta(minutes=minutes_back)
    db = DB()
    db.tables["settings"] = [{"key": M.TG_LAST_SEEN_KEY, "value": since.isoformat()}]
    M.supabase = db
    M.OUT_INFO.clear()
    M.GROUPS_BY_CHAT.clear()
    M.GROUPS_BY_CHAT["1001"] = {"name": "กลุ่มเช็คอิน"}
    M.SHIFT_CHAT_IDS.discard("1001")
    # ข้อความเรียงทุก 1 วิ จบที่ "ตอนนี้" · 5 ข้อความแรกเก่ากว่า since
    msgs = [Msg(i, now - timedelta(seconds=n_msgs - i)) for i in range(n_msgs)]
    got = []

    async def fake_handle(chat_id, gname, text, replay=False, msg_dt=None):
        got.append((msg_dt, text))
        return False
    orig = M.handle_group_text
    M.handle_group_text = fake_handle
    try:
        await M.replay_missed_telegram(TG(msgs))
    finally:
        M.handle_group_text = orig
    return got, msgs, since


async def replay_flow():
    # ช่วงสั้น: ได้ทุกข้อความหลัง since เรียงเก่า → ใหม่ หยุดที่ since
    got, msgs, since = await replay_case(400, 3)       # 400 ข้อความ ย้อน 3 นาที (180 วิ)
    want = [m for m in msgs if m.date > since]
    check("replay all after since", len(got), len(want))
    check("replay ascending", [g[0] for g in got] == sorted(g[0] for g in got), True)
    check("replay includes newest", got[-1][1], msgs[-1].text)
    check("replay no truncation note", any("อ่านเฉพาะล่าสุด" in x for x in status_msgs), False)
    # เกินเพดาน: ต้องได้ข้อความล่าสุด ไม่ใช่เก่าสุด + แจ้งเตือน
    old_cap = M.REPLAY_MAX_PER_GROUP
    M.REPLAY_MAX_PER_GROUP = 300
    try:
        got, msgs, since = await replay_case(1000, 60)  # 1000 ข้อความใน 16 นาที > เพดาน 300
    finally:
        M.REPLAY_MAX_PER_GROUP = old_cap
    check("cap keeps newest", got[-1][1], msgs[-1].text)
    check("cap size", len(got), 300)
    check("cap note", any("อ่านเฉพาะล่าสุด" in x and "กลุ่มเช็คอิน" in x for x in status_msgs), True)


asyncio.run(replay_flow())


# ---------------- เก็บตก "กลับที่นั่ง" ที่บอทเช็คอินตอบว่าไม่มีกิจกรรม (เคสจริง 29/12) ----------------
async def failed_return_case(press_min, text="❌ กลับที่นั่ง ไม่สามารถทำได้ ไม่มีกิจกรรม\nรหัสผู้ใช้：222", replay=True):
    """เริ่มพัก 20 นาทีที่แล้ว · press_min = กดกลับกี่นาทีหลังเริ่มพัก → (break_end ของ 2 ตาราง, ยังพักอยู่ไหม, เวลาที่แจ้ง)"""
    db = DB()
    M.supabase = db
    start = M.get_thai_time().replace(microsecond=0) - timedelta(minutes=20)
    M.EMPLOYEES["222"] = {"name": "NEW", "discord_id": "9"}
    M._currently_out.clear()
    M.OUT_INFO.clear()
    M._currently_out["222"] = "1001"
    M.OUT_INFO["222"] = {"name": "NEW", "start": start}
    for t in M.BREAK_TABLES:
        db.tables[t] = [{"id": 1, "staff_name": "NEW", "break_date": M.get_break_date_from_time(start),
                         "break_start": start.isoformat(), "break_end": None}]
    sent = []

    async def notify(*a):
        sent.append(a[5])
        return True, "x"
    M.discord_bot.send_notification = notify
    pressed = start + timedelta(minutes=press_min)
    await M.handle_group_text("1001", "g", text, replay=replay, msg_dt=pressed.astimezone(timezone.utc))
    return [db.tables[t][0]["break_end"] for t in M.BREAK_TABLES], "222" in M._currently_out, sent, pressed


async def failed_return_flow():
    M.SHIFT_CHAT_IDS.discard("1001")
    ends, out, sent, _ = await failed_return_case(-1)
    check("old failed return keeps new break open", (ends, out, sent), ([None, None], True, []))
    ends, out, sent, _ = await failed_return_case(0)
    check("same second keeps break open", (ends, out), ([None, None], True))
    ends, out, sent, pressed = await failed_return_case(5)
    check("late failed return uses pressed time", ends, [pressed.isoformat()] * 2)
    check("late failed return clears state", (out, sent), (False, [M._tg_stamp(pressed)]))
    ends, out, sent, _ = await failed_return_case(20, replay=False)
    check("live failed return closes now", (None in ends, out, sent), (False, False, [None]))
    # กลับสำเร็จตามปกติ ต้องได้ผลเหมือนเดิม
    ok = "✅ ลงทะเบียนสำหรับ กลับที่นั่ง สำเร็จ\nรหัสผู้ใช้：222"
    ends, out, _, _ = await failed_return_case(-1, ok)
    check("old normal return ignored", (ends, out), ([None, None], True))
    ends, out, _, pressed = await failed_return_case(5, ok)
    check("normal return uses pressed time", (ends, out), ([pressed.isoformat()] * 2, False))


asyncio.run(failed_return_flow())

print(f"{passed} pass / {failed} fail")
sys.exit(1 if failed else 0)
