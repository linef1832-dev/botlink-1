"""เทสต์เตือนแชร์จอ: ห้องที่ตั้ง "ไม่ต้องเตือน" · ส่งรายชื่อห้องให้เว็บเฉพาะตอนเปลี่ยน

รัน: python3 bot/test_stream_rooms.py
"""
import asyncio
import json
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import main as M  # noqa: E402

NS = types.SimpleNamespace
ch = lambda i, n: NS(id=i, name=n, members=[])  # noqa: E731
mem = lambda c: NS(id=1, bot=False, voice=NS(channel=c, self_stream=False))  # noqa: E731
work, vip, eat = ch(111, "ห้องทำงาน"), ch(1234567890123456789, "ห้อง VIP"), ch(333, "กินข้าว")
M.TODAY_WEB, M.NAME_BY_DISCORD, M.STREAM_EXEMPT = {"1": ["Jun88"]}, {"1": "POINT"}, set()
M.GROUPS_BY_CHAT = {"g": {"activities": [{"move_channel": "333"}]}}
bot = NS(guilds=[NS(voice_channels=[work, vip, eat])])

M.STREAM_EXEMPT_ROOMS = set()
assert M.ActivityBot.must_stream(bot, mem(work)) and M.ActivityBot.must_stream(bot, mem(vip))
M.STREAM_EXEMPT_ROOMS = M.parse_id_set('["1234567890123456789", 999]', set())
assert M.ActivityBot.must_stream(bot, mem(work)), "ห้องอื่นยังเตือนปกติ"
assert not M.ActivityBot.must_stream(bot, mem(vip)), "ห้องที่เลือกไม่เตือน"
assert not M.ActivityBot.must_stream(bot, mem(eat)), "ห้องกินข้าวไม่เตือนเหมือนเดิม"
assert M.parse_id_set("พัง", {"7"}) == {"7"} and M.parse_id_set(None, {"7"}) == set() and M.parse_id_set('{"a":1}', {"7"}) == set()

writes = []
M.supabase = NS(from_=lambda t: NS(upsert=lambda row, on_conflict: NS(execute=lambda: writes.append(row))))


async def run():
    await M.ActivityBot.publish_stream_rooms(bot)
    await M.ActivityBot.publish_stream_rooms(bot)
    assert len(writes) == 1 and writes[0]["key"] == "stream_alert_room_list", "เขียนครั้งเดียวถ้ารายชื่อไม่เปลี่ยน"
    assert json.loads(writes[0]["value"]) == [{"id": "111", "name": "ห้องทำงาน"}, {"id": "1234567890123456789", "name": "ห้อง VIP"}]
    vip.name = "VIP 2"
    await M.ActivityBot.publish_stream_rooms(bot)
    assert len(writes) == 2, "เปลี่ยนชื่อห้อง → ส่งใหม่"
    bot.guilds = []
    await M.ActivityBot.publish_stream_rooms(bot)
    assert len(writes) == 2, "ยังไม่เห็นห้อง (เพิ่งต่อ Discord) → ไม่เขียนทับด้วยรายการว่าง"

asyncio.run(run())
print("stream rooms ok")
