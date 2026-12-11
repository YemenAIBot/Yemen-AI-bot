import asyncio
import difflib
import functools
import hmac
import json
import logging
import math
import os
import re
import sys
import time
import uuid
from datetime import timedelta
from urllib.parse import parse_qs, unquote_plus

import aiohttp
import asyncpg
from aiohttp import web
from telegram import (
    BotCommand,
    BotCommandScopeChat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.error import BadRequest, NetworkError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BOT_VERSION = "2026-12-09-v14"

# =====================================================================
#  اللوجات
# =====================================================================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)
# لا تطبع روابط تيليجرام (فيها التوكن) في اللوجات
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logger.info(f"=== loading main.py ({BOT_VERSION}) ===")


# =====================================================================
#  المتغيرات السرية (تبقى في Railway Variables ولا تُعدَّل من تيليجرام)
# =====================================================================
def env_list(name, default):
    return [m.strip() for m in os.getenv(name, default).split(",") if m.strip()]


BOT_TOKEN = os.getenv("BOT_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")
try:
    ADMIN_GROUP_ID = int(os.getenv("ADMIN_GROUP_ID", "0") or "0")
except ValueError:
    ADMIN_GROUP_ID = 0
LITELLM_MASTER_KEY = os.getenv("LITELLM_MASTER_KEY", "")
SMS_SECRET = os.getenv("SMS_WEBHOOK_SECRET", "")
EXTRA_MODELS = env_list("LITELLM_EXTRA_MODELS", "")  # نماذج إضافية (يمكنك أيضاً استخدام /addmodel)
HIDDEN_MODELS = {m.lower() for m in env_list("LITELLM_HIDE_MODELS", "")}  # (يمكنك أيضاً استخدام /hidemodel)

# الأرقام العربية → إنجليزية (تُبنى برمجياً لضمان تساوي الأطوال)
DIGIT_SRC = (
    "".join(chr(0x0660 + i) for i in range(10))
    + "".join(chr(0x06F0 + i) for i in range(10))
    + "\u066c\u066b"  # فاصلة الآلاف والفاصلة العشرية العربيتان
)
DIGIT_DST = "0123456789" * 2 + ",."
DIGIT_MAP = str.maketrans(DIGIT_SRC, DIGIT_DST)
AR_NORM = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "ؤ": "و", "ئ": "ي"})


def ascii_digits(s):
    return (s or "").translate(DIGIT_MAP)


def normalize_url(u):
    u = (u or "").strip().rstrip("/")
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    if u.startswith("http://") and u.endswith(".railway.app"):
        u = "https://" + u[len("http://"):]  # دومينات Railway العامة تعمل بـ https فقط
    return u


# =====================================================================
#  الإعدادات القابلة للتعديل من قروب الإدارة (تُحفظ في قاعدة البيانات)
#  القيمة الافتراضية: من متغير Railway إن وُجد، وإلا القيمة المكتوبة هنا
# =====================================================================
DEFAULT_WELCOME = (
    "أهلاً بك يا {name} في Yemen AI 🤖\n\n"
    "منصتك لخدمات الذكاء الاصطناعي بالدفع بالريال اليمني عبر جيب، بدون الحاجة لبطاقات دولية.\n\n"
    "✨ ماذا نقدّم لك؟\n"
    "🔑 مفتاح API لنماذج GPT وClaude وGemini وغيرها، تستخدمه في تطبيقات مثل Chatbox وCherry Studio.\n"
    "🗓️ اشتراكات شهرية في تطبيقات الذكاء الاصطناعي وبرامج مايكروسوفت.\n"
    "🌐 حساب في موقع Yemen AI مع رصيد جاهز.\n"
    "📊 متابعة رصيدك واستهلاكك في أي وقت.\n"
    "🎁 خصم {discount}% على طلبك القادم عند دعوة صديق يشتري عبر رابطك.\n\n"
    "🚀 مميزاتنا:\n"
    "• تحقق تلقائي من تحويل جيب وتسليم المفتاح تلقائياً بعد التأكيد.\n"
    "• تختار النموذج والمبلغ الذي يناسبك.\n"
    "• رصيد واضح بالكريدت تتابعه بنفسك.\n"
    "• دعم فني جاهز لمساعدتك.\n\n"
    "اختر ما يناسبك من القائمة أدناه 👇"
)

SETTING_SPECS = {
    "exchange_rate": {
        "type": "float", "default": "535", "env": "EXCHANGE_RATE", "min": 1, "max": 10 ** 7,
        "cmd": "setrate", "desc": "سعر الصرف: عدد الريالات اليمنية مقابل 1$", "hint": "/setrate 540",
    },
    "credits_per_usd": {
        "type": "float", "default": "31250000", "min": 1, "max": 10 ** 12,
        "cmd": "setcredits", "desc": "عدد الكريدت (credits) مقابل كل 1$ مدفوع. الثابت: 31250000",
        "hint": "/setcredits 31250000",
    },
    "profit_ratio": {
        "type": "float", "default": "0.7", "env": "PROFIT_MARGIN_RATIO", "min": 0.01, "max": 1,
        "cmd": "setmargin",
        "desc": "نسبة الرصيد الفعلي في مفتاح LiteLLM من المبلغ المدفوع (0.7 = 70%). لا تظهر للعميل",
        "hint": "/setmargin 0.7",
    },
    "amounts": {
        "type": "list_int", "default": "5,10,15,20,30,50,100",
        "cmd": "setamounts", "desc": "مبالغ الشحن المتاحة بالدولار (مفصولة بفواصل)",
        "hint": "/setamounts 5,10,20,50",
    },
    "discount_percent": {
        "type": "float", "default": "10", "env": "REFERRAL_DISCOUNT_PERCENT", "min": 1, "max": 90,
        "cmd": "setdiscount", "desc": "نسبة خصم الدعوة %", "hint": "/setdiscount 10",
    },
    "jeeb_account": {
        "type": "str", "default": "0773617", "env": "JEEB_ACCOUNT", "maxlen": 60,
        "cmd": "setjeeb", "desc": "رقم حساب جيب الذي يحوّل إليه العملاء", "hint": "/setjeeb 0773617",
    },
    "jeeb_name": {
        "type": "str", "default": "ل** ا****** ل** ع*******", "env": "JEEB_NAME_DISPLAY", "maxlen": 100,
        "cmd": "setjeebname", "desc": "اسم حساب جيب كما يظهر للعميل",
    },
    "support_username": {
        "type": "str", "default": "@SupportAdmin", "env": "SUPPORT_USERNAME", "maxlen": 80,
        "cmd": "setsupport", "desc": "يوزر الدعم الفني", "hint": "/setsupport @MySupport",
    },
    "pending_alert_minutes": {
        "type": "int", "default": "15", "env": "PENDING_ALERT_MINUTES", "min": 1, "max": 1440,
        "cmd": "setalert", "desc": "بعد كم دقيقة ينبّه البوت الإدارة على طلب لم يصله تأكيد",
        "hint": "/setalert 15",
    },
    "amount_tolerance": {
        "type": "float", "default": "1", "env": "AMOUNT_TOLERANCE_YER", "min": 0, "max": 1000,
        "cmd": "settolerance", "desc": "فرق المبلغ المسموح بالريال عند مطابقة رسالة التحويل",
        "hint": "/settolerance 1",
    },
    "sms_sender_filter": {
        "type": "str", "default": "", "env": "SMS_SENDER_FILTER", "allow_empty": True, "maxlen": 60,
        "cmd": "setsender", "desc": "تجاهل أي رسالة لا يحتوي اسم/رقم مرسلها على هذا النص (فارغ = بدون فلتر)",
        "hint": "/setsender -   (للتفريغ)",
    },
    "local_utc_offset": {
        "type": "int", "default": "3", "env": "LOCAL_UTC_OFFSET", "min": -12, "max": 14,
        "cmd": "setoffset", "desc": "فرق التوقيت عن UTC لعرض الأوقات (اليمن = 3)", "hint": "/setoffset 3",
    },
    "litellm_url": {
        "type": "url", "default": "", "env": "LITELLM_URL", "allow_empty": True,
        "cmd": "seturl", "desc": "رابط LiteLLM الذي يتصل به البوت", "hint": "/seturl https://xxx.railway.app",
    },
    "litellm_public_url": {
        "type": "url", "default": "", "env": "LITELLM_PUBLIC_URL", "allow_empty": True,
        "cmd": "setpublicurl", "desc": "الرابط الذي يظهر للعميل كـ Base URL (فارغ = نفس رابط LiteLLM)",
        "hint": "/setpublicurl https://api.example.com",
    },
    "models_gpt": {
        "type": "list_str", "default": "gpt-4o,gpt-4o-mini", "env": "LITELLM_MODELS_GPT",
        "desc": "نماذج خيار GPT الاحتياطي (تُستخدم إذا تعذر جلب قائمة النماذج)",
    },
    "models_claude": {
        "type": "list_str", "default": "claude-sonnet-4-5,claude-haiku-4-5", "env": "LITELLM_MODELS_CLAUDE",
        "desc": "نماذج خيار Claude الاحتياطي",
    },
    "models_all": {
        "type": "list_str", "default": "", "env": "LITELLM_MODELS_ALL", "allow_empty": True,
        "desc": "نماذج خيار (كل النماذج): فارغ = كل النماذج في LiteLLM",
    },
    "maintenance": {
        "type": "bool", "default": "0",
        "cmd": "maintenance", "desc": "وضع الصيانة: يمنع بدء طلبات شراء جديدة (الطلبات الجارية تكتمل)",
        "hint": "/maintenance on  أو  /maintenance off",
    },
    "maintenance_text": {
        "type": "text", "default": "🛠️ البوت تحت الصيانة حالياً، حاول لاحقاً.", "maxlen": 190,
        "cmd": "setmaintext", "desc": "رسالة الصيانة (حتى 190 حرفاً)",
    },
    "welcome_text": {
        "type": "text", "default": DEFAULT_WELCOME, "maxlen": 3000,
        "cmd": "setwelcome", "desc": "رسالة الترحيب. اكتب {name} مكان اسم العميل و{discount} مكان نسبة الخصم",
        "hint": "/setwelcome مرحباً {name} ...",
    },
}

_settings_raw = {}  # القيم المعدّلة فقط (key -> نص)


def _num(v):
    v = float(v)
    return str(int(v)) if v.is_integer() else repr(v)


def _to_bool(raw):
    v = ascii_digits(str(raw)).strip().lower()
    if v in ("1", "on", "true", "yes", "y", "نعم", "تشغيل", "تفعيل", "مفعل", "فعل", "شغل"):
        return True
    if v in ("0", "off", "false", "no", "n", "لا", "ايقاف", "إيقاف", "تعطيل", "معطل", "اطفاء", "طفي"):
        return False
    raise ValueError("اكتب on للتفعيل أو off للإيقاف")


def normalize_value(spec, raw):
    """يتحقق من القيمة ويرجع نصاً موحداً للحفظ، أو يرفع ValueError برسالة عربية"""
    t = spec["type"]
    raw = str(raw).strip()
    if spec.get("allow_empty") and raw in ("-", "none", "None", "فارغ", "حذف"):
        raw = ""
    if raw == "":
        if spec.get("allow_empty"):
            return ""
        raise ValueError("القيمة لا يمكن أن تكون فارغة")

    if t in ("float", "int"):
        s = ascii_digits(raw).replace(",", "").replace(" ", "")
        try:
            v = float(s)
        except ValueError:
            raise ValueError("القيمة يجب أن تكون رقماً") from None
        if not math.isfinite(v):
            raise ValueError("القيمة يجب أن تكون رقماً")
        if t == "int" and not v.is_integer():
            raise ValueError("القيمة يجب أن تكون رقماً صحيحاً")
        if "min" in spec and v < spec["min"]:
            raise ValueError(f"أقل قيمة مسموحة {_num(spec['min'])}")
        if "max" in spec and v > spec["max"]:
            raise ValueError(f"أكبر قيمة مسموحة {_num(spec['max'])}")
        return str(int(v)) if t == "int" else _num(v)

    if t == "list_int":
        parts = [p for p in re.split(r"[,\s،;]+", ascii_digits(raw)) if p]
        nums = []
        for p in parts:
            if not p.isdigit():
                raise ValueError("اكتب أرقاماً صحيحة مفصولة بفواصل، مثال: 5,10,20")
            n = int(p)
            if n <= 0 or n > 100000:
                raise ValueError("كل رقم يجب أن يكون بين 1 و 100000")
            if n not in nums:
                nums.append(n)
        if not nums:
            raise ValueError("اكتب رقماً واحداً على الأقل")
        if len(nums) > 30:
            raise ValueError("الحد الأقصى 30 مبلغاً")
        return ",".join(str(n) for n in nums)

    if t == "list_str":
        items = []
        for p in re.split(r"[,\n،]+", raw):
            p = p.strip()
            if p and p not in items:
                items.append(p)
        if not items:
            if spec.get("allow_empty"):
                return ""
            raise ValueError("اكتب عنصراً واحداً على الأقل")
        return ",".join(items)

    if t == "url":
        u = normalize_url(raw)
        if not re.match(r"^https?://[^\s/]+\.[^\s/]+", u) or re.search(r"\s", u):
            raise ValueError("الرابط غير صحيح")
        return u

    if t == "bool":
        return "1" if _to_bool(raw) else "0"

    if t == "str":
        v = " ".join(raw.split())
        if len(v) > spec.get("maxlen", 200):
            raise ValueError(f"النص طويل (الحد {spec.get('maxlen', 200)} حرفاً)")
        return v

    if t == "text":
        if len(raw) > spec.get("maxlen", 3000):
            raise ValueError(f"النص طويل (الحد {spec.get('maxlen', 3000)} حرفاً)")
        return raw

    raise ValueError("نوع إعداد غير معروف")


def _init_setting_defaults():
    """القيمة الافتراضية = متغير Railway (إن كان صالحاً) وإلا القيمة المكتوبة في SETTING_SPECS"""
    for spec in SETTING_SPECS.values():
        env_name = spec.get("env")
        if not env_name:
            continue
        val = os.getenv(env_name)
        if val is None:
            continue
        if not val.strip() and not spec.get("allow_empty"):
            continue
        try:
            spec["default"] = normalize_value(spec, val)
        except ValueError as e:
            logger.warning(f"قيمة المتغير {env_name} غير صالحة ({e}) - سيُستخدم الافتراضي")


_init_setting_defaults()


def _convert(spec, raw):
    t = spec["type"]
    if t == "float":
        return float(raw)
    if t == "int":
        return int(raw)
    if t == "bool":
        return raw == "1"
    if t == "list_int":
        return [int(x) for x in raw.split(",") if x]
    if t == "list_str":
        return [x for x in raw.split(",") if x]
    return raw


def cfg(key):
    """قيمة الإعداد الحالية (المعدّلة من الإدارة أو الافتراضية)"""
    spec = SETTING_SPECS[key]
    raw = _settings_raw.get(key)
    if raw is not None:
        try:
            return _convert(spec, raw)
        except (ValueError, TypeError):
            logger.error(f"stored setting {key} is invalid, using default")
    return _convert(spec, spec["default"])


def litellm_url():
    return cfg("litellm_url")


def litellm_public_url():
    return cfg("litellm_public_url") or cfg("litellm_url")


def litellm_ready():
    return bool(cfg("litellm_url") and LITELLM_MASTER_KEY)


def amounts_list():
    return cfg("amounts")


def profit_ratio():
    r = cfg("profit_ratio")
    return r if r > 0 else 1.0


def credits_per_usd():
    return cfg("credits_per_usd")


def paid_credits(usd_paid):
    """كريدت المبلغ المدفوع (1$ = credits_per_usd)"""
    return float(usd_paid) * credits_per_usd()


def real_to_credits(real_usd):
    """الرصيد الفعلي في LiteLLM ← كريدت للعميل (نقسم على نسبة الربح فلا يظهر الفرق للعميل)"""
    return float(real_usd) / profit_ratio() * credits_per_usd()


def fmt_credits(real_usd):
    return f"{real_to_credits(real_usd):,.0f}"


# نماذج LiteLLM
SCOPE_LABELS = {"gpt": "GPT", "claude": "Claude", "all": "كل النماذج المتاحة"}


def scope_models(scope):
    """m:<اسم النموذج> = نموذج محدد، t:<نوع> = كل نماذج قسم، وإلا مجموعة (gpt / claude / all)"""
    if scope and scope.startswith("m:"):
        return [scope[2:]]
    if scope and scope.startswith("tf:"):
        tkey, _, bkey = scope[3:].partition(":")
        return models_of_type_brand(tkey, bkey)
    if scope and scope.startswith("t:"):
        return models_of_type(scope[2:])
    if scope in ("gpt", "claude", "all"):
        return cfg(f"models_{scope}")
    return []


def scope_label(scope):
    if scope and scope.startswith("m:"):
        return scope[2:]
    if scope and scope.startswith("tf:"):
        tkey, _, bkey = scope[3:].partition(":")
        return f"كل نماذج {BRAND_LABELS.get(bkey, bkey)} في {MODEL_TYPES.get(tkey, (tkey,))[0]}"
    if scope and scope.startswith("t:") and scope[2:] in MODEL_TYPES:
        return f"كل نماذج {MODEL_TYPES[scope[2:]][0]}"
    return SCOPE_LABELS.get(scope, scope or "")


