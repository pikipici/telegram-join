
#!/usr/bin/env python3
import os, sqlite3, logging, re
from datetime import datetime, timezone, timedelta
from typing import Set, Optional

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler,
    ConversationHandler, ChatMemberHandler, ChatJoinRequestHandler,
    ContextTypes, CallbackContext, filters
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("proof-approval-bot")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
IMAGE_PATH = os.getenv("IMAGE_PATH", "assets/welcome.png")
DEFAULT_CAPTION = os.getenv("CAPTION", "Halo! 👋 Selamat datang. Tekan tombol di bawah untuk bergabung.")
DEFAULT_PAYMENT_INFO = (
    "Untuk bergabung ke grup berbayar:\n\n"
    "1) Transfer ke: *BCA 123456789 a.n. Contoh* (atau e-wallet)\n"
    "2) Nominal: *Rp 50.000* / bulan\n"
    "3) Kirim bukti transfer (foto) ke bot ini\n\n"
    "Setelah terverifikasi, kamu akan menerima tautan undangan grup."
)
ADMIN_IDS: Set[int] = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
INVITE_LINK = os.getenv("INVITE_LINK", "").strip()
TARGET_GROUP_ID = os.getenv("TARGET_GROUP_ID", "").strip()

DB_PATH = os.getenv("DB_PATH", "payments.db")
INVITE_TTL_MINUTES = int(os.getenv("INVITE_TTL_MINUTES", "60"))
POST_JOIN_REVOKE_DELAY_SEC = int(os.getenv("POST_JOIN_REVOKE_DELAY_SEC", "5"))

if not BOT_TOKEN:
    raise SystemExit("Env BOT_TOKEN belum diisi.")
if not ADMIN_IDS:
    log.warning("Perhatian: ADMIN_IDS kosong. Tidak ada admin yang akan menerima bukti pembayaran.")

def render_text(s: str) -> str:
    return (s or "").replace("\\n", "\n").replace("\n", "\n")

def db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def _column_exists(cur, table, col):
    cur.execute(f"PRAGMA table_info({table})")
    return any(r[1] == col for r in cur.fetchall())

