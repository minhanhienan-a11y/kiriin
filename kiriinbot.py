"""
Kiriin Discord Bot
Python 3.14 | discord.py 2.6+
Chú thích tiếng Việt: cấu hình được lưu trong SQLite; token đặt trong biến môi trường DISCORD_TOKEN.
"""
import os
import random
import re
import asyncio
import sqlite3
import io
from threading import Thread
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit

import aiohttp
import discord
from flask import Flask
from discord.ext import commands
from discord import app_commands
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
DB_PATH = os.getenv("KIRIIN_DB", "kiriin.sqlite3")

# Emoji mặc định cho các vật phẩm và hành động; quản lý server có thể đổi emoji từng món.
ITEM_EMOJIS = {
    "cookie": "🍪", "rose": "🌹", "plushie": "🧸", "chocolate": "🍫",
    "flower_bouquet": "💐", "love_letter": "💌", "ring": "💍",
    "cake": "🎂", "coffee": "☕", "star": "⭐", "crown": "👑",
    "teddy": "🧸", "heart": "💖", "gift": "🎁", "diamond": "💎",
    "potion": "🧪", "ticket": "🎟️", "book": "📚", "music_box": "🎵",
}
DEFAULT_ITEM_EMOJI = "🎁"
DEFAULT_ITEM_DESCRIPTIONS = {
    "cookie": "Bánh quy nhỏ xinh",
    "rose": "Một đóa hồng đỏ lãng mạn",
    "plushie": "Gấu bông mềm mại",
    "chocolate": "Socola ngọt ngào",
    "flower_bouquet": "Bó hoa dành tặng người thương",
    "love_letter": "Lá thư gửi gắm yêu thương",
    "ring": "Chiếc nhẫn của lời hứa",
}
ACTION_EMOJIS = {
    "kiss": "💋", "lick": "😛", "slap": "🖐️", "punch": "🥊",
    "hug": "🫂", "pat": "🐾",
}

# Lệnh người dùng ưu tiên Slash Commands (/khelp, /kshop, ...).
# Giữ callback prefix cũ trong code để tương thích nội bộ, nhưng prefix công khai đã tắt.
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.reactions = True

bot = commands.Bot(command_prefix="\u200b", case_insensitive=True, intents=intents, help_command=None)
tree = bot.tree


