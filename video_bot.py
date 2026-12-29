import asyncio
import logging
import os
import secrets
import sqlite3
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from telegram import (InlineKeyboardButton, InlineKeyboardMarkup,
                      KeyboardButton, ReplyKeyboardMarkup, Update, WebAppInfo)
from telegram.error import TelegramError
from telegram.ext import (Application, ApplicationHandlerStop,
                          CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, TypeHandler, filters)

BOT_TOKEN = "8760318948:AAGe8pgqqY5j_9A0STCS78nblo3lY4FO1QQ"
ADMIN_ID = 7869514350
SUPPORT_USERNAME = "YourSupportUsername"  # অ্যাডমিন প্যানেল থেকেও বদলানো যাবে
TEST_MODE = True  # True = Demo unlock
MINI_APP_URL = ""  # এই বটের পাবলিক HTTPS ঠিকানা
ZONE_ID = ""       # Monetag Zone ID
DB = "video_bot.db"

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s - %(levelname)s - %(message)s")


# ---------- বিজ্ঞাপনের পেজ ----------
AD_PAGE = '''<!DOCTYPE html>
<html lang="bn">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Video Unlock</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<script src="https://libtl.com/sdk.js" data-zone="ZONE_ID" data-sdk="show_ZONE_ID"></script>
<style>
  body { font-family: sans-serif; text-align: center; padding: 40px 16px;
         background: var(--tg-theme-bg-color, #fff); color: var(--tg-theme-text-color, #000); }
  button { font-size: 18px; padding: 14px 24px; border: 0; border-radius: 10px;
           background: #d63333; color: #fff; }
</style>
</head>
<body>
<p id="msg">ভিডিও আনলক করতে বিজ্ঞাপনটি শেষ পর্যন্ত দেখুন।</p>
<button id="btn">📢 বিজ্ঞাপন দেখুন</button>
<script>
const tg = window.Telegram.WebApp;
tg.ready();
const token = new URLSearchParams(location.search).get("t");
const btn = document.getElementById("btn");
const msg = document.getElementById("msg");
btn.onclick = () => {
  const show = window["show_ZONE_ID"];
  if (!show) { msg.textContent = "বিজ্ঞাপন লোড হয়নি, আবার চেষ্টা করুন।"; return; }
  btn.disabled = true;
  show()
    .then(() => tg.sendData(token))
    .catch(() => { msg.textContent = "বিজ্ঞাপন দেখা যায়নি, আবার চেষ্টা করুন।"; btn.disabled = false; });
};
</script>
</body>
</html>
'''


class AdPage(BaseHTTPRequestHandler):
    def do_GET(self):
        body = AD_PAGE.replace("ZONE_ID", ZONE_ID).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def start_web_server():
    server = ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", "8080"))), AdPage)
    threading.Thread(target=server.serve_forever, daemon=True).start()


# ---------- DATABASE ----------
def query(sql, args=()):
    con = sqlite3.connect(DB)
    try:
        with con:
            return con.execute(sql, args).fetchall()
    finally:
        con.close()


def setup_database():
    for sql in (
        "CREATE TABLE IF NOT EXISTS users(user_id INTEGER PRIMARY KEY,"
        " name TEXT, username TEXT, joined TEXT)",
        "CREATE TABLE IF NOT EXISTS videos(id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " title TEXT, file_id TEXT)",
        "CREATE TABLE IF NOT EXISTS unlocks(user_id INTEGER, video_id INTEGER,"
        " PRIMARY KEY(user_id, video_id))",
        "CREATE TABLE IF NOT EXISTS ads(id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " title TEXT, url TEXT)",
        "CREATE TABLE IF NOT EXISTS blocked(user_id INTEGER PRIMARY KEY)",
        "CREATE TABLE IF NOT EXISTS channels(username TEXT PRIMARY KEY)",
        "CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)",
    ):
        query(sql)


