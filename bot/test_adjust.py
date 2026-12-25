"""เทส 💰 ปรับยอดเข้าบริษัท (รัน: python bot/test_adjust.py) — ฐานข้อมูล/Telegram/Discord จำลองทั้งหมด"""
import asyncio
import os
import sys
import types
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
import adjust as A  # noqa: E402
import nick  # noqa: E402

ok = fail = 0


def check(name, got, want):
    global ok, fail
    if got == want:
        ok += 1
    else:
        fail += 1
        print(f"FAIL {name}:\n   got  {got!r}\n   want {want!r}")


# ================================================================ ฟังก์ชันล้วน
R = A.build_ref_re(A.parse_prefixes('["BD","MKD"]'))
check("BD real", A.extract_refs("50061740142986\nBD20261218172345mI4Pf", R), [("BD20261218172345mI4Pf", "BD")])
check("MKD real", A.extract_refs("➤单号:MKD2026112409260016577140\n您可以", R), [("MKD2026112409260016577140", "MKD")])
check("BD alone", A.extract_refs("BD", R), [])
check("BD short", A.extract_refs("BD1234567", R), [])
check("BD space", A.extract_refs("BD 20261218172345", R), [])
check("inside word", A.extract_refs("XBD20261218172345", R), [])
check("lowercase prefix", A.extract_refs("bd20261218172345mI4Pf", R), [])
check("two refs + dup", A.extract_refs("BD20261218172345aa MKD2026112409260016577140 BD20261218172345aa", R),
      [("BD20261218172345aa", "BD"), ("MKD2026112409260016577140", "MKD")])
check("thai around", A.extract_refs("เลขBD20261218172345mI4Pfครับ", R), [("BD20261218172345mI4Pf", "BD")])
check("prefix list order", A.parse_prefixes(["BD", "MKD", " ", "BD", "A B"]), ["MKD", "BD"])
check("prefix bad json", A.parse_prefixes("{x"), [])
R2 = A.build_ref_re(A.parse_prefixes(["NEW9"]))
check("custom prefix", A.extract_refs("NEW9ABCDEFGH12 BD20261218172345mI4Pf", R2), [("NEW9ABCDEFGH12", "NEW9")])
check("no prefixes", A.extract_refs("BD20261218172345mI4Pf", A.build_ref_re([])), [])

check("order zh", A.extract_order_no("商户订单号：1711801951011\n订单 修改金额", ["MKD1"]), "1711801951011")
check("order th/en", A.extract_order_no("หมายเลขคำสั่งซื้อ/Order ID/订单号：\nT88N883OK2834289037005536 N20"), "T88N883OK2834289037005536")
check("order none", A.extract_order_no("BD20261218172345mI4Pf"), None)

check("link supergroup", A.tg_link("-1001234567890", 55), "https://t.me/c/1234567890/55")
check("link basic group", A.tg_link("-123456", 55), None)
check("peer from core", A.peer_id("1234567890", "1234567890"), -1001234567890)
check("peer keep -100", A.peer_id("-1001234567890", "1234567890"), -1001234567890)
check("peer basic", A.peer_id("-4567", "4567"), -4567)

rows = [{"id": 1, "ref": "BD123AAAAAAAA"}]
check("plan change", A.plan_edit(rows, ["BD456AAAAAAAA"]), ([(rows[0], "BD456AAAAAAAA")], [], []))
check("plan gone", A.plan_edit(rows, []), ([], [rows[0]], []))
check("plan add", A.plan_edit(rows, ["BD123AAAAAAAA", "BD789AAAAAAAA"]), ([], [], ["BD789AAAAAAAA"]))
check("plan same", A.plan_edit(rows, ["BD123AAAAAAAA"]), ([], [], []))

NOW = "2026-12-18T10:00:00+00:00"
p = A.edit_patch({"ref": "BD1", "status": "pending"}, "BD2", NOW)
check("edit pending", (p["ref"], p["edited"], p["edited_from"], p["edited_after"], "status" in p), ("BD2", True, "BD1", None, False))
p = A.edit_patch({"ref": "BD1", "status": "checked", "checked_by": "X"}, "BD2", NOW)
check("edit checked → pending", (p["status"], p["checked_by"], p["edited_after"]), ("pending", None, "checked"))
p = A.edit_patch({"ref": "BD1", "status": "assigned"}, "BD2", NOW)
check("edit assigned keeps", ("status" in p, p["edited_after"]), (False, "assigned"))
p = A.edit_patch({"ref": "BD2", "status": "pending", "edited": True, "edited_from": "BD1"}, "BD1", NOW)
check("edit back to original", (p["ref"], p["edited"], p["edited_from"]), ("BD1", False, None))
p = A.edit_patch({"ref": "BD1", "status": "pending"}, None, NOW)
check("edit gone keeps ref", ("ref" in p, p["edited"], p["edited_from"]), (False, True, "BD1"))

TH = A.TH_TZ
sh = {"id": "กะเช้า", "open": 480, "close": 1200, "night": False}
check("remind window in", A.shift_end_near(sh, datetime(2026, 12, 18, 19, 52, tzinfo=TH)), datetime(2026, 12, 18, 20, 0, tzinfo=TH))
check("remind window before", A.shift_end_near(sh, datetime(2026, 12, 18, 19, 49, tzinfo=TH)), None)
check("remind window after", A.shift_end_near(sh, datetime(2026, 12, 18, 20, 0, tzinfo=TH)), None)
nt = {"id": "กะดึก", "open": 1200, "close": 480, "night": True}
check("night remind", A.shift_end_near(nt, datetime(2026, 12, 19, 7, 55, tzinfo=TH)), datetime(2026, 12, 19, 8, 0, tzinfo=TH))
mid = {"id": "x", "open": 600, "close": 0, "night": False}
check("midnight close", A.shift_end_near(mid, datetime(2026, 12, 18, 23, 55, tzinfo=TH)), datetime(2026, 12, 19, 0, 0, tzinfo=TH))

c = [{"did": "1", "name": "B"}, {"did": "2", "name": "A"}]
check("rr first by name", A.pick_person(c, {})["did"], "2")
check("rr next", A.pick_person(c, {"2": 5.0})["did"], "1")
check("rr none", A.pick_person([], {}), None)


# ================================================================ ฐานข้อมูลจำลอง
class Res:
    def __init__(self, data):
        self.data = data


class Q:
    def __init__(self, db, table):
        self.db, self.t, self.f, self.op, self.payload = db, table, [], "select", None
        self.kw, self._order, self._limit = {}, None, None

    def select(self, *_):
        return self

    def eq(self, k, v):
        self.f.append(lambda r: r.get(k) == v); return self

    def in_(self, k, vs):
        vs = list(vs); self.f.append(lambda r: r.get(k) in vs); return self

    def gte(self, k, v):
        self.f.append(lambda r: (r.get(k) or "") >= v); return self

    def lt(self, k, v):
        self.f.append(lambda r: (r.get(k) or "") < v); return self

    @property
    def not_(self):
        q = self

        class N:
            def is_(self, k, v):
                q.f.append(lambda r: r.get(k) is not None); return q
        return N()

    def order(self, k, desc=False):
        self._order = k; return self

    def limit(self, n):
        self._limit = n; return self

    def update(self, patch):
        self.op, self.payload = "update", patch; return self

    def delete(self):
        self.op = "delete"; return self

    def upsert(self, rows, **kw):
        self.op, self.payload, self.kw = "upsert", rows, kw; return self

    def execute(self):
        rows = self.db.tables.setdefault(self.t, [])
        if self.op == "upsert":
            keys = (self.kw.get("on_conflict") or "ref").split(",")
            for r in (self.payload if isinstance(self.payload, list) else [self.payload]):
                if any(all(x.get(k) == r.get(k) for k in keys) for x in rows):
                    continue
                self.db.seq += 1
                base = {"deleted": False} if self.t == "adjust_dest_seen" else {
                    "status": "pending", "edited": False, "deleted": False, "image_expired": False,
                    "edited_from": None, "edited_after": None, "assign_to": None, "assign_note": None}
                rows.append({"id": self.db.seq, **base, **r})
            return Res([])
        hit = [r for r in rows if all(f(r) for f in self.f)]
        if self.op == "delete":
            if self.db.fail_delete:
                raise RuntimeError("delete failed")
            rows[:] = [r for r in rows if r not in hit]
            return Res(hit)
        if self.op == "update":
            for r in hit:
                if "ref" in self.payload and any(x["ref"] == self.payload["ref"] and x is not r for x in rows):
                    raise RuntimeError("duplicate ref")
                r.update(self.payload)
            return Res(hit)
        if self._order:
            hit = sorted(hit, key=lambda r: (r.get(self._order) is None, r.get(self._order)))
        if self._limit:
            hit = hit[: self._limit]
        return Res([dict(r) for r in hit])


class Bucket:
    def __init__(self, db):
        self.db = db

    def upload(self, path, data, opts):
        self.db.files[path] = data

    def get_public_url(self, path):
        return f"https://cdn/{path}"

    def remove(self, paths):
        for x in paths:
            self.db.files.pop(x, None)


class DB:
    def __init__(self):
        self.tables, self.files, self.seq = {}, {}, 0
        self.fail_delete = False
        self.storage = types.SimpleNamespace(from_=lambda b: Bucket(self))

    def from_(self, t):
        return Q(self, t)


