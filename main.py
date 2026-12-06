import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import sys
import time
from urllib.parse import parse_qs

import aiohttp
import asyncpg
from aiohttp import web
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

# =====================================================================
#  الإعدادات (كلها من Railway Variables)
# =====================================================================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)
# لا تطبع روابط تيليجرام (فيها التوكن) في اللوجات
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


logger.info("=== loading main.py (v7) ===")


def env_list(name, default):
    return [m.strip() for m in os.getenv(name, default).split(",") if m.strip()]


BOT_TOKEN = os.getenv("BOT_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")
ADMIN_GROUP_ID = int(os.getenv("ADMIN_GROUP_ID", "0"))

# LiteLLM
LITELLM_URL = os.getenv("LITELLM_URL", "").rstrip("/")  # للاتصال من البوت
LITELLM_PUBLIC_URL = (os.getenv("LITELLM_PUBLIC_URL") or LITELLM_URL).rstrip("/")  # يظهر للعميل
LITELLM_MASTER_KEY = os.getenv("LITELLM_MASTER_KEY", "")

# أسماء النماذج يجب أن تطابق model_name الموجودة في إعدادات LiteLLM عندك
MODEL_SCOPES = {
    "gpt": env_list("LITELLM_MODELS_GPT", "gpt-4o,gpt-4o-mini"),
    "claude": env_list("LITELLM_MODELS_CLAUDE", "claude-sonnet-4-5,claude-haiku-4-5"),
    "all": env_list("LITELLM_MODELS_ALL", ""),  # فارغة = كل النماذج في LiteLLM
}
SCOPE_LABELS = {"gpt": "GPT", "claude": "Claude", "all": "كل النماذج المتاحة"}
HIDDEN_MODELS = {m.lower() for m in env_list("LITELLM_HIDE_MODELS", "")}  # نماذج لا تريد عرضها للعملاء


def scope_models(scope):
    """m:<اسم النموذج> = نموذج محدد، وإلا مجموعة من MODEL_SCOPES"""
    if scope and scope.startswith("m:"):
        return [scope[2:]]
    return MODEL_SCOPES.get(scope, [])


def scope_label(scope):
    if scope and scope.startswith("m:"):
        return scope[2:]
    return SCOPE_LABELS.get(scope, scope or "")

# SMS
SMS_SECRET = os.getenv("SMS_WEBHOOK_SECRET", "")
SMS_SENDER_FILTER = os.getenv("SMS_SENDER_FILTER", "")  # اختياري: جزء من اسم/رقم مرسل الرسالة
AMOUNT_TOLERANCE = float(os.getenv("AMOUNT_TOLERANCE_YER", "1"))

BOT_VERSION = "2026-12-06-v7"

EXCHANGE_RATE = float(os.getenv("EXCHANGE_RATE", "535"))
# نسبة الرصيد الفعلي الذي يوضع في المفتاح من المبلغ المدفوع (0.7 = 70%). ضعها 1 لإعطاء المبلغ كاملاً
PROFIT_MARGIN_RATIO = float(os.getenv("PROFIT_MARGIN_RATIO", "0.7"))

AMOUNTS = [5, 10, 15, 20, 30, 50, 100]

JEEB_ACCOUNT = os.getenv("JEEB_ACCOUNT", "0773617")
JEEB_NAME_DISPLAY = os.getenv("JEEB_NAME_DISPLAY", "ل** ا****** ل** ع*******")

# كتالوج الاشتراكات الشهرية: ضع السعر بالدولار مكان None (مثال: 20.0). بدون سعر لا يمكن شراء الاشتراك
SUB_CATALOG = {
    "1": {
        "title": "📱 تطبيق الذكاء الاصطناعي",
        "plans": [
            ("ChatGPT Plus", None),
            ("Claude Pro", None),
            ("Gemini Advanced", None),
            ("Perplexity Pro", None),
            ("Grok", None),
        ],
    },
    "2": {
        "title": "💻 تطبيق البرمجة والمساعد",
        "plans": [
            ("Cursor Pro", None),
            ("GitHub Copilot", None),
            ("Claude Code", None),
        ],
    },
}

DISCOUNT_PERCENT = float(os.getenv("REFERRAL_DISCOUNT_PERCENT", "10"))


def _apply_sub_prices():
    """أسعار الاشتراكات من متغير SUB_PRICES مثل: ChatGPT Plus=20,Claude Pro=22"""
    prices = {}
    for part in os.getenv("SUB_PRICES", "").split(","):
        if "=" in part:
            name, val = part.rsplit("=", 1)
            try:
                prices[name.strip().lower()] = float(val.strip())
            except ValueError:
                pass
    for cat in SUB_CATALOG.values():
        cat["plans"] = [(n, p if p else prices.get(n.lower())) for n, p in cat["plans"]]


_apply_sub_prices()

if not BOT_TOKEN:
    logger.error("المتغير BOT_TOKEN غير موجود")
    sys.exit(1)
if not DATABASE_URL:
    logger.error("المتغير DATABASE_URL غير موجود")
    sys.exit(1)
if not ADMIN_GROUP_ID:
    logger.warning("ADMIN_GROUP_ID غير مضبوط: لن تصل إشعارات للإدارة")
if not (LITELLM_URL and LITELLM_MASTER_KEY):
    logger.warning("LITELLM_URL / LITELLM_MASTER_KEY غير مضبوطة: لن تُنشأ مفاتيح API")
if not SMS_SECRET:
    logger.warning("SMS_WEBHOOK_SECRET غير مضبوط: استقبال الرسائل معطل")

pool = None
user_states = {}   # خطوات العميل
admin_states = {}  # خطوات الإدارة (انتظار إيميل)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# =====================================================================
#  قاعدة البيانات
# =====================================================================
async def init_db():
    global pool
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5)
    async with pool.acquire() as conn:
        await conn.execute(
            """CREATE TABLE IF NOT EXISTS users (
                user_id BIGINT PRIMARY KEY, username TEXT, email TEXT,
                balance FLOAT DEFAULT 0.0, referred_by BIGINT)"""
        )
        await conn.execute(
            """CREATE TABLE IF NOT EXISTS transactions (
                transaction_id TEXT PRIMARY KEY, user_id BIGINT,
                amount_yer FLOAT, amount_usd FLOAT, type TEXT, status TEXT)"""
        )
        await conn.execute(
            """CREATE TABLE IF NOT EXISTS sms_inbox (
                id BIGSERIAL PRIMARY KEY, sender TEXT, body TEXT,
                used BOOLEAN DEFAULT FALSE, created_at TIMESTAMPTZ DEFAULT now())"""
        )
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS plan_prices (plan_name TEXT PRIMARY KEY, price FLOAT)"
        )
        for col, typ in (
            ("payment_info", "TEXT"), ("email", "TEXT"), ("details", "TEXT"),
            ("model", "TEXT"), ("plan", "TEXT"), ("phone", "TEXT"),
            ("sender_name", "TEXT"), ("tx_number", "TEXT"), ("sms_id", "BIGINT"),
            ("delivered_value", "TEXT"),
            ("created_at", "TIMESTAMPTZ DEFAULT now()"),
            ("admin_notified", "BOOLEAN DEFAULT FALSE"),
            ("discount_applied", "BOOLEAN DEFAULT FALSE"),
        ):
            await conn.execute(f"ALTER TABLE transactions ADD COLUMN IF NOT EXISTS {col} {typ}")
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS ref_reward TEXT")
    logger.info("Database ready")