# الأقسام الافتراضية (تُضاف مرة واحدة عند إنشاء الجدول، وبعدها تُدار بـ /addcat /editcat /delcat)
DEFAULT_CATEGORIES = [
    ("1", "📱 تطبيق الذكاء الاصطناعي"),
    ("2", "💻 برامج مايكروسوفت"),
]
# تُضاف مرة واحدة فقط عند أول تشغيل (بدون أسعار). بعدها كل شيء يُدار بالأوامر
DEFAULT_PLANS = [
    ("1", "ChatGPT Plus"),
    ("1", "Claude Pro"),
    ("1", "Gemini Advanced"),
    ("1", "Perplexity Pro"),
    ("1", "Grok"),
    ("2", "Microsoft Office"),
    ("2", "Copilot"),
    ("2", "Microsoft Office + Copilot"),
]

if not BOT_TOKEN:
    logger.error("المتغير BOT_TOKEN غير موجود")
    sys.exit(1)
if not DATABASE_URL:
    logger.error("المتغير DATABASE_URL غير موجود")
    sys.exit(1)
if not ADMIN_GROUP_ID:
    logger.warning("ADMIN_GROUP_ID غير مضبوط: لن تصل إشعارات للإدارة")
if not LITELLM_MASTER_KEY:
    logger.warning("LITELLM_MASTER_KEY غير مضبوط: لن تُنشأ مفاتيح API")
if not SMS_SECRET:
    logger.warning("SMS_WEBHOOK_SECRET غير مضبوط: استقبال الرسائل معطل")

pool = None
user_states = {}   # خطوات العميل
admin_states = {}  # خطوات الإدارة (انتظار إيميل)
_reconcile_lock = None

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

STATUS_LABELS = {
    "pending": "⏳ معلق",
    "review": "🔎 مراجعة",
    "paid": "💳 مدفوع",
    "delivered": "✅ مُسلَّم",
    "failed": "❌ فشل التسليم",
    "rejected": "🚫 مرفوض",
}
TYPE_LABELS = {
    "external_api": "مفتاح API",
    "monthly_sub": "اشتراك شهري",
    "website_account": "حساب موقع",
}
REVIEW_REASONS = {
    "mismatch": "رقم العملية وُجد في الرسالة لكن البيانات (المبلغ/الاسم/الهاتف) لا تطابق",
    "partial": "المبلغ يطابق لكن الاسم أو الرقم مخفي أو غير مطابق",
    "repeat": "طلب مكرر: نفس المبلغ والاسم والرقم مرتين متتاليتين، يحتاج موافقة الإدارة",
}
# أزرار الشراء: تُغلق في وضع الصيانة
BUY_PREFIXES = ("buy_", "api_", "sub_app_", "subplan_", "amount_", "model_", "mdl_", "mpg_", "mflt_", "msearch")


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
        plans_existed = await conn.fetchval("SELECT to_regclass('sub_plans') IS NOT NULL")
        cats_existed = await conn.fetchval("SELECT to_regclass('sub_categories') IS NOT NULL")
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS sub_plans "
            "(id SERIAL PRIMARY KEY, category TEXT, name TEXT, price FLOAT)"
        )
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS sub_categories (id TEXT PRIMARY KEY, title TEXT NOT NULL)"
        )
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS model_settings "
            "(name TEXT NOT NULL, kind TEXT NOT NULL, PRIMARY KEY (name, kind))"
        )
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS bot_settings ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL, "
            "updated_at TIMESTAMPTZ DEFAULT now(), updated_by TEXT)"
        )
        if not cats_existed:
            for cid, title in DEFAULT_CATEGORIES:
                await conn.execute(
                    "INSERT INTO sub_categories (id, title) VALUES ($1, $2) ON CONFLICT DO NOTHING", cid, title
                )
        if not plans_existed:
            old_prices = {}
            try:
                for r in await conn.fetch("SELECT plan_name, price FROM plan_prices"):
                    old_prices[r["plan_name"]] = r["price"]
            except asyncpg.UndefinedTableError:
                pass
            for cat, name in DEFAULT_PLANS:
                await conn.execute(
                    "INSERT INTO sub_plans (category, name, price) VALUES ($1, $2, $3)",
                    cat, name, old_prices.get(name.lower()),
                )
        for col, typ in (
            ("payment_info", "TEXT"), ("email", "TEXT"), ("details", "TEXT"),
            ("model", "TEXT"), ("plan", "TEXT"), ("phone", "TEXT"),
            ("sender_name", "TEXT"), ("tx_number", "TEXT"), ("sms_id", "BIGINT"),
            ("delivered_value", "TEXT"), ("pending_value", "TEXT"),
            ("created_at", "TIMESTAMPTZ DEFAULT now()"),
            ("admin_notified", "BOOLEAN DEFAULT FALSE"),
            ("discount_applied", "BOOLEAN DEFAULT FALSE"),
            ("key_status", "TEXT DEFAULT 'active'"),
            ("review_reason", "TEXT"),
            ("tx_norm", "TEXT"),
        ):
            await conn.execute(f"ALTER TABLE transactions ADD COLUMN IF NOT EXISTS {col} {typ}")
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS ref_reward TEXT")
        # رقم العملية المطبّع: يمنع استخدام نفس الرقم مرتين (الطلبات المرفوضة لا تحجز الرقم)
        await conn.execute(
            "UPDATE transactions SET tx_norm = lower(regexp_replace(translate(tx_number, $1, $2), '\\s', '', 'g')) "
            "WHERE tx_norm IS NULL AND tx_number IS NOT NULL",
            DIGIT_SRC, DIGIT_DST,
        )
        try:
            await conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_tx_norm_active ON transactions (tx_norm) "
                "WHERE tx_norm IS NOT NULL AND status <> 'rejected'"
            )
        except asyncpg.PostgresError as e:
            logger.warning(f"unique index on tx_norm not created (old duplicates?): {e}")
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_tx_status_created ON transactions (status, created_at)"
        )
    await load_settings()
    logger.info("Database ready")


async def load_settings():
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT key, value FROM bot_settings")
    fresh = {r["key"]: r["value"] for r in rows if r["key"] in SETTING_SPECS}
    _settings_raw.clear()
    _settings_raw.update(fresh)


def _after_setting_change(key):
    if key.startswith("models_") or key.startswith("litellm"):
        _models_cache["t"] = 0.0


async def save_setting(key, value, who):
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO bot_settings (key, value, updated_by) VALUES ($1, $2, $3) "
            "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now(), updated_by=EXCLUDED.updated_by",
            key, value, who,
        )
    _settings_raw[key] = value
    _after_setting_change(key)


async def reset_setting(key):
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM bot_settings WHERE key=$1", key)
    _settings_raw.pop(key, None)
    _after_setting_change(key)


# =====================================================================
#  أدوات مساعدة
# =====================================================================
def only_digits(s):
    return re.sub(r"\D", "", ascii_digits(s))


def tx_norm_of(s):
    return re.sub(r"\s+", "", ascii_digits(s or "")).lower()


def norm_text(s):
    s = (s or "").translate(AR_NORM).lower()
    s = re.sub(r"[\u064B-\u0652\u0640]", "", s)
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def fmt_dt(dt):
    if not dt:
        return "-"
    return (dt + timedelta(hours=cfg("local_utc_offset"))).strftime("%Y-%m-%d %H:%M")


def back_button(target="back_to_start", label="🔙 العودة للقائمة الرئيسية"):
    return [InlineKeyboardButton(label, callback_data=target)]


def amounts_keyboard(back_target):
    amounts = amounts_list()
    rows = []
    for i in range(0, len(amounts), 2):
        rows.append([InlineKeyboardButton(f"{a}$", callback_data=f"amount_{a}") for a in amounts[i:i + 2]])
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


# تطبيقات تدعم مفاتيح OpenAI Compatible (تظهر للعميل بعد التسليم)
# Chatbox له تطبيق جوال رسمي: زران يفتحان Google Play وApp Store مباشرة
CHATBOX_PLAY = "https://play.google.com/store/apps/details?id=xyz.chatboxapp.chatbox"
CHATBOX_IOS = "https://apps.apple.com/app/chatbox-ai/id6471368056"
# (الاسم، الرابط) والرابط None = يُعرض بزري المتجرين
API_APPS = [
    ("Chatbox", None),
    ("Cherry Studio (كمبيوتر)", "https://www.cherry-ai.com/download"),
    ("LobeChat", "https://lobehub.com"),
    ("Cline (للبرمجة في VS Code)", "https://cline.bot"),
]

API_APPS_NOTE = (
    "\n\n📲 *تطبيقات تدعم هذا المفتاح:*\n"
    "• Chatbox (أندرويد وآيفون): اضغط زر Google Play أو App Store\n"
    + "\n".join(f"• {name} (صفحة التحميل)" if url and "(" not in name else f"• {name}"
                for name, url in API_APPS if url)
)

HOWTO_TEXT = (
    "📖 شرح طريقة استخدام المفتاح خطوة بخطوة\n\n"
    "1️⃣ حمّل أحد التطبيقات من أزرار رسالة التسليم (Chatbox أو Cherry Studio) وثبّته.\n\n"
    "2️⃣ من رسالة التسليم انسخ القيمتين (اضغط على النص ينسخ):\n"
    "• الرابط (Base URL) وينتهي بـ /v1\n"
    "• مفتاح API\n\n"
    "🅰️ في Chatbox:\n"
    "• افتح الإعدادات ثم مزوّد النماذج (Model Provider)\n"
    "• أضف مزوداً مخصصاً (Add Custom Provider)\n"
    "• اختر نوع الواجهة: OpenAI API Compatible\n"
    "• الصق الرابط في خانة API Host، والمفتاح في خانة API Key\n"
    "• أضف اسم النموذج الذي اشتريت المفتاح له (مثل gpt-4o أو claude-sonnet-4-5) واحفظ\n\n"
    "🅱️ في Cherry Studio:\n"
    "• افتح الإعدادات ثم خدمات النماذج (Model Services)\n"
    "• اضغط إضافة (Add) واختر نوع المزوّد OpenAI\n"
    "• الصق المفتاح في API Key والرابط في API Address\n"
    "• اضغط إدارة/إضافة نماذج وأضف اسم النموذج وفعّله\n\n"
    "3️⃣ ابدأ محادثة جديدة، اختر النموذج الذي أضفته، واكتب «مرحبا» للتجربة ✅\n\n"
    "🔎 إذا ظهر خطأ:\n"
    "• تأكد أن الرابط ينتهي بـ /v1 وبدون مسافات في البداية أو النهاية\n"
    "• تأكد أن المفتاح منسوخ كاملاً\n"
    "• تأكد أن اسم النموذج مطابق تماماً لما اخترته عند الشراء\n"
    "• راجع رصيدك من /start ثم «سجل الاستهلاك والرصيد الحالي»\n"
    "• وإن استمرت المشكلة تواصل مع الدعم الفني من القائمة الرئيسية"
)


def api_delivery_kb():
    rows = [[
        InlineKeyboardButton("🤖 Chatbox - Google Play", url=CHATBOX_PLAY),
        InlineKeyboardButton("🍎 Chatbox - App Store", url=CHATBOX_IOS),
    ]]
    row = []
    for name, url in API_APPS:
        if not url:
            continue
        row.append(InlineKeyboardButton(f"📥 {name.split(' (')[0]}", url=url))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton("📖 شرح طريقة الاستخدام", callback_data="howto")])  # آخر زر
    return InlineKeyboardMarkup(rows)


def md_escape(text):
    return re.sub(r"([_*`\[])", r"\\\1", str(text))


def command_rest(message):
    """نص الأمر بعد اسمه (يحافظ على الأسطر الداخلية)"""
    parts = (message.text or "").split(None, 1)
    return parts[1].strip() if len(parts) > 1 else ""


def payment_text(usd, yer, title=None, discount=False, list_yer=None, credits=False):
    pct = cfg("discount_percent")
    account = cfg("jeeb_account")
    account_name = cfg("jeeb_name")
    head = f"📦 {md_escape(title)}\n" if title else ""
    shown = list_yer if (discount and list_yer) else yer
    amount_line = f"💵 المبلغ: *${usd:g}* (يعادل {shown:,.0f} ريال يمني)\n"
    disc = (
        f"🎁 بعد خصم الدعوة {pct:g}%: *{yer:,.0f} ريال يمني*\n"
        if discount and list_yer
        else ""
    )
    credit_line = f"🪙 رصيدك: *{paid_credits(usd):,.0f} كريدت*\n" if credits else ""
    return (
        f"💳 *ملخص الطلب*\n{head}{amount_line}{disc}{credit_line}\n"
        f"🏦 *بيانات التحويل* (جيب - تحويل إلى مشترك)\n"
        f"• رقم الحساب: `{account}`\n"
        f"• اسم الحساب: `{account_name}`\n\n"
        f"💰 *المبلغ المطلوب تحويله: {yer:,.0f} ريال يمني*\n"
        f"⚠️ *مهم للتأكيد التلقائي:* حوّل نفس المبلغ المكتوب أعلاه بالريال اليمني تماماً "
        f"({yer:,.0f} ريال)، بدون زيادة أو نقصان. أي فرق في المبلغ يمنع التحقق التلقائي "
        f"وسيتأخر طلبك للمراجعة اليدوية.\n\n"
        f"📝 *بعد التحويل أرسل في رسالة واحدة (كل بيان في سطر):*\n"
        f"اسم المودع\n"
        f"رقم المودع\n"
        f"رقم عملية التحويل\n\n"
        f"⚠️ *تنبيه هام:* يرجى إيقاف خاصية إخفاء البيانات الشخصية في تطبيق جيب قبل التحويل، "
        f"حتى يظهر اسمك ورقمك في رسالة التأكيد ونتمكن من التحقق من العملية تلقائياً. "
        f"وإلا فقد يتأخر تأكيد طلبك أو يُلغى."
    )


def discounted(yer):
    return float(round(yer * (1 - cfg("discount_percent") / 100)))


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
            f"🎉 اشترى أحد المدعوين عبر رابطك! حصلت على خصم {cfg('discount_percent'):g}% "
            f"على طلبك القادم (مرة واحدة فقط).",
            markdown=False,
        )


async def safe_answer(query, text=None, show_alert=False):
    """يرد على الضغطة دون أن يوقف الدالة إذا تأخر تيليجرام أو انتهت صلاحية الضغطة"""
    try:
        await query.answer(text, show_alert=show_alert)
        return True
    except BadRequest as e:  # ضغطة قديمة/منتهية
        logger.info(f"query.answer skipped: {e}")
    except NetworkError as e:  # يشمل TimedOut
        logger.warning(f"query.answer network error: {e}")
    return False


async def safe_edit(query, text, keyboard=None, parse_mode="Markdown"):
    markup = InlineKeyboardMarkup(keyboard) if keyboard else None
    for attempt in range(3):
        try:
            await query.message.edit_text(text, reply_markup=markup, parse_mode=parse_mode)
            return
        except BadRequest as e:
            msg = str(e).lower()
            if "not modified" in msg:
                return
            if parse_mode and "parse entities" in msg:
                # خطأ في تنسيق Markdown: أعد المحاولة كنص عادي بدل أن يبقى العميل أمام رسالة قديمة
                try:
                    await query.message.edit_text(text, reply_markup=markup)
                except BadRequest as e2:
                    if "not modified" not in str(e2).lower():
                        logger.error(f"edit_text plain failed: {e2}")
                except NetworkError as e2:
                    logger.warning(f"edit_text plain network error: {e2}")
                return
            logger.error(f"edit_text failed: {e}")
            return
        except NetworkError as e:  # TimedOut وغيره: أعد المحاولة
            logger.warning(f"edit_text network error (try {attempt + 1}/3): {e}")
            await asyncio.sleep(1 + attempt)


async def notify_user(bot, user_id, text, markdown=True, markup=None):
    for attempt in range(3):
        try:
            await bot.send_message(
                user_id, text, parse_mode="Markdown" if markdown else None, reply_markup=markup
            )
            return True
        except BadRequest as e:
            if markdown and "parse entities" in str(e).lower():
                try:
                    await bot.send_message(user_id, text, reply_markup=markup)
                    return True
                except Exception as e2:
                    logger.error(f"notify_user plain failed ({user_id}): {e2}")
                    return False
            logger.error(f"notify_user failed ({user_id}): {e}")
            return False
        except NetworkError as e:  # TimedOut وغيره: أعد المحاولة
            logger.warning(f"notify_user network error ({user_id}) try {attempt + 1}/3: {e}")
            await asyncio.sleep(1 + attempt)
        except Exception as e:
            logger.error(f"notify_user failed ({user_id}): {e}")
            return False
    return False


async def notify_admin(bot, text, markup=None):
    if not ADMIN_GROUP_ID:
        return False
    for attempt in range(3):
        try:
            await bot.send_message(ADMIN_GROUP_ID, text[:4000], reply_markup=markup)
            return True
        except NetworkError as e:
            logger.warning(f"notify_admin network error try {attempt + 1}/3: {e}")
            await asyncio.sleep(1 + attempt)
        except Exception as e:
            logger.error(f"notify_admin failed: {e}")
            return False
    return False


