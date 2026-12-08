"""
extras.py — إضافات إدارية منفصلة عن main.py (لا تعدّل الكود الأساسي)

الأوامر (من قروب الإدارة فقط):
  /dupkeys                 كشف مفاتيح LiteLLM المكررة لنفس الطلب (يعرضها فقط، لا يحذف شيئاً تلقائياً)
                           ثم زر حذف + إنذار + تأكيد ثانٍ قبل الحذف النهائي
  /persist                 حالة حفظ خطوات العميل
  /persist on | off        تشغيل/إيقاف حفظ خطوة "بانتظار بيانات التحويل" (افتراضياً: تشغيل)
  /persist clear           مسح كل الحالات المحفوظة

الربط: سطران في main.py (انظر الشرح). إذا فشلت الإضافات لأي سبب يعمل البوت كما هو.
"""
import hashlib
import json
import logging
import re
import time

import aiohttp
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    TypeHandler,
)

log = logging.getLogger("extras")

G = {}  # يُربط بـ globals() الخاصة بـ main.py (مرجع حي، فيرى pool بعد تشغيله)
_ready = False
_flag = {"v": True, "t": 0.0}
_pending = {}  # أزرار حذف المفاتيح المكررة (في الذاكرة فقط)

ALIAS_RE = re.compile(r"^tg-(\d+)-([0-9a-f]{8})-[0-9a-f]{4}$")
STATE_TTL_HOURS = 24
PERSIST_STEP = "waiting_payment_info"


def _pool():
    return G["pool"]