# -------------------- SQLite: dữ liệu tiền, kết hôn, cấu hình --------------------
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS wallets (
            guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, balance INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(guild_id,user_id));
        CREATE TABLE IF NOT EXISTS marriages (
            guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, partner_id INTEGER NOT NULL,
            since TEXT NOT NULL, PRIMARY KEY(guild_id,user_id));
        CREATE TABLE IF NOT EXISTS settings (
            guild_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
            PRIMARY KEY(guild_id,key));
        CREATE TABLE IF NOT EXISTS shop (
            guild_id INTEGER NOT NULL, item TEXT NOT NULL, price INTEGER NOT NULL,
            description TEXT NOT NULL DEFAULT '', emoji TEXT NOT NULL DEFAULT '🎁',
            PRIMARY KEY(guild_id,item));
        CREATE TABLE IF NOT EXISTS inventory (
            guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, item TEXT NOT NULL, amount INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(guild_id,user_id,item));
        CREATE TABLE IF NOT EXISTS intimacy (
            guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, partner_id INTEGER NOT NULL,
            points INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(guild_id,user_id,partner_id));
        CREATE TABLE IF NOT EXISTS reaction_roles (
            guild_id INTEGER NOT NULL, message_id INTEGER NOT NULL, emoji TEXT NOT NULL, role_id INTEGER NOT NULL,
            PRIMARY KEY(guild_id,message_id,emoji));
        CREATE TABLE IF NOT EXISTS tickets (
            channel_id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL, owner_id INTEGER NOT NULL, opened INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS autoresponders (
            guild_id INTEGER NOT NULL, trigger_key TEXT NOT NULL, trigger_display TEXT NOT NULL,
            response TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(guild_id, trigger_key));
        """)
        # Nâng cấp database cũ an toàn: thêm cột emoji mà không xóa dữ liệu người chơi.
        shop_columns = {row[1] for row in con.execute("PRAGMA table_info(shop)").fetchall()}
        if "emoji" not in shop_columns:
            con.execute("ALTER TABLE shop ADD COLUMN emoji TEXT NOT NULL DEFAULT '🎁'")
            # Chỉ chuyển các item cũ sang emoji mặc định một lần khi nâng cấp schema.
            for item_id, emoji_value in ITEM_EMOJIS.items():
                con.execute("UPDATE shop SET emoji=? WHERE lower(item)=?", (emoji_value, item_id))
            # Cập nhật mô tả tiếng Việt chỉ cho shop mặc định, không ghi đè mô tả riêng của server.
            for item_id, desc_value in DEFAULT_ITEM_DESCRIPTIONS.items():
                con.execute(
                    "UPDATE shop SET description=? WHERE guild_id=0 AND lower(item)=?",
                    (desc_value, item_id),
                )

        # Cửa hàng mặc định; mỗi server có KCoin riêng.
        default_items = [
            ("cookie", 25, "Bánh quy nhỏ xinh", "🍪"),
            ("rose", 100, "Một đóa hồng đỏ lãng mạn", "🌹"),
            ("plushie", 250, "Gấu bông mềm mại", "🧸"),
            ("chocolate", 75, "Socola ngọt ngào", "🍫"),
            ("flower_bouquet", 180, "Bó hoa dành tặng người thương", "💐"),
            ("love_letter", 120, "Lá thư gửi gắm yêu thương", "💌"),
            ("ring", 500, "Chiếc nhẫn của lời hứa", "💍"),
        ]
        con.executemany(
            "INSERT OR IGNORE INTO shop(guild_id,item,price,description,emoji) VALUES(0,?,?,?,?)",
            default_items,
        )

def setting(guild_id: int, key: str, default=None):
    with db() as con:
        row = con.execute("SELECT value FROM settings WHERE guild_id=? AND key=?", (guild_id,key)).fetchone()
        return row["value"] if row else default

def set_setting(guild_id: int, key: str, value: str):
    with db() as con:
        con.execute("INSERT INTO settings(guild_id,key,value) VALUES(?,?,?) ON CONFLICT(guild_id,key) DO UPDATE SET value=excluded.value",
                    (guild_id,key,str(value)))

def normalize_trigger(value: str) -> str:
    """Normalize whitespace and case for autoresponder triggers."""
    return re.sub(r"\s+", " ", (value or "").strip()).casefold()

def is_manager_interaction(interaction: discord.Interaction) -> bool:
    return bool(interaction.guild and isinstance(interaction.user, discord.Member) and is_manager(interaction.user))

def get_action_line(guild_id: Optional[int], action_name: str, author_mention: str, target_mention: str) -> str:
    """Build the action sentence from the per-server template or its default.

    {user} is positional: first occurrence = actor, second and later = target.
    Legacy placeholders {a}/{author} and {b}/{target} remain supported.
    """
    custom = setting(guild_id, f"action_text_{action_name}", "") if guild_id else ""
    templates = [line.strip() for line in (custom or "").splitlines() if line.strip()]
    template = random.choice(templates) if templates else random.choice(ACTION_LINES[action_name])

    user_token_index = 0
    def replace_user_token(_match):
        nonlocal user_token_index
        replacement = author_mention if user_token_index == 0 else target_mention
        user_token_index += 1
        return replacement

    template = re.sub(r"\{user\}", replace_user_token, template, flags=re.IGNORECASE)
    replacements = {
        "{author}": author_mention, "{target}": target_mention,
        "{a}": author_mention, "{b}": target_mention,
    }
    for marker, value in replacements.items():
        template = template.replace(marker, value)
    return template

def clean_direct_media_url(raw_url: str) -> Optional[str]:
    """Chuẩn hóa URL ảnh trực tiếp; bỏ ngoặc Markdown thường dính khi copy link."""
    url = (raw_url or "").strip().strip("<>").strip()
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme not in ("https", "http") or not parsed.netloc or not parsed.hostname:
        return None
    # Embed của Discord cần URL ảnh media trực tiếp, không phải trang xem GIF.
    image_exts = (".gif", ".png", ".jpg", ".jpeg", ".webp", ".avif")
    if not parsed.path.lower().endswith(image_exts):
        return None
    return url

def get_action_gif_url(guild_id: int, action_name: str) -> Optional[str]:
    """Đọc GIF đã cài. Có hỗ trợ một số key cũ, nhưng key hiện tại luôn ưu tiên."""
    primary_key = f"action_gif_{action_name}"
    value = setting(guild_id, primary_key, None)
    if value is not None:
        return clean_direct_media_url(value) if value.strip() else None
    # Tương thích dữ liệu nếu server từng dùng các bản bot cũ.
    for legacy_key in (f"actiongif_{action_name}", f"gif_{action_name}"):
        value = setting(guild_id, legacy_key, None)
        if value and value.strip():
            direct_url = clean_direct_media_url(value)
            if direct_url:
                return direct_url
    return None

def make_action_embed(guild_id: Optional[int], action_name: str, line: str) -> discord.Embed:
    """Tạo embed nội dung; GIF sẽ được tải lên Discord như attachment để hiển thị ổn định."""
    description = f"{line}\n\n✨ *A little Kiriin moment*"
    color = 0x7896B8 if action_name in ("kiss", "lick", "hug", "pat") else 0x526B86
    em = embed(f"{ACTION_EMOJIS.get(action_name, '✨')} {action_name.title()} time!", description, color)
    gif_url = get_action_gif_url(guild_id, action_name) if guild_id else None
    if gif_url:
        em.set_footer(text="🎞️ Custom interaction GIF set by a server manager")
    else:
        em.set_footer(text=f"Kiriin • Managers can set a GIF with Ksetactiongif {action_name} <link_ảnh_trực_tiếp>")
    return em


_MAX_ACTION_IMAGE_BYTES = 7 * 1024 * 1024  # Giữ dưới giới hạn upload phổ biến của Discord.

async def download_action_image(url: str) -> tuple[bytes, str]:
    """Tải media từ URL và xác minh nội dung thật sự là ảnh trước khi gửi lên Discord."""
    timeout = aiohttp.ClientTimeout(total=15, connect=5)
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; KiriinDiscordBot/1.0)",
        "Accept": "image/gif,image/webp,image/png,image/jpeg,image/*;q=0.8,*/*;q=0.5",
    }
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url, allow_redirects=True) as response:
            if response.status != 200:
                raise ValueError(f"Nguồn GIF trả về HTTP {response.status}")
            length = response.headers.get("Content-Length")
            if length and length.isdigit() and int(length) > _MAX_ACTION_IMAGE_BYTES:
                raise ValueError("Ảnh vượt quá 7 MB")
            body = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                body.extend(chunk)
                if len(body) > _MAX_ACTION_IMAGE_BYTES:
                    raise ValueError("Ảnh vượt quá 7 MB")
    data = bytes(body)
    # Xác minh bằng magic bytes; đừng chỉ tin phần mở rộng của đường dẫn.
    if data.startswith((b"GIF87a", b"GIF89a")):
        ext = "gif"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    elif data.startswith(b"\xff\xd8\xff"):
        ext = "jpg"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        ext = "webp"
    else:
        raise ValueError("URL không trả về ảnh GIF/PNG/JPEG/WebP trực tiếp; có thể đây là trang xem GIF")
    return data, ext


async def make_action_payload(guild_id: Optional[int], action_name: str, line: str):
    """Trả về embed và file ảnh đính kèm; attachment:// giúp Discord hiển thị GIF thực tế."""
    em = make_action_embed(guild_id, action_name, line)
    gif_url = get_action_gif_url(guild_id, action_name) if guild_id else None
    if not gif_url:
        return em, None
    try:
        data, ext = await download_action_image(gif_url)
        filename = f"kiriin-{action_name}.{ext}"
        em.set_image(url=f"attachment://{filename}")
        return em, discord.File(io.BytesIO(data), filename=filename)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        # Không giả vờ rằng GIF đã được hiển thị nếu nguồn không tải được.
        em.set_footer(text="⚠️ GIF đã cài nhưng không tải được. Quản lý hãy đặt lại bằng URL ảnh trực tiếp.")
        em.add_field(name="Lỗi GIF", value=str(exc)[:900], inline=False)
        print(f"Action GIF load failed ({action_name}): {type(exc).__name__}: {exc}")
        return em, None

def item_emoji(item: str, stored_emoji: Optional[str] = None) -> str:
    """Trả emoji đã lưu; nếu thiếu thì đoán theo mã vật phẩm."""
    if stored_emoji and stored_emoji.strip():
        return stored_emoji.strip()
    return ITEM_EMOJIS.get(item.lower().strip(), DEFAULT_ITEM_EMOJI)

def fetch_shop_items(guild_id: int):
    """Gộp shop mặc định và shop riêng, ưu tiên giá/emoji đã tùy chỉnh của server."""
    with db() as con:
        rows = con.execute(
            "SELECT guild_id,item,price,description,emoji FROM shop "
            "WHERE guild_id IN (?,0) ORDER BY CASE WHEN guild_id=0 THEN 0 ELSE 1 END, price, item",
            (guild_id,),
        ).fetchall()
    items = {}
    for row in rows:
        items[row["item"].lower()] = dict(row)
    return sorted(items.values(), key=lambda r: (int(r["price"]), r["item"].lower()))

def get_shop_item(guild_id: int, item: str):
    wanted = item.lower().strip()
    return next((r for r in fetch_shop_items(guild_id) if r["item"].lower() == wanted), None)


# Điểm thân mật mặc định khi tặng quà; quản lý server có thể tùy chỉnh theo từng món.
DEFAULT_GIFT_POINTS = {
    "cookie": 2, "rose": 5, "chocolate": 8,
    "flower_bouquet": 15, "ring": 30,
}

def gift_points(guild_id: int, item: str) -> int:
    key = "gift_points:" + item.lower().strip()
    fallback = DEFAULT_GIFT_POINTS.get(item.lower().strip(), 1)
    try:
        return max(0, int(setting(guild_id, key, str(fallback))))
    except (TypeError, ValueError):
        return fallback

def get_balance(guild_id: int, user_id: int) -> int:
    with db() as con:
        row = con.execute("SELECT balance FROM wallets WHERE guild_id=? AND user_id=?", (guild_id,user_id)).fetchone()
        return int(row["balance"]) if row else 0

def change_balance(guild_id: int, user_id: int, delta: int):
    with db() as con:
        con.execute("INSERT OR IGNORE INTO wallets(guild_id,user_id,balance) VALUES(?,?,0)", (guild_id,user_id))
        con.execute("UPDATE wallets SET balance=MAX(0,balance+?) WHERE guild_id=? AND user_id=?", (delta,guild_id,user_id))

def is_manager(member: discord.Member) -> bool:
    return member.guild_permissions.manage_guild or member.guild_permissions.administrator

def manager_only():
    async def predicate(ctx):
        return isinstance(ctx.author, discord.Member) and is_manager(ctx.author)
    return commands.check(predicate)

def embed(title: str, description: str = "", color: int = 0x34465C):
    return discord.Embed(title=title, description=description, color=color, timestamp=datetime.now(timezone.utc))

async def send_private(interaction: discord.Interaction, content=None, *, embed_obj=None, file=None, ephemeral=True):
    # Phản hồi ephemeral để không phát tán nội dung nhạy cảm trong kênh công khai.
    if interaction.response.is_done():
        await interaction.followup.send(content=content, embed=embed_obj, file=file, ephemeral=ephemeral)
    else:
        await interaction.response.send_message(content=content, embed=embed_obj, file=file, ephemeral=ephemeral)


# -------------------- Khi khởi động --------------------
_slash_sync_done = False

@bot.event
async def on_ready():
    global _slash_sync_done
    init_db()
    # Chỉ đăng ký slash command ở phạm vi server (guild) để tránh một lệnh
    # xuất hiện hai lần do đồng thời tồn tại bản global và guild-scoped.
    if not _slash_sync_done and bot.guilds:
        guild_refs = [discord.Object(id=guild.id) for guild in bot.guilds]

        # Sao chép định nghĩa lệnh sang từng server TRƯỚC KHI dọn bản global.
        for guild_ref in guild_refs:
            tree.copy_global_to(guild=guild_ref)

        # Xóa bản global cũ trên Discord. Nếu giữ cả global và guild commands,
        # autocomplete có thể liệt kê cùng tên hai lần.
        try:
            tree.clear_commands(guild=None)
            await tree.sync()
            print("Global slash commands cleared to prevent duplicate entries.")
        except Exception as exc:
            print(f"Global slash cleanup FAILED: {type(exc).__name__}: {exc}")

        # Đồng bộ một bản cho mỗi server; guild sync có hiệu lực nhanh hơn.
        for guild in bot.guilds:
            try:
                guild_ref = discord.Object(id=guild.id)
                synced = await tree.sync(guild=guild_ref)
                print(f"Slash sync OK: guild={guild.name!r} id={guild.id} commands={len(synced)}")
            except Exception as exc:
                print(f"Slash sync FAILED: guild={guild.name!r} id={guild.id}: {type(exc).__name__}: {exc}")
        _slash_sync_done = True
    print(f"Kiriin online: {bot.user} | guilds={len(bot.guilds)}")
    print("Kiriin is ready.")

# Ghi nhớ cooldown nhẹ để tránh autoresponder spam khi người dùng gửi liên tiếp.
_autoresponder_cooldowns: dict[tuple[int, int, int, str], float] = {}

async def try_autorespond(message: discord.Message) -> None:
    if not message.guild or not message.content.strip():
        return
    normalized = normalize_trigger(message.content)
    with db() as con:
        rows = con.execute(
            "SELECT trigger_key, trigger_display, response FROM autoresponders WHERE guild_id=?",
            (message.guild.id,),
        ).fetchall()
    # Ưu tiên cụm từ dài hơn nếu nhiều trigger trùng trong cùng một câu.
    rows = sorted(rows, key=lambda row: len(row["trigger_key"]), reverse=True)
    now = asyncio.get_running_loop().time()
    for row in rows:
        trigger = row["trigger_key"]
        if trigger and trigger in normalized:
            key = (message.guild.id, message.channel.id, message.author.id, trigger)
            if now - _autoresponder_cooldowns.get(key, 0.0) < 3.0:
                return
            _autoresponder_cooldowns[key] = now
            try:
                await message.channel.send(
                    row["response"][:2000],
                    allowed_mentions=discord.AllowedMentions.none(),
                    reference=message,
                    mention_author=False,
                )
            except (discord.Forbidden, discord.HTTPException) as exc:
                print(f"Autoresponder send failed in guild {message.guild.id}: {type(exc).__name__}: {exc}")
            return

async def try_kverify(message: discord.Message) -> bool:
    """Xử lý từ khóa xác minh; thành công thì xóa tin nhắn và cấp role trong im lặng."""
    if not message.guild or not isinstance(message.author, discord.Member):
        return False
    keyword = setting(message.guild.id, "kverify_keyword", "")
    role_id = setting(message.guild.id, "kverify_role_id", "")
    channel_id = setting(message.guild.id, "kverify_channel_id", "")
    # Chỉ xử lý từ khóa trong đúng kênh đã thiết lập.
    try:
        if not channel_id or message.channel.id != int(channel_id):
            return False
    except (TypeError, ValueError):
        return False
    if not keyword or not role_id or message.content.strip().casefold() != keyword.casefold():
        return False
    member = message.author
    guild_me = message.guild.me
    if not guild_me or member.bot or member.top_role >= guild_me.top_role:
        return False
    try:
        role = message.guild.get_role(int(role_id))
    except (TypeError, ValueError):
        return False
    if not role or role.is_default() or role.managed or role >= guild_me.top_role:
        return False
    if not guild_me.guild_permissions.manage_messages or not guild_me.guild_permissions.manage_roles:
        return False
    try:
        await message.delete()
        if role not in member.roles:
            await member.add_roles(role, reason="Kiriin verification keyword")
        return True
    except (discord.Forbidden, discord.HTTPException) as exc:
        print(f"Kverify failed in guild {message.guild.id}: {type(exc).__name__}: {exc}")
        return False


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return
    # Từ khóa xác minh được xử lý trước autoresponder; không gửi phản hồi công khai.
    if await try_kverify(message):
        return
    # Nếu là lệnh bot, xử lý lệnh và không kích hoạt autoresponder bởi nội dung của lệnh.
    ctx = await bot.get_context(message)
    if ctx.valid:
        await bot.invoke(ctx)
        return
    await try_autorespond(message)

@bot.event
async def on_member_join(member: discord.Member):
    channel_id = setting(member.guild.id, "welcome_channel")
    if not channel_id:
        return
    channel = member.guild.get_channel(int(channel_id))
    if not channel:
        print(f"Welcome failed: channel {channel_id} not found in guild {member.guild.id}")
        return
    title = setting(member.guild.id, "welcome_title", "🌷 Chào mừng thành viên mới!")
    body = setting(member.guild.id, "welcome_body", "Xin chào {user}, chào mừng bạn đến với **{server}**! ✨")
    color = int(setting(member.guild.id, "welcome_color", "3158064"))
    em = embed(title, body.format(user=member.mention, server=member.guild.name), color)
    media_url = setting(member.guild.id, "welcome_image", "")
    gif_file = None
    if media_url:
        try:
            data, ext = await download_action_image(media_url)
            filename = f"kiriin-welcome.{ext}"
            em.set_image(url=f"attachment://{filename}")
            gif_file = discord.File(io.BytesIO(data), filename=filename)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            em.set_footer(text="⚠️ Welcome GIF không tải được; quản lý cần kiểm tra link ảnh trực tiếp.")
            print(f"Welcome GIF load failed (guild {member.guild.id}): {type(exc).__name__}: {exc}")
    await channel.send(embed=em, file=gif_file) if gif_file else await channel.send(embed=em)

@bot.event
async def on_member_remove(member: discord.Member):
    channel_id = setting(member.guild.id, "goodbye_channel")
    if not channel_id:
        return
    channel = member.guild.get_channel(int(channel_id))
    if not channel:
        print(f"Goodbye failed: channel {channel_id} not found in guild {member.guild.id}")
        return
    title = setting(member.guild.id, "goodbye_title", "🍂 Một người bạn đã rời server")
    body = setting(member.guild.id, "goodbye_body", "Tạm biệt {user}. Mong sớm gặp lại bạn tại **{server}** 💗")
    color = int(setting(member.guild.id, "goodbye_color", "3158064"))
    em = embed(title, body.format(user=member.display_name, server=member.guild.name), color)
    media_url = setting(member.guild.id, "goodbye_image", "")
    gif_file = None
    if media_url:
        try:
            data, ext = await download_action_image(media_url)
            filename = f"kiriin-goodbye.{ext}"
            em.set_image(url=f"attachment://{filename}")
            gif_file = discord.File(io.BytesIO(data), filename=filename)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            em.set_footer(text="⚠️ Goodbye GIF không tải được; quản lý cần kiểm tra link ảnh trực tiếp.")
            print(f"Goodbye GIF load failed (guild {member.guild.id}): {type(exc).__name__}: {exc}")
    await channel.send(embed=em, file=gif_file) if gif_file else await channel.send(embed=em)


# -------------------- Help: thông báo lạnh, ngắn, máy móc --------------------
HELP_TEXT = (
    "## 🌸 Kiriin • Slash Commands\n\n"
    "### 💰 KCoin & Shop\n"
    "`/kbalance` · `/kdaily` · `/kpay` · `/kshop` · `/kbuy` · `/kadditem` · `/ksetprice` · `/kremoveitem` · `/kinventory` · `/kgift` · `/ksetgiftpoints` · `/ksetitememoji` · `/kintimacy`\n\n"
    "### 💞 Relationship & Actions\n"
    "`/kkiss` · `/klick` · `/kslap` · `/kpunch` · `/khug` · `/kpat` · `/kmarry` · `/kdivorce`\n"
    "`/ksetactiongif` · `/ksetactiontext`\n\n"
    "### 🛠️ Server Management (Manage Server/Administrator where required)\n"
    "`/ksetwelcome` · `/ksetgoodbye` · `/ksetgif` · `/ksetwelcometitle` · `/ksetgoodbyetitle` · `/ksetwelcomecolor` · `/ksetgoodbyecolor`\n"
    "`/kverify` · `/kverify-edit` · `/kverify-remove` · `/kverify-list` · `/kannounce` · `/kkick` · `/kban` · `/kticket` · `/ksetticketcategory` · `/kclose` · `/kreactionrole` · `/kcreatereactionroles`\n"
    "`/kautoresponder add` · `/kautoresponder edit` · `/kautoresponder remove` · `/kautoresponder list`\n\n"
    "### 🎮 Minigames & Support\n"
    "`/kwerewolf` · `/ktienlen` · `/kticket` · `/khelp`\n\n"
    "Use Discord's `/` command menu to select a command and fill in its options."
)

@bot.command(name="help")
async def prefix_help(ctx):
    em = embed("🌸 Kiriin • Trợ giúp", HELP_TEXT, 0x6E89A8)
    em.set_footer(text="Kiriin Bot • Chơi vui, cư xử dễ thương nha 💖")
    await ctx.send(embed=em)

@tree.command(name="khelp", description="Xem danh sách lệnh Kiriin 🌸")
async def slash_help(interaction: discord.Interaction):
    em = embed("🌸 Kiriin • Trợ giúp", HELP_TEXT, 0x6E89A8)
    em.set_footer(text="Kiriin Bot • Chơi vui, cư xử dễ thương nha 💖")
    await send_private(interaction, embed_obj=em)


# -------------------- KCoin và shop --------------------
@bot.command(name="balance", aliases=["bal", "coin"])
async def balance(ctx, member: Optional[discord.Member] = None):
    member = member or ctx.author
    await ctx.send(embed=embed("💰 Ví KCoin", f"👤 **{member.display_name}**\n🪙 Số dư: **{get_balance(ctx.guild.id, member.id):,} KCoin**", 0x829BB7))

@tree.command(name="kbalance", description="Xem số dư KCoin 💰")
@app_commands.describe(member="Thành viên muốn xem số dư (không bắt buộc)")
async def slash_balance(interaction: discord.Interaction, member: Optional[discord.Member] = None):
    if not interaction.guild:
        return await send_private(interaction, "This command requires a server.")
    member = member or interaction.user
    await send_private(interaction, embed_obj=embed("💰 Ví KCoin", f"👤 **{member.display_name}**\n🪙 Số dư: **{get_balance(interaction.guild.id, member.id):,} KCoin**", 0x829BB7))

@bot.command(name="daily")
async def daily(ctx):
    key = f"daily_{ctx.author.id}"
    today = datetime.now(timezone.utc).date().isoformat()
    if setting(ctx.guild.id, key) == today:
        return await ctx.reply("🌞 Bạn đã nhận KCoin hôm nay rồi nhé! Hẹn gặp lại ngày mai 💛")
    set_setting(ctx.guild.id, key, today)
    change_balance(ctx.guild.id, ctx.author.id, 250)
    await ctx.reply("🎁 Điểm danh thành công! Bạn nhận được **+250 KCoin** 🪙✨")

@tree.command(name="kdaily", description="Nhận 250 KCoin mỗi ngày 🎁")
async def slash_daily(interaction: discord.Interaction):
    if not interaction.guild:
        return await send_private(interaction, "This command requires a server.")
    key = f"daily_{interaction.user.id}"
    today = datetime.now(timezone.utc).date().isoformat()
    if setting(interaction.guild.id, key) == today:
        return await send_private(interaction, "🌞 Bạn đã nhận KCoin hôm nay rồi nhé! Hẹn gặp lại ngày mai 💛")
    set_setting(interaction.guild.id, key, today)
    change_balance(interaction.guild.id, interaction.user.id, 250)
    await send_private(interaction, "🎁 Điểm danh thành công! Bạn nhận được **+250 KCoin** 🪙✨")

@bot.command(name="pay")
async def pay(ctx, member: discord.Member, amount: int):
    if member.bot or member.id == ctx.author.id or amount <= 0:
        return await ctx.reply("⚠️ Người nhận hoặc số KCoin chưa hợp lệ. Hãy kiểm tra lại nhé.")
    if get_balance(ctx.guild.id, ctx.author.id) < amount:
        return await ctx.reply("💸 Bạn chưa đủ KCoin cho giao dịch này.")
    change_balance(ctx.guild.id, ctx.author.id, -amount)
    change_balance(ctx.guild.id, member.id, amount)
    await ctx.send(embed=embed("💸 Chuyển KCoin thành công!", f"🙋 **Người gửi:** {ctx.author.mention}\n🎁 **Người nhận:** {member.mention}\n🪙 **Số tiền:** `{amount:,} KCoin`", 0x5D8FA6))

def shop_embed(guild_id: int):
    rows = fetch_shop_items(guild_id)
    if not rows:
        description = "Cửa hàng đang nghỉ một chút. Quản lý hãy thêm vật phẩm nhé! 🛍️"
    else:
        lines = [
            f"{item_emoji(r['item'], r.get('emoji'))} **{r['item'].replace('_', ' ').title()}** · `{int(r['price']):,} KCoin`\n╰ {r['description'] or 'Một món quà xinh xắn ✨'}"
            for r in rows
        ]
        description = "\n\n".join(lines)
    em = embed("🛍️ KIRIIN SHOP", "✨ *Một món quà nhỏ có thể làm ngày hôm nay vui hơn!*\n\n" + description, 0x6E89A8)
    em.set_footer(text="Dùng Kbuy <mã_vật_phẩm> để mua • KCoin là tiền tệ của server")
    return em

@bot.command(name="shop")
async def shop(ctx):
    await ctx.send(embed=shop_embed(ctx.guild.id))

@bot.command(name="additem")
@manager_only()
async def add_shop_item(ctx, item: str, price: int, *, description: str = "A gift item"):
    item = item.lower().strip()
    if not re.fullmatch(r"[a-z0-9_-]{2,32}", item) or price < 0:
        return await ctx.reply("⚠️ Mã món đồ dài 2–32 ký tự, chỉ gồm chữ thường, số, `_` hoặc `-`; giá không được âm nhé.")
    with db() as con:
        con.execute("INSERT INTO shop(guild_id,item,price,description,emoji) VALUES(?,?,?,?,?) ON CONFLICT(guild_id,item) DO UPDATE SET price=excluded.price,description=excluded.description",
                    (ctx.guild.id,item,price,description,item_emoji(item)))
    await ctx.reply(f"✅ Đã thêm/cập nhật {item_emoji(item)} **{item}** — `{price:,} KCoin`.\n📝 {description}")

@bot.command(name="setitememoji")
@manager_only()
async def set_item_emoji(ctx, item: str, emoji: str):
    """Đổi emoji của vật phẩm trong shop server; emoji có thể là Unicode hoặc emoji server."""
    if len(emoji) > 64 or not emoji.strip():
        return await ctx.reply("⚠️ Emoji không hợp lệ. Hãy dùng một emoji, ví dụ `🌹` hoặc `🎁`.")
    current = get_shop_item(ctx.guild.id, item)
    if not current:
        return await ctx.reply("🔎 Không tìm thấy vật phẩm. Hãy dùng `Kadditem` để thêm trước nhé.")
    # Tạo bản ghi server-level khi item đang kế thừa từ shop mặc định (guild_id=0).
    with db() as con:
        con.execute(
            "INSERT INTO shop(guild_id,item,price,description,emoji) VALUES(?,?,?,?,?) "
            "ON CONFLICT(guild_id,item) DO UPDATE SET emoji=excluded.emoji",
            (ctx.guild.id, current["item"], current["price"], current["description"], emoji.strip()),
        )
    await ctx.reply(f"🎨 Đã đổi emoji cho **{current['item']}**: {emoji.strip()} ✅")

@bot.command(name="setprice")
@manager_only()
async def set_shop_price(ctx, item: str, price: int):
    if price < 0:
        return await ctx.reply("⚠️ Giá vật phẩm phải từ **0 KCoin** trở lên.")
    current = get_shop_item(ctx.guild.id, item)
    if not current:
        return await ctx.reply("🔎 Không tìm thấy vật phẩm. Hãy dùng `Kadditem` để thêm trước nhé.")
    with db() as con:
        con.execute(
            "INSERT INTO shop(guild_id,item,price,description,emoji) VALUES(?,?,?,?,?) "
            "ON CONFLICT(guild_id,item) DO UPDATE SET price=excluded.price",
            (ctx.guild.id, current["item"], price, current["description"], item_emoji(current["item"], current.get("emoji"))),
        )
    await ctx.reply(f"🏷️ Đã cập nhật giá {item_emoji(current['item'], current.get('emoji'))} **{item}** thành `{price:,} KCoin` ✅")

@bot.command(name="setgiftpoints")
@manager_only()
async def set_gift_points(ctx, item: str, points: int):
    """Manage Server: configure intimacy points granted by gifting an item."""
    if points < 0 or points > 100000:
        return await ctx.reply("⚠️ Gift points must be between 0 and 100000.")
    current = get_shop_item(ctx.guild.id, item)
    if not current:
        return await ctx.reply("🔎 Item not found. Add it to the shop first with `Kadditem`.")
    set_setting(ctx.guild.id, "gift_points:" + current["item"].lower(), str(points))
    await ctx.reply(f"💗 Gift value updated: {item_emoji(current['item'], current.get('emoji'))} **{current['item']}** gives **+{points} intimacy**.")

@bot.command(name="removeitem")
@manager_only()
async def remove_shop_item(ctx, item: str):
    with db() as con:
        cur = con.execute("DELETE FROM shop WHERE guild_id=? AND lower(item)=?", (ctx.guild.id,item.lower()))
        if cur.rowcount == 0:
            return await ctx.reply("🔎 Không tìm thấy vật phẩm trong shop server.")
    await ctx.reply(f"🗑️ Đã xóa **{item}** khỏi shop server.")

@bot.command(name="buy")
async def buy(ctx, *, item: str):
    item = item.lower().strip()
    with db() as con:
        row = con.execute("SELECT item,price,emoji FROM shop WHERE guild_id IN (?,0) AND lower(item)=? ORDER BY guild_id DESC LIMIT 1", (ctx.guild.id,item)).fetchone()
        if not row:
            return await ctx.reply("🔎 Chưa tìm thấy món này trong shop. Dùng `Kshop` để xem danh sách nhé.")
        price = int(row["price"])
        con.execute("INSERT OR IGNORE INTO wallets(guild_id,user_id,balance) VALUES(?,?,0)", (ctx.guild.id,ctx.author.id))
        cur = con.execute("UPDATE wallets SET balance=balance-? WHERE guild_id=? AND user_id=? AND balance>=?",
                          (price,ctx.guild.id,ctx.author.id,price))
        if cur.rowcount == 0:
            return await ctx.reply("💸 Bạn chưa đủ KCoin cho giao dịch này.")
        con.execute("INSERT INTO inventory(guild_id,user_id,item,amount) VALUES(?,?,?,1) ON CONFLICT(guild_id,user_id,item) DO UPDATE SET amount=amount+1",
                    (ctx.guild.id,ctx.author.id,row["item"]))
    await ctx.send(embed=embed("🛒 Mua hàng thành công!", f"Bạn vừa nhận được {item_emoji(row['item'], row['emoji'])} **{row['item'].replace('_', ' ').title()}**!\n🪙 Đã thanh toán: `{price:,} KCoin`\n🎒 Món đồ đã được thêm vào túi của bạn.", 0x5D8FA6))

@bot.command(name="inventory", aliases=["inv"])
async def inventory(ctx, member: Optional[discord.Member] = None):
    member = member or ctx.author
    with db() as con:
        rows = con.execute("SELECT item,amount FROM inventory WHERE guild_id=? AND user_id=? AND amount>0 ORDER BY item", (ctx.guild.id,member.id)).fetchall()
    if rows:
        desc = "\n".join(f"{item_emoji(r['item'], (get_shop_item(ctx.guild.id, r['item']) or {}).get('emoji'))} **{r['item'].replace('_', ' ').title()}** × `{r['amount']}`" for r in rows)
    else:
        desc = "🎒 Túi đồ đang trống. Ghé **Kshop** chọn một món xinh xắn nhé!"
    em = embed(f"🎒 Túi đồ của {member.display_name}", desc, 0x718AA8)
    em.set_footer(text="Tặng vật phẩm cho người kết hôn bằng Kgift @đối_tượng_kết_hôn <vật_phẩm>")
    await ctx.send(embed=em)


@bot.command(name="gift")
async def gift(ctx, member: discord.Member, *, item: str):
    if member.id == ctx.author.id or member.bot:
        return await ctx.reply("💌 Hãy chọn một thành viên khác làm người nhận quà nhé!")
    item = item.lower().strip()
    item_data = get_shop_item(ctx.guild.id, item)
    if not item_data:
        return await ctx.reply("🔎 Không tìm thấy vật phẩm này trong shop. Dùng `Kshop` để xem tên món chính xác nhé.")
    with db() as con:
        inv = con.execute(
            "SELECT amount FROM inventory WHERE guild_id=? AND user_id=? AND lower(item)=?",
            (ctx.guild.id, ctx.author.id, item),
        ).fetchone()
        if not inv or inv["amount"] < 1:
            return await ctx.reply("🎒 Bạn chưa có món này. Hãy ghé `Kshop` mua trước nhé!")
        # Trừ vật phẩm và cập nhật điểm trong cùng giao dịch SQLite.
        con.execute(
            "UPDATE inventory SET amount=amount-1 WHERE guild_id=? AND user_id=? AND lower(item)=? AND amount>0",
            (ctx.guild.id, ctx.author.id, item),
        )
        points_added = gift_points(ctx.guild.id, item_data["item"])
        for uid, pid in ((ctx.author.id, member.id), (member.id, ctx.author.id)):
            con.execute(
                "INSERT INTO intimacy(guild_id,user_id,partner_id,points) VALUES(?,?,?,?) "
                "ON CONFLICT(guild_id,user_id,partner_id) DO UPDATE SET points=points+excluded.points",
                (ctx.guild.id, uid, pid, points_added),
            )
        points = con.execute(
            "SELECT points FROM intimacy WHERE guild_id=? AND user_id=? AND partner_id=?",
            (ctx.guild.id, ctx.author.id, member.id),
        ).fetchone()["points"]
    emoji_value = item_emoji(item_data["item"], item_data.get("emoji"))
    await ctx.send(embed=embed(
        "🎁 A little gift for you!",
        f"{ctx.author.mention} gifted {emoji_value} **{item_data['item'].replace('_', ' ').title()}** to {member.mention}!\n\n"
        f"💗 Intimacy **+{points_added}**\n💕 Your pair total: **{points} points**\n🎒 One item was removed from the sender's inventory.",
        0x5D8FA6,
    ))

@bot.command(name="intimacy", aliases=["closeness"])
async def intimacy(ctx, member: Optional[discord.Member] = None):
    member = member or ctx.author
    with db() as con:
        row = con.execute("SELECT points FROM intimacy WHERE guild_id=? AND user_id=? AND partner_id=?",
                          (ctx.guild.id, ctx.author.id, member.id)).fetchone()
    if not row:
        return await ctx.reply(f"💗 You and {member.display_name} have no intimacy points yet. Send them a gift with `Kgift` to get started!")
    await ctx.send(embed=embed("💞 Pair Intimacy", f"💕 You and {member.mention} have **{row['points']} intimacy points**.\n✨ Keep sharing lovely moments!", 0x718AA8))

# -------------------- Tương tác giữa người dùng --------------------
ACTION_LINES = {
    "kiss": ["{a} gives {b} a sweet little kiss. 💋", "{a} gently kisses {b}. 💗"],
    "lick": ["{a} playfully licks {b}. 😛", "{a} gives {b} a silly little lick! ✨"],
    "slap": ["{a} gives {b} a playful slap. 🖐️", "{a} delivers a dramatic anime-style slap to {b}! 💫"],
    "punch": ["{a} throws a playful punch at {b}! 🥊", "{a} lands a cartoon-style punch on {b}. 💥"],
    "hug": ["{a} gives {b} a warm hug. 🫂", "{a} pulls {b} into a cozy little hug. 💙"],
    "pat": ["{a} gently pats {b} on the head. 🐾", "{a} gives {b} a soft headpat. ✨"]
}
async def action(ctx, target, kind):
    if target.id == ctx.author.id:
        return await ctx.reply("🙈 Bạn không thể dùng hành động này lên chính mình. Chọn một người bạn nhé!")
    guild_id = ctx.guild.id if ctx.guild else None
    line = get_action_line(guild_id, kind, ctx.author.mention, target.mention)
    em, gif_file = await make_action_payload(guild_id, kind, line)
    await ctx.send(embed=em, file=gif_file)

@bot.command(name="setactiongif")
@manager_only()
async def set_action_gif(ctx, action_name: str, *, url: str):
    action_name = action_name.lower().strip()
    if action_name not in ACTION_LINES:
        return await ctx.reply("⚠️ Hành động hợp lệ: `kiss`, `lick`, `slap`, `punch`, `hug`, `pat`.")
    if url.lower().strip() in ("off", "none", "clear"):
        set_setting(ctx.guild.id, f"action_gif_{action_name}", "")
        return await ctx.reply(f"🧹 Đã xóa GIF của hành động **{action_name}**.")
    direct_url = clean_direct_media_url(url)
    if not direct_url:
        return await ctx.reply(
            "🎞️ Link này chưa phải URL ảnh trực tiếp. Hãy dùng **Copy Image Address** và dán link có đuôi "
            "`.gif`, `.png`, `.jpg`, `.jpeg`, `.webp` hoặc `.avif`. Link trang xem GIF như `tenor.com/view/...` "
            "sẽ không hiển thị trong embed."
        )
    set_setting(ctx.guild.id, f"action_gif_{action_name}", direct_url)
    preview, gif_file = await make_action_payload(ctx.guild.id, action_name, "✅ GIF đã lưu — đây là bản xem trước.")
    await ctx.reply(f"🎞️ Đã cài GIF cho **{action_name}**. Mình gửi bản xem trước để bạn kiểm tra:", embed=preview, file=gif_file)

@tree.command(name="ksetactiongif", description="Cài hoặc xóa GIF cho một hành động (quản lý server) 🎞️")
@app_commands.describe(action_name="Hành động muốn cài GIF", url="URL ảnh trực tiếp; nhập off để xóa")
@app_commands.choices(action_name=[
    app_commands.Choice(name=kind.title(), value=kind)
    for kind in ("kiss", "lick", "slap", "punch", "hug", "pat")
])
async def slash_set_action_gif(interaction: discord.Interaction, action_name: app_commands.Choice[str], url: str):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return await send_private(interaction, "⚠️ Lệnh này chỉ dùng trong server.")
    if not is_manager(interaction.user):
        return await send_private(interaction, "🔒 Cần quyền Manage Server hoặc Administrator để cài GIF.")
    kind = action_name.value
    if url.lower().strip() in ("off", "none", "clear"):
        set_setting(interaction.guild.id, f"action_gif_{kind}", "")
        return await send_private(interaction, f"🧹 Đã xóa GIF cho **{kind}**.")
    direct_url = clean_direct_media_url(url)
    if not direct_url:
        return await send_private(
            interaction,
            "🎞️ Hãy dán URL ảnh trực tiếp kết thúc bằng `.gif`, `.png`, `.jpg`, `.jpeg`, `.webp` hoặc `.avif`. "
            "Link trang xem Tenor/GIPHY thường không hiển thị trực tiếp trong embed."
        )
    set_setting(interaction.guild.id, f"action_gif_{kind}", direct_url)
    preview, gif_file = await make_action_payload(interaction.guild.id, kind, "✅ GIF đã lưu — đây là bản xem trước.")
    await send_private(interaction, f"🎞️ Đã cài GIF cho **{kind}**. Kiểm tra bản xem trước bên dưới nhé!", embed_obj=preview, file=gif_file)

@bot.command(name="setactiontext")
@manager_only()
async def set_action_text(ctx, action_name: str, *, template: str):
    """Manage Server can customize the phrase shown by an interaction command.

    Use first {user} for the person acting and second {user} for the target; {a}/{author} and {b}/{target} also work.
    Multiple alternatives may be entered on separate lines.
    """
    action_name = action_name.casefold().strip()
    if action_name not in ACTION_LINES:
        return await ctx.reply("⚠️ Hành động hợp lệ: `kiss`, `lick`, `slap`, `punch`, `hug`, `pat`.")
    if template.casefold().strip() in ("off", "default", "reset", "clear"):
        set_setting(ctx.guild.id, f"action_text_{action_name}", "")
        return await ctx.reply(f"🧹 Đã trả câu thoại **{action_name}** về mặc định.")
    if not template.strip() or len(template) > 1800:
        return await ctx.reply("⚠️ Câu thoại cần có nội dung và không dài quá 1800 ký tự.")
    set_setting(ctx.guild.id, f"action_text_{action_name}", template.strip())
    preview = get_action_line(ctx.guild.id, action_name, ctx.author.mention, "@Đối tượng")
    await ctx.reply(embed=embed("📝 Đã cập nhật câu tương tác", f"**Hành động:** `{action_name}`\n**Xem trước:** {preview}\n\nDùng `{{user}}` lần đầu cho người thực hiện, `{{user}}` lần hai cho đối tượng; hoặc dùng `{{a}}`/`{{author}}` và `{{b}}`/`{{target}}`. Mỗi dòng là một câu lựa chọn ngẫu nhiên.", 0x6E89A8))

@tree.command(name="ksetactiontext", description="Tùy chỉnh câu nói của lệnh tương tác (quản lý server) 📝")
@app_commands.describe(action_name="Hành động cần sửa", template="Dùng {user} hai lần (người làm rồi người nhận), hoặc {author}/{target}; nhập off để đặt lại")
@app_commands.choices(action_name=[app_commands.Choice(name=kind.title(), value=kind) for kind in ("kiss", "lick", "slap", "punch", "hug", "pat")])
async def slash_set_action_text(interaction: discord.Interaction, action_name: app_commands.Choice[str], template: str):
    if not is_manager_interaction(interaction):
        return await send_private(interaction, "🔒 Chỉ người có quyền Manage Server hoặc Administrator mới được đổi câu thoại.")
    kind = action_name.value
    if template.casefold().strip() in ("off", "default", "reset", "clear"):
        set_setting(interaction.guild.id, f"action_text_{kind}", "")
        return await send_private(interaction, f"🧹 Đã trả câu thoại **{kind}** về mặc định.")
    if not template.strip() or len(template) > 1800:
        return await send_private(interaction, "⚠️ Câu thoại cần có nội dung và không dài quá 1800 ký tự.")
    set_setting(interaction.guild.id, f"action_text_{kind}", template.strip())
    preview = get_action_line(interaction.guild.id, kind, interaction.user.mention, "@Đối tượng")
    em = embed("📝 Đã cập nhật câu tương tác", f"**Hành động:** `{kind}`\n**Xem trước:** {preview}\n\nDùng `{{user}}` lần đầu cho người thực hiện, `{{user}}` lần hai cho đối tượng; hoặc dùng `{{a}}`/`{{author}}` và `{{b}}`/`{{target}}`. Mỗi dòng là một câu lựa chọn ngẫu nhiên.", 0x6E89A8)
    await send_private(interaction, embed_obj=em)

def make_prefix_action(action_name):
    async def callback(ctx, member: discord.Member):
        await action(ctx, member, action_name)
    callback.__name__ = f"prefix_{action_name}"
    bot.command(name=action_name)(callback)

for _kind in ACTION_LINES:
    make_prefix_action(_kind)

@bot.command(name="kisss")
async def legacy_kiss(ctx, member: discord.Member):
    await action(ctx, member, "kiss")

# -------------------- Marry / divorce --------------------
@bot.command(name="marry")
async def marry(ctx, member: discord.Member):
    if member.id == ctx.author.id or member.bot:
        return await ctx.reply("💗 Hãy chọn một thành viên khác để gửi lời cầu hôn nhé!")
    with db() as con:
        own = con.execute("SELECT partner_id FROM marriages WHERE guild_id=? AND user_id=?", (ctx.guild.id,ctx.author.id)).fetchone()
        theirs = con.execute("SELECT partner_id FROM marriages WHERE guild_id=? AND user_id=?", (ctx.guild.id,member.id)).fetchone()
        if own or theirs:
            return await ctx.reply("💍 Một trong hai bạn đã kết hôn rồi. Hãy kiểm tra trạng thái quan hệ trước nhé!")
        now = datetime.now(timezone.utc).isoformat()
        con.execute("INSERT INTO marriages VALUES(?,?,?,?)", (ctx.guild.id,ctx.author.id,member.id,now))
        con.execute("INSERT INTO marriages VALUES(?,?,?,?)", (ctx.guild.id,member.id,ctx.author.id,now))
    em = embed("💍 Hai bạn đã kết hôn!", f"🎉 Chúc mừng {ctx.author.mention} và {member.mention}!\n\n💞 Hãy cùng nhau tích lũy KCoin, tặng quà và tăng độ thân mật nhé.", 0x7896B8)
    em.set_footer(text="Kiriin Couple System • Chúc hai bạn luôn vui vẻ 💗")
    await ctx.send(embed=em)
@bot.command(name="divorce")
async def divorce(ctx):
    with db() as con:
        row = con.execute("SELECT partner_id FROM marriages WHERE guild_id=? AND user_id=?", (ctx.guild.id,ctx.author.id)).fetchone()
        if not row:
            return await ctx.reply("💔 Bạn hiện chưa có quan hệ kết hôn nào được ghi nhận.")
        partner_id = row["partner_id"]
        con.execute("DELETE FROM marriages WHERE guild_id=? AND user_id IN (?,?)", (ctx.guild.id,ctx.author.id,partner_id))
    await ctx.send(embed=embed("🍂 Quan hệ đã được cập nhật", f"Bản ghi kết hôn giữa {ctx.author.mention} và <@{partner_id}> đã được kết thúc.\n\nHãy dành thời gian chăm sóc bản thân nhé 💗", 0x596F88))


# -------------------- Autoresponder: Manage Server only --------------------
@bot.command(name="autoresponder")
async def prefix_autoresponder(ctx, mode: str, *, arguments: str = ""):
    """Examples: Kautoresponder add hello | Hi there!"""
    if not ctx.guild or not isinstance(ctx.author, discord.Member) or not is_manager(ctx.author):
        return await ctx.reply("🔒 Lệnh này cần dùng trong server và chỉ dành cho người có quyền Manage Server hoặc Administrator.")
    mode = mode.casefold().strip()
    if mode in ("list", "show", "view"):
        with db() as con:
            rows = con.execute("SELECT trigger_display,response FROM autoresponders WHERE guild_id=? ORDER BY trigger_key", (ctx.guild.id,)).fetchall()
        if not rows:
            return await ctx.reply("🤖 Server chưa có autoresponder nào. Dùng `Kautoresponder add trigger | câu trả lời` để thêm.")
        lines = [f"• `{row['trigger_display']}` → {row['response'][:180]}" for row in rows[:25]]
        if len(rows) > 25:
            lines.append(f"… và {len(rows)-25} mục khác.")
        return await ctx.reply(embed=embed("🤖 Autoresponder của server", "\n".join(lines), 0x607FA5))
    if mode in ("add", "edit", "remove", "delete"):
        if mode in ("add", "edit"):
            if "|" not in arguments:
                return await ctx.reply("📝 Cú pháp: `Kautoresponder add trigger | câu trả lời` hoặc `Kautoresponder edit trigger | câu trả lời`. Trigger có thể gồm nhiều từ.")
            trigger_display, response = arguments.split("|", 1)
            trigger_display = re.sub(r"\s+", " ", trigger_display.strip())
            response = response.strip()
            trigger_key = normalize_trigger(trigger_display)
            if not trigger_key or len(trigger_display) > 80:
                return await ctx.reply("⚠️ Trigger cần dài 1–80 ký tự.")
            if not response or len(response) > 1900:
                return await ctx.reply("⚠️ Câu trả lời cần có nội dung và không quá 1900 ký tự.")
            with db() as con:
                existing = con.execute("SELECT 1 FROM autoresponders WHERE guild_id=? AND trigger_key=?", (ctx.guild.id, trigger_key)).fetchone()
                if mode == "add" and existing:
                    return await ctx.reply("⚠️ Trigger này đã tồn tại. Dùng `Kautoresponder edit trigger | câu mới` để sửa nhé.")
                if mode == "edit" and not existing:
                    return await ctx.reply("🔎 Không tìm thấy trigger này. Dùng `Kautoresponder list` để kiểm tra.")
                con.execute(
                    "INSERT INTO autoresponders(guild_id,trigger_key,trigger_display,response,updated_at) VALUES(?,?,?,?,CURRENT_TIMESTAMP) "
                    "ON CONFLICT(guild_id,trigger_key) DO UPDATE SET trigger_display=excluded.trigger_display,response=excluded.response,updated_at=CURRENT_TIMESTAMP",
                    (ctx.guild.id, trigger_key, trigger_display, response),
                )
            verb = "thêm" if mode == "add" else "cập nhật"
            return await ctx.reply(embed=embed("🤖 Autoresponder đã lưu", f"✅ Đã {verb} trigger **{trigger_display}**.\n💬 Trả lời: {response}", 0x5D8FA6))
        trigger_display = re.sub(r"\s+", " ", arguments.strip())
        trigger_key = normalize_trigger(trigger_display)
        if not trigger_key:
            return await ctx.reply("📝 Cú pháp: `Kautoresponder remove trigger`.")
        with db() as con:
            cur = con.execute("DELETE FROM autoresponders WHERE guild_id=? AND trigger_key=?", (ctx.guild.id, trigger_key))
        if not cur.rowcount:
            return await ctx.reply("🔎 Không tìm thấy trigger cần xóa.")
        return await ctx.reply(f"🗑️ Đã xóa autoresponder cho trigger **{trigger_display}**.")
    await ctx.reply("🤖 Cú pháp: `Kautoresponder add trigger | câu trả lời`, `edit`, `remove` hoặc `list`.")

# Slash-command group giữ đúng tên gốc `autoresponder` theo yêu cầu.
autoresponder_group = app_commands.Group(name="kautoresponder", description="Thêm, sửa, xóa và xem trả lời tự động")

def _require_manager_slash(interaction: discord.Interaction) -> bool:
    return is_manager_interaction(interaction)

@autoresponder_group.command(name="add", description="Thêm trigger và câu trả lời tự động")
@app_commands.describe(trigger="Từ hoặc cụm từ cần phát hiện", response="Nội dung bot sẽ trả lời")
async def slash_autoresponder_add(interaction: discord.Interaction, trigger: str, response: str):
    if not _require_manager_slash(interaction):
        return await send_private(interaction, "🔒 Cần quyền Manage Server hoặc Administrator.")
    display = re.sub(r"\s+", " ", trigger.strip())
    key = normalize_trigger(display)
    response = response.strip()
    if not key or len(display) > 80 or not response or len(response) > 1900:
        return await send_private(interaction, "⚠️ Trigger cần dài 1–80 ký tự và câu trả lời cần dài 1–1900 ký tự.")
    with db() as con:
        exists = con.execute("SELECT 1 FROM autoresponders WHERE guild_id=? AND trigger_key=?", (interaction.guild.id, key)).fetchone()
        if exists:
            return await send_private(interaction, "⚠️ Trigger đã có rồi. Dùng `/kautoresponder edit` để sửa.")
        con.execute("INSERT INTO autoresponders(guild_id,trigger_key,trigger_display,response) VALUES(?,?,?,?)", (interaction.guild.id,key,display,response))
    await send_private(interaction, embed_obj=embed("🤖 Đã thêm autoresponder", f"🔑 Trigger: **{display}**\n💬 Trả lời: {response}", 0x5D8FA6))

@autoresponder_group.command(name="edit", description="Sửa câu trả lời của trigger hiện có")
@app_commands.describe(trigger="Trigger cần sửa", response="Câu trả lời mới")
async def slash_autoresponder_edit(interaction: discord.Interaction, trigger: str, response: str):
    if not _require_manager_slash(interaction):
        return await send_private(interaction, "🔒 Cần quyền Manage Server hoặc Administrator.")
    key = normalize_trigger(trigger)
    response = response.strip()
    if not key or not response or len(response) > 1900:
        return await send_private(interaction, "⚠️ Trigger hoặc câu trả lời không hợp lệ.")
    with db() as con:
        cur = con.execute("UPDATE autoresponders SET response=?,updated_at=CURRENT_TIMESTAMP WHERE guild_id=? AND trigger_key=?", (response,interaction.guild.id,key))
    if not cur.rowcount:
        return await send_private(interaction, "🔎 Không tìm thấy trigger. Dùng `/kautoresponder list` để xem danh sách.")
    await send_private(interaction, embed_obj=embed("✏️ Đã sửa autoresponder", f"🔑 Trigger: **{trigger.strip()}**\n💬 Trả lời mới: {response}", 0x6488B2))

@autoresponder_group.command(name="remove", description="Xóa trigger trả lời tự động")
@app_commands.describe(trigger="Trigger cần xóa")
async def slash_autoresponder_remove(interaction: discord.Interaction, trigger: str):
    if not _require_manager_slash(interaction):
        return await send_private(interaction, "🔒 Cần quyền Manage Server hoặc Administrator.")
    key = normalize_trigger(trigger)
    with db() as con:
        cur = con.execute("DELETE FROM autoresponders WHERE guild_id=? AND trigger_key=?", (interaction.guild.id,key))
    if not cur.rowcount:
        return await send_private(interaction, "🔎 Không tìm thấy trigger cần xóa.")
    await send_private(interaction, f"🗑️ Đã xóa autoresponder **{trigger.strip()}**.")

@autoresponder_group.command(name="list", description="Xem danh sách autoresponder của server")
async def slash_autoresponder_list(interaction: discord.Interaction):
    if not _require_manager_slash(interaction):
        return await send_private(interaction, "🔒 Cần quyền Manage Server hoặc Administrator.")
    with db() as con:
        rows = con.execute("SELECT trigger_display,response FROM autoresponders WHERE guild_id=? ORDER BY trigger_key", (interaction.guild.id,)).fetchall()
    if not rows:
        return await send_private(interaction, "🤖 Chưa có autoresponder nào. Dùng `/kautoresponder add` để thêm.")
    lines = [f"• **{row['trigger_display']}** → {row['response'][:180]}" for row in rows[:25]]
    if len(rows) > 25:
        lines.append(f"… và {len(rows)-25} mục khác.")
    await send_private(interaction, embed_obj=embed("🤖 Autoresponder của server", "\n".join(lines), 0x607FA5))

tree.add_command(autoresponder_group)

# -------------------- Moderation --------------------
@bot.command(name="kick")
@commands.has_guild_permissions(kick_members=True)
async def kick(ctx, member: discord.Member, *, reason="No reason provided"):
    if member.top_role >= ctx.author.top_role or member.id == ctx.guild.owner_id:
        return await ctx.reply("ERROR: ROLE HIERARCHY BLOCKED ACTION.")
    await member.kick(reason=reason)
    await ctx.reply(f"MODERATION: {member} kicked. Reason: {reason}")

@bot.command(name="ban")
@commands.has_guild_permissions(ban_members=True)
async def ban(ctx, member: discord.Member, *, reason="No reason provided"):
    if member.top_role >= ctx.author.top_role or member.id == ctx.guild.owner_id:
        return await ctx.reply("ERROR: ROLE HIERARCHY BLOCKED ACTION.")
    await member.ban(reason=reason)
    await ctx.reply(f"MODERATION: {member} banned. Reason: {reason}")

@tree.command(name="kkick", description="Kick a server member")
@app_commands.checks.has_permissions(kick_members=True)
async def slash_kick(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
    if not interaction.guild or member.top_role >= interaction.user.top_role or member.id == interaction.guild.owner_id:
        return await send_private(interaction, "ERROR: ROLE HIERARCHY BLOCKED ACTION.")
    await member.kick(reason=reason)
    await send_private(interaction, f"MODERATION: {member} kicked.")

@tree.command(name="kban", description="Ban a server member")
@app_commands.checks.has_permissions(ban_members=True)
async def slash_ban(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
    if not interaction.guild or member.top_role >= interaction.user.top_role or member.id == interaction.guild.owner_id:
        return await send_private(interaction, "ERROR: ROLE HIERARCHY BLOCKED ACTION.")
    await member.ban(reason=reason)
    await send_private(interaction, f"MODERATION: {member} banned.")


# -------------------- Welcome / Goodbye: Manage Server --------------------
@bot.command(name="setwelcome")
@manager_only()
async def setwelcome(ctx, channel: discord.TextChannel, *, body: str):
    set_setting(ctx.guild.id, "welcome_channel", channel.id)
    set_setting(ctx.guild.id, "welcome_title", "ACCESS GRANTED")
    set_setting(ctx.guild.id, "welcome_body", body)
    await ctx.reply(f"CONFIG SAVED: welcome channel = {channel.mention}. Placeholder supported: {{user}}, {{server}}.")

@bot.command(name="setgoodbye")
@manager_only()
async def setgoodbye(ctx, channel: discord.TextChannel, *, body: str):
    set_setting(ctx.guild.id, "goodbye_channel", channel.id)
    set_setting(ctx.guild.id, "goodbye_title", "SESSION TERMINATED")
    set_setting(ctx.guild.id, "goodbye_body", body)
    await ctx.reply(f"CONFIG SAVED: goodbye channel = {channel.mention}. Placeholder supported: {{user}}, {{server}}.")

@bot.command(name="setwelcomeimage")
@manager_only()
async def set_welcome_image(ctx, *, url: str):
    """Set a direct image/GIF URL for the welcome embed; use off to clear it."""
    if url.lower().strip() in ("off", "none", "clear"):
        set_setting(ctx.guild.id, "welcome_image", "")
        return await ctx.reply("🧹 Đã xóa ảnh/GIF Welcome.")
    direct_url = clean_direct_media_url(url)
    if not direct_url:
        return await ctx.reply("🖼️ Hãy dùng URL ảnh trực tiếp kết thúc bằng `.gif`, `.png`, `.jpg`, `.jpeg`, `.webp` hoặc `.avif`. Link trang xem Tenor/GIPHY thường không hiển thị trực tiếp trong embed.")
    # Tải thử ngay để tránh báo thành công với URL không trả về ảnh thật.
    try:
        data, ext = await download_action_image(direct_url)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        return await ctx.reply(f"⚠️ Link chưa tải được ảnh/GIF: {str(exc)[:500]}")
    set_setting(ctx.guild.id, "welcome_image", direct_url)
    filename = f"kiriin-welcome-preview.{ext}"
    preview = embed("WELCOME GIF PREVIEW", "Nếu bạn thấy ảnh/GIF bên dưới, bot tải được nguồn media.", 0x7896B8)
    preview.set_image(url=f"attachment://{filename}")
    await ctx.reply("✅ Đã cài ảnh/GIF Welcome và tải thử thành công:", embed=preview, file=discord.File(io.BytesIO(data), filename=filename))

@bot.command(name="setgoodbyeimage")
@manager_only()
async def set_goodbye_image(ctx, *, url: str):
    """Set a direct image/GIF URL for the goodbye embed; use off to clear it."""
    if url.lower().strip() in ("off", "none", "clear"):
        set_setting(ctx.guild.id, "goodbye_image", "")
        return await ctx.reply("🧹 Đã xóa ảnh/GIF Goodbye.")
    direct_url = clean_direct_media_url(url)
    if not direct_url:
        return await ctx.reply("🖼️ Hãy dùng URL ảnh trực tiếp kết thúc bằng `.gif`, `.png`, `.jpg`, `.jpeg`, `.webp` hoặc `.avif`. Link trang xem Tenor/GIPHY thường không hiển thị trực tiếp trong embed.")
    # Tải thử trước khi lưu, giống Welcome; tránh báo thành công với link hỏng.
    try:
        data, ext = await download_action_image(direct_url)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        return await ctx.reply(f"⚠️ Link chưa tải được ảnh/GIF: {str(exc)[:500]}")
    set_setting(ctx.guild.id, "goodbye_image", direct_url)
    filename = f"kiriin-goodbye-preview.{ext}"
    preview = embed("GOODBYE GIF PREVIEW", "Nếu ảnh/GIF hiện bên dưới, nguồn media đã tải được.", 0x7896B8)
    preview.set_image(url=f"attachment://{filename}")
    await ctx.reply("✅ Đã cài ảnh/GIF Goodbye và tải thử thành công:", embed=preview, file=discord.File(io.BytesIO(data), filename=filename))

@bot.command(name="setgif")
@manager_only()
async def set_gif(ctx, mode: str, *, url: str):
    """Unified manager-only GIF/image setter for welcome, goodbye, and interaction modes."""
    mode = mode.lower().strip()
    allowed_modes = {"welcome", "goodbye", *ACTION_LINES.keys()}
    if mode not in allowed_modes:
        return await ctx.reply(
            "⚠️ Chế độ hợp lệ: `welcome`, `goodbye`, `kiss`, `lick`, `slap`, `punch`, `hug`, `pat`.\n"
            "Cách dùng: `Ksetgif <chế_độ> <URL|off>`"
        )
    setting_key = f"{mode}_image" if mode in ("welcome", "goodbye") else f"action_gif_{mode}"
    label = "Welcome" if mode == "welcome" else "Goodbye" if mode == "goodbye" else mode
    if url.lower().strip() in ("off", "none", "clear"):
        set_setting(ctx.guild.id, setting_key, "")
        return await ctx.reply(f"🧹 Đã xóa ảnh/GIF của chế độ **{label}**.")
    direct_url = clean_direct_media_url(url)
    if not direct_url:
        return await ctx.reply(
            "🖼️ Hãy dùng URL ảnh trực tiếp kết thúc bằng `.gif`, `.png`, `.jpg`, `.jpeg` hoặc `.webp`. "
            "Link trang xem Tenor/GIPHY thường không phải link file trực tiếp."
        )
    try:
        data, ext = await download_action_image(direct_url)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        return await ctx.reply(f"⚠️ Không tải được ảnh/GIF; chưa lưu cài đặt: {str(exc)[:500]}")
    set_setting(ctx.guild.id, setting_key, direct_url)
    filename = f"kiriin-{mode}-preview.{ext}"
    preview = embed(f"{label.upper()} GIF PREVIEW", "Đã lưu và tải thử media thành công.", 0x7896B8)
    preview.set_image(url=f"attachment://{filename}")
    await ctx.reply(f"✅ Đã cài ảnh/GIF cho **{label}**:", embed=preview, file=discord.File(io.BytesIO(data), filename=filename))

@bot.command(name="setwelcometitle")
@manager_only()
async def setwelcometitle(ctx, *, title: str):
    set_setting(ctx.guild.id,"welcome_title",title)
    await ctx.reply("CONFIG SAVED.")

@bot.command(name="setgoodbyetitle")
@manager_only()
async def setgoodbyetitle(ctx, *, title: str):
    set_setting(ctx.guild.id,"goodbye_title",title)
    await ctx.reply("CONFIG SAVED.")

@bot.command(name="setwelcomecolor")
@manager_only()
async def setwelcomecolor(ctx, hex_color: str):
    try: color = int(hex_color.replace("#",""),16)
    except ValueError: return await ctx.reply("ERROR: COLOR MUST BE HEX, e.g. #30343B.")
    set_setting(ctx.guild.id,"welcome_color",color)
    await ctx.reply("CONFIG SAVED.")

@bot.command(name="setgoodbyecolor")
@manager_only()
async def setgoodbyecolor(ctx, hex_color: str):
    try: color = int(hex_color.replace("#",""),16)
    except ValueError: return await ctx.reply("ERROR: COLOR MUST BE HEX, e.g. #30343B.")
    set_setting(ctx.guild.id,"goodbye_color",color)
    await ctx.reply("CONFIG SAVED.")


# -------------------- Embed announcement: Manage Messages or Manage Server --------------------
@bot.command(name="announce")
@commands.has_guild_permissions(manage_messages=True)
async def announce(ctx, channel: discord.TextChannel, hex_color: str, *, content: str):
    try: color = int(hex_color.replace("#",""),16)
    except ValueError: return await ctx.reply("ERROR: COLOR MUST BE HEX, e.g. #5865F2.")
    em = embed("SERVER NOTICE", content, color)
    await channel.send(embed=em)
    await ctx.reply(f"ANNOUNCEMENT PUBLISHED: {channel.mention}.")

@tree.command(name="kannounce", description="Publish an embed announcement with optional image/GIF")
@app_commands.checks.has_permissions(manage_messages=True)
@app_commands.describe(channel="Destination channel", hex_color="Hex color such as #5865F2", content="Announcement text", gif_url="Optional direct image/GIF URL")
async def slash_announce(interaction: discord.Interaction, channel: discord.TextChannel, hex_color: str, content: str, gif_url: Optional[str] = None):
    try:
        color = int(hex_color.replace("#", ""), 16)
        if not 0 <= color <= 0xFFFFFF: raise ValueError
    except ValueError:
        return await send_private(interaction, "ERROR: COLOR MUST BE HEX, e.g. #5865F2.")
    em = embed("SERVER NOTICE", content, color)
    file = None
    if gif_url and gif_url.strip().lower() not in ("off", "none", "clear"):
        direct_url = clean_direct_media_url(gif_url)
        if not direct_url:
            return await send_private(interaction, "Please use a direct image/GIF URL, not a Tenor/GIPHY viewing page.")
        try:
            data, ext = await download_action_image(direct_url)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            return await send_private(interaction, f"Could not download image/GIF; announcement not sent: {str(exc)[:400]}")
        filename = f"kiriin-announcement.{ext}"
        em.set_image(url=f"attachment://{filename}")
        file = discord.File(io.BytesIO(data), filename=filename)
    await channel.send(embed=em, file=file)
    await send_private(interaction, f"ANNOUNCEMENT PUBLISHED: {channel.mention}.")


# -------------------- Tickets --------------------
class TicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
    @discord.ui.button(label="Close ticket", style=discord.ButtonStyle.danger, custom_id="kiriin:close_ticket")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member):
            return await send_private(interaction, "ERROR: SERVER ONLY.")
        with db() as con:
            row = con.execute("SELECT owner_id FROM tickets WHERE channel_id=? AND opened=1", (interaction.channel_id,)).fetchone()
            if not row:
                return await send_private(interaction, "ERROR: TICKET NOT FOUND.")
            if interaction.user.id != row["owner_id"] and not (interaction.user.guild_permissions.manage_channels or interaction.user.guild_permissions.administrator):
                return await send_private(interaction, "ERROR: PERMISSION DENIED.")
            con.execute("UPDATE tickets SET opened=0 WHERE channel_id=?", (interaction.channel_id,))
        await send_private(interaction, "TICKET CLOSING.")
        await interaction.channel.delete(reason=f"Ticket closed by {interaction.user}")

@bot.command(name="ticket")
async def ticket(ctx):
    guild = ctx.guild
    category_id = setting(guild.id,"ticket_category")
    category = guild.get_channel(int(category_id)) if category_id else None
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        ctx.author: discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True),
        guild.me: discord.PermissionOverwrite(view_channel=True,send_messages=True,manage_channels=True,read_message_history=True),
    }
    channel = await guild.create_text_channel(f"ticket-{ctx.author.name}".lower().replace(" ","-")[:90], category=category, overwrites=overwrites)
    with db() as con:
        con.execute("INSERT INTO tickets(channel_id,guild_id,owner_id,opened) VALUES(?,?,?,1)",(channel.id,guild.id,ctx.author.id))
    await channel.send(f"{ctx.author.mention} | Kiriin ticket interface.", view=TicketView())
    await ctx.reply(f"TICKET CREATED: {channel.mention}.")