async def reply_long(message, text, reply_markup=None, **kw):
    """يقسّم النص الطويل على عدة رسائل (حد تيليجرام 4096 حرفاً). الأزرار تُرفق بآخر رسالة"""
    chunks, chunk = [], ""
    for line in text.split("\n"):
        line = line[:3500]
        if len(chunk) + len(line) + 1 > 3800:
            chunks.append(chunk)
            chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        chunks.append(chunk)
    chunks = [c for c in chunks if c.strip()]
    for i, c in enumerate(chunks):
        await message.reply_text(c, reply_markup=reply_markup if i == len(chunks) - 1 else None, **kw)


def tx_summary(tx):
    item = tx["plan"] or (scope_label(tx["model"]) if tx["model"] else "")
    return (
        f"🆔 {tx['transaction_id'][:8]} | 👤 {tx['user_id']}\n"
        f"📦 {TYPE_LABELS.get(tx['type'], tx['type'])} {item}\n"
        f"💵 ${float(tx['amount_usd'] or 0):g} = {float(tx['amount_yer'] or 0):,.0f} ريال\n"
        f"📧 {tx['email'] or '-'}\n"
        f"🧾 المودع: {tx['sender_name']} | هاتف: {tx['phone']} | عملية: {tx['tx_number']}"
    )


# =====================================================================
#  LiteLLM
# =====================================================================
def _litellm_headers():
    return {"Authorization": f"Bearer {LITELLM_MASTER_KEY}"}


async def create_litellm_key(user_id, tx_key, scope, budget_usd):
    if not litellm_ready():
        raise RuntimeError("LITELLM_URL أو LITELLM_MASTER_KEY غير مضبوط")
    if scope and scope.startswith(("t:", "tf:")):
        await get_litellm_models(force=True)
    models = scope_models(scope)
    if scope and scope.startswith(("t:", "tf:", "m:")) and not models:
        # قائمة فارغة في LiteLLM تعني كل النماذج، لذلك نرفض بدل إعطاء صلاحية أوسع مما دفع له العميل
        raise RuntimeError(f"لا توجد نماذج للنطاق {scope}")
    payload = {
        "models": models,
        "max_budget": round(budget_usd, 4),
        # لاحقة عشوائية: تمنع تعارض الاسم إذا أُعيدت المحاولة بعد نجاح سابق لم يصلنا ردّه
        "key_alias": f"tg-{user_id}-{tx_key[:8]}-{uuid.uuid4().hex[:4]}",
        "metadata": {"telegram_user_id": user_id, "tx": tx_key},
    }
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(
            f"{litellm_url()}/key/generate", json=payload, headers=_litellm_headers()
        ) as r:
            body = await r.json(content_type=None)
            if r.status != 200 or not isinstance(body, dict) or "key" not in body:
                raise RuntimeError(f"HTTP {r.status}: {str(body)[:300]}")
            return body["key"]


async def create_key_with_retry(user_id, tx_key, scope, budget_usd, attempts=3):
    last = None
    for i in range(attempts):
        try:
            return await create_litellm_key(user_id, tx_key, scope, budget_usd)
        except Exception as e:
            last = e
            logger.error(f"LiteLLM key attempt {i + 1}/{attempts} failed: {e}")
            if i < attempts - 1:
                await asyncio.sleep(2 * (i + 1))
    raise last


async def litellm_key_info(key):
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(
            f"{litellm_url()}/key/info", params={"key": key}, headers=_litellm_headers()
        ) as r:
            body = await r.json(content_type=None)
            if r.status != 200 or not isinstance(body, dict):
                raise RuntimeError(f"HTTP {r.status}")
            return body.get("info") or {}


async def litellm_post(path, payload):
    if not litellm_ready():
        raise RuntimeError("LiteLLM غير مضبوط")
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(f"{litellm_url()}{path}", json=payload, headers=_litellm_headers()) as r:
            body = await r.json(content_type=None)
            if r.status != 200:
                raise RuntimeError(f"HTTP {r.status}: {str(body)[:200]}")
            return body


# ---------------------------------------------------------------------
#  قائمة النماذج: تُجمع من كل مصادر LiteLLM معاً (وليس أول مصدر فقط)
# ---------------------------------------------------------------------
_models_cache = {"t": 0.0, "models": [], "sources": {}, "wildcards": [], "modes": {}}


def _extract_modes(body):
    """يقرأ نوع كل نموذج (chat / image_generation / ...) من /model/info"""
    items = body.get("data") if isinstance(body, dict) else body
    modes = {}
    if isinstance(items, list):
        for m in items:
            if isinstance(m, dict) and m.get("model_name"):
                mode = (m.get("model_info") or {}).get("mode")
                if mode:
                    modes[str(m["model_name"]).lower()] = mode
    return modes


def _extract_model_ids(body):
    items = body.get("data") if isinstance(body, dict) else body
    ids = []
    if isinstance(items, list):
        for m in items:
            if isinstance(m, str):
                ids.append(m)
            elif isinstance(m, dict):
                for f in ("id", "model_name", "model_group"):
                    if m.get(f):
                        ids.append(str(m[f]))
                        break
    return ids


async def _get_json(session, path, params=None):
    async with session.get(f"{litellm_url()}{path}", headers=_litellm_headers(), params=params) as r:
        body = await r.json(content_type=None)
        if r.status != 200:
            raise RuntimeError(f"HTTP {r.status}")
        return body


async def _models_v2(session):
    """/v2/model/info يعمل بالصفحات: نمر على كل الصفحات"""
    ids, page, total_pages = [], 1, 1
    while page <= total_pages and page <= 50:
        body = await _get_json(session, "/v2/model/info", {"page": page, "size": 100})
        ids += _extract_model_ids(body)
        if isinstance(body, dict):
            total_pages = int(body.get("total_pages") or 1)
        page += 1
    return ids


async def load_model_settings():
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT name, kind FROM model_settings ORDER BY name")
    return (
        [r["name"] for r in rows if r["kind"] == "extra"],
        [r["name"] for r in rows if r["kind"] == "hidden"],
    )


async def get_litellm_models(force=False):
    now = time.time()
    if not force and _models_cache["models"] and now - _models_cache["t"] < 300:
        return _models_cache["models"]
    if not litellm_ready():
        raise RuntimeError("LiteLLM غير مضبوط")

    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async def ids_from(path):
            return _extract_model_ids(await _get_json(session, path))

        jobs = {
            "/v1/models": ids_from("/v1/models"),
            "/models": ids_from("/models"),
            "/model/info": _get_json(session, "/model/info"),
            "/v2/model/info": _models_v2(session),
            "/model_group/info": ids_from("/model_group/info"),
            "/public/model_hub": ids_from("/public/model_hub"),
        }
        results = await asyncio.gather(*jobs.values(), return_exceptions=True)

    ids, sources, reached, modes = [], {}, False, {}
    for name, res in zip(jobs, results):
        if isinstance(res, BaseException):
            sources[name] = f"❌ {str(res)[:60]}"
        else:
            if name == "/model/info":
                modes = _extract_modes(res)
                res = _extract_model_ids(res)
            reached = True
            sources[name] = len(res)
            ids += res

    try:
        db_extra, db_hidden = await load_model_settings()
    except Exception as e:
        logger.error(f"load_model_settings failed: {e}")
        db_extra, db_hidden = [], []
    ids += EXTRA_MODELS + db_extra
    if not reached and not ids:
        raise RuntimeError("; ".join(f"{k}: {v}" for k, v in sources.items())[:300] or "لا توجد استجابة")

    hidden = HIDDEN_MODELS | {h.lower() for h in db_hidden}
    seen, models, wildcards = set(), [], set()
    for mid in ids:
        low = mid.lower()
        if "*" in mid:
            wildcards.add(mid)
            continue
        if low in hidden or low in seen:
            continue
        seen.add(low)
        models.append(mid)
    models.sort(key=str.lower)
    _models_cache.update(t=now, models=models, sources=sources, wildcards=sorted(wildcards),
                         modes=modes or _models_cache["modes"])
    return models


def model_family(name):
    n = name.lower()
    if "gpt" in n or n.startswith(("o1", "o3", "o4")) or "/o1" in n or "/o3" in n or "/o4" in n:
        return "gpt"
    if "claude" in n:
        return "claude"
    if "gemini" in n:
        return "gemini"
    return "other"


def model_icon(name):
    return {"gpt": "🟢", "claude": "🟣", "gemini": "🔵"}.get(model_family(name), "🤖")


MODELS_PER_PAGE = 12
FAMILY_LABELS = {"gpt": "GPT", "claude": "Claude", "gemini": "Gemini", "other": "أخرى"}

# أقسام النماذج حسب النوع (mode في LiteLLM)
MODEL_TYPES = {
    "chat": ("💬 المحادثة", {"chat", "completion", "responses"}),
    "image": ("🖼 الصور", {"image_generation", "image_edit"}),
    "video": ("🎬 الفيديو", {"video_generation"}),
    "audio": ("🔊 الصوت", {"audio_speech", "audio_transcription"}),
    "tools": ("🧩 الأدوات", {"embedding", "rerank", "moderation"}),
}


def model_type(name):
    mode = _models_cache["modes"].get(name.lower(), "chat")
    for key, (_, modes) in MODEL_TYPES.items():
        if mode in modes:
            return key
    return "chat"


def models_of_type(key):
    return [m for m in _models_cache["models"] if model_type(m) == key]


# الشركات/العائلات داخل كل قسم: (المفتاح, الاسم الظاهر, بدايات أو أجزاء من اسم النموذج)
MODEL_BRANDS = [
    ("claude", "🟣 Claude", ("claude",)),
    ("openai", "🟢 GPT / OpenAI", ("gpt", "chatgpt", "dall-e", "openai", "text-embedding", "omni-moderation", "o1", "o3", "o4")),
    ("google", "🔵 Gemini / Google", ("gemini", "nano-banana", "imagen", "veo")),
    ("grok", "⚫ Grok", ("grok",)),
    ("deepseek", "🐋 DeepSeek", ("deepseek",)),
    ("qwen", "🟠 Qwen / Wan", ("qwen", "wan-", "happyhorse", "z-image")),
    ("kimi", "🌙 Kimi", ("kimi",)),
    ("glm", "🔷 GLM", ("glm",)),
    ("minimax", "🔴 MiniMax / Hailuo", ("minimax", "hailuo")),
    ("seed", "🌱 Seedream / Seedance", ("seedream", "seedance")),
    ("kling", "🎞 Kling", ("kling",)),
    ("flux", "⚡ Flux", ("flux",)),
    ("mai", "🪟 Microsoft MAI", ("mai-",)),
    ("hunyuan", "🐧 Hunyuan", ("hunyuan", "hy3")),
    ("vidu", "🎥 Vidu", ("vidu",)),
    ("pixverse", "🎨 PixVerse", ("pixverse",)),
    ("skyreels", "☁️ SkyReels", ("skyreels",)),
    ("elevenlabs", "🎙 ElevenLabs", ("elevenlabs",)),
    ("bge", "🧠 BGE", ("bge",)),
]
BRAND_LABELS = {k: label for k, label, _ in MODEL_BRANDS}
BRAND_LABELS["other"] = "🤖 أخرى"


def model_brand(name):
    n = name.lower().split("/")[-1]
    for key, _, keys in MODEL_BRANDS:
        if any(n.startswith(k) for k in keys):
            return key
    for key, _, keys in MODEL_BRANDS:
        if any(k in n for k in keys if len(k) > 3):
            return key
    return "other"


def brands_matching(q):
    """الشركات التي يطابق اسمها أو كلماتها نص البحث (مثال: claude / google / nano / gpt)"""
    q = q.lower().strip()
    if len(q) < 2:
        return []
    found = []
    for key, label, keys in MODEL_BRANDS:
        words = [key, label.lower()] + [k.strip("-") for k in keys]
        if any(q in w or (len(w) > 2 and w in q) for w in words):
            found.append(key)
    return found


def models_of_type_brand(tkey, bkey):
    return [m for m in _models_cache["models"] if model_type(m) == tkey and model_brand(m) == bkey]


def filter_models(models, flt):
    if not flt:
        return models
    kind, value = flt
    if kind == "fam":
        return [m for m in models if model_family(m) == value]
    if kind == "type":
        return [m for m in models if model_type(m) == value]
    if kind == "tf":
        tkey, bkey = value
        return [m for m in models if model_type(m) == tkey and model_brand(m) == bkey]
    q = value.lower()
    return [m for m in models if q in m.lower()]


async def render_models(user_id, page=0):
    """يرجع (نص, أزرار) أو None إن تعذر جلب النماذج.
    المستويات: الأقسام ← الشركات داخل القسم ← النماذج (صفحات). والبحث يعرض النماذج مباشرة."""
    state = user_states.setdefault(user_id, {})
    state.setdefault("action", "external_api")
    try:
        models = await get_litellm_models()
    except Exception as e:
        logger.error(f"get_litellm_models failed: {e}")
        return None
    if not models:
        return None
    flt = state.get("mfilter")
    if flt and flt[0] == "fam":  # فلتر قديم من نسخة سابقة
        flt = state["mfilter"] = None
    all_btn = [InlineKeyboardButton(f"🌐 كل الموديلات ({len(models)})", callback_data="model_all")]

    # المستوى 1: الأقسام
    if not flt:
        counts = {k: sum(1 for m in models if model_type(m) == k) for k in MODEL_TYPES}
        btns = [InlineKeyboardButton(f"{label} ({counts[k]})", callback_data=f"mflt_{k}")
                for k, (label, _) in MODEL_TYPES.items() if counts[k]]
        rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
        rows.append([InlineKeyboardButton("🔍 بحث بالاسم", callback_data="msearch")])
        rows.append(all_btn)
        rows.append(back_button("buy_api_menu", "🔙 العودة"))
        return f"🤖 *اختر نوع النماذج التي تريد مفتاحاً لها:*\n(إجمالي النماذج {len(models)})", rows

    kind, value = flt

    # المستوى 2: الشركات داخل القسم
    if kind == "type":
        tlabel = MODEL_TYPES.get(value, (value,))[0]
        in_type = [m for m in models if model_type(m) == value]
        counts = {}
        for m in in_type:
            b = model_brand(m)
            counts[b] = counts.get(b, 0) + 1
        order = [k for k, _, _ in MODEL_BRANDS] + ["other"]
        # الضغط على الشركة = شراء مفتاح لكل نماذجها في هذا القسم مباشرة
        btns = [InlineKeyboardButton(f"{BRAND_LABELS[b]} ({counts[b]})", callback_data=f"model_tf:{value}:{b}")
                for b in order if counts.get(b)]
        rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
        if in_type:
            rows.append([InlineKeyboardButton(f"✅ كل نماذج {tlabel} ({len(in_type)})",
                                              callback_data=f"model_t:{value}")])
        rows.append(all_btn)
        rows.append(back_button("mflt_clear", "🔙 العودة للأقسام"))
        return (f"{tlabel}\n*اختر الشركة:*\n"
                "💡 المفتاح سيعمل على كل نماذج الشركة التي تختارها في هذا القسم"), rows

    # المستوى 3: نتائج البحث (شركات مطابقة + نماذج مطابقة)
    if kind != "q":
        state["mfilter"] = None
        return await render_models(user_id, 0)
    shown = filter_models(models, flt)
    state["models_list"] = shown  # فهارس الأزرار تشير لهذه القائمة المفلترة
    pages = max(1, (len(shown) + MODELS_PER_PAGE - 1) // MODELS_PER_PAGE)
    page = max(0, min(page, pages - 1))
    state["mpage"] = page

    rows = []
    brand_hits = 0
    if page == 0:
        for b in brands_matching(value):
            for tkey, (tlabel, _) in MODEL_TYPES.items():
                n = sum(1 for m in models if model_type(m) == tkey and model_brand(m) == b)
                if n:
                    brand_hits += 1
                    rows.append([InlineKeyboardButton(f"✅ {BRAND_LABELS[b]} في {tlabel} ({n})",
                                                      callback_data=f"model_tf:{tkey}:{b}")])
    for i in range(page * MODELS_PER_PAGE, min((page + 1) * MODELS_PER_PAGE, len(shown))):
        rows.append([InlineKeyboardButton(shown[i], callback_data=f"mdl_{i}")])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️ السابق", callback_data=f"mpg_{page - 1}"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton("التالي ▶️", callback_data=f"mpg_{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("🔍 بحث بالاسم", callback_data="msearch")])
    rows.append(all_btn)
    rows.append(back_button("mflt_clear", "🔙 العودة للأقسام"))
    head = f"🔍 *نتائج البحث:* {md_escape(value)}\n"
    if brand_hits:
        head += "✅ = مفتاح لكل نماذج الشركة في ذلك القسم\n"
    if shown:
        head += f"🤖 النماذج المطابقة: {len(shown)} (صفحة {page + 1} من {pages})"
    elif not brand_hits:
        head += "لا توجد نتائج مطابقة، جرّب اسماً آخر"
    return head, rows


async def show_models(query, user_id, page=0):
    res = await render_models(user_id, page)
    if res is None:  # احتياطي: الخيارات الثلاثة القديمة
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
    await safe_edit(query, res[0], res[1])


# =====================================================================
#  التحقق من الرسائل (SMS)
# =====================================================================
KEYED_AMOUNT_RE = re.compile(
    r"(?:[اأإ]ضيف|[اأإ]ضاف[ةه]?|استلمت|استلام|received|credited|added)\D{0,25}?(\d[\d,]*(?:\.\d+)?)",
    re.I,
)


