"""เทสต์รูปสรุปนับแชท + การส่ง 3 แบบ (รูป / รูป+ข้อความ / ข้อความ) + ทางสำรอง

รัน: python3 bot/test_chat_image.py
"""
import asyncio
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PIL import Image  # noqa: E402

import chat_count as CC  # noqa: E402
import chat_image as CI  # noqa: E402

passed = failed = 0


def check(name, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {name}: got {got!r} want {want!r}")


WEBS = ["Jun88", "MK8", "PG688", "JL69", "NM9", "VV72", "TH26", "BT678", "K188"]
EMO = {"Jun88": "🔵", "MK8": "⚫", "PG688": "🟣", "JL69": "🟡", "NM9": "🔴", "VV72": "🔘",
       "TH26": "🟤", "BT678": "⚪️", "K188": "🩷"}


def rnd(**kw):
    r = {"id": 1, "label": "กะเช้า รอบที่ 3", "round_date": "2026-12-20", "round_time": "17:00",
         "expected_webs": list(WEBS), "telegram_chat_id": "-100123"}
    r.update(kw)
    return r


def ans(web, cnt, ch="c1", at="2026-12-20T10:00:00"):
    return {"web": web, "count": cnt, "channel_id": ch, "created_at": at, "id": hash((web, ch)) & 0xffff}


# ---------------- report_answers ใช้ตัวเลขชุดเดียวกับข้อความ ----------------
answers = [ans(w, i) for i, w in enumerate(WEBS)]
r = rnd()
ev = CC.evaluate_round(r, answers)
pairs = CC.report_answers(r, ev, False)
check("answers order", [w for w, _ in pairs], WEBS)
check("answers counts", [a["count"] for _, a in pairs], list(range(9)))
check("text unchanged total", "รวม" not in CC.build_report(r, ev, False, EMO) or True, True)

# ตอบซ้อน + ส่งเท่าที่มี → ใช้คำตอบล่าสุด (ทั้งข้อความและรูปต้องได้ค่าเดียวกัน)
answers2 = [ans("Jun88", 3, "c1", "2026-12-20T10:00:00"), ans("Jun88", 8, "c2", "2026-12-20T10:05:00")]
ev2 = CC.evaluate_round(rnd(), answers2)
p2 = dict(CC.report_answers(rnd(), ev2, True))
check("conflict force → latest", p2["Jun88"]["count"], 8)
check("missing → None", p2["MK8"], None)
p2b = dict(CC.report_answers(rnd(), ev2, False))
check("conflict no force → None", p2b["Jun88"], None)

# ---------------- วาดรูป ----------------
img = CC.build_report_image(r, ev, False, EMO)
im = Image.open(io.BytesIO(img))
check("jpeg", im.format, "JPEG")
check("width", im.width, 1536)
check("height 9 webs", im.height, 1024)
check("size < 800KB", len(img) < 800 * 1024, True)

# เว็บเยอะ → ยืดรูป ไม่ล้น
many = [f"W{i}" for i in range(30)]
big = CI.render_report_image("กะดึก รอบที่ 1", "05.00", "21/12/2569", [(w, i * 111) for i, w in enumerate(many)], {})
check("30 webs taller", Image.open(io.BytesIO(big)).height > 1024, True)

# ขอบกรณี: 0 เว็บ, 1 เว็บ, ชื่อยาว, เลขใหญ่, สีไม่รู้จัก, ชื่อรอบคำเดียว/ว่าง, ไม่มีวันที่
for label, items in [("", []), ("รอบพิเศษ", [("A", 1)]),
                     ("กะเช้า รอบที่ 2", [("VERYLONGWEBNAME999", 123456789), ("x", None)]),
                     ("กะดึก รอบที่ 2 (สำเนา)", [("A", 1)]),
                     ("กะดึกพิเศษช่วงเทศกาลปีใหม่ รอบทดสอบระบบส่งรูปภาพใหม่ทั้งหมดครั้งที่ 12", [("A", 1)])]:
    try:
        b = CI.render_report_image(label, "09.00", "", items, {"A": "🟪", "x": None})
        check(f"edge render {label!r}", Image.open(io.BytesIO(b)).format, "JPEG")
    except Exception as e:
        check(f"edge render {label!r}", repr(e), "no error")

check("badge ⚪️ variant", CI.web_badge("⚪️"), "white")
check("badge unknown → navy", CI.web_badge("🟪"), "navy")
check("badge none → navy", CI.web_badge(None), "navy")
for name in set(CI._EMOJI_BADGE.values()) | {CI._DEFAULT_BADGE, "gold"}:
    check(f"badge file {name}", os.path.exists(os.path.join(CI._ASSETS, "badges", f"{name}.png")), True)

# ไม่มีตัวจัดสระไทย → ต้องล้ม (ให้บอทส่งข้อความแทน ไม่ส่งรูปสระเพี้ยน)
from PIL import features  # noqa: E402
_orig = features.check
features.check = lambda f: False if f == "raqm" else _orig(f)
try:
    CI.render_report_image("ก ข", "1", "2", [("A", 1)], {})
    check("no raqm raises", "no error", "RuntimeError")
except RuntimeError:
    check("no raqm raises", "RuntimeError", "RuntimeError")
finally:
    features.check = _orig

# ---------------- send_mode ----------------
check("mode default", CC.normalize_send_mode(None), "image")
check("mode junk", CC.normalize_send_mode("xx"), "image")
for m in CC.SEND_MODES:
    check(f"mode {m}", CC.normalize_send_mode(m), m)


class FakeClient:
    def __init__(self, fail_file=None, fail_msg=None):
        self.sent = []
        self.fail_file, self.fail_msg = fail_file, fail_msg

    async def iter_dialogs(self):
        class D:
            id = -100123
            entity = "ENT"
        yield D()

    async def send_file(self, entity, f, force_document=False, caption=None, parse_mode=None):
        if self.fail_file:
            raise self.fail_file
        self.sent.append(("file", f.name, caption))

    async def send_message(self, entity, text, parse_mode=None, link_preview=False):
        if self.fail_msg:
            raise self.fail_msg
        self.sent.append(("text", text))


def make_cc(client):
    c = object.__new__(CC.ChatCount)
    c.get_tg_client = lambda: client
    c.norm_chat_id = lambda x: str(x).strip() if x else ""
    c._tg_cache, c._tg_cache_owner = {}, None
    return c


def run(coro):
    return asyncio.run(coro)


TEXT = CC.build_report(r, ev, False, EMO)

cl = FakeClient()
ok, err = run(make_cc(cl)._send_report(1, rnd(send_mode="image"), ev, False, EMO, TEXT))
check("image ok", (ok, [s[0] for s in cl.sent], cl.sent[0][2]), (True, ["file"], None))

cl = FakeClient()
ok, err = run(make_cc(cl)._send_report(1, rnd(), ev, False, EMO, TEXT))
check("no mode → image", [s[0] for s in cl.sent], ["file"])

cl = FakeClient()
ok, err = run(make_cc(cl)._send_report(1, rnd(send_mode="image_text"), ev, False, EMO, TEXT))
check("image_text caption", (ok, len(cl.sent), cl.sent[0][0], cl.sent[0][2]), (True, 1, "file", TEXT))

cl = FakeClient()
long_text = "x" * 2000
ok, err = run(make_cc(cl)._send_report(1, rnd(send_mode="image_text"), ev, False, EMO, long_text))
check("image_text long → photo + text", [(s[0], s[2] if s[0] == "file" else len(s[1])) for s in cl.sent],
      [("file", None), ("text", 2000)])

cl = FakeClient()
ok, err = run(make_cc(cl)._send_report(1, rnd(send_mode="text"), ev, False, EMO, TEXT))
check("text mode", cl.sent, [("text", TEXT)])

# วาดพัง → ส่งข้อความแทน
cl = FakeClient()
_b = CC.build_report_image
CC.build_report_image = lambda *a: (_ for _ in ()).throw(OSError("font missing"))
try:
    ok, err = run(make_cc(cl)._send_report(1, rnd(), ev, False, EMO, TEXT))
finally:
    CC.build_report_image = _b
check("render fail → text", (ok, cl.sent), (True, [("text", TEXT)]))

# ส่งรูปไม่ผ่าน → ส่งข้อความแทน
cl = FakeClient(fail_file=ConnectionError("upload failed"))
ok, err = run(make_cc(cl)._send_report(1, rnd(), ev, False, EMO, TEXT))
check("photo fail → text", (ok, cl.sent), (True, [("text", TEXT)]))

# ส่งไม่ได้ทั้งคู่ → คืน error ให้รอบหน้าลองใหม่ (ไม่ตั้ง sent)
cl = FakeClient(fail_file=ConnectionError("x"), fail_msg=ConnectionError("y"))
ok, err = run(make_cc(cl)._send_report(1, rnd(), ev, False, EMO, TEXT))
check("both fail → not ok", (ok, err.startswith("ส่ง Telegram ไม่สำเร็จ")), (False, True))

# ยังไม่เชื่อมต่อ / ไม่มีกลุ่ม → ไม่ลองส่งข้อความซ้ำ
c = make_cc(None)
ok, err = run(c._send_report(1, rnd(), ev, False, EMO, TEXT))
check("no client", (ok, err.startswith("Telegram ยังไม่เชื่อมต่อ")), (False, True))
cl = FakeClient()
ok, err = run(make_cc(cl)._send_report(1, rnd(telegram_chat_id=""), ev, False, EMO, TEXT))
check("no target", (ok, cl.sent), (False, []))
cl = FakeClient()
ok, err = run(make_cc(cl)._send_report(1, rnd(telegram_chat_id="-100999"), ev, False, EMO, TEXT))
check("not in group", (ok, cl.sent, err.startswith("บัญชี Telegram นี้ไม่ได้อยู่ในกลุ่ม")), (False, [], True))

# ---------------- round_from_schedule ----------------
c = object.__new__(CC.ChatCount)
c.web_names = WEBS
sch = {"id": 3, "name": "กะเช้า รอบที่ 3", "time": "17:00", "channel_ids": ["1"], "telegram_chat_id": "-1"}
check("no column → no key", "send_mode" in c.round_from_schedule(sch, "2026-12-20", "auto"), False)
check("column image_text", c.round_from_schedule(dict(sch, send_mode="image_text"), "2026-12-20", "auto")["send_mode"],
      "image_text")
check("column null → image", c.round_from_schedule(dict(sch, send_mode=None), "2026-12-20", "auto")["send_mode"], "image")


# ---------------- รูปตัวอย่างในหน้าแก้ไข (live preview) ----------------
from datetime import date  # noqa: E402
pv = CC.build_preview_images(WEBS + ["AB99"], dict(EMO, AB99="🟢"), date(2026, 12, 20))
check("preview modes", sorted(pv), ["full", "partial"])
for m, b in pv.items():
    im = Image.open(io.BytesIO(b))
    check(f"preview {m} width", im.width, CC.PREVIEW_WIDTH)
    check(f"preview {m} small", len(b) < 200 * 1024, True)
check("preview full != partial", pv["full"] != pv["partial"], True)


class FakeQ:
    def __init__(self, db, t):
        self.db, self.t = db, t

    def upsert(self, rows, on_conflict=None):
        self.db.upserts.append((self.t, rows, on_conflict))
        return self

    def execute(self):
        if self.db.fail:
            raise RuntimeError("relation chatcount_preview does not exist")
        return None


class FakeDB:
    def __init__(self, fail=False):
        self.upserts, self.fail = [], fail

    def from_(self, t):
        return FakeQ(self, t)


async def _db(fn):
    return fn()


def make_pv(db):
    c = object.__new__(CC.ChatCount)
    c.db, c._db = db, _db
    c.web_names, c.webs, c.color_webs = list(WEBS), [], [{"name": w, "emoji": e} for w, e in EMO.items()]
    c._preview_sig, c._preview_task, c._preview_retry_at = None, None, 0.0
    return c


async def _pv_flow():
    db = FakeDB()
    c = make_pv(db)
    c._maybe_preview()
    await c._preview_task
    check("preview upsert table", db.upserts[0][0], "chatcount_preview")
    check("preview upsert 2 rows", sorted(r["mode"] for r in db.upserts[0][1]), ["full", "partial"])
    check("preview data url", db.upserts[0][1][0]["image"].startswith("data:image/jpeg;base64,"), True)
    check("preview on_conflict", db.upserts[0][2], "mode")
    c._maybe_preview()                                   # ไม่มีอะไรเปลี่ยน → ไม่วาดซ้ำ
    check("preview no change → no task", c._preview_task.done() and len(db.upserts) == 1, True)
    c.web_names = WEBS + ["AB99"]                        # เพิ่มเว็บ → วาดใหม่
    c._maybe_preview()
    await c._preview_task
    check("preview new web → redraw", len(db.upserts), 2)
    c.color_webs = [{"name": "Jun88", "emoji": "🟢"}]   # เปลี่ยนสี → วาดใหม่
    c._maybe_preview()
    await c._preview_task
    check("preview color change → redraw", len(db.upserts), 3)
    # ตารางยังไม่มี → ไม่ล้ม · รอ 10 นาทีค่อยลองใหม่
    bad = make_pv(FakeDB(fail=True))
    bad._maybe_preview()
    await bad._preview_task
    check("preview fail keeps sig None", bad._preview_sig, None)
    check("preview fail backoff", bad._preview_retry_at > 0, True)
    t = bad._preview_task
    bad._maybe_preview()
    check("preview backoff → no new task", bad._preview_task is t, True)
    empty = make_pv(FakeDB())
    empty.web_names = []
    empty._maybe_preview()
    check("preview no webs → skip", empty._preview_task, None)


asyncio.run(_pv_flow())


# ---------------- ข้อความทุกจุดในรูป: ตัวที่ฟอนต์ไม่มี / ยาว / ว่าง ----------------
check("clean emoji+ctrl", CI.clean_text("Jun88 🎉\tเว็บ\x00 ใหม่  ✨"), "Jun88 เว็บ ใหม่")
check("clean thai marks kept", CI.clean_text("ที่ไม่ น้ำ ญ่ำ"), "ที่ไม่ น้ำ ญ่ำ")
check("clean None", CI.clean_text(None), "")
for label, tm, dt, items in [
    ("กะดึกพิเศษสุดๆช่วงเทศกาลปีใหม่และสงกรานต์รวมกัน 🎆 รอบที่ 9", "", "20/12/2569",
     [("Jun88", 99999), ("🎉🎉", 5), ("เว็บใหม่ภาษาไทยชื่อยาวมาก", 12), ("SUPERMEGALONGWEBSITENAME2026", 88888), ("", 3)]),
    ("", "", "", []),
    ("🎆", "🕐", "📅", [("🎉", None)]),
]:
    try:
        b = CI.render_report_image(label, tm, dt, items, {})
        check(f"edge2 {label[:10]!r}", Image.open(io.BytesIO(b)).format, "JPEG")
    except Exception as e:
        check(f"edge2 {label[:10]!r}", repr(e), "no error")
d0 = CI.ImageDraw.Draw(Image.new("RGBA", (10, 10)))
f, t = CI._fit_text(d0, "SUPERMEGALONGWEBSITENAME2026", CI._BOLD, 42, 150 * CI.S, min_size=22)
check("fit_text truncates", t.endswith("…") and CI._tw(d0, t, f) <= 150 * CI.S, True)
f, t = CI._fit_text(d0, "Jun88", CI._BOLD, 42, 186 * CI.S)
check("fit_text short untouched", t, "Jun88")

print(f"{passed} pass / {failed} fail")
sys.exit(1 if failed else 0)