@bot.command(name="setticketcategory")
@manager_only()
async def setticketcategory(ctx, category: discord.CategoryChannel):
    set_setting(ctx.guild.id,"ticket_category",category.id)
    await ctx.reply("CONFIG SAVED.")

@bot.command(name="close")
async def close_ticket_prefix(ctx):
    with db() as con:
        row = con.execute("SELECT owner_id FROM tickets WHERE channel_id=? AND opened=1",(ctx.channel.id,)).fetchone()
        if not row:
            return await ctx.reply("ERROR: THIS CHANNEL IS NOT AN OPEN TICKET.")
        if ctx.author.id != row["owner_id"] and not (ctx.author.guild_permissions.manage_channels or ctx.author.guild_permissions.administrator):
            return await ctx.reply("🔒 Bạn không có quyền dùng lệnh này.")
        con.execute("UPDATE tickets SET opened=0 WHERE channel_id=?",(ctx.channel.id,))
    await ctx.send("TICKET CLOSING.")
    await ctx.channel.delete(reason=f"Ticket closed by {ctx.author}")


# -------------------- Reaction roles --------------------
@bot.command(name="reactionrole")
@manager_only()
async def reactionrole(ctx, message_id: int, emoji: str, role: discord.Role):
    try:
        msg = await ctx.channel.fetch_message(message_id)
        await msg.add_reaction(emoji)
    except (discord.NotFound, discord.HTTPException, discord.InvalidArgument):
        return await ctx.reply("ERROR: MESSAGE OR EMOJI INVALID.")
    with db() as con:
        con.execute("INSERT OR REPLACE INTO reaction_roles(guild_id,message_id,emoji,role_id) VALUES(?,?,?,?)",
                    (ctx.guild.id,message_id,emoji,role.id))
    await ctx.reply("REACTION ROLE REGISTERED.")