def is_blocked(user_id):
    return bool(query("SELECT 1 FROM blocked WHERE user_id=?", (user_id,)))


def is_unlocked(user_id, video_id):
    return bool(query("SELECT 1 FROM unlocks WHERE user_id=? AND video_id=?",
                      (user_id, video_id)))


def support_name():
    row = query("SELECT value FROM settings WHERE key='support'")
    return row[0][0] if row else SUPPORT_USERNAME


# ---------- KEYBOARDS ----------
def button(text, style):
    return KeyboardButton(text, style=style)


def main_menu():
    return ReplyKeyboardMarkup([
        [button("🎬 Video", "danger")],
        [button("👤 Profile", "primary"), button("📢 Ads", "success")],
        [button("🎧 Support", "primary")],
    ], resize_keyboard=True, is_persistent=True)


def admin_menu():
    return ReplyKeyboardMarkup([
        [button("➕ Add Video", "danger")],
        [button("🗑 Delete Video", "primary"), button("🎧 Set Support", "success")],
        [button("🚫 Block User", "danger"), button("✅ Unblock User", "success")],
        [button("📢 Add Ad", "primary"), button("🗑 Delete Ad", "primary")],
        [button("👥 All Users", "success"), button("📊 Statistics", "success")],
        [button("📡 Add Channel", "success"), button("➖ Delete Channel", "danger")],
        [button("🔔 Notification", "success"), button("💰 Monetag Link", "danger")],
        [button("📩 Broadcast", "primary"), button("⬅️ Main Menu", "primary")],
    ], resize_keyboard=True, is_persistent=True)


# ---------- BLOCK ও CHANNEL CHECK (সব হ্যান্ডলারের আগে চলে) ----------
def add_user(user):
    query("INSERT OR IGNORE INTO users VALUES (?, ?, ?, ?)",
          (user.id, user.full_name, user.username or "",
           datetime.now().strftime("%Y-%m-%d")))


def joined(member):
    return (member.status in ("member", "administrator", "creator")
            or (member.status == "restricted" and member.is_member))


async def missing_channels(bot, user_id):
    missing = []
    for (name,) in query("SELECT username FROM channels"):
        try:
            if not joined(await bot.get_chat_member(f"@{name}", user_id)):
                missing.append(name)
        except TelegramError:
            logging.exception("Channel check failed: %s", name)
    return missing


async def gate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user, chat = update.effective_user, update.effective_chat
    if not user or user.id == ADMIN_ID or not chat or chat.type != "private":
        return
    q = update.callback_query
    if is_blocked(user.id):
        if q:
            await q.answer("🚫 আপনাকে ব্লক করা হয়েছে।", show_alert=True)
        else:
            await update.effective_message.reply_text("🚫 আপনাকে ব্লক করা হয়েছে।")
        raise ApplicationHandlerStop
    add_user(user)
    missing = await missing_channels(context.bot, user.id)
    if not missing:
        return
    if q:
        await q.answer()
    buttons = [[InlineKeyboardButton(f"📡 @{n}", url=f"https://t.me/{n}")]
               for n in missing]
    buttons.append([InlineKeyboardButton("✅ Joined", callback_data="check_join",
                                         style="success")])
    await update.effective_message.reply_text(
        "🔒 বট ব্যবহার করতে আগে চ্যানেলে জয়েন করুন, তারপর Joined চাপুন।",
        reply_markup=InlineKeyboardMarkup(buttons))
    raise ApplicationHandlerStop


async def check_join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.message.reply_text("✅ ধন্যবাদ! মেনু থেকে অপশন বেছে নিন।",
                               reply_markup=main_menu())


# ---------- USER ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    context.user_data.clear()
    add_user(user)
    await update.message.reply_text(
        f"👋 Welcome {user.first_name}!\n\n"
        "নিচের মেনু থেকে আপনার পছন্দের অপশন নির্বাচন করুন।",
        reply_markup=main_menu())