# =====================================================================
#  أدوات مساعدة
# =====================================================================
DIGIT_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
AR_NORM = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "ؤ": "و", "ئ": "ي"})


def ascii_digits(s):
    return (s or "").translate(DIGIT_MAP)


def only_digits(s):
    return re.sub(r"\D", "", ascii_digits(s))


def norm_text(s):
    s = (s or "").translate(AR_NORM).lower()
    s = re.sub(r"[\u064B-\u0652\u0640]", "", s)
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def back_button(target="back_to_start", label="🔙 العودة للقائمة الرئيسية"):
    return [InlineKeyboardButton(label, callback_data=target)]


def amounts_keyboard(back_target):
    rows = []
    for i in range(0, len(AMOUNTS), 2):
        rows.append([InlineKeyboardButton(f"{a}$", callback_data=f"amount_{a}") for a in AMOUNTS[i:i + 2]])
    rows.append(back_button(back_target, "🔙 العودة"))
    return rows


def review_kb(key):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ تأكيد يدوي", callback_data=f"adm_ok|{key}"),
        InlineKeyboardButton("❌ رفض", callback_data=f"adm_no|{key}"),
    ]])


def retry_kb(key):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔁 إعادة المحاولة", callback_data=f"adm_ok|{key}"),
        InlineKeyboardButton("❌ رفض", callback_data=f"adm_no|{key}"),
    ]])


def md_escape(text):
    return re.sub(r"([_*`\[])", r"\\\1", str(text))


def payment_text(usd, yer, title=None, discount=False, list_yer=None):
    head = f"📦 {md_escape(title)}\n" if title else ""
    shown = list_yer if (discount and list_yer) else yer
    amount_line = f"💵 المبلغ: *${usd:g}* (يعادل {shown:,.0f} ريال يمني)\n"
    disc = (
        f"🎁 بعد خصم الدعوة {DISCOUNT_PERCENT:g}%: *{yer:,.0f} ريال يمني*\n"
        if discount and list_yer
        else ""
    )
    return (
        f"💳 *ملخص الطلب*\n{head}{amount_line}{disc}\n"
        f"🏦 *بيانات التحويل* (جيب - تحويل إلى مشترك)\n"
        f"• رقم الحساب: `{JEEB_ACCOUNT}`\n"
        f"• اسم الحساب: `{JEEB_NAME_DISPLAY}`\n\n"
        f"📝 *بعد التحويل أرسل في رسالة واحدة (كل بيان في سطر):*\n"
        f"اسم المودع\n"
        f"رقم المودع\n"
        f"رقم عملية التحويل\n\n"
        f"⚠️ *تنبيه هام:* يرجى إيقاف خاصية إخفاء البيانات الشخصية في تطبيق جيب قبل التحويل، "
        f"حتى يظهر اسمك ورقمك في رسالة التأكيد ونتمكن من التحقق من العملية تلقائياً. "
        f"وإلا فقد يتأخر تأكيد طلبك أو يُلغى."
    )


def discounted(yer):
    return float(round(yer * (1 - DISCOUNT_PERCENT / 100)))


async def reward_available(user_id):
    async with pool.acquire() as conn:
        status = await conn.fetchval("SELECT ref_reward FROM users WHERE user_id=$1", user_id)
    return status == "available"


async def maybe_grant_referral(bot, buyer_id):
    """أول مدعو يشتري عبر رابط شخص ما => يحصل صاحب الرابط على خصم لمرة واحدة فقط"""
    async with pool.acquire() as conn:
        inviter = await conn.fetchval("SELECT referred_by FROM users WHERE user_id=$1", buyer_id)
        if not inviter or inviter == buyer_id:
            return
        granted = await conn.fetchval(
            "UPDATE users SET ref_reward='available' WHERE user_id=$1 AND ref_reward IS NULL "
            "RETURNING user_id",
            inviter,
        )
    if granted:
        await notify_user(
            bot, inviter,
            f"🎉 اشترى أحد المدعوين عبر رابطك! حصلت على خصم {DISCOUNT_PERCENT:g}% "
            f"على طلبك القادم (مرة واحدة فقط).",
            markdown=False,
        )


async def safe_edit(query, text, keyboard=None, parse_mode="Markdown"):
    markup = InlineKeyboardMarkup(keyboard) if keyboard else None
    try:
        await query.message.edit_text(text, reply_markup=markup, parse_mode=parse_mode)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            logger.error(f"edit_text failed: {e}")


async def notify_user(bot, user_id, text, markdown=True, markup=None):
    try:
        await bot.send_message(
            user_id, text, parse_mode="Markdown" if markdown else None, reply_markup=markup
        )
        return True
    except Exception as e:
        logger.error(f"notify_user failed ({user_id}): {e}")
        return False


async def notify_admin(bot, text, markup=None):
    if not ADMIN_GROUP_ID:
        return False
    try:
        await bot.send_message(ADMIN_GROUP_ID, text, reply_markup=markup)
        return True
    except Exception as e:
        logger.error(f"notify_admin failed: {e}")
        return False


def tx_summary(tx):
    return (
        f"🆔 {tx['transaction_id'][:8]} | 👤 {tx['user_id']}\n"
        f"📦 {tx['type']} {tx['plan'] or tx['model'] or ''}\n"
        f"💵 ${tx['amount_usd']:g} = {tx['amount_yer']:,.0f} ريال\n"
        f"📧 {tx['email'] or '-'}\n"
        f"🧾 المودع: {tx['sender_name']} | هاتف: {tx['phone']} | عملية: {tx['tx_number']}"
    )