# ================================================================ Telegram / Discord จำลอง
class Msg:
    def __init__(self, mid, text, photo=False, date=None, sender="RC-Ruby"):
        self.id, self.message, self.photo, self.document = mid, text, (object() if photo else None), None
        self.date = date or datetime.now(timezone.utc)
        self._sender = sender

    async def get_sender(self):
        return types.SimpleNamespace(first_name=self._sender, last_name=None, id=777)


class TG:
    async def download_media(self, msg, file=bytes):
        return b"\x89PNGfake"


class Sent:
    _n = 1000

    def __init__(self, ch, text, embed):
        Sent._n += 1
        self.id, self.channel, self.content, self.embed, self.replies = Sent._n, ch, text, embed, []

    async def reply(self, text, **kw):
        self.replies.append(text)
        return await self.channel.send(text)

    async def edit(self, content=None, **kw):
        self.content, self.edits = content, getattr(self, "edits", 0) + 1

    async def delete(self):
        self.deleted = True
        self.channel._msgs.pop(self.id, None)

    async def add_reaction(self, e):
        self.reactions = getattr(self, "reactions", []) + [e]


class Ch:
    def __init__(self, cid, name):
        self.id, self.name, self.sent, self._msgs = cid, name, [], {}

    async def send(self, text, embed=None, **kw):
        m = Sent(self, text, embed)
        self.sent.append(m)
        self._msgs[m.id] = m
        return m

    async def fetch_message(self, mid):
        if mid not in self._msgs:
            raise LookupError("Unknown Message")
        return self._msgs[mid]

    def live(self):
        return [m for m in self.sent if not getattr(m, "deleted", False)]


class Member:
    def __init__(self, did, ch, stream=True):
        self.id, self.display_name = int(did), f"m{did}"
        self.mention = f"<@{did}>"
        self.voice = types.SimpleNamespace(channel=ch, self_stream=stream) if ch else None


class Guild:
    def __init__(self, members):
        self.m = {m.id: m for m in members}

    def get_member(self, uid):
        return self.m.get(uid)


ROOM1, ROOM2, EAT = Ch(11, "Jun88-1"), Ch(12, "Jun88-2"), Ch(99, "กินข้าว")
TODAY = {"1": ["Jun88"], "2": ["Jun88"], "3": ["Jun88"], "4": ["MK8"], "5": ["Jun88"]}
EMP = {"t1": {"discord_id": "1", "name": "KAI", "allowed_shift": "กะเช้า"},
       "t2": {"discord_id": "2", "name": "BEE", "allowed_shift": "กะกลาง"},
       "t3": {"discord_id": "3", "name": "EAT", "allowed_shift": "กะเช้า"},
       "t4": {"discord_id": "4", "name": "MKER", "allowed_shift": "กะเช้า"},
       "t5": {"discord_id": "5", "name": "NOSTREAM", "allowed_shift": "กะเช้า"}}
NAMES = {e["discord_id"]: e["name"] for e in EMP.values()}
ON_BREAK = set()


def make(db, members):
    bot = types.SimpleNamespace(guilds=[Guild(members)], get_channel=lambda cid: {11: ROOM1, 12: ROOM2, 99: EAT}.get(cid))
    norm = lambda v: (lambda s: s[3:] if s.startswith("100") and len(s) > 10 else s)(str(v or "").lstrip("-"))
    ar = A.AdjustRefs(bot, db, lambda: TG(), norm, get_today_web=lambda: TODAY, get_employees=lambda: EMP,
                      is_on_break=lambda d: d in ON_BREAK, is_destination=lambda cid: cid == 99,
                      staff_name=lambda d: NAMES.get(str(d)))
    ar.groups = {"1234567890": {"web": "Jun88", "name": "Jun88-88OK", "raw": "-1001234567890"},
                 "555": {"web": "MK8", "name": "MK8 basic", "raw": "-555"}}
    ar.dests = {"8880000001": {"web": "Jun88", "name": "Jun88 ทำรายการ", "raw": "-1008880000001"},
                "8880000002": {"web": "Jun88", "name": "Jun88 ทำรายการ 2", "raw": "-1008880000002"},
                "8880000003": {"web": "MK8", "name": "MK8 ทำรายการ", "raw": "-1008880000003"}}
    ar.prefixes = ["MKD", "BD"]
    ar.ref_re = A.build_ref_re(ar.prefixes)
    ar.config_loaded = True
    return ar


