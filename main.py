import os
import logging
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# تفعيل تسجيل الأخطاء للمراقبة
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)

# تخزين مؤقت لبيانات العميل أثناء محادثة الشراء
user_sessions = {}

# 1. أمر /start (الترحيب والشرح المفصل)
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    welcome_text = (
        f"مرحباً بك يا أخي {user.first_name} في بوت خدمات الذكاء الاصطناعي (Yemen AI) 🇾🇪✨\.نحن هنا لنوفر لك أقوى نماذج الذكاء الاصطناعي العالمية (GPT-4o, Claude 3.5, Gemini) بطرق دفع محلية وسهلة تناسبك دون الحاجة لبطاقات دولية\.\n\n"
        "💡 **لماذا تحتاج خدماتنا؟**\n"
        "• تجاوز مشاكل الحظر والدفع الدولي والدعم الكامل للعملة المحلية.\n"
        "• سرعة فائقة وأسعار اقتصادية تناسب الجميع\.\n\n"
        "🔍 **الفرق بين خيارات الاستخدام لدينا:**\n"
        "1️⃣ **الاشتراك عبر الموقع (Yemen AI):**\n"
        "   • تسجل بإيميلك الشخصي فقط وتستمتع بمنصة جاهزة ومتكاملة تماماً مثل ChatGPT دون أي تعقيد تقني أو إعدادات برمجية\.\n\n"
        "2️⃣ **شراء مفتاح API خاص:**\n"
        "   • تحصل على مفتاح برمجي مخصص وتربطه بتطبيقات خارجية مثل (Chatbox أو Cherry Studio) لكي تستخدم الذكاء الاصطناعي على جهازك بالطريقة التي تفضلها\.\n\n"
        "📅 **الاشتراكات الشهرية:**\n"
        "يتوفر لدينا اشتراكات شهرية مرنة تتناسب مع احتياجك (شبه آلية لضمان أمان تحويلك عبر محفظة جيب)\.\n\n"
        "اختر ما يناسبك للبدء 👇"
    )

    keyboard = [
        [InlineKeyboardButton("🌐 الاشتراك عبر موقع Yemen AI (بالإيميل)", callback_data="type_web")],
        [InlineKeyboardButton("🔑 شراء مفتاح API خاص (لتطبيقات خارجية)", callback_data="type_api")],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    if update.message:
        await update.message.reply_text(welcome_text, reply_markup=reply_markup, parse_mode="Markdown")
    elif update.callback_query:
        await update.callback_query.message.edit_text(welcome_text, reply_markup=reply_markup, parse_mode="Markdown")

# 2. معالجة اختيار نوع الخدمة
async def handle_service_type(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    user_id = query.from_user.id
    user_sessions[user_id] = {}

    if query.data == "type_web":
        user_sessions[user_id]["service_type"] = "web"
        text = (
            "🌐 **اختيار الاشتراك عبر الموقع (Yemen AI):**\n\n"
            "الخطوات ببساطة:\n"
            "1. قم بالتسجيل في موقعنا (يُرجى تزويدنا بالإيميل لاحقاً).\n"
            "2. اختر الباقة الشهرية المناسبة وحول المبلغ عبر محفظة (جيب).\n"
            "3. أرسل إيصال التحويل، وسيتم تفعيل حسابك (ملاحظة: العملية شبه آلية وتستغرق وقتاً قسيراً للمراجعة).\n\n"
            "اختر باقتك الشهرية المفضلة 👇"
        )
        keyboard = [
            [InlineKeyboardButton("باقة 5$ (استخدام متوسط)", callback_data="pkg_5")],
            [InlineKeyboardButton("باقة 10$ (استخدام مكثف)", callback_data="pkg_10")],
            [InlineKeyboardButton("⬅️ رجوع للقائمة الرئيسية", callback_data="back_start")],
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif query.data == "type_api":
        user_sessions[user_id]["service_type"] = "api"
        text = (
            "🔑 **اختيار شراء مفتاح API:**\n\n"
            "الخطوات ببساطة:\n"
            "1. اختر الميزانية (`Max Budget`) ونوع النماذج المطلوبة.\n"
            "2. حول قيمة الاشتراك عبر محفظة (جيب).\n"
            "3. أرسل الإيصال، وسيتأكد النظام ويصدر لك المفتاح تلقائياً (ملاحظة: تأكيد التحويل يستغرق وقتاً قسيراً للمراجعة اليدوية).\n\n"
            "الآن، حدد نوع الموديل المفضّل لمفتاحك الـ API 👇"
        )
        keyboard = [
            [InlineKeyboardButton("🔓 مفتوح (جميع النماذج: GPT, Claude, Gemini...)", callback_data="mode_open")],
            [InlineKeyboardButton("🔒 محدد لنوع واحد فقط (مثلاً GPT فقط)", callback_data="mode_single")],
            [InlineKeyboardButton("⬅️ رجوع للقائمة الرئيسية", callback_data="back_start")],
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

# 3. معالجة اختيار الموديل لمفتاح الـ API وتحديد الـ Max Budget
async def handle_api_mode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id

    if query.data == "back_start":
        await start(update, context)
        return

    if query.data in ["mode_open", "mode_single"]:
        mode_text = "مفتوح لكل النماذج" if query.data == "mode_open" else "محدد لنوع واحد"
        user_sessions.setdefault(user_id, {})["api_mode"] = mode_text

        text = (
            f"✅ لقد اخترت الوضع: **{mode_text}**\n\n"
            "الآن حدد **الـ Max Budget (الميزانية القصوى)** التي تريدها لهذا المفتاح لشهر كامل 👇"
        )
        keyboard = [
            [InlineKeyboardButton("Max Budget: 5$", callback_data="budget_5")],
            [InlineKeyboardButton("Max Budget: 10$", callback_data="budget_10")],
            [InlineKeyboardButton("Max Budget: 20$", callback_data="budget_20")],
            [InlineKeyboardButton("⬅️ رجوع", callback_data="type_api")],
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif query.data.startswith("budget_"):
        budget_val = query.data.split("_")[1]
        user_sessions.setdefault(user_id, {})["max_budget"] = f"${budget_val}"

        # الانتقال لشاشة الدفع وتوضيح التأخير البسيط
        await show_payment_instructions(query, user_id)

    elif query.data.startswith("pkg_"):
        pkg_val = query.data.split("_")[1]
        user_sessions.setdefault(user_id, {})["selected_package"] = f"${pkg_val} شهرياً"
        
        await show_payment_instructions(query, user_id)

# 4. شاشة تعليمات الدفع (مع تنبيه التأخير البسيط وشرح التفعيل)
async def show_payment_instructions(query, user_id):
    session = user_sessions.get(user_id, {})
    service = session.get("service_type")
    
    details = ""
    if service == "web":
        details = f"• الخدمة: اشتراك موقع Yemen AI\n• الباقة: {session.get('selected_package')}"
    else:
        details = f"• الخدمة: مفتاح API خاص\n• النمط: {session.get('api_mode')}\n• الميزانية القصوى: {session.get('max_budget')}"

    text = (
        "💳 **خطوات إتمام الدفع والتفعيل (شبه آلي):**\n\n"
        f"{details}\n\n"
        "1️⃣ قم بالتحويل المبلغ المستحق إلى محفظة **جيب (Jeep)** عبر رقم الحساب التالي: `77xxxxxxx`\n"
        "2️⃣ **⚠️ تنبيه هام:** تأكد من عدم إخفاء اسمك عند التحويل لكي نتمكن من مطابقة الحوالة بسرعة.\n"
        "3️⃣ بعد إتمام التحويل، **أرسل صورة الإيصال أو رقم العملية هنا في البوت**.\n\n"
        "⏳ **ملاحظة للمستخدم:** عملية مراجعة الإيصال وتفعيل اشتراكات المحافظ المحلية **قد تأخذ وقتاً قسيراً (قليلاً)** ريثما يتم التحقق من وصول المبلغ يدوياً، وسنرسل لك بياناتك فوراً بعدها!\n\n"
        "هل قمت بالتحويل وتريد إرسال الإيصال الآن؟"
    )

    keyboard = [
        [InlineKeyboardButton("📤 إرسال إيصال التحويل الآن", callback_data="send_receipt_prompt")],
        [InlineKeyboardButton("🔄 إلغاء والبدء من جديد", callback_data="back_start")],
    ]
    await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

# 5. استلام الرد أو الإيصال من العميل
async def handle_text_or_receipt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    text_received = update.message.text
    
    # رسالة تأكيد استلام الطلب وإخبار العميل بالانتظار البسيط
    await update.message.reply_text(
        "📥 **تم استلام رسالتك/إيصالك بنجاح!**\n\n"
        "جاري إرسال طلبك إلى الإدارة للمراجعة. **نحيطك علماً بأن العملية قد تأخذ وقتاً قسيراً (قليلاً)** حتى نتحقق من محفظة جيب وتفعيل الرابط أو المفتاح على جهازك.\n\n"
        "شكراً لصبرك، سيتم الرد عليك فوراً بالنتيجة! ⏳"
    )

# دالة التشغيل الرئيسية
def main():
    # استبدل 'BOT_TOKEN' بتوكن بوتك الفعلي من BotFather
    app = ApplicationBuilder().token("9145376424:AAHahzC-NSRFvYuCPK2-L7djNEtQDcsKncs").build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(handle_service_type, pattern="^(type_web|type_api)$"))
    app.add_handler(CallbackQueryHandler(handle_api_mode, pattern="^(mode_open|mode_single|budget_|pkg_|back_start)$"))
    app.add_handler(CallbackQueryHandler(start, pattern="^back_start$"))
    
    # استقبال صور الإيصالات أو النصوص من العميل
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_or_receipt))
    app.add_handler(MessageHandler(filters.PHOTO, handle_text_or_receipt))

    print("Bot is running...")
    app.run_polling()

if __name__ == "__main__":
    main()