# =====================================================================
#  LiteLLM
# =====================================================================
async def create_litellm_key(user_id, tx_key, scope, budget_usd):
    if not (LITELLM_URL and LITELLM_MASTER_KEY):
        raise RuntimeError("LITELLM_URL أو LITELLM_MASTER_KEY غير مضبوط")
    payload = {
        "models": scope_models(scope),
        "max_budget": round(budget_usd, 4),
        "key_alias": f"tg-{user_id}-{tx_key[:8]}",
        "metadata": {"telegram_user_id": user_id, "tx": tx_key},
    }
    headers = {"Authorization": f"Bearer {LITELLM_MASTER_KEY}"}
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(f"{LITELLM_URL}/key/generate", json=payload, headers=headers) as r:
            body = await r.json(content_type=None)
            if r.status != 200 or not isinstance(body, dict) or "key" not in body:
                raise RuntimeError(f"HTTP {r.status}: {str(body)[:300]}")
            return body["key"]


async def litellm_key_info(key):
    headers = {"Authorization": f"Bearer {LITELLM_MASTER_KEY}"}
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(f"{LITELLM_URL}/key/info", params={"key": key}, headers=headers) as r:
            body = await r.json(content_type=None)
            if r.status != 200 or not isinstance(body, dict):
                raise RuntimeError(f"HTTP {r.status}")
            return body.get("info") or {}


_models_cache = {"t": 0.0, "models": []}


async def get_litellm_models():
    now = time.time()
    if _models_cache["models"] and now - _models_cache["t"] < 300:
        return _models_cache["models"]
    if not (LITELLM_URL and LITELLM_MASTER_KEY):
        raise RuntimeError("LiteLLM غير مضبوط")
    headers = {"Authorization": f"Bearer {LITELLM_MASTER_KEY}"}
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(f"{LITELLM_URL}/v1/models", headers=headers) as r:
            body = await r.json(content_type=None)
            if r.status != 200 or not isinstance(body, dict):
                raise RuntimeError(f"HTTP {r.status}")
    models = []
    for m in body.get("data", []):
        mid = m.get("id") if isinstance(m, dict) else None
        if not mid or "*" in mid or mid.lower() in HIDDEN_MODELS or mid in models:
            continue
        models.append(mid)
    _models_cache.update(t=now, models=models)
    return models


def model_icon(name):
    n = name.lower()
    if "gpt" in n or n.startswith(("o1", "o3", "o4")):
        return "🟢"
    if "claude" in n:
        return "🟣"
    if "gemini" in n:
        return "🔵"
    return "🤖"


MODELS_PER_PAGE = 8