def init_db():
    conn = db(); cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS manual_payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        username TEXT,
        file_id TEXT NOT NULL,
        status TEXT NOT NULL, -- pending | approved | rejected
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""")
    cur.execute("INSERT OR IGNORE INTO settings(key, value) VALUES('caption', ?)", (DEFAULT_CAPTION,))
    cur.execute("INSERT OR IGNORE INTO settings(key, value) VALUES('payment_info', ?)", (DEFAULT_PAYMENT_INFO,))
    cur.execute("INSERT OR IGNORE INTO settings(key, value) VALUES('price', ?)", ("50000",))

    if not _column_exists(cur, "manual_payments", "invite_link"):
        cur.execute("ALTER TABLE manual_payments ADD COLUMN invite_link TEXT")
    if not _column_exists(cur, "manual_payments", "invite_revoked"):
        cur.execute("ALTER TABLE manual_payments ADD COLUMN invite_revoked INTEGER DEFAULT 0")
    if not _column_exists(cur, "manual_payments", "invite_expires_at"):
        cur.execute("ALTER TABLE manual_payments ADD COLUMN invite_expires_at TEXT")

    conn.commit(); conn.close()

def set_setting(key: str, value: str):
    conn = db(); conn.execute("REPLACE INTO settings(key, value) VALUES(?,?)", (key, value)); conn.commit(); conn.close()

def get_setting(key: str, default: str = "") -> str:
    conn = db(); row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone(); conn.close()
    return row[0] if row else default

def insert_payment(user_id: int, username: Optional[str], file_id: str) -> int:
    now = datetime.now(timezone.utc).isoformat()
    conn = db()
    cur = conn.execute(
        "INSERT INTO manual_payments (user_id, username, file_id, status, created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (user_id, username, file_id, "pending", now, now)
    )
    conn.commit(); oid = cur.lastrowid; conn.close()
    return oid

def set_status(oid: int, status: str) -> bool:
    now = datetime.now(timezone.utc).isoformat()
    conn = db()
    cur = conn.execute("UPDATE manual_payments SET status=?, updated_at=? WHERE id=?", (status, now, oid))
    conn.commit(); ok = cur.rowcount > 0; conn.close()
    return ok

def get_payment(oid: int):
    conn = db(); row = conn.execute("SELECT * FROM manual_payments WHERE id=?", (oid,)).fetchone(); conn.close()
    return row

def save_invite(oid: int, link: str, expires_at: Optional[datetime]):
    conn = db()
    conn.execute("UPDATE manual_payments SET invite_link=?, invite_expires_at=?, invite_revoked=0 WHERE id=?",
                 (link, (expires_at.isoformat() if expires_at else None), oid))
    conn.commit(); conn.close()

def mark_revoked(link: str):
    conn = db(); conn.execute("UPDATE manual_payments SET invite_revoked=1 WHERE invite_link=?", (link,)); conn.commit(); conn.close()

def get_by_invite_link(link: str):
    conn = db(); row = conn.execute("SELECT * FROM manual_payments WHERE invite_link=?", (link,)).fetchone(); conn.close()
    return row

JOIN_CB = "join_now_cb"
def kbd_join():
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔒 Join Sekarang", callback_data=JOIN_CB)]])

def is_admin(uid: int) -> bool:
    return uid in ADMIN_IDS

async def create_and_send_one_time_link(context: ContextTypes.DEFAULT_TYPE, user_id: int, oid: int) -> None:
    if not TARGET_GROUP_ID:
        if INVITE_LINK:
            msg = "✅ Pembayaran *disetujui*.\nSilakan gabung via tautan berikut:\n{}".format(INVITE_LINK)
            await context.bot.send_message(chat_id=user_id, text=msg, parse_mode=ParseMode.MARKDOWN)
        else:
            await context.bot.send_message(chat_id=user_id, text="✅ Pembayaran disetujui.\nAdmin belum menyiapkan grup. Mohon hubungi admin.")
        return
    try:
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=INVITE_TTL_MINUTES)
        link_obj = await context.bot.create_chat_invite_link(
            chat_id=TARGET_GROUP_ID,
            name=f"paid-{user_id}-{oid}",
            member_limit=1,
            expire_date=int(expires_at.timestamp()),
            creates_join_request=False,
        )
        invite = link_obj.invite_link
        save_invite(oid, invite, expires_at)
        msg = "✅ Pembayaran *disetujui*.\nSilakan gabung via tautan berikut (berlaku {} menit):\n{}".format(INVITE_TTL_MINUTES, invite)
        await context.bot.send_message(chat_id=user_id, text=msg, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        log.warning("Gagal membuat invite link: %s", e)
        await context.bot.send_message(chat_id=user_id, text="✅ Pembayaran disetujui.\nGagal membuat tautan otomatis. Mohon hubungi admin untuk menerima tautan undangan.")

async def revoke_link_job(context: CallbackContext):
    data = context.job.data or {}
    invite_link = data.get("invite_link")
    if not invite_link or not TARGET_GROUP_ID:
        return
    try:
        await context.bot.revoke_chat_invite_link(chat_id=TARGET_GROUP_ID, invite_link=invite_link)
        mark_revoked(invite_link)
        log.info("Invite revoked: %s", invite_link)
    except Exception as e:
        log.warning("Gagal revoke link %s: %s", invite_link, e)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    caption = render_text(get_setting('caption', DEFAULT_CAPTION))
    if os.path.exists(IMAGE_PATH):
        try:
            with open(IMAGE_PATH, "rb") as f:
                await context.bot.send_photo(chat_id=chat.id, photo=f, caption=caption, reply_markup=kbd_join())
        except Exception as e:
            log.warning("Gagal kirim foto: %s", e)
            await update.effective_message.reply_text(caption, reply_markup=kbd_join())
    else:
        await update.effective_message.reply_text(caption, reply_markup=kbd_join())

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "Tekan *Join Sekarang* untuk melihat cara pembayaran, lalu kirim *foto bukti transfer* ke chat ini.",
        parse_mode=ParseMode.MARKDOWN
    )

async def on_join_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    payment_info = render_text(get_setting('payment_info', DEFAULT_PAYMENT_INFO))
    await q.message.reply_text(payment_info, parse_mode="Markdown")

async def on_user_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat and update.effective_chat.type != "private":
        return
    user = update.effective_user
    photos = update.effective_message.photo
    if not photos:
        return
    file_id = photos[-1].file_id
    oid = insert_payment(user.id, user.username, file_id)
    await update.effective_message.reply_text("✅ Bukti pembayaran diterima. Menunggu verifikasi admin.")
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Approve", callback_data=f"approve:{oid}"),
        InlineKeyboardButton("❌ Tolak", callback_data=f"reject:{oid}")
    ]])
    caption = "🧾 *Bukti Pembayaran* (#{})\nUser: `{}` @{}".format(oid, user.id, (user.username or "-"))
    for aid in ADMIN_IDS:
        try:
            await context.bot.send_photo(chat_id=aid, photo=file_id, caption=caption, parse_mode=ParseMode.MARKDOWN, reply_markup=kb)
        except Exception as e:
            log.warning("Gagal kirim ke admin %s: %s", aid, e)

async def on_admin_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if not is_admin(uid):
        await q.edit_message_caption(caption="❌ Khusus admin.")
        return
    try:
        action, oid_str = q.data.split(":", 1)
        oid = int(oid_str)
    except Exception:
        return
    record = get_payment(oid)
    if not record:
        try:
            await q.edit_message_caption(caption="Data tidak ditemukan / sudah diproses.")
        except Exception:
            pass
        return
    target_user_id = record["user_id"]
    if action == "approve":
        set_status(oid, "approved")
        await create_and_send_one_time_link(context, target_user_id, oid)
        try:
            await q.edit_message_caption(caption="✅ Approved #{} — link terkirim ke user.".format(oid))
        except Exception:
            pass
    elif action == "reject":
        set_status(oid, "rejected")
        try:
            await context.bot.send_message(chat_id=target_user_id, text="❌ Pembayaran ditolak.")
        except Exception:
            pass
        try:
            await q.edit_message_caption(caption="❌ Rejected #{} — user diberi tahu.".format(oid))
        except Exception:
            pass

WAITING_INFO = 1001
WAITING_PRICE = 1002

def is_admin_msg(update: Update) -> bool:
    u = update.effective_user
    return (u and u.id in ADMIN_IDS)

async def cmd_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin_msg(update):
        await update.effective_message.reply_text("Khusus admin."); return
    payment_info = render_text(get_setting('payment_info', DEFAULT_PAYMENT_INFO))
    price = get_setting('price', '50000')
    msg = "*Info Pembayaran Saat Ini*\n\nHarga: Rp {}\n\n{}".format(price, payment_info)
    await update.effective_message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)

async def cmd_setprice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin_msg(update):
        await update.effective_message.reply_text("Khusus admin."); return
    args = update.effective_message.text.split(None, 1)
    if len(args) == 2:
        value = re.sub(r"[^0-9]", "", args[1]) or args[1].strip()
        set_setting('price', value)
        info = get_setting('payment_info', DEFAULT_PAYMENT_INFO)
        if '{PRICE}' in info:
            set_setting('payment_info', info.replace('{PRICE}', value))
        await update.effective_message.reply_text("Harga diset ke: Rp {}".format(value))
        return
    await update.effective_message.reply_text("Kirim harga baru (angka). Contoh: 50000")
    return WAITING_PRICE

async def msg_waiting_price(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin_msg(update):
        return ConversationHandler.END
    value = re.sub(r"[^0-9]", "", update.effective_message.text)
    if not value:
        await update.effective_message.reply_text("Format tidak valid. Ulangi /setprice 50000 atau ketik angka saja.")
        return WAITING_PRICE
    set_setting('price', value)
    info = get_setting('payment_info', DEFAULT_PAYMENT_INFO)
    if '{PRICE}' in info:
        set_setting('payment_info', info.replace('{PRICE}', value))
    await update.effective_message.reply_text("Harga diset ke: Rp {}".format(value))
    return ConversationHandler.END

async def cmd_setinfo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin_msg(update):
        await update.effective_message.reply_text("Khusus admin."); return
    args = update.effective_message.text.split(None, 1)
    if len(args) == 2:
        set_setting('payment_info', args[1])
        await update.effective_message.reply_text("Payment info diperbarui.")
        return
    await update.effective_message.reply_text(
        "Kirim teks *payment info* yang baru. Anda bisa pakai placeholder `{PRICE}` untuk otomatis mengganti harga.",
        parse_mode=ParseMode.MARKDOWN
    )
    return WAITING_INFO

async def msg_waiting_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin_msg(update):
        return ConversationHandler.END
    set_setting('payment_info', update.effective_message.text)
    await update.effective_message.reply_text("Payment info diperbarui.")
    return ConversationHandler.END

async def cancel_conv(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text("Dibatalkan.")
    return ConversationHandler.END

async def on_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cmu = update.chat_member
    chat_id_str = str(cmu.chat.id)
    if TARGET_GROUP_ID and chat_id_str != str(TARGET_GROUP_ID):
        return
    inv = getattr(cmu, "invite_link", None)
    if not inv:
        return
    used_link = inv.invite_link
    rec = get_by_invite_link(used_link)
    if not rec:
        return
    log.info("Member joined via our link; scheduling revoke: %s", used_link)
    context.job_queue.run_once(revoke_link_job, when=POST_JOIN_REVOKE_DELAY_SEC, data={"invite_link": used_link})

async def on_chat_join_request(update: Update, context: ContextTypes.DEFAULT_TYPE):
    req = update.chat_join_request
    if TARGET_GROUP_ID and str(req.chat.id) != str(TARGET_GROUP_ID):
        return
    inv = req.invite_link
    if not inv:
        return
    used_link = inv.invite_link
    rec = get_by_invite_link(used_link)
    if not rec:
        return
    log.info("Join request via our link; revoking: %s", used_link)
    context.job_queue.run_once(revoke_link_job, when=1, data={"invite_link": used_link})

def build_app():
    init_db()
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("info", cmd_info))
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("setprice", cmd_setprice)],
        states={
            WAITING_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_waiting_price)]
        },
        fallbacks=[CommandHandler("cancel", cancel_conv)],
    ))
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("setinfo", cmd_setinfo)],
        states={
            WAITING_INFO: [MessageHandler(filters.TEXT & ~filters.COMMAND, msg_waiting_info)]
        },
        fallbacks=[CommandHandler("cancel", cancel_conv)],
    ))
    app.add_handler(CallbackQueryHandler(on_join_now, pattern=f"^{JOIN_CB}$"))
    app.add_handler(CallbackQueryHandler(on_admin_action, pattern=r"^(approve|reject):\d+$"))
    app.add_handler(MessageHandler(filters.PHOTO & ~filters.COMMAND, on_user_photo))
    app.add_handler(ChatMemberHandler(on_chat_member))
    app.add_handler(ChatJoinRequestHandler(on_chat_join_request))
    return app

def main():
    app = build_app()
    log.info("Bot berjalan. Tekan Ctrl+C untuk berhenti.")
    app.run_polling(close_loop=False, allowed_updates=["message", "callback_query", "chat_member", "chat_join_request"])

if __name__ == "__main__":
    main()