async def show_videos(update: Update):
    uid = update.effective_user.id
    videos = query("SELECT id, title FROM videos ORDER BY id")
    if not videos:
        await update.message.reply_text("🎬 এখনো কোনো ভিডিও নেই।")
        return
    buttons = [[InlineKeyboardButton(
        f"{'🔓' if is_unlocked(uid, i) else '🔒'} {t}",
        callback_data=f"video_{i}")] for i, t in videos]
    await update.message.reply_text("🎬 ভিডিও নির্বাচন করুন:",
                                    reply_markup=InlineKeyboardMarkup(buttons))


async def video_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    video_id = int(q.data.split("_")[1])
    video = query("SELECT title, file_id FROM videos WHERE id=?", (video_id,))
    if not video:
        await q.message.reply_text("❌ ভিডিও পাওয়া যায়নি।")
        return
    title, file_id = video[0]
    if is_unlocked(q.from_user.id, video_id):
        await q.message.reply_video(file_id, caption=f"🎬 {title}")
        return
    if MINI_APP_URL and ZONE_ID:
        token = secrets.token_urlsafe(8)
        context.user_data["unlock"] = (token, video_id)
        keyboard = ReplyKeyboardMarkup([
            [KeyboardButton("📢 বিজ্ঞাপন দেখে আনলক করুন", style="success",
                            web_app=WebAppInfo(f"{MINI_APP_URL}?t={token}"))],
            ["⬅️ Main Menu"],
        ], resize_keyboard=True)
        await q.message.reply_text(
            f"🔒 {title}\n\nনিচের সবুজ বাটন চাপুন।", reply_markup=keyboard)
        return
    ads = (query("SELECT value FROM settings WHERE key='monetag'")
           or query("SELECT url FROM ads ORDER BY id LIMIT 1"))
    if not ads:
        await q.message.reply_text("📢 বর্তমানে কোনো বিজ্ঞাপন নেই।")
        return
    keyboard = [[InlineKeyboardButton("📢 WATCH AD", url=ads[0][0])]]
    if TEST_MODE:
        keyboard.append([InlineKeyboardButton(
            "✅ Demo Verify & Unlock", callback_data=f"verify_{video_id}")])
    await q.message.reply_text(
        f"🔒 VIDEO LOCKED\n\n🎬 {title}",
        reply_markup=InlineKeyboardMarkup(keyboard))


async def verify_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not TEST_MODE:
        await q.message.reply_text("❌ বাস্তব যাচাই সিস্টেম যুক্ত করা হয়নি।")
        return
    query("INSERT OR IGNORE INTO unlocks VALUES (?, ?)",
          (q.from_user.id, int(q.data.split("_")[1])))
    await q.message.reply_text("✅ আনলক হয়েছে। আবার ভিডিওটি চাপুন।")


async def profile(update: Update):
    user = update.effective_user
    total = query("SELECT COUNT(*) FROM videos")[0][0]
    unlocked = query("SELECT COUNT(*) FROM unlocks WHERE user_id=?",
                     (user.id,))[0][0]
    row = query("SELECT joined FROM users WHERE user_id=?", (user.id,))
    await update.message.reply_text(
        f"👤 YOUR PROFILE\n\nName: {user.full_name}\n"
        f"Username: @{user.username or 'None'}\nTelegram ID: {user.id}\n"
        f"Join Date: {row[0][0] if row else 'Unknown'}\n\n"
        f"🎬 Total: {total}\n🔓 Unlocked: {unlocked}\n"
        f"🔒 Locked: {total - unlocked}")


async def ads_menu(update: Update):
    ads = query("SELECT title, url FROM ads ORDER BY id")
    if not ads:
        await update.message.reply_text("📢 বর্তমানে কোনো বিজ্ঞাপন নেই।")
        return
    buttons = [[InlineKeyboardButton(t, url=u)] for t, u in ads]
    await update.message.reply_text("📢 Advertisements:",
                                    reply_markup=InlineKeyboardMarkup(buttons))