async def show_models(query, user_id, page=0):
    state = user_states.setdefault(user_id, {})
    state.setdefault("action", "external_api")
    try:
        models = await get_litellm_models()
    except Exception as e:
        logger.error(f"get_litellm_models failed: {e}")
        models = []
    if not models:  # احتياطي: الخيارات الثلاثة القديمة
        await safe_edit(
            query,
            "🤖 *اختر نوع النموذج المفضل لمفتاحك:*",
            [
                [InlineKeyboardButton("🟢 نموذج GPT (شامل وسريع)", callback_data="model_gpt")],
                [InlineKeyboardButton("🟣 نموذج Claude (ذكي للمهام المعقدة)", callback_data="model_claude")],
                [InlineKeyboardButton("🌐 كل النماذج المتاحة", callback_data="model_all")],
                back_button("buy_api_menu", "🔙 العودة"),
            ],
        )
        return
    state["models_list"] = models
    pages = (len(models) + MODELS_PER_PAGE - 1) // MODELS_PER_PAGE
    page = max(0, min(page, pages - 1))
    rows = [[InlineKeyboardButton("🌐 كل النماذج المتاحة", callback_data="model_all")]]
    for i in range(page * MODELS_PER_PAGE, min((page + 1) * MODELS_PER_PAGE, len(models))):
        rows.append([InlineKeyboardButton(f"{model_icon(models[i])} {models[i]}", callback_data=f"mdl_{i}")])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️ السابق", callback_data=f"mpg_{page - 1}"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton("التالي ▶️", callback_data=f"mpg_{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append(back_button("buy_api_menu", "🔙 العودة"))
    await safe_edit(
        query,
        f"🤖 *اختر النموذج الذي تريد مفتاحاً له:*\n(صفحة {page + 1} من {pages})",
        rows,
    )


# =====================================================================
#  التحقق من الرسائل (SMS)
# =====================================================================
def evaluate_flags(body, tx):
    raw = ascii_digits(body)

    ref = ascii_digits(tx["tx_number"] or "").strip().lower()
    ref_ok = len(ref) >= 5 and ref in raw.lower()

    expected = float(tx["amount_yer"])
    nums = []
    m_added = re.search(r"[اأإ]ضيف\s*([\d,]+(?:\.\d+)?)", raw)
    num_strings = [m_added.group(1)] if m_added else re.findall(r"\d[\d,]*(?:\.\d+)?", raw)
    for n in num_strings:
        try:
            nums.append(float(n.replace(",", "")))
        except ValueError:
            pass
    amount_ok = any(abs(n - expected) <= AMOUNT_TOLERANCE for n in nums)

    phone9 = (tx["phone"] or "")[-9:]
    phone_ok = bool(phone9) and phone9 in only_digits(raw)

    tokens = [t for t in norm_text(tx["sender_name"]).split() if len(t) >= 2]
    body_n = norm_text(raw)
    name_ok = bool(tokens) and sum(1 for t in tokens if t in body_n) / len(tokens) >= 0.5

    return {"ref": ref_ok, "amount": amount_ok, "phone": phone_ok, "name": name_ok, "sms_amounts": nums}


def evaluate(body, tx):
    """يرجع: match (تطابق كامل) | review (رقم العملية موجود لكن بيانات أخرى لا تطابق) | none"""
    f = evaluate_flags(body, tx)
    if (f["ref"] and f["amount"] and (f["phone"] or f["name"])) or (f["amount"] and f["phone"] and f["name"]):
        return "match"
    if f["ref"]:
        return "review"
    return "none"


class _Skip(Exception):
    pass


async def confirm_tx(bot, tx_key, sms_id):
    """تأكيد عملية بشكل ذري ثم تنفيذ الطلب"""
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                tx = await conn.fetchrow(
                    "UPDATE transactions SET status='paid', sms_id=$2 "
                    "WHERE transaction_id=$1 AND status='pending' RETURNING *",
                    tx_key, sms_id,
                )
                if not tx:
                    raise _Skip()
                used = await conn.fetchval(
                    "UPDATE sms_inbox SET used=TRUE WHERE id=$1 AND used=FALSE RETURNING id", sms_id
                )
                if not used:
                    raise _Skip()
    except _Skip:
        return False
    await fulfill(bot, tx)
    return True


async def flag_review(bot, tx, sms_body):
    async with pool.acquire() as conn:
        updated = await conn.fetchval(
            "UPDATE transactions SET status='review' "
            "WHERE transaction_id=$1 AND status='pending' RETURNING transaction_id",
            tx["transaction_id"],
        )
    if not updated:
        return
    await notify_admin(
        bot,
        f"⚠️ طلب يحتاج مراجعة يدوية (رقم العملية وُجد لكن بيانات أخرى لا تطابق)\n\n"
        f"{tx_summary(tx)}\n\n📩 نص الرسالة:\n{sms_body[:500]}",
        review_kb(tx["transaction_id"]),
    )
    await notify_user(bot, tx["user_id"], "🔎 طلبك قيد المراجعة من الإدارة وسيتم تأكيده قريباً.", markdown=False)


async def try_match_tx(bot, tx_key):
    """يبحث عن رسالة SMS تطابق طلباً معيناً"""
    async with pool.acquire() as conn:
        tx = await conn.fetchrow(
            "SELECT * FROM transactions WHERE transaction_id=$1 AND status='pending'", tx_key
        )
        if not tx:
            return "none"
        smss = await conn.fetch(
            "SELECT id, body FROM sms_inbox WHERE used=FALSE "
            "AND created_at > now() - interval '3 days' ORDER BY id DESC LIMIT 300"
        )
    review_body = None
    for s in smss:
        res = evaluate(s["body"], tx)
        if res == "match":
            return "matched" if await confirm_tx(bot, tx_key, s["id"]) else "none"
        if res == "review" and review_body is None:
            review_body = s["body"]
    if review_body is not None:
        await flag_review(bot, tx, review_body)
        return "review"
    return "none"


async def match_new_sms(bot, sms_id, body):
    """عند وصول رسالة جديدة: طابقها مع الطلبات المعلقة"""
    async with pool.acquire() as conn:
        txs = await conn.fetch(
            "SELECT * FROM transactions WHERE status='pending' "
            "AND created_at > now() - interval '3 days' ORDER BY created_at"
        )
    if not txs:
        logger.info(f"SMS#{sms_id}: no pending orders to match")
    for tx in txs:
        res = evaluate(body, tx)
        logger.info(f"SMS#{sms_id} vs order {tx['transaction_id'][:8]}: {res} {evaluate_flags(body, tx)}")
        if res == "match":
            if await confirm_tx(bot, tx["transaction_id"], sms_id):
                return
        elif res == "review":
            await flag_review(bot, tx, body)
            return


async def sms_endpoint(request):
    secret = request.headers.get("X-Secret") or request.query.get("key") or ""
    if not SMS_SECRET or not hmac.compare_digest(secret.encode(), SMS_SECRET.encode()):
        return web.Response(status=401, text="unauthorized")

    data = {}
    try:
        raw_text = await request.text()
        ctype = request.content_type
        if ctype == "application/json":
            parsed = json.loads(raw_text)
            data = parsed if isinstance(parsed, dict) else {}
        elif ctype == "application/x-www-form-urlencoded":
            data = {k: v[0] for k, v in parse_qs(raw_text).items()}
        else:
            data = {"message": raw_text}  # نص الرسالة كما هو (text/plain)
    except Exception:
        data = {}
    for k in ("message", "text", "body", "content", "sms"):
        if k in request.query:
            data.setdefault(k, request.query[k])

    body = ""
    for k in ("message", "text", "body", "content", "sms"):
        if data.get(k):
            body = str(data[k]).strip()
            break
    sender = str(data.get("from") or data.get("sender") or data.get("address") or request.query.get("from") or "")
    logger.info(f"SMS received: sender={sender!r} length={len(body)}")
    if not body:
        return web.json_response({"ok": False, "error": "empty"}, status=400)
    if SMS_SENDER_FILTER and SMS_SENDER_FILTER.lower() not in sender.lower():
        return web.json_response({"ok": True, "ignored": True})

    async with pool.acquire() as conn:
        dup = await conn.fetchval(
            "SELECT id FROM sms_inbox WHERE body=$1 AND created_at > now() - interval '60 seconds'", body
        )
        if dup:
            return web.json_response({"ok": True, "duplicate": True})
        sms_id = await conn.fetchval(
            "INSERT INTO sms_inbox (sender, body) VALUES ($1, $2) RETURNING id", sender, body
        )
    try:
        await match_new_sms(request.app["tg"].bot, sms_id, body)
    except Exception as e:
        logger.error(f"match_new_sms error: {e}", exc_info=True)
    return web.json_response({"ok": True})


async def health(request):
    return web.Response(text="ok")


async def start_web(app: Application):
    web_app = web.Application()
    web_app["tg"] = app
    web_app.router.add_post("/sms", sms_endpoint)
    web_app.router.add_get("/", health)
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "8080")))
    await site.start()
    app.bot_data["web_runner"] = runner
    logger.info("SMS webhook listening")


async def watcher(bot):
    """ينبه الإدارة للطلبات التي لم تُطابق خلال 15 دقيقة"""
    while True:
        try:
            await asyncio.sleep(120)
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT * FROM transactions WHERE status='pending' AND admin_notified=FALSE "
                    "AND created_at < now() - interval '15 minutes'"
                )
                for tx in rows:
                    await conn.execute(
                        "UPDATE transactions SET admin_notified=TRUE WHERE transaction_id=$1",
                        tx["transaction_id"],
                    )
            for tx in rows:
                await notify_admin(
                    bot,
                    f"⏳ طلب لم تصل له رسالة تأكيد بعد 15 دقيقة\n\n{tx_summary(tx)}",
                    review_kb(tx["transaction_id"]),
                )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"watcher error: {e}")


