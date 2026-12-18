# Telegram Video Bot

Bot Telegram lấy video từ `viet69.limo`, `qmhsex.men` và `heovl.im`.

## Menu
- `/start`: Chọn 1 trong 3 trang (`Viet69`, `QMHSEX`, `HeoVL`).
  - **Viet69:** `Mới nhất`, `Sex Việt`, `Sinh viên`, `Video thành viên`.
  - **QMHSEX:** `Mới nhất` và toàn bộ danh mục/hashtag tại `/the-loai`.
  - **HeoVL:** `Đang HOT`, `Top ngày`, `Top tuần`, `Việt Nam`.
- `/stop`: Dừng lấy video ngay lập tức.
- Tự động theo dõi & cập nhật tên miền 24/24 qua `domain_watcher.py`.

## Chạy local (Windows PowerShell)
```powershell
cd "c:\Users\huygi\Downloads\Telegram Desktop\tele_video_bot"
python bot.py
```

## Deploy lên Render.com (Web Service)
1. Push thư mục `tele_video_bot` lên GitHub (`.gitignore` đã chặn `.env`, `state.json`, `domains.json`).
2. Trên Render: **New -> Web Service** (hoặc **Blueprint** dùng `render.yaml`):
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `python bot.py`
   - **Health Check Path:** `/health`
   - **Environment Variables:**
     - `BOT_TOKEN`: token từ BotFather
     - `ADMIN_CHAT_ID`: `7070538973`
     - `MAX_ITEMS_PER_FETCH`: `0`
   *(Render tự cấp `PORT` và `RENDER_EXTERNAL_URL` — bot tự bind `0.0.0.0:$PORT` và gắn URL HTTPS công khai vào nút **Xem ngay** để xem được trên cả điện thoại lẫn máy tính).*
3. Trên `console.cron-job.org`: tạo cron ping `GET https://<ten-app>.onrender.com/health` mỗi **5–10 phút** để giữ Render Free không ngủ.