@bot.command(name="createreactionroles")
@manager_only()
async def create_reaction_roles(ctx, *, description: str):
    # Tạo embed mới; sau đó dùng Kreactionrole <message_id> <emoji> @Role để gắn role.
    msg = await ctx.send(embed=embed("ROLE SELECTOR",description))
    await ctx.reply(f"SELECTOR CREATED. Message ID: `{msg.id}`. Add mapping with `Kreactionrole {msg.id} 🎮 @Role`.")

@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    if payload.guild_id is None or (bot.user and payload.user_id == bot.user.id):
        return
    with db() as con:
        row = con.execute("SELECT role_id FROM reaction_roles WHERE guild_id=? AND message_id=? AND emoji=?",
                          (payload.guild_id,payload.message_id,str(payload.emoji))).fetchone()
    if not row:
        return
    guild = bot.get_guild(payload.guild_id)
    member = guild.get_member(payload.user_id) if guild else None
    role = guild.get_role(row["role_id"]) if guild else None
    if member and role:
        try: await member.add_roles(role, reason="Kiriin reaction role")
        except discord.HTTPException: pass

@bot.event
async def on_raw_reaction_remove(payload: discord.RawReactionActionEvent):
    if payload.guild_id is None:
        return
    with db() as con:
        row = con.execute("SELECT role_id FROM reaction_roles WHERE guild_id=? AND message_id=? AND emoji=?",
                          (payload.guild_id,payload.message_id,str(payload.emoji))).fetchone()
    if not row: return
    guild = bot.get_guild(payload.guild_id)
    member = guild.get_member(payload.user_id) if guild else None
    role = guild.get_role(row["role_id"]) if guild else None
    if member and role:
        try: await member.remove_roles(role, reason="Kiriin reaction role")
        except discord.HTTPException: pass