# =====================================================================
#  تنفيذ الطلبات بعد تأكيد الدفع
# =====================================================================
async def fulfill(bot, tx):
    key = tx["transaction_id"]
    uid = tx["user_id"]
    kind = tx["type"]

    try:
        await maybe_grant_referral(bot, uid)
    except Exception as e:
        logger.error(f"referral grant error: {e}")

    if kind == "external_api":
        scope = tx["model"] or "all"
        budget = float(tx["amount_usd"]) * PROFIT_MARGIN_RATIO
        try:
            api_key = await create_litellm_key(uid, key, scope, budget)
        except Exception as e:
            logger.error(f"LiteLLM error: {e}")
            async with pool.acquire() as conn:
                await conn.execute("UPDATE transactions SET status='failed' WHERE transaction_id=$1", key)
            await notify_admin(
                bot, f"❌ فشل إنشاء مفتاح LiteLLM\n\n{tx_summary(tx)}\n\nالخطأ: {e}", retry_kb(key)
            )
            await notify_user(
                bot, uid, "✅ تم تأكيد دفعك، ويجري تجهيز مفتاحك وسيصلك خلال وقت قصير.", markdown=False
            )
            return

        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE transactions SET status='delivered', delivered_value=$2 WHERE transaction_id=$1",
                key, api_key,
            )
        text = (
            "✅ *تم تأكيد الدفع وتجهيز مفتاحك!*\n\n"
            f"🔗 *الرابط (Base URL):*\n`{LITELLM_PUBLIC_URL}/v1`\n\n"
            f"🔑 *مفتاح API:*\n`{api_key}`\n\n"
            f"💰 *الرصيد:* ${budget:.2f}\n"
            f"🤖 *النماذج:* {md_escape(scope_label(scope))}\n\n"
            "📱 في Chatbox أو Cherry Studio اختر مزوداً من نوع *OpenAI Compatible* "
            "وضع الرابط والمفتاح أعلاه.\n"
            "⚠️ لا تشارك مفتاحك مع أحد."
        )
        sent = await notify_user(bot, uid, text)
        if sent:
            await notify_admin(bot, f"✅ تم تسليم مفتاح API تلقائياً\n\n{tx_summary(tx)}")
        else:
            await notify_admin(
                bot,
                f"⚠️ تم إنشاء المفتاح لكن تعذر إرساله للعميل (ربما حظر البوت). أرسله يدوياً:\n\n"
                f"{tx_summary(tx)}\n\nالرابط: {LITELLM_PUBLIC_URL}/v1\nالمفتاح: {api_key}",
            )

    elif kind == "monthly_sub":
        await notify_user(
            bot, uid,
            f"✅ تم تأكيد الدفع لاشتراك ({tx['plan']}).\nجاري تجهيز اشتراكك وسيصلك الإيميل قريباً.",
            markdown=False,
        )
        await notify_admin(
            bot,
            f"📦 اشتراك مدفوع بانتظار الإيميل\n\n{tx_summary(tx)}\n\n"
            f"اضغط الزر ثم أرسل إيميل الاشتراك.",
            InlineKeyboardMarkup([[InlineKeyboardButton("📧 تزويد الإيميل", callback_data=f"adm_mail|{key}")]]),
        )

    elif kind == "website_account":
        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO users (user_id, email, balance) VALUES ($1, $2, $3) "
                "ON CONFLICT (user_id) DO UPDATE SET balance = users.balance + $3, email = $2",
                uid, tx["email"], float(tx["amount_usd"]),
            )
            await conn.execute("UPDATE transactions SET status='delivered' WHERE transaction_id=$1", key)
        await notify_user(
            bot, uid,
            f"✅ تم تأكيد الدفع وإضافة ${float(tx['amount_usd']):g} إلى رصيدك.\nسيتم تجهيز حسابك على البريد: {tx['email']}",
            markdown=False,
        )
        await notify_admin(bot, f"🌐 حساب موقع مدفوع، جهّز الحساب للإيميل التالي:\n\n{tx_summary(tx)}")


# =====================================================================
#  أسعار الاشتراكات (تُعدَّل من قروب الإدارة بالأوامر)
# =====================================================================
async def load_sub_catalog():
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT plan_name, price FROM plan_prices")
    db = {r["plan_name"]: r["price"] for r in rows}
    result = {}
    for app_key, cat in SUB_CATALOG.items():
        result[app_key] = {
            "title": cat["title"],
            "plans": [(n, db.get(n.lower()) or p) for n, p in cat["plans"]],
        }
    return result


def flat_plans():
    out = []
    for cat in SUB_CATALOG.values():
        for name, _ in cat["plans"]:
            out.append(name)
    return out


async def prices_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_GROUP_ID or update.effective_chat.id != ADMIN_GROUP_ID:
        return
    catalog = await load_sub_catalog()
    lines = ["💲 أسعار الاشتراكات الشهرية", ""]
    n = 1
    for cat in catalog.values():
        lines.append(cat["title"])
        for name, price in cat["plans"]:
            lines.append(f"{n}. {name} — " + (f"${price:g}" if price else "غير محدد"))
            n += 1
        lines.append("")
    lines.append("لتغيير سعر: /setprice رقم_الاشتراك السعر")
    lines.append("مثال: /setprice 1 20")
    lines.append("لإزالة السعر: /setprice 1 0")
    await update.message.reply_text("\n".join(lines))


async def setprice_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_GROUP_ID or update.effective_chat.id != ADMIN_GROUP_ID:
        return
    usage = "الصيغة: /setprice رقم_الاشتراك السعر\nمثال: /setprice 1 20\nولمعرفة الأرقام اكتب /prices"
    args = [ascii_digits(a) for a in (context.args or [])]
    if len(args) != 2:
        await update.message.reply_text(usage)
        return
    plans = flat_plans()
    try:
        num = int(args[0])
        price = float(args[1])
        if num < 1:
            raise IndexError
        name = plans[num - 1]
    except (ValueError, IndexError):
        await update.message.reply_text("❌ رقم الاشتراك أو السعر غير صحيح.\n" + usage)
        return
    async with pool.acquire() as conn:
        if price <= 0:
            await conn.execute("DELETE FROM plan_prices WHERE plan_name=$1", name.lower())
            await update.message.reply_text(f"🗑️ تمت إزالة سعر {name}")
        else:
            await conn.execute(
                "INSERT INTO plan_prices (plan_name, price) VALUES ($1, $2) "
                "ON CONFLICT (plan_name) DO UPDATE SET price = $2",
                name.lower(), price,
            )
            await update.message.reply_text(f"✅ تم ضبط سعر {name} إلى ${price:g}")


# =====================================================================
#  أوامر التشخيص
# =====================================================================
async def version_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"نسخة البوت: {BOT_VERSION}")


