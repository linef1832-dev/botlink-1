-- เปิด Supabase Realtime ให้ตารางที่บอทฟังสัญญาณ "ตอนกดบันทึก" (รันครั้งเดียวใน Supabase → SQL Editor)
-- ตรวจก่อนว่าเปิดอยู่แล้วหรือยัง:
--   select tablename from pg_publication_tables where pubname = 'supabase_realtime';
-- ตารางไหนมีอยู่แล้ว ให้ตัดบรรทัดนั้นออก (เพิ่มซ้ำจะ error "already member")
alter publication supabase_realtime add table public.users;
alter publication supabase_realtime add table public.settings;
alter publication supabase_realtime add table public.chatcount_settings;
alter publication supabase_realtime add table public.telegram_groups;