# -------------------- Minigame: Werewolf, role DM only --------------------
class WerewolfLobby:
    def __init__(self, guild_id, host_id, channel_id):
        self.guild_id, self.host_id, self.channel_id = guild_id, host_id, channel_id
        self.players = []
        self.started = False

werewolf_lobbies = {}

@bot.command(name="werewolf")
async def werewolf(ctx, mode: str = "join"):
    key = ctx.guild.id
    if mode.lower() == "create":
        if key in werewolf_lobbies and not werewolf_lobbies[key].started:
            return await ctx.reply("ERROR: LOBBY ALREADY EXISTS.")
        werewolf_lobbies[key] = WerewolfLobby(key,ctx.author.id,ctx.channel.id)
        werewolf_lobbies[key].players.append(ctx.author)
        return await ctx.send("WEREWOLF LOBBY CREATED. Players: use `Kwerewolf join`. Host: `Kwerewolf start`.")
    lobby = werewolf_lobbies.get(key)
    if not lobby:
        return await ctx.reply("ERROR: NO LOBBY. Use `Kwerewolf create`.")
    if mode.lower() == "join":
        if lobby.started: return await ctx.reply("ERROR: GAME ALREADY STARTED.")
        if any(p.id == ctx.author.id for p in lobby.players): return await ctx.reply("STATUS: ALREADY REGISTERED.")
        lobby.players.append(ctx.author)
        return await ctx.send(f"PLAYER REGISTERED. Count: {len(lobby.players)}.")
    if mode.lower() == "start":
        if ctx.author.id != lobby.host_id: return await ctx.reply("ERROR: HOST ONLY.")
        if len(lobby.players) < 4: return await ctx.reply("ERROR: MINIMUM 4 PLAYERS.")
        lobby.started = True
        # Vai trò được gửi qua DM; không công khai vai trò trong kênh.
        roles = ["Werewolf"] * max(1, len(lobby.players)//4) + ["Seer", "Doctor"]
        while len(roles) < len(lobby.players): roles.append("Villager")
        random.shuffle(roles)
        failed = []
        for player, role in zip(lobby.players,roles):
            try:
                await player.send(embed=embed("WEREWOLF // PRIVATE ROLE", f"Your role: **{role}**\nDo not disclose this message."))
            except discord.Forbidden:
                failed.append(player.mention)
        if failed:
            lobby.started = False
            return await ctx.send("ERROR: DM DELIVERY FAILED for " + ", ".join(failed) + ". Enable DMs, then host can retry `Kwerewolf start`.")
        await ctx.send("NIGHT PHASE STARTED. Roles were delivered by DM. This build provides private role distribution; moderator/phase resolution is not yet automated.")
        return
    await ctx.reply("USAGE: `Kwerewolf create|join|start`.")


# -------------------- Minigame: Tiến lên private hand distribution --------------------
class TienLenGame:
    def __init__(self, guild_id, host_id, channel_id):
        self.guild_id, self.host_id, self.channel_id = guild_id, host_id, channel_id
        self.players = []
        self.started = False

tienlen_games = {}

@bot.command(name="tienlen")
async def tienlen(ctx, mode: str = "join"):
    key = ctx.guild.id
    if mode.lower() == "create":
        if key in tienlen_games and not tienlen_games[key].started:
            return await ctx.reply("ERROR: GAME ALREADY EXISTS.")
        tienlen_games[key] = TienLenGame(key,ctx.author.id,ctx.channel.id)
        tienlen_games[key].players.append(ctx.author)
        return await ctx.send("TIEN LEN TABLE CREATED. Players: `Ktienlen join`; host: `Ktienlen start`.")
    game = tienlen_games.get(key)
    if not game: return await ctx.reply("ERROR: NO TABLE. Use `Ktienlen create`.")
    if mode.lower() == "join":
        if game.started: return await ctx.reply("ERROR: GAME ALREADY STARTED.")
        if any(p.id == ctx.author.id for p in game.players): return await ctx.reply("STATUS: ALREADY REGISTERED.")
        if len(game.players) >= 4: return await ctx.reply("ERROR: TABLE FULL (4 PLAYERS).")
        game.players.append(ctx.author)
        return await ctx.send(f"PLAYER REGISTERED. Count: {len(game.players)}/4.")
    if mode.lower() == "start":
        if ctx.author.id != game.host_id: return await ctx.reply("ERROR: HOST ONLY.")
        if len(game.players) != 4: return await ctx.reply("ERROR: EXACTLY 4 PLAYERS REQUIRED.")
        deck = [(rank,suit) for rank in range(3,16) for suit in range(4)]
        random.shuffle(deck)
        # Bài chỉ được gửi riêng qua DM. Không in bài lên kênh công khai.
        hands = [deck[i*13:(i+1)*13] for i in range(4)]
        failed = []
        for player, hand in zip(game.players,hands):
            cards = " ".join(f"{rank_name(r)}{['♠','♣','♦','♥'][s]}" for r,s in sorted(hand))
            try: await player.send(embed=embed("TIEN LEN // PRIVATE HAND", cards))
            except discord.Forbidden: failed.append(player.mention)
        if failed:
            return await ctx.send("ERROR: DM DELIVERY FAILED for " + ", ".join(failed) + ". Enable DMs and create a new table.")
        game.started = True
        await ctx.send("DEAL COMPLETE. Each hand was sent by DM. This build deals privately; turn validation and full card-play rules are not yet automated.")
        return
    await ctx.reply("USAGE: `Ktienlen create|join|start`.")

def rank_name(rank):
    return {11:"J",12:"Q",13:"K",14:"A",15:"2"}.get(rank,str(rank))


# -------------------- Slash variants: interaction, relationship, tickets, games --------------------
def make_action_slash(action_name):
    async def callback(interaction: discord.Interaction, member: discord.Member):
        if member.id == interaction.user.id:
            return await send_private(interaction,"ERROR: SELF-TARGET NOT ALLOWED.")
        guild_id = interaction.guild.id if interaction.guild else None
        line = get_action_line(guild_id, action_name, interaction.user.mention, member.mention)
        em, gif_file = await make_action_payload(guild_id, action_name, line)
        await send_private(interaction,embed_obj=em,file=gif_file,ephemeral=False)
    callback.__name__ = f"slash_{action_name}"
    tree.command(name=f"k{action_name}",description=f"{action_name.title()} another member")(callback)

for action_name in ACTION_LINES:
    make_action_slash(action_name)

@tree.command(name="kshop", description="Mở cửa hàng Kiriin 🛍️")
async def slash_shop(interaction: discord.Interaction):
    if not interaction.guild:
        return await send_private(interaction,"⚠️ Lệnh này chỉ dùng được trong server.")
    await send_private(interaction,embed_obj=shop_embed(interaction.guild.id))

@tree.command(name="kbuy", description="Mua một vật phẩm trong shop 🛒")
@app_commands.describe(item="Mã vật phẩm, ví dụ rose, cookie, chocolate")
async def slash_buy(interaction: discord.Interaction, item: str):
    if not interaction.guild:
        return await send_private(interaction, "⚠️ Lệnh này chỉ dùng được trong server.")
    item = item.lower().strip()
    with db() as con:
        row = con.execute(
            "SELECT item,price,emoji FROM shop WHERE guild_id IN (?,0) AND lower(item)=? ORDER BY guild_id DESC LIMIT 1",
            (interaction.guild.id, item),
        ).fetchone()
        if not row:
            return await send_private(interaction, "🔎 Chưa tìm thấy món này trong shop. Dùng `/kshop` để xem danh sách nhé!")
        price = int(row["price"])
        con.execute("INSERT OR IGNORE INTO wallets(guild_id,user_id,balance) VALUES(?,?,0)", (interaction.guild.id, interaction.user.id))
        cur = con.execute(
            "UPDATE wallets SET balance=balance-? WHERE guild_id=? AND user_id=? AND balance>=?",
            (price, interaction.guild.id, interaction.user.id, price),
        )
        if cur.rowcount == 0:
            return await send_private(interaction, "💸 Bạn chưa đủ KCoin cho món này. Hãy dùng `/kdaily` để nhận xu nhé!")
        con.execute(
            "INSERT INTO inventory(guild_id,user_id,item,amount) VALUES(?,?,?,1) "
            "ON CONFLICT(guild_id,user_id,item) DO UPDATE SET amount=amount+1",
            (interaction.guild.id, interaction.user.id, row["item"]),
        )
    em = embed(
        "🛒 Mua hàng thành công!",
        f"Bạn vừa nhận được {item_emoji(row['item'], row['emoji'])} **{row['item'].replace('_', ' ').title()}**!\n"
        f"🪙 Đã thanh toán: `{price:,} KCoin`\n🎒 Món đồ đã được thêm vào túi của bạn.",
        0x5D8FA6,
    )
    await send_private(interaction, embed_obj=em)

@tree.command(name="kinventory", description="Xem túi vật phẩm của bạn hoặc thành viên 🎒")
@app_commands.describe(member="Thành viên muốn xem (không bắt buộc)")
async def slash_inventory(interaction: discord.Interaction, member: Optional[discord.Member] = None):
    if not interaction.guild:
        return await send_private(interaction, "⚠️ Lệnh này chỉ dùng được trong server.")
    member = member or interaction.user
    with db() as con:
        rows = con.execute(
            "SELECT item,amount FROM inventory WHERE guild_id=? AND user_id=? AND amount>0 ORDER BY item",
            (interaction.guild.id, member.id),
        ).fetchall()
    if rows:
        parts = []
        for row in rows:
            item_data = get_shop_item(interaction.guild.id, row["item"])
            parts.append(f"{item_emoji(row['item'], (item_data or {}).get('emoji'))} **{row['item'].replace('_', ' ').title()}** × `{row['amount']}`")
        desc = "\n".join(parts)
    else:
        desc = "🎒 Túi đồ đang trống. Ghé `/kshop` chọn một món xinh xắn nhé!"
    em = embed(f"🎒 Túi đồ của {member.display_name}", desc, 0x718AA8)
    em.set_footer(text="Tặng vật phẩm cho bất kỳ thành viên nào bằng /kgift 💝")
    await send_private(interaction, embed_obj=em)

@tree.command(name="kgift", description="Give a gift to any member and increase pair intimacy 💝")
@app_commands.describe(member="Member to receive the gift", item="Item name from your inventory")
async def slash_gift(interaction: discord.Interaction, member: discord.Member, item: str):
    if not interaction.guild:
        return await send_private(interaction, "⚠️ This command can only be used in a server.")
    if member.id == interaction.user.id or member.bot:
        return await send_private(interaction, "💌 Please choose another human member as the recipient.")
    item = item.lower().strip()
    item_data = get_shop_item(interaction.guild.id, item)
    if not item_data:
        return await send_private(interaction, "🔎 Item not found in the shop. Use `/kshop` to check the exact item name.")
    with db() as con:
        inv = con.execute(
            "SELECT amount FROM inventory WHERE guild_id=? AND user_id=? AND lower(item)=?",
            (interaction.guild.id, interaction.user.id, item),
        ).fetchone()
        if not inv or inv["amount"] < 1:
            return await send_private(interaction, "🎒 You don't have this item. Buy it first with `/kbuy`.")
        con.execute(
            "UPDATE inventory SET amount=amount-1 WHERE guild_id=? AND user_id=? AND lower(item)=? AND amount>0",
            (interaction.guild.id, interaction.user.id, item),
        )
        points_added = gift_points(interaction.guild.id, item_data["item"])
        for uid, pid in ((interaction.user.id, member.id), (member.id, interaction.user.id)):
            con.execute(
                "INSERT INTO intimacy(guild_id,user_id,partner_id,points) VALUES(?,?,?,?) "
                "ON CONFLICT(guild_id,user_id,partner_id) DO UPDATE SET points=points+excluded.points",
                (interaction.guild.id, uid, pid, points_added),
            )
        points = con.execute(
            "SELECT points FROM intimacy WHERE guild_id=? AND user_id=? AND partner_id=?",
            (interaction.guild.id, interaction.user.id, member.id),
        ).fetchone()["points"]
    item_icon = item_emoji(item_data["item"], item_data.get("emoji"))
    em = embed(
        "🎁 A little gift for you!",
        f"{interaction.user.mention} gifted {item_icon} **{item_data['item'].replace('_', ' ').title()}** to {member.mention}!\n\n"
        f"💗 Intimacy **+{points_added}**\n💕 Your pair total: **{points} points**\n🎒 One item was removed from the sender's inventory.",
        0x5D8FA6,
    )
    await send_private(interaction, embed_obj=em, ephemeral=False)

@tree.command(name="ksetgiftpoints", description="Set intimacy points granted by gifting an item (Manage Server) 💗")
@app_commands.describe(item="Item name", points="Intimacy points granted per gift (0-100000)")
async def slash_set_gift_points(interaction: discord.Interaction, item: str, points: app_commands.Range[int, 0, 100000]):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return await send_private(interaction, "⚠️ This command can only be used in a server.")
    if not is_manager(interaction.user):
        return await send_private(interaction, "🔒 Manage Server or Administrator permission is required.")
    current = get_shop_item(interaction.guild.id, item)
    if not current:
        return await send_private(interaction, "🔎 Item not found. Add it to the shop first.")
    set_setting(interaction.guild.id, "gift_points:" + current["item"].lower(), str(points))
    await send_private(interaction, f"💗 Gift value updated: {item_emoji(current['item'], current.get('emoji'))} **{current['item']}** gives **+{points} intimacy**.")

@tree.command(name="ksetitememoji", description="Đổi emoji vật phẩm trong shop (quản lý) 🎨")
@app_commands.describe(item="Mã vật phẩm", emoji="Emoji muốn đặt, ví dụ 🌹")
async def slash_set_item_emoji(interaction: discord.Interaction, item: str, emoji: str):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return await send_private(interaction, "⚠️ Lệnh này chỉ dùng được trong server.")
    if not is_manager(interaction.user):
        return await send_private(interaction, "🔒 Chỉ người có quyền Manage Server hoặc Administrator mới đổi được emoji.")
    if not emoji.strip() or len(emoji) > 64:
        return await send_private(interaction, "⚠️ Emoji không hợp lệ. Ví dụ: `🌹` hoặc `🎁`.")
    current = get_shop_item(interaction.guild.id, item)
    if not current:
        return await send_private(interaction, "🔎 Không tìm thấy vật phẩm. Hãy thêm trước bằng `Kadditem`.")
    with db() as con:
        con.execute(
            "INSERT INTO shop(guild_id,item,price,description,emoji) VALUES(?,?,?,?,?) "
            "ON CONFLICT(guild_id,item) DO UPDATE SET emoji=excluded.emoji",
            (interaction.guild.id, current["item"], current["price"], current["description"], emoji.strip()),
        )
    await send_private(interaction, f"🎨 Đã đổi emoji cho **{current['item']}**: {emoji.strip()} ✅")

@tree.command(name="kticket", description="Create a private support ticket")
async def slash_ticket(interaction: discord.Interaction):
    if not interaction.guild or not isinstance(interaction.user,discord.Member):
        return await send_private(interaction,"This command requires a server.")
    guild=interaction.guild
    cat_id=setting(guild.id,"ticket_category")
    category=guild.get_channel(int(cat_id)) if cat_id else None
    overwrites={guild.default_role:discord.PermissionOverwrite(view_channel=False),
                interaction.user:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)}
    if guild.me: overwrites[guild.me]=discord.PermissionOverwrite(view_channel=True,send_messages=True,manage_channels=True,read_message_history=True)
    channel=await guild.create_text_channel(f"ticket-{interaction.user.name}".lower()[:90],category=category,overwrites=overwrites)
    with db() as con: con.execute("INSERT INTO tickets(channel_id,guild_id,owner_id,opened) VALUES(?,?,?,1)",(channel.id,guild.id,interaction.user.id))
    await channel.send(f"{interaction.user.mention} | Kiriin ticket interface.",view=TicketView())
    await send_private(interaction,f"TICKET CREATED: {channel.mention}.")