async def diag_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_GROUP_ID or update.effective_chat.id != ADMIN_GROUP_ID:
        return
    lines = [f"🩺 تشخيص البوت (النسخة {BOT_VERSION})", ""]
    lines.append("LITELLM_URL: " + (f"✅ {LITELLM_URL}" if LITELLM_URL else "❌ غير مضبوط"))
    lines.append("LITELLM_MASTER_KEY: " + ("✅ مضبوط" if LITELLM_MASTER_KEY else "❌ غير مضبوط"))
    lines.append("SMS_WEBHOOK_SECRET: " + ("✅ مضبوط" if SMS_SECRET else "❌ غير مضبوط"))
    if LITELLM_URL and LITELLM_MASTER_KEY:
        try:
            _models_cache["t"] = 0.0
            _models_cache["models"] = []
            models = await get_litellm_models()
            lines.append(f"الاتصال بـ LiteLLM: ✅ ({len(models)} نموذج)")
        except Exception as e:
            lines.append(f"الاتصال بـ LiteLLM: ❌ {str(e)[:200]}")
    async with pool.acquire() as conn:
        n_sms = await conn.fetchval("SELECT count(*) FROM sms_inbox")
        last = await conn.fetchrow("SELECT created_at, body, used FROM sms_inbox ORDER BY id DESC LIMIT 1")
        pend = await conn.fetch(
            "SELECT * FROM transactions WHERE status='pending' ORDER BY created_at DESC LIMIT 3"
        )
    lines.append("")
    lines.append(f"📩 عدد الرسائل المستلمة: {n_sms}")
    if last:
        lines.append(f"آخر رسالة: {last['created_at']:%Y-%m-%d %H:%M} (مستخدمة: {'نعم' if last['used'] else 'لا'})")
        lines.append(last["body"][:150])
    else:
        lines.append("لم تصل أي رسالة SMS بعد")
    lines.append("")
    lines.append(f"⏳ طلبات قيد التحقق: {len(pend)}")
    for tx in pend:
        lines.append(
            f"\n🆔 {tx['transaction_id'][:8]} | المطلوب {tx['amount_yer']:,.0f} ريال | "
            f"{tx['sender_name']} | {tx['phone']}"
        )
        if last:
            f = evaluate_flags(last["body"], tx)
            mark = lambda ok: "✅" if ok else "❌"
            lines.append(
                f"مقارنة مع آخر رسالة: المبلغ {mark(f['amount'])} | الهاتف {mark(f['phone'])} | الاسم {mark(f['name'])}"
            )
            lines.append(f"المبالغ في الرسالة: {f['sms_amounts']}")
    await update.message.reply_text("\n".join(lines))


# =====================================================================
#  /start و /id
# =====================================================================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if update.message:
        if update.effective_chat.type != "private":
            return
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


async def chat_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Chat ID: {update.effective_chat.id}")


# =====================================================================
#  أزرار العميل
# =====================================================================
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    user_id = query.from_user.id

    if data.startswith("adm_"):
        await admin_callback(update, context)
        return

    if data.startswith("recheck|"):
        await user_recheck(update, context)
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
        user_states[user_id] = {"action": "external_api"}
        await show_models(query, user_id, 0)

    elif data.startswith("mpg_"):
        try:
            page = int(data[4:])
        except ValueError:
            return
        await show_models(query, user_id, page)

    elif data.startswith("model_") or data.startswith("mdl_"):
        if data.startswith("mdl_"):
            models = (user_states.get(user_id) or {}).get("models_list") or []
            try:
                scope = f"m:{models[int(data[4:])]}"
            except (ValueError, IndexError):
                await safe_edit(query, "انتهت الجلسة، اضغط /start للبدء من جديد.", parse_mode=None)
                return
        else:
            scope = data.split("_", 1)[1]
            if scope not in MODEL_SCOPES:
                return
        user_states[user_id] = {"action": "external_api", "model": scope}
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

    elif data.startswith("amount_"):
        state = user_states.get(user_id)
        if (
            not state
            or state.get("action") not in ("external_api", "website_account")
            or (state.get("action") == "external_api" and "model" not in state)
        ):
            await safe_edit(query, "انتهت الجلسة، اضغط /start للبدء من جديد.", parse_mode=None)
            return
        usd = float(data.split("_")[1])
        list_yer = usd * EXCHANGE_RATE
        has_discount = await reward_available(user_id)
        yer = discounted(list_yer) if has_discount else list_yer
        state["usd_amount"], state["yer_amount"] = usd, yer
        state["list_yer"], state["discount"] = list_yer, has_discount

        if state["action"] == "external_api":
            state["step"] = "waiting_payment_info"
            await safe_edit(
                query,
                payment_text(usd, yer, f"مفتاح API ({scope_label(state['model'])})", has_discount, list_yer),
            )
        else:
            state["step"] = "email"
            disc_line = (
                f"🎁 بعد خصم الدعوة {DISCOUNT_PERCENT:g}%: **{yer:,.0f} ريال يمني**\n" if has_discount else ""
            )
            await safe_edit(
                query,
                f"💳 **ملخص الطلب:**\n"
                f"🔹 المبلغ: **${usd:g}** (يعادل: **{list_yer:,.0f} ريال يمني**)\n{disc_line}\n"
                f"📧 من فضلك أرسل **البريد الإلكتروني** الذي تريد تسجيله في الموقع:",
            )

    elif data == "buy_sub_menu":
        rows = [
            [InlineKeyboardButton(cat["title"], callback_data=f"sub_app_{key}")]
            for key, cat in SUB_CATALOG.items()
        ]
        rows.append(back_button())
        await safe_edit(query, "🗓️ **اختر التطبيق المراد الاشتراك به شهرياً:**", rows)

    elif data.startswith("sub_app_"):
        app_no = data.split("_")[2]
        cat = (await load_sub_catalog()).get(app_no)
        if not cat:
            return
        rows = [
            [InlineKeyboardButton(f"{name} — ${price:g}" if price else name, callback_data=f"subplan_{app_no}_{i}")]
            for i, (name, price) in enumerate(cat["plans"])
        ]
        rows.append(back_button("buy_sub_menu", "🔙 العودة"))
        await safe_edit(query, f"{cat['title']}\n\n🤖 **اختر الخدمة التي تريد الاشتراك فيها:**", rows)

    elif data.startswith("subplan_"):
        _, app_no, idx = data.split("_")
        try:
            name, price = (await load_sub_catalog())[app_no]["plans"][int(idx)]
        except (KeyError, IndexError, ValueError):
            return
        if not price:
            await query.answer("هذا الاشتراك غير متاح حالياً", show_alert=True)
            return
        list_yer = price * EXCHANGE_RATE
        has_discount = await reward_available(user_id)
        yer = discounted(list_yer) if has_discount else list_yer
        user_states[user_id] = {
            "action": "monthly_sub", "app": app_no, "plan": name,
            "usd_amount": price, "yer_amount": yer, "list_yer": list_yer,
            "discount": has_discount, "step": "waiting_payment_info",
        }
        await safe_edit(
            query, payment_text(price, yer, f"اشتراك شهري: {name}", has_discount, list_yer)
        )

    elif data == "check_usage":
        async with pool.acquire() as conn:
            balance = await conn.fetchval("SELECT balance FROM users WHERE user_id = $1", user_id)
            rows = await conn.fetch(
                "SELECT model, delivered_value FROM transactions WHERE user_id=$1 "
                "AND type='external_api' AND status='delivered' AND delivered_value IS NOT NULL "
                "ORDER BY created_at DESC LIMIT 10",
                user_id,
            )
        lines = ["📊 **استهلاكك ورصيدك**"]
        if rows and LITELLM_URL and LITELLM_MASTER_KEY:
            infos = await asyncio.gather(
                *[litellm_key_info(r["delivered_value"]) for r in rows], return_exceptions=True
            )
            for r, info in zip(rows, infos):
                k = r["delivered_value"]
                masked = f"{k[:7]}...{k[-4:]}"
                label = md_escape(scope_label(r["model"]))
                if isinstance(info, Exception):
                    lines.append(f"\n🔑 `{masked}` ({label})\n⚠️ تعذر جلب البيانات حالياً")
                    continue
                spend = float(info.get("spend") or 0)
                max_budget = info.get("max_budget")
                if max_budget is None:
                    lines.append(f"\n🔑 `{masked}` ({label})\n🔥 المستهلك: ${spend:.4f}\n♾️ بدون حد للرصيد")
                else:
                    total = float(max_budget)
                    left = max(total - spend, 0.0)
                    lines.append(
                        f"\n🔑 `{masked}` ({label})\n"
                        f"💰 الرصيد الكلي: ${total:.2f}\n"
                        f"🔥 المستهلك: ${spend:.4f}\n"
                        f"✅ المتبقي: ${left:.4f}"
                    )
        else:
            lines.append("\nلا توجد مفاتيح API مشتراة بعد.")
        if balance:
            lines.append(f"\n💰 رصيد حسابك في الموقع: ${balance:.2f}")
        await safe_edit(query, "\n".join(lines), [back_button()])

    elif data == "ref_link":
        bot_username = (await context.bot.get_me()).username
        ref_link = f"https://t.me/{bot_username}?start=ref_{user_id}"
        async with pool.acquire() as conn:
            reward = await conn.fetchval("SELECT ref_reward FROM users WHERE user_id=$1", user_id)
        status_line = {
            "available": "🎁 لديك خصم متاح على طلبك القادم!",
            "used": "✅ تم استخدام خصم الدعوة.",
        }.get(reward, "⏳ لم تحصل على الخصم بعد.")
        await safe_edit(
            query,
            f"🎁 **رابط الدعوة:**\n`{ref_link}`\n\n"
            f"عندما يدخل أول شخص عبر رابطك ويشتري، تحصل على خصم {DISCOUNT_PERCENT:g}% "
            f"على طلبك القادم (مرة واحدة فقط).\n\n{status_line}",
            [back_button()],
        )

    elif data == "support":
        await safe_edit(query, "📞 الدعم الفني: @SupportAdmin", [back_button()], parse_mode=None)

    elif data == "back_to_start":
        user_states.pop(user_id, None)
        await start(update, context)


