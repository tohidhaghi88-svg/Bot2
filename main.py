
# -*- coding: utf-8 -*-
"""
bot.py
نسخه به‌روزشده: شامل سکه، روزانه، سفارش ممبر، زیرمجموعه، انتقال، پیگیری ترک سریع (کمتر از 1 روز -> -5 سکه)
و پنل ادمین پیشرفته برای ویرایش متون و دکمه‌ها/منوها.
طراحی شده برای python-telegram-bot v20+ (async) و اجرا با webhook یا polling.
"""

import os
import logging
import sqlite3
import json
import html
from datetime import datetime, timedelta
from typing import Optional

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, KeyboardButton, ChatMemberUpdated
)
from telegram.ext import (
    ApplicationBuilder, ContextTypes, CommandHandler, MessageHandler,
    CallbackQueryHandler, ConversationHandler, filters, ChatMemberHandler
)

# ---------- تنظیمات ----------
BOT_TOKEN = os.environ.get("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
OWNER_ID = int(os.environ.get("OWNER_ID", "123456789"))
MAIN_CHANNEL_ID = int(os.environ.get("MAIN_CHANNEL_ID", "0"))
WEBHOOK_PATH = os.environ.get("WEBHOOK_PATH", "/webhook")
WEBHOOK_URL = os.environ.get("WEBHOOK_URL")
PORT = int(os.environ.get("PORT", "8443"))
DB_PATH = os.environ.get("DB_PATH", "bot_data.sqlite")

# ---------- لاگ ----------
logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)

# ---------- دیتابیس ----------
def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        balance REAL DEFAULT 0,
        joined_at TEXT,
        last_daily TEXT,
        referrals_count INTEGER DEFAULT 0
    )""")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS orders (
        order_id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_id INTEGER,
        chat_title TEXT,
        chat_bio TEXT,
        chat_link TEXT,
        total_requested INTEGER,
        remaining INTEGER,
        created_at TEXT,
        main_channel_message_id INTEGER
    )""")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS referrals (
        user_id INTEGER PRIMARY KEY,
        referrer_id INTEGER
    )""")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    )""")
    # join records: when a user claimed reward we record join_time and order_id.
    cur.execute("""
    CREATE TABLE IF NOT EXISTS joins (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        order_id INTEGER,
        join_time TEXT
    )""")
    conn.commit()
    conn.close()

# ---------- DB helpers ----------
def db_get_user(user_id: int) -> Optional[dict]:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT user_id, username, balance, joined_at, last_daily, referrals_count FROM users WHERE user_id=?", (user_id,))
    row = cur.fetchone()
    conn.close()
    if row:
        return {"user_id": row[0], "username": row[1], "balance": float(row[2]), "joined_at": row[3], "last_daily": row[4], "referrals_count": int(row[5])}
    return None

def db_ensure_user(user_id: int, username: Optional[str]):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM users WHERE user_id=?", (user_id,))
    if not cur.fetchone():
        now = datetime.now().strftime("%Y-%m-%d")
        cur.execute("INSERT INTO users(user_id, username, balance, joined_at, last_daily, referrals_count) VALUES (?,?,?,?,?,?)",
                    (user_id, username or "", 0.0, now, "", 0))
    else:
        cur.execute("UPDATE users SET username=? WHERE user_id=?", (username or "", user_id))
    conn.commit()
    conn.close()

def db_update_balance(user_id: int, delta: float):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("UPDATE users SET balance = balance + ? WHERE user_id=?", (delta, user_id))
    conn.commit()
    conn.close()

def db_set_last_daily(user_id: int, date_str: str):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("UPDATE users SET last_daily=? WHERE user_id=?", (date_str, user_id))
    conn.commit()
    conn.close()