async def scenario():
    db = DB()
    m1 = Member("1", ROOM1)
    m2 = Member("2", ROOM2)
    m3 = Member("3", EAT)              # อยู่ห้องกินข้าว
    m5 = Member("5", ROOM1, stream=False)
    ar = make(db, [m1, m2, m3, m5])
    refs = lambda: {r["ref"]: r for r in db.tables.get("adjust_refs", [])}

    # --- ข้อความใหม่ ---
    n = await ar.on_new_message(Msg(10, "50061740142986\nBD20261218172345mI4Pf", photo=True), -1001234567890)
    r = refs()["BD20261218172345mI4Pf"]
    check("new saved", (n, r["web"], r["chat_id"], r["message_id"], r["msg_link"], r["sender_name"]),
          (1, "Jun88", "1234567890", 10, "https://t.me/c/1234567890/10", "RC-Ruby"))
    check("image stored", (r["image_url"] or "").startswith("https://cdn/") and r["image_path"] in db.files, True)
    # เลขต้องถูกบันทึกก่อนอัปโหลดรูป (ขึ้นใน K36 ทันที รูปตามมาทีหลัง)
    orig_up = ar._upload_image
    seen_at_upload = {}
    async def spy(msg, chat_id):
        seen_at_upload["row"] = dict(refs().get("BD20261218172345FAST") or {}) or None
        return await orig_up(msg, chat_id)
    ar._upload_image = spy
    await ar.on_new_message(Msg(9, "BD20261218172345FAST", photo=True), -1001234567890)
    ar._upload_image = orig_up
    check("saved before image upload, image added after", (seen_at_upload["row"] is not None, (seen_at_upload["row"] or {}).get("image_url"), bool(refs()["BD20261218172345FAST"]["image_url"])), (True, None, True))
    check("dup ignored", await ar.on_new_message(Msg(11, "ส่งซ้ำ BD20261218172345mI4Pf"), -1001234567890), 0)
    await ar.on_new_message(Msg(12, "商户订单号：1711801951011\n➤单号:MKD2026112409260016577140"), -1001234567890)
    r = refs()["MKD2026112409260016577140"]
    check("mkd no image + order", (r.get("image_url"), r["order_no"]), (None, "1711801951011"))
    check("other group ignored", await ar.on_new_message(Msg(13, "BD20261218172345XXXX"), -100999), 0)
    check("no ref ignored", await ar.on_new_message(Msg(14, "สวัสดี BD"), -1001234567890), 0)
    await ar.on_new_message(Msg(15, "BD99990000000001"), -555)
    check("basic group no link", refs()["BD99990000000001"]["msg_link"], None)

    # --- แก้ไข: ตอนรอตรวจ ---
    await ar.on_new_message(Msg(20, "BD12300000000000"), -1001234567890)
    await ar.on_edited_message(Msg(20, "BD45600000000000"), -1001234567890)
    rs = refs()
    check("edit pending", ("BD12300000000000" in rs, rs["BD45600000000000"]["edited_from"], rs["BD45600000000000"]["status"]),
          (False, "BD12300000000000", "pending"))
    # --- แก้หลังตรวจสอบแล้ว ---
    db.from_("adjust_refs").update({"status": "checked", "checked_by": "ADMIN"}).eq("ref", "BD45600000000000").execute()
    await ar.on_edited_message(Msg(20, "BD78900000000000"), -1001234567890)
    r = refs()["BD78900000000000"]
    check("edit after checked", (r["status"], r["checked_by"], r["edited_from"], r["edited_after"]),
          ("pending", None, "BD12300000000000", "checked"))
    # --- แก้จนไม่มีเลข ---
    await ar.on_edited_message(Msg(20, "ส่งผิดครับ"), -1001234567890)
    r = refs()["BD78900000000000"]
    check("edit no number", (r["edited"], r["text"]), (True, "ส่งผิดครับ"))
    # --- แก้ข้อความที่เดิมไม่มีเลข → มีเลข ---
    await ar.on_edited_message(Msg(30, "ลืมใส่ BD31300000000000"), -1001234567890)
    check("edit adds new", "BD31300000000000" in refs(), True)

    # --- ลบ ---
    await ar.on_deleted(-1001234567890, [12])
    check("deleted flagged", refs()["MKD2026112409260016577140"]["deleted"], True)
    await ar.on_deleted(None, [15])                 # กลุ่มธรรมดา Telegram ไม่บอก chat
    check("deleted basic group", refs()["BD99990000000001"]["deleted"], True)

    # --- มอบหมาย: หาคนว่าง ---
    db.from_("adjust_refs").update({"status": "assign", "assign_by": "ADMIN"}).eq("ref", "BD20261218172345mI4Pf").execute()
    await ar.process_assignments()
    r = refs()["BD20261218172345mI4Pf"]
    first = r["assigned_to"]
    check("assigned to streaming person", (r["status"], first in ("1", "2"), r["assigned_name"] in ("KAI", "BEE")), ("assigned", True, True))
    room = ROOM1 if first == "1" else ROOM2
    sent = room.sent[-1]
    check("message in their room + tag + image", (f"<@{first}>" in sent.content, "BD20261218172345mI4Pf" in sent.content,
                                                 sent.embed is not None), (True, True, True))
    check("not sent to eat/no-stream", (EAT.sent, any("<@5>" in s.content for s in ROOM1.sent)), ([], False))
    # ครั้งถัดไป → วนให้อีกคน
    db.from_("adjust_refs").update({"status": "assign"}).eq("ref", "BD31300000000000").execute()
    await ar.process_assignments()
    check("round robin", refs()["BD31300000000000"]["assigned_to"] != first, True)

    # --- แก้หลังมอบหมายแล้ว → แจ้งคนเดิม ---
    await ar.on_edited_message(Msg(10, "50061740142986\nBD20261218172345NEWW"), -1001234567890)
    r = refs()["BD20261218172345NEWW"]
    check("edit after assigned keeps status", (r["status"], r["edited_after"]), ("assigned", "assigned"))
    check("5: original assignment edited (old struck → new), no new message",
          (sent.content.count("~~`BD20261218172345mI4Pf`~~ → `BD20261218172345NEWW`"), f"<@{first}>" in sent.content, sent.replies, sent.embed is not None),
          (1, True, [], True))
    await ar.on_edited_message(Msg(10, "50061740142986\nBD20261218172345NEW2"), -1001234567890)
    check("5: edited twice → still one message, struck = original", (sent.content.count("~~`BD20261218172345mI4Pf`~~ → `BD20261218172345NEW2`"), sent.replies), (1, []))
    await ar.on_edited_message(Msg(10, "50061740142986\nBD20261218172345NEWW"), -1001234567890)

    # --- ไม่มีคนว่าง → รอคนว่าง แล้วส่งเมื่อว่าง ---
    ON_BREAK.update({"1", "2"})
    db.from_("adjust_refs").update({"status": "assign"}).eq("ref", "BD78900000000000").execute()
    await ar.process_assignments()
    r = refs()["BD78900000000000"]
    check("waiting when nobody free", (r["status"], "ยังไม่มีคนว่าง" in (r["assign_note"] or "")), ("waiting", True))
    ON_BREAK.clear()
    await ar.process_assignments()                  # ยังไม่ครบ 1 นาที → ยังไม่ลองใหม่
    check("waits a minute before retry", refs()["BD78900000000000"]["status"], "waiting")
    ar._wait_tried.clear()
    await ar.process_assignments()
    check("sent when free", refs()["BD78900000000000"]["status"], "assigned")

    # --- ไม่มีใครดูแลเว็บนี้ในกะ ---
    await ar.on_new_message(Msg(40, "BD40000000000000"), -555)          # เว็บ MK8 → คน 4 ไม่อยู่ห้อง
    db.from_("adjust_refs").update({"status": "assign"}).eq("ref", "BD40000000000000").execute()
    await ar.process_assignments()
    check("waiting no one in room", refs()["BD40000000000000"]["status"], "waiting")

    # --- เลือกคนเอง ---
    await ar.on_new_message(Msg(41, "BD41000000000000"), -1001234567890)
    db.from_("adjust_refs").update({"status": "assign", "assign_to": "5"}).eq("ref", "BD41000000000000").execute()
    await ar.process_assignments()
    r = refs()["BD41000000000000"]
    check("manual pick ignores stream rule", (r["status"], r["assigned_to"]), ("assigned", "5"))

    # --- ข้อความถูกลบ → ไม่มอบหมาย ---
    await ar.on_new_message(Msg(42, "BD42000000000000"), -1001234567890)
    db.from_("adjust_refs").update({"status": "assign", "deleted": True}).eq("ref", "BD42000000000000").execute()
    await ar.process_assignments()
    check("deleted not assigned", refs()["BD42000000000000"]["status"], "assign")

    # --- เตือนก่อนเลิกกะ ---
    nick.REG = nick.load_registry({"shifts": '[{"id":"กะเช้า","label":"กะเช้า","order":1},{"id":"กะดึก","order":3}]',
                                  "open_time_เช้า": "08:00", "close_time_เช้า": "20:00",
                                  "open_time_ดึก": "20:00", "close_time_ดึก": "08:00"})
    await ar.on_new_message(Msg(50, "BD50000000000000"), -1001234567890)
    await ar.on_new_message(Msg(51, "BD51000000000000"), -1001234567890)
    # ===== 7: ก่อนเลิกกะ 10 นาที → มอบหมายงานอัตโนมัติ (ให้คนกะที่กำลังจะเลิกก่อน) =====
    seen_ids = {m.id for m in ROOM1.sent + ROOM2.sent}
    new_msgs = lambda: [m.content for m in ROOM1.sent + ROOM2.sent if m.id not in seen_ids]
    t45, t51 = datetime(2026, 12, 18, 19, 45, tzinfo=TH), datetime(2026, 12, 18, 19, 51, tzinfo=TH)
    check("7: ending shift", (ar.ending_shift(t45), ar.ending_shift(t51), ar.ending_shift(datetime(2026, 12, 19, 7, 55, tzinfo=TH))), (None, "กะเช้า", "กะดึก"))
    check("7: nothing 15 min before", (await ar.remind_tick(t45), refs()["BD50000000000000"]["status"]), (0, "pending"))
    pend = [x["ref"] for x in db.tables["adjust_refs"] if x["status"] == "pending" and not x.get("deleted")]
    n = await ar.remind_tick(t51)
    check("7: all pending → assign (by bot)", (n, all(refs()[x]["status"] == "assign" and refs()[x]["assign_by"] == A.SHIFT_END_BY for x in pend)), (len(pend), True))
    ar._rr_last.clear(); ar._rr_last["1"] = 1e12                   # KAI เพิ่งได้งาน → ปกติจะไม่ได้ก่อน
    await ar.process_assignments(t51)
    r50 = refs()["BD50000000000000"]
    check("7: one message per number, ending shift first (KAI กะเช้า over BEE กะกลาง)",
          (r50["status"], r50["assigned_to"], len([m for m in new_msgs() if "BD50000000000000" in m]), len([m for m in new_msgs() if "BD51000000000000" in m])),
          ("assigned", "1", 1, 1))
    check("7: no reminder-style message anymore", any("อีกไม่ถึง" in m for m in new_msgs()), False)
    # เลขเข้ามาใหม่ระหว่าง 19:50–20:00 → มอบหมายทันที
    await ar.on_new_message(Msg(52, "BD52000000000000"), -1001234567890)
    await ar.remind_tick(datetime(2026, 12, 18, 19, 58, tzinfo=TH))
    await ar.process_assignments(datetime(2026, 12, 18, 19, 58, tzinfo=TH))
    check("7: new number in window → assigned", refs()["BD52000000000000"]["status"], "assigned")
    # หลังเลิกกะ → ไม่มอบหมายอัตโนมัติแล้ว
    await ar.on_new_message(Msg(53, "BD53000000000000"), -1001234567890)
    check("7: after shift end → stays pending", (await ar.remind_tick(datetime(2026, 12, 18, 20, 1, tzinfo=TH)), refs()["BD53000000000000"]["status"]), (0, "pending"))
    # คนกะที่จะเลิกไม่ว่าง → ให้คนอีกกะแทน
    await ar.on_new_message(Msg(54, "BD54000000000000"), -1001234567890)
    ON_BREAK.add("1")
    await ar.remind_tick(t51); await ar.process_assignments(t51)
    check("7: ending shift busy → other shift", (refs()["BD54000000000000"]["status"], refs()["BD54000000000000"]["assigned_to"]), ("assigned", "2"))
    ON_BREAK.clear()
    # ข้อความถูกลบ / ตรวจสอบแล้ว → ไม่มอบหมาย
    db.from_("adjust_refs").update({"status": "pending", "deleted": True}).eq("ref", "BD53000000000000").execute()
    await ar.remind_tick(t51)
    check("7: deleted not auto-assigned", refs()["BD53000000000000"]["status"], "pending")

    # --- ลบรูปเก่า ---
    old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    await ar.on_new_message(Msg(60, "BD60000000000000", photo=True, date=datetime.now(timezone.utc) - timedelta(days=8)), -1001234567890)
    r = refs()["BD60000000000000"]
    check("old image exists", r["image_path"] in db.files, True)
    await ar.clean_images()
    r = refs()["BD60000000000000"]
    check("old image removed", (r["image_path"] in db.files, r["image_expired"], r["image_url"], r["msg_time"] < old or True), (False, True, None, True))
    check("new image kept", refs()["BD20261218172345NEWW"]["image_path"] in db.files, True)

    import copy
    async def auto_assigned_at_shift_end(ref):
        """ช่วงก่อนเลิกกะ เลขนี้จะถูกมอบหมายอัตโนมัติไหม (ไม่ทิ้งผลไว้ในข้อมูล)"""
        snap = copy.deepcopy(db.tables["adjust_refs"])
        await ar.remind_tick(datetime(2026, 12, 19, 19, 52, tzinfo=TH))
        hit = refs()[ref]["status"] == "assign"
        db.tables["adjust_refs"][:] = snap
        return hit

    # ================= กลุ่มปลายทาง → ✅ ดำเนินการแล้ว =================
    D1, D2, D3 = -1008880000001, -1008880000002, -1008880000003
    await ar.on_new_message(Msg(70, "BD70000000000000"), -1001234567890)
    await ar.on_new_message(Msg(500, "BD70000000000000", sender="FWD-KAI"), D1)      # Forward เข้าปลายทาง
    r = refs()["BD70000000000000"]
    check("forward → done", (r["status"], r["done_by"], r["done_web"], r["done_link"]),
          ("done", "FWD-KAI", "Jun88", "https://t.me/c/8880000001/500"))
    check("dest message not saved as new ref", len([x for x in db.tables["adjust_refs"] if x["chat_id"] == "8880000001"]), 0)
    # Forward ก่อนที่บอทจะเห็นในกลุ่มต้นทาง
    await ar.on_new_message(Msg(501, "BD71000000000000"), D1)
    check("early forward: nothing yet", "BD71000000000000" in refs(), False)
    await ar.on_new_message(Msg(71, "BD71000000000000"), -1001234567890)
    check("early forward matched", refs()["BD71000000000000"]["status"], "done")
    # มอบหมายแล้ว → Forward → done + ✅ ที่ข้อความใน Discord
    await ar.on_new_message(Msg(72, "BD72000000000000"), -1001234567890)
    db.from_("adjust_refs").update({"status": "assign", "assign_to": None}).eq("ref", "BD72000000000000").execute()
    await ar.process_assignments()
    r = refs()["BD72000000000000"]
    room = ROOM1 if r["assigned_to"] == "1" else ROOM2 if r["assigned_to"] == "2" else ROOM1
    amsg = room._msgs[int(r["assigned_message_id"])]
    await ar.on_new_message(Msg(502, "fwd: BD72000000000000"), D2)
    r72 = refs()["BD72000000000000"]
    check("4: assigned → done → Discord message deleted", (r72["status"], getattr(amsg, "deleted", False), r72["assigned_message_id"], r72["assigned_name"] is not None), ("done", True, None, True))
    # รอคนว่าง → Forward → done (บอทไม่ส่งซ้ำ)
    await ar.on_new_message(Msg(73, "BD73000000000000"), -1001234567890)
    ON_BREAK.update({"1", "2", "5"})
    db.from_("adjust_refs").update({"status": "assign"}).eq("ref", "BD73000000000000").execute()
    await ar.process_assignments()
    check("waiting first", refs()["BD73000000000000"]["status"], "waiting")
    await ar.on_new_message(Msg(503, "BD73000000000000"), D1)
    ON_BREAK.clear(); ar._wait_tried.clear()
    await ar.process_assignments()
    check("waiting → done, not assigned after", (refs()["BD73000000000000"]["status"], refs()["BD73000000000000"].get("assigned_to")), ("done", None))
    # ส่งผิดกลุ่ม (ปลายทางของเว็บอื่น) → ไม่นับว่าดำเนินการ · จดไว้ว่าส่งผิดกลุ่ม
    await ar.on_new_message(Msg(74, "BD74000000000000"), -1001234567890)
    await ar.on_new_message(Msg(504, "BD74000000000000", sender="FWD-WRONG"), D3)
    r = refs()["BD74000000000000"]
    check("wrong group: not done, recorded", (r["status"], r.get("done_web"), r["wrong_web"], r["wrong_by"], r["wrong_link"]),
          ("pending", None, "MK8", "FWD-WRONG", "https://t.me/c/8880000003/504"))
    check("wrong group still auto-assigned before shift end", await auto_assigned_at_shift_end("BD74000000000000"), True)
    # ส่งใหม่ให้ถูกกลุ่ม → ดำเนินการแล้ว + เอาคำเตือนออก
    await ar.on_new_message(Msg(508, "BD74000000000000", sender="FWD-RIGHT"), D2)
    r = refs()["BD74000000000000"]
    check("then right group → done, wrong history kept", (r["status"], r["done_by"], r["done_web"], r["wrong_web"], r["wrong_by"], r["wrong_chat_id"]), ("done", "FWD-RIGHT", "Jun88", "MK8", "FWD-WRONG", "8880000003"))
    # ส่งผิดกลุ่มหลังดำเนินการแล้ว → ไม่กระทบ
    await ar.on_new_message(Msg(509, "BD74000000000000"), D3)
    check("wrong after done ignored", (refs()["BD74000000000000"]["status"], refs()["BD74000000000000"]["wrong_link"]), ("done", "https://t.me/c/8880000003/504"))
    # มอบหมายแล้ว + ส่งผิดกลุ่ม → ยังมอบหมายอยู่ ไม่ติด ✅
    await ar.on_new_message(Msg(76, "BD76000000000000"), -1001234567890)
    db.from_("adjust_refs").update({"status": "assign", "assign_to": None}).eq("ref", "BD76000000000000").execute()
    await ar.process_assignments()
    r = refs()["BD76000000000000"]
    room = ROOM1 if r["assigned_to"] == "1" else ROOM2
    amsg = room._msgs[int(r["assigned_message_id"])]
    await ar.on_new_message(Msg(510, "BD76000000000000"), D3)
    check("assigned + wrong group → still assigned, message kept", (refs()["BD76000000000000"]["status"], getattr(amsg, "deleted", False), refs()["BD76000000000000"]["wrong_web"]), ("assigned", False, "MK8"))
    # ลบข้อความที่ส่งผิดกลุ่ม → เอาคำเตือนออก
    await ar.on_deleted(D3, [510])
    r = refs()["BD76000000000000"]
    check("wrong message deleted → history kept + deleted time", (r["status"], r["wrong_web"], bool(r["wrong_deleted_at"])), ("assigned", "MK8", True))
    await ar.on_deleted(D3, [510])
    check("delete again no change", bool(refs()["BD76000000000000"]["wrong_deleted_at"]), True)
    await ar.on_new_message(Msg(516, "BD76000000000000", sender="AGAIN"), D3)
    r = refs()["BD76000000000000"]
    check("wrong again after delete → new record, not deleted", (r["wrong_by"], r["wrong_deleted_at"]), ("AGAIN", None))
    # ส่งผิด 2 ครั้ง ลบอันล่าสุด → ชี้ไปอันที่ยังอยู่
    await ar.on_new_message(Msg(517, "BD76000000000000", sender="AGAIN2"), D3)
    await ar.on_deleted(D3, [517])
    r = refs()["BD76000000000000"]
    check("two wrong, delete latest → points to remaining", (r["wrong_message_id"], r["wrong_deleted_at"]), (516, None))
    # Forward ก่อนบอทเห็นต้นทาง: มีทั้งผิดและถูก → ดำเนินการแล้ว · มีแต่ผิด → ส่งผิดกลุ่ม
    await ar.on_new_message(Msg(511, "BD77000000000000"), D3)
    await ar.on_new_message(Msg(512, "BD77000000000000", sender="OK"), D1)
    await ar.on_new_message(Msg(77, "BD77000000000000"), -1001234567890)
    check("early wrong+right → done + wrong history", (refs()["BD77000000000000"]["status"], refs()["BD77000000000000"]["done_by"], refs()["BD77000000000000"]["wrong_web"]), ("done", "OK", "MK8"))
    await ar.on_new_message(Msg(513, "BD78000000000000"), D3)
    await ar.on_new_message(Msg(78, "BD78000000000000"), -1001234567890)
    check("early wrong only → pending + wrong", (refs()["BD78000000000000"]["status"], refs()["BD78000000000000"]["wrong_web"]), ("pending", "MK8"))
    # ข้อความที่ถูกกลุ่มถูกลบ แต่ยังมีอันผิดกลุ่มเหลือ → กลับเป็นรอตรวจ (ไม่ชี้ไปอันผิด)
    await ar.on_new_message(Msg(79, "BD79000000000000"), -1001234567890)
    await ar.on_new_message(Msg(514, "BD79000000000000"), D1)
    await ar.on_new_message(Msg(515, "BD79000000000000"), D3)
    await ar.on_deleted(D1, [514])
    check("right deleted, only wrong left → pending", refs()["BD79000000000000"]["status"], "pending")
    # ================= แก้เลขในกลุ่มต้นทางหลังดำเนินการแล้ว =================
    SRC = -1001234567890
    async def src_edit(mid, text):
        await ar.on_edited_message(Msg(mid, text), SRC)
    # A) แก้เป็นเลขที่ยังไม่เคย Forward → กลับเป็นรอตรวจ เก็บข้อมูล Forward เดิมไว้
    await ar.on_new_message(Msg(80, "BD80000000000111"), SRC)
    await ar.on_new_message(Msg(520, "BD80000000000111", sender="KAI"), D1)
    check("A0 forwarded → done", refs()["BD80000000000111"]["status"], "done")
    await src_edit(80, "BD80000000000222")
    r = refs().get("BD80000000000222")
    check("A edit after done, new not forwarded → pending + old forward kept",
          (r and r["status"], r and r["edited_from"], r and r["edited_after"], r and r["done_by"], "BD80000000000111" in refs()),
          ("pending", "BD80000000000111", "done", "KAI", False))
    check("A one row only", len([x for x in db.tables["adjust_refs"] if x["message_id"] == 80]), 1)
    check("A back in shift-end auto-assign", await auto_assigned_at_shift_end("BD80000000000222"), True)
    # B) Forward เลขใหม่ → ดำเนินการแล้ว
    await ar.on_new_message(Msg(521, "BD80000000000222", sender="BEE"), D1)
    r = refs()["BD80000000000222"]
    check("B forward new → done", (r["status"], r["done_by"]), ("done", "BEE"))
    # C) แก้เป็นเลขที่เคย Forward ไว้แล้ว → ดำเนินการแล้วทันที
    await ar.on_new_message(Msg(522, "BD80000000000333", sender="ZED"), D1)       # Forward ไว้ก่อน
    await ar.on_new_message(Msg(81, "BD80000000000444"), SRC)
    await ar.on_new_message(Msg(523, "BD80000000000444"), D1)
    await src_edit(81, "BD80000000000333")
    r = refs()["BD80000000000333"]
    check("C edit to already-forwarded → done", (r["status"], r["done_by"], r["edited_from"]), ("done", "ZED", "BD80000000000444"))
    # D) แก้เป็นเลขใหม่ แล้วแก้กลับเป็นเลขเดิม → ดำเนินการแล้วเหมือนเดิม
    await ar.on_new_message(Msg(82, "BD80000000000555"), SRC)
    await ar.on_new_message(Msg(524, "BD80000000000555", sender="KAI"), D1)
    await src_edit(82, "BD80000000000666")
    check("D1 edited away → pending", refs()["BD80000000000666"]["status"], "pending")
    await src_edit(82, "BD80000000000555")
    r = refs()["BD80000000000555"]
    check("D2 edited back → done, edit flag cleared", (r["status"], r["edited"], r["edited_from"]), ("done", False, None))
    # E) ยังรอตรวจ แก้เป็นเลขที่เคย Forward แล้ว → ดำเนินการแล้ว
    await ar.on_new_message(Msg(525, "BD80000000000777", sender="EARLY"), D1)
    await ar.on_new_message(Msg(83, "BD80000000000888"), SRC)
    await src_edit(83, "BD80000000000777")
    check("E pending → edit to forwarded → done", (refs()["BD80000000000777"]["status"], refs()["BD80000000000777"]["done_by"]), ("done", "EARLY"))
    # F) ดำเนินการแล้ว แก้เป็นเลขที่เคยส่งผิดกลุ่ม → รอตรวจ + ส่งผิดกลุ่ม
    await ar.on_new_message(Msg(526, "BD80000000000999", sender="WRONG"), D3)
    await ar.on_new_message(Msg(84, "BD80000000001000"), SRC)
    await ar.on_new_message(Msg(527, "BD80000000001000"), D1)
    await src_edit(84, "BD80000000000999")
    r = refs()["BD80000000000999"]
    check("F edit to wrong-forwarded → pending + wrong", (r["status"], r["wrong_web"], r["wrong_by"]), ("pending", "MK8", "WRONG"))
    # G) ดำเนินการแล้ว แก้แค่ข้อความรอบๆ (เลขเดิม) → ยังดำเนินการแล้ว
    await ar.on_new_message(Msg(85, "BD80000000001111"), SRC)
    await ar.on_new_message(Msg(528, "BD80000000001111"), D1)
    await src_edit(85, "ยอด 500 BD80000000001111 ครับ")
    r = refs()["BD80000000001111"]
    check("G text-only edit keeps done", (r["status"], r["edited"]), ("done", False))
    # H) มอบหมายแล้ว (ยังไม่ดำเนินการ) แก้เลข → ยังมอบหมายอยู่ (เหมือนเดิม)
    await ar.on_new_message(Msg(86, "BD80000000001222"), SRC)
    db.from_("adjust_refs").update({"status": "assign", "assign_to": None}).eq("ref", "BD80000000001222").execute()
    ON_BREAK.clear(); ar._wait_tried.clear()
    await ar.process_assignments()
    await src_edit(86, "BD80000000001333")
    check("H assigned edit keeps assigned", (refs()["BD80000000001333"]["status"], refs()["BD80000000001333"]["edited_after"]), ("assigned", "assigned"))
    # แก้ข้อความในปลายทางแล้วมีเลข
    await ar.on_new_message(Msg(75, "BD75000000000000"), -1001234567890)
    await ar.on_new_message(Msg(505, "ลืมใส่เลข"), D1)
    await ar.on_edited_message(Msg(505, "BD75000000000000"), D1)
    check("dest edit adds ref → done", refs()["BD75000000000000"]["status"], "done")
    # ลบข้อความปลายทาง (มีอันเดียว) → กลับเป็นรอตรวจ
    await ar.on_deleted(D1, [500])
    r = refs()["BD70000000000000"]
    check("dest deleted → pending", (r["status"], r["done_by"], "ถูกลบ" in (r["assign_note"] or "")), ("pending", None, True))
    # Forward 2 ที่ แล้วลบที่แรก → ยังดำเนินการแล้ว (ชี้ไปอีกอัน)
    await ar.on_new_message(Msg(506, "BD70000000000000"), D1)
    await ar.on_new_message(Msg(507, "BD70000000000000", sender="FWD-2"), D2)
    await ar.on_deleted(D1, [506])
    r = refs()["BD70000000000000"]
    check("dest deleted but other copy → still done", (r["status"], r["done_chat_id"], r["done_by"]), ("done", "8880000002", "FWD-2"))
    # ลบข้อความอื่นในปลายทางที่ไม่เกี่ยว → ไม่กระทบ
    await ar.on_deleted(D1, [999999])
    check("unrelated delete ignored", refs()["BD71000000000000"]["status"], "done")
    # done ไม่ถูกเตือนก่อนเลิกกะ
    check("done not auto-assigned", (await auto_assigned_at_shift_end("BD71000000000000"), await auto_assigned_at_shift_end("BD72000000000000")), (False, False))

    # --- ตั้งค่าโหลดจากฐานข้อมูล ---
    db.tables["adjust_groups"] = [{"web": "Jun88", "chat_id": "-1001234567890", "name": "g1", "active": True, "kind": "source"},
                                  {"web": "MK8", "chat_id": "777", "name": "off", "active": False},
                                  {"web": "Jun88", "chat_id": "-1008880000001", "name": "d1", "active": True, "kind": "dest"},
                                  {"web": "Jun88", "chat_id": "-1008880000002", "name": "d2", "active": True, "kind": "dest"}]
    db.tables["settings"] = [{"key": "adjust_prefixes", "value": '["BD","NEWX"]'}]
    await ar.load_config()
    check("config groups", (list(ar.groups), ar.prefixes), (["1234567890"], ["NEWX", "BD"]))
    check("config dests (many per web)", sorted(ar.dests), ["8880000001", "8880000002"])
    check("is_group covers dest", ar.is_group("8880000002"), True)



