import hashlib
import logging
import os
import re
import sys

import asyncpg
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ----------------- الإعدادات -----------------
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# كل القيم الحساسة من متغيرات Railway (Variables) وليس من الكود
BOT_TOKEN = os.getenv("BOT_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")
ADMIN_GROUP_ID = int(os.getenv("ADMIN_GROUP_ID", "0"))

if not BOT_TOKEN:
    logger.error("المتغير BOT_TOKEN غير موجود في Railway Variables")
    sys.exit(1)
if not DATABASE_URL:
    logger.error("المتغير DATABASE_URL غير موجود في Railway Variables")
    sys.exit(1)

EXCHANGE_RATE = 535.0
AMOUNTS = [5, 10, 15, 20, 30, 50, 100]

JEEB_ACCOUNT = "0773617"
JEEB_NAME = "لطف اسماعيل لطف عبدالاله"

pool = None  # asyncpg pool
user_states = {}


# ----------------- قاعدة البيانات -----------------
async def init_db(app: Application):
    global pool
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5)
    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                email TEXT,
                balance FLOAT DEFAULT 0.0,
                referred_by BIGINT
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transactions (
                transaction_id TEXT PRIMARY KEY,
                user_id BIGINT,
                amount_yer FLOAT,
                amount_usd FLOAT,
                type TEXT,
                status TEXT
            )
            """
        )
        for col in ("payment_info", "email", "details"):
            await conn.execute(f"ALTER TABLE transactions ADD COLUMN IF NOT EXISTS {col} TEXT")
    logger.info("Database ready")


async def close_db(app: Application):
    if pool:
        await pool.close()


# ----------------- أدوات مساعدة -----------------
async def safe_edit(query, text, keyboard=None, parse_mode="Markdown"):
    markup = InlineKeyboardMarkup(keyboard) if keyboard else None
    try:
        await query.message.edit_text(text, reply_markup=markup, parse_mode=parse_mode)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            logger.error(f"edit_text failed: {e}")


def back_button(target="back_to_start", label="🔙 العودة للقائمة الرئيسية"):
    return [InlineKeyboardButton(label, callback_data=target)]


def amounts_keyboard(back_target):
    rows = []
    for i in range(0, len(AMOUNTS), 2):
        rows.append(
            [InlineKeyboardButton(f"{a}$", callback_data=f"amount_{a}") for a in AMOUNTS[i:i + 2]]
        )
    rows.append(back_button(back_target, "🔙 العودة"))
    return rows


def payment_text(usd, yer):
    return (
        f"💳 **ملخص الطلب:**\n"
        f"🔹 الرصيد المختار: **${usd:g}** (يعادل: **{yer:,.0f} ريال يمني**)\n\n"
        f"🏦 من فضلك اودع المبلغ المحدد عبر حساب جيب (تحويل إلى مشترك)\n"
        f"• **رقم الحساب:** `{JEEB_ACCOUNT}`\n"
        f"• **اسم الحساب:** `{JEEB_NAME}`\n\n"
        f"📝 **مطلوب لتأكيد الطلب:**\n"
        f"أرسل الآن تفاصيل التحويل في رسالة واحدة بالصيغة الآتية:\n"
        f"*(اسم المودع، رقم هاتف المودع، رقم عملية التحويل)*\n\n"
        f"⚠️ **تحذير هام:** نرجوا منكم إزالة خاصية إخفاء البيانات الشخصية "
        f"حتى نستطيع تأكيد العملية أو أن العملية ستتأخر أو تلغى."
    )


# ----------------- /start -----------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if update.message:
        referred_by = None
        if context.args and context.args[0].startswith("ref_"):
            try:
                ref_id = int(context.args[0].split("_")[1])
                if ref_id != user.id:
                    referred_by = ref_id
            except (ValueError, IndexError):
                pass
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO users (user_id, username, referred_by) VALUES ($1, $2, $3) "
                    "ON CONFLICT (user_id) DO NOTHING",
                    user.id, user.username, referred_by,
                )
        except Exception as e:
            logger.error(f"start db error: {e}")

    welcome_text = (
        f"مرحباً بك يا {user.first_name} في منصة Yemen AI 🤖\n\n"
        "منصتك المتكاملة للحصول على مفاتيح واجهات البرمجة، الاشتراكات الشهرية، "
        "وحزم الذكاء الاصطناعي بسهولة ويسر.\n\n"
        "اختر ما يناسب احتياجك من القائمة أدناه:"
    )
    keyboard = [
        [InlineKeyboardButton("🛍️ شراء مفتاح API ورصيد خارجي", callback_data="buy_api_menu")],
        [InlineKeyboardButton("🗓️ شراء اشتراك شهري للتطبيقات", callback_data="buy_sub_menu")],
        [InlineKeyboardButton("📊 سجل الاستهلاك والرصيد الحالي", callback_data="check_usage")],
        [InlineKeyboardButton("🎁 رابط الدعوة وخصم 10%", callback_data="ref_link")],
        [InlineKeyboardButton("📞 التواصل والدعم الفني", callback_data="support")],
    ]
    markup = InlineKeyboardMarkup(keyboard)

    if update.message:
        await update.message.reply_text(welcome_text, reply_markup=markup)
    elif update.callback_query:
        try:
            await update.callback_query.message.edit_text(welcome_text, reply_markup=markup)
        except BadRequest as e:
            logger.error(f"start edit failed: {e}")


# ----------------- الأزرار -----------------
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    user_id = query.from_user.id

    # قرارات الإدارة
    if data.startswith(("adm_ok|", "adm_no|")):
        await admin_decision(update, context)
        return

    await query.answer()

    if data == "buy_api_menu":
        await safe_edit(
            query,
            "🛍️ **قسم شراء مفاتيح الـ API وحسابات المنصة:**\n\nاختر نوع الخدمة التي تريدها:",
            [
                [InlineKeyboardButton("🔗 مفتاح API لتطبيق خارجي (Chatbox/Cherry)", callback_data="api_external")],
                [InlineKeyboardButton("🌐 إنشاء حساب بريد مع رصيد في موقع Yemen AI", callback_data="api_website")],
                back_button(),
            ],
        )

    elif data == "api_external":
        await safe_edit(
            query,
            "🤖 **اختر نوع النموذج (Model Scope) المفضل لمفتاحك:**",
            [
                [InlineKeyboardButton("🟢 نموذج GPT (شامل وسريع)", callback_data="model_gpt")],
                [InlineKeyboardButton("🟣 نموذج Claude (ذكي للمهام المعقدة)", callback_data="model_claude")],
                [InlineKeyboardButton("🌐 كل النماذج المتاحة (Global)", callback_data="model_all")],
                back_button("buy_api_menu", "🔙 العودة"),
            ],
        )

    elif data.startswith("model_"):
        user_states[user_id] = {"action": "external_api", "model": data.split("_", 1)[1]}
        await safe_edit(
            query,
            f"💵 **اختر رصيد الشحن المطلوب للمفتاح:**\n"
            f"💡 *ملاحظة هامة:* سعر الصرف الحالي `1$ = {EXCHANGE_RATE:g} ريال يمني`\n\n"
            "اختر المبلغ بالدولار أدناه:",
            amounts_keyboard("api_external"),
        )

    elif data == "api_website":
        user_states[user_id] = {"action": "website_account"}
        await safe_edit(
            query,
            f"💵 **اختر رصيد الشحن لحسابك في الموقع:**\n"
            f"💡 *ملاحظة هامة:* سعر الصرف الحالي `1$ = {EXCHANGE_RATE:g} ريال يمني`",
            amounts_keyboard("buy_api_menu"),
        )

    elif data == "buy_sub_menu":
        await safe_edit(
            query,
            "🗓️ **اختر التطبيق المراد الاشتراك به شهرياً:**",
            [
                [InlineKeyboardButton("📱 تطبيق الذكاء الاصطناعي (1)", callback_data="sub_app_1")],
                [InlineKeyboardButton("💻 تطبيق البرمجة والمساعد (2)", callback_data="sub_app_2")],
                back_button(),
            ],
        )

    elif data.startswith("sub_app_"):
        app_no = data.split("_")[2]
        user_states[user_id] = {"action": "monthly_sub", "app": app_no}
        await safe_edit(
            query,
            f"🗓️ لقد اخترت الاشتراك في التطبيق رقم ({app_no}).\n\n💵 اختر المبلغ:",
            amounts_keyboard("buy_sub_menu"),
        )

    elif data.startswith("amount_"):
        state = user_states.get(user_id)
        if not state:
            await safe_edit(query, "انتهت الجلسة، اضغط /start للبدء من جديد.")
            return
        usd = float(data.split("_")[1])
        yer = usd * EXCHANGE_RATE
        state["usd_amount"], state["yer_amount"] = usd, yer

        if state["action"] == "external_api":
            state["step"] = "waiting_payment_info"
            await safe_edit(query, payment_text(usd, yer))
        else:
            state["step"] = "email"
            await safe_edit(
                query,
                f"💳 **ملخص الطلب:**\n"
                f"🔹 المبلغ المختار: **${usd:g}** (يعادل: **{yer:,.0f} ريال يمني**)\n\n"
                f"📧 من فضلك أرسل **البريد الإلكتروني** الخاص بك:",
            )

    elif data == "check_usage":
        async with pool.acquire() as conn:
            balance = await conn.fetchval("SELECT balance FROM users WHERE user_id = $1", user_id)
        await safe_edit(query, f"📊 رصيدك الحالي: **${(balance or 0.0):.2f}**", [back_button()])

    elif data == "ref_link":
        bot_username = (await context.bot.get_me()).username
        ref_link = f"https://t.me/{bot_username}?start=ref_{user_id}"
        await safe_edit(query, f"🎁 **رابط الدعوة:**\n`{ref_link}`", [back_button()])

    elif data == "support":
        await safe_edit(query, "📞 الدعم الفني: @SupportAdmin", [back_button()], parse_mode=None)

    elif data == "back_to_start":
        user_states.pop(user_id, None)
        await start(update, context)


# ----------------- الرسائل النصية -----------------
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


async def handle_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    text = (update.message.text or "").strip()
    state = user_states.get(user_id)

    if not state:
        await update.message.reply_text("يرجى استخدام الأوامر أو القائمة الرئيسية للبدء. اضغط /start")
        return

    step = state.get("step", "")

    if step == "email":
        if not EMAIL_RE.match(text):
            await update.message.reply_text("❌ البريد الإلكتروني غير صحيح، أعد إرساله.")
            return
        state["email"] = text
        state["step"] = "waiting_payment_info"
        await update.message.reply_text(
            payment_text(state["usd_amount"], state["yer_amount"]), parse_mode="Markdown"
        )

    elif step == "waiting_payment_info":
        parts = [p.strip() for p in re.split(r"[،,\n]", text) if p.strip()]
        if len(parts) < 3:
            await update.message.reply_text(
                "❌ الصيغة غير صحيحة. أرسل: اسم المودع، رقم هاتف المودع، رقم عملية التحويل"
            )
            return
        state["payment_info"] = text
        state["tx_number"] = parts[-1]
        state["step"] = "waiting_photo"
        await update.message.reply_text(
            "📸 ممتاز! الآن قم بإرسال **صورة إيصال التحويل** كصورة لتأكيد الطلب نهائياً.",
            parse_mode="Markdown",
        )

    elif step == "waiting_photo":
        await update.message.reply_text("📸 أرسل صورة الإيصال (كصورة وليس كملف).")


# ----------------- صور الإيصالات -----------------
async def handle_photos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    state = user_states.get(user.id)
    if not state or state.get("step") != "waiting_photo":
        await update.message.reply_text("يرجى البدء من القائمة الرئيسية أولاً عبر /start")
        return

    tx_key = hashlib.md5(state["tx_number"].lower().encode()).hexdigest()
    details = f"app={state.get('app')} model={state.get('model')}"

    try:
        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO transactions (transaction_id, user_id, amount_yer, amount_usd, type, "
                "status, payment_info, email, details) VALUES ($1,$2,$3,$4,$5,'pending',$6,$7,$8)",
                tx_key, user.id, state["yer_amount"], state["usd_amount"], state["action"],
                state["payment_info"], state.get("email"), details,
            )
    except asyncpg.UniqueViolationError:
        await update.message.reply_text(
            "❌ **خطأ أمني:** رقم العملية هذا تم استخدامه مسبقاً! لا يمكن تكرار الإيصالات.",
            parse_mode="Markdown",
        )
        return

    # إرسال للإدارة
    if ADMIN_GROUP_ID:
        caption = (
            f"🆕 طلب جديد\n"
            f"👤 {user.full_name} (@{user.username}) | ID: {user.id}\n"
            f"📦 النوع: {state['action']} {details}\n"
            f"💵 ${state['usd_amount']:g} = {state['yer_amount']:,.0f} ريال\n"
            f"📧 {state.get('email', '-')}\n"
            f"🧾 {state['payment_info']}"
        )
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ تأكيد", callback_data=f"adm_ok|{tx_key}"),
            InlineKeyboardButton("❌ رفض", callback_data=f"adm_no|{tx_key}"),
        ]])
        try:
            await context.bot.send_photo(
                ADMIN_GROUP_ID, update.message.photo[-1].file_id, caption=caption, reply_markup=kb
            )
        except Exception as e:
            logger.error(f"Failed to notify admin group: {e}")

    user_states.pop(user.id, None)
    await update.message.reply_text("✅ تم استلام طلبك، وسيتم مراجعته وتأكيده من الإدارة قريباً.")


# ----------------- قرار الإدارة -----------------
async def admin_decision(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.message.chat.id != ADMIN_GROUP_ID:
        await query.answer("غير مصرح", show_alert=True)
        return

    action, tx_key = query.data.split("|", 1)
    approve = action == "adm_ok"

    async with pool.acquire() as conn:
        async with conn.transaction():
            tx = await conn.fetchrow(
                "SELECT * FROM transactions WHERE transaction_id = $1 FOR UPDATE", tx_key
            )
            if not tx or tx["status"] != "pending":
                await query.answer("تمت معالجة هذا الطلب سابقاً", show_alert=True)
                return
            await conn.execute(
                "UPDATE transactions SET status = $1 WHERE transaction_id = $2",
                "approved" if approve else "rejected", tx_key,
            )
            # رصيد الحساب في الموقع فقط يُضاف تلقائياً
            if approve and tx["type"] == "website_account":
                await conn.execute(
                    "INSERT INTO users (user_id, balance) VALUES ($1, $2) "
                    "ON CONFLICT (user_id) DO UPDATE SET balance = users.balance + $2",
                    tx["user_id"], tx["amount_usd"],
                )

    await query.answer("تم")
    try:
        await query.message.edit_caption(
            (query.message.caption or "") + ("\n\n✅ تم التأكيد" if approve else "\n\n❌ تم الرفض")
        )
    except BadRequest as e:
        logger.error(f"edit_caption failed: {e}")

    try:
        msg = (
            "✅ تم تأكيد الدفع. ستصلك تفاصيل طلبك من الإدارة قريباً."
            if approve
            else "❌ تم رفض طلبك. تواصل مع الدعم الفني لمزيد من التفاصيل."
        )
        await context.bot.send_message(tx["user_id"], msg)
    except Exception as e:
        logger.error(f"notify user failed: {e}")


# ----------------- الأخطاء والتشغيل -----------------
async def on_error(update, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Unhandled error", exc_info=context.error)


async def chat_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Chat ID: {update.effective_chat.id}")


def main():
    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .post_init(init_db)
        .post_shutdown(close_db)
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("id", chat_id))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_messages))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photos))
    app.add_error_handler(on_error)

    logger.info("Bot is running...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