@tree.command(name="kwerewolf", description="Create, join, or start a werewolf game")
@app_commands.describe(mode="create, join, or start")
@app_commands.choices(mode=[app_commands.Choice(name="create",value="create"),app_commands.Choice(name="join",value="join"),app_commands.Choice(name="start",value="start")])
async def slash_werewolf(interaction: discord.Interaction, mode: app_commands.Choice[str]):
    if not interaction.guild: return await send_private(interaction,"This command requires a server.")
    # Giữ cùng cơ chế lobby của prefix command, DM là nơi duy nhất gửi vai trò.
    key=interaction.guild.id
    if mode.value=="create":
        if key in werewolf_lobbies and not werewolf_lobbies[key].started: return await send_private(interaction,"ERROR: LOBBY ALREADY EXISTS.")
        werewolf_lobbies[key]=WerewolfLobby(key,interaction.user.id,interaction.channel_id)
        werewolf_lobbies[key].players.append(interaction.user)
        return await send_private(interaction,"WEREWOLF LOBBY CREATED. Others use /kwerewolf join.")
    lobby=werewolf_lobbies.get(key)
    if not lobby: return await send_private(interaction,"ERROR: NO LOBBY.")
    if mode.value=="join":
        if lobby.started or any(p.id==interaction.user.id for p in lobby.players): return await send_private(interaction,"ERROR: CANNOT JOIN.")
        lobby.players.append(interaction.user)
        return await send_private(interaction,f"PLAYER REGISTERED. Count: {len(lobby.players)}.")
    if interaction.user.id!=lobby.host_id: return await send_private(interaction,"ERROR: HOST ONLY.")
    if len(lobby.players)<4: return await send_private(interaction,"ERROR: MINIMUM 4 PLAYERS.")
    roles=["Werewolf"]*max(1,len(lobby.players)//4)+["Seer","Doctor"]
    while len(roles)<len(lobby.players): roles.append("Villager")
    random.shuffle(roles)
    failed=[]
    for p,r in zip(lobby.players,roles):
        try: await p.send(embed=embed("WEREWOLF // PRIVATE ROLE",f"Your role: **{r}**"))
        except discord.Forbidden: failed.append(p.mention)
    if failed: return await send_private(interaction,"ERROR: DM DELIVERY FAILED: "+", ".join(failed))
    lobby.started=True
    await send_private(interaction,"NIGHT PHASE STARTED. Roles delivered by DM.")

@tree.command(name="ktienlen", description="Create, join, or start a private-hand Tiến lên game")
@app_commands.describe(mode="create, join, or start")
@app_commands.choices(mode=[app_commands.Choice(name="create",value="create"),app_commands.Choice(name="join",value="join"),app_commands.Choice(name="start",value="start")])
async def slash_tienlen(interaction: discord.Interaction, mode: app_commands.Choice[str]):
    # Tái sử dụng lobby và chỉ gửi bài qua DM; chưa triển khai xác thực lượt đánh.
    if not interaction.guild: return await send_private(interaction,"This command requires a server.")
    key=interaction.guild.id
    if mode.value=="create":
        if key in tienlen_games and not tienlen_games[key].started: return await send_private(interaction,"ERROR: GAME ALREADY EXISTS.")
        tienlen_games[key]=TienLenGame(key,interaction.user.id,interaction.channel_id)
        tienlen_games[key].players.append(interaction.user)
        return await send_private(interaction,"TIEN LEN TABLE CREATED. Others use /ktienlen join.")
    game=tienlen_games.get(key)
    if not game: return await send_private(interaction,"ERROR: NO TABLE.")
    if mode.value=="join":
        if game.started or len(game.players)>=4 or any(p.id==interaction.user.id for p in game.players): return await send_private(interaction,"ERROR: CANNOT JOIN.")
        game.players.append(interaction.user)
        return await send_private(interaction,f"PLAYER REGISTERED. Count: {len(game.players)}/4.")
    if interaction.user.id!=game.host_id: return await send_private(interaction,"ERROR: HOST ONLY.")
    if len(game.players)!=4: return await send_private(interaction,"ERROR: EXACTLY 4 PLAYERS REQUIRED.")
    deck=[(r,s) for r in range(3,16) for s in range(4)]
    random.shuffle(deck)
    failed=[]
    for i,p in enumerate(game.players):
        cards=" ".join(f"{rank_name(r)}{['♠','♣','♦','♥'][s]}" for r,s in sorted(deck[i*13:(i+1)*13]))
        try: await p.send(embed=embed("TIEN LEN // PRIVATE HAND",cards))
        except discord.Forbidden: failed.append(p.mention)
    if failed: return await send_private(interaction,"ERROR: DM DELIVERY FAILED: "+", ".join(failed))
    game.started=True
    await send_private(interaction,"DEAL COMPLETE. Cards delivered by DM.")


# -------------------- Slash equivalents for server/economy configuration --------------------
def _manager_slash(interaction: discord.Interaction) -> bool:
    return bool(interaction.guild and isinstance(interaction.user, discord.Member) and is_manager(interaction.user))

@tree.command(name="kpay", description="Chuyển KCoin cho thành viên")
@app_commands.describe(member="Người nhận", amount="Số KCoin muốn chuyển")
async def slash_pay(interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, 1000000000]):
    if not interaction.guild: return await send_private(interaction, "This command requires a server.")
    if member.bot or member.id == interaction.user.id: return await send_private(interaction, "⚠️ Người nhận không hợp lệ.")
    if get_balance(interaction.guild.id, interaction.user.id) < amount: return await send_private(interaction, "💸 Bạn chưa đủ KCoin.")
    change_balance(interaction.guild.id, interaction.user.id, -amount)
    change_balance(interaction.guild.id, member.id, amount)
    await send_private(interaction, embed_obj=embed("💸 Chuyển KCoin thành công", f"Người gửi: {interaction.user.mention}\nNgười nhận: {member.mention}\nSố tiền: **{amount:,} KCoin**", 0x5D8FA6), ephemeral=False)