class HistTG(TG):
    """Telegram จำลองที่มีประวัติข้อความ (ใหม่ → เก่า) ต่อกลุ่ม"""
    def __init__(self):
        self.hist, self.reads, self.fail = {}, [], set()

    async def iter_messages(self, ent, limit=None, search=None):
        self.reads.append((ent, search) if search else ent)
        if ent in self.fail:
            raise RuntimeError("CHANNEL_PRIVATE")
        got = sorted(self.hist.get(ent, []), key=lambda m: m.date, reverse=True)
        if search:                                     # Telegram ค้นในข้อความ (เหมือนกดค้นในแอป)
            got = [m for m in got if search in (getattr(m, "message", "") or "")]
        for m in got[:limit]:
            yield m

    async def get_messages(self, ent, ids=None):
        have = {m.id: m for m in self.hist.get(ent, [])}
        return [have.get(i) for i in ids]


async def scenario_catchup():
    db = DB()
    tg = HistTG()
    ar = make(db, [Member("1", ROOM1)])
    ar.get_tg_client = lambda: tg
    ar.groups = {"1234567890": {"web": "Jun88", "name": "Jun88-88OK", "raw": "-1001234567890"}}
    ar.dests = {"8880000001": {"web": "Jun88", "name": "d1", "raw": "-1008880000001"}}
    events = []
    ar.status_event = lambda m: events.append(m)
    S, D = -1001234567890, -1008880000001
    since = datetime.now(TH).replace(hour=8, minute=0, second=0, microsecond=0) - timedelta(days=1)
    t = lambda h: since + timedelta(hours=h)
    tg.hist[S] = [Msg(1, "BD10000000000001", date=t(-0.1)),                 # ก่อน 08:00 → ไม่เก็บ
                  Msg(2, "BD10000000000002", date=t(1)),
                  Msg(3, "BD10000000000003", photo=True, date=t(2))]
    tg.hist[D] = [Msg(9, "fwd BD10000000000002", date=t(3), sender="FWD"), Msg(8, "fwd BD10000000000001", date=t(-1))]
    refs = lambda: {r["ref"]: r for r in db.tables.get("adjust_refs", [])}
    settings = db.tables.setdefault("settings", [])

    await ar.check_catchup_request()
    check("no request → nothing read", tg.reads, [])

    settings.append({"key": A.CATCHUP_KEY, "value": since.isoformat()})
    await ar.check_catchup_request(); await ar._catchup_task
    check("request removed (one time)", any(r["key"] == A.CATCHUP_KEY for r in settings), False)
    check("since 08:00 only", sorted(refs()), ["BD10000000000002", "BD10000000000003"])
    check("forwarded → done", (refs()["BD10000000000002"]["status"], refs()["BD10000000000003"]["status"]), ("done", "pending"))
    check("status event", events[-1], f"💰 ย้อนเก็บเลขปรับยอดตั้งแต่ {since.strftime('%d/%m %H:%M')} เสร็จ — อ่าน 3 ข้อความ · เลขใหม่ 2 · ดำเนินการแล้ว 1")
    n = len(tg.reads)
    await ar.check_catchup_request()
    check("no repeat after done", len(tg.reads), n)

    # สั่งซ้ำ → ไม่มีเลขซ้ำ / รูปไม่อัปโหลดซ้ำ
    files = len(db.files)
    settings.append({"key": A.CATCHUP_KEY, "value": since.isoformat()})
    await ar.check_catchup_request(); await ar._catchup_task
    check("rerun: no duplicates, no re-upload", (len(db.tables["adjust_refs"]), len(db.files)), (2, files))

    # เวลาไม่มีโซน = เวลาไทย · เวลาผิด → ลบคำสั่งทิ้ง ไม่ทำ
    settings.append({"key": A.CATCHUP_KEY, "value": "ไม่ใช่เวลา"})
    n = len(tg.reads)
    await ar.check_catchup_request()
    check("bad time: removed, not run", (any(r["key"] == A.CATCHUP_KEY for r in settings), len(tg.reads)), (False, n))
    # ลบคำสั่งไม่ได้ → ไม่ทำ (กันวนทำซ้ำทุก 30 วิ)
    db.fail_delete = True
    settings.append({"key": A.CATCHUP_KEY, "value": since.isoformat()})
    await ar.check_catchup_request()
    check("cannot delete → not run", len(tg.reads), n)
    db.fail_delete = False
    settings[:] = [r for r in settings if r["key"] != A.CATCHUP_KEY]

    # กลุ่มที่บอทไม่ได้อยู่ → ข้าม กลุ่มอื่นยังทำ + บอกในสถานะ
    tg.fail.add(S)
    settings.append({"key": A.CATCHUP_KEY, "value": since.replace(tzinfo=None).isoformat()})
    await ar.check_catchup_request(); await ar._catchup_task
    check("failing group reported, others still read", ("อ่านไม่ได้: Jun88-88OK" in events[-1], tg.reads[-1]), (True, D))