async def _ensure_tables():
    global _ready
    if _ready:
        return
    async with _pool().acquire() as conn:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS x_user_states ("
            "user_id BIGINT PRIMARY KEY, state TEXT NOT NULL, "
            "updated_at TIMESTAMPTZ DEFAULT now())"
        )
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS x_flags (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
    _ready = True


async def _persist_enabled():
    if time.time() - _flag["t"] < 20:
        return _flag["v"]
    await _ensure_tables()
    async with _pool().acquire() as conn:
        v = await conn.fetchval("SELECT value FROM x_flags WHERE name='persist'")
    _flag["v"] = (v != "off")
    _flag["t"] = time.time()
    return _flag["v"]


# ---------------------------------------------------------------------
#  حفظ/استرجاع خطوة العميل (عبر معالجات في مجموعات منفصلة قبل/بعد الأساسية)
# ---------------------------------------------------------------------
def _private_user(update):
    chat, user = update.effective_chat, update.effective_user
    if chat and user and chat.type == "private":
        return user.id
    return None


async def _restore_hook(update, context):
    try:
        uid = _private_user(update)
        if uid is None or uid in G["user_states"]:
            return
        if not await _persist_enabled():
            return
        async with _pool().acquire() as conn:
            raw = await conn.fetchval(
                "SELECT state FROM x_user_states WHERE user_id=$1 "
                f"AND updated_at > now() - interval '{STATE_TTL_HOURS} hours'",
                uid,
            )
        if raw:
            G["user_states"][uid] = json.loads(raw)
    except Exception as e:
        log.warning(f"restore failed: {e}")


async def _persist_hook(update, context):
    try:
        uid = _private_user(update)
        if uid is None or not await _persist_enabled():
            return
        st = G["user_states"].get(uid)
        async with _pool().acquire() as conn:
            if st and st.get("step") == PERSIST_STEP:
                clean = {k: v for k, v in st.items() if k not in ("models_list", "mfilter")}
                await conn.execute(
                    "INSERT INTO x_user_states (user_id, state) VALUES ($1, $2) "
                    "ON CONFLICT (user_id) DO UPDATE SET state=$2, updated_at=now()",
                    uid, json.dumps(clean, default=str),
                )
            else:
                await conn.execute("DELETE FROM x_user_states WHERE user_id=$1", uid)
    except Exception as e:
        log.warning(f"persist failed: {e}")


async def persist_cmd(update: Update, context):
    arg = (context.args[0].lower() if context.args else "status")
    await _ensure_tables()
    if arg in ("on", "off"):
        async with _pool().acquire() as conn:
            await conn.execute(
                "INSERT INTO x_flags (name, value) VALUES ('persist', $1) "
                "ON CONFLICT (name) DO UPDATE SET value=$1", arg,
            )
        _flag["t"] = 0.0
        await update.message.reply_text(
            "✅ تم تشغيل حفظ خطوات العميل." if arg == "on" else "⛔ تم إيقاف حفظ خطوات العميل."
        )
        return
    if arg == "clear":
        async with _pool().acquire() as conn:
            n = await conn.fetchval("WITH d AS (DELETE FROM x_user_states RETURNING 1) SELECT count(*) FROM d")
        await update.message.reply_text(f"🧹 تم مسح {n} حالة محفوظة.")
        return
    enabled = await _persist_enabled()
    async with _pool().acquire() as conn:
        n = await conn.fetchval(
            "SELECT count(*) FROM x_user_states "
            f"WHERE updated_at > now() - interval '{STATE_TTL_HOURS} hours'"
        )
    await update.message.reply_text(
        f"💾 حفظ خطوات العميل: {'مفعّل ✅' if enabled else 'موقوف ⛔'}\n"
        f"عملاء لديهم خطوة محفوظة (آخر {STATE_TTL_HOURS} ساعة): {n}\n\n"
        "/persist on | off | clear"
    )


# ---------------------------------------------------------------------
#  كشف وحذف المفاتيح المكررة
# ---------------------------------------------------------------------
def _hash_key(key):
    return hashlib.sha256(key.encode()).hexdigest()


async def _fetch_keys():
    out = []
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        for page in range(1, 21):
            async with s.get(
                f"{G['litellm_url']()}/key/list",
                params={"page": page, "size": 100, "return_full_object": "true"},
                headers=G["_litellm_headers"](),
            ) as r:
                body = await r.json(content_type=None)
                if r.status != 200 or not isinstance(body, dict):
                    raise RuntimeError(f"HTTP {r.status}: {str(body)[:200]}")
            keys = body.get("keys") or []
            if keys and not isinstance(keys[0], dict):
                raise RuntimeError("إصدار LiteLLM لا يعيد تفاصيل المفاتيح (return_full_object)")
            out.extend(keys)
            if page >= int(body.get("total_pages") or 1):
                break
    return out


async def dupkeys_cmd(update: Update, context):
    if not G["litellm_ready"]():
        await update.message.reply_text("LiteLLM غير مضبوط.")
        return
    wait = await update.message.reply_text("🔎 جاري فحص المفاتيح...")
    try:
        keys = await _fetch_keys()
    except Exception as e:
        await wait.edit_text(f"❌ تعذر جلب المفاتيح: {str(e)[:300]}")
        return

    groups = {}
    for k in keys:
        m = ALIAS_RE.match(k.get("key_alias") or "")
        if m:
            groups.setdefault((int(m.group(1)), m.group(2)), []).append(k)

    _pending.clear()
    lines, rows, n = [], [], 0
    for (uid, p8), ks in groups.items():
        if len(ks) < 2:
            continue
        async with _pool().acquire() as conn:
            dv = await conn.fetchval(
                "SELECT delivered_value FROM transactions "
                "WHERE user_id=$1 AND transaction_id LIKE $2 LIMIT 1", uid, p8 + "%",
            )
        head = f"👤 {uid} | طلب {p8}"
        if not dv:
            lines.append(f"{head}\n⚠️ {len(ks)} مفاتيح لكن لا يوجد مفتاح مسلَّم مسجّل. افحصها يدوياً.")
            continue
        good = _hash_key(dv)
        keep = [k for k in ks if k.get("token") == good]
        if not keep:
            lines.append(f"{head}\n⚠️ المفتاح المسلَّم غير موجود بينها. افحصها يدوياً.")
            continue
        for k in ks:
            if k.get("token") == good:
                continue
            n += 1
            sid = str(n)
            _pending[sid] = {
                "alias": k.get("key_alias"), "token": k.get("token"),
                "uid": uid, "p8": p8, "spend": float(k.get("spend") or 0),
            }
            lines.append(
                f"{head}\n✅ المسلَّم للعميل: {keep[0].get('key_alias')}\n"
                f"🗑️ زائد #{sid}: {k.get('key_alias')} | مستهلك ${float(k.get('spend') or 0):.4f}"
            )
            rows.append([InlineKeyboardButton(f"🗑️ حذف الزائد #{sid}", callback_data=f"xdup:ask:{sid}")])
        if n >= 15:
            break

    if not lines:
        await wait.edit_text(f"✅ لا توجد مفاتيح مكررة. (فُحص {len(keys)} مفتاح)")
        return
    text = "🔎 نتيجة فحص المفاتيح المكررة\n\n" + "\n\n".join(lines)
    await wait.edit_text(text[:3900], reply_markup=InlineKeyboardMarkup(rows) if rows else None)


async def _delete_orphan(item):
    async with _pool().acquire() as conn:
        dv = await conn.fetchval(
            "SELECT delivered_value FROM transactions "
            "WHERE user_id=$1 AND transaction_id LIKE $2 LIMIT 1", item["uid"], item["p8"] + "%",
        )
    if not dv:
        raise RuntimeError("لا يوجد مفتاح مسلَّم لهذا الطلب، لن أحذف.")
    if _hash_key(dv) == item["token"]:
        raise RuntimeError("هذا هو المفتاح المسلَّم للعميل! أُلغي الحذف.")
    try:
        await G["litellm_post"]("/key/delete", {"key_aliases": [item["alias"]]})
    except Exception:
        await G["litellm_post"]("/key/delete", {"keys": [item["token"]]})


async def _dup_callback(update: Update, context):
    q = update.callback_query
    try:
        chat = q.message.chat if q.message else None
        if not chat or chat.id != G["ADMIN_GROUP_ID"]:
            await q.answer("للإدارة فقط", show_alert=True)
            raise ApplicationHandlerStop
        _, verb, sid = q.data.split(":")
        item = _pending.get(sid)
        if not item:
            await q.answer("انتهت صلاحية الزر، أعد /dupkeys", show_alert=True)
            raise ApplicationHandlerStop
        await q.answer()
        if verb == "ask":
            warn = (
                f"⚠️ تحذير: حذف نهائي لا يمكن التراجع عنه\n\n"
                f"المفتاح الزائد: {item['alias']}\n"
                f"المستهلك: ${item['spend']:.4f}\n\n"
                "تأكد أن العميل لا يستخدم هذا المفتاح. هل تريد المتابعة؟"
            )
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ نعم، احذف نهائياً", callback_data=f"xdup:yes:{sid}"),
                InlineKeyboardButton("❌ إلغاء", callback_data=f"xdup:no:{sid}"),
            ]])
            await q.message.reply_text(warn, reply_markup=kb)
        elif verb == "yes":
            try:
                await _delete_orphan(item)
                _pending.pop(sid, None)
                await q.message.edit_text(f"🗑️ تم حذف المفتاح الزائد {item['alias']}")
            except Exception as e:
                await q.message.edit_text(f"❌ فشل الحذف: {str(e)[:300]}")
        else:
            await q.message.edit_text("تم الإلغاء، لم يُحذف شيء.")
    except ApplicationHandlerStop:
        raise
    except Exception as e:
        log.warning(f"dup callback error: {e}")
    raise ApplicationHandlerStop


# ---------------------------------------------------------------------
#  الربط
# ---------------------------------------------------------------------
def setup(app, g):
    global G
    G = g
    admin_only = g["admin_only"]
    app.add_handler(CommandHandler("dupkeys", admin_only(dupkeys_cmd)))
    app.add_handler(CommandHandler("persist", admin_only(persist_cmd)))
    app.add_handler(CallbackQueryHandler(_dup_callback, pattern=r"^xdup:"), group=-2)
    app.add_handler(TypeHandler(Update, _restore_hook), group=-1)
    app.add_handler(TypeHandler(Update, _persist_hook), group=1)
    log.info("extras loaded: /dupkeys /persist")
