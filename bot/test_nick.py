"""เทสทะเบียนกะ/เว็บ/แผนกจาก K36 + การหาเว็บหลายสี (รัน: python bot/test_nick.py)"""
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(__file__))
import nick  # noqa: E402

ok = fail = 0


def check(name, got, want):
    global ok, fail
    if got == want:
        ok += 1
    else:
        fail += 1
        print(f"FAIL {name}: got {got!r} want {want!r}")


# ---- ค่าเริ่มต้น (ยังโหลดทะเบียนไม่ได้) ต้องเหมือนพฤติกรรมเดิม ----
nick.set_registry(nick.load_registry({}))
check("default shifts", nick.REG.shift_ids, ("กะเช้า", "กะกลาง", "กะดึก"))
check("default night", nick.REG.is_night("กะดึก"), True)
check("default hours", nick.REG.shift_hours("กะดึก"), (20, 8))
check("default dept", nick.duty_dept(""), "AM")
check("legacy TRAINER", nick.duty_dept("TRAINER"), "AMQL")
check("trainer ODQL", nick.is_trainer_dept("ODQL"), True)
check("trainer AM", nick.is_trainer_dept("AM"), False)
check("secondary OD", nick.REG.with_secondary("OD"), True)
check("secondary AM", nick.REG.with_secondary("AM"), False)
n = datetime(2026, 12, 2, 3, 0)
check("night before close → yesterday", nick.work_date("กะดึก", n), "2026-12-01")
check("day shift date", nick.work_date("กะเช้า", n), "2026-12-02")
check("active night 03:00", nick.shift_active("กะดึก", n), True)
check("active morning 03:00", nick.shift_active("กะเช้า", n), False)
check("roster keys 03:00 own morning",
      nick.roster_keys({"department": "OD", "allowed_shift": "กะเช้า"}, n),
      ["duty_roster_OD_2026-12-01_กะดึก", "duty_roster_OD_2026-12-02_กะเช้า"])
check("next boundary 03:00", nick.next_shift_boundary(n).strftime("%H:%M"), "08:00")
check("next boundary 23:30", nick.next_shift_boundary(datetime(2026, 12, 2, 23, 30)).strftime("%d %H:%M"), "03 00:00")

# ---- ทะเบียนจากหน้าตั้งค่าระบบ: เพิ่มกะ / เปลี่ยนเวลา / แผนกใหม่ / เว็บใหม่ ----
rows = {
    "shifts": json.dumps([
        {"id": "กะเช้า", "order": 1}, {"id": "กะบ่าย", "order": 2}, {"id": "กะดึก", "order": 3},
        {"id": "กะเก่า", "order": 9, "active": False},
    ]),
    "open_time_เช้า": "07:00", "close_time_เช้า": "16:00",
    "open_time_บ่าย": "15:00", "close_time_บ่าย": "00:00",
    "open_time_ดึก": "22:00", "close_time_ดึก": "07:00",
    "team_list": json.dumps([{"name": "PG688", "system": "K36"}, {"name": "NEWWEB", "system": "K36"}]),
    "departments": json.dumps([
        {"id": "AM", "label": "AM", "kind": "ops", "mode": "am", "family": "AM", "order": 1},
        {"id": "OD", "label": "OD", "kind": "ops", "mode": "od", "family": "OD", "order": 2},
        {"id": "VIP", "label": "วีไอพี", "kind": "ops", "mode": "od", "family": "VIP", "order": 3},
        {"id": "COACH", "label": "โค้ช", "kind": "trainer", "mode": "am", "family": "AM", "order": 4},
    ]),
    "roster_tabs": json.dumps([
        {"label": "AM", "dept": "AM", "hide": [], "secondary": True},
        {"label": "โค้ช", "dept": "COACH", "hide": [], "multi": True},
    ]),
}
nick.set_registry(nick.load_registry(rows))
check("shifts from registry", nick.REG.shift_ids, ("กะเช้า", "กะบ่าย", "กะดึก"))
check("new shift hours", nick.REG.shift_hours("กะบ่าย"), (15, 24))
check("night from times", nick.REG.is_night("กะดึก"), True)
check("teams from registry", nick.REG.teams, ["PG688", "NEWWEB"])
check("new ops dept not trainer", nick.is_trainer_dept("VIP"), False)
check("new trainer dept", nick.is_trainer_dept("COACH"), True)
check("legacy alias gone when AMQL removed", nick.duty_dept("TRAINER"), "TRAINER")
check("AM secondary via roster_tabs", nick.REG.with_secondary("AM"), True)
check("VIP secondary via mode od", nick.REG.with_secondary("VIP"), True)
check("COACH multi tab → no secondary", nick.REG.with_secondary("COACH"), False)
n2 = datetime(2026, 12, 2, 6, 30)
check("night close 07:00 → yesterday at 06:30", nick.work_date("กะดึก", n2), "2026-12-01")
check("morning not active 06:30", nick.shift_active("กะเช้า", n2), False)
check("next boundary 06:30", nick.next_shift_boundary(n2).strftime("%H:%M"), "07:00")

