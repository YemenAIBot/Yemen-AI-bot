import logging
import os
import asyncpg
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ----------------- الإعدادات والمتغيرات العامة -----------------
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# التوكن الثابت لضمان الاستقرار
BOT_TOKEN = "9145376424:AAHahzC-NSRFvYuCPK2-L7djNEtQDcsKncs"

# إعدادات التسعير والصرف (535 ريال = 1 دولار)
EXCHANGE_RATE = 535.0
PROFIT_MARGIN_RATIO = 0.7  # نسبة الاحتفاظ بهامش الربح (مثلاً 70% من القيمة المدفوعة تذهب لرصيد المفتاح الفعلي)

# قاعدة البيانات (Railway PostgreSQL) - يتم جلبها من متغيرات البيئة أو وضع رابط الاتصال مباشرة
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:password@localhost:5432/yemen_ai")

# معرف مجموعة الإدارة (قم بتغييره إلى معرف مجموعة الإدارة الخاصة بك)
ADMIN_GROUP_ID = -1001234567890 

# جلسات المستخدمين المؤقتة لتتبع خطوات الإدخال
user_states = {}

# ----------------- تهيئة قاعدة البيانات -----------------
async def init_db():
    conn = await asyncpg.connect(DATABASE_URL)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id BIGINT PRIMARY KEY,
            username TEXT,
            email TEXT,
            balance FLOAT DEFAULT 0.0,
            referred_by BIGINT
        );
        CREATE TABLE IF NOT EXISTS transactions (
            transaction_id TEXT PRIMARY KEY,
            user_id BIGINT,
            amount_yer FLOAT,
            amount_usd FLOAT,
            type TEXT,
            status TEXT
        );
    """)
    await conn.close()

# ----------------- القائمة الرئيسية (Start) -----------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    
    # التحقق من وجود رابط إحالة (Referral)
    if context.args and context.args[0].startswith("ref_"):
        try:
            ref_id = int(context.args[0].split("_")[1])
            if ref_id != user.id:
                conn = await asyncpg.connect(DATABASE_URL)
                existing = await conn.fetchval("SELECT user_id FROM users WHERE user_id = $1", user.id)
                if not existing:
                    await conn.execute("INSERT INTO users (user_id, username, referred_by) VALUES ($1, $2, $3)", 
                                       user.id, user.username, ref_id)
                await conn.close()
        except Exception as e:
            logger.error(f"Error handling referral: {e}")

    welcome_text = (
        f"مرحباً بك يا {user.first_name} في منصة Yemen AI 🤖\n\n"
        "منصتك المتكاملة للحصول على مفاتيح واجهات البرمجة، الاشتراكات الشهرية، وحزم الذكاء الاصطناعي بسهولة ويسر.\n\n"
        "اختر ما يناسب احتياجك من القائمة أدناه:"
    )
    
    keyboard = [
        [InlineKeyboardButton("🛍️ شراء مفتاح API ورصيد خارجي", callback_data="buy_api_menu")],
        [InlineKeyboardButton("🗓️ شراء اشتراك شهري للتطبيقات", callback_data="buy_sub_menu")],
        [InlineKeyboardButton("📊 سجل الاستهلاك والرصيد الحالي", callback_data="check_usage")],
        [InlineKeyboardButton("🎁 رابط الدعوة وخصم 10%", callback_data="ref_link")],
        [InlineKeyboardButton("📞 التواصل والدعم الفني", callback_data="support")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    if update.message:
        await update.message.reply_text(welcome_text, reply_markup=reply_markup)
    elif update.callback_query:
        query = update.callback_query
        await query.answer()
        await query.message.edit_text(welcome_text, reply_markup=reply_markup)

# ----------------- معالجة الأزرار والقوائم -----------------
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user_id = query.from_user.id
    
    if data == "buy_api_menu":
        text = "🛍️ **قسم شراء مفاتيح الـ API وحسابات المنصة:**\n\nاختر نوع الخدمة التي تريدها:"
        keyboard = [
            [InlineKeyboardButton("🔗 مفتاح API لتطبيق خارجي (Chatbox/Cherry)", callback_data="api_external")],
            [InlineKeyboardButton("🌐 إنشاء حساب بريد مع رصيد في موقع Yemen AI", callback_data="api_website")],
            [InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data == "api_external":
        text = "🤖 **اختر نوع النموذج (Model Scope) المفضل لمفتاحك:**"
        keyboard = [
            [InlineKeyboardButton("🟢 نموذج GPT (شامل وسريع)", callback_data="model_gpt")],
            [InlineKeyboardButton("🟣 نموذج Claude (ذكي للمهام المعقدة)", callback_data="model_claude")],
            [InlineKeyboardButton("🌐 كل النماذج المتاحة (Global)", callback_data="model_all")],
            [InlineKeyboardButton("🔙 العودة", callback_data="buy_api_menu")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

        elif data.startswith("model_"):
        model_choice = data.split("_")[1]
        user_states[user_id] = {"action": "external_api", "model": model_choice}
        
        text = (
            f"💵 **اختر رصيد الشحن المطلوب للمفتاح:**\n"
            f"💡 *ملاحظة هامة:* سعر الصرف الحالي `1$ = {EXCHANGE_RATE} ريال يمني`\n\n"
            "اختر المبلغ بالدولار أدناه:"
        )
        keyboard = [
            [InlineKeyboardButton("5$", callback_data="amount_5"), InlineKeyboardButton("10$", callback_data="amount_10")],
            [InlineKeyboardButton("15$", callback_data="amount_15"), InlineKeyboardButton("20$", callback_data="amount_20")],
            [InlineKeyboardButton("30$", callback_data="amount_30"), InlineKeyboardButton("50$", callback_data="amount_50")],
            [InlineKeyboardButton("100$", callback_data="amount_100")],
            [InlineKeyboardButton("🔙 العودة", callback_data="api_external")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

        elif data.startswith("amount_"):
        usd_amount = float(data.split("_")[1])
        yer_amount = usd_amount * EXCHANGE_RATE
        
        if user_id in user_states:
            user_states[user_id]["usd_amount"] = usd_amount
            user_states[user_id]["yer_amount"] = yer_amount
            action_type = user_states[user_id].get("action")
            
            # 1. إذا كان مفتاح خارجي: نتخطى الإيميل نهائياً ونعرض حساب جيب فوراً
            if action_type == "external_api":
                user_states[user_id]["step"] = "waiting_payment_info"
                jeeb_msg = (
                    f"💳 **ملخص الطلب:**\n"
                    f"🔹 الرصيد المختار: **${usd_amount}** (يعادل: **{yer_amount:,.0f} ريال يمني**)\n\n"
                    f"🏦 من فضلك اودع المبلغ المحدد عبر حساب جيب (تحويل إلى مشترك)\n"
                    f"• **رقم الحساب:** `0773617`\n"
                    f"• **اسم الحساب:** `لطف اسماعيل لطف عبدالاله`\n\n"
                    f"📝 **مطلوب لتأكيد الطلب:**\n"
                    f"أرسل الآن تفاصيل التحويل في رسالة واحدة بالصيغة الآتية:\n"
                    f"*(اسم المودع، رقم هاتف المودع، رقم عملية التحويل)*\n\n"
                    f"⚠️ **تحذير هام:** نرجوا منكم إزالة خاصية إخفاء البيانات الشخصية حتى نستطيع تأكيد العملية أو أن العملية ستتأخر أو تلغى."
                )
                await query.message.edit_text(jeeb_msg, parse_mode="Markdown")
                return

            # 2. إذا كان اشتراك شهري للتطبيقات (يبقى يطلب الإيميل)
            if action_type == "monthly_sub":
                user_states[user_id]["step"] = "email"
                text = (
                    f"💳 **ملخص الطلب:**\n"
                    f"🔹 الرصيد المختار: **${usd_amount}** (يعادل: **{yer_amount:,.0f} ريال يمني**)\n\n"
                    f"📧 من فضلك أرسل **البريد الإلكتروني** الخاص بك:"
                )
                await query.message.edit_text(text, parse_mode="Markdown")
                return

    elif data == "api_website":
        # هذا الخيار الوحيد تقريباً الذي يبقي طلب الإيميل مفعل
        user_states[user_id] = {"action": "website_account", "step": "email"}
        text = "📧 أرسل **البريد الإلكتروني** الذي تريد تسجيله في موقع Yemen AI:"
        await query.message.edit_text(text, parse_mode="Markdown")

    elif data == "api_website":
        user_states[user_id] = {"action": "website_account"}
        text = "📧 أرسل **البريد الإلكتروني** الذي تريد تسجيله في موقع Yemen AI:"
        await query.message.edit_text(text, parse_mode="Markdown")

    elif data == "buy_sub_menu":
        text = "🗓️ **اختر التطبيق المراد الاشتراك به شهرياً:**"
        keyboard = [
            [InlineKeyboardButton("📱 تطبيق الذكاء الاصطناعي (1)", callback_data="sub_app_1")],
            [InlineKeyboardButton("💻 تطبيق البرمجة والمساعد (2)", callback_data="sub_app_2")],
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user_id = query.from_user.id
    
    if data == "buy_api_menu":
        text = "🛍️ **قسم شراء مفاتيح الـ API وحسابات المنصة:**\n\nاختر نوع الخدمة التي تريدها:"
        keyboard = [
            [InlineKeyboardButton("🔗 مفتاح API لتطبيق خارجي (Chatbox/Cherry)", callback_data="api_external")],
            [InlineKeyboardButton("🌐 إنشاء حساب بريد مع رصيد في موقع Yemen AI", callback_data="api_website")],
            [InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data == "api_external":
        text = "🤖 **اختر نوع النموذج (Model Scope) المفضل لمفتاحك:**"
        keyboard = [
            [InlineKeyboardButton("🟢 نموذج GPT (شامل وسريع)", callback_data="model_gpt")],
            [InlineKeyboardButton("🟣 نموذج Claude (ذكي للمهام المعقدة)", callback_data="model_claude")],
            [InlineKeyboardButton("🌐 كل النماذج المتاحة (Global)", callback_data="model_all")],
            [InlineKeyboardButton("🔙 العودة", callback_data="buy_api_menu")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data.startswith("model_"):
        model_choice = data.split("_")[1]
        user_states[user_id] = {"action": "external_api", "model": model_choice}
        
        text = (
            f"💵 **اختر رصيد الشحن المطلوب للمفتاح:**\n"
            f"💡 *ملاحظة هامة:* سعر الصرف الحالي `1$ = {EXCHANGE_RATE} ريال يمني`\n\n"
            "اختر المبلغ بالدولار أدناه:"
        )
        keyboard = [
            [InlineKeyboardButton("5$", callback_data="amount_5"), InlineKeyboardButton("10$", callback_data="amount_10")],
            [InlineKeyboardButton("15$", callback_data="amount_15"), InlineKeyboardButton("20$", callback_data="amount_20")],
            [InlineKeyboardButton("30$", callback_data="amount_30"), InlineKeyboardButton("50$", callback_data="amount_50")],
            [InlineKeyboardButton("100$", callback_data="amount_100")],
            [InlineKeyboardButton("🔙 العودة", callback_data="api_external")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data.startswith("amount_"):
        usd_amount = float(data.split("_")[1])
        yer_amount = usd_amount * EXCHANGE_RATE
        
        if user_id in user_states:
            user_states[user_id]["usd_amount"] = usd_amount
            user_states[user_id]["yer_amount"] = yer_amount
            action_type = user_states[user_id].get("action")
            
            # تخطي الإيميل نهائياً وعرض حساب جيب فوراً للمفاتيح الخارجية
            if action_type == "external_api" or action_type is None:
                user_states[user_id]["step"] = "waiting_payment_info"
                jeeb_msg = (
                    f"💳 **ملخص الطلب:**\n"
                    f"🔹 الرصيد المختار: **${usd_amount}** (يعادل: **{yer_amount:,.0f} ريال يمني**)\n\n"
                    f"🏦 من فضلك اودع المبلغ المحدد عبر حساب جيب (تحويل إلى مشترك)\n"
                    f"• **رقم الحساب:** `0773617`\n"
                    f"• **اسم الحساب:** `لطف اسماعيل لطف عبدالاله`\n\n"
                    f"📝 **مطلوب لتأكيد الطلب:**\n"
                    f"أرسل الآن تفاصيل التحويل في رسالة واحدة بالصيغة الآتية:\n"
                    f"*(اسم المودع، رقم هاتف المودع، رقم عملية التحويل)*\n\n"
                    f"⚠️ **تحذير هام:** نرجوا منكم إزالة خاصية إخفاء البيانات الشخصية حتى نستطيع تأكيد العملية أو أن العملية ستتأخر أو تلغى."
                )
                await query.message.edit_text(jeeb_msg, parse_mode="Markdown")
                return

    elif data == "api_website":
        user_states[user_id] = {"action": "website_account", "step": "email"}
        text = "📧 أرسل **البريد الإلكتروني** الذي تريد تسجيله في موقع Yemen AI:"
        await query.message.edit_text(text, parse_mode="Markdown")

    elif data == "buy_sub_menu":
        text = "🗓️ **اختر التطبيق المراد الاشتراك به شهرياً:**"
        keyboard = [
            [InlineKeyboardButton("📱 تطبيق الذكاء الاصطناعي (1)", callback_data="sub_app_1")],
            [InlineKeyboardButton("💻 تطبيق البرمجة والمساعد (2)", callback_data="sub_app_2")],
            [InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data.startswith("sub_app_"):
        app_name = data.split("_")[2]
        user_states[user_id] = {"action": "monthly_sub", "app": app_name, "step": "email"}
        text = f"🗓️ لقد اخترت الاشتراك في التطبيق رقم ({app_name}).\n\n📧 من فضلك أرسل **بريدك الإلكتروني**:"
        await query.message.edit_text(text, parse_mode="Markdown")

    elif data == "check_usage":
        conn = await asyncpg.connect(DATABASE_URL)
        user_data = await conn.fetchrow("SELECT balance FROM users WHERE user_id = $1", user_id)
        await conn.close()
        balance = user_data["balance"] if user_data else 0.0
        
        text = f"📊 رصيدك الحالي: **${balance:.2f}**"
        keyboard = [[InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data == "ref_link":
        bot_username = (await context.bot.get_me()).username
        ref_link = f"https://t.me/{bot_username}?start=ref_{user_id}"
        text = f"🎁 **رابط الدعوة:**\n`{ref_link}`"
        keyboard = [[InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data == "support":
        text = "📞 الدعم الفني: @SupportAdmin"
        keyboard = [[InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))

    elif data == "back_to_start":
        if user_id in user_states:
            del user_states[user_id]
        await start(update, context)

# ----------------- استقبال النصوص والبيانات وإيصالات الدفع -----------------
async def handle_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    text = update.message.text
    
    if user_id not in user_states:
        await update.message.reply_text("يرجى استخدام الأوامر أو القائمة الرئيسية للبدء. اضغط /start")
        return

    state = user_states[user_id]
    step = state.get("step", "")
    action_type = state.get("action", "")

    # إذا كان يطلب الإيميل (فقط لحسابات الموقع أو الاشتراكات)
    if step == "email":
        state["email"] = text
        amount_yer = state.get("yer_amount", 0.0)
        
        state["step"] = "waiting_payment_info"
        user_states[user_id] = state
        
        jeeb_msg = (
            f"💳 **تفاصيل السداد:**\n"
            f"📌 المبلغ المطلوب تسديده: ` {amount_yer:,.0f} ريال يمني `\n\n"
            f"🏦 من فضلك اودع المبلغ المحدد عبر حساب جيب (تحويل إلى مشترك)\n"
            f"• **رقم الحساب:** `0773617`\n"
            f"• **اسم الحساب:** `لطف اسماعيل لطف عبدالاله`\n\n"
            f"📝 **مطلوب لتأكيد الطلب:**\n"
            f"أرسل الآن تفاصيل التحويل في رسالة واحدة بالصيغة الآتية:\n"
            f"*(اسم المودع، رقم هاتف المودع، رقم عملية التحويل)*\n\n"
            f"⚠️ **تحذير هام:** نرجوا منكم إزالة خاصية إخفاء البيانات الشخصية حتى نستطيع تأكيد العملية أو أن العملية ستتأخر أو تلغى."
        )
        await update.message.reply_text(jeeb_msg, parse_mode="Markdown")

    elif step == "waiting_payment_info":
        state["payment_info"] = text
        state["step"] = "waiting_photo"
        user_states[user_id] = state
        await update.message.reply_text("📸 ممتاز! الآن قم بإرسال **صورة إيصال التحويل** كصورة لتأكيد الطلب نهائياً.")

# ----------------- استقبال صور الإيصالات والمعالجة الذكية -----------------
async def handle_photos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id not in user_states:
        await update.message.reply_text("يرجى البدء من القائمة الرئيسية أولاً عبر /start")
        return

    state = user_states[user_id]
    photo_file = await update.message.photo[-1].get_file()
    
    # استخراج رقم العملية (محاكاة ذكية أو استخلاص مبدئي)
    payment_info = state.get("payment_info", "")
    # فرضا نفترض أن آخر جزء من النص هو رقم العملية أو سنطابق بيانات الحماية
    conn = await asyncpg.connect(DATABASE_URL)
    
    # فحص منع الاحتيال (محاكاة التحقق من تكرار رقم العملية)
    # للتبسيط نفترض أن النص كامل بصمة فريدة أو نتحقق منه
    existing_tx = await conn.fetchval("SELECT transaction_id FROM transactions WHERE transaction_id = $1", payment_info)
    
    if existing_tx:
        await conn.close()
        await update.message.reply_text("❌ **خطأ أمني:** رقم العملية أو إيصال الدفع هذا تم استخدامه مسبقاً! لا يمكن تكرار الإيصالات.")
        return

    # حفظ العملية في قاعدة البيانات كمعلقة أو ناجحة
    await conn.execute("INSERT INTO transactions (transaction_id, user_id, amount_yer, amount_usd, type, status) VALUES ($1, $2, $3, $4, $5, $6)",
                       payment_info, user_id, 0.0, 0.0, state.get("action"), "pending")
    await conn.close()

# ----------------- معالجة الأزرار والقوائم (التحديث الجديد) -----------------
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
# ----------------- معالجة الأزرار والقوائم (التحديث الجديد) -----------------
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user_id = query.from_user.id
    
    if data == "buy_api_menu":
        text = "🛍️ **قسم شراء مفاتيح الـ API وحسابات المنصة:**\n\nاختر نوع الخدمة التي تريدها:"
        keyboard = [
            [InlineKeyboardButton("🔗 مفتاح API لتطبيق خارجي (Chatbox/Cherry)", callback_data="api_external")],
            [InlineKeyboardButton("🌐 إنشاء حساب بريد مع رصيد في موقع Yemen AI", callback_data="api_website")],
            [InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data == "api_external":
        text = "🤖 **اختر نوع النموذج (Model Scope) المفضل لمفتاحك:**"
        keyboard = [
            [InlineKeyboardButton("🟢 نموذج GPT (شامل وسريع)", callback_data="model_gpt")],
            [InlineKeyboardButton("🟣 نموذج Claude (ذكي للمهام المعقدة)", callback_data="model_claude")],
            [InlineKeyboardButton("🌐 كل النماذج المتاحة (Global)", callback_data="model_all")],
            [InlineKeyboardButton("🔙 العودة", callback_data="buy_api_menu")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data.startswith("model_"):
        model_choice = data.split("_")[1]
        user_states[user_id] = {"action": "external_api", "model": model_choice}
        
        # ظهور اختيار الرصيد من 5$ إلى 100$ مع توضيح سعر الصرف
        text = (
            f"💵 **اختر رصيد الشحن المطلوب للمفتاح:**\n"
            f"💡 *ملاحظة هامة:* سعر الصرف الحالي `1$ = {EXCHANGE_RATE} ريال يمني`\n\n"
            "اختر المبلغ بالدولار أدناه:"
        )
        keyboard = [
            [InlineKeyboardButton("5$", callback_data="amount_5"), InlineKeyboardButton("10$", callback_data="amount_10")],
            [InlineKeyboardButton("15$", callback_data="amount_15"), InlineKeyboardButton("20$", callback_data="amount_20")],
            [InlineKeyboardButton("30$", callback_data="amount_30"), InlineKeyboardButton("50$", callback_data="amount_50")],
            [InlineKeyboardButton("100$", callback_data="amount_100")],
            [InlineKeyboardButton("🔙 العودة", callback_data="api_external")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data.startswith("amount_"):
        usd_amount = float(data.split("_")[1])
        yer_amount = usd_amount * EXCHANGE_RATE
        
        if user_id in user_states:
            user_states[user_id]["usd_amount"] = usd_amount
            user_states[user_id]["yer_amount"] = yer_amount
            action_type = user_states[user_id].get("action")
            
            # إذا كان مفتاح خارجي: نتخطى خطوة الإيميل ونعرض تفاصيل حساب الجيب فوراً
            if action_type == "external_api":
                user_states[user_id]["step"] = "waiting_payment_info"
                jeeb_msg = (
                    f"💳 **ملخص الطلب:**\n"
                    f"🔹 الرصيد المختار: **${usd_amount}** (يعادل: **{yer_amount:,.0f} ريال يمني**)\n\n"
                    f"🏦 من فضلك اودع المبلغ المحدد عبر حساب جيب (تحويل إلى مشترك)\n"
                    f"• **رقم الحساب:** `0773617`\n"
                    f"• **اسم الحساب:** `لطف اسماعيل لطف عبدالاله`\n\n"
                    f"📝 **مطلوب لتأكيد الطلب:**\n"
                    f"أرسل الآن تفاصيل التحويل في رسالة واحدة بالصيغة الآتية:\n"
                    f"*(اسم المودع، رقم هاتف المودع، رقم عملية التحويل)*\n\n"
                    f"⚠️ **تحذير هام:** نرجوا منكم إزالة خاصية إخفاء البيانات الشخصية حتى نستطيع تأكيد العملية أو أن العملية ستتأخر أو تلغى."
                )
                await query.message.edit_text(jeeb_msg, parse_mode="Markdown")
                return

            # للمسارات الأخرى التي تتطلب إيميل (مثل حسابات الموقع أو الاشتراكات)
            user_states[user_id]["step"] = "email"
            text = (
                f"💳 **ملخص الطلب:**\n"
                f"🔹 الرصيد المختار: **${usd_amount}** (يعادل: **{yer_amount:,.0f} ريال يمني**)\n\n"
                f"📧 من فضلك أرسل **البريد الإلكتروني** الخاص بك:"
            )
            await query.message.edit_text(text, parse_mode="Markdown")

    elif data == "api_website":
        user_states[user_id] = {"action": "website_account", "step": "email"}
        text = "📧 أرسل **البريد الإلكتروني** الذي تريد تسجيله في موقع Yemen AI:"
        await query.message.edit_text(text, parse_mode="Markdown")

    elif data == "buy_sub_menu":
        text = "🗓️ **اختر التطبيق المراد الاشتراك به شهرياً:**"
        keyboard = [
            [InlineKeyboardButton("📱 تطبيق الذكاء الاصطناعي (1)", callback_data="sub_app_1")],
            [InlineKeyboardButton("💻 تطبيق البرمجة والمساعد (2)", callback_data="sub_app_2")],
            [InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data.startswith("sub_app_"):
        app_name = data.split("_")[2]
        user_states[user_id] = {"action": "monthly_sub", "app": app_name, "step": "email"}
        text = f"🗓️ لقد اخترت الاشتراك في التطبيق رقم ({app_name}).\n\n📧 من فضلك أرسل **بريدك الإلكتروني**:"
        await query.message.edit_text(text, parse_mode="Markdown")

    elif data == "check_usage":
        conn = await asyncpg.connect(DATABASE_URL)
        user_data = await conn.fetchrow("SELECT balance FROM users WHERE user_id = $1", user_id)
        await conn.close()
        balance = user_data["balance"] if user_data else 0.0
        
        text = f"📊 رصيدك الحالي: **${balance:.2f}**"
        keyboard = [[InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data == "ref_link":
        bot_username = (await context.bot.get_me()).username
        ref_link = f"https://t.me/{bot_username}?start=ref_{user_id}"
        text = f"🎁 **رابط الدعوة:**\n`{ref_link}`"
        keyboard = [[InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data == "support":
        text = "📞 الدعم الفني: @SupportAdmin"
        keyboard = [[InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))

    elif data == "back_to_start":
        if user_id in user_states:
            del user_states[user_id]
        await start(update, context)

# ----------------- معالجة رسائل البريد وحساب الجيب -----------------
async def handle_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    text = update.message.text
    
    if user_id not in user_states:
        await update.message.reply_text("يرجى استخدام الأوامر أو القائمة الرئيسية للبدء. اضغط /start")
        return

    state = user_states[user_id]
    step = state.get("step", "")

    if step == "email":
        state["email"] = text
        amount_yer = state.get("yer_amount", 0.0)
        
        state["step"] = "waiting_payment_info"
        user_states[user_id] = state
        
        # رسالة حساب الجيب للخدمات الأخرى التي تتطلب إيميل
        jeeb_msg = (
            f"💳 **تفاصيل السداد:**\n"
            f"📌 المبلغ المطلوب تسديده: ` {amount_yer:,.0f} ريال يمني `\n\n"
            f"🏦 من فضلك اودع المبلغ المحدد عبر حساب جيب (تحويل إلى مشترك)\n"
            f"• **رقم الحساب:** `0773617`\n"
            f"• **اسم الحساب:** `لطف اسماعيل لطف عبدالاله`\n\n"
            f"📝 **مطلوب لتأكيد الطلب:**\n"
            f"أرسل الآن تفاصيل التحويل في رسالة واحدة بالصيغة الآتية:\n"
            f"*(اسم المودع، رقم هاتف المودع، رقم عملية التحويل)*\n\n"
            f"⚠️ **تحذير هام:** نرجوا منكم إزالة خاصية إخفاء البيانات الشخصية حتى نستطيع تأكيد العملية أو أن العملية ستتأخر أو تلغى."
        )
        await update.message.reply_text(jeeb_msg, parse_mode="Markdown")

    elif step == "waiting_payment_info":
        state["payment_info"] = text
        state["step"] = "waiting_photo"
        user_states[user_id] = state
        await update.message.reply_text("📸 ممتاز! الآن قم بإرسال **صورة إيصال التحويل** كصورة لتأكيد الطلب نهائياً.")

# ----------------- التشغيل الرئيسي -----------------
def main():
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_messages))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photos))

    print("Bot is running smoothly with full features...")
    app.run_polling()

if __name__ == "__main__":
    import asyncio
    asyncio.get_event_loop().run_until_complete(init_db())
    main()