async def user_recheck(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    tx_key = query.data.split("|", 1)[1]
    async with pool.acquire() as conn:
        tx = await conn.fetchrow("SELECT user_id, status FROM transactions WHERE transaction_id=$1", tx_key)
    if not tx or tx["user_id"] != query.from_user.id:
        await query.answer("الطلب غير موجود", show_alert=True)
        return
    if tx["status"] in ("paid", "delivered"):
        await query.answer("✅ تم تأكيد طلبك مسبقاً", show_alert=True)
        return
    if tx["status"] == "review":
        await query.answer("🔎 طلبك قيد المراجعة من الإدارة", show_alert=True)
        return
    res = await try_match_tx(context.bot, tx_key)
    if res == "matched":
        await query.answer("✅ تم التحقق من التحويل", show_alert=True)
    elif res == "review":
        await query.answer("🔎 طلبك قيد المراجعة من الإدارة", show_alert=True)
    else:
        await query.answer("⏳ لم تصل رسالة التحويل بعد، حاول بعد دقائق", show_alert=True)


# =====================================================================
#  أزرار الإدارة
# =====================================================================
async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.message.chat.id != ADMIN_GROUP_ID:
        await query.answer("غير مصرح", show_alert=True)
        return

    action, tx_key = query.data.split("|", 1)
    bot = context.bot

    async def mark(extra):
        try:
            await query.message.edit_text((query.message.text or "") + "\n\n" + extra)
        except BadRequest as e:
            logger.error(f"admin edit failed: {e}")

    if action == "adm_ok":
        async with pool.acquire() as conn:
            tx = await conn.fetchrow(
                "UPDATE transactions SET status='paid' WHERE transaction_id=$1 "
                "AND status IN ('pending','review','failed') RETURNING *",
                tx_key,
            )
        if not tx:
            await query.answer("تمت معالجة هذا الطلب سابقاً", show_alert=True)
            return
        await query.answer("جاري التنفيذ")
        await mark(f"✅ تم التأكيد يدوياً بواسطة {query.from_user.full_name}")
        await fulfill(bot, tx)

    elif action == "adm_no":
        async with pool.acquire() as conn:
            tx = await conn.fetchrow(
                "UPDATE transactions SET status='rejected' WHERE transaction_id=$1 "
                "AND status IN ('pending','review','failed') RETURNING *",
                tx_key,
            )
        if not tx:
            await query.answer("تمت معالجة هذا الطلب سابقاً", show_alert=True)
            return
        await query.answer("تم الرفض")
        if tx["discount_applied"]:
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE users SET ref_reward='available' WHERE user_id=$1 AND ref_reward='used'",
                    tx["user_id"],
                )
        await mark(f"❌ تم الرفض بواسطة {query.from_user.full_name}")
        await notify_user(
            bot, tx["user_id"], "❌ تم رفض طلبك. تواصل مع الدعم الفني لمزيد من التفاصيل.", markdown=False
        )

    elif action == "adm_mail":
        async with pool.acquire() as conn:
            ok = await conn.fetchval(
                "SELECT transaction_id FROM transactions WHERE transaction_id=$1 AND status='paid' "
                "AND type='monthly_sub'",
                tx_key,
            )
        if not ok:
            await query.answer("الطلب غير جاهز أو تم تسليمه", show_alert=True)
            return
        admin_states[query.from_user.id] = tx_key
        await query.answer()
        await query.message.reply_text(
            f"✉️ {query.from_user.full_name}: أرسل الآن إيميل الاشتراك للطلب {tx_key[:8]} في رسالة واحدة."
        )

    elif action == "adm_send":
        async with pool.acquire() as conn:
            tx = await conn.fetchrow(
                "UPDATE transactions SET status='delivered' WHERE transaction_id=$1 "
                "AND status='paid' AND delivered_value IS NOT NULL RETURNING *",
                tx_key,
            )
        if not tx:
            await query.answer("لا يوجد إيميل أو تم التسليم مسبقاً", show_alert=True)
            return
        await query.answer("تم الإرسال")
        sent = await notify_user(
            bot, tx["user_id"],
            f"🎉 *تم تجهيز اشتراكك ({tx['plan']})!*\n\n"
            f"📧 *الإيميل:* `{tx['delivered_value']}`\n\n"
            "استخدم هذا الإيميل لتسجيل الدخول/التفعيل. للمساعدة تواصل مع الدعم الفني.",
        )
        await mark("✅ تم إرسال الإيميل للعميل" if sent else "⚠️ تعذر إرسال الرسالة للعميل، أرسله يدوياً")