asyncio.run(scenario())
asyncio.run(scenario_catchup())


async def scenario_recheck():
    # Telegram ไม่ส่งแจ้ง "ข้อความถูกลบ" มา → ไล่เช็คเองแล้วเจอ
    db = DB(); tg = HistTG()
    ar = make(db, [Member("1", ROOM1)])
    ar.get_tg_client = lambda: tg
    ar.groups = {"1234567890": {"web": "MK8", "name": "MK8-88OK", "raw": "-1001234567890"}}
    ar.dests = {"8880000001": {"web": "Jun88", "name": "Jun88-ปรับยอด", "raw": "-1008880000001"},
                "8880000003": {"web": "MK8", "name": "MK8-ประสานงาน", "raw": "-1008880000003"}}
    S, DJ, DM = -1001234567890, -1008880000001, -1008880000003
    now = datetime.now(timezone.utc)
    src = Msg(1, "BD202612191422225iMML", date=now); wrong = Msg(98789, "BD202612191422225iMML", sender="WUKONG", date=now)
    right = Msg(712, "BD202612191422225iMML", sender="WUKONG", date=now)
    tg.hist = {S: [src], DJ: [wrong], DM: [right]}
    await ar.on_new_message(src, S); await ar.on_new_message(wrong, DJ); await ar.on_new_message(right, DM)
    ref = lambda: db.tables["adjust_refs"][0]
    check("wrong then right → done + history", (ref()["status"], ref()["wrong_web"], ref()["wrong_deleted_at"]), ("done", "Jun88", None))
    tg.hist[DJ] = []                                   # ลบข้อความที่ส่งผิด (ไม่มีแจ้งมา)
    e, d = await ar.recheck_changes()
    check("recheck finds deleted wrong copy", (d, ref()["status"], ref()["wrong_web"], bool(ref()["wrong_deleted_at"])), (1, "done", "Jun88", True))
    e, d = await ar.recheck_changes()
    check("recheck again: nothing new", d, 0)
    tg.hist[DM] = []                                   # ลบข้อความที่ส่งถูก → กลับเป็นรอตรวจ (ประวัติส่งผิดยังอยู่)
    await ar.recheck_changes()
    check("right copy deleted → pending, history kept", (ref()["status"], ref()["wrong_web"], bool(ref()["wrong_deleted_at"])), ("pending", "Jun88", True))
    src.text = "BD202612191422225iMMX"; src.message = src.text   # แก้ข้อความต้นทาง (ไม่มีแจ้งมา)
    e, d = await ar.recheck_changes()
    check("recheck finds edited source", e, 1)
    # กลุ่มหนึ่งเช็คไม่ได้ (บอทถูกเอาออก) → กลุ่มอื่นยังเช็คต่อ
    src2 = Msg(2, "BD30000000000000", date=now); tg.hist[S].append(src2)
    await ar.on_new_message(src2, S)
    tg.fail_get = {DJ}
    orig_get = HistTG.get_messages
    async def get_or_fail(self_, ent, ids=None):
        if ent in getattr(self_, "fail_get", ()):
            raise RuntimeError("CHANNEL_PRIVATE")
        return await orig_get(self_, ent, ids=ids)
    tg.get_messages = types.MethodType(get_or_fail, tg)
    db.tables["adjust_dest_seen"].append({"id": 999, "ref": "X", "web": "Jun88", "chat_id": "8880000001", "message_id": 5, "deleted": False, "seen_at": now.isoformat()})
    tg.hist[S] = [src]                                 # ลบ src2 (ไม่มีแจ้งมา)
    e, d = await ar.recheck_changes()
    check("one group fails, others still checked", (d >= 1, db.tables["adjust_refs"][-1]["deleted"]), (True, True))
    # Telegram ขอให้ช้าลง → หยุดรอบนี้ ไม่พัง
    class FloodWaitError(Exception):
        seconds = 30
    async def flood(*a, **k):
        raise FloodWaitError()
    tg.get_messages = flood
    check("flood wait → stop round quietly", await ar.recheck_changes(), (0, 0))
    # ตั้งค่าความถี่จากฐานข้อมูล
    check("parse_recheck_min", [A.parse_recheck_min(x) for x in (None, "", "abc", "0", 0, "-5", "1", "5", '"7"', 99999)],
          [10, 10, 10, 0, 0, 0, 2, 5, 7, 1440])
    db.tables["adjust_groups"] = []
    db.tables["settings"] = [{"key": "adjust_prefixes", "value": '["BD"]'}]
    await ar.load_config()
    check("default every 10 min", (ar.recheck_min, ar.prefixes), (10, ["BD"]))
    db.tables["settings"].append({"key": "adjust_recheck_min", "value": "0"})
    await ar.load_config()
    check("0 = off", (ar.recheck_min, ar.prefixes), (0, ["BD"]))
    db.tables["settings"][-1]["value"] = "5"
    await ar.load_config()
    check("set 5 min", ar.recheck_min, 5)


