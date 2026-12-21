# Kiriin Discord Bot

## Yêu cầu
- Python 3.10 trở lên
- Discord bot application trong Discord Developer Portal
- Bật **Message Content Intent** và **Server Members Intent** trong Bot settings
- Khi mời bot, cấp các quyền phù hợp: Send Messages, Embed Links, Read Message History, Manage Channels, Kick Members, Ban Members, Manage Roles, Add Reactions. Chỉ cấp quyền cần thiết.

## Cài đặt
```bash
python3 -m venv .venv
source .venv/bin/activate   # macOS/Linux
python -m pip install -r requirements.txt
cp .env.example .env
```
Mở `.env`, dán token vào `DISCORD_TOKEN`. Không chia sẻ token công khai.
```bash
python bot.py
```
SQLite tự tạo `kiriin.sqlite3`. Hãy sao lưu file này để giữ KCoin, shop, hôn nhân, cấu hình và reaction roles.

## Prefix và slash
Prefix: `K` hoặc `k`, ví dụ `Khelp`, `kshop`, `Kdaily`.
Slash commands bắt đầu bằng `k`, ví dụ `/khelp`, `/kbalance`, `/kdaily`, `/kshop`, `/kticket`, `/kwerewolf`, `/ktienlen`, `/kkick`, `/kban`, `/kannounce`, `/kkisss`, `/kslap`, `/kpunch`, `/khug`, `/kpat`.
Slash commands có thể mất một lúc để hiện sau lần sync đầu tiên. Mời bot với scope `bot` và `applications.commands`.

## Lệnh chính
- `Khelp`
- `Kbalance [@member]`, `Kdaily`, `Kpay @member amount`
- `Kshop`, `Kbuy item`, `Kinventory [@member]`
- `Kkisss @member`, `Kslap @member`, `Kpunch @member`, `Khug @member`, `Kpat @member`
- `Kmarry @member`, `Kdivorce`
- `Kticket`, `Kclose`, `Ksetticketcategory @category`
- `Kkick @member [reason]`, `Kban @member [reason]`
- `Ksetwelcome #channel message`, `Ksetgoodbye #channel message`
- `Ksetwelcometitle title`, `Ksetgoodbyetitle title`
- `Ksetwelcomecolor #30343B`, `Ksetgoodbyecolor #30343B`
- `Kannounce #channel #5865F2 message`
- `Kcreatereactionroles description`; sau đó `Kreactionrole MESSAGE_ID 🎮 @Role`
- `Kwerewolf create|join|start`
- `Ktienlen create|join|start`

`Ksetwelcome` hỗ trợ `{user}` và `{server}`; `Ksetgoodbye` hỗ trợ `{user}` và `{server}`. Các lệnh cấu hình yêu cầu quyền Manage Server; announcement yêu cầu Manage Messages. Kick/ban cần quyền tương ứng và bot phải có vai trò cao hơn mục tiêu.

## Lưu ý về minigame
Bản này gửi **vai trò ma sói** và **bài Tiến lên** qua DM, không đăng bài/vai trò vào kênh chung. Đây là bản khung có tạo bàn, tham gia, chia vai/chia bài; **chưa có vòng chơi ma sói tự động, bỏ phiếu, xác thực lượt đánh hoặc luật đầy đủ của Tiến lên**. Người chơi phải mở DM với bot trước khi bắt đầu. Ticket có nút đóng và kiểm tra người tạo/quản trị.


## Shop, quà và tương tác (bản cập nhật)
- `Kshop`, `Kbuy <item>`, `Kinventory`
- `Kadditem <item_id> <price> <description>` — Manage Server/Administrator thêm hoặc cập nhật vật phẩm riêng cho server.
- `Ksetprice <item_id> <price>` — Manage Server/Administrator đổi giá vật phẩm riêng.
- `Kremoveitem <item_id>` — Manage Server/Administrator xóa vật phẩm riêng.
- `Kmarry @member`, sau đó `Kgift @partner <item_id>` để tặng quà cho người kết hôn; mỗi quà tăng 10 điểm thân mật.
- `Kintimacy [@partner]` xem điểm thân mật.
- `Kkiss @member`, `Klick @member`, `Kslap @member`, `Kpunch @member`, `Khug @member`, `Kpat @member`.
- `Ksetactiongif <kiss|lick|slap|punch|hug|pat> <direct_image_url>` — Manage Server/Administrator đặt GIF/ảnh cho hành động. Dùng `off` để xóa GIF.
- Các URL GIF cần là direct link công khai kết thúc bằng `.gif` (hoặc định dạng ảnh được hỗ trợ), không phải trang xem ảnh.

Các vật phẩm mặc định: `cookie`, `rose`, `plushie`, `chocolate`, `flower_bouquet`, `love_letter`, `ring`. Dữ liệu thân mật được lưu trong SQLite; bảng mới tự tạo khi bot khởi động.