# =====================================================================
#  الرسائل النصية
# =====================================================================
async def admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    admin_id = update.effective_user.id
    tx_key = admin_states.get(admin_id)
    if not tx_key:
        return
    text = (update.message.text or "").strip()
    if not EMAIL_RE.match(text):
        await update.message.reply_text("❌ الإيميل غير صحيح، أعد إرساله.")
        return
    async with pool.acquire() as conn:
        ok = await conn.fetchval(
            "UPDATE transactions SET delivered_value=$2 WHERE transaction_id=$1 AND status='paid' "
            "RETURNING transaction_id",
            tx_key, text,
        )
    admin_states.pop(admin_id, None)
    if not ok:
        await update.message.reply_text("الطلب غير جاهز أو تم تسليمه.")
        return
    await update.message.reply_text(
        f"📧 الإيميل: {text}\nللطلب: {tx_key[:8]}\n\nهل ترسله للعميل؟",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ موافق", callback_data=f"adm_send|{tx_key}"),
            InlineKeyboardButton("✏️ تغيير", callback_data=f"adm_mail|{tx_key}"),
        ]]),
    )


async def handle_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if ADMIN_GROUP_ID and chat.id == ADMIN_GROUP_ID:
        await admin_text(update, context)
        return
    if chat.type != "private":
        return

    user = update.effective_user
    user_id = user.id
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
            payment_text(
                state["usd_amount"], state["yer_amount"], "حساب في موقع Yemen AI",
                state.get("discount", False), state.get("list_yer"),
            ),
            parse_mode="Markdown",
        )

    elif step == "waiting_payment_info":
        parts = [p.strip() for p in re.split(r"[،,\n]", text) if p.strip()]
        if len(parts) < 3:
            await update.message.reply_text(
                "❌ الصيغة غير صحيحة. أرسل ثلاثة أسطر في رسالة واحدة:\nاسم المودع\nرقم المودع\nرقم عملية التحويل"
            )
            return
        sender_name, phone_raw, tx_number = parts[0], parts[1], parts[-1]
        phone = only_digits(phone_raw)[-9:]
        if len(phone) < 9:
            await update.message.reply_text("❌ رقم الهاتف غير صحيح (يجب أن يكون 9 أرقام على الأقل).")
            return
        if len(tx_number) < 5:
            await update.message.reply_text("❌ رقم عملية التحويل غير صحيح.")
            return

        tx_key = hashlib.md5(ascii_digits(tx_number).lower().encode()).hexdigest()

        discount_used = False
        if state.get("discount"):
            async with pool.acquire() as conn:
                got = await conn.fetchval(
                    "UPDATE users SET ref_reward='used' WHERE user_id=$1 AND ref_reward='available' "
                    "RETURNING user_id",
                    user_id,
                )
            if not got:
                user_states.pop(user_id, None)
                await update.message.reply_text(
                    "⚠️ الخصم لم يعد متاحاً (استُخدم في طلب آخر). ابدأ الطلب من جديد عبر /start."
                )
                return
            discount_used = True

        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO transactions (transaction_id, user_id, amount_yer, amount_usd, type, "
                    "status, payment_info, email, model, plan, phone, sender_name, tx_number, discount_applied) "
                    "VALUES ($1,$2,$3,$4,$5,'pending',$6,$7,$8,$9,$10,$11,$12,$13)",
                    tx_key, user_id, state["yer_amount"], state["usd_amount"], state["action"],
                    text, state.get("email"), state.get("model"), state.get("plan"),
                    phone, sender_name, tx_number, discount_used,
                )
        except asyncpg.UniqueViolationError:
            if discount_used:
                async with pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE users SET ref_reward='available' WHERE user_id=$1 AND ref_reward='used'",
                        user_id,
                    )
            await update.message.reply_text(
                "❌ **خطأ أمني:** رقم العملية هذا تم استخدامه مسبقاً! لا يمكن تكرار العمليات.",
                parse_mode="Markdown",
            )
            return

        user_states.pop(user_id, None)
        await update.message.reply_text(
            "⏳ جاري التحقق من التحويل تلقائياً...\nإذا تأخر التأكيد اضغط الزر بعد دقائق.",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔄 تحقق الآن", callback_data=f"recheck|{tx_key}")]]
            ),
        )
        try:
            await try_match_tx(context.bot, tx_key)
        except Exception as e:
            logger.error(f"try_match_tx error: {e}", exc_info=True)


async def handle_photos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type == "private":
        await update.message.reply_text(
            "لا حاجة لإرسال صورة، يتم التحقق من التحويل تلقائياً بعد إرسال بيانات التحويل نصاً."
        )


# =====================================================================
#  التشغيل
# =====================================================================
async def on_startup(app: Application):
    await init_db()
    await start_web(app)
    app.bot_data["watcher"] = asyncio.create_task(watcher(app.bot))


async def on_shutdown(app: Application):
    task = app.bot_data.get("watcher")
    if task:
        task.cancel()
    runner = app.bot_data.get("web_runner")
    if runner:
        await runner.cleanup()
    if pool:
        await pool.close()


async def on_error(update, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Unhandled error", exc_info=context.error)


def main():
    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .post_init(on_startup)
        .post_shutdown(on_shutdown)
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("id", chat_id))
    app.add_handler(CommandHandler("prices", prices_cmd))
    app.add_handler(CommandHandler("diag", diag_cmd))
    app.add_handler(CommandHandler("version", version_cmd))
    app.add_handler(CommandHandler("setprice", setprice_cmd))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_messages))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photos))
    app.add_error_handler(on_error)

    logger.info(f"Bot is running... version {BOT_VERSION}")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