asyncio.run(scenario_recheck())

async def scenario_discord():
    """ข้อความใน Discord ของงาน + แผนก"""
    db = DB()
    ar = make(db, [Member("1", ROOM1), Member("2", ROOM2), Member("4", ROOM1)])
    SRC, D1 = -1001234567890, -1008880000001
    refs = lambda: {r["ref"]: r for r in db.tables.get("adjust_refs", [])}
    ON_BREAK.clear(); ar._rr_last.clear()
    async def assign(ref, to=None):
        db.from_("adjust_refs").update({"status": "assign", "assign_to": to}).eq("ref", ref).execute()
        await ar.process_assignments()
        r = refs()[ref]
        ch = {11: ROOM1, 12: ROOM2}[int(r["assigned_channel_id"])]
        return r, ch._msgs[int(r["assigned_message_id"])]

    # ----- 3: ลบข้อความต้นทางหลังมอบหมาย → แจ้งคนรับงาน (ตอบใต้ข้อความงาน)
    await ar.on_new_message(Msg(100, "BD90000000000001"), SRC)
    r, m = await assign("BD90000000000001")
    did = r["assigned_to"]
    await ar.on_deleted(SRC, [100])
    r = refs()["BD90000000000001"]
    note = m.replies[-1] if m.replies else ""
    check("3: source deleted after assign → tag assignee under task message",
          (r["deleted"], r["status"], f"<@{did}>" in note, "ถูกลบ" in note, "BD90000000000001" in note, bool(r["notice_message_ids"])),
          (True, "assigned", True, True, True, True))
    # ----- 4: ตรวจสอบแล้ว (จาก K36) → ลบข้อความงาน + ข้อความแจ้ง
    notice_ids = [int(x.split(":")[1]) for x in r["notice_message_ids"].split(",")]
    db.from_("adjust_refs").update({"status": "checked"}).eq("ref", "BD90000000000001").execute()
    await ar.cleanup_closed()
    r = refs()["BD90000000000001"]
    allmsgs = {x.id: x for x in ROOM1.sent + ROOM2.sent}
    check("4: checked in K36 → task + notice messages deleted", (getattr(m, "deleted", False), all(getattr(allmsgs[i], "deleted", False) for i in notice_ids), r["assigned_message_id"], r["notice_message_ids"]), (True, True, None, None))
    await ar.cleanup_closed()                           # รอบต่อไปไม่มีอะไรค้าง
    # ลบไม่ได้แล้ว (ลบมือไปแล้ว) → ไม่พัง
    # ----- 3 (ก่อนมอบหมาย): ลบตอนรอตรวจ → ไม่แจ้งใคร
    n_before = len(ROOM1.sent + ROOM2.sent)
    await ar.on_new_message(Msg(101, "BD90000000000002"), SRC)
    await ar.on_deleted(SRC, [101])
    check("3: deleted while pending → no Discord message", len(ROOM1.sent + ROOM2.sent), n_before)

    # ----- 4: มอบหมายใหม่ → ลบข้อความงานเดิม
    await ar.on_new_message(Msg(102, "BD90000000000003"), SRC)
    r1, m1 = await assign("BD90000000000003")
    other = "2" if r1["assigned_to"] == "1" else "1"
    r2, m2 = await assign("BD90000000000003", to=other)
    check("4: reassign → old message deleted, new one kept", (getattr(m1, "deleted", False), getattr(m2, "deleted", False), r2["assigned_to"]), (True, False, other))
    # ----- 5 + 4: แก้เลข (ข้อความงานเดิมถูกแก้) → Forward → ข้อความงานถูกลบ
    await ar.on_edited_message(Msg(102, "BD90000000000033"), SRC)
    check("5: edited → same message edited", (m2.content.count("~~`BD90000000000003`~~ → `BD90000000000033`"), m2.replies), (1, []))
    await ar.on_edited_message(Msg(102, "ลบเลขออก"), SRC)
    check("5: number removed → message says so", "ข้อความต้นทางไม่มีเลขนี้แล้ว" in m2.content, True)
    await ar.on_edited_message(Msg(102, "BD90000000000033"), SRC)
    await ar.on_new_message(Msg(600, "BD90000000000033", sender="FWD"), D1)
    check("4: done → task message deleted", (refs()["BD90000000000033"]["status"], getattr(m2, "deleted", False)), ("done", True))
    # ----- 5: ข้อความงานหาไม่เจอ (ถูกลบมือ) → ส่งใหม่แทน
    await ar.on_new_message(Msg(103, "BD90000000000004"), SRC)
    r, m = await assign("BD90000000000004")
    await m.delete()
    await ar.on_edited_message(Msg(103, "BD90000000000044"), SRC)
    r = refs()["BD90000000000044"]
    ch = {11: ROOM1, 12: ROOM2}[int(r["assigned_channel_id"])]
    nm = ch._msgs.get(int(r["assigned_message_id"]))
    check("5: original gone → new task message with correct number", (nm is not None and nm.id != m.id, nm and "~~`BD90000000000004`~~ → `BD90000000000044`" in nm.content), (True, True))

    # ----- 6: แก้เลขหลังทำรายการแล้ว (เคยมอบหมาย) → แท็กคนเดิม, ข้อความใหม่เป็นข้อความงาน
    await ar.on_new_message(Msg(104, "BD90000000000005"), SRC)
    r, m = await assign("BD90000000000005")
    who = r["assigned_to"]
    await ar.on_new_message(Msg(601, "BD90000000000005", sender="KAI"), D1)
    check("6 pre: done + message deleted", (refs()["BD90000000000005"]["status"], getattr(m, "deleted", False)), ("done", True))
    await ar.on_edited_message(Msg(104, "BD90000000000055"), SRC)
    r = refs()["BD90000000000055"]
    ch = {11: ROOM1, 12: ROOM2}[int(r["assigned_channel_id"])]
    nm = ch._msgs.get(int(r["assigned_message_id"] or 0))
    check("6: edit after done → back to same person, tagged",
          (r["status"], r["assigned_to"], r["edited_after"], r["done_by"], nm is not None and f"<@{who}>" in nm.content,
           nm is not None and "เลขถูกแก้หลังทำรายการแล้ว" in nm.content and "~~`BD90000000000005`~~ → `BD90000000000055`" in nm.content),
          ("assigned", who, "done", "KAI", True, True))
    await ar.on_new_message(Msg(602, "BD90000000000055", sender="KAI2"), D1)
    check("6: forward new → done + that message deleted", (refs()["BD90000000000055"]["status"], getattr(nm, "deleted", False)), ("done", True))
    # 6: เลขใหม่เคย Forward แล้ว → ดำเนินการแล้วเลย ไม่แท็ก
    await ar.on_new_message(Msg(105, "BD90000000000006"), SRC)
    await assign("BD90000000000006")
    await ar.on_new_message(Msg(603, "BD90000000000006"), D1)
    await ar.on_new_message(Msg(604, "BD90000000000066"), D1)
    n_before = len(ROOM1.sent + ROOM2.sent)
    await ar.on_edited_message(Msg(105, "BD90000000000066"), SRC)
    check("6: new already forwarded → done, no tag", (refs()["BD90000000000066"]["status"], len(ROOM1.sent + ROOM2.sent)), ("done", n_before))
    # 6: ไม่เคยมอบหมาย → รอตรวจ (เหมือนเดิม) ไม่แท็ก
    await ar.on_new_message(Msg(106, "BD90000000000007"), SRC)
    await ar.on_new_message(Msg(605, "BD90000000000007"), D1)
    await ar.on_edited_message(Msg(106, "BD90000000000077"), SRC)
    check("6: never assigned → pending, no tag", (refs()["BD90000000000077"]["status"], len(ROOM1.sent + ROOM2.sent)), ("pending", n_before))
    # 6: ส่งหาคนเดิมไม่ได้ (ออกจากห้อง) → มอบหมายอัตโนมัติให้คนว่างแทน
    await ar.on_new_message(Msg(107, "BD90000000000008"), SRC)
    r, m = await assign("BD90000000000008", to="4")
    await ar.on_new_message(Msg(606, "BD90000000000008"), D1)
    saved = ar.bot.get_channel; ar.bot.get_channel = lambda cid: None
    ar.bot.guilds[0].m.pop(4)
    await ar.on_edited_message(Msg(107, "BD90000000000088"), SRC)
    ar.bot.get_channel = saved
    check("6: can't reach old assignee → auto-assign", (refs()["BD90000000000088"]["status"]), ("assign"))
    await ar.process_assignments()
    check("6: then sent to someone available", (refs()["BD90000000000088"]["status"], refs()["BD90000000000088"]["assigned_to"] in ("1", "2")), ("assigned", True))

    # ----- 1: แผนก
    EMP["t1"]["department"] = "AM"; EMP["t2"]["department"] = "OD"; EMP["t3"]["department"] = "FT"; EMP["t5"]["department"] = "AM"
    try:
        check("1: parse_depts", [sorted(A.parse_depts(v)) for v in (None, "", "[]", "x", '["AM"," od ",""]', ["FT"])], [[], [], [], [], ["am", "od"], ["ft"]])
        db.tables["adjust_groups"] = [{"web": "Jun88", "chat_id": "-1001234567890", "name": "src", "active": True, "kind": "source"},
                                      {"web": "Jun88", "chat_id": "-1008880000001", "name": "dst", "active": True, "kind": "dest"}]
        db.tables["settings"] = [{"key": "adjust_depts", "value": '["OD"]'}]
        await ar.load_config()
        check("1: only OD people", (ar.depts, ar.duty_people("Jun88"), sorted(ar.duty_people("Jun88", all_depts=True))), ({"od"}, ["2"], ["1", "2", "3", "5"]))
        await ar.on_new_message(Msg(110, "BD91000000000001"), SRC)
        ar._rr_last.clear(); ar._rr_last["2"] = 1e12              # ถึง BEE เพิ่งได้งาน ก็ยังได้ (เพราะเหลือแค่ OD)
        r, m = await assign("BD91000000000001")
        check("1: auto-assign only to OD", r["assigned_to"], "2")
        db.tables["settings"] = [{"key": "adjust_depts", "value": '["PGM"]'}]
        await ar.load_config()
        await ar.on_new_message(Msg(111, "BD91000000000002"), SRC)
        db.from_("adjust_refs").update({"status": "assign", "assign_to": None}).eq("ref", "BD91000000000002").execute()
        await ar.process_assignments()
        r = refs()["BD91000000000002"]
        check("1: nobody in dept → waiting with clear note", (r["status"], r["assign_note"]), ("waiting", "คนที่ดูแลเว็บ Jun88 ในกะนี้ ไม่ได้อยู่แผนกที่รับงานปรับยอด"))
        r, m = await assign("BD91000000000002", to="1")
        check("1: manual pick ignores dept", r["assigned_to"], "1")
        db.tables["settings"] = []
        await ar.load_config()
        check("1: cleared → all depts", (ar.depts, sorted(ar.duty_people("Jun88"))), (set(), ["1", "2", "3", "5"]))
    finally:
        for e in EMP.values():
            e.pop("department", None)