# ---------- ADMIN ----------
async def admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("❌ Access Denied!")
        return
    context.user_data.clear()
    await update.message.reply_text("⚙️ ADMIN CONTROL PANEL",
                                    reply_markup=admin_menu())


async def admin_button(update, context, text):
    reply = update.message.reply_text
    prompts = {
        "➕ Add Video": ("video", "🎬 ভিডিও পাঠান। Caption-এ Title লিখুন।"),
        "🎧 Set Support": ("support", "সাপোর্টের username পাঠান, যেমন @myhelp"),
        "🚫 Block User": ("block", "যাকে ব্লক করবেন তার Telegram ID পাঠান।"),
        "✅ Unblock User": ("unblock", "যাকে আনব্লক করবেন তার Telegram ID পাঠান।"),
        "📡 Add Channel": ("addch", "আগে বটকে চ্যানেলের Admin করুন, তারপর username পাঠান (@mychannel)।"),
        "➖ Delete Channel": ("delch", "যে চ্যানেল মুছবেন তার username পাঠান।"),
        "🔔 Notification": ("notify", "সব ইউজারকে যা পাঠাবেন (লেখা, ছবি বা ভিডিও) এখন পাঠান। বাতিল করতে /admin দিন।"),
        "💰 Monetag Link": ("monetag", "Monetag Direct Link পাঠান (https://...)"),
    }
    if text in prompts:
        context.user_data["wait"], message = prompts[text]
        if context.user_data["wait"] == "delch":
            names = query("SELECT username FROM channels")
            message += "\n\n" + "\n".join(f"@{n}" for (n,) in names)
        await reply(message)
    elif text == "⬅️ Main Menu":
        await reply("মূল মেনু", reply_markup=main_menu())
    elif text in ("🗑 Delete Video", "🗑 Delete Ad"):
        table, cmd = (("videos", "/delvideo") if "Video" in text
                      else ("ads", "/delad"))
        rows = query(f"SELECT id, title FROM {table} ORDER BY id")
        listing = "\n".join(f"ID: {i} | {t}" for i, t in rows)
        await reply(f"{listing}\n\nডিলিট: {cmd} ID" if rows else "কিছু নেই।")
    elif text == "📢 Add Ad":
        await reply("/addad Title | https://example.com")
    elif text == "👥 All Users":
        await reply(f"👥 Total Users: {query('SELECT COUNT(*) FROM users')[0][0]}")
    elif text == "📊 Statistics":
        counts = [query(f"SELECT COUNT(*) FROM {t}")[0][0]
                  for t in ("users", "videos", "unlocks", "blocked")]
        await reply("📊 Users: {}\nVideos: {}\nUnlocks: {}\nBlocked: {}"
                    .format(*counts))
    elif text == "📩 Broadcast":
        await reply("/broadcast Your Message")