@tree.command(name="kadditem", description="Thêm hoặc cập nhật vật phẩm shop (quản lý)")
@app_commands.describe(item="Mã vật phẩm, chữ thường/số/_/-", price="Giá KCoin", description="Mô tả vật phẩm")
async def slash_add_item(interaction: discord.Interaction, item: str, price: app_commands.Range[int, 0, 1000000000], description: str = "A gift item"):
    if not _manager_slash(interaction): return await send_private(interaction, "🔒 Cần Manage Server hoặc Administrator.")
    item = item.lower().strip()
    if not re.fullmatch(r"[a-z0-9_-]{2,32}", item): return await send_private(interaction, "Mã vật phẩm phải dài 2–32 ký tự và chỉ gồm chữ thường, số, _ hoặc -.")
    with db() as con:
        con.execute("INSERT INTO shop(guild_id,item,price,description,emoji) VALUES(?,?,?,?,?) ON CONFLICT(guild_id,item) DO UPDATE SET price=excluded.price,description=excluded.description", (interaction.guild.id,item,price,description,item_emoji(item)))
    await send_private(interaction, f"✅ Đã thêm/cập nhật **{item}** — {price:,} KCoin.\n{description}")

@tree.command(name="ksetprice", description="Đổi giá vật phẩm trong shop (quản lý)")
async def slash_set_price(interaction: discord.Interaction, item: str, price: app_commands.Range[int, 0, 1000000000]):
    if not _manager_slash(interaction): return await send_private(interaction, "🔒 Cần Manage Server hoặc Administrator.")
    current = get_shop_item(interaction.guild.id, item)
    if not current: return await send_private(interaction, "🔎 Không tìm thấy vật phẩm.")
    with db() as con:
        con.execute("INSERT INTO shop(guild_id,item,price,description,emoji) VALUES(?,?,?,?,?) ON CONFLICT(guild_id,item) DO UPDATE SET price=excluded.price", (interaction.guild.id,current["item"],price,current["description"],current.get("emoji") or item_emoji(item)))
    await send_private(interaction, f"🏷️ Đã cập nhật giá **{item}** thành {price:,} KCoin.")

@tree.command(name="kremoveitem", description="Xóa vật phẩm khỏi shop server (quản lý)")
async def slash_remove_item(interaction: discord.Interaction, item: str):
    if not _manager_slash(interaction): return await send_private(interaction, "🔒 Cần Manage Server hoặc Administrator.")
    with db() as con:
        cur = con.execute("DELETE FROM shop WHERE guild_id=? AND lower(item)=?", (interaction.guild.id,item.lower().strip()))
    if not cur.rowcount: return await send_private(interaction, "🔎 Không tìm thấy vật phẩm trong shop server.")
    await send_private(interaction, f"🗑️ Đã xóa **{item}** khỏi shop server.")

@tree.command(name="kintimacy", description="Xem điểm thân mật với một thành viên")
@app_commands.describe(member="Thành viên cần xem; mặc định là bạn")
async def slash_intimacy(interaction: discord.Interaction, member: Optional[discord.Member] = None):
    if not interaction.guild: return await send_private(interaction, "This command requires a server.")
    member = member or interaction.user
    with db() as con:
        row = con.execute("SELECT points FROM intimacy WHERE guild_id=? AND user_id=? AND partner_id=?", (interaction.guild.id,interaction.user.id,member.id)).fetchone()
    if not row: return await send_private(interaction, f"💗 Bạn và {member.display_name} chưa có điểm thân mật. Hãy tặng quà bằng `/kgift` để bắt đầu.")
    await send_private(interaction, embed_obj=embed("💞 Pair Intimacy", f"💕 Bạn và {member.mention} có **{row['points']} điểm thân mật**.", 0x718AA8))

@tree.command(name="kmarry", description="Gửi lời cầu hôn một thành viên")
async def slash_marry(interaction: discord.Interaction, member: discord.Member):
    if not interaction.guild: return await send_private(interaction, "This command requires a server.")
    if member.id == interaction.user.id or member.bot: return await send_private(interaction, "💗 Hãy chọn một thành viên khác.")
    with db() as con:
        own = con.execute("SELECT partner_id FROM marriages WHERE guild_id=? AND user_id=?", (interaction.guild.id,interaction.user.id)).fetchone()
        theirs = con.execute("SELECT partner_id FROM marriages WHERE guild_id=? AND user_id=?", (interaction.guild.id,member.id)).fetchone()
        if own or theirs: return await send_private(interaction, "💍 Một trong hai người đã kết hôn rồi.")
        now = datetime.now(timezone.utc).isoformat()
        con.execute("INSERT INTO marriages VALUES(?,?,?,?)", (interaction.guild.id,interaction.user.id,member.id,now))
        con.execute("INSERT INTO marriages VALUES(?,?,?,?)", (interaction.guild.id,member.id,interaction.user.id,now))
    await send_private(interaction, embed_obj=embed("💍 Hai bạn đã kết hôn!", f"🎉 Chúc mừng {interaction.user.mention} và {member.mention}!", 0x7896B8), ephemeral=False)

@tree.command(name="kdivorce", description="Kết thúc quan hệ kết hôn đã ghi nhận")
async def slash_divorce(interaction: discord.Interaction):
    if not interaction.guild: return await send_private(interaction, "This command requires a server.")
    with db() as con:
        row = con.execute("SELECT partner_id FROM marriages WHERE guild_id=? AND user_id=?", (interaction.guild.id,interaction.user.id)).fetchone()
        if not row: return await send_private(interaction, "💔 Bạn chưa có quan hệ kết hôn được ghi nhận.")
        partner_id = row["partner_id"]
        con.execute("DELETE FROM marriages WHERE guild_id=? AND user_id IN (?,?)", (interaction.guild.id,interaction.user.id,partner_id))
    await send_private(interaction, f"🍂 Quan hệ giữa bạn và <@{partner_id}> đã kết thúc.", ephemeral=False)

@tree.command(name="ksetwelcome", description="Cài kênh và nội dung Welcome (quản lý)")
@app_commands.describe(channel="Kênh gửi welcome", body="Nội dung; hỗ trợ {user} và {server}")
async def slash_set_welcome(interaction: discord.Interaction, channel: discord.TextChannel, body: str):
    if not _manager_slash(interaction): return await send_private(interaction, "🔒 Cần Manage Server hoặc Administrator.")
    set_setting(interaction.guild.id,"welcome_channel",channel.id); set_setting(interaction.guild.id,"welcome_title","ACCESS GRANTED"); set_setting(interaction.guild.id,"welcome_body",body)
    await send_private(interaction, f"CONFIG SAVED: Welcome → {channel.mention}. Hỗ trợ {{user}}, {{server}}.")

@tree.command(name="ksetgoodbye", description="Cài kênh và nội dung Goodbye (quản lý)")
@app_commands.describe(channel="Kênh gửi goodbye", body="Nội dung; hỗ trợ {user} và {server}")
async def slash_set_goodbye(interaction: discord.Interaction, channel: discord.TextChannel, body: str):
    if not _manager_slash(interaction): return await send_private(interaction, "🔒 Cần Manage Server hoặc Administrator.")
    set_setting(interaction.guild.id,"goodbye_channel",channel.id); set_setting(interaction.guild.id,"goodbye_title","SESSION TERMINATED"); set_setting(interaction.guild.id,"goodbye_body",body)
    await send_private(interaction, f"CONFIG SAVED: Goodbye → {channel.mention}. Hỗ trợ {{user}}, {{server}}.")

@tree.command(name="ksetgif", description="Cài/xóa ảnh hoặc GIF Welcome, Goodbye hoặc action (quản lý)")
@app_commands.choices(mode=[app_commands.Choice(name=x.title(),value=x) for x in ("welcome","goodbye","kiss","lick","slap","punch","hug","pat")])
@app_commands.describe(mode="Chế độ", url="URL ảnh trực tiếp; nhập off để xóa")
async def slash_set_gif(interaction: discord.Interaction, mode: app_commands.Choice[str], url: str):
    if not _manager_slash(interaction): return await send_private(interaction, "🔒 Cần Manage Server hoặc Administrator.")
    key = f"{mode.value}_image" if mode.value in ("welcome","goodbye") else f"action_gif_{mode.value}"
    label = mode.value.title()
    if url.strip().lower() in ("off","none","clear"):
        set_setting(interaction.guild.id,key,""); return await send_private(interaction, f"🧹 Đã xóa ảnh/GIF {label}.")
    direct = clean_direct_media_url(url)
    if not direct: return await send_private(interaction, "Hãy dùng URL ảnh/GIF trực tiếp, không dùng trang xem Tenor/GIPHY.")
    try: data, ext = await download_action_image(direct)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc: return await send_private(interaction, f"Không tải được media: {str(exc)[:400]}")
    set_setting(interaction.guild.id,key,direct)
    filename=f"kiriin-{mode.value}-preview.{ext}"; em=embed(f"{label.upper()} PREVIEW","Đã lưu và tải thử thành công.",0x7896B8); em.set_image(url=f"attachment://{filename}")
    await send_private(interaction, f"✅ Đã cài GIF {label}.", embed_obj=em, file=discord.File(io.BytesIO(data),filename=filename))