asyncio.run(scenario_discord())


async def scenario_missed():
    """บอทพลาดข้อความสดในกลุ่มปลายทาง → รอบตามเก็บต้องค้นเจอและปิดงานให้"""
    db = DB(); tg = HistTG()
    ar = make(db, [Member("1", ROOM1)])
    ar.get_tg_client = lambda: tg
    ar.groups = {"1234567890": {"web": "Jun88", "name": "Jun88-88OK", "raw": "-1001234567890"}}
    ar.dests = {"8880000001": {"web": "Jun88", "name": "Jun88-ปรับยอด", "raw": "-1008880000001"},
                "8880000003": {"web": "MK8", "name": "MK8-ประสานงาน", "raw": "-1008880000003"}}
    S, DJ, DM = -1001234567890, -1008880000001, -1008880000003
    now = datetime.now(timezone.utc)
    refs = lambda: {r["ref"]: r for r in db.tables.get("adjust_refs", [])}

    src = Msg(1, "BD20261224151304lrz1d", date=now)
    tg.hist[S] = [src]
    await ar.on_new_message(src, S)                     # บอทเห็นต้นทางปกติ
    check("missed: source saved as pending", refs()["BD20261224151304lrz1d"]["status"], "pending")

    # Forward เข้ากลุ่มปลายทางแล้ว แต่บอทไม่ได้รับข้อความสด (ใส่เข้าประวัติเฉยๆ ไม่เรียก on_new_message)
    fwd = Msg(99870, "BD20261224151304lrz1d", sender="AMOL-GARETH-Vv72", date=now)
    tg.hist[DJ] = [fwd]
    check("missed: still pending before sweep", refs()["BD20261224151304lrz1d"]["status"], "pending")
    n = await ar.recheck_missed_forwards()
    r = refs()["BD20261224151304lrz1d"]
    check("missed: sweep finds it → done", (n, r["status"], r["done_by"], r["done_message_id"]), (1, "done", "AMOL-GARETH-Vv72", 99870))
    check("missed: written to dest book", [(d["ref"], d["message_id"]) for d in db.tables["adjust_dest_seen"]],
          [("BD20261224151304lrz1d", 99870)])

    # ปิดแล้วต้องไม่ปิดซ้ำ และไม่ต้องไปค้นอีก
    tg.reads.clear()
    check("missed: nothing to do when all done", (await ar.recheck_missed_forwards(), tg.reads), (0, []))

    # ยังไม่ได้ Forward จริง → ต้องไม่แตะอะไรเลย
    src2 = Msg(2, "BD20261224183501ImQkb", date=now)
    tg.hist[S].append(src2)
    await ar.on_new_message(src2, S)
    check("missed: not forwarded → untouched", (await ar.recheck_missed_forwards(), refs()["BD20261224183501ImQkb"]["status"]), (0, "pending"))

    # ไม่ค้นเลขเดิมซ้ำถี่ ๆ (กันยิง Telegram รัว)
    tg.reads.clear()
    check("missed: throttled, no repeat search", (await ar.recheck_missed_forwards(), tg.reads), (0, []))

    # Forward ไปกลุ่มของเว็บอื่น → ตัวตามเก็บค้นเฉพาะกลุ่มที่ถูก จึงต้องไม่ปิดงานให้
    ar._missed_tried.clear()
    tg.hist[DM] = [Msg(5001, "BD20261224183501ImQkb", sender="คนอื่น", date=now)]
    check("missed: wrong group not closed", (await ar.recheck_missed_forwards(), refs()["BD20261224183501ImQkb"]["status"]), (0, "pending"))

    # หัวหน้าปิดเองว่า "ตรวจสอบแล้ว" (ไม่ต้อง Forward) → ตัวตามเก็บต้องไม่ไปเปลี่ยน
    ar._missed_tried.clear()
    refs()["BD20261224183501ImQkb"]["status"] = "checked"
    tg.hist[DJ].append(Msg(99880, "BD20261224183501ImQkb", sender="ใครสักคน", date=now))
    check("missed: checked by human is left alone", (await ar.recheck_missed_forwards(), refs()["BD20261224183501ImQkb"]["status"]), (0, "checked"))

    # เลขเก่ากว่าช่วงที่มองย้อน → ไม่ค้น
    ar._missed_tried.clear()
    refs()["BD20261224183501ImQkb"]["status"] = "pending"
    refs()["BD20261224183501ImQkb"]["msg_time"] = (now - timedelta(days=9)).isoformat()
    check("missed: older than window → skipped", (await ar.recheck_missed_forwards(), refs()["BD20261224183501ImQkb"]["status"]), (0, "pending"))

    # ปิดการทำงานด้วยค่าตั้งค่า
    ar._missed_tried.clear()
    refs()["BD20261224183501ImQkb"]["msg_time"] = now.isoformat()
    ar.missed_days = 0
    tg.reads.clear()
    check("missed: 0 = off", (await ar.recheck_missed_forwards(), tg.reads), (0, []))
    ar.missed_days = A.MISSED_DEFAULT_DAYS

    # Telegram ขอให้ช้าลง → หยุดรอบนี้เงียบ ๆ ไม่พัง
    class FloodWaitError(Exception):
        seconds = 30
    async def flood(*a, **k):
        raise FloodWaitError()
        yield
    ar._missed_tried.clear()
    tg.iter_messages = flood
    check("missed: flood wait → stop quietly", await ar.recheck_missed_forwards(), 0)

    check("parse_missed_days", [A.parse_missed_days(x) for x in (None, "", "abc", "0", 0, "-2", "1", "5", '"7"', 999)],
          [3, 3, 3, 0, 0, 0, 1, 5, 7, 30])