def parse_amounts(raw):
    """المبلغ المقصود هو الرقم بعد كلمة (أضيف/إضافة/استلام...)؛ وإلا فكل الأرقام في الرسالة"""
    keyed = KEYED_AMOUNT_RE.findall(raw)
    strings = keyed or re.findall(r"\d[\d,]*(?:\.\d+)?", raw)
    nums = []
    for n in strings:
        try:
            nums.append(float(n.replace(",", "")))
        except ValueError:
            pass
    return nums


def ref_in_text(ref, raw):
    if len(ref) < 5:
        return False
    if ref.isdigit():
        # حدود الأرقام: لا نقبل 12345 داخل 1234567
        return re.search(rf"(?<!\d){re.escape(ref)}(?!\d)", raw) is not None
    return ref in raw.lower()


def evaluate_flags(body, tx):
    raw = ascii_digits(body)

    ref = tx_norm_of(tx["tx_number"])
    ref_ok = ref_in_text(ref, raw)

    expected = float(tx["amount_yer"])
    nums = parse_amounts(raw)
    tolerance = cfg("amount_tolerance")
    amount_ok = any(abs(n - expected) <= tolerance for n in nums)

    phone9 = (tx["phone"] or "")[-9:]
    phone_ok = bool(phone9) and phone9 in only_digits(raw)

    tokens = [t for t in norm_text(tx["sender_name"]).split() if len(t) >= 2]
    body_n = norm_text(raw)
    body_words = body_n.split()

    def token_ok(t):
        # الكلمات القصيرة لا تُقبل كجزء من كلمة أخرى (يمنع مطابقة وهمية مع الأسماء المخفية)
        if len(t) >= 4 and t in body_n:
            return True
        if t in body_words:
            return True
        return len(t) >= 3 and bool(difflib.get_close_matches(t, body_words, n=1, cutoff=0.8))

    name_ok = bool(tokens) and sum(1 for t in tokens if token_ok(t)) / len(tokens) >= 0.6

    return {"ref": ref_ok, "amount": amount_ok, "phone": phone_ok, "name": name_ok, "sms_amounts": nums}


def evaluate(body, tx):
    """
    match  = تأكيد تلقائي: المبلغ + الهاتف + الاسم (الثلاثة معاً)
    review = أي تطابق جزئي أو تعارض (اسم مخفي، رقم عملية موجود لكن البيانات مختلفة...) => الإدارة
    none   = لا علاقة
    """
    f = evaluate_flags(body, tx)
    if f["amount"] and f["phone"] and f["name"]:
        return "match"
    if f["ref"] or (f["amount"] and (f["phone"] or f["name"])):
        return "review"
    return "none"


class _Skip(Exception):
    pass


async def run_fulfill(bot, tx):
    """ينفّذ الطلب، وأي خطأ غير متوقع لا يترك الطلب معلقاً بصمت"""
    try:
        await fulfill(bot, tx)
    except Exception as e:
        logger.error(f"fulfill crashed for {tx['transaction_id'][:8]}: {e}", exc_info=True)
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE transactions SET status='failed' WHERE transaction_id=$1 AND status='paid'",
                    tx["transaction_id"],
                )
        except Exception as e2:
            logger.error(f"mark failed error: {e2}")
        await notify_admin(
            bot,
            f"❌ خطأ غير متوقع أثناء تنفيذ الطلب\n\n{tx_summary(tx)}\n\nالخطأ: {str(e)[:300]}",
            retry_kb(tx["transaction_id"]),
        )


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
    await run_fulfill(bot, tx)
    return True


async def announce_review(bot, tx, reason, sms_body=None):
    text = f"⚠️ {REVIEW_REASONS.get(reason, reason)}\n\n{tx_summary(tx)}"
    if sms_body:
        text += f"\n\n📩 نص الرسالة:\n{sms_body[:500]}"
    await notify_admin(bot, text, review_kb(tx["transaction_id"]))
    await notify_user(
        bot, tx["user_id"], "🔎 طلبك قيد المراجعة من الإدارة وسيتم تأكيده قريباً.", markdown=False
    )


async def flag_review(bot, tx, sms, reason):
    async with pool.acquire() as conn:
        updated = await conn.fetchval(
            "UPDATE transactions SET status='review', sms_id=$2, review_reason=$3 "
            "WHERE transaction_id=$1 AND status='pending' RETURNING transaction_id",
            tx["transaction_id"], sms["id"] if sms else None, reason,
        )
    if updated:
        await announce_review(bot, tx, reason, sms["body"] if sms else None)


async def consume_sms_for(tx):
    """عند التأكيد اليدوي: علّم رسالة الدفع المقابلة كمستخدمة حتى لا تُستعمل لطلب آخر"""
    try:
        async with pool.acquire() as conn:
            sms_id = tx["sms_id"]
            if sms_id is None:
                rows = await conn.fetch(
                    "SELECT id, body FROM sms_inbox WHERE used=FALSE "
                    "AND created_at > now() - interval '3 days' ORDER BY id DESC LIMIT 300"
                )
                for s in rows:
                    f = evaluate_flags(s["body"], tx)
                    if f["amount"] and (f["ref"] or f["phone"] or f["name"]):
                        sms_id = s["id"]
                        break
            if sms_id is not None:
                await conn.execute("UPDATE sms_inbox SET used=TRUE WHERE id=$1", sms_id)
                await conn.execute(
                    "UPDATE transactions SET sms_id=$2 WHERE transaction_id=$1",
                    tx["transaction_id"], sms_id,
                )
    except Exception as e:
        logger.error(f"consume_sms_for error: {e}")


async def reconcile(bot):
    """
    المطابقة الشاملة: كل الطلبات المعلقة × كل الرسائل غير المستخدمة (آخر 3 أيام).
    تُستدعى عند: إنشاء طلب، وصول رسالة، زر (تحقق الآن)، ودورياً كل دقيقة.
    القاعدة: تأكيد تلقائي فقط عند تطابق المبلغ + الهاتف + الاسم، وأي شيء آخر ملفت => الإدارة.
    """
    global _reconcile_lock
    if _reconcile_lock is None:
        _reconcile_lock = asyncio.Lock()
    async with _reconcile_lock:
        async with pool.acquire() as conn:
            txs = await conn.fetch(
                "SELECT * FROM transactions WHERE status='pending' "
                "AND created_at > now() - interval '3 days' ORDER BY created_at"
            )
            smss = await conn.fetch(
                "SELECT id, body FROM sms_inbox WHERE used=FALSE "
                "AND created_at > now() - interval '3 days' ORDER BY id"
            )
        if not txs or not smss:
            return

        verdicts = {}
        for tx in txs:
            for s in smss:
                verdicts[(tx["transaction_id"], s["id"])] = evaluate(s["body"], tx)

        done_tx, done_sms = set(), set()

        # 1) تطابق كامل => تأكيد تلقائي
        for tx in txs:
            for s in smss:
                if s["id"] in done_sms:
                    continue
                if verdicts[(tx["transaction_id"], s["id"])] == "match":
                    if await confirm_tx(bot, tx["transaction_id"], s["id"]):
                        done_tx.add(tx["transaction_id"])
                        done_sms.add(s["id"])
                        break

        # 2) تطابق جزئي أو تعارض (اسم مخفي...) => الإدارة
        for tx in txs:
            if tx["transaction_id"] in done_tx:
                continue
            for s in smss:
                if s["id"] in done_sms:
                    continue
                if verdicts[(tx["transaction_id"], s["id"])] == "review":
                    f = evaluate_flags(s["body"], tx)
                    await flag_review(bot, tx, s, "mismatch" if f["ref"] else "partial")
                    done_sms.add(s["id"])
                    break


async def try_match_tx(bot, tx_key):
    """يرجع: matched | review | none"""
    await reconcile(bot)
    async with pool.acquire() as conn:
        status = await conn.fetchval("SELECT status FROM transactions WHERE transaction_id=$1", tx_key)
    if status in ("paid", "delivered", "failed"):
        return "matched"
    if status == "review":
        return "review"
    return "none"


async def match_new_sms(bot, sms_id, body):
    logger.info(f"SMS#{sms_id}: reconciling")
    await reconcile(bot)


# ---------------------------------------------------------------------
#  استقبال رسائل التحويل (MacroDroid وغيره)
#  يقبل: JSON سليم/مكسور، form، نص خام، GET، والسر من الترويسة أو الرابط
# ---------------------------------------------------------------------
SMS_BODY_KEYS = ("message", "text", "body", "content", "sms", "msg")
SMS_SENDER_KEYS = ("from", "sender", "address", "number")
_sms_stats = {
    "ok": 0, "unauthorized": 0, "empty": 0, "ignored": 0, "duplicate": 0,
    "last_any": None, "last_ok": None, "last_401": None,
}


def _decode_payload(raw, charset=None):
    for enc in ("utf-8", charset, "cp1256"):
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _loose_json_fields(text):
    """JSON مكسور (غالباً لأن نص الرسالة يحتوي علامات اقتباس أو أسطراً جديدة): نستخرج الحقول بالتقريب"""
    keys = SMS_BODY_KEYS + SMS_SENDER_KEYS + ("secret",)
    pat = re.compile(r'"(' + "|".join(keys) + r')"\s*:\s*"', re.I)
    marks = list(pat.finditer(text))
    out = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        seg = text[m.end():end].rstrip()
        seg = seg.rstrip("}").rstrip().rstrip(",").rstrip()
        if seg.endswith('"'):
            seg = seg[:-1]
        out[m.group(1).lower()] = seg
    return out


def parse_sms_payload(raw_bytes, charset, ctype, query):
    """يرجع (data, body, sender)"""
    text = _decode_payload(raw_bytes, charset).lstrip("\ufeff")
    stripped = text.strip()
    ctype = (ctype or "").lower()
    data, structured = {}, False
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                data = {str(k).lower(): v for k, v in parsed.items()}
                structured = True
        except ValueError:
            data = _loose_json_fields(stripped)
            structured = bool(data)
    elif "x-www-form-urlencoded" in ctype and stripped:
        form = {k.lower(): v[0] for k, v in parse_qs(stripped, keep_blank_values=True).items()}
        if any(k in form for k in SMS_BODY_KEYS):
            data, structured = form, True
    for k, v in query.items():
        data.setdefault(str(k).lower(), v)

    body = ""
    for k in SMS_BODY_KEYS:
        if data.get(k):
            body = str(data[k]).strip()
            break
    if not body and not structured and stripped:
        body = stripped  # نص الرسالة كما هو في جسم الطلب
        if "x-www-form-urlencoded" in ctype and re.search(r"%[0-9A-Fa-f]{2}", body):
            body = unquote_plus(body)
    # متغير لم يُستبدل في MacroDroid (يصل حرفياً مثل {sms_message}): ليس رسالة حقيقية
    if re.fullmatch(r"[\[{]\s*[A-Za-z_][\w=. -]*\s*[\]}]", body or ""):
        body = ""

    sender = ""
    for k in SMS_SENDER_KEYS:
        if data.get(k):
            sender = str(data[k]).strip()
            break
    return data, body, sender


def _extract_secret(request, data):
    h = request.headers
    s = h.get("X-Secret") or h.get("X-Webhook-Secret") or h.get("X-Api-Key") or ""
    if not s:
        auth = h.get("Authorization", "")
        s = auth[7:] if auth.lower().startswith("bearer ") else auth
    if not s:
        s = request.query.get("secret") or request.query.get("key") or ""
    if not s:
        s = str(data.get("secret") or "")
    return s.strip()


def _fmt_ts(t):
    if not t:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t + cfg("local_utc_offset") * 3600))


def sms_stats_text():
    s = _sms_stats
    total = s["ok"] + s["unauthorized"] + s["empty"] + s["ignored"] + s["duplicate"]
    lines = [
        f"📡 الويب هوك منذ آخر تشغيل: {total} طلب | مقبول {s['ok']} | سر خاطئ/مفقود {s['unauthorized']} | "
        f"فارغ {s['empty']} | متجاهل بالفلتر {s['ignored']} | مكرر {s['duplicate']}",
        f"آخر طلب وصل: {_fmt_ts(s['last_any'])} | آخر طلب مقبول: {_fmt_ts(s['last_ok'])}",
    ]
    if not SMS_SECRET:
        lines.append("❌ SMS_WEBHOOK_SECRET غير مضبوط في Railway: كل الطلبات تُرفض")
    elif total == 0:
        lines.append("⚠️ لم يصل أي طلب إلى البوت: تحقق من الرابط (https) ودومين خدمة البوت واتصال الهاتف. اكتب /webhook")
    elif s["unauthorized"] and not s["ok"]:
        lines.append("⚠️ الطلبات تصل لكن السر لا يطابق: راجع ترويسة X-Secret في MacroDroid. اكتب /webhook")
    return "\n".join(lines)


async def sms_endpoint(request):
    try:
        raw_bytes = await request.read()
    except Exception:
        raw_bytes = b""
    data, body, sender = parse_sms_payload(
        raw_bytes, request.charset, request.content_type, request.query
    )
    _sms_stats["last_any"] = time.time()

    secret = _extract_secret(request, data)
    if not SMS_SECRET or not hmac.compare_digest(secret.encode(), SMS_SECRET.encode()):
        _sms_stats["unauthorized"] += 1
        _sms_stats["last_401"] = time.time()
        logger.warning(
            f"SMS webhook 401: method={request.method} secret_given={bool(secret)} "
            f"configured={bool(SMS_SECRET)} ctype={request.content_type!r} "
            f"ua={request.headers.get('User-Agent', '')[:40]!r}"
        )
        return web.Response(status=401, text="unauthorized")

    logger.info(
        f"SMS received: method={request.method} ctype={request.content_type!r} "
        f"sender={sender!r} length={len(body)}"
    )
    if not body:
        _sms_stats["empty"] += 1
        logger.warning(f"SMS webhook: empty body (fields received: {sorted(data)[:10]})")
        return web.json_response(
            {"ok": False, "error": "empty", "hint": "أرسل نص الرسالة في جسم الطلب أو في الحقل message"},
            status=400,
        )
    sender_filter = cfg("sms_sender_filter")
    if sender_filter and sender_filter.lower() not in sender.lower():
        _sms_stats["ignored"] += 1
        logger.info(f"SMS ignored by sender filter (sender={sender!r})")
        return web.json_response({"ok": True, "ignored": True})

    async with pool.acquire() as conn:
        dup = await conn.fetchval(
            "SELECT id FROM sms_inbox WHERE body=$1 AND created_at > now() - interval '60 seconds'", body
        )
        if dup:
            _sms_stats["duplicate"] += 1
            return web.json_response({"ok": True, "duplicate": True})
        sms_id = await conn.fetchval(
            "INSERT INTO sms_inbox (sender, body) VALUES ($1, $2) RETURNING id", sender, body
        )
    _sms_stats["ok"] += 1
    _sms_stats["last_ok"] = time.time()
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
    web_app.router.add_route("*", "/sms", sms_endpoint)
    web_app.router.add_get("/", health)
    runner = web.AppRunner(web_app, access_log=None)  # لا تطبع السر الموجود في الرابط
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "8080")))
    await site.start()
    app.bot_data["web_runner"] = runner
    logger.info("SMS webhook listening")