def db_add_referral(new_user_id: int, referrer_id: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("INSERT OR REPLACE INTO referrals(user_id, referrer_id) VALUES (?, ?)", (new_user_id, referrer_id))
    cur.execute("UPDATE users SET referrals_count = referrals_count + 1 WHERE user_id=?", (referrer_id,))
    cur.execute("UPDATE users SET balance = balance + 20 WHERE user_id=?", (referrer_id,))
    conn.commit()
    conn.close()

def db_create_order(owner_id: int, title: str, bio: str, link: str, total: int) -> int:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    created = datetime.now().isoformat()
    cur.execute("INSERT INTO orders(owner_id, chat_title, chat_bio, chat_link, total_requested, remaining, created_at, main_channel_message_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (owner_id, title, bio, link, total, total, created, None))
    order_id = cur.lastrowid
    conn.commit()
    conn.close()
    return order_id

def db_get_order(order_id: int) -> Optional[dict]:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT order_id, owner_id, chat_title, chat_bio, chat_link, total_requested, remaining, created_at, main_channel_message_id FROM orders WHERE order_id=?", (order_id,))
    row = cur.fetchone()
    conn.close()
    if row:
        return {"order_id": row[0], "owner_id": row[1], "chat_title": row[2], "chat_bio": row[3], "chat_link": row[4], "total_requested": row[5], "remaining": row[6], "created_at": row[7], "main_channel_message_id": row[8]}
    return None

def db_update_order_remaining(order_id: int, new_remaining: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("UPDATE orders SET remaining=? WHERE order_id=?", (new_remaining, order_id))
    conn.commit()
    conn.close()

def db_set_order_message_id(order_id: int, msg_id: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("UPDATE orders SET main_channel_message_id=? WHERE order_id=?", (msg_id, order_id))
    conn.commit()
    conn.close()

def db_delete_order(order_id: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM orders WHERE order_id=?", (order_id,))
    conn.commit()
    conn.close()

def db_record_join(user_id: int, order_id: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    now = datetime.now().isoformat()
    cur.execute("INSERT INTO joins(user_id, order_id, join_time) VALUES (?, ?, ?)", (user_id, order_id, now))
    conn.commit()
    conn.close()

def db_get_recent_join(user_id: int, order_id: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT id, join_time FROM joins WHERE user_id=? AND order_id=? ORDER BY id DESC LIMIT 1", (user_id, order_id))
    row = cur.fetchone()
    conn.close()
    if row:
        return {"id": row[0], "join_time": row[1]}
    return None

def db_get_setting(key: str, default: str = "") -> str:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT value FROM settings WHERE key=?", (key,))
    row = cur.fetchone()
    conn.close()
    if row:
        return row[0]
    return default

def db_set_setting(key: str, value: str):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()

# ---------- پیش‌فرض‌ها ----------
DEFAULT_DAILY_TEXT = "هر روز می‌توانید ۳ سکه رایگان دریافت کنید. دکمه زیر را بزنید تا سکه روزانه‌تان را بگیرید."
# default main menu as list of labels
DEFAULT_MAIN_MENU = ["دریافت سکه🪙", "حساب کاربری 👤", "سفارش ممبر🔋", "زیر مجموعه گیری✉️", "انتقال سکه 📤"]

# ---------- کیبورد سازگار با تنظیمات ----------
def get_main_menu_markup():
    raw = db_get_setting("main_menu", json.dumps(DEFAULT_MAIN_MENU))
    try:
        labels = json.loads(raw)
        # arrange in 2 columns
        rows = []
        for i in range(0, len(labels), 2):
            row = []
            row.append(KeyboardButton(labels[i]))
            if i+1 < len(labels):
                row.append(KeyboardButton(labels[i+1]))
            rows.append(row)
        return ReplyKeyboardMarkup(rows, resize_keyboard=True)
    except Exception:
        return ReplyKeyboardMarkup([[KeyboardButton("دریافت سکه🪙"), KeyboardButton("حساب کاربری 👤")]], resize_keyboard=True)

def back_to_main_keyboard():
    return ReplyKeyboardMarkup([[KeyboardButton("بازگشت به منو اصلی 🔙")]], resize_keyboard=True)

def order_inline_buttons(order_id: int, chat_link: str):
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("عضویت در کانال", url=chat_link)],
        [InlineKeyboardButton("درخواست پاداش", callback_data=f"claim_{order_id}")]
    ])
    return kb

# ---------- Conversation states ----------
(ORDER_WAIT_COUNT, ORDER_WAIT_CHAT_TITLE, ORDER_WAIT_CHAT_BIO, ORDER_WAIT_CHAT_LINK,
 TRANSFER_WAIT_USER, TRANSFER_WAIT_AMOUNT,
 ADMIN_MENU, ADMIN_ADD_BTN, ADMIN_EDIT_CHOOSE, ADMIN_EDIT_VALUE, ADMIN_REMOVE_CHOOSE) = range(11)

# ---------- Handlers ----------
async def start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db_ensure_user(user.id, user.username)
    if context.args:
        arg = context.args[0]
        if arg.startswith("ref_"):
            try:
                ref_id = int(arg.split("_", 1)[1])
                if ref_id != user.id:
                    conn = sqlite3.connect(DB_PATH)
                    cur = conn.cursor()
                    cur.execute("SELECT 1 FROM referrals WHERE user_id=?", (user.id,))
                    if not cur.fetchone():
                        db_add_referral(user.id, ref_id)
                    conn.close()
            except Exception:
                pass
    text = f"سلام {user.mention_html()}!\n\n🔈به منوی اصلی بازگشتید\nلطفا یکی از دکمه‌ها را انتخاب نمایید"
    await update.message.reply_html(text, reply_markup=get_main_menu_markup())

async def help_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("از دکمه‌ها استفاده کن یا /start رو بزن.")

# دریافت سکه
async def recv_coins_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db_ensure_user(user.id, user.username)
    daily_text = db_get_setting("daily_text", DEFAULT_DAILY_TEXT)
    kb = back_to_main_keyboard()
    text = daily_text + "\n\nدکمه‌ها:\n- سکه روزانه (هر روز 3 سکه)\n- مشاهده سفارش‌های فعال در کانال اصلی"
    await update.message.reply_text(text, reply_markup=kb)

async def take_daily_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    u = db_get_user(user.id)
    today = datetime.now().strftime("%Y-%m-%d")
    if u and (u["last_daily"] == today):
        await update.message.reply_text("شما امروز قبلا سکه روزانه را گرفته‌اید. لطفا بعدا تلاش کنید.", reply_markup=back_to_main_keyboard())
        return
    if user.id != OWNER_ID:
        db_update_balance(user.id, 3.0)
        db_set_last_daily(user.id, today)
        await update.message.reply_text("۳ سکه روزانه به حساب شما افزوده شد.", reply_markup=back_to_main_keyboard())
    else:
        await update.message.reply_text("شما مالک ربات هستید؛ سکه‌ها برای شما نامحدود است.", reply_markup=back_to_main_keyboard())

# حساب کاربری
async def account_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db_ensure_user(user.id, user.username)
    u = db_get_user(user.id)
    if not u:
        await update.message.reply_text("خطا در بازیابی اطلاعات.", reply_markup=get_main_menu_markup())
        return
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM orders WHERE owner_id=?", (user.id,))
    total_orders = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM orders WHERE owner_id=? AND remaining=0", (user.id,))
    completed = cur.fetchone()[0]
    conn.close()
    joined_year = u["joined_at"]
    text = (
        f"حساب کاربری شما:\n\n"
        f"منشن: {user.mention_html()}\n"
        f"آیدی عددی: <code>{user.id}</code>\n"
        f"تعداد سفارش‌ها: {total_orders}\n"
        f"تعداد سفارش‌های انجام شده: {completed}\n"
        f"تاریخ عضویت در ربات: {joined_year}\n"
        f"تعداد زیرمجموعه‌ها: {u['referrals_count']}\n"
        f"موجودی سکه: {u['balance']}"
    )
    await update.message.reply_html(text, reply_markup=back_to_main_keyboard())

# سفارش ممبر
async def order_start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db_ensure_user(user.id, user.username)
    await update.message.reply_text("تعداد ممبر درخواستی را وارد کنید (حداقل 30 و حداکثر 1000000):", reply_markup=back_to_main_keyboard())
    return ORDER_WAIT_COUNT

async def order_count_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text.strip()
    try:
        count = int(txt)
    except:
        await update.message.reply_text("لطفا یک عدد صحیح وارد کنید.", reply_markup=back_to_main_keyboard())
        return ORDER_WAIT_COUNT
    if count < 30 or count > 1000000:
        await update.message.reply_text("تعداد باید بین 30 و 1000000 باشد.", reply_markup=back_to_main_keyboard())
        return ORDER_WAIT_COUNT
    context.user_data["order_count"] = count
    await update.message.reply_text("نام (عنوان) کانال یا گروه خود را وارد کنید:", reply_markup=back_to_main_keyboard())
    return ORDER_WAIT_CHAT_TITLE

async def order_chat_title_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["order_title"] = update.message.text or ""
    await update.message.reply_text("بیوگرافی / توضیح کوتاه کانال یا گروه را وارد کنید:", reply_markup=back_to_main_keyboard())
    return ORDER_WAIT_CHAT_BIO

async def order_chat_bio_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["order_bio"] = update.message.text or ""
    await update.message.reply_text("لینک کانال یا گروه (https://t.me/yourchannel یا @yourchannel یا -100...) را وارد کنید:", reply_markup=back_to_main_keyboard())
    return ORDER_WAIT_CHAT_LINK

async def order_chat_link_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db_ensure_user(user.id, user.username)
    link = update.message.text.strip()
    count = context.user_data.get("order_count")
    title = context.user_data.get("order_title", "")
    bio = context.user_data.get("order_bio", "")
    cost = 0.5 * count
    u = db_get_user(user.id)
    balance = u["balance"] if u else 0.0
    if user.id != OWNER_ID and balance < cost:
        await update.message.reply_text(f"موجودی کافی نیست. هزینه سفارش {cost} سکه است و شما {balance} سکه دارید.", reply_markup=get_main_menu_markup())
        return ConversationHandler.END
    if user.id != OWNER_ID:
        db_update_balance(user.id, -cost)
    order_id = db_create_order(user.id, title, bio, link, count)
    order = db_get_order(order_id)
    order_text = (
        f"📣 سفارش ممبر جدید\n\n"
        f"مالک سفارش: {user.mention_html()}\n"
        f"عنوان کانال/گروه: {html.escape(title)}\n"
        f"توضیحات: {html.escape(bio)}\n"
        f"تعداد درخواستی: {count}\n"
        f"سکه پاداش برای هر کاربر: 4\n"
        f"برای دریافت پاداش پس از عضویت، دکمه «درخواست پاداش» را بزنید."
    )
    try:
        sent = await context.bot.send_message(chat_id=MAIN_CHANNEL_ID, text=order_text, parse_mode="HTML", reply_markup=order_inline_buttons(order_id, link))
        db_set_order_message_id(order_id, sent.message_id)
    except Exception as e:
        logger.exception("ارسال سفارش به کانال اصلی موفقیت‌آمیز نبود: %s", e)
        await update.message.reply_text("خطا در ارسال سفارش به کانال اصلی. لطفا اطمینان حاصل کن که BOT در کانال اصلی عضو و اجازه ارسال دارد.", reply_markup=get_main_menu_markup())
        if user.id != OWNER_ID:
            db_update_balance(user.id, cost)
        db_delete_order(order_id)
        return ConversationHandler.END
    await update.message.reply_text("سفارش شما ثبت شد و به کانال اصلی ارسال گردید.", reply_markup=get_main_menu_markup())
    return ConversationHandler.END

# درخواست پاداش و ثبت زمان پیوستن
async def claim_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    if not data.startswith("claim_"):
        return
    order_id = int(data.split("_", 1)[1])
    order = db_get_order(order_id)
    if not order:
        await query.edit_message_text("این سفارش پیدا نشد یا منقضی شده است.")
        return
    user = query.from_user
    db_ensure_user(user.id, user.username)
    chat_link = order["chat_link"]
    # resolve chat identifier
    try:
        if chat_link.startswith("-100") or chat_link.startswith("@"):
            target_chat = chat_link
        elif chat_link.startswith("https://t.me/"):
            target_chat = chat_link.split("https://t.me/")[-1]
            if not target_chat.startswith("@") and not target_chat.startswith("-"):
                target_chat = "@" + target_chat
        else:
            target_chat = chat_link
    except:
        target_chat = chat_link
    try:
        member = await context.bot.get_chat_member(chat_id=target_chat, user_id=user.id)
        status = member.status
        if status in ("member", "creator", "administrator"):
            db_update_balance(user.id, 4.0)
            # record join time for potential future leave-check
            db_record_join(user.id, order_id)
            new_rem = order["remaining"] - 1
            if new_rem < 0:
                new_rem = 0
            db_update_order_remaining(order_id, new_rem)
            await context.bot.send_message(chat_id=user.id, text="🎉 تبریک! ۴ سکه پاداش به حساب شما افزوده شد.", reply_markup=get_main_menu_markup())
            if new_rem == 0 and order["main_channel_message_id"]:
                try:
                    await context.bot.delete_message(chat_id=MAIN_CHANNEL_ID, message_id=order["main_channel_message_id"])
                except Exception:
                    pass
                db_delete_order(order_id)
        else:
            await context.bot.send_message(chat_id=user.id,
                                           text=("برای تایید عضویت و دریافت پاداش، ابتدا باید به کانال/گروه مورد نظر بپیوندید.\n"
                                                 "اگر پس از عضویت، ربات نتوانست شما را تایید کند، لازم است صاحب سفارش ربات را ادمین کند تا ربات بتواند عضویت‌ها را بررسی کند."),
                                           reply_markup=get_main_menu_markup())
    except Exception as e:
        logger.exception("خطا در بررسی عضویت: %s", e)
        await context.bot.send_message(chat_id=user.id,
                                       text=("ربات قادر به بررسی عضویت شما در کانال/گروه نیست. "
                                             "لطفا صاحب سفارش یا ادمین گروه ربات را به عنوان ادمین وارد کند یا لینک/آیدی کانال را بررسی کنید."),
                                       reply_markup=get_main_menu_markup())

# چک ترک شدن کاربر: اگر کاربر کمتر از 1 روز بعد از join خارج شود -> کسر 5 سکه
async def chat_member_update_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # update is ChatMemberUpdated
    try:
        cm: ChatMemberUpdated = update.chat_member
        user = cm.new_chat_member.user
        old_status = cm.old_chat_member.status
        new_status = cm.new_chat_member.status
        chat = cm.chat
        # consider leave when new_status is 'left' or 'kicked'
        if new_status in ("left", "kicked"):
            # Find joins for this user where order chat_link corresponds to this chat (we need to map orders' chat_link to chat.id)
            # We'll check joins for this user across recent joins and see if any join corresponds to an order whose chat_link matches chat.username or chat.id
            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            cur.execute("SELECT id, order_id, join_time FROM joins WHERE user_id=? ORDER BY id DESC LIMIT 10", (user.id,))
            rows = cur.fetchall()
            conn.close()
            for r in rows:
                join_id, order_id, join_time = r
                order = db_get_order(order_id)
                # order can be None if deleted after completion; try to compare with stored link via chat id/username in safe manner
                if order:
                    order_link = order.get("chat_link","")
                    matches = False
                    try:
                        # compare chat.id if order_link was numeric -100...
                        if str(chat.id).startswith("-"):
                            # chat.id is int like -100..., compare with order_link if it contains digits
                            if order_link and str(order_link).startswith(str(chat.id)):
                                matches = True
                        # compare username
                        if chat.username and ("@" + chat.username) in order_link:
                            matches = True
                        if order_link.startswith("https://t.me/"):
                            if chat.username and chat.username in order_link:
                                matches = True
                    except:
                        pass
                    if matches:
                        # compute elapsed
                        try:
                            jt = datetime.fromisoformat(join_time)
                            elapsed = datetime.now() - jt
                            if elapsed < timedelta(days=1):
                                # deduct 5 coins (but not from OWNER)
                                if user.id != OWNER_ID:
                                    db_update_balance(user.id, -5.0)
                                    try:
                                        await context.bot.send_message(chat_id=user.id, text="توجه: شما کمتر از ۱ روز پس از پیوستن، از کانال/گروه خارج شدید؛ ۵ سکه از حساب شما کسر شد.", reply_markup=get_main_menu_markup())
                                    except:
                                        pass
                        except Exception:
                            pass
                        # we can stop after the first matching join
                        break
    except Exception as e:
        logger.exception("خطا در chat_member_update_handler: %s", e)

# زیرمجموعه گیری
async def referral_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db_ensure_user(user.id, user.username)
    bot_username = (await context.bot.get_me()).username
    deep = f"https://t.me/{bot_username}?start=ref_{user.id}"
    text = f"لینک مخصوص شما:\n{deep}\n\nبه ازای هر کاربری که از طریق این لینک عضو ربات شود، ۲۰ سکه دریافت می‌کنید."
    await update.message.reply_text(text, reply_markup=back_to_main_keyboard())

# انتقال سکه
async def transfer_start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db_ensure_user(user.id, user.username)
    await update.message.reply_text("لطفا آیدی عددی یا username (بدون @) کاربری که می‌خواهید سکه منتقل کنید وارد کنید:", reply_markup=back_to_main_keyboard())
    return TRANSFER_WAIT_USER

async def transfer_user_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text.strip()
    target_id = None
    if txt.isdigit():
        target_id = int(txt)
    else:
        if txt.startswith("@"):
            txt = txt[1:]
        try:
            chat = await context.bot.get_chat(txt)
            target_id = chat.id
        except Exception:
            await update.message.reply_text("کاربر پیدا نشد. لطفا آیدی عددی وارد کنید یا مطمئن شوید کاربر استارت ربات را زده است.", reply_markup=get_main_menu_markup())
            return ConversationHandler.END
    context.user_data["transfer_target"] = target_id
    await update.message.reply_text("مقدار سکه‌ای که می‌خواهی انتقال بدی (عدد انگلیسی بنویس) — حداقل 20:", reply_markup=back_to_main_keyboard())
    return TRANSFER_WAIT_AMOUNT

async def transfer_amount_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    target = context.user_data.get("transfer_target")
    try:
        amount = float(update.message.text.strip())
    except:
        await update.message.reply_text("لطفا یک عدد معتبر وارد کن.", reply_markup=get_main_menu_markup())
        return ConversationHandler.END
    if amount < 20:
        await update.message.reply_text("کاربر گرامی حداقل تعداد انتقال سکه 20 عدد می‌باشد.", reply_markup=get_main_menu_markup())
        return ConversationHandler.END
    u = db_get_user(user.id)
    if not u or u["balance"] < amount:
        await update.message.reply_text("موجودی شما کمتر از مقدار درخواستی است.", reply_markup=get_main_menu_markup())
        return ConversationHandler.END
    rec = db_get_user(target)
    if not rec:
        try:
            await context.bot.send_message(chat_id=target, text=f"شما یک انتقال سکه از {user.mention_html()} دارید. برای دریافت، لطفا استارت بزنید.", parse_mode="HTML")
            db_ensure_user(target, "")
            rec = db_get_user(target)
        except Exception:
            await update.message.reply_text("کاربر گرامی انتقال انجام نشد و سکه ای از حساب شما کسر نشد\nدلیل : کاربر عضو ربات نمی‌باشد یا ربات را مسدود کرده است", reply_markup=get_main_menu_markup())
            return ConversationHandler.END
    db_update_balance(user.id, -amount)
    db_update_balance(target, amount)
    await update.message.reply_text("انتقال با موفقیت انجام شد.", reply_markup=get_main_menu_markup())
    try:
        await context.bot.send_message(chat_id=target, text=f"کاربر گرامی شما از کاربر {user.mention_html()} به تعداد {amount} سکه دریافت کرده‌اید.", parse_mode="HTML")
    except:
        pass
    return ConversationHandler.END

# بازگشت به منو
async def back_to_main_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🔈به منوی اصلی بازگشتید\nلطفا یکی از دکمه‌ها را انتخاب نمایید", reply_markup=get_main_menu_markup())

# مسیردهی پیام‌های متنی
async def text_message_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    main_menu = json.loads(db_get_setting("main_menu", json.dumps(DEFAULT_MAIN_MENU)))
    if text == "دریافت سکه🪙" or text == main_menu[0]:
        await recv_coins_handler(update, context)
    elif text == "سکه روزانه" or text.lower().startswith("سکه روزانه"):
        await take_daily_handler(update, context)
    elif text == "حساب کاربری 👤" or text == main_menu[1]:
        await account_handler(update, context)
    elif text == "سفارش ممبر🔋" or text == main_menu[2]:
        return await order_start_handler(update, context)
    elif text == "زیر مجموعه گیری✉️" or text == main_menu[3]:
        await referral_handler(update, context)
    elif text == "انتقال سکه 📤" or text == main_menu[4]:
        return await transfer_start_handler(update, context)
    elif text == "بازگشت به منو اصلی 🔙":
        await back_to_main_handler(update, context)
    else:
        await update.message.reply_text("لطفا یکی از دکمه‌ها را انتخاب کنید.", reply_markup=get_main_menu_markup())

# پنل ادمین: ویرایش متون و دکمه‌ها
async def admin_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id != OWNER_ID:
        await update.message.reply_text("دسترسی ادمین ندارید.")
        return ConversationHandler.END
    kb = ReplyKeyboardMarkup([["ویرایش متن سکه روزانه", "مشاهده منوی فعلی"], ["اضافه کردن دکمه به منو", "ویرایش/حذف دکمه"], ["بازگشت به منو اصلی 🔙"]], resize_keyboard=True)
    await update.message.reply_text("پنل ادمین:\nیک گزینه انتخاب کنید.", reply_markup=kb)
    return ADMIN_MENU

async def admin_menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if text == "ویرایش متن سکه روزانه":
        await update.message.reply_text("متن جدید برای نمایش در بخش دریافت سکه را ارسال کنید:", reply_markup=back_to_main_keyboard())
        context.user_data["admin_action"] = "edit_daily_text"
        return ADMIN_EDIT_VALUE
    elif text == "مشاهده منوی فعلی":
        cur = db_get_setting("main_menu", json.dumps(DEFAULT_MAIN_MENU))
        await update.message.reply_text(f"منوی فعلی:\n{cur}", reply_markup=back_to_main_keyboard())
        return ConversationHandler.END
    elif text == "اضافه کردن دکمه به منو":
        await update.message.reply_text("متن دکمه جدید را ارسال کنید:", reply_markup=back_to_main_keyboard())
        context.user_data["admin_action"] = "add_button"
        return ADMIN_ADD_BTN
    elif text == "ویرایش/حذف دکمه":
        menu = json.loads(db_get_setting("main_menu", json.dumps(DEFAULT_MAIN_MENU)))
        lines = [f"{i+1}. {lab}" for i, lab in enumerate(menu)]
        await update.message.reply_text("لیست دکمه‌ها:\n" + "\n".join(lines) + "\n\nبرای ویرایش یک دکمه، شماره آن را ارسال کن. برای حذف نیز میتوانی شماره را ارسال و سپس گزینه حذف را انتخاب کنی.", reply_markup=back_to_main_keyboard())
        context.user_data["admin_action"] = "choose_edit"
        return ADMIN_EDIT_CHOOSE
    elif text == "بازگشت به منو اصلی 🔙":
        await update.message.reply_text("بازگشت", reply_markup=get_main_menu_markup())
        return ConversationHandler.END
    else:
        await update.message.reply_text("گزینه نامعتبر.", reply_markup=get_main_menu_markup())
        return ConversationHandler.END

async def admin_add_btn_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    label = update.message.text.strip()
    try:
        menu = json.loads(db_get_setting("main_menu", json.dumps(DEFAULT_MAIN_MENU)))
    except:
        menu = DEFAULT_MAIN_MENU.copy()
    menu.append(label)
    db_set_setting("main_menu", json.dumps(menu))
    await update.message.reply_text("دکمه جدید اضافه شد.", reply_markup=get_main_menu_markup())
    return ConversationHandler.END

async def admin_edit_choose_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text.strip()
    try:
        idx = int(txt) - 1
    except:
        await update.message.reply_text("عدد معتبر نیست.", reply_markup=get_main_menu_markup())
        return ConversationHandler.END
    menu = json.loads(db_get_setting("main_menu", json.dumps(DEFAULT_MAIN_MENU)))
    if idx < 0 or idx >= len(menu):
        await update.message.reply_text("شماره خارج از محدوده.", reply_markup=get_main_menu_markup())
        return ConversationHandler.END
    # offer edit or delete
    kb = ReplyKeyboardMarkup([["ویرایش متن دکمه", "حذف دکمه"], ["بازگشت به منو اصلی 🔙"]], resize_keyboard=True)
    context.user_data["admin_edit_index"] = idx
    await update.message.reply_text(f"شما دکمه '{menu[idx]}' را انتخاب کردید. انتخاب کن:", reply_markup=kb)
    return ADMIN_REMOVE_CHOOSE

async def admin_remove_choose_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = update.message.text.strip()
    idx = context.user_data.get("admin_edit_index")
    if idx is None:
        await update.message.reply_text("خطا.", reply_markup=get_main_menu_markup())
        return ConversationHandler.END
    menu = json.loads(db_get_setting("main_menu", json.dumps(DEFAULT_MAIN_MENU)))
    if txt == "حذف دکمه":
        removed = menu.pop(idx)
        db_set_setting("main_menu", json.dumps(menu))
        await update.message.reply_text(f"دکمه '{removed}' حذف شد.", reply_markup=get_main_menu_markup())
        return ConversationHandler.END
    elif txt == "ویرایش متن دکمه":
        await update.message.reply_text("متن جدید دکمه را ارسال کنید:", reply_markup=back_to_main_keyboard())
        return ADMIN_EDIT_VALUE
    else:
        await update.message.reply_text("عمل نامعتبر.", reply_markup=get_main_menu_markup())
        return ConversationHandler.END

async def admin_edit_value_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    action = context.user_data.get("admin_action")
    if action == "edit_daily_text":
        db_set_setting("daily_text", update.message.text)
        await update.message.reply_text("متن سکه روزانه ذخیره شد.", reply_markup=get_main_menu_markup())
        return ConversationHandler.END
    # if coming from editing a button
    idx = context.user_data.get("admin_edit_index")
    if idx is not None:
        menu = json.loads(db_get_setting("main_menu", json.dumps(DEFAULT_MAIN_MENU)))
        menu[idx] = update.message.text.strip()
        db_set_setting("main_menu", json.dumps(menu))
        await update.message.reply_text("متن دکمه ویرایش شد.", reply_markup=get_main_menu_markup())
        context.user_data.pop("admin_edit_index", None)
        return ConversationHandler.END
    await update.message.reply_text("هیچ عملی پیدا نشد.", reply_markup=get_main_menu_markup())
    return ConversationHandler.END

# ---------- ساخت اپ و هندلرها ----------
def build_app():
    init_db()
    application = ApplicationBuilder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start_handler))
    application.add_handler(CommandHandler("help", help_handler))

    # claim callback
    application.add_handler(CallbackQueryHandler(claim_callback, pattern=r"^claim_"))

    # order conversation
    order_conv = ConversationHandler(
        entry_points=[MessageHandler(filters.Regex("^سفارش ممبر🔋$"), order_start_handler),
                      MessageHandler(filters.Regex("^سفارش ممبر🔋$"), order_start_handler)],
        states={
            ORDER_WAIT_COUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, order_count_handler)],
            ORDER_WAIT_CHAT_TITLE: [MessageHandler(filters.TEXT & ~filters.COMMAND, order_chat_title_handler)],
            ORDER_WAIT_CHAT_BIO: [MessageHandler(filters.TEXT & ~filters.COMMAND, order_chat_bio_handler)],
            ORDER_WAIT_CHAT_LINK: [MessageHandler(filters.TEXT & ~filters.COMMAND, order_chat_link_handler)],
        },
        fallbacks=[MessageHandler(filters.Regex("^بازگشت به منو اصلی 🔙$"), back_to_main_handler)],
        allow_reentry=True
    )
    application.add_handler(order_conv)

    # transfer conversation
    transfer_conv = ConversationHandler(
        entry_points=[MessageHandler(filters.Regex("^انتقال سکه 📤$"), transfer_start_handler)],
        states={
            TRANSFER_WAIT_USER: [MessageHandler(filters.TEXT & ~filters.COMMAND, transfer_user_handler)],
            TRANSFER_WAIT_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, transfer_amount_handler)]
        },
        fallbacks=[MessageHandler(filters.Regex("^بازگشت به منو اصلی 🔙$"), back_to_main_handler)],
        allow_reentry=True
    )
    application.add_handler(transfer_conv)

    # admin conversation
    admin_conv = ConversationHandler(
        entry_points=[CommandHandler("admin", admin_handler)],
        states={
            ADMIN_MENU: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_menu_handler)],
            ADMIN_ADD_BTN: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_add_btn_handler)],
            ADMIN_EDIT_CHOOSE: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_edit_choose_handler)],
            ADMIN_REMOVE_CHOOSE: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_remove_choose_handler)],
            ADMIN_EDIT_VALUE: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_edit_value_handler)],
        },
        fallbacks=[MessageHandler(filters.Regex("^بازگشت به منو اصلی 🔙$"), back_to_main_handler)],
        allow_reentry=True
    )
    application.add_handler(admin_conv)

    # chat member updates (to track leaves)
    application.add_handler(ChatMemberHandler(chat_member_update_handler, ChatMemberHandler.MY_CHAT_MEMBER))
    # Note: MY_CHAT_MEMBER used to capture bot's own status; however to capture member leave events you may need ChatMemberHandler with ChatMemberHandler.CHAT_MEMBER
    # We'll also add generic chat_member updates:
    application.add_handler(ChatMemberHandler(chat_member_update_handler, ChatMemberHandler.CHAT_MEMBER))

    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_message_router))

    return application

# ---------- اجرا ----------
if __name__ == "__main__":
    app = build_app()
    if WEBHOOK_URL:
        logger.info("Starting webhook mode. WEBHOOK_URL=%s", WEBHOOK_URL)
        app.run_webhook(listen="0.0.0.0", port=PORT, url_path=WEBHOOK_PATH.lstrip("/"),
                        webhook_url=(WEBHOOK_URL.rstrip("/") + "/" + WEBHOOK_PATH.lstrip("/")))
    else:
        logger.info("Starting polling mode (no WEBHOOK_URL).")
        app.run_polling()
