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
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# تخزين مؤقت لبيانات العميل أثناء محادثة الشراء
user_sessions = {}

# 1. الترحيب والشرح المفصل (أمر /start)
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    welcome_text = (
        f"مرحباً بك يا **{user.first_name}** في بوت Yemen AI 🤖\n\n"
        "منصة متكاملة للحصول على مفاتيح واجهات البرمجة (APIs) وحزم الذكاء الاصطناعي بسهولة ويسر.\n\n"
        "اختر ما يناسب احتياجك من القائمة أدناه للبدء:"
    )
    
    keyboard = [
        [InlineKeyboardButton("🛍️ شراء مفتاح API جديد", callback_data="buy_api")],
        [InlineKeyboardButton("💳 إيصال تحويل رصيد/مبلغ", callback_data="send_receipt")],
        [InlineKeyboardButton("📞 التواصل والدعم الفني", callback_data="support")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    # التحقق مما إذا كان الطلب ناتجاً عن ضغطة زر أو أمر عادي
    if update.message:
        await update.message.reply_text(welcome_text, reply_markup=reply_markup, parse_mode="Markdown")
    elif update.callback_query:
        query = update.callback_query
        await query.answer()
        await query.message.edit_text(welcome_text, reply_markup=reply_markup, parse_mode="Markdown")

# 2. التعامل مع خيارات القائمة والأزرار
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    data = query.data
    
    if data == "buy_api":
        text = (
            "🤖 **قسم شراء مفاتيح الـ API:**\n\n"
            "يرجى التحويل إلى أحد الحسابات المعتمدة، ثم إرسال صورة إيصال التحويل إلى البوت هنا لتفعيل طلبك فوراً."
        )
        keyboard = [
            [InlineKeyboardButton("📤 إرسال إيصال التحويل الآن", callback_data="send_receipt")],
            [InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
        
    elif data == "send_receipt":
        text = (
            "📸 **إرسال إيصال الدفع:**\n\n"
            "من فضلك قم بإرسال صورة الإيصال أو سكرين شوت التحويل مباشرة في هذه المحادثة، وسيتم مراجعته وتفعيل اشتراكك في أقرب وقت."
        )
        keyboard = [
            [InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
        user_sessions[query.from_user.id] = "waiting_for_receipt"
        
    elif data == "support":
        text = (
            "📞 **الدعم الفني:**\n\n"
            "لأي استفسار أو مشكلة تقنية، يمكنك التواصل مباشرة مع الإدارة عبر المعرف التالي:\n"
            "@SupportAdmin"
        )
        keyboard = [
            [InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="back_to_start")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
        
    elif data == "back_to_start":
        await start(update, context)

# 3. استقبال الصور (الإيصالات) والنصوص من العملاء
async def handle_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    
    # إذا كان المستخدم في حالة انتظار إرسال الإيصال
    if update.message.photo:
        await update.message.reply_text(
            "📥 **تم استلام صورة الإيصال بنجاح!**\n\n"
            "جاري التحقق من الحساب وتجهيز المفتاح الخاص بك. شكراً لصبرك، سيتم الرد عليك قريباً جداً ⏳",
            parse_mode="Markdown"
        )
        # إزالة حالة الانتظار بعد الاستلام
        if user_id in user_sessions:
            del user_sessions[user_id]
    else:
        await update.message.reply_text(
            "مرحباً بك! يرجى استخدام الأوامر أو الأزرار في القائمة الرئيسية، أو إرسال صورة إيصال الدفع في حال قمت بالتحويل."
        )

# دالة التشغيل الرئيسية
def main():
    # سحب التوكن من متغيرات البيئة في Railway أوتوماتيكياً
    token = os.getenv("BOT_TOKEN")

    if not token:
        logger.error("No token found! Please set BOT_TOKEN in Railway variables.")
        return

    app = ApplicationBuilder().token(token).build()

    # إضافة المعالجات (Handlers)
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.PHOTO, handle_messages))

    print("Bot is running...")
    app.run_polling()

if __name__ == "__main__":
    main()