async def watcher(bot):
    """كل دقيقة: يعيد مطابقة الطلبات المعلقة، وينبه الإدارة لما تأخر أكثر من المدة المحددة"""
    while True:
        try:
            await asyncio.sleep(60)
            await reconcile(bot)
            minutes = cfg("pending_alert_minutes")
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT * FROM transactions WHERE status='pending' AND admin_notified=FALSE "
                    "AND created_at < now() - make_interval(mins => $1)",
                    minutes,
                )
            for tx in rows:
                sent = await notify_admin(
                    bot,
                    f"⏳ طلب لم تصل له رسالة تأكيد بعد {minutes} دقيقة\n\n{tx_summary(tx)}",
                    review_kb(tx["transaction_id"]),
                )
                if sent:
                    async with pool.acquire() as conn:
                        await conn.execute(
                            "UPDATE transactions SET admin_notified=TRUE WHERE transaction_id=$1",
                            tx["transaction_id"],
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
        budget = float(tx["amount_usd"]) * profit_ratio()
        try:
            api_key = await create_key_with_retry(uid, key, scope, budget)
        except Exception as e:
            logger.error(f"LiteLLM error: {e}")
            async with pool.acquire() as conn:
                await conn.execute("UPDATE transactions SET status='failed' WHERE transaction_id=$1", key)
            await notify_admin(
                bot, f"❌ فشل إنشاء مفتاح LiteLLM (بعد 3 محاولات)\n\n{tx_summary(tx)}\n\nالخطأ: {e}", retry_kb(key)
            )
            await notify_user(
                bot, uid, "✅ تم تأكيد دفعك، ويجري تجهيز مفتاحك وسيصلك خلال وقت قصير.", markdown=False
            )
            return

        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE transactions SET status='delivered', delivered_value=$2, key_status='active' "
                "WHERE transaction_id=$1",
                key, api_key,
            )
        public_url = litellm_public_url()
        names_line = ""
        if scope.startswith(("t:", "tf:")):
            names = scope_models(scope)
            if names:
                listed = "\n".join(f"`{n}`" for n in names[:60])
                more = f"\n... و{len(names) - 60} نموذج آخر" if len(names) > 60 else ""
                names_line = f"📋 *أسماء النماذج (استخدمها كما هي):*\n{listed}{more}\n\n"
        text = (
            "✅ *تم تأكيد الدفع وتجهيز مفتاحك!*\n\n"
            f"🔗 *الرابط (Base URL):*\n`{public_url}/v1`\n\n"
            f"🔑 *مفتاح API:*\n`{api_key}`\n\n"
            f"🪙 *الرصيد:* {fmt_credits(budget)} كريدت\n"
            f"🤖 *النماذج:* {md_escape(scope_label(scope))}\n\n"
            f"{names_line}"
            "📱 في Chatbox أو Cherry Studio اختر مزوداً من نوع *OpenAI Compatible* "
            "وضع الرابط والمفتاح أعلاه.\n"
            "⚠️ لا تشارك مفتاحك مع أحد."
        )
        sent = await notify_user(bot, uid, text + API_APPS_NOTE, markup=api_delivery_kb())
        if sent:
            await notify_admin(bot, f"✅ تم تسليم مفتاح API تلقائياً\n\n{tx_summary(tx)}")
        else:
            await notify_admin(
                bot,
                f"⚠️ تم إنشاء المفتاح لكن تعذر إرساله للعميل (ربما حظر البوت). أرسله يدوياً:\n\n"
                f"{tx_summary(tx)}\n\nالرابط: {public_url}/v1\nالمفتاح: {api_key}",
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
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO users (user_id, email, balance) VALUES ($1, $2, $3) "
                    "ON CONFLICT (user_id) DO UPDATE SET balance = users.balance + $3, email = $2",
                    uid, tx["email"], float(tx["amount_usd"]),
                )
                await conn.execute("UPDATE transactions SET status='delivered' WHERE transaction_id=$1", key)
        await notify_user(
            bot, uid,
            f"✅ تم تأكيد الدفع وإضافة {paid_credits(tx['amount_usd']):,.0f} كريدت إلى رصيدك.\n"
            f"سيتم تجهيز حسابك على البريد: {tx['email']}",
            markdown=False,
        )
        await notify_admin(bot, f"🌐 حساب موقع مدفوع، جهّز الحساب للإيميل التالي:\n\n{tx_summary(tx)}")


# =====================================================================
#  أدوات الإدارة
# =====================================================================
def is_admin_chat(update):
    chat = update.effective_chat
    return bool(ADMIN_GROUP_ID) and chat is not None and chat.id == ADMIN_GROUP_ID


def admin_only(fn):
    @functools.wraps(fn)
    async def wrapper(update, context):
        if not is_admin_chat(update):
            return
        return await fn(update, context)
    return wrapper


async def find_tx(prefix):
    """يبحث عن طلب بأول 4-32 حرف من معرّفه (المعرّف المختصر 8 أحرف الظاهر في الرسائل)"""
    p = ascii_digits(prefix or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{4,32}", p):
        return None
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT * FROM transactions WHERE transaction_id LIKE $1 ORDER BY created_at DESC LIMIT 1",
            p + "%",
        )


SEP = "━━━━━━━━━━━━━━━━━━"


def _sc(key):
    s = SETTING_SPECS[key]
    return f"/{s['cmd']} — {s['desc']}"


def admin_help_text():
    groups = [
        ("💱 الأسعار والخصم", ["exchange_rate", "credits_per_usd", "profit_ratio", "amounts", "discount_percent", "amount_tolerance"]),
        ("🏦 الدفع والتحقق", ["jeeb_account", "jeeb_name", "pending_alert_minutes", "sms_sender_filter", "local_utc_offset"]),
        ("🔗 LiteLLM", ["litellm_url", "litellm_public_url"]),
        ("💬 الرسائل والصيانة", ["welcome_text", "support_username", "maintenance", "maintenance_text"]),
    ]
    out = [
        "🛠️ لوحة أوامر الإدارة\n"
        "اكتب /help أو /admin لعرضها في أي وقت، أو اضغط / لتظهر قائمة الأوامر.\n"
        "كل أمر بدون قيمة يعرض قيمته الحالية وطريقة تعديله."
    ]

    sec = [f"{SEP}\n⚙️ 1) إعدادات البوت", "/settings — عرض كل الإعدادات وقيمها",
           "/set المفتاح القيمة — تعديل أي إعداد",
           "/resetset المفتاح — الرجوع للقيمة الافتراضية", ""]
    for title, keys in groups:
        sec.append(title)
        sec += [_sc(k) for k in keys if SETTING_SPECS[k].get("cmd")]
        sec.append("")
    out.append("\n".join(sec).rstrip())

    out.append(
        f"{SEP}\n📦 2) الاشتراكات والأقسام\n"
        "/prices — عرض الاشتراكات وأسعارها وأرقامها\n"
        "/setprice رقم السعر — تغيير السعر (0 = إخفاء الشراء)\n"
        "/addplan التصنيف الاسم | السعر — إضافة اشتراك\n"
        "/editplan رقم الاسم_الجديد — تعديل الاسم\n"
        "/moveplan رقم التصنيف — نقل لتصنيف آخر\n"
        "/delplan رقم — حذف اشتراك\n\n"
        "🗂️ الأقسام\n"
        "/cats — عرض الأقسام\n"
        "/addcat العنوان — إضافة قسم\n"
        "/editcat رقم العنوان — تعديل عنوان\n"
        "/delcat رقم — حذف قسم (يجب أن يكون فارغاً)"
    )
    out.append(
        f"{SEP}\n🧾 3) الطلبات والمبيعات\n"
        "/orders [الحالة] [صفحة] — كل الطلبات\n"
        "   الحالات: pending review paid delivered failed rejected\n"
        "/order المعرّف — تفاصيل طلب (أول 8 أحرف)\n"
        "/sales — ملخص المبيعات"
    )
    out.append(
        f"{SEP}\n🔑 4) مفاتيح API المباعة\n"
        "/keys [صفحة | رقم_العميل] — المفاتيح مع الرصيد والاستهلاك\n"
        "/key المعرّف — تفاصيل مفتاح مع أزرار التحكم\n"
        "/blockkey المعرّف — إيقاف مفتاح\n"
        "/unblockkey المعرّف — إعادة تفعيله\n"
        "/delkey المعرّف — حذف نهائي"
    )
    out.append(
        f"{SEP}\n🤖 5) النماذج\n"
        "/models — تحديث وعرض قائمة النماذج\n"
        "/addmodel الاسم — إضافة نموذج يدوياً\n"
        "/hidemodel الاسم — إخفاء نموذج عن العملاء\n"
        "/delmodel الاسم — إلغاء الإضافة أو الإخفاء"
    )
    out.append(
        f"{SEP}\n📩 6) التحقق التلقائي (MacroDroid)\n"
        "/webhook — رابط الاستقبال وإعدادات MacroDroid وحالة الطلبات الواردة\n"
        "/sms [عدد] — آخر الرسائل المستلمة\n"
        "/diag — تشخيص شامل"
    )
    out.append(f"{SEP}\nℹ️ 7) عام\n/version — نسخة البوت\n/id — رقم هذه المحادثة\n/help — هذه القائمة")
    return "\n\n".join(out)


@admin_only
async def admin_help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await reply_long(update.message, admin_help_text())


@admin_only
async def webhook_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
    url = f"https://{domain}/sms" if domain else "https://دومين-خدمة-البوت-في-Railway/sms"
    async with pool.acquire() as conn:
        last = await conn.fetchrow("SELECT id, created_at, used FROM sms_inbox ORDER BY id DESC LIMIT 1")
    lines = [
        "📡 إعداد التحقق التلقائي (MacroDroid)",
        "",
        f"🔗 الرابط: {url}",
        "السر: قيمة المتغير SMS_WEBHOOK_SECRET في Railway " + ("(مضبوط ✅)" if SMS_SECRET else "(غير مضبوط ❌)"),
        "",
        "ماكرو MacroDroid:",
        "1) المشغّل: SMS Received (رسائل جيب)",
        "2) الإجراء: HTTP Request",
        "   • Method: POST",
        f"   • URL: {url}  (يجب https وليس http، وإلا تضيع بيانات الطلب بالتحويل)",
        "   • Header: X-Secret = قيمة السر",
        "   • Content-Type: text/plain",
        "   • Request Body: متغير نص الرسالة فقط (SMS message)",
        "   • فعّل: Block next actions until complete",
        "3) في إعدادات الأندرويد: اسمح لـ MacroDroid بصلاحية الرسائل وأوقف توفير البطارية عنه",
        "",
        "بديل إن تعذر ضبط الترويسة: ضع السر في الرابط  ...?secret=القيمة",
        "",
        sms_stats_text(),
    ]
    if last:
        lines.append(f"آخر رسالة محفوظة: #{last['id']} | {fmt_dt(last['created_at'])} | "
                     f"{'مستخدمة' if last['used'] else 'غير مستخدمة'}")
    await reply_long(update.message, "\n".join(lines))


ADMIN_MENU_BASE = [
    ("help", "قائمة أوامر الإدارة"), ("settings", "عرض كل الإعدادات"), ("set", "تعديل أي إعداد"),
    ("resetset", "إرجاع إعداد للافتراضي"),
    ("prices", "الاشتراكات وأسعارها"), ("setprice", "تغيير سعر اشتراك"), ("addplan", "إضافة اشتراك"),
    ("editplan", "تعديل اسم اشتراك"), ("moveplan", "نقل اشتراك لقسم"), ("delplan", "حذف اشتراك"),
    ("cats", "الأقسام"), ("addcat", "إضافة قسم"), ("editcat", "تعديل قسم"), ("delcat", "حذف قسم"),
    ("orders", "كل الطلبات"), ("order", "تفاصيل طلب"), ("sales", "ملخص المبيعات"),
    ("keys", "مفاتيح API المباعة"), ("key", "تفاصيل مفتاح"), ("blockkey", "إيقاف مفتاح"),
    ("unblockkey", "تفعيل مفتاح"), ("delkey", "حذف مفتاح"),
    ("models", "قائمة النماذج"), ("addmodel", "إضافة نموذج"), ("hidemodel", "إخفاء نموذج"),
    ("delmodel", "إلغاء إضافة أو إخفاء نموذج"),
    ("webhook", "إعداد التحقق التلقائي MacroDroid"), ("sms", "آخر رسائل SMS"),
    ("diag", "تشخيص البوت"), ("version", "نسخة البوت"), ("id", "رقم المحادثة"),
]


async def setup_admin_menu(bot):
    """يظهر للإدارة فقط عند كتابة / في قروب الإدارة"""
    if not ADMIN_GROUP_ID:
        return
    items = list(ADMIN_MENU_BASE)
    for spec in SETTING_SPECS.values():
        if spec.get("cmd"):
            items.append((spec["cmd"], spec["desc"][:100]))
    seen, cmds = set(), []
    for name, desc in items:
        if name not in seen:
            seen.add(name)
            cmds.append(BotCommand(name, desc))
    try:
        await bot.set_my_commands(cmds[:100], scope=BotCommandScopeChat(ADMIN_GROUP_ID))
    except Exception as e:
        logger.warning(f"set_my_commands failed: {e}")


# =====================================================================
#  أوامر الإعدادات (تعديل أي شيء في البوت)
# =====================================================================
def fmt_setting_value(spec, raw):
    t = spec["type"]
    if t == "bool":
        return "✅ مفعّل" if raw == "1" else "⛔ معطّل"
    if raw == "":
        return "(فارغ)"
    if t == "text":
        flat = raw.replace("\n", " ⏎ ")
        return flat if len(flat) <= 120 else flat[:120] + "…"
    if t in ("float", "int"):
        try:
            return f"{float(raw):,.6f}".rstrip("0").rstrip(".")
        except ValueError:
            return raw
    if t == "list_int":
        return " ، ".join(f"{x}$" for x in raw.split(",") if x)
    return raw


def setting_card(key):
    spec = SETTING_SPECS[key]
    cur = _settings_raw.get(key, spec["default"])
    mark = "✏️ معدّل" if key in _settings_raw else "⚪ الافتراضي"
    lines = [f"⚙️ {key}", spec["desc"], "", f"القيمة الحالية: {fmt_setting_value(spec, cur)} ({mark})"]
    if key in _settings_raw:
        lines.append(f"الافتراضي: {fmt_setting_value(spec, spec['default'])}")
    cmd = spec.get("cmd")
    lines.append("")
    if cmd:
        lines.append(f"تعديل: /{cmd} القيمة_الجديدة")
        lines.append(f"أو: /set {key} القيمة_الجديدة")
    else:
        lines.append(f"تعديل: /set {key} القيمة_الجديدة")
    if spec.get("hint"):
        lines.append(f"مثال: {spec['hint']}")
    if spec.get("allow_empty"):
        lines.append("للتفريغ اكتب - كقيمة")
    lines.append(f"للرجوع للافتراضي: /resetset {key}")
    return "\n".join(lines)


async def apply_setting(update, key, raw):
    spec = SETTING_SPECS[key]
    try:
        value = normalize_value(spec, raw)
    except ValueError as e:
        await update.message.reply_text(f"❌ {e}\n\n{setting_card(key)}")
        return
    user = update.effective_user
    who = f"{user.id}" if user else "-"
    try:
        await save_setting(key, value, who)
    except Exception as e:
        logger.error(f"save_setting failed: {e}")
        await update.message.reply_text(f"❌ تعذر الحفظ: {str(e)[:200]}")
        return
    await update.message.reply_text(f"✅ تم الحفظ\n\n{setting_card(key)}")


@admin_only
async def settings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lines = ["⚙️ إعدادات البوت (كلها تُعدَّل بالأوامر)", "✏️ = معدّل | ⚪ = افتراضي", ""]
    for key, spec in SETTING_SPECS.items():
        cur = _settings_raw.get(key, spec["default"])
        mark = "✏️" if key in _settings_raw else "⚪"
        cmd = f" (/{spec['cmd']})" if spec.get("cmd") else ""
        lines.append(f"{mark} {key}{cmd}")
        lines.append(f"   {spec['desc']}")
        lines.append(f"   = {fmt_setting_value(spec, cur)}")
        lines.append("")
    lines.append("تعديل: /set المفتاح القيمة")
    lines.append("عرض إعداد: /set المفتاح")
    lines.append("الرجوع للافتراضي: /resetset المفتاح")
    await reply_long(update.message, "\n".join(lines))


@admin_only
async def set_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parts = command_rest(update.message).split(None, 1)
    if not parts:
        await update.message.reply_text(
            "الصيغة: /set المفتاح القيمة\nالمفاتيح المتاحة:\n" + "\n".join(SETTING_SPECS) + "\n\nللتفاصيل: /settings"
        )
        return
    key = parts[0].lower()
    if key not in SETTING_SPECS:
        await update.message.reply_text("❌ مفتاح غير معروف. اكتب /settings لرؤية المفاتيح.")
        return
    if len(parts) == 1:
        await update.message.reply_text(setting_card(key))
        return
    await apply_setting(update, key, parts[1])


@admin_only
async def resetset_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    key = command_rest(update.message).strip().lower()
    if key not in SETTING_SPECS:
        await update.message.reply_text("الصيغة: /resetset المفتاح\nالمفاتيح: /settings")
        return
    try:
        await reset_setting(key)
    except Exception as e:
        await update.message.reply_text(f"❌ تعذر التنفيذ: {str(e)[:200]}")
        return
    await update.message.reply_text(f"♻️ تم الرجوع للقيمة الافتراضية\n\n{setting_card(key)}")


def make_setting_cmd(key):
    """يصنع أمراً مختصراً لإعداد واحد، مثل /setrate"""
    @admin_only
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        rest = command_rest(update.message)
        if not rest:
            await update.message.reply_text(setting_card(key))
            return
        await apply_setting(update, key, rest)

    handler.__name__ = f"setting_{key}_cmd"
    return handler


# =====================================================================
#  الأقسام والاشتراكات الشهرية (تُدار بالكامل من الإدارة)
# =====================================================================
async def get_categories():
    async with pool.acquire() as conn:
        return await conn.fetch("SELECT id, title FROM sub_categories ORDER BY length(id), id")


async def get_plans(category=None):
    async with pool.acquire() as conn:
        if category:
            return await conn.fetch(
                "SELECT id, category, name, price FROM sub_plans WHERE category=$1 ORDER BY id", category
            )
        return await conn.fetch("SELECT id, category, name, price FROM sub_plans ORDER BY category, id")


@admin_only
async def cats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cats = await get_categories()
    async with pool.acquire() as conn:
        counts = {r["category"]: r["n"] for r in await conn.fetch(
            "SELECT category, count(*) AS n FROM sub_plans GROUP BY category"
        )}
    lines = ["🗂️ أقسام الاشتراكات", ""]
    if not cats:
        lines.append("(لا توجد أقسام)")
    for c in cats:
        lines.append(f"[{c['id']}] {c['title']} — {counts.get(c['id'], 0)} اشتراك")
    lines += [
        "",
        "/addcat العنوان   مثال: /addcat 🎨 برامج التصميم",
        "/editcat رقم العنوان_الجديد",
        "/delcat رقم   (يجب أن يكون القسم فارغاً)",
    ]
    await reply_long(update.message, "\n".join(lines))