async def admin_input(update, context, wait, text):
    reply = update.message.reply_text
    if wait == "support":
        name = text.strip().lstrip("@")
        if not (name.replace("_", "").isalnum() and name.isascii()):
            await reply("❌ সঠিক username পাঠান।")
            return
        query("INSERT OR REPLACE INTO settings VALUES ('support', ?)", (name,))
        await reply(f"✅ সাপোর্ট সেট হয়েছে: @{name}")
    elif wait == "monetag":
        url = text.strip()
        if not url.startswith("https://") or " " in url:
            await reply("❌ https:// দিয়ে শুরু হওয়া সঠিক লিংক পাঠান।")
            return
        query("INSERT OR REPLACE INTO settings VALUES ('monetag', ?)", (url,))
        await reply("✅ Monetag লিংক সেট হয়েছে।")
    elif wait in ("addch", "delch"):
        name = text.strip().split("/")[-1].lstrip("@").lower()
        if not (name.replace("_", "").isalnum() and name.isascii()):
            await reply("❌ সঠিক username পাঠান।")
            return
        if wait == "delch":
            query("DELETE FROM channels WHERE username=?", (name,))
            await reply(f"✅ তালিকায় আর নেই: @{name}")
        else:
            try:
                me = await context.bot.get_chat_member(f"@{name}", context.bot.id)
                ok = me.status == "administrator"
            except TelegramError:
                ok = False
            if not ok:
                await reply("❌ বট ওই চ্যানেলের Admin নয়, অথবা username ভুল।")
                return
            query("INSERT OR IGNORE INTO channels VALUES (?)", (name,))
            await reply(f"✅ চ্যানেল যোগ হয়েছে: @{name}")
    else:
        try:
            target = int(text.strip())
        except ValueError:
            await reply("❌ শুধু সংখ্যার Telegram ID পাঠান।")
            return
        if target == ADMIN_ID:
            await reply("❌ অ্যাডমিনকে ব্লক করা যাবে না।")
        elif wait == "block":
            query("INSERT OR IGNORE INTO blocked VALUES (?)", (target,))
            await reply(f"🚫 ব্লক করা হয়েছে: {target}")
        else:
            query("DELETE FROM blocked WHERE user_id=?", (target,))
            await reply(f"✅ আনব্লক করা হয়েছে: {target}")
    context.user_data.clear()


async def receive_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if (update.effective_user.id != ADMIN_ID
            or context.user_data.get("wait") != "video"):
        return
    message = update.message
    if not message.video:
        await message.reply_text("❌ File হিসেবে নয়, ভিডিও হিসেবে পাঠান।")
        return
    title = message.caption or "New Video"
    query("INSERT INTO videos(title, file_id) VALUES (?, ?)",
          (title, message.video.file_id))
    context.user_data.clear()
    await message.reply_text(f"✅ ভিডিও যোগ হয়েছে: {title}")


