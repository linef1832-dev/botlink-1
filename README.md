# botlink

บอทเชื่อม Telegram → Discord สำหรับระบบเช็คอินพัก + นับแชท (K36)

- ดักข้อความเช็คอินจากกลุ่ม Telegram → แจ้งในห้องเสียง Discord, ย้ายห้องตอนกินข้าว, บันทึกเวลาพักลง Supabase
- นับแชท: ส่งคำถามเข้าห้อง Discord ตามเวลา → รับรีพลาย → ส่งสรุปเข้ากลุ่ม Telegram

## โครงสร้าง

| ไฟล์ | หน้าที่ |
|---|---|
| `bot/main.py` | ตัวหลัก: Telegram + Discord + บันทึกพัก + คำสั่ง `/status`, `/clear_break_messages` |
| `bot/chat_count.py` | ระบบนับแชท |
| `bot/nick.py` | ชื่อเล่นพนักงาน: สีเว็บวันนี้ (จากตารางหน้าที่ K36 — แผนกที่เปิดงานรองแสดง 2 สี, ตั้งรวมแสดงทุกเว็บ) + อีโมจิพัก + ทะเบียนกะ/เว็บ/แผนก |
| `bot/test_nick.py` | เทสทะเบียน + การหาเว็บ (`python bot/test_nick.py`) |
| `sql/enable_realtime.sql` | เปิด Realtime ให้ตารางที่บอทฟัง (รันครั้งเดียว) |
| `bot/auth.py` | รันครั้งเดียวเพื่อสร้าง `TELEGRAM_SESSION` (`python bot/auth.py`) |
| `Dockerfile` + `railway.json` | deploy บน Railway |

## กะ / เว็บ / แผนก มาจากหน้า "ตั้งค่าระบบ" ของ K36

บอทไม่ฝังรายชื่อกะ เว็บ แผนก ไว้ในโค้ดแล้ว — อ่านจากตาราง `settings` (`shifts`, `open_time_*`, `close_time_*`, `team_list`, `departments`, `roster_tabs`)
และสีเว็บจากหน้านับแชท (`chatcount_settings.webs`) เพิ่ม/ลบ/เปลี่ยนชื่อที่หน้าเว็บแล้วบอทตามเอง

บอททำงาน "ตอนมีเหตุ" ไม่วนเช็ค:
- แอดมินกดบันทึกในเว็บ → Supabase Realtime ส่งสัญญาณ → โหลดเฉพาะส่วนที่เปลี่ยน (ตาราง `settings` / `users` / `chatcount_settings`)
- ถึงเวลาเปิด-ปิดกะ (ตามหน้าตั้งค่าระบบ) → ปรับสีชื่อเป็นตารางของกะถัดไป
- สำรองทุก 5 นาที เผื่อสัญญาณหลุด (ตั้งที่ `WEB_NICK_SYNC_EVERY` / `DATA_POLL_EVERY` ใน `bot/main.py`)
- รีสตาร์ท/deploy แล้วบอท **เก็บตกข้อความ Telegram ที่พลาดไป** (เช่น กด "กลับที่นั่ง" ตอนบอทปิดอยู่) จากเวลาข้อความล่าสุดที่เห็น (`settings.botlink_tg_last_seen`) ย้อนหลังไม่เกิน 3 ชม.

ครั้งแรกให้รัน `sql/enable_realtime.sql` ใน Supabase ถ้าตารางไหนยังไม่ได้เปิด Realtime

## Environment variables (ตั้งใน Railway → Variables)

| ตัวแปร | จำเป็น | ความหมาย |
|---|---|---|
| `DISCORD_BOT_TOKEN` | ✅ | token บอท Discord |
| `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` / `TELEGRAM_PHONE` | ✅ | บัญชี Telegram |
| `TELEGRAM_SESSION` | ✅ | ได้จาก `python bot/auth.py` |
| `SUPABASE_URL` / `SUPABASE_KEY` | ✅ | ฐานข้อมูล K36 |
| `DISCORD_STATUS_CHANNEL_ID` | | ห้องแจ้งสถานะบอท + ห้องที่ใช้ `/status` ได้ |
| `TELEGRAM_TZ_OFFSET` | | โซนเวลาในข้อความ Telegram (ค่าเริ่มต้น `7` = เวลาไทย ไม่แปลง, ตั้ง `8` ถ้าบอทต้นทางเปลี่ยนเป็นเวลาจีน) |
| `BREAK_MSG_DELETE_AFTER` | | ลบข้อความพักหลังกลับที่นั่งกี่วินาที (ค่าเริ่มต้น `7200` = 2 ชม., `-1` = ไม่ลบ) |
| `CLEAR_ALLOWED_ROLES` | | role ที่ใช้ `/clear_break_messages` ได้ คั่นด้วย `,` (ค่าเริ่มต้น `PTT`) |
| `STREAM_ALERT` | | `0` = ปิดเตือนคนไม่แชร์จอ (ค่าเริ่มต้นเปิด: มีหน้างาน+อยู่ห้องทำงาน+ไม่แชร์จอ → แท็กทันที (≤10 วิ) แล้วซ้ำทุก 5 นาที · ติ๊กคนที่ไม่ต้องเตือนได้ในเว็บ K36 หน้า Discord → เตือนแชร์จอ) |
| `OVERDUE_ALERT` | | `0` = ปิดแจ้งเตือนพักเกินเวลา (ค่าเริ่มต้นเปิด) |
| `OVERDUE_REPEAT_MINUTES` | | ยังไม่กลับ → เตือนซ้ำทุกกี่นาที (ค่าเริ่มต้น `5`) |
| `OVERDUE_MAX_ALERTS` | | เตือนสูงสุดกี่ครั้งต่อการพัก (ค่าเริ่มต้น `0` = ไม่จำกัด เตือนจนกว่าจะกดกลับ) |
| `OVERDUE_PREWARN_MINUTES` | | เตือนล่วงหน้าก่อนครบเวลากี่นาที (ค่าเริ่มต้น `1`, `0` = ไม่เตือนล่วงหน้า) |
| ~~`BREAK_LIMITS`~~ | | *เลิกใช้แล้ว* — เวลาพักสูงสุดของแต่ละกิจกรรมตั้งจากหน้าเว็บ K36 → บอท Discord → เช็คอิน → ตั้งค่ากลุ่ม → แก้ไข (บอทรีโหลดเองทันที) |
| `NICK_STATUS` | | `0` = ปิดอีโมจิพักหน้าชื่อ (ค่าเริ่มต้นเปิด — บอทต้องมีสิทธิ์ Manage Nicknames) |
| `WEB_NICK` | | `0` = ปิดการใส่สีเว็บหน้าชื่อตามตารางหน้าที่ (ค่าเริ่มต้นเปิด) |
| `LOG_UNKNOWN_GROUPS` | | `1` = พิมพ์ chat_id ของกลุ่มที่ยังไม่ได้ตั้งค่า (ใช้ตอนหา chat_id กลุ่มใหม่) |

## รันในเครื่อง

```
pip install -r requirements.txt
python bot/main.py
```