@admin_only
async def addcat_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    title = command_rest(update.message).strip()
    if not title:
        await update.message.reply_text("الصيغة: /addcat العنوان\nمثال: /addcat 🎨 برامج التصميم")
        return
    if len(title) > 60:
        await update.message.reply_text("❌ العنوان طويل (الحد 60 حرفاً).")
        return
    async with pool.acquire() as conn:
        cid = str(await conn.fetchval(
            "SELECT COALESCE(MAX(id::int), 0) + 1 FROM sub_categories WHERE id ~ '^[0-9]{1,9}$'"
        ))
        await conn.execute("INSERT INTO sub_categories (id, title) VALUES ($1, $2)", cid, title)
    await update.message.reply_text(f"✅ تمت إضافة القسم [{cid}] {title}")


@admin_only
async def editcat_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    usage = "الصيغة: /editcat رقم_القسم العنوان_الجديد\nمثال: /editcat 2 💻 برامج وأدوات"
    parts = command_rest(update.message).split(None, 1)
    if len(parts) < 2:
        await update.message.reply_text(usage)
        return
    cid, title = ascii_digits(parts[0]), parts[1].strip()
    if len(title) > 60:
        await update.message.reply_text("❌ العنوان طويل (الحد 60 حرفاً).")
        return
    async with pool.acquire() as conn:
        old = await conn.fetchval("SELECT title FROM sub_categories WHERE id=$1", cid)
        if not old:
            await update.message.reply_text("❌ لا يوجد قسم بهذا الرقم. اكتب /cats")
            return
        await conn.execute("UPDATE sub_categories SET title=$2 WHERE id=$1", cid, title)
    await update.message.reply_text(f"✅ تم تغيير اسم القسم: {old} ← {title}")


@admin_only
async def delcat_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cid = ascii_digits(command_rest(update.message).strip())
    if not cid:
        await update.message.reply_text("الصيغة: /delcat رقم_القسم\nلمعرفة الأرقام اكتب /cats")
        return
    async with pool.acquire() as conn:
        title = await conn.fetchval("SELECT title FROM sub_categories WHERE id=$1", cid)
        if not title:
            await update.message.reply_text("❌ لا يوجد قسم بهذا الرقم. اكتب /cats")
            return
        n = await conn.fetchval("SELECT count(*) FROM sub_plans WHERE category=$1", cid)
        if n:
            await update.message.reply_text(
                f"❌ القسم يحتوي {n} اشتراك. انقلها بـ /moveplan أو احذفها بـ /delplan أولاً."
            )
            return
        await conn.execute("DELETE FROM sub_categories WHERE id=$1", cid)
    await update.message.reply_text(f"🗑️ تم حذف القسم: {title}")


@admin_only
async def prices_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = await get_plans()
    cats = await get_categories()
    lines = ["💲 الاشتراكات الشهرية وأسعارها", ""]
    for c in cats:
        lines.append(c["title"])
        items = [r for r in rows if r["category"] == c["id"]]
        if not items:
            lines.append("   (لا توجد اشتراكات)")
        for r in items:
            price = f"${r['price']:g}" if r["price"] else "غير محدد (غير متاح للشراء)"
            lines.append(f"[{r['id']}] {r['name']} — {price}")
        lines.append("")
    lines += [
        "الأوامر:",
        "/setprice رقم السعر   مثال: /setprice 1 20   (0 = إلغاء السعر)",
        "/addplan التصنيف الاسم | السعر   مثال: /addplan 1 Grok Heavy | 30",
        "/editplan رقم الاسم_الجديد",
        "/moveplan رقم التصنيف",
        "/delplan رقم",
        "التصنيفات: " + (" ، ".join(f"{c['id']} = {c['title']}" for c in cats) or "(لا توجد، أضف بـ /addcat)"),
    ]
    await reply_long(update.message, "\n".join(lines))


@admin_only
async def setprice_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    usage = "الصيغة: /setprice رقم_الاشتراك السعر\nمثال: /setprice 1 20\nلمعرفة الأرقام اكتب /prices"
    args = [ascii_digits(a) for a in (context.args or [])]
    if len(args) != 2:
        await update.message.reply_text(usage)
        return
    try:
        plan_id = int(args[0])
        price = float(args[1])
    except ValueError:
        await update.message.reply_text("❌ رقم الاشتراك أو السعر غير صحيح.\n" + usage)
        return
    if not math.isfinite(price):
        await update.message.reply_text("❌ السعر غير صحيح.\n" + usage)
        return
    async with pool.acquire() as conn:
        name = await conn.fetchval("SELECT name FROM sub_plans WHERE id=$1", plan_id)
        if not name:
            await update.message.reply_text("❌ لا يوجد اشتراك بهذا الرقم. اكتب /prices")
            return
        if price <= 0:
            await conn.execute("UPDATE sub_plans SET price=NULL WHERE id=$1", plan_id)
            await update.message.reply_text(f"🗑️ تمت إزالة سعر {name} (أصبح غير متاح للشراء)")
        else:
            await conn.execute("UPDATE sub_plans SET price=$2 WHERE id=$1", plan_id, price)
            await update.message.reply_text(f"✅ تم ضبط سعر {name} إلى ${price:g}")


@admin_only
async def addplan_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cats = await get_categories()
    cats_text = " ، ".join(f"{c['id']} = {c['title']}" for c in cats)
    usage = (
        "الصيغة: /addplan التصنيف الاسم | السعر\n"
        "مثال: /addplan 1 Grok Heavy | 30\n"
        f"التصنيفات: {cats_text}"
    )
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(usage)
        return
    cat = ascii_digits(args[0])
    if cat not in {c["id"] for c in cats}:
        await update.message.reply_text("❌ تصنيف غير صحيح.\n" + usage)
        return
    name, _, price_s = " ".join(args[1:]).partition("|")
    name = name.strip()
    price = None
    if price_s.strip():
        try:
            price = float(ascii_digits(price_s.strip()).replace(",", ""))
        except ValueError:
            await update.message.reply_text("❌ السعر غير صحيح.\n" + usage)
            return
        if not math.isfinite(price) or price <= 0:
            price = None
    if not name:
        await update.message.reply_text(usage)
        return
    async with pool.acquire() as conn:
        plan_id = await conn.fetchval(
            "INSERT INTO sub_plans (category, name, price) VALUES ($1, $2, $3) RETURNING id",
            cat, name, price,
        )
    shown = f"${price:g}" if price else "بدون سعر (غير متاح للشراء حتى تحدد سعراً)"
    await update.message.reply_text(f"✅ تمت إضافة [{plan_id}] {name} — {shown}")


@admin_only
async def editplan_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    usage = "الصيغة: /editplan رقم_الاشتراك الاسم_الجديد\nمثال: /editplan 2 Claude Max"
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(usage)
        return
    try:
        plan_id = int(ascii_digits(args[0]))
    except ValueError:
        await update.message.reply_text(usage)
        return
    new_name = " ".join(args[1:]).strip()
    async with pool.acquire() as conn:
        old = await conn.fetchval("SELECT name FROM sub_plans WHERE id=$1", plan_id)
        if not old:
            await update.message.reply_text("❌ لا يوجد اشتراك بهذا الرقم. اكتب /prices")
            return
        await conn.execute("UPDATE sub_plans SET name=$2 WHERE id=$1", plan_id, new_name)
    await update.message.reply_text(f"✅ تم تغيير الاسم: {old} ← {new_name}")


@admin_only
async def moveplan_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    usage = "الصيغة: /moveplan رقم_الاشتراك رقم_التصنيف\nمثال: /moveplan 3 2\nالتصنيفات: /cats"
    args = [ascii_digits(a) for a in (context.args or [])]
    if len(args) != 2 or not args[0].isdigit():
        await update.message.reply_text(usage)
        return
    plan_id, cat = int(args[0]), args[1]
    async with pool.acquire() as conn:
        name = await conn.fetchval("SELECT name FROM sub_plans WHERE id=$1", plan_id)
        if not name:
            await update.message.reply_text("❌ لا يوجد اشتراك بهذا الرقم. اكتب /prices")
            return
        title = await conn.fetchval("SELECT title FROM sub_categories WHERE id=$1", cat)
        if not title:
            await update.message.reply_text("❌ لا يوجد قسم بهذا الرقم. اكتب /cats")
            return
        await conn.execute("UPDATE sub_plans SET category=$2 WHERE id=$1", plan_id, cat)
    await update.message.reply_text(f"✅ تم نقل {name} إلى القسم: {title}")


@admin_only
async def delplan_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    usage = "الصيغة: /delplan رقم_الاشتراك\nلمعرفة الأرقام اكتب /prices"
    args = context.args or []
    try:
        plan_id = int(ascii_digits(args[0]))
    except (ValueError, IndexError):
        await update.message.reply_text(usage)
        return
    async with pool.acquire() as conn:
        name = await conn.fetchval("DELETE FROM sub_plans WHERE id=$1 RETURNING name", plan_id)
    if name:
        await update.message.reply_text(f"🗑️ تم حذف الاشتراك: {name}")
    else:
        await update.message.reply_text("❌ لا يوجد اشتراك بهذا الرقم. اكتب /prices")


# =====================================================================
#  المشتريات والمبيعات
# =====================================================================
def order_line(r):
    who = str(r["user_id"]) + (f" (@{r['username']})" if r.get("username") else "")
    item = r["plan"] or (scope_label(r["model"]) if r["model"] else "")
    return (
        f"🆔 {r['transaction_id'][:8]} | {STATUS_LABELS.get(r['status'], r['status'])} | {fmt_dt(r['created_at'])}\n"
        f"👤 {who} | 📦 {TYPE_LABELS.get(r['type'], r['type'])} {item}\n"
        f"💵 ${float(r['amount_usd'] or 0):g} = {float(r['amount_yer'] or 0):,.0f} ريال\n"
        f"🧾 {r['sender_name']} | {r['phone']} | عملية: {r['tx_number']}"
    )


@admin_only
async def orders_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    status, page = None, 1
    for a in context.args or []:
        a = ascii_digits(a).lower()
        if a in STATUS_LABELS:
            status = a
        elif a.isdigit():
            page = max(1, int(a))
    per = 10
    where, params = "", []
    if status:
        where, params = "WHERE t.status=$1", [status]
    async with pool.acquire() as conn:
        total = await conn.fetchval(f"SELECT count(*) FROM transactions t {where}", *params)
        rows = await conn.fetch(
            f"SELECT t.*, u.username FROM transactions t LEFT JOIN users u ON u.user_id=t.user_id "
            f"{where} ORDER BY t.created_at DESC LIMIT {per} OFFSET {(page - 1) * per}",
            *params,
        )
    pages = max(1, (total + per - 1) // per)
    title = STATUS_LABELS.get(status, "كل الحالات") if status else "كل الحالات"
    lines = [f"🧾 الطلبات ({title}) — الإجمالي {total} — صفحة {page}/{pages}", ""]
    if not rows:
        lines.append("لا توجد طلبات.")
    for r in rows:
        lines.append(order_line(r))
        lines.append("")
    lines.append("التفاصيل: /order المعرّف | الصفحات: /orders [الحالة] [رقم الصفحة]")
    await reply_long(update.message, "\n".join(lines))


@admin_only
async def order_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tx = await find_tx(context.args[0] if context.args else "")
    if not tx:
        await update.message.reply_text("الصيغة: /order المعرّف (أول 8 أحرف من معرّف الطلب)\nلم أجد طلباً بهذا المعرّف.")
        return
    async with pool.acquire() as conn:
        username = await conn.fetchval("SELECT username FROM users WHERE user_id=$1", tx["user_id"])
        sms_body = None
        if tx["sms_id"]:
            sms_body = await conn.fetchval("SELECT body FROM sms_inbox WHERE id=$1", tx["sms_id"])
    who = str(tx["user_id"]) + (f" (@{username})" if username else "")
    lines = [
        f"🆔 {tx['transaction_id']}",
        f"الحالة: {STATUS_LABELS.get(tx['status'], tx['status'])} | {fmt_dt(tx['created_at'])}",
        f"👤 العميل: {who}",
        f"📦 {TYPE_LABELS.get(tx['type'], tx['type'])} {tx['plan'] or (scope_label(tx['model']) if tx['model'] else '')}",
        f"💵 ${float(tx['amount_usd'] or 0):g} = {float(tx['amount_yer'] or 0):,.0f} ريال"
        + (" (بخصم الدعوة)" if tx["discount_applied"] else ""),
        f"📧 الإيميل: {tx['email'] or '-'}",
        f"🧾 المودع: {tx['sender_name']} | هاتف: {tx['phone']} | عملية: {tx['tx_number']}",
    ]
    if tx["review_reason"]:
        lines.append(f"⚠️ سبب المراجعة: {REVIEW_REASONS.get(tx['review_reason'], tx['review_reason'])}")
    if tx["delivered_value"]:
        label = "🔑 المفتاح" if tx["type"] == "external_api" else "📧 المُسلَّم"
        lines.append(f"{label}: {tx['delivered_value']}")
        if tx["type"] == "external_api":
            lines.append(f"حالة المفتاح: {tx['key_status'] or 'active'}")
    elif tx["pending_value"] and tx["status"] == "paid":
        lines.append(f"📧 إيميل بانتظار الإرسال للعميل: {tx['pending_value']}")
    if sms_body:
        lines.append(f"\n📩 رسالة التحويل المرتبطة:\n{sms_body[:500]}")
    markup = None
    if tx["status"] in ("pending", "review"):
        markup = review_kb(tx["transaction_id"])
    elif tx["status"] == "failed":
        markup = retry_kb(tx["transaction_id"])
    elif tx["type"] == "external_api" and tx["delivered_value"]:
        markup = key_kb(tx["transaction_id"])
    await reply_long(update.message, "\n".join(lines), reply_markup=markup)


@admin_only
async def sales_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    sold = "status IN ('paid','delivered','failed')"
    async with pool.acquire() as conn:
        by_type = await conn.fetch(
            f"SELECT type, count(*) AS n, COALESCE(sum(amount_usd),0) AS usd, COALESCE(sum(amount_yer),0) AS yer "
            f"FROM transactions WHERE {sold} GROUP BY type ORDER BY type"
        )
        by_status = await conn.fetch("SELECT status, count(*) AS n FROM transactions GROUP BY status")
        day = await conn.fetchrow(
            f"SELECT count(*) AS n, COALESCE(sum(amount_usd),0) AS usd, COALESCE(sum(amount_yer),0) AS yer "
            f"FROM transactions WHERE {sold} AND created_at > now() - interval '24 hours'"
        )
        keys = await conn.fetchrow(
            "SELECT count(*) AS n, count(*) FILTER (WHERE key_status='blocked') AS b, "
            "count(*) FILTER (WHERE key_status='deleted') AS d FROM transactions "
            "WHERE type='external_api' AND delivered_value IS NOT NULL"
        )
    lines = ["📈 ملخص المبيعات (الطلبات المدفوعة)", ""]
    tot_n = tot_usd = tot_yer = 0
    for r in by_type:
        lines.append(f"• {TYPE_LABELS.get(r['type'], r['type'])}: {r['n']} طلب | ${r['usd']:,.2f} | {r['yer']:,.0f} ريال")
        tot_n += r["n"]
        tot_usd += r["usd"]
        tot_yer += r["yer"]
    lines.append(f"\n💰 الإجمالي: {tot_n} طلب | ${tot_usd:,.2f} | {tot_yer:,.0f} ريال")
    lines.append(f"🕐 آخر 24 ساعة: {day['n']} طلب | ${day['usd']:,.2f} | {day['yer']:,.0f} ريال")
    lines.append(f"\n🔑 المفاتيح المباعة: {keys['n']} (موقوف {keys['b']} | محذوف {keys['d']})")
    lines.append("\nالطلبات حسب الحالة:")
    for r in by_status:
        lines.append(f"• {STATUS_LABELS.get(r['status'], r['status'])}: {r['n']}")
    await update.message.reply_text("\n".join(lines))


@admin_only
async def sms_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    n = 5
    if context.args and ascii_digits(context.args[0]).isdigit():
        n = max(1, min(int(ascii_digits(context.args[0])), 20))
    async with pool.acquire() as conn:
        total = await conn.fetchval("SELECT count(*) FROM sms_inbox")
        rows = await conn.fetch("SELECT * FROM sms_inbox ORDER BY id DESC LIMIT $1", n)
    lines = [f"📩 الرسائل المستلمة: {total} (آخر {len(rows)})", ""]
    for r in rows:
        lines.append(
            f"#{r['id']} | {fmt_dt(r['created_at'])} | {'مستخدمة' if r['used'] else 'غير مستخدمة'} | {r['sender'] or '-'}"
        )
        lines.append((r["body"] or "")[:300])
        lines.append("")
    await reply_long(update.message, "\n".join(lines))


# =====================================================================
#  مفاتيح API المباعة (إدارة مباشرة دون الرجوع إلى LiteLLM)
# =====================================================================
def key_kb(tx_key):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("⛔ إيقاف", callback_data=f"adm_kblock|{tx_key}"),
            InlineKeyboardButton("▶️ تفعيل", callback_data=f"adm_kunblock|{tx_key}"),
        ],
        [InlineKeyboardButton("🗑️ حذف نهائي", callback_data=f"adm_kdel|{tx_key}")],
    ])