@tree.command(name="ksetwelcometitle", description="Đổi tiêu đề Welcome (quản lý)")
async def slash_set_welcome_title(interaction: discord.Interaction, title: str):
    if not _manager_slash(interaction): return await send_private(interaction,"🔒 Cần Manage Server hoặc Administrator.")
    set_setting(interaction.guild.id,"welcome_title",title); await send_private(interaction,"CONFIG SAVED.")

@tree.command(name="ksetgoodbyetitle", description="Đổi tiêu đề Goodbye (quản lý)")
async def slash_set_goodbye_title(interaction: discord.Interaction, title: str):
    if not _manager_slash(interaction): return await send_private(interaction,"🔒 Cần Manage Server hoặc Administrator.")
    set_setting(interaction.guild.id,"goodbye_title",title); await send_private(interaction,"CONFIG SAVED.")

@tree.command(name="ksetwelcomecolor", description="Đổi màu Welcome (quản lý)")
async def slash_set_welcome_color(interaction: discord.Interaction, hex_color: str):
    if not _manager_slash(interaction): return await send_private(interaction,"🔒 Cần Manage Server hoặc Administrator.")
    try: color=int(hex_color.replace("#",""),16)
    except ValueError: return await send_private(interaction,"Mã màu phải là HEX, ví dụ #30343B.")
    if not 0 <= color <= 0xFFFFFF: return await send_private(interaction,"Mã màu phải là HEX hợp lệ.")
    set_setting(interaction.guild.id,"welcome_color",color); await send_private(interaction,"CONFIG SAVED.")

@tree.command(name="ksetgoodbyecolor", description="Đổi màu Goodbye (quản lý)")
async def slash_set_goodbye_color(interaction: discord.Interaction, hex_color: str):
    if not _manager_slash(interaction): return await send_private(interaction,"🔒 Cần Manage Server hoặc Administrator.")
    try: color=int(hex_color.replace("#",""),16)
    except ValueError: return await send_private(interaction,"Mã màu phải là HEX, ví dụ #30343B.")
    if not 0 <= color <= 0xFFFFFF: return await send_private(interaction,"Mã màu phải là HEX hợp lệ.")
    set_setting(interaction.guild.id,"goodbye_color",color); await send_private(interaction,"CONFIG SAVED.")

@tree.command(name="ksetticketcategory", description="Chọn danh mục tạo ticket (quản lý)")
async def slash_set_ticket_category(interaction: discord.Interaction, category: discord.CategoryChannel):
    if not _manager_slash(interaction): return await send_private(interaction,"🔒 Cần Manage Server hoặc Administrator.")
    set_setting(interaction.guild.id,"ticket_category",category.id); await send_private(interaction,f"CONFIG SAVED: {category.name}.")

@tree.command(name="kclose", description="Đóng ticket hiện tại")
async def slash_close_ticket(interaction: discord.Interaction):
    if not interaction.guild or not interaction.channel: return await send_private(interaction,"This command requires a server channel.")
    with db() as con:
        row=con.execute("SELECT owner_id FROM tickets WHERE channel_id=? AND opened=1",(interaction.channel.id,)).fetchone()
        if not row: return await send_private(interaction,"ERROR: THIS CHANNEL IS NOT AN OPEN TICKET.")
        if interaction.user.id != row["owner_id"] and not (isinstance(interaction.user,discord.Member) and (interaction.user.guild_permissions.manage_channels or interaction.user.guild_permissions.administrator)):
            return await send_private(interaction,"🔒 Bạn không có quyền đóng ticket này.")
        con.execute("UPDATE tickets SET opened=0 WHERE channel_id=?",(interaction.channel.id,))
    await send_private(interaction,"TICKET CLOSING.")
    await interaction.channel.delete(reason=f"Ticket closed by {interaction.user}")

@tree.command(name="kreactionrole", description="Gắn emoji và role vào tin nhắn (quản lý)")
@app_commands.describe(message_id="ID tin nhắn", emoji="Emoji phản ứng", role="Role sẽ được cấp")
async def slash_reaction_role(interaction: discord.Interaction, message_id: str, emoji: str, role: discord.Role):
    if not _manager_slash(interaction): return await send_private(interaction,"🔒 Cần Manage Server hoặc Administrator.")
    try: mid=int(message_id)
    except ValueError: return await send_private(interaction,"Message ID phải là số.")
    try:
        msg=await interaction.channel.fetch_message(mid)
        await msg.add_reaction(emoji)
    except (discord.NotFound,discord.HTTPException,discord.InvalidArgument,AttributeError): return await send_private(interaction,"Không tìm thấy tin nhắn hoặc emoji không hợp lệ.")
    with db() as con: con.execute("INSERT OR REPLACE INTO reaction_roles(guild_id,message_id,emoji,role_id) VALUES(?,?,?,?)",(interaction.guild.id,mid,emoji,role.id))
    await send_private(interaction,"REACTION ROLE REGISTERED.")

@tree.command(name="kcreatereactionroles", description="Tạo embed chọn role (quản lý)")
@app_commands.describe(description="Mô tả các role và emoji để chọn")
async def slash_create_reaction_roles(interaction: discord.Interaction, description: str):
    if not _manager_slash(interaction): return await send_private(interaction,"🔒 Cần Manage Server hoặc Administrator.")
    msg=await interaction.channel.send(embed=embed("ROLE SELECTOR",description))
    await send_private(interaction,f"SELECTOR CREATED. Message ID: `{msg.id}`. Dùng `/kreactionrole` để gắn emoji và role.")


# -------------------- KVerify: xác minh bằng từ khóa --------------------
def _kverify_embed(keyword: str, role: discord.Role) -> discord.Embed:
    em = embed(
        "🔐 Verification",
        "To verify, send the keyword below as a message in this channel. "
        "Your message will be deleted automatically and the verification role will be assigned silently.\n\n"
        f"🔑 **Keyword:** `{discord.utils.escape_markdown(keyword)}`\n"
        f"🎭 **Role:** {role.mention}",
        0x7896B8,
    )
    em.set_footer(text="Kiriin Verification • Your keyword message will not remain visible.")
    return em


def _kverify_role_valid(guild: discord.Guild, role: discord.Role, actor: discord.Member) -> tuple[bool, str]:
    me = guild.me
    if not me or not me.guild_permissions.manage_messages or not me.guild_permissions.manage_roles:
        return False, "⚠️ Bot cần quyền Manage Messages và Manage Roles."
    if role.is_default() or role.managed or role >= me.top_role:
        return False, "⚠️ Role cần cấp phải nằm thấp hơn role cao nhất của bot và không phải role tích hợp."
    if role >= actor.top_role and not actor.guild_permissions.administrator:
        return False, "⚠️ Bạn chỉ có thể cấu hình role thấp hơn role cao nhất của mình."
    return True, ""


async def _kverify_post_embed(channel: discord.abc.Messageable, keyword: str, role: discord.Role) -> bool:
    try:
        await channel.send(embed=_kverify_embed(keyword, role), allowed_mentions=discord.AllowedMentions.none())
        return True
    except (AttributeError, discord.Forbidden, discord.HTTPException):
        return False


@tree.command(name="kverify", description="Thiết lập xác minh bằng từ khóa và cấp role tự động")
@app_commands.describe(
    keyword="Từ khóa thành viên cần gửi để xác minh",
    role="Role sẽ được cấp khi nhập đúng từ khóa",
)
async def slash_kverify(interaction: discord.Interaction, keyword: str, role: discord.Role):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return await send_private(interaction, "⚠️ Lệnh này chỉ dùng trong server.")
    if not is_manager(interaction.user):
        return await send_private(interaction, "🔒 Cần quyền Manage Server hoặc Administrator.")
    if not interaction.channel or not hasattr(interaction.channel, "send"):
        return await send_private(interaction, "⚠️ Không thể thiết lập ở kênh này.")
    keyword = keyword.strip()
    if not keyword or len(keyword) > 100 or "\n" in keyword:
        return await send_private(interaction, "⚠️ Từ khóa phải dài 1–100 ký tự và nằm trên một dòng.")
    valid, error = _kverify_role_valid(interaction.guild, role, interaction.user)
    if not valid:
        return await send_private(interaction, error)
    # Chỉ lưu cấu hình sau khi embed đã gửi thành công.
    if not await _kverify_post_embed(interaction.channel, keyword, role):
        return await send_private(interaction, "⚠️ Không thể gửi embed vào kênh này. Kiểm tra quyền Send Messages và Embed Links.")
    set_setting(interaction.guild.id, "kverify_keyword", keyword)
    set_setting(interaction.guild.id, "kverify_role_id", str(role.id))
    set_setting(interaction.guild.id, "kverify_channel_id", str(interaction.channel.id))
    await send_private(interaction, f"✅ Đã thiết lập KVerify trong {interaction.channel.mention}.", ephemeral=True)


@tree.command(name="kverify-edit", description="Chỉnh sửa từ khóa, role hoặc kênh xác minh")
@app_commands.describe(keyword="Từ khóa mới (để trống nếu không đổi)", role="Role mới (để trống nếu không đổi)", channel="Kênh xác minh mới (để trống nếu không đổi)")
async def slash_kverify_edit(
    interaction: discord.Interaction,
    keyword: Optional[str] = None,
    role: Optional[discord.Role] = None,
    channel: Optional[discord.TextChannel] = None,
):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return await send_private(interaction, "⚠️ Lệnh này chỉ dùng trong server.")
    if not is_manager(interaction.user):
        return await send_private(interaction, "🔒 Cần quyền Manage Server hoặc Administrator.")
    guild = interaction.guild
    old_keyword = setting(guild.id, "kverify_keyword", "")
    old_role_id = setting(guild.id, "kverify_role_id", "")
    old_channel_id = setting(guild.id, "kverify_channel_id", "")
    if not old_keyword or not old_role_id or not old_channel_id:
        return await send_private(interaction, "⚠️ Chưa có cấu hình KVerify. Dùng `/kverify` trước.")
    new_keyword = old_keyword if keyword is None else keyword.strip()
    try:
        new_role = role or guild.get_role(int(old_role_id))
        old_channel = guild.get_channel(int(old_channel_id))
    except (TypeError, ValueError):
        new_role, old_channel = role, None
    new_channel = channel or old_channel
    if not new_keyword or len(new_keyword) > 100 or "\n" in new_keyword:
        return await send_private(interaction, "⚠️ Từ khóa phải dài 1–100 ký tự và nằm trên một dòng.")
    if not new_role or not new_channel:
        return await send_private(interaction, "⚠️ Không tìm thấy role hoặc kênh hiện tại. Hãy chỉ định role và channel mới.")
    valid, error = _kverify_role_valid(guild, new_role, interaction.user)
    if not valid:
        return await send_private(interaction, error)
    if not await _kverify_post_embed(new_channel, new_keyword, new_role):
        return await send_private(interaction, "⚠️ Không thể gửi embed vào kênh được chọn. Kiểm tra quyền Send Messages và Embed Links.")
    set_setting(guild.id, "kverify_keyword", new_keyword)
    set_setting(guild.id, "kverify_role_id", str(new_role.id))
    set_setting(guild.id, "kverify_channel_id", str(new_channel.id))
    await send_private(interaction, f"✅ Đã cập nhật KVerify: kênh {new_channel.mention}, role {new_role.mention}.", ephemeral=True)


@tree.command(name="kverify-remove", description="Gỡ cấu hình xác minh từ khóa")
async def slash_kverify_remove(interaction: discord.Interaction):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return await send_private(interaction, "⚠️ Lệnh này chỉ dùng trong server.")
    if not is_manager(interaction.user):
        return await send_private(interaction, "🔒 Cần quyền Manage Server hoặc Administrator.")
    guild_id = interaction.guild.id
    if not setting(guild_id, "kverify_keyword", ""):
        return await send_private(interaction, "ℹ️ Server chưa có cấu hình KVerify.")
    for key in ("kverify_keyword", "kverify_role_id", "kverify_channel_id"):
        set_setting(guild_id, key, "")
    await send_private(interaction, "✅ Đã gỡ cấu hình KVerify. Từ khóa sẽ không còn kích hoạt xác minh.", ephemeral=True)


@tree.command(name="kverify-list", description="Xem cấu hình xác minh hiện tại")
async def slash_kverify_list(interaction: discord.Interaction):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return await send_private(interaction, "⚠️ Lệnh này chỉ dùng trong server.")
    if not is_manager(interaction.user):
        return await send_private(interaction, "🔒 Cần quyền Manage Server hoặc Administrator.")
    guild = interaction.guild
    keyword = setting(guild.id, "kverify_keyword", "")
    role_id = setting(guild.id, "kverify_role_id", "")
    channel_id = setting(guild.id, "kverify_channel_id", "")
    if not keyword or not role_id or not channel_id:
        return await send_private(interaction, "ℹ️ Server chưa có cấu hình KVerify.", ephemeral=True)
    try:
        role = guild.get_role(int(role_id))
        channel = guild.get_channel(int(channel_id))
    except (TypeError, ValueError):
        role, channel = None, None
    em = embed("🔐 KVerify • Current Settings", color=0x7896B8)
    em.add_field(name="Keyword", value=f"`{discord.utils.escape_markdown(keyword)}`", inline=False)
    em.add_field(name="Role", value=role.mention if role else f"Role không tồn tại (`{role_id}`)", inline=True)
    em.add_field(name="Channel", value=channel.mention if channel else f"Kênh không tồn tại (`{channel_id}`)", inline=True)
    await send_private(interaction, embed_obj=em, ephemeral=True)


# -------------------- Error handling --------------------
@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.MissingPermissions):
        return await ctx.reply("🔒 Bạn không có quyền dùng lệnh này.")
    if isinstance(error, commands.CheckFailure):
        return await ctx.reply("🔒 Bạn không có quyền dùng lệnh này.")
    if isinstance(error, commands.MissingRequiredArgument):
        return await ctx.reply(f"📝 Bạn còn thiếu thông tin `{error.param.name}`. Gõ `Khelp` để xem cách dùng nhé.")
    if isinstance(error, commands.BadArgument):
        return await ctx.reply("⚠️ Thông tin nhập chưa đúng. Hãy kiểm tra cú pháp lệnh rồi thử lại nhé.")
    print(f"Command error: {error}")
    await ctx.reply("⚠️ Lệnh gặp sự cố. Hãy thử lại sau một chút nhé!")

@tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        return await send_private(interaction,"🔒 Bạn không có quyền dùng lệnh này.")
    print(f"Slash command error: {error}")
    try: await send_private(interaction,"⚠️ Lệnh gặp sự cố. Hãy thử lại sau một chút nhé!")
    except discord.HTTPException: pass

# -------------------- Web server nhỏ để Render (Web Service) thấy cổng đang mở --------------------
web_app = Flask(__name__)

@web_app.route("/")
def home():
    return "Kiriin bot is running"

def run_web():
    port = int(os.environ.get("PORT", 10000))
    web_app.run(host="0.0.0.0", port=port, use_reloader=False)

if __name__ == "__main__":
    if not TOKEN:
        raise RuntimeError("DISCORD_TOKEN is missing. Add it to .env.")
    init_db()
    Thread(target=run_web, daemon=True).start()
    bot.run(TOKEN)