asyncio.run(scenario_missed())


async def scenario_shift_switch():
    """เปิด/ปิดระบบปรับยอดตามกะ — กะที่ปิดต้องไม่มอบหมายอัตโนมัติ"""
    db = DB()
    ar = make(db, [Member("1", ROOM1)])
    ar.groups = {"1234567890": {"web": "Jun88", "name": "Jun88-88OK", "raw": "-1001234567890"}}
    nick.REG = nick.load_registry({"shifts": '[{"id":"กะเช้า","order":1},{"id":"กะกลาง","order":2},{"id":"กะดึก","order":3}]',
                                   "open_time_เช้า": "08:00", "close_time_เช้า": "20:00",
                                   "open_time_กลาง": "11:00", "close_time_กลาง": "23:00",
                                   "open_time_ดึก": "20:00", "close_time_ดึก": "08:00"})
    refs = lambda: {r["ref"]: r for r in db.tables.get("adjust_refs", [])}
    t_mid = datetime(2026, 12, 24, 22, 51, tzinfo=TH)        # 10 นาทีก่อนเลิกกะกลาง
    t_day = datetime(2026, 12, 24, 19, 51, tzinfo=TH)        # 10 นาทีก่อนเลิกกะเช้า
    check("shift: ending shift at 22:51 is กะกลาง", ar.ending_shift(t_mid), "กะกลาง")

    check("parse_shifts", [sorted(A.parse_shifts(x)) for x in (None, "", "[]", '["กะเช้า","กะดึก"]', '["  "]', '"x"')],
          [[], [], [], sorted(["กะเช้า", "กะดึก"]), [], []])
    check("shift_on default = all shifts", [ar.shift_on(x) for x in ("กะเช้า", "กะกลาง", "กะดึก", None)], [True, True, True, True])

    await ar.on_new_message(Msg(70, "BD70000000000000"), -1001234567890)
    ar.shifts = {"กะเช้า", "กะดึก"}                            # ปิดกะกลาง
    check("shift: off shift → no auto assign", (await ar.remind_tick(t_mid), refs()["BD70000000000000"]["status"]), (0, "pending"))
    check("shift: on shift still assigns", (await ar.remind_tick(t_day), refs()["BD70000000000000"]["status"]), (1, "assign"))

    # เลขที่เข้ามาระหว่างกะที่ปิด ไม่หาย — ไปโดนกวาดรอบของกะถัดไปที่เปิดไว้
    await ar.on_new_message(Msg(71, "BD71000000000000"), -1001234567890)
    await ar.remind_tick(t_mid)
    check("shift: waits for next open shift", refs()["BD71000000000000"]["status"], "pending")
    check("shift: next open shift picks it up",
          (await ar.remind_tick(datetime(2026, 12, 25, 7, 51, tzinfo=TH)), refs()["BD71000000000000"]["status"]), (1, "assign"))

    # เก็บเลขจากกลุ่มต้นทางยังทำงานตลอด ไม่ขึ้นกับกะ
    ar.shifts = {"กะเช้า"}
    await ar.on_new_message(Msg(72, "BD72000000000000"), -1001234567890)
    check("shift: still collects refs 24h", "BD72000000000000" in refs(), True)

    # อ่านค่าจากฐานข้อมูล
    db.tables["adjust_groups"] = []
    db.tables["settings"] = [{"key": "adjust_shifts", "value": '["กะเช้า","กะดึก"]'}]
    await ar.load_config()
    check("shift: loaded from settings", (sorted(ar.shifts), ar.shift_on("กะกลาง"), ar.shift_on("กะเช้า")),
          (sorted(["กะเช้า", "กะดึก"]), False, True))
    db.tables["settings"] = []
    await ar.load_config()
    check("shift: cleared → all shifts", (ar.shifts, ar.shift_on("กะกลาง")), (set(), True))


asyncio.run(scenario_shift_switch())
print(f"{ok} pass / {fail} fail")
sys.exit(1 if fail else 0)