def key_money(info):
    spend = float(info.get("spend") or 0)
    max_budget = info.get("max_budget")
    if max_budget is None:
        return f"🔥 المستهلك: ${spend:.4f} | ♾️ بدون حد"
    total = float(max_budget)
    return f"💰 ${total:.2f} | 🔥 ${spend:.4f} | ✅ المتبقي ${max(total - spend, 0):.4f}"


def key_state(r, info):
    if (r["key_status"] or "active") == "deleted":
        return "🗑️ محذوف"
    if isinstance(info, Exception) or info is None:
        return "⚠️ تعذر جلب الحالة من LiteLLM"
    return "⛔ موقوف" if info.get("blocked") else "✅ نشط"


async def key_action(tx, verb):
    key = tx["delivered_value"]
    if verb == "block":
        await litellm_post("/key/block", {"key": key})
        status = "blocked"
    elif verb == "unblock":
        await litellm_post("/key/unblock", {"key": key})
        status = "active"
    else:
        await litellm_post("/key/delete", {"keys": [key]})
        status = "deleted"
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE transactions SET key_status=$2 WHERE transaction_id=$1", tx["transaction_id"], status
        )


KEY_VERB_DONE = {"block": "⛔ تم إيقاف المفتاح", "unblock": "▶️ تمت إعادة تفعيل المفتاح", "delete": "🗑️ تم حذف المفتاح"}


@admin_only
async def keys_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not litellm_ready():
        await update.message.reply_text("LiteLLM غير مضبوط.")
        return
    page, user_filter = 1, None
    for a in context.args or []:
        a = ascii_digits(a)
        if a.isdigit():
            if len(a) <= 4:
                page = max(1, int(a))
            else:
                user_filter = int(a)
    per = 8
    cond = "t.type='external_api' AND t.delivered_value IS NOT NULL"
    params = []
    if user_filter:
        cond += " AND t.user_id=$1"
        params = [user_filter]
    async with pool.acquire() as conn:
        total = await conn.fetchval(f"SELECT count(*) FROM transactions t WHERE {cond}", *params)
        rows = await conn.fetch(
            f"SELECT t.*, u.username FROM transactions t LEFT JOIN users u ON u.user_id=t.user_id "
            f"WHERE {cond} ORDER BY t.created_at DESC LIMIT {per} OFFSET {(page - 1) * per}",
            *params,
        )
    sem = asyncio.Semaphore(5)

    async def info_for(r):
        if (r["key_status"] or "active") == "deleted":
            return None
        async with sem:
            return await litellm_key_info(r["delivered_value"])

    infos = await asyncio.gather(*[info_for(r) for r in rows], return_exceptions=True)
    pages = max(1, (total + per - 1) // per)
    lines = [f"🔑 المفاتيح المباعة — الإجمالي {total} — صفحة {page}/{pages}", ""]
    if not rows:
        lines.append("لا توجد مفاتيح.")
    for r, info in zip(rows, infos):
        who = str(r["user_id"]) + (f" (@{r['username']})" if r.get("username") else "")
        lines.append(f"🔑 {r['transaction_id'][:8]} | {key_state(r, info)} | {fmt_dt(r['created_at'])}")
        lines.append(f"👤 {who} | 🤖 {scope_label(r['model'] or 'all')} | دفع ${float(r['amount_usd'] or 0):g}")
        if isinstance(info, dict):
            lines.append(key_money(info))
        lines.append("")
    lines.append("التفاصيل والتحكم: /key المعرّف | /keys [صفحة] أو /keys رقم_العميل")
    await reply_long(update.message, "\n".join(lines))


async def _key_target(update, context):
    tx = await find_tx(context.args[0] if context.args else "")
    if not tx or tx["type"] != "external_api" or not tx["delivered_value"]:
        await update.message.reply_text("لم أجد مفتاحاً بهذا المعرّف. استخدم /keys لمعرفة المعرّفات.")
        return None
    return tx


@admin_only
async def key_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tx = await _key_target(update, context)
    if not tx:
        return
    info = None
    if (tx["key_status"] or "active") != "deleted":
        try:
            info = await litellm_key_info(tx["delivered_value"])
        except Exception as e:
            info = e
    async with pool.acquire() as conn:
        username = await conn.fetchval("SELECT username FROM users WHERE user_id=$1", tx["user_id"])
    who = str(tx["user_id"]) + (f" (@{username})" if username else "")
    lines = [
        f"🔑 {tx['transaction_id']}",
        f"الحالة: {key_state(tx, info)} | {fmt_dt(tx['created_at'])}",
        f"👤 العميل: {who}",
        f"🤖 النماذج: {scope_label(tx['model'] or 'all')}",
        f"💵 دفع: ${float(tx['amount_usd'] or 0):g} = {float(tx['amount_yer'] or 0):,.0f} ريال",
        f"🧾 {tx['sender_name']} | {tx['phone']} | عملية: {tx['tx_number']}",
        f"🔗 {litellm_public_url()}/v1",
        f"🗝️ {tx['delivered_value']}",
    ]
    if isinstance(info, dict):
        lines.append(key_money(info))
        lines.append(
            f"🪙 كما يراه العميل: المتبقي {fmt_credits(max(float(info.get('max_budget') or 0) - float(info.get('spend') or 0), 0))} كريدت"
            if info.get("max_budget") is not None else "🪙 بدون حد للرصيد"
        )
    elif isinstance(info, Exception):
        lines.append(f"⚠️ {str(info)[:150]}")
    await update.message.reply_text("\n".join(lines), reply_markup=key_kb(tx["transaction_id"]))


async def _run_key_cmd(update, context, verb):
    tx = await _key_target(update, context)
    if not tx:
        return
    if verb == "delete":
        await update.message.reply_text(
            f"⚠️ هل تريد حذف المفتاح {tx['transaction_id'][:8]} نهائياً من LiteLLM؟",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ نعم، احذف", callback_data=f"adm_kdelok|{tx['transaction_id']}")
            ]]),
        )
        return
    try:
        await key_action(tx, verb)
    except Exception as e:
        await update.message.reply_text(f"❌ فشل التنفيذ: {str(e)[:300]}")
        return
    await update.message.reply_text(f"{KEY_VERB_DONE[verb]} {tx['transaction_id'][:8]}")


@admin_only
async def blockkey_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _run_key_cmd(update, context, "block")


@admin_only
async def unblockkey_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _run_key_cmd(update, context, "unblock")


@admin_only
async def delkey_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _run_key_cmd(update, context, "delete")


# =====================================================================
#  إدارة النماذج
# =====================================================================
@admin_only
async def models_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        models = await get_litellm_models(force=True)
    except Exception as e:
        await update.message.reply_text(f"❌ تعذر جلب النماذج: {str(e)[:250]}")
        return
    extra, hidden = await load_model_settings()
    lines = [f"🤖 النماذج المعروضة للعملاء: {len(models)}", "", "المصادر في LiteLLM:"]
    for path, res in _models_cache["sources"].items():
        lines.append(f"• {path}: {res}")
    if _models_cache["wildcards"]:
        lines.append(
            "\n⚠️ نماذج Wildcard لا يمكن عدّها تلقائياً (أضف ما تريد منها بـ /addmodel):\n"
            + ", ".join(_models_cache["wildcards"][:20])
        )
    if extra:
        lines.append("\n➕ مضافة يدوياً: " + ", ".join(extra))
    if hidden:
        lines.append("\n🙈 مخفية: " + ", ".join(hidden))
    lines.append("\nالقائمة:\n" + "\n".join(models))
    await reply_long(update.message, "\n".join(lines))


async def _model_setting(update, context, kind):
    name = " ".join(context.args or []).strip()
    if not name:
        await update.message.reply_text("اكتب اسم النموذج بعد الأمر.")
        return
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO model_settings (name, kind) VALUES ($1, $2) ON CONFLICT DO NOTHING", name, kind
        )
    _models_cache["t"] = 0.0
    await update.message.reply_text(
        ("➕ تمت إضافة النموذج: " if kind == "extra" else "🙈 تم إخفاء النموذج: ") + name
    )


@admin_only
async def addmodel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _model_setting(update, context, "extra")


@admin_only
async def hidemodel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _model_setting(update, context, "hidden")


@admin_only
async def delmodel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = " ".join(context.args or []).strip()
    if not name:
        await update.message.reply_text("اكتب اسم النموذج بعد الأمر.")
        return
    async with pool.acquire() as conn:
        res = await conn.execute("DELETE FROM model_settings WHERE lower(name)=lower($1)", name)
    _models_cache["t"] = 0.0
    if res.endswith(" 0"):
        await update.message.reply_text("لا يوجد إعداد بهذا الاسم (الأسماء القادمة من LiteLLM لا تُحذف من هنا).")
    else:
        await update.message.reply_text(f"✅ تم إلغاء الإعداد اليدوي للنموذج: {name}")


# =====================================================================
#  التشخيص
# =====================================================================
async def version_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"نسخة البوت: {BOT_VERSION}")