# ---- หาเว็บ: งานรอง / ตั้งรวม (ชื่อเดียวอยู่หลายเว็บ) / ผู้สอนที่ถูกจัดลงตาราง ----
roster_am = {"PG688": [{"username": "KAI", "secondary_team": "NEWWEB"}], "NEWWEB": [{"username": "ขาดคน"}]}
roster_multi = {"PG688": [{"username": "COACHY"}], "NEWWEB": [{"username": "coachy"}]}
check("secondary on", nick.find_teams(roster_am, "kai", True), ["PG688", "NEWWEB"])
check("secondary off", nick.find_teams(roster_am, "kai", False), ["PG688"])
check("multi webs", nick.find_teams(roster_multi, "COACHY"), ["PG688", "NEWWEB"])
check("not found", nick.find_teams(roster_am, "nobody"), [])
emps = {
    "1": {"name": "KAI", "discord_id": "d1", "allowed_shift": "กะเช้า", "department": "AM"},
    "2": {"name": "COACHY", "discord_id": "d2", "allowed_shift": "กะเช้า", "department": "COACH"},
    "3": {"name": "LOST", "discord_id": "d3", "allowed_shift": "กะเช้า", "department": "AM"},
}
n3 = datetime(2026, 12, 2, 9, 0)
srows = {
    "duty_roster_AM_2026-12-02_กะเช้า": json.dumps(roster_am),
    "duty_roster_COACH_2026-12-02_กะเช้า": json.dumps(roster_multi),
}
out = nick.resolve_today_webs(emps, srows, n3)
check("AM gets 2 colours (secondary enabled in tab)", out["d1"], ["PG688", "NEWWEB"])
check("trainer in own roster gets all webs", out["d2"], ["PG688", "NEWWEB"])
check("not in roster → no colour", out["d3"], [])
out2 = nick.resolve_today_webs(emps, {"duty_roster_AM_2026-12-02_กะเช้า": json.dumps(roster_am)}, n3)
check("trainer not rostered → no colour", out2["d2"], [])

m = nick.web_emoji_map([{"name": "Jun88", "emoji": ""}, {"name": "NEWWEB", "emoji": "🟢"}])
check("cleared emoji → no colour", m.get("jun88"), None)
check("new web emoji", m.get("newweb"), "🟢")
check("unlisted web keeps default", m.get("pg688"), "🟣")

# เปลี่ยนสี 🟡→🟧: ต้องรู้จักตัวเก่าด้วย ไม่งั้นแปะซ้อน
web_now = {"f168": "🟧"}
known = nick.all_web_emojis(web_now) | {"🟡"}
check("old colour stripped", nick.parse_nick("🟡🍀 KWAN", known, set()), ("🟡", "🍀 KWAN", ""))
check("rebuild single colour", nick.build_nick("🍀 KWAN", "🟧"), "🟧🍀 KWAN")
check("without history → old colour stuck in name", nick.parse_nick("🟡🍀 KWAN", nick.all_web_emojis(web_now) - {"🟡"}, set())[1], "🟡🍀 KWAN")

# สีเก่าที่ค้างก่อนบอทเริ่มจำ (🟧 ⭕) ต้องถอดได้จากชุดรูปทรงสี
known2 = nick.all_web_emojis({"f168": "🟡"})
check("stale orange square stripped", nick.parse_nick("🟡🟧🍀 KWAN", known2, set()), ("🟡🟧", "🍀 KWAN", ""))
check("stale hollow circle stripped", nick.parse_nick("🟣⭕👑 TAPA", known2, set()), ("🟣⭕", "👑 TAPA", ""))
check("personal emoji kept", nick.parse_nick("👑 POINT", known2, set()), ("", "👑 POINT", ""))

print(f"{ok} pass / {fail} fail")
sys.exit(1 if fail else 0)