async def delete_item(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    is_video = update.message.text.startswith("/delvideo")
    table = "videos" if is_video else "ads"
    try:
        item_id = int(context.args[0])
    except (IndexError, ValueError):
        await update.message.reply_text("ব্যবহার: /delvideo ID বা /delad ID")
        return
    if not query(f"SELECT 1 FROM {table} WHERE id=?", (item_id,)):
        await update.message.reply_text("❌ এই ID পাওয়া যায়নি।")
        return
    query(f"DELETE FROM {table} WHERE id=?", (item_id,))
    if is_video:
        query("DELETE FROM unlocks WHERE video_id=?", (item_id,))
    await update.message.reply_text("✅ Deleted!")


async def addad(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    title, _, url = " ".join(context.args).partition("|")
    title, url = title.strip(), url.strip()
    if not title or not url.startswith(("https://", "http://")):
        await update.message.reply_text("/addad Title | https://example.com")
        return
    query("INSERT INTO ads(title, url) VALUES (?, ?)", (title, url))
    await update.message.reply_text("✅ Advertisement Added!")


async def broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    parts = update.message.text.split(maxsplit=1)  # নতুন লাইন ঠিক থাকে
    if len(parts) < 2:
        await update.message.reply_text("/broadcast Your Message")
        return
    users = query("SELECT user_id FROM users WHERE user_id NOT IN"
                  " (SELECT user_id FROM blocked)")
    sent = 0
    for (user_id,) in users:
        try:
            await context.bot.send_message(user_id, parts[1])
            sent += 1
        except Exception:
            logging.exception("Broadcast failed for %s", user_id)
    await update.message.reply_text(f"📩 Sent: {sent}/{len(users)}")


# ---------- NOTIFICATION ----------
async def send_notification(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    context.user_data.clear()
    users = query("SELECT user_id FROM users WHERE user_id != ? AND user_id NOT IN"
                  " (SELECT user_id FROM blocked)", (ADMIN_ID,))
    sent = 0
    for (user_id,) in users:
        try:
            await message.copy(user_id)
            sent += 1
        except TelegramError:
            logging.exception("Notification failed for %s", user_id)
        await asyncio.sleep(0.05)  # Telegram-এর limit এড়াতে
    await message.reply_text(f"🔔 পাঠানো হয়েছে: {sent}/{len(users)}")


async def ad_watched(update: Update, context: ContextTypes.DEFAULT_TYPE):
    saved = context.user_data.get("unlock")
    if not saved or update.message.web_app_data.data != saved[0]:
        await update.message.reply_text("❌ আবার ভিডিওটি বেছে নিন।",
                                        reply_markup=main_menu())
        return
    del context.user_data["unlock"]
    video = query("SELECT title, file_id FROM videos WHERE id=?", (saved[1],))
    if not video:
        await update.message.reply_text("❌ ভিডিও পাওয়া যায়নি।",
                                        reply_markup=main_menu())
        return
    query("INSERT OR IGNORE INTO unlocks VALUES (?, ?)",
          (update.effective_user.id, saved[1]))
    await update.message.reply_text("✅ আনলক হয়েছে!", reply_markup=main_menu())
    await update.message.reply_video(video[0][1], caption=f"🎬 {video[0][0]}")


async def router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message:
        return
    if message.web_app_data:
        await ad_watched(update, context)
    elif (update.effective_user.id == ADMIN_ID
            and context.user_data.get("wait") == "notify"
            and message.text not in ADMIN_BUTTONS):
        await send_notification(update, context)
    elif message.video or message.document:
        await receive_video(update, context)
    elif message.text:
        await message_handler(update, context)


# ---------- TEXT ----------
ADMIN_BUTTONS = {
    "➕ Add Video", "🗑 Delete Video", "🎧 Set Support", "🚫 Block User",
    "✅ Unblock User", "📢 Add Ad", "🗑 Delete Ad", "👥 All Users",
    "📊 Statistics", "📩 Broadcast", "⬅️ Main Menu",
    "📡 Add Channel", "➖ Delete Channel",
    "🔔 Notification", "💰 Monetag Link",
}


async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    user_pages = {"🎬 Video": show_videos, "👤 Profile": profile,
                  "📢 Ads": ads_menu}
    if update.effective_user.id == ADMIN_ID:
        if text in ADMIN_BUTTONS:
            context.user_data.clear()
            await admin_button(update, context, text)
            return
        wait = context.user_data.get("wait")
        if wait in ("support", "block", "unblock", "addch", "delch", "monetag") and text not in user_pages:
            await admin_input(update, context, wait, text)
            return
    if text == "⬅️ Main Menu":
        await update.message.reply_text("মূল মেনু", reply_markup=main_menu())
    elif text in user_pages:
        await user_pages[text](update)
    elif text == "🎧 Support":
        await update.message.reply_text(f"🎧 যোগাযোগ করুন: @{support_name()}")


def main():
    if not BOT_TOKEN:
        print("❌ Please enter your BOT_TOKEN first!")
        return
    setup_database()
    start_web_server()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(TypeHandler(Update, gate), group=-1)
    for name, func in (("start", start), ("admin", admin), ("addad", addad),
                       ("delvideo", delete_item), ("delad", delete_item),
                       ("broadcast", broadcast)):
        app.add_handler(CommandHandler(name, func))
    app.add_handler(CallbackQueryHandler(check_join, pattern=r"^check_join$"))
    app.add_handler(CallbackQueryHandler(video_callback, pattern=r"^video_\d+$"))
    app.add_handler(CallbackQueryHandler(verify_callback, pattern=r"^verify_\d+$"))
    app.add_handler(MessageHandler(~filters.COMMAND, router))
    print("🤖 BOT IS RUNNING...")
    app.run_polling()


if __name__ == "__main__":
    main()