@admin_only
async def diag_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lines = [f"🩺 تشخيص البوت (النسخة {BOT_VERSION})", ""]
    lines.append("LiteLLM URL: " + (f"✅ {litellm_url()}" if litellm_url() else "❌ غير مضبوط"))
    lines.append("LITELLM_MASTER_KEY: " + ("✅ مضبوط" if LITELLM_MASTER_KEY else "❌ غير مضبوط"))
    lines.append("SMS_WEBHOOK_SECRET: " + ("✅ مضبوط" if SMS_SECRET else "❌ غير مضبوط"))
    lines.append(f"وضع الصيانة: {'⛔ مفعّل' if cfg('maintenance') else '✅ معطّل'}")
    lines.append(f"سعر الصرف: {cfg('exchange_rate'):g} | الكريدت لكل 1$: {cfg('credits_per_usd'):,.0f}")
    if litellm_ready():
        try:
            models = await get_litellm_models(force=True)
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
    lines.append(sms_stats_text())
    if last:
        lines.append(f"آخر رسالة: {fmt_dt(last['created_at'])} (مستخدمة: {'نعم' if last['used'] else 'لا'})")
        lines.append(last["body"][:150])
    else:
        lines.append("لم تصل أي رسالة SMS بعد")
    lines.append("")
    lines.append(f"⏳ طلبات قيد التحقق: {len(pend)}")

    def mark(ok):
        return "✅" if ok else "❌"

    for tx in pend:
        lines.append(
            f"\n🆔 {tx['transaction_id'][:8]} | المطلوب {tx['amount_yer']:,.0f} ريال | "
            f"{tx['sender_name']} | {tx['phone']} | عملية {tx['tx_number']}"
        )
        if last:
            f = evaluate_flags(last["body"], tx)
            lines.append(
                f"مقارنة مع آخر رسالة: رقم العملية {mark(f['ref'])} | المبلغ {mark(f['amount'])} | "
                f"الهاتف {mark(f['phone'])} | الاسم {mark(f['name'])} ← {evaluate(last['body'], tx)}"
            )
            lines.append(f"المبالغ في الرسالة: {f['sms_amounts']}")
    await reply_long(update.message, "\n".join(lines))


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
                    "ON CONFLICT (user_id) DO UPDATE SET username = EXCLUDED.username",
                    user.id, user.username, referred_by,
                )
        except Exception as e:
            logger.error(f"start db error: {e}")

    welcome_text = (
        cfg("welcome_text")
        .replace("{name}", user.first_name or "")
        .replace("{discount}", f"{cfg('discount_percent'):g}")
    )
    keyboard = [
        [InlineKeyboardButton("🛍️ شراء مفتاح API ورصيد ذكاء اصطناعي خارجي", callback_data="buy_api_menu")],
        [InlineKeyboardButton("🗓️ شراء اشتراك شهري للتطبيقات", callback_data="buy_sub_menu")],
        [InlineKeyboardButton("📊 سجل الاستهلاك والرصيد الحالي", callback_data="check_usage")],
        [InlineKeyboardButton(f"🎁 رابط الدعوة وخصم {cfg('discount_percent'):g}%", callback_data="ref_link")],
        [InlineKeyboardButton("📞 التواصل والدعم الفني", callback_data="support")],
    ]
    markup = InlineKeyboardMarkup(keyboard)

    if update.message:
        await update.message.reply_text(welcome_text, reply_markup=markup)
    elif update.callback_query:
        try:
            await update.callback_query.message.edit_text(welcome_text, reply_markup=markup)
        except BadRequest as e:
            if "not modified" not in str(e).lower():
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

    if cfg("maintenance") and data.startswith(BUY_PREFIXES):
        await safe_answer(query, cfg("maintenance_text")[:190], show_alert=True)
        return

    if not data.startswith("subplan_"):  # subplan_ يرد على الضغطة بنفسه (قد يعرض تنبيهاً)
        await safe_answer(query)

    if data == "buy_api_menu":
        await safe_edit(
            query,
            "🛍️ *قسم شراء مفاتيح الـ API وحسابات المنصة:*\n\nاختر نوع الخدمة التي تريدها:",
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
        state = user_states.setdefault(user_id, {"action": "external_api"})
        state.pop("step", None)
        await show_models(query, user_id, page)

    elif data.startswith("mflt_"):
        key = data[5:]
        state = user_states.setdefault(user_id, {"action": "external_api"})
        state.pop("step", None)
        if key in MODEL_TYPES:
            state["mfilter"] = ("type", key)
        elif key in FAMILY_LABELS:
            state["mfilter"] = ("fam", key)
        else:
            state["mfilter"] = None
        await show_models(query, user_id, 0)

    elif data == "msearch":
        state = user_states.setdefault(user_id, {"action": "external_api"})
        state["step"] = "model_search"
        await safe_edit(
            query,
            "🔍 اكتب اسم الشركة أو النموذج (مثال: claude أو gemini أو flux أو sonnet):",
            [back_button("mpg_0", "🔙 العودة للقائمة")],
            parse_mode=None,
        )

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
            if scope.startswith("tf:"):
                tkey, _, bkey = scope[3:].partition(":")
                if tkey not in MODEL_TYPES or bkey not in BRAND_LABELS:
                    return
            elif scope.startswith("t:"):
                if scope[2:] not in MODEL_TYPES:
                    return
            elif scope not in SCOPE_LABELS:
                return
        user_states[user_id] = {"action": "external_api", "model": scope}
        await safe_edit(
            query,
            f"💵 *اختر رصيد الشحن المطلوب للمفتاح:*\n"
            f"💡 *ملاحظة هامة:* سعر الصرف الحالي `1$ = {cfg('exchange_rate'):g} ريال يمني`\n"
            f"🪙 كل 1$ = `{credits_per_usd():,.0f}` كريدت\n\n"
            "اختر المبلغ بالدولار أدناه:",
            amounts_keyboard("api_external"),
        )

    elif data == "api_website":
        user_states[user_id] = {"action": "website_account"}
        await safe_edit(
            query,
            f"💵 *اختر رصيد الشحن لحسابك في الموقع:*\n"
            f"💡 *ملاحظة هامة:* سعر الصرف الحالي `1$ = {cfg('exchange_rate'):g} ريال يمني`\n"
            f"🪙 كل 1$ = `{credits_per_usd():,.0f}` كريدت",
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
        try:
            usd = float(data.split("_", 1)[1])
        except ValueError:
            return
        if usd not in {float(a) for a in amounts_list()}:
            await safe_edit(query, "هذا المبلغ لم يعد متاحاً، اضغط /start للبدء من جديد.", parse_mode=None)
            return
        list_yer = usd * cfg("exchange_rate")
        has_discount = await reward_available(user_id)
        yer = discounted(list_yer) if has_discount else list_yer
        state["usd_amount"], state["yer_amount"] = usd, yer
        state["list_yer"], state["discount"] = list_yer, has_discount

        if state["action"] == "external_api":
            state["step"] = "waiting_payment_info"
            await safe_edit(
                query,
                payment_text(
                    usd, yer, f"مفتاح API ({scope_label(state['model'])})", has_discount, list_yer, credits=True
                ),
            )
        else:
            state["step"] = "email"
            disc_line = (
                f"🎁 بعد خصم الدعوة {cfg('discount_percent'):g}%: *{yer:,.0f} ريال يمني*\n" if has_discount else ""
            )
            await safe_edit(
                query,
                f"💳 *ملخص الطلب:*\n"
                f"🔹 المبلغ: *${usd:g}* (يعادل: *{list_yer:,.0f} ريال يمني*)\n{disc_line}"
                f"🪙 رصيدك: *{paid_credits(usd):,.0f} كريدت*\n\n"
                f"📧 من فضلك أرسل *البريد الإلكتروني* الذي تريد تسجيله في الموقع:",
            )

    elif data == "buy_sub_menu":
        cats = await get_categories()
        rows = [[InlineKeyboardButton(c["title"], callback_data=f"sub_app_{c['id']}")] for c in cats]
        rows.append(back_button())
        text = "🗓️ *اختر التطبيق المراد الاشتراك به شهرياً:*" if cats else "لا توجد اشتراكات متاحة حالياً."
        await safe_edit(query, text, rows, parse_mode="Markdown" if cats else None)

    elif data.startswith("sub_app_"):
        cat = data[len("sub_app_"):]
        async with pool.acquire() as conn:
            cat_title = await conn.fetchval("SELECT title FROM sub_categories WHERE id=$1", cat)
        if not cat_title:
            return
        plans = await get_plans(cat)
        rows = [
            [InlineKeyboardButton(
                f"{p['name']} — ${p['price']:g}" if p["price"] else p["name"],
                callback_data=f"subplan_{p['id']}",
            )]
            for p in plans
        ]
        rows.append(back_button("buy_sub_menu", "🔙 العودة"))
        text = f"{md_escape(cat_title)}\n\n🤖 *اختر الخدمة التي تريد الاشتراك فيها:*"
        if not plans:
            text = f"{md_escape(cat_title)}\n\nلا توجد اشتراكات متاحة حالياً."
        await safe_edit(query, text, rows)

    elif data.startswith("subplan_"):
        try:
            plan_id = int(data[len("subplan_"):])
        except ValueError:
            await safe_answer(query)
            return
        async with pool.acquire() as conn:
            plan = await conn.fetchrow("SELECT id, category, name, price FROM sub_plans WHERE id=$1", plan_id)
        if not plan:
            await safe_answer(query, "هذا الاشتراك لم يعد موجوداً", show_alert=True)
            return
        if not plan["price"]:
            await safe_answer(query, "هذا الاشتراك غير متاح حالياً", show_alert=True)
            return
        await safe_answer(query)
        price = float(plan["price"])
        list_yer = price * cfg("exchange_rate")
        has_discount = await reward_available(user_id)
        yer = discounted(list_yer) if has_discount else list_yer
        user_states[user_id] = {
            "action": "monthly_sub", "app": plan["category"], "plan": plan["name"],
            "usd_amount": price, "yer_amount": yer, "list_yer": list_yer,
            "discount": has_discount, "step": "waiting_payment_info",
        }
        await safe_edit(
            query, payment_text(price, yer, f"اشتراك شهري: {plan['name']}", has_discount, list_yer)
        )

    elif data == "howto":
        try:
            await query.message.reply_text(HOWTO_TEXT)  # رسالة جديدة كي يبقى المفتاح ظاهراً أعلاها
        except Exception as e:
            logger.warning(f"howto send failed: {e}")

    elif data == "check_usage":
        async with pool.acquire() as conn:
            balance = await conn.fetchval("SELECT balance FROM users WHERE user_id = $1", user_id)
            rows = await conn.fetch(
                "SELECT model, delivered_value FROM transactions WHERE user_id=$1 "
                "AND type='external_api' AND status='delivered' AND delivered_value IS NOT NULL "
                "AND COALESCE(key_status,'active') <> 'deleted' "
                "ORDER BY created_at DESC LIMIT 10",
                user_id,
            )
        lines = ["📊 *استهلاكك ورصيدك*"]
        if rows and litellm_ready():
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
                blocked = "\n⛔ المفتاح موقوف، تواصل مع الدعم" if info.get("blocked") else ""
                spend = float(info.get("spend") or 0)
                max_budget = info.get("max_budget")
                if max_budget is None:
                    lines.append(
                        f"\n🔑 `{masked}` ({label})\n🔥 المستهلك: {fmt_credits(spend)} كريدت\n♾️ بدون حد للرصيد{blocked}"
                    )
                else:
                    total = float(max_budget)
                    left = max(total - spend, 0.0)
                    lines.append(
                        f"\n🔑 `{masked}` ({label})\n"
                        f"🪙 الرصيد الكلي: {fmt_credits(total)} كريدت\n"
                        f"🔥 المستهلك: {fmt_credits(spend)} كريدت\n"
                        f"✅ المتبقي: {fmt_credits(left)} كريدت{blocked}"
                    )
        else:
            lines.append("\nلا توجد مفاتيح API مشتراة بعد.")
        if balance:
            lines.append(f"\n🪙 رصيد حسابك في الموقع: {paid_credits(balance):,.0f} كريدت")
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
            f"🎁 *رابط الدعوة:*\n`{ref_link}`\n\n"
            f"عندما يدخل أول شخص عبر رابطك ويشتري، تحصل على خصم {cfg('discount_percent'):g}% "
            f"على طلبك القادم (مرة واحدة فقط).\n\n{status_line}",
            [back_button()],
        )

    elif data == "support":
        await safe_edit(query, f"📞 الدعم الفني: {cfg('support_username')}", [back_button()], parse_mode=None)

    elif data == "back_to_start":
        user_states.pop(user_id, None)
        await start(update, context)


async def user_recheck(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    tx_key = query.data.split("|", 1)[1]
    async with pool.acquire() as conn:
        tx = await conn.fetchrow("SELECT user_id, status FROM transactions WHERE transaction_id=$1", tx_key)
    if not tx or tx["user_id"] != query.from_user.id:
        await safe_answer(query, "الطلب غير موجود", show_alert=True)
        return
    if tx["status"] in ("paid", "delivered", "failed"):
        await safe_answer(query, "✅ تم تأكيد طلبك مسبقاً", show_alert=True)
        return
    if tx["status"] == "review":
        await safe_answer(query, "🔎 طلبك قيد المراجعة من الإدارة", show_alert=True)
        return
    if tx["status"] == "rejected":
        await safe_answer(query, "❌ تم رفض هذا الطلب", show_alert=True)
        return
    res = await try_match_tx(context.bot, tx_key)
    if res == "matched":
        await safe_answer(query, "✅ تم التحقق من التحويل", show_alert=True)
    elif res == "review":
        await safe_answer(query, "🔎 طلبك قيد المراجعة من الإدارة", show_alert=True)
    else:
        await safe_answer(query, "⏳ لم تصل رسالة التحويل بعد، حاول بعد دقائق", show_alert=True)


# =====================================================================
#  أزرار الإدارة
# =====================================================================
async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.message.chat.id != ADMIN_GROUP_ID:
        await safe_answer(query, "غير مصرح", show_alert=True)
        return

    if "|" not in query.data:
        await safe_answer(query)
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
            await safe_answer(query, "تمت معالجة هذا الطلب سابقاً", show_alert=True)
            return
        await safe_answer(query, "جاري التنفيذ")
        await mark(f"✅ تم التأكيد يدوياً بواسطة {query.from_user.full_name}")
        await consume_sms_for(tx)
        await run_fulfill(bot, tx)

    elif action == "adm_no":
        async with pool.acquire() as conn:
            tx = await conn.fetchrow(
                "UPDATE transactions SET status='rejected' WHERE transaction_id=$1 "
                "AND status IN ('pending','review','failed') RETURNING *",
                tx_key,
            )
        if not tx:
            await safe_answer(query, "تمت معالجة هذا الطلب سابقاً", show_alert=True)
            return
        await safe_answer(query, "تم الرفض")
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
            await safe_answer(query, "الطلب غير جاهز أو تم تسليمه", show_alert=True)
            return
        admin_states[query.from_user.id] = tx_key
        await safe_answer(query)
        await query.message.reply_text(
            f"✉️ {query.from_user.full_name}: أرسل الآن إيميل الاشتراك للطلب {tx_key[:8]} في رسالة واحدة."
        )

    elif action == "adm_send":
        # الإيميل يبقى في pending_value حتى الضغط على (موافق)، ثم ينتقل إلى delivered_value
        async with pool.acquire() as conn:
            tx = await conn.fetchrow(
                "UPDATE transactions SET status='delivered', delivered_value=pending_value "
                "WHERE transaction_id=$1 AND status='paid' AND pending_value IS NOT NULL RETURNING *",
                tx_key,
            )
        if not tx:
            await safe_answer(query, "لا يوجد إيميل أو تم التسليم مسبقاً", show_alert=True)
            return
        await safe_answer(query, "تم الإرسال")
        sent = await notify_user(
            bot, tx["user_id"],
            f"🎉 *تم تجهيز اشتراكك ({md_escape(tx['plan'])})!*\n\n"
            f"📧 *الإيميل:* `{tx['delivered_value']}`\n\n"
            "استخدم هذا الإيميل لتسجيل الدخول/التفعيل. للمساعدة تواصل مع الدعم الفني.",
        )
        await mark("✅ تم إرسال الإيميل للعميل" if sent else "⚠️ تعذر إرسال الرسالة للعميل، أرسله يدوياً")

    elif action in ("adm_kblock", "adm_kunblock", "adm_kdel", "adm_kdelok"):
        async with pool.acquire() as conn:
            tx = await conn.fetchrow("SELECT * FROM transactions WHERE transaction_id=$1", tx_key)
        if not tx or tx["type"] != "external_api" or not tx["delivered_value"]:
            await safe_answer(query, "المفتاح غير موجود", show_alert=True)
            return
        if action == "adm_kdel":
            await safe_answer(query)
            await query.message.reply_text(
                f"⚠️ هل تريد حذف المفتاح {tx_key[:8]} نهائياً من LiteLLM؟",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("✅ نعم، احذف", callback_data=f"adm_kdelok|{tx_key}")
                ]]),
            )
            return
        verb = {"adm_kblock": "block", "adm_kunblock": "unblock", "adm_kdelok": "delete"}[action]
        try:
            await key_action(tx, verb)
        except Exception as e:
            await safe_answer(query, f"فشل: {str(e)[:150]}", show_alert=True)
            return
        await safe_answer(query, "تم")
        await query.message.reply_text(
            f"{KEY_VERB_DONE[verb]} {tx_key[:8]} (بواسطة {query.from_user.full_name})"
        )

    else:
        await safe_answer(query)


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
    # يُحفظ مؤقتاً في pending_value، ولا يصبح مُسلَّماً إلا بعد زر (موافق)
    async with pool.acquire() as conn:
        ok = await conn.fetchval(
            "UPDATE transactions SET pending_value=$2 WHERE transaction_id=$1 AND status='paid' "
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


async def is_repeat_order(conn, user_id, phone, sender_name, amount_yer):
    """نفس السعر + نفس الاسم + نفس الرقم مرتين متتاليتين؟ (آخر طلب غير مرفوض لنفس العميل/الهاتف)"""
    last = await conn.fetchrow(
        "SELECT amount_yer, sender_name, phone FROM transactions "
        "WHERE (user_id=$1 OR phone=$2) AND status <> 'rejected' "
        "ORDER BY created_at DESC LIMIT 1",
        user_id, phone,
    )
    if not last:
        return False
    return (
        abs(float(last["amount_yer"] or 0) - float(amount_yer)) < 0.5
        and norm_text(last["sender_name"]) == norm_text(sender_name)
        and (last["phone"] or "")[-9:] == phone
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

    if step == "model_search":
        state["mfilter"] = ("q", text[:40])
        state.pop("step", None)
        res = await render_models(user_id, 0)
        if res is None:
            await update.message.reply_text("تعذر جلب النماذج حالياً، اضغط /start وحاول مجدداً.")
            return
        try:
            await update.message.reply_text(
                res[0], reply_markup=InlineKeyboardMarkup(res[1]), parse_mode="Markdown"
            )
        except BadRequest:
            await update.message.reply_text(res[0], reply_markup=InlineKeyboardMarkup(res[1]))

    elif step == "email":
        if not EMAIL_RE.match(text):
            await update.message.reply_text("❌ البريد الإلكتروني غير صحيح، أعد إرساله.")
            return
        state["email"] = text
        state["step"] = "waiting_payment_info"
        payload = payment_text(
            state["usd_amount"], state["yer_amount"], "حساب في موقع Yemen AI",
            state.get("discount", False), state.get("list_yer"), credits=True,
        )
        try:
            await update.message.reply_text(payload, parse_mode="Markdown")
        except BadRequest:
            await update.message.reply_text(payload)

    elif step == "waiting_payment_info":
        parts = [p.strip() for p in re.split(r"[،,\n]", text) if p.strip()]
        if len(parts) < 3:
            await update.message.reply_text(
                "❌ الصيغة غير صحيحة. أرسل ثلاثة أسطر في رسالة واحدة:\nاسم المودع\nرقم المودع\nرقم عملية التحويل"
            )
            return
        sender_name, phone_raw = parts[0], parts[1]
        tx_number = re.sub(r"\s+", "", ascii_digits(parts[-1]))
        phone = only_digits(phone_raw)[-9:]
        if len(phone) < 9:
            await update.message.reply_text("❌ رقم الهاتف غير صحيح (يجب أن يكون 9 أرقام على الأقل).")
            return
        if len(tx_number) < 5:
            await update.message.reply_text("❌ رقم عملية التحويل غير صحيح.")
            return

        tx_norm = tx_number.lower()
        tx_key = uuid.uuid4().hex

        async with pool.acquire() as conn:
            existing = await conn.fetchrow(
                "SELECT transaction_id, user_id, status FROM transactions "
                "WHERE tx_norm=$1 AND status <> 'rejected' LIMIT 1",
                tx_norm,
            )
            repeat = False
            if not existing:
                repeat = await is_repeat_order(conn, user_id, phone, sender_name, state["yer_amount"])

        if existing:
            if existing["user_id"] == user_id:
                await update.message.reply_text("ℹ️ هذا الطلب مُسجَّل لديك مسبقاً وجارٍ التحقق منه.")
            else:
                await update.message.reply_text(
                    "❌ رقم العملية هذا تم استخدامه مسبقاً! تأكد من الرقم، أو تواصل مع الدعم الفني.",
                )
                await notify_admin(
                    context.bot,
                    f"🚨 محاولة استخدام رقم عملية مسجّل لعميل آخر\n\n"
                    f"المحاول: {user_id} (@{user.username or '-'})\n"
                    f"الاسم: {sender_name} | هاتف: {phone} | عملية: {tx_number}\n"
                    f"الطلب الأصلي: {existing['transaction_id'][:8]} للعميل {existing['user_id']} "
                    f"({STATUS_LABELS.get(existing['status'], existing['status'])})\n"
                    f"إن كان الأصلي مزوّراً فارفضه بـ /order {existing['transaction_id'][:8]}",
                )
            return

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

        status = "review" if repeat else "pending"
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO transactions (transaction_id, user_id, amount_yer, amount_usd, type, "
                    "status, payment_info, email, model, plan, phone, sender_name, tx_number, "
                    "discount_applied, tx_norm, review_reason) "
                    "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)",
                    tx_key, user_id, state["yer_amount"], state["usd_amount"], state["action"],
                    status, text, state.get("email"), state.get("model"), state.get("plan"),
                    phone, sender_name, tx_number, discount_used, tx_norm,
                    "repeat" if repeat else None,
                )
        except asyncpg.UniqueViolationError:
            if discount_used:
                async with pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE users SET ref_reward='available' WHERE user_id=$1 AND ref_reward='used'",
                        user_id,
                    )
            await update.message.reply_text(
                "❌ رقم العملية هذا تم استخدامه مسبقاً! لا يمكن تكرار العمليات."
            )
            return

        user_states.pop(user_id, None)

        if repeat:
            async with pool.acquire() as conn:
                tx = await conn.fetchrow("SELECT * FROM transactions WHERE transaction_id=$1", tx_key)
            await announce_review(context.bot, tx, "repeat")
            return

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
    await setup_admin_menu(app.bot)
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
    err = context.error
    if isinstance(err, NetworkError):  # TimedOut وغيره: مشكلة شبكة مؤقتة، لا حاجة لطباعة تتبع طويل
        logger.warning(f"Telegram network error: {err}")
        return
    logger.error("Unhandled error", exc_info=err)


def main():
    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .connect_timeout(20)
        .read_timeout(30)
        .write_timeout(30)
        .pool_timeout(30)
        .connection_pool_size(32)
        .get_updates_connect_timeout(20)
        .get_updates_read_timeout(40)
        .get_updates_write_timeout(30)
        .get_updates_pool_timeout(30)
        .concurrent_updates(True)
        .post_init(on_startup)
        .post_shutdown(on_shutdown)
        .build()
    )
    commands = {
        "start": start,
        "id": chat_id,
        "version": version_cmd,
        "admin": admin_help_cmd,
        "settings": settings_cmd,
        "set": set_cmd,
        "resetset": resetset_cmd,
        "cats": cats_cmd,
        "addcat": addcat_cmd,
        "editcat": editcat_cmd,
        "delcat": delcat_cmd,
        "prices": prices_cmd,
        "setprice": setprice_cmd,
        "addplan": addplan_cmd,
        "editplan": editplan_cmd,
        "moveplan": moveplan_cmd,
        "delplan": delplan_cmd,
        "orders": orders_cmd,
        "order": order_cmd,
        "sales": sales_cmd,
        "sms": sms_cmd,
        "keys": keys_cmd,
        "key": key_cmd,
        "blockkey": blockkey_cmd,
        "unblockkey": unblockkey_cmd,
        "delkey": delkey_cmd,
        "models": models_cmd,
        "addmodel": addmodel_cmd,
        "hidemodel": hidemodel_cmd,
        "delmodel": delmodel_cmd,
        "diag": diag_cmd,
        "help": admin_help_cmd,
        "webhook": webhook_cmd,
    }
    for name, fn in commands.items():
        app.add_handler(CommandHandler(name, fn))
    # الأوامر المختصرة للإعدادات (/setrate, /setcredits, /maintenance ...)
    for key, spec in SETTING_SPECS.items():
        if spec.get("cmd"):
            app.add_handler(CommandHandler(spec["cmd"], make_setting_cmd(key)))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_messages))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photos))
    app.add_error_handler(on_error)

    try:
        import extras
        extras.setup(app, globals())
    except Exception as e:
        logger.error(f"extras failed: {e}")

    logger.info(f"Bot is running... version {BOT_VERSION}")
    app.run_polling(drop_pending_updates=True, bootstrap_retries=-1)


if __name__ == "__main__":
    main()
