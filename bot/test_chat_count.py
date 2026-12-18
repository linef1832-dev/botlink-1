"""เทสการอ่านคำตอบนับแชท + รายชื่อเว็บจาก K36 (รัน: python bot/test_chat_count.py)"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from chat_count import parse_reply, team_list_names  # noqa: E402

ok = fail = 0


def check(name, got, want):
    global ok, fail
    if got == want:
        ok += 1
    else:
        fail += 1
        print(f"FAIL {name}: got {got!r} want {want!r}")


WEBS = ["Jun88", "MK8", "JL69", "K18", "K188", "J-88", "88VIP", "NEW.WEB", "A_B"]

# ---- รูปแบบเดิมต้องใช้ได้เหมือนเดิม ----
check("basic", parse_reply("MK8 15 JL69 3", WEBS), ({"MK8": 15, "JL69": 3}, []))
check("colon", parse_reply("MK8:15", WEBS), ({"MK8": 15}, []))
check("equals", parse_reply("MK8 = 15", WEBS), ({"MK8": 15}, []))
check("dash sep", parse_reply("MK8-15", WEBS), ({"MK8": 15}, []))
check("thai chat word", parse_reply("MK8 แชท 15", WEBS), ({"MK8": 15}, []))
check("thai suffix", parse_reply("MK8 15แชท", WEBS), ({"MK8": 15}, []))
check("multiline", parse_reply("Jun88 4\nMK8 0", WEBS), ({"Jun88": 4, "MK8": 0}, []))
check("thai text around", parse_reply("รอบนี้ MK8 15 ครับ", WEBS), ({"MK8": 15}, []))
check("repeat → last", parse_reply("MK8 1 MK8 7", WEBS), ({"MK8": 7}, []))
check("no number = ignore", parse_reply("MK8 ยังไม่มี", WEBS), ({}, []))
check("plain thai", parse_reply("โอเคครับ", WEBS), ({}, []))

# ---- ชื่อเว็บแบบไหนก็ได้ ----
check("hyphen name", parse_reply("J-88 15", WEBS), ({"J-88": 15}, []))
check("hyphen name + dash sep", parse_reply("J-88-15", WEBS), ({"J-88": 15}, []))
check("digit-first name", parse_reply("88VIP 4", WEBS), ({"88VIP": 4}, []))
check("dot name", parse_reply("NEW.WEB 2", WEBS), ({"NEW.WEB": 2}, []))
check("underscore name", parse_reply("A_B 9", WEBS), ({"A_B": 9}, []))
check("mixed", parse_reply("J-88 15 88VIP 4 MK8 3", WEBS), ({"J-88": 15, "88VIP": 4, "MK8": 3}, []))

# ---- ชื่อซ้อนกัน: ต้องจับชื่อที่ถูก ----
check("K188 not K18", parse_reply("K188 5", WEBS), ({"K188": 5}, []))
check("K18 alone", parse_reply("K18 5", WEBS), ({"K18": 5}, []))
check("both", parse_reply("K18 1 K188 2", WEBS), ({"K18": 1, "K188": 2}, []))

# ---- ต้องตรงทุกตัวอักษร: ผิด = ไม่รับ + เดาชื่อที่ถูก ----
check("lowercase", parse_reply("mk8 15", WEBS), ({}, [("mk8", "MK8")]))
check("hyphen missing", parse_reply("J88 15", WEBS)[1], [("J88", "J-88")])
check("typo with good", parse_reply("MK8 15 JL96 3", WEBS)[1][0][0], "JL96")
check("glued junk", parse_reply("MK8x 15", WEBS)[1][0], ("MK8x", "MK8"))
check("lower hyphen sep", parse_reply("mk8-15", WEBS), ({}, [("mk8", "MK8")]))
check("unknown web", parse_reply("ZZZ 3", WEBS), ({}, [("ZZZ", None)]))
r = parse_reply("J-88 15", ["88VIP", "88"])
check("88 inside J-88 not matched", (r[0], [t for t, _ in r[1]]), ({}, ["J-88"]))
check("chat word ignored", parse_reply("chat 15", WEBS), ({}, []))

# ---- รายชื่อเว็บจาก settings.team_list ----
tl = json.dumps([{"name": "Jun88", "system": "K36", "aliases": "jun"}, {"name": "J-88", "system": ""}, {"name": " "}])
check("team_list json", team_list_names(tl), ["Jun88", "J-88"])
check("team_list list", team_list_names([{"name": "MK8"}, "PG688"]), ["MK8", "PG688"])
check("team_list empty", team_list_names(""), [])
check("team_list broken", team_list_names("{oops"), [])
check("team_list not list", team_list_names(json.dumps({"a": 1})), [])

# ---- จุดสี: รายการเว็บ (team_list.emoji) ก่อน → ค่าเดิมหน้านับแชท ----
from chat_count import merge_team_emojis, web_emoji_map  # noqa: E402
import nick  # noqa: E402

cc = [{"name": "Jun88", "emoji": "🔵"}, {"name": "MK8", "emoji": "⚫️"}, {"name": "K188", "emoji": "🩷"}]
# ยังไม่ย้าย (team_list ไม่มีช่อง emoji) → เหมือนเดิมทุกอย่าง
old_tl = json.dumps([{"name": "Jun88", "system": "K36"}, {"name": "MK8", "system": "K36"}])
check("no emoji field → cc unchanged", merge_team_emojis(old_tl, cc), cc)
check("team_list unreadable → cc", merge_team_emojis(None, cc), cc)
check("broken json → cc", merge_team_emojis("{x", cc), cc)
# ย้ายแล้ว: team_list ชนะ · ว่าง = ไม่มีสี · เว็บใหม่ที่ไม่มีใน cc ได้สีจาก team_list
new_tl = json.dumps([{"name": "Jun88", "emoji": "🟢"}, {"name": "MK8", "emoji": ""}, {"name": "J-88", "emoji": "🟤"},
                     {"name": "K188"}])
m = web_emoji_map(merge_team_emojis(new_tl, cc))
check("team emoji wins", m.get("Jun88"), "🟢")
check("empty = no colour", m.get("MK8"), "")
check("new web from team", m.get("J-88"), "🟤")
check("no field → cc kept", m.get("K188"), "🩷")
check("case-insensitive override", merge_team_emojis(json.dumps([{"name": "JUN88", "emoji": "🟢"}]), cc)[0],
      {"name": "JUN88", "emoji": "🟢"})
check("empty cc", merge_team_emojis(new_tl, None)[0], {"name": "Jun88", "emoji": "🟢"})
# ชื่อเล่น Discord (nick.web_emoji_map): ว่าง = ไม่มีสี, ไม่มีทั้งคู่ = ค่าเริ่มต้น, 🩷 → ⭕
nm = nick.web_emoji_map(merge_team_emojis(new_tl, cc))
check("nick team emoji", nm.get("jun88"), "🟢")
check("nick empty → none", nm.get("mk8"), None)
check("nick new web", nm.get("j-88"), "🟤")
check("nick pink fallback", nm.get("k188"), "⭕")
check("nick default for unlisted", nm.get("pg688"), "🟣")
check("nick unchanged before migration", nick.web_emoji_map(merge_team_emojis(old_tl, cc)), nick.web_emoji_map(cc))

print(f"{ok} pass / {fail} fail")
sys.exit(1 if fail else 0)
