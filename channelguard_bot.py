# -*- coding: utf-8 -*-
"""
ChannelGuard — حماية قنوات تيليجرام (نسخة متعددة المستخدمين)

كل مالك قناة يربط قناته بنفسه ويحميها:
  • حذف أي وسائط مرئية ينشرها الأدمنز (صور/فيديو/GIF/ستيكر/فيديو دائري).
  • أقفال محتوى لكل قناة (صور، فيديو، GIF، ستيكر، ملفات، صوتيات، نصوص…).
  • قفل القناة كاملة (حذف كل منشور + رفض طلبات الانضمام).
  • حماية معلومات القناة (العنوان/الوصف/الصورة) واستعادتها تلقائيًا.
  • رفع أدمن بصلاحية النشر فقط، وسحب صلاحياته وكتمه لو خالف.
  • تنبيه كامل للمالك مع نسخة من المحتوى المحذوف.

لوحة تحكم المشغّل (مالك البوت):
  • اشتراك إجباري في قنوات/جروبات قبل استخدام البوت.
  • إحصائيات: عدد المستخدمين، القنوات المربوطة، القنوات التي البوت مشرف فيها، تفاصيل بالأسماء والروابط.
  • نشر رسائل في القنوات التي البوت مشرف فيها بصلاحية النشر.

بدون Telethon وبدون ربط حساب شخصي — توكن بوت فقط.
"""
import os
import re
import sys
import json
import time
import asyncio
import logging
import traceback
import inspect
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ChatPermissions, ChatAdministratorRights, Message,
)
from telegram.constants import ChatType, ParseMode
from telegram.ext import (
    Application, ApplicationBuilder, ContextTypes,
    CommandHandler, MessageHandler, CallbackQueryHandler,
    ChatJoinRequestHandler, filters,
)
from telegram.error import TelegramError, BadRequest, Forbidden

# تيليجرام كلاينت للمستخدم (جلسة النشر) — نفس الحساب بس للنشر
# لو المكتبة مش موجودة، البوت بيكمل عادي وميزة جلسة النشر بس اللي تتعطل.
try:
    from telethon.errors import SessionPasswordNeededError
except Exception:  # pragma: no cover
    class SessionPasswordNeededError(Exception):
        pass

# ============================================================
# 0. الإعدادات
# ============================================================
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# قراءة .env المجاور إن وجد (توافق مع الاستضافة)
try:
    with open(os.path.join(_BASE_DIR, ".env"), encoding="utf-8") as _envf:
        for _line in _envf:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _v = _line.split("=", 1)
                os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
except OSError:
    pass

BOT_TOKEN = (os.getenv("BOT_TOKEN") or os.getenv("PROTECT_TOKEN")
             or os.getenv("TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
             or os.getenv("TELEGRAM_TOKEN") or "").strip()
def parse_owner_id(raw: Any) -> int:
    """يحوّل OWNER_ID لآيدي صالح. صفر معناه غير صالح (مش آيدي تليجرام)."""
    if raw is None:
        return 0
    s = str(raw).strip()
    if not s:
        return 0
    try:
        v = int(s)
    except (TypeError, ValueError):
        return 0
    return v if v > 0 else 0


OPERATOR_ID = parse_owner_id(os.getenv("OWNER_ID"))
DATA_FILE = os.getenv("DATA_FILE", os.path.join(_BASE_DIR, "data.json"))
# لو فيه DATABASE_URL (Postgres) الحالة بتتحفظ في قاعدة البيانات بدل الملف.
# ده للاستضافات اللي مفيهاش قرص ثابت (كل deploy بيمسح الملفات).
DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip()
USE_PG = bool(DATABASE_URL)
LOG_FILE = os.getenv("LOG_FILE", os.path.join(_BASE_DIR, "bot.log"))
SUB_CACHE_TTL = 180          # ثواني تخزين نتيجة فحص الاشتراك
STATS_LIVE_LIMIT = 40        # أقصى عدد قنوات يتم فحصها لحظيًا في الإحصائيات

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger("ChannelGuard")
logging.getLogger("httpx").setLevel(logging.WARNING)


class _TokenMaskFilter(logging.Filter):
    """يمنع ظهور التوكن في السجلات."""

    def filter(self, record):
        try:
            if BOT_TOKEN:
                record.msg = str(record.msg).replace(BOT_TOKEN, "bot***")
                if record.args:
                    record.args = tuple(
                        a.replace(BOT_TOKEN, "bot***") if isinstance(a, str) else a
                        for a in record.args
                    )
        except Exception:
            pass
        return True


logging.getLogger().addFilter(_TokenMaskFilter())

# دعم زر ملوّن (style) في إصدارات python-telegram-bot الحديثة فقط
try:
    _STYLE_SUPPORTED = "style" in inspect.signature(InlineKeyboardButton.__init__).parameters
except (TypeError, ValueError):
    _STYLE_SUPPORTED = False

SUCCESS, DANGER, PRIMARY = "success", "danger", "primary"

# زرار الدعم الفني: رابط مباشر لشات صاحب البوت (مش callback ومش شاشة جوه البوت)
SUPPORT_USERNAME = os.environ.get("SUPPORT_USERNAME", "A_G_L7").lstrip("@")
SUPPORT_URL = f"https://t.me/{SUPPORT_USERNAME}"


def btn(text: str, style: Optional[str] = None, **kwargs) -> InlineKeyboardButton:
    """زر ملوّن: أحمر/أخضر/أزرق على العملاء الحديثة، وبدون لون على القديمة."""
    if style and _STYLE_SUPPORTED:
        kwargs["style"] = style
    return InlineKeyboardButton(text, **kwargs)


# ============================================================
# 1. طبقة التخزين
# ============================================================
DEFAULT_DATA: Dict[str, Any] = {
    "settings": {
        "operator_id": 0,        # مالك البوت — يُضبط من OWNER_ID أو أول /start
        "copy_enabled": True,    # إرسال نسخة من المحذوف للمالك
    },
    "users": {},                 # "uid" -> {first_name, username, joined_at, last_seen}
    "channels": {},              # "chat_id" -> {owner_id, title, username, invite_link, ...}
    "trusted": {},               # "chat_id:uid" -> {username, first_name, added_by_bot, exempt}
    "required_subs": [],         # [{chat_id, title, username, invite_link, kind}]
    "counters": {"deleted": 0, "punished": 0},
    "delete_queue": {},          # "chat_id" -> [message_ids] لسه مستنية الحذف (بتتحفظ على القرص)
    "lock_ops": {},              # "token" -> طلب قفل مستني تأكيد مالك القناة من جوه القناة
    "publish_session": {},       # جلسة النشر (حساب المالك) — سترينج الجلسة مخزن هنا بس
    "pending_notify": {},        # إشعار جماعي مستني تأكيد المشغّل (مبيتبعتش غير بعد التأكيد)
}


def _merge_defaults(data: Dict[str, Any]) -> Dict[str, Any]:
    for k, v in DEFAULT_DATA.items():
        if k not in data:
            data[k] = json.loads(json.dumps(v))
        elif isinstance(v, dict) and isinstance(data.get(k), dict):
            for sk, sv in v.items():
                data[k].setdefault(sk, sv)
    return data


# --- تخزين Postgres (يُستخدم لو DATABASE_URL موجود) ---
_pg_conn = None


def _pg():
    """اتصال واحد مشترك، بيتفتح عند أول استخدام. psycopg2 بيتحمّل هنا بس."""
    global _pg_conn
    if _pg_conn is not None and getattr(_pg_conn, "closed", 0) == 0:
        return _pg_conn
    import psycopg2  # noqa: F401  (مش مطلوب على الاستضافات اللي بتستخدم الملف)
    _pg_conn = psycopg2.connect(DATABASE_URL, connect_timeout=10)
    _pg_conn.autocommit = True
    with _pg_conn.cursor() as cur:
        cur.execute(
            "CREATE TABLE IF NOT EXISTS cg_state ("
            " id integer PRIMARY KEY,"
            " data jsonb NOT NULL,"
            " updated_at timestamptz NOT NULL DEFAULT now())"
        )
    return _pg_conn


def _pg_close():
    global _pg_conn
    try:
        if _pg_conn is not None:
            _pg_conn.close()
    except Exception:
        pass
    _pg_conn = None


def pg_load() -> Optional[Dict[str, Any]]:
    cur = _pg().cursor()
    try:
        cur.execute("SELECT data FROM cg_state WHERE id = 1")
        row = cur.fetchone()
    finally:
        cur.close()
    if not row:
        return None
    d = row[0]
    if isinstance(d, str):
        d = json.loads(d)
    return d


def pg_save(data: Dict[str, Any]) -> None:
    payload = json.dumps(data, ensure_ascii=False)
    cur = _pg().cursor()
    try:
        cur.execute(
            "INSERT INTO cg_state (id, data, updated_at) VALUES (1, %s::jsonb, now()) "
            "ON CONFLICT (id) DO UPDATE SET data = EXCLUDED.data, updated_at = now()",
            (payload,),
        )
    finally:
        cur.close()


def load_data() -> Dict[str, Any]:
    if USE_PG:
        # ممنوع نبدأ ببيانات فاضية لو قاعدة البيانات مش راضية ترد:
        # ده معناه البوت مش هيعرف أي قناة مربوطة والحماية هتسيب شغلها في صمت.
        # بنحاول كذا مرة، ولو فشل كل ده البوت بيقف عشان السوبيرفايزر يرجّعه.
        last_err = None
        for attempt in range(1, 6):
            try:
                d = pg_load()
            except Exception as e:
                last_err = e
                logger.error("محاولة %s/5 لتحميل الحالة من Postgres فشلت: %s", attempt, e)
                _pg_close()
                if attempt < 5:
                    time.sleep(3)
                continue
            if d is None:
                d = json.loads(json.dumps(DEFAULT_DATA))
                pg_save(d)
                return d
            return _merge_defaults(d)
        logger.critical("مش قادر أحمّل الحالة من Postgres (%s) — البوت هيقف "
                        "بدل ما يشتغل ببيانات فاضية ويكتب فوق البيانات الحقيقية", last_err)
        raise SystemExit(3)
    if not os.path.exists(DATA_FILE):
        d = json.loads(json.dumps(DEFAULT_DATA))
        save_data(d)
        return d
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return _merge_defaults(json.load(f))
    except Exception:
        logger.exception("فشل تحميل data.json — سيُستخدم الافتراضي")
        return json.loads(json.dumps(DEFAULT_DATA))


def save_data(data: Dict[str, Any]) -> None:
    if USE_PG:
        try:
            pg_save(data)
        except Exception:
            logger.exception("فشل حفظ الحالة في Postgres")
            _pg_close()
        return
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)


DATA = load_data()


# ============================================================
# 2. دوال مساعدة عامة
# ============================================================
def operator_id() -> int:
    """مالك البوت: من متغير البيئة، وإلا المحفوظ في البيانات."""
    if OPERATOR_ID:
        return OPERATOR_ID
    try:
        return int(DATA["settings"].get("operator_id") or 0)
    except (TypeError, ValueError):
        return 0


def is_operator(user_id: Optional[int]) -> bool:
    oid = operator_id()
    return bool(oid) and user_id == oid


def config_errors() -> List[str]:
    """أخطاء إعداد تمنع التشغيل — البوت مش بيشتغل من غير OWNER_ID صريح."""
    errs: List[str] = []
    if not BOT_TOKEN:
        errs.append("BOT_TOKEN مش موجود: حط توكن البوت من BotFather في متغيرات البيئة.")
    if not OPERATOR_ID:
        errs.append("OWNER_ID مطلوب: لازم آيدي تليجرام رقمي موجب لمالك البوت. "
                    "مفيش بديل تلقائي — البوت مش هيشتغل من غيره.")
    return errs


def get_channel(chat_id: Any) -> Optional[Dict[str, Any]]:
    return DATA["channels"].get(str(chat_id))


def owns_channel(user_id: Optional[int], chat_id: Any) -> bool:
    meta = get_channel(chat_id)
    return bool(meta) and meta.get("owner_id") == user_id


def user_channels(user_id: int) -> List[str]:
    return [cid for cid, meta in DATA["channels"].items() if meta.get("owner_id") == user_id]


def user_label(uid: Any) -> str:
    info = DATA["users"].get(str(uid)) or {}
    name = info.get("first_name") or ""
    uname = info.get("username") or ""
    out = name or (f"@{uname}" if uname else str(uid))
    if uname and name:
        out += f" (@{uname})"
    return out


def remember_user(user) -> None:
    if not user:
        return
    rec = DATA["users"].setdefault(str(user.id), {})
    rec["first_name"] = user.first_name or rec.get("first_name", "")
    rec["username"] = user.username or rec.get("username", "")
    rec["last_seen"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    rec.setdefault("joined_at", rec["last_seen"])
    save_data(DATA)


def utcnow_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def kb_to_blocks(text: str, kb) -> List[Dict[str, Any]]:
    """يحوّل أي كيبورد موجود لبلوكات أزرار جوه نص الرسالة — نفس النصوص ونفس
    callback_data بالظبط، فكل زرار بيروح لنفس الهاندلر القديم."""
    blocks: List[Dict[str, Any]] = [{"type": "paragraph", "text": text}]
    for row in kb.inline_keyboard:
        items: List[Dict[str, Any]] = []
        for b in row:
            item: Dict[str, Any] = {"text": b.text}
            style = getattr(b, "style", None)
            if style:
                item["style"] = style
            if getattr(b, "callback_data", None):
                item["callback_data"] = b.callback_data
            elif getattr(b, "url", None):
                item["url"] = b.url
            else:
                continue
            items.append(item)
        if not items:
            continue
        # الزرار الطويل بياخد سطر لوحده عشان يبان أكبر وأوضح
        if len(items) > 1 and any(len(i["text"]) > 22 for i in items):
            for it in items:
                blocks.append({"type": "buttons", "align": "center", "buttons": [it]})
        else:
            blocks.append({"type": "buttons", "align": "center", "buttons": items})
    return blocks


async def send_rich_screen(bot, chat_id: int, text: str, kb) -> bool:
    """يبعت الشاشة كرسالة غنية بأزرار جواها. بيرجع False لو تيليجرام رفضها،
    وساعتها الكود بيرجع للكيبورد العادي."""
    import httpx
    payload = {"chat_id": chat_id,
               "rich_message": {"is_rtl": True, "blocks": kb_to_blocks(text, kb)}}
    url = f"https://api.telegram.org/bot{bot.token}/sendRichMessage"
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(url, json=payload)
        data = resp.json()
        if not data.get("ok"):
            logger.warning("sendRichMessage رفض الطلب: %s",
                           str(data.get("description"))[:200])
            return False
        return True
    except Exception as exc:
        logger.warning("sendRichMessage فشل: %s", type(exc).__name__)
        return False


async def safe_edit(q, text: str, reply_markup=None, **kw) -> None:
    """تعديل رسالة زر. لو فيه كيبورد، بنبعت الشاشة كرسالة غنية بأزرار جواها
    ونمسح الرسالة القديمة؛ ولو الطريقة اترفضت بنرجع للتعديل العادي."""
    if isinstance(reply_markup, InlineKeyboardMarkup) and reply_markup.inline_keyboard:
        if await send_rich_screen(q.get_bot(), q.from_user.id, text, reply_markup):
            try:
                await q.message.delete()
            except Exception:
                pass
            return
    try:
        await q.edit_message_text(text, reply_markup=reply_markup, **kw)
    except BadRequest as e:
        if "not modified" in str(e).lower():
            return
        # أي فشل تاني في التعديل (رسالة غنية، أو رسالة قديمة اتمسحت) —
        # بنبعت الشاشة من جديد بنفس الأزرار بدل ما الهاندلر يقع.
        try:
            await q.message.reply_text(text, reply_markup=reply_markup)
        except Exception:
            pass
    except Exception:
        try:
            await q.message.reply_text(text, reply_markup=reply_markup)
        except Exception:
            pass


async def reply_screen(update, context: ContextTypes.DEFAULT_TYPE, text: str, kb) -> None:
    """زيه زي reply_text بس بيرسل الشاشة غنية بأزرار جواها لو ينفع."""
    user = update.effective_user
    if user and await send_rich_screen(context.bot, user.id, text, kb):
        return
    await update.message.reply_text(text, reply_markup=kb)


def channel_link(meta: Dict[str, Any], chat_id: Any = None) -> str:
    """رابط عام للقناة إن وُجد يوزر، وإلا رابط الدعوة."""
    if meta.get("username"):
        return f"https://t.me/{meta['username']}"
    if meta.get("invite_link"):
        return meta["invite_link"]
    if chat_id is not None:
        return f"tg://chat?id={chat_id}"
    return "—"


def message_link(chat_id: int, message_id: int) -> str:
    cid = str(chat_id)
    if cid.startswith("-100"):
        return f"https://t.me/c/{cid[4:]}/{message_id}"
    return f"https://t.me/c/{cid}/{message_id}"


def chat_kind(chat) -> str:
    t = getattr(chat, "type", "")
    if t == ChatType.CHANNEL:
        return "قناة"
    if t in (ChatType.GROUP, ChatType.SUPERGROUP):
        return "جروب"
    return "محادثة"


# ============================================================
# 3. أنواع المحتوى والأقفال
# ============================================================
LOCK_TYPES = [
    ("photo", "الصور"),
    ("video", "الفيديو"),
    ("animation", "GIF"),
    ("sticker", "الستيكرات"),
    ("video_note", "الفيديو الدائري"),
    ("document", "الملفات"),
    ("voice", "الرسائل الصوتية"),
    ("audio", "الصوتيات"),
    ("text", "النصوص"),
]
# الافتراضي: الوسائط المرئية ممنوعة (تُحذف)، والباقي مسموح
DEFAULT_LOCKS = {
    "photo": True, "video": True, "animation": True, "sticker": True,
    "video_note": True, "document": False, "voice": False, "audio": False,
    "text": False,
}


def get_locks(chat_id: Any) -> Dict[str, bool]:
    meta = get_channel(chat_id) or {}
    locks = dict(DEFAULT_LOCKS)
    for k, v in (meta.get("locks") or {}).items():
        if k in DEFAULT_LOCKS:
            locks[k] = bool(v)
    return locks


def set_lock(chat_id: Any, key: str, value: bool) -> None:
    meta = DATA["channels"].setdefault(str(chat_id), {})
    meta.setdefault("locks", {})[key] = bool(value)
    save_data(DATA)


def is_lockdown(chat_id: Any) -> bool:
    meta = get_channel(chat_id) or {}
    return bool(meta.get("lockdown"))


def media_kind(msg: Message) -> str:
    """نوع المحتوى لأغراض القفل؛ مستندات الصور/الفيديو تُعامل كنوعها المرئي."""
    if msg.photo:
        return "photo"
    if msg.video:
        return "video"
    if msg.animation:
        return "animation"
    if msg.sticker:
        return "sticker"
    if msg.video_note:
        return "video_note"
    if getattr(msg, "voice", None):
        return "voice"
    if getattr(msg, "audio", None):
        return "audio"
    if msg.document:
        mime = msg.document.mime_type or ""
        if mime.startswith("image/"):
            return "photo"
        if mime.startswith("video/"):
            return "video"
        return "document"
    return "text"


def media_type_label(msg: Message) -> str:
    kind = media_kind(msg)
    return {
        "photo": "صورة", "video": "فيديو", "animation": "GIF", "sticker": "ستيكر",
        "video_note": "فيديو دائري", "document": "مستند", "voice": "رسالة صوتية",
        "audio": "صوتية", "text": "نص",
    }.get(kind, "محتوى")


def media_size_label(msg: Message) -> str:
    try:
        if msg.photo:
            return f"{msg.photo[-1].width}×{msg.photo[-1].height}"
        for attr in ("video", "animation", "sticker"):
            obj = getattr(msg, attr, None)
            if obj:
                return f"{obj.width}×{obj.height} | {obj.file_size or 0} بايت"
        if msg.video_note:
            return f"{msg.video_note.length} ثانية | {msg.video_note.file_size or 0} بايت"
        if msg.document:
            return f"{msg.document.file_name or '-'} | {msg.document.file_size or 0} بايت"
    except Exception:
        pass
    return "-"


def sender_info(msg: Message, chat_id: Optional[int] = None) -> str:
    if msg.from_user:
        u = msg.from_user
        username = f"@{u.username}" if u.username else "بدون يوزر"
        return f"{u.first_name or ''} | {username} | ID: {u.id}"
    sig = (getattr(msg, "author_signature", None) or "").strip()
    if sig:
        uid = match_admin_by_sig(chat_id, sig) if chat_id is not None else None
        if uid:
            info = DATA["trusted"].get(f"{chat_id}:{uid}", {})
            return f"{info.get('first_name') or sig} | ID: {uid} (مطابقة بالتوقيع — غير موثّقة)"
        return f"التوقيع: {sig}"
    if msg.sender_chat:
        return f"باسم القناة: {msg.sender_chat.title} (ID: {msg.sender_chat.id})"
    return "غير معروف"


def forward_desc(msg) -> str:
    """وصف مصدر التوجيه (PTB v21+ forward_origin)."""
    fo = getattr(msg, "forward_origin", None)
    if fo is None:
        return "لا يوجد"
    t = type(fo).__name__
    if t == "MessageOriginUser":
        u = fo.sender_user
        s = "مستخدم: " + (getattr(u, "full_name", "") or "")
        if getattr(u, "username", None):
            s += f" (@{u.username})"
        return s + f" (ID: {u.id})"
    if t == "MessageOriginHiddenUser":
        return f"مستخدم أخفى حسابه: {fo.sender_user_name}"
    if t == "MessageOriginChannel":
        c = fo.chat
        s = "قناة: " + (c.title or "")
        s += f" (@{c.username})" if getattr(c, "username", None) else f" (ID: {c.id})"
        if getattr(fo, "author_signature", None):
            s += f" — بتوقيع: {fo.author_signature}"
        return s
    if t == "MessageOriginChat":
        c = fo.sender_chat
        s = "قناة/جروب: " + (c.title or "")
        return s + (f" (@{c.username})" if getattr(c, "username", None) else "")
    return "لا يوجد"


# ============================================================
# 4. قوائم المستثنين والأدمنز
# ============================================================
def is_trusted(chat_id: Any, user_id: int) -> bool:
    info = DATA["trusted"].get(f"{chat_id}:{user_id}")
    return bool(info) and bool(info.get("exempt", True))


def trusted_names(chat_id: Any) -> set:
    """أسماء الموثوقين (للعرض فقط — لا تُستخدم لقرار)."""
    names = set()
    prefix = f"{chat_id}:"
    for key, info in DATA["trusted"].items():
        if key.startswith(prefix) and info.get("exempt", True):
            for k in ("first_name", "username"):
                v = (info.get(k) or "").strip().lower()
                if v:
                    names.add(v)
    return names


def match_admin_by_sig(chat_id: Any, sig: str) -> Optional[int]:
    """مطابقة توقيع منشور مع أدمن مسجل — للعرض في التنبيه فقط، وليست معرّفًا موثقًا."""
    s = (sig or "").strip().lower()
    if not s:
        return None
    prefix = f"{chat_id}:"
    for key, info in DATA["trusted"].items():
        if not key.startswith(prefix):
            continue
        if s in ((info.get("first_name") or "").strip().lower(),
                 (info.get("username") or "").strip().lower()):
            try:
                return int(key.split(":", 1)[1])
            except ValueError:
                return None
    return None


# ============================================================
# 5. الاشتراك الإجباري
# ============================================================
_sub_cache: Dict[int, Any] = {}


async def missing_subs(bot, uid: int, force: bool = False) -> List[Dict[str, Any]]:
    """قنوات/جروبات الاشتراك الإجباري التي لم يشترك فيها المستخدم."""
    subs = DATA["required_subs"]
    if not subs or is_operator(uid):
        return []
    now = time.time()
    cached = _sub_cache.get(uid)
    if not force and cached and now - cached[0] < SUB_CACHE_TTL:
        return cached[1]
    missing: List[Dict[str, Any]] = []
    for s in subs:
        try:
            member = await bot.get_chat_member(s["chat_id"], uid)
        except TelegramError as e:
            # تعذّر الفحص (البوت ليس مشرفًا أو القناة اختفت): لا نحجب المستخدم
            logger.warning("تعذر فحص الاشتراك في %s: %s", s.get("chat_id"), e)
            continue
        if getattr(member, "status", "") not in ("member", "administrator", "creator"):
            missing.append(s)
    _sub_cache[uid] = (now, missing)
    return missing


def subs_prompt(missing: List[Dict[str, Any]]):
    lines = ["🔐 قبل استخدام البوت لازم تشترك في:", ""]
    rows = []
    for i, s in enumerate(missing, 1):
        kind = s.get("kind") or "قناة"
        title = s.get("title") or str(s.get("chat_id"))
        link = channel_link(s, s.get("chat_id"))
        lines.append(f"{i}) {kind}: {title}\n   {link}")
        rows.append([btn(f"📣 اشترك في: {title}"[:60], PRIMARY, url=link)])
    rows.append([btn("✅ اشتركت — تحقق", SUCCESS, callback_data="subcheck")])
    lines.append("")
    lines.append("بعد الاشتراك اضغط «✅ اشتركت — تحقق».")
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def ensure_subscribed(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """يرجع True لو المستخدم مستوفي الاشتراك، وإلا يرسل له المطلوب ويرجع False."""
    user = update.effective_user
    if not user:
        return False
    missing = await missing_subs(context.bot, user.id)
    if not missing:
        return True
    text, kb = subs_prompt(missing)
    if update.callback_query:
        # لا نستبدل نص التنبيه/الرسالة الحالية — نرسل المطلوب في رسالة جديدة
        try:
            await update.callback_query.answer("لازم تشترك في القنوات المطلوبة الأول.", show_alert=True)
        except TelegramError:
            pass
        try:
            await context.bot.send_message(chat_id=user.id, text=text, reply_markup=kb,
                                           disable_web_page_preview=True)
        except TelegramError as e:
            logger.warning("فشل إرسال رسالة الاشتراك: %s", e)
    else:
        await update.message.reply_text(text, reply_markup=kb, disable_web_page_preview=True)
    return False


# ============================================================
# 6. القوائم
# ============================================================
def main_menu_kb(uid: int) -> InlineKeyboardMarkup:
    # شبكة أزرار: كل زرارين في صف، والإيموجي في آخر نص كل زرار، وكل زرار له
    # style (أزرق للتنقل والمعلومات، أخضر للأفعال الإيجابية) — مفيش زرار بلا لون.
    rows = [
        [btn("الدعم الفني 💬", PRIMARY, url=SUPPORT_URL)],
        [btn("قنواتي 📋", PRIMARY, callback_data="my_channels"),
         btn("ربط قناة ➕", SUCCESS, callback_data="link_channel")],
        [btn("حالة الحماية 🛡️", PRIMARY, callback_data="go:status"),
         btn("إعادة الفحص 🔄", SUCCESS, callback_data="go:recheck")],
        [btn("المشرفين 👮", PRIMARY, callback_data="go:admins"),
         btn("الاستثناءات 🚫", PRIMARY, callback_data="go:except")],
        [btn("إعدادات القناة ⚙️", PRIMARY, callback_data="go:settings"),
         btn("مساعدة ❓", PRIMARY, callback_data="help")],
    ]
    if is_operator(uid):
        rows.append([btn("لوحة التحكم 🛠️", PRIMARY, callback_data="op:panel"),
                     btn("إحصائيات 📊", PRIMARY, callback_data="op:stats")])
    return InlineKeyboardMarkup(rows)


# ============================================================
# القائمة كرسالة غنية بأزرار جواها (Bot API: sendRichMessage)
# ============================================================
def rich_menu_payload(uid: int) -> Dict[str, Any]:
    """أزرار القائمة جوه نص الرسالة نفسها — زرارين في كل سطر والإيموجي في آخر النص."""
    rows = [
        [("قنواتي 📋", PRIMARY, "my_channels"), ("ربط قناة ➕", SUCCESS, "link_channel")],
        [("حالة الحماية 🛡️", PRIMARY, "go:status"), ("إعادة الفحص 🔄", SUCCESS, "go:recheck")],
        [("المشرفين 👮", PRIMARY, "go:admins"), ("الاستثناءات 🚫", PRIMARY, "go:except")],
        [("إعدادات القناة ⚙️", PRIMARY, "go:settings"), ("مساعدة ❓", PRIMARY, "help")],
    ]
    if is_operator(uid):
        rows.append([("لوحة التحكم 🛠️", PRIMARY, "op:panel"),
                     ("إحصائيات 📊", PRIMARY, "op:stats")])
    blocks: List[Dict[str, Any]] = [{"type": "paragraph", "text": "🛡️ القائمة الرئيسية:"}]
    blocks.append({
        "type": "buttons",
        "align": "center",
        "buttons": [{"text": "الدعم الفني 💬", "style": PRIMARY, "url": SUPPORT_URL}],
    })
    for row in rows:
        blocks.append({
            "type": "buttons",
            "align": "center",
            "buttons": [{"text": label, "style": style, "callback_data": cb}
                        for label, style, cb in row],
        })
    return {"is_rtl": True, "blocks": blocks}


async def send_rich_menu(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """يبعت القائمة كرسالة غنية. بيرجع False لو تيليجرام رفضها أو الطريقة مش متاحة،
    وساعتها الكود بيرجع للكيبورد العادي."""
    import httpx
    url = f"https://api.telegram.org/bot{context.bot.token}/sendRichMessage"
    body = {"chat_id": chat_id, "rich_message": rich_menu_payload(chat_id)}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(url, json=body)
        data = resp.json()
        if not data.get("ok"):
            logger.warning("sendRichMessage رفض الطلب: %s",
                           str(data.get("description"))[:200])
            return False
        return True
    except Exception as exc:
        logger.warning("sendRichMessage فشل: %s", type(exc).__name__)
        return False


def channels_kb(uid: int) -> InlineKeyboardMarkup:
    rows = []
    for cid in user_channels(uid):
        meta = get_channel(cid) or {}
        lock = "🔒" if meta.get("lockdown") else "🔓"
        title = (meta.get("title") or str(cid))[:50]
        rows.append([btn(f"{title} {lock}", PRIMARY, callback_data=f"chan:{cid}")])
    rows.append([btn("ربط قناة جديدة ➕", SUCCESS, callback_data="link_channel")])
    rows.append([btn("رجوع 🔙", PRIMARY, callback_data="main_menu")])
    return InlineKeyboardMarkup(rows)


def channel_panel_kb(cid: str) -> InlineKeyboardMarkup:
    meta = get_channel(cid) or {}
    locked = bool(meta.get("lockdown"))
    locks = get_locks(cid)
    prot = meta.get("protection_ok")
    rows = []
    # الأكثر استخدامًا فوق: القفل الكامل، حالة الحماية، المشرفين، المستثنين.
    rows.append([btn("قفل القناة كاملة: " + ("مفعّل 🔒" if locked else "معطّل 🔓"),
                     DANGER if locked else SUCCESS, callback_data=f"lkall:{cid}")])
    if prot is True:
        rows.append([btn("إعادة فحص الصلاحيات 🔄", PRIMARY,
                         callback_data=f"recheck:{cid}")])
    elif prot is False:
        rows.append([btn("الحماية متوقفة — إعادة الفحص 🛑", DANGER,
                         callback_data=f"recheck:{cid}")])
    else:
        rows.append([btn("حالة الحماية غير معروفة — فحص ❓", PRIMARY,
                         callback_data=f"recheck:{cid}")])
    rows.append([btn("إضافة أدمن 👮", PRIMARY, callback_data=f"chadm:{cid}")])
    rows.append([btn("المستثنون من القيود 🛡️", PRIMARY, callback_data=f"byp:{cid}")])
    pinfo = bool(meta.get("protect_info"))
    rows.append([btn("حماية معلومات القناة: " + ("مفعّلة ✅" if pinfo else "معطّلة ❌"),
                     SUCCESS if pinfo else DANGER, callback_data=f"infotgl:{cid}")])
    for key, label in LOCK_TYPES:
        blocked = locks.get(key, False)
        rows.append([btn(f"{label}: " + ("ممنوع 🚫" if blocked else "مسموح ✅"),
                         DANGER if blocked else SUCCESS, callback_data=f"lk:{cid}:{key}")])
    rows.append([btn("تحديث النسخة المحفوظة 📸", PRIMARY,
                     callback_data=f"infosnap:{cid}")])
    rows.append([btn("صلاحيات البوت 🔑", PRIMARY, callback_data=f"brights:{cid}")])
    rows.append([btn("فصل القناة 🗑️", DANGER, callback_data=f"unlink:{cid}")])
    rows.append([btn("رجوع 🔙", PRIMARY, callback_data="my_channels")])
    return InlineKeyboardMarkup(rows)


# ============================================================
# 7. صلاحيات البوت في القناة
# ============================================================
async def bot_member(bot, cid: int):
    try:
        return await bot.get_chat_member(cid, bot.id)
    except TelegramError:
        return None


RIGHT_KEYS = ("can_delete_messages", "can_change_info", "can_invite_users",
              "can_restrict_members", "can_promote_members", "can_post_messages",
              "can_edit_messages", "can_manage_chat")


def right_of(member, key: str) -> bool:
    """يقرا صلاحية من كائن ChatMember.

    تيليجرام (ومكتبة PTB 20+) بيرجعّ الصلاحيات كخصائص مباشرة على الكائن نفسه
    (ChatMemberAdministrator.can_delete_messages …)، ومفيش خاصية اسمها privileges.
    بعض الكائنات القديمة/الاختبارية بتحطها جوه privileges، فبنجرب الاتنين.
    """
    if member is None:
        return False
    priv = getattr(member, "privileges", None)
    if priv is not None:
        v = getattr(priv, key, None)
        if v is not None:
            return bool(v)
    return bool(getattr(member, key, False))


async def bot_rights(bot, cid: int) -> Dict[str, bool]:
    member = await bot_member(bot, cid)
    status = str(getattr(member, "status", "") or "")
    is_admin = status in ("administrator", "creator")
    out = {"is_admin": is_admin, "status": status}
    if status == "creator":
        # المالك عنده كل الصلاحيات ضمنيًا
        for k in RIGHT_KEYS:
            out[k] = True
    else:
        for k in RIGHT_KEYS:
            out[k] = right_of(member, k)
    logger.info("صلاحيات البوت في %s (status=%s): %s", cid, status or "none",
                {k: out[k] for k in RIGHT_KEYS})
    return out


# الصلاحيات اللي البوت محتاجها في القناة: (المفتاح، الاسم، ليه، مطلوبة؟)
BOT_PERMS = [
    ("can_delete_messages", "حذف الرسائل",
     "أساسية — بيها البوت بيحذف أي وسائط ممنوعة ينشرها أدمن", True),
    ("can_restrict_members", "تقييد الأعضاء (كتم/طرد)",
     "عشان البوت يكتم الأدمن اللي يخالف في الجروبات (جوه القناة تيليجرام مش بيسمح بالكتم)", True),
    ("can_change_info", "تغيير معلومات القناة",
     "لحماية الاسم والوصف والصورة وإرجاعهم لو حد غيّرهم", False),
    ("can_invite_users", "دعوة المستخدمين",
     "عشان البوت يقدر يدعو الأعضاء المطلوبين", False),
    ("can_promote_members", "إضافة مشرفين",
     "عشان البوت يرقّي أدمن بصلاحية النشر ويسحبها لو خالف", False),
    ("can_post_messages", "النشر",
     "اختيارية — بتسمح للمشغّل ينشر رسائل في قناتك من لوحة التحكم", False),
]


def perms_requirements_text() -> str:
    """قائمة الصلاحيات اللي البوت محتاجها وسبب كل واحدة."""
    lines = ["🔑 الصلاحيات اللي البوت محتاجها في القناة:", "", "مطلوبة (من غيرها الحماية مبتكملش):"]
    for _k, label, why, required in BOT_PERMS:
        if required:
            lines.append(f"  • {label} — {why}")
    lines.append("")
    lines.append("اختيارية (بتفعّل مميزات زيادة):")
    for _k, label, why, required in BOT_PERMS:
        if not required:
            lines.append(f"  • {label} — {why}")
    return "\n".join(lines)


def perms_status_text(r: Dict[str, bool]) -> str:
    """حالة كل صلاحية في القناة: ✅ متاحة ولا ❌ ناقصة."""
    if not r.get("is_admin"):
        return "❌ البوت مش مشرف في القناة."
    lines = ["🔑 صلاحيات البوت في القناة:"]
    for key, label, _why, required in BOT_PERMS:
        mark = "✅" if r.get(key) else "❌ ناقصة"
        tag = "" if required else " (اختيارية)"
        lines.append(f"  • {label}{tag}: {mark}")
    return "\n".join(lines)


def perms_missing(r: Dict[str, bool], required_only: bool = False) -> list:
    out = []
    for key, label, _why, required in BOT_PERMS:
        if required_only and not required:
            continue
        if not r.get(key):
            out.append(label)
    return out


async def bot_rights_report(bot, cid: int) -> str:
    r = await bot_rights(bot, cid)
    if not r["is_admin"]:
        return ("⚠️ البوت ليس مشرفًا في القناة — ارفعه مشرفًا أولًا.\n\n"
                + perms_requirements_text())
    return perms_status_text(r)


async def grant_rights_note(bot, cid: int) -> str:
    """تيليجرام يمنع منح صلاحية لا يملكها المانح نفسه."""
    r = await bot_rights(bot, cid)
    if r.get("can_post_messages"):
        return ""
    return ("\n\nℹ️ تيليجرام لا يسمح بمنح صلاحية لا يملكها البوت نفسه: البوت بلا صلاحية «النشر» "
            "في هذه القناة، لذا لا يمكنه رفع أدمن بها.\n"
            "الحل: امنح البوت صلاحية «النشر» من إعدادات القناة، أو ارفع الأدمن يدويًا بصلاحية النشر فقط.")


def rights_summary(r: Dict[str, bool]) -> str:
    if not r.get("is_admin"):
        return "البوت ليس مشرفًا"
    missing = []
    if not r.get("can_delete_messages"):
        missing.append("حذف الرسائل")
    if not r.get("can_change_info"):
        missing.append("تغيير المعلومات")
    return "مشرف ✅" if not missing else "مشرف — ناقص: " + "، ".join(missing)


# ============================================================
# 8. حل مستخدم داخل قناة (بمعرّف موثّق فقط)
# ============================================================
async def resolve_user_in_channel(context: ContextTypes.DEFAULT_TYPE, cid: int, text: str):
    """يرجع (uid, user, error). لا يرجع معرّفًا إلا بعد تأكيد العضوية عبر تيليجرام."""
    text = (text or "").strip()
    if not text:
        return None, None, "أرسل يوزر أو ID."
    def _member_ok(member) -> bool:
        return getattr(member, "status", "") in ("member", "administrator", "creator")

    if text.lstrip("+").isdigit():
        uid = int(text)
        try:
            member = await context.bot.get_chat_member(cid, uid)
        except TelegramError:
            return None, None, ("تعذر إيجاد هذا المستخدم. تأكد أنه مشترك في القناة أولًا، "
                                "أو وجّه رسالة من حسابه للبوت.")
        if not _member_ok(member):
            return None, None, "المستخدم ده مش مشترك في القناة — ضيفه للقناة الأول."
        return uid, member.user, None
    uname = text[1:] if text.startswith("@") else text
    try:
        chat = await context.bot.get_chat("@" + uname)
    except TelegramError:
        return None, None, "تعذر إيجاد هذا اليوزر في تيليجرام."
    try:
        member = await context.bot.get_chat_member(cid, chat.id)
    except TelegramError:
        return None, None, "هذا المستخدم ليس مشتركًا في القناة — أضفه مشتركًا أولًا."
    if not _member_ok(member):
        return None, None, "هذا المستخدم ليس مشتركًا في القناة — أضفه مشتركًا أولًا."
    return chat.id, chat, None


# ============================================================
# 9. حماية معلومات القناة
# ============================================================
async def take_info_snapshot(bot, cid: int) -> Dict[str, Any]:
    chat = await bot.get_chat(cid)
    return {
        "title": chat.title or "",
        "description": getattr(chat, "description", "") or "",
        "username": getattr(chat, "username", None) or "",
        "photo": getattr(getattr(chat, "photo", None), "big_file_id", None),
    }


_INFO_LABELS = {"title": "العنوان", "description": "الوصف", "photo": "الصورة", "username": "اليوزر"}


async def restore_and_alert(bot, cid: int, changed: List[str], actor: Optional[str] = None) -> None:
    meta = get_channel(cid) or {}
    snap = meta.get("snapshot") or {}
    restored, failed = [], []
    if "title" in changed:
        try:
            await bot.set_chat_title(cid, snap.get("title") or "")
            restored.append("العنوان")
        except TelegramError:
            failed.append("العنوان")
    if "description" in changed:
        try:
            await bot.set_chat_description(cid, snap.get("description") or "")
            restored.append("الوصف")
        except TelegramError:
            failed.append("الوصف")
    if "photo" in changed:
        try:
            if snap.get("photo"):
                await bot.set_chat_photo(cid, photo=snap["photo"])
            else:
                await bot.delete_chat_photo(cid)
            restored.append("الصورة")
        except TelegramError:
            failed.append("الصورة")
    if "username" in changed:
        failed.append("اليوزر (تيليجرام لا يسمح للبوت بتغيير يوزر القناة)")
    lines = [f"🛡️ تغيّرت معلومات القناة «{meta.get('title') or cid}»"]
    lines.append("ما تغيّر: " + "، ".join(_INFO_LABELS.get(c, c) for c in changed))
    lines.append("الفاعل: " + (actor or "غير معروف — تيليجرام لا يوفّر سجل المشرفين للبوتات"))
    if restored:
        lines.append("✅ استعاد البوت الأصل: " + "، ".join(restored))
    if failed:
        lines.append("⚠️ تعذّر: " + "، ".join(failed) + " — تأكد من صلاحية «تغيير معلومات القناة» للبوت.")
    owner = meta.get("owner_id")
    if owner:
        try:
            await bot.send_message(chat_id=owner, text="\n".join(lines))
        except TelegramError as e:
            logger.error("فشل تنبيه مالك القناة %s: %s", cid, e)


async def check_channel_info(bot, cid_s: str) -> None:
    meta = DATA["channels"].get(cid_s)
    if not meta or not meta.get("protect_info") or not meta.get("snapshot"):
        return
    snap = meta["snapshot"]
    try:
        chat = await bot.get_chat(int(cid_s))
    except TelegramError:
        return
    changed = []
    if (chat.title or "") != (snap.get("title") or ""):
        changed.append("title")
    if (getattr(chat, "description", "") or "") != (snap.get("description") or ""):
        changed.append("description")
    if (getattr(chat, "username", None) or "") != (snap.get("username") or ""):
        changed.append("username")
    if getattr(getattr(chat, "photo", None), "big_file_id", None) != snap.get("photo"):
        changed.append("photo")
    if not changed:
        return
    await restore_and_alert(bot, int(cid_s), changed)


async def refresh_rights_loop(bot) -> None:
    """كل 3 دقايق: يحدّث حالة صلاحيات البوت في كل قناة.

    القناة اللي اتربطت والبوت لسه مش مشرف فيها بتبدأ الحماية لوحدها أول ما
    يترقّى — من غير ما صاحبها يربطها تاني.
    """
    while True:
        await asyncio.sleep(180)
        changed = False
        for cid_s, meta in list(DATA["channels"].items()):
            try:
                member = await bot.get_chat_member(int(cid_s), bot.id)
                status = str(getattr(member, "status", "") or "")
                is_admin = status in ("administrator", "creator")
                if status == "creator":
                    rights = {k: True for k in RIGHT_KEYS}
                else:
                    rights = {k: right_of(member, k) for k in RIGHT_KEYS}
            except TelegramError as e:
                # البوت مش في القناة (اتشال أو القناة اتمسحت): مفيش حماية فعلية،
                # فالحالة لازم تبقى «متوقفة» مش «شغالة» زي ما كانت بتفضل غلط.
                if str(meta.get("protection_ok")) != "False":
                    logger.info("تعذر فحص %s (%s) — الحماية هتتحسب متوقفة", cid_s, str(e)[:80])
                status = ""
                is_admin = False
                rights = {k: False for k in RIGHT_KEYS}
            except Exception as e:
                logger.warning("فحص صلاحيات %s فشل: %s", cid_s, e)
                continue
            now_ok = bool(rights.get("can_delete_messages")) if is_admin else False
            if meta.get("protection_ok") == now_ok and meta.get("is_admin") == is_admin:
                continue
            was_ok = bool(meta.get("protection_ok"))
            meta["protection_ok"] = now_ok
            meta["is_admin"] = is_admin
            meta["rights"] = rights
            changed = True
            logger.info("تحديث حالة الحماية %s: admin=%s protection=%s", cid_s, is_admin, now_ok)
            owner = meta.get("owner_id")
            if now_ok and not was_ok and owner:
                try:
                    await bot.send_message(
                        chat_id=owner,
                        text=("✅ الحماية اشتغلت في «" + (meta.get("title") or cid_s) + "».\n"
                              "البوت بقى مشرف بالصلاحيات المطلوبة — أي محتوى ممنوع هيتحذف "
                              "وتوصلك نسخة منه هنا."),
                    )
                except TelegramError:
                    pass
        if changed:
            save_data(DATA)


async def info_watch_loop(bot) -> None:
    """فحص دوري كل 5 دقائق لمعلومات القنوات المحمية."""
    while True:
        await asyncio.sleep(300)
        for cid_s in list(DATA["channels"].keys()):
            try:
                await check_channel_info(bot, cid_s)
            except Exception as e:
                logger.warning("فحص معلومات القناة %s فشل: %s", cid_s, e)


# ============================================================
# 10. طابور الحذف والنسخ
# ============================================================
MAX_DELETE_QUEUE_PER_CHAT = 1000   # سقف لكل قناة عشان الطابور ما يكبرش بلا حدود
_delete_queue: Dict[str, List[int]] = {}
_delete_queue_dirty = False


def _restore_delete_queue() -> None:
    """يرجّع طابور الحذف المحفوظ على القرص بعد أي إعادة تشغيل."""
    saved = DATA.get("delete_queue") or {}
    if not isinstance(saved, dict):
        return
    for cid_s, ids in saved.items():
        try:
            clean = [int(mid) for mid in (ids or [])][:MAX_DELETE_QUEUE_PER_CHAT]
        except (TypeError, ValueError):
            continue
        if clean:
            _delete_queue[str(cid_s)] = clean
    if _delete_queue:
        logger.info("طابور الحذف رجع بعد إعادة التشغيل: %d قناة.", len(_delete_queue))


def _persist_delete_queue() -> None:
    """يحفظ الطابور في data.json — بيتنادى من حلقة الحذف مرة كل دورة لو فيه تغيير."""
    global _delete_queue_dirty
    DATA["delete_queue"] = {cid_s: list(ids) for cid_s, ids in _delete_queue.items() if ids}
    try:
        save_data(DATA)
        _delete_queue_dirty = False
    except Exception as e:  # مش هنوقف الحذف عشان فشل كتابة الملف
        logger.warning("فشل حفظ طابور الحذف: %s", e)


def enqueue_delete(chat_id: int, message_id: int) -> None:
    global _delete_queue_dirty
    ids = _delete_queue.setdefault(str(chat_id), [])
    if message_id not in ids and len(ids) < MAX_DELETE_QUEUE_PER_CHAT:
        ids.append(message_id)
        _delete_queue_dirty = True


class _DeleteRetry(Exception):
    """خطأ شبكة مؤقت أثناء الحذف: الدفعة رجعت للطابور وهتتعاد في دورة جاية."""

    def __init__(self, message: str, deleted: int = 0) -> None:
        super().__init__(message)
        self.deleted = deleted


async def safe_delete_messages(bot, chat_id: int, ids: List[int]) -> int:
    deleted = 0
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        try:
            await bot.delete_messages(chat_id=chat_id, message_ids=chunk)
            deleted += len(chunk)
        except BadRequest as e:
            logger.warning("فشل حذف دفعة في %s: %s", chat_id, e)
        except TelegramError as e:
            # خطأ شبكة (TimedOut / NetworkError ...) مش خطأ دائم: نرجّع الدفعة للطابور بدل ما نرميها
            logger.warning("تعذر حذف دفعة في %s (خطأ شبكة، هيتعاد المحاولة): %s", chat_id, e)
            for mid in chunk:
                enqueue_delete(chat_id, mid)
            raise _DeleteRetry(str(e), deleted) from e
    return deleted


async def delete_flusher(bot) -> None:
    """يفرّغ طابور الحذف كل ~1.5 ثانية بدفعات (حتى 100 رسالة) مع محاولة فردية عند الفشل."""
    global _delete_queue_dirty
    while True:
        try:
            await asyncio.sleep(1.5)
            for cid in list(_delete_queue.keys()):
                ids = _delete_queue.pop(cid, [])
                if not ids:
                    continue
                _delete_queue_dirty = True
                try:
                    deleted = await safe_delete_messages(bot, int(cid), ids)
                except _DeleteRetry as e:
                    deleted = e.deleted          # الدفعة رجعت للطابور، نجرب تاني في الدورة الجاية
                    continue
                except Exception:
                    for mid in ids:              # أي خطأ غير متوقع: نرجّعهم مش نرميهم
                        enqueue_delete(int(cid), mid)
                    raise
                if deleted < len(ids):
                    for mid in ids:
                        try:
                            await bot.delete_message(chat_id=int(cid), message_id=mid)
                        except BadRequest:
                            pass
                        except TelegramError as e:
                            logger.warning("فشل حذف فردي %s في %s: %s", mid, cid, e)
                if deleted:
                    DATA["counters"]["deleted"] = int(DATA["counters"].get("deleted", 0)) + deleted
            if _delete_queue_dirty:
                _persist_delete_queue()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # زي info_watch_loop: أي عطل في دورة مايقتلش الحلقة
            logger.warning("طابور الحذف تعثر (هيكمل في الدورة الجاية): %s", e)
            await asyncio.sleep(2)


_restore_delete_queue()


# منع معالجة نفس المنشور أكتر من مرة: التحديث المكرر بعد خطأ شبكة، أو وصول نفس
# المنشور مرتين، كان بيخلي البوت يحاول ينسخ رسالة اتحذفت خلاص فيطلع تحذير كاذب
# وتنبيه مكرر للمالك. بنسجّل آخر المنشورات المتعالجة ونتجاهل التكرار.
_handled_posts: Dict[str, int] = {}
_HANDLED_POSTS_MAX = 500


def post_already_handled(chat_id: int, message_id: int, tag: str = "") -> bool:
    key = f"{chat_id}:{message_id}:{tag}"
    if key in _handled_posts:
        return True
    _handled_posts[key] = 1
    while len(_handled_posts) > _HANDLED_POSTS_MAX:
        _handled_posts.pop(next(iter(_handled_posts)))
    return False


async def safe_copy_message(bot, chat_id: int, message_id: int, to_chat_id: int) -> bool:
    # محاولة تانية سريعة لو الخطأ شبكة. أما لو الرسالة نفسها مش موجودة (BadRequest)
    # منضيّعش وقت في تكرار: بنرجّع False والتنبيه بيقول للمالك إن النسخة مش موجودة.
    last_err: Optional[Exception] = None
    for attempt in (1, 2):
        try:
            await bot.copy_message(chat_id=to_chat_id, from_chat_id=chat_id, message_id=message_id)
            if attempt > 1:
                logger.info("نسخ الرسالة %s إلى %s نجح من المحاولة التانية", message_id, to_chat_id)
            return True
        except BadRequest as e:
            last_err = e
            break
        except TelegramError as e:
            last_err = e
            if attempt == 1:
                await asyncio.sleep(0.7)
    logger.warning("فشل نسخ الرسالة %s إلى %s: %s", message_id, to_chat_id, last_err)
    return False


def media_payload(msg):
    """(نوع الوسائط، file_id) من الرسالة نفسها، من غير الاعتماد على بقاء الرسالة في القناة."""
    for attr, kind in (("photo", "photo"), ("video", "video"), ("animation", "animation"),
                       ("audio", "audio"), ("voice", "voice"), ("video_note", "video_note"),
                       ("document", "document")):
        obj = getattr(msg, attr, None)
        if not obj:
            continue
        if kind == "photo":
            try:
                return kind, obj[-1].file_id
            except (IndexError, AttributeError, TypeError):
                continue
        fid = getattr(obj, "file_id", None)
        if fid:
            return kind, fid
    return "", ""


async def send_snapshot_copy(bot, msg, to_chat_id: int) -> bool:
    """نسخة مبنية من محتوى التحديث نفسه: لو الرسالة اتشالت من القناة قبل النسخ
    (أو البوت وصل متأخر) المالك لسه بياخد نسخة من النص/الوسائط."""
    caption = (getattr(msg, "caption", None) or getattr(msg, "text", None) or "").strip()
    kind, file_id = media_payload(msg)
    cap = caption[:1024]
    try:
        if kind == "photo" and file_id:
            await bot.send_photo(chat_id=to_chat_id, photo=file_id, caption=cap)
            return True
        if kind == "video" and file_id:
            await bot.send_video(chat_id=to_chat_id, video=file_id, caption=cap)
            return True
        if kind == "animation" and file_id:
            await bot.send_animation(chat_id=to_chat_id, animation=file_id, caption=cap)
            return True
        if kind == "audio" and file_id:
            await bot.send_audio(chat_id=to_chat_id, audio=file_id, caption=cap)
            return True
        if kind == "voice" and file_id:
            await bot.send_voice(chat_id=to_chat_id, voice=file_id, caption=cap)
            return True
        if kind == "video_note" and file_id:
            await bot.send_video_note(chat_id=to_chat_id, video_note=file_id)
            return True
        if kind == "document" and file_id:
            await bot.send_document(chat_id=to_chat_id, document=file_id, caption=cap)
            return True
        if caption:
            await bot.send_message(chat_id=to_chat_id, text=caption[:4096])
            return True
    except TelegramError as e:
        logger.warning("فشل إرسال نسخة بديلة للرسالة %s: %s", getattr(msg, "message_id", "?"), e)
    return False


async def deliver_copy(bot, msg, chat_id: int, to_chat_id: int) -> bool:
    """نسخة للمالك: الأول نسخ الرسالة الأصلية، ولو مش موجودة (Message_id_invalid)
    بنبعت نسخة من محتوى التحديث نفسه بدل ما النسخة تضيع."""
    if await safe_copy_message(bot, chat_id, msg.message_id, to_chat_id):
        return True
    return await send_snapshot_copy(bot, msg, to_chat_id)


# ============================================================
# 10ب. أوامر الأقفال من داخل القناة (لمالك القناة فقط)
# ============================================================
# تيليجرام ما بيقولش للبوت مين اللي كتب المنشور في القناة (from_user بيكون فاضي
# في منشورات القنوات)، فمالك القناة بيثبت نفسه بضغطة الزرار: الضغط نفسه جاي من
# حساب موثّق، والبوت بيقارنه بمالك القناة المربوطة. أي حد تاني بياخد رفض قصير.
LOCK_ALIASES = {
    "photo": "photo", "photos": "photo", "image": "photo", "images": "photo",
    "pic": "photo", "pics": "photo", "صور": "photo", "صورة": "photo", "صوره": "photo",
    "video": "video", "videos": "video", "فيديو": "video", "فديو": "video",
    "animation": "animation", "gif": "animation", "gifs": "animation",
    "انيميشن": "animation", "جيف": "animation",
    "sticker": "sticker", "stickers": "sticker", "ستيكر": "sticker",
    "ستيكرات": "sticker", "ملصقات": "sticker",
    "video_note": "video_note", "videonote": "video_note", "round": "video_note",
    "دائري": "video_note",
    "document": "document", "documents": "document", "doc": "document", "docs": "document",
    "file": "document", "files": "document", "ملفات": "document", "ملف": "document",
    "voice": "voice", "voice_note": "voice", "صوتية": "voice", "بصمة": "voice",
    "audio": "audio", "music": "audio", "صوت": "audio", "اغاني": "audio", "أغاني": "audio",
    "text": "text", "texts": "text", "نص": "text", "نصوص": "text", "رسائل": "text",
    "all": "all", "everything": "all", "الكل": "all", "كل": "all",
}
LOCK_LABELS = dict(LOCK_TYPES)
LOCK_COMMANDS = {"lock", "unlock", "locks", "lockdown", "unlockdown", "lockall", "unlockall"}

# عبارات عربية كاملة بتتطابق قبل تقسيم الكلام لكلمات (عشان «الرسائل الصوتية» تبقى
# صوتية مش «رسائل» + «صوتية»). الأطول بياخد الأولوية.
LOCK_PHRASES = {
    "الرسائل الصوتية": "voice", "رسائل صوتيه": "voice", "الرسائل الصوتيه": "voice",
    "رسائل صوتيه": "voice", "رسالة صوتية": "voice", "رساله صوتيه": "voice",
    "الفيديو الدائري": "video_note", "فيديو دائري": "video_note", "الفديو الدائري": "video_note",
    "الستيكرات": "sticker", "ستيكرات": "sticker", "الملصقات": "sticker", "ملصقات": "sticker",
    "الانيميشن": "animation", "انيميشن": "animation",
    "الصور": "photo", "صور": "photo",
    "الفيديو": "video", "فديو": "video", "فيديو": "video",
    "الملفات": "document", "ملفات": "document",
    "الصوتيات": "audio", "صوتيات": "audio",
    "النصوص": "text", "نصوص": "text",
    "الرسائل": "text", "رسائل": "text",
    "الكل": "all", "كل": "all",
}
# كلمات زيادة مبتتحسبش نوع — بتتشال من الأمر
LOCK_FILLER = {"و", "او", "أو", "كمان", "بس", "دلوقتي", "من", "فضلك", "لو", "سمحت"}


def lock_help_text() -> str:
    return ("🔐 أوامر الأقفال من جوه القناة\n\n"
            "اكتب بالعربي عادي، من غير سلاش:\n"
            "• قفل الصور / فتح الصور\n"
            "• قفل الفيديو / فتح الفيديو\n"
            "• قفل الستيكرات (أو الملصقات) / فتح الستيكرات\n"
            "• قفل الفيديو الدائري / فتح الفيديو الدائري\n"
            "• قفل الملفات / فتح الملفات\n"
            "• قفل الرسائل الصوتية / فتح الرسائل الصوتية\n"
            "• قفل الصوتيات / فتح الصوتيات\n"
            "• قفل النصوص / فتح النصوص\n"
            "• قفل الكل / فتح الكل\n\n"
            "أكتر من نوع مرة واحدة: قفل الصور والستيكرات\n"
            "أوامر السلاش شغالة برضه: /lock photo /unlock photo /locks /lockdown /unlockdown\n"
            "التنفيذ بيتم بعد ما مالك القناة يأكد بزرار.")


def parse_channel_command(text: str):
    """يرجع (command, rest) لو النص أمر أقفال، وإلا None.

    بيفهم حاجتين: العربي العادي («قفل الصور» / «فتح الصور») وأوامر السلاش.
    العربي مبيمسكش أي رسالة إلا لو النوع اللي فيها مفهوم — عشان بوست عادي
    زي «قفل القناة مؤقتاً» ميتعاملش كأمر ويتشالش من القناة.
    """
    t = (text or "").strip()
    if not t:
        return None
    if t.startswith("/"):
        head, _, rest = t[1:].partition(" ")
        cmd = head.split("@", 1)[0].strip().lower()
        if cmd not in LOCK_COMMANDS:
            return None
        return cmd, rest.strip()
    first, _, rest = t.partition(" ")
    verb = first.strip()
    if verb in ("قفل", "اقفل", "أقفل", "اقفلي", "أقفلي"):
        mode = "lock"
    elif verb in ("فتح", "افتح", "أفتح", "افتحي"):
        mode = "unlock"
    else:
        return None
    keys, unknown = parse_lock_keys(rest)
    if not keys or unknown:
        return None  # مش أمر واضح: نسيبه منشور عادي
    return mode, rest.strip()


def parse_lock_keys(arg: str):
    """يرجع (keys, unknown) — بيفهم العربي بأشكاله والإنجليزي."""
    s = " " + (arg or "").strip() + " "
    for ch in ("،", ",", "+"):
        s = s.replace(ch, " ")
    s = s.replace(" و", " ")
    s = re.sub(r"\s+", " ", s).strip()
    keys: List[str] = []
    unknown: List[str] = []
    for phrase in sorted(LOCK_PHRASES, key=len, reverse=True):
        if phrase in s:
            k = LOCK_PHRASES[phrase]
            if k not in keys:
                keys.append(k)
            s = s.replace(phrase, " ")
    for w in s.split():
        w = w.strip()
        if not w:
            continue
        k = LOCK_ALIASES.get(w.lower())
        if not k and w.startswith("ال"):
            k = LOCK_ALIASES.get(w[2:].lower())
        if k:
            if k not in keys:
                keys.append(k)
        elif w in LOCK_FILLER:
            continue
        else:
            unknown.append(w)
    return keys, unknown


def _lock_order(keys: List[str]) -> List[str]:
    """ترتيب الأنواع زي ما هي معروضة في البوت (مش ترتيب اللي كتبه)."""
    order = list(DEFAULT_LOCKS.keys())
    return [k for k in order if k in keys]


def locks_status_text(chat_id: int) -> str:
    locks = get_locks(chat_id)
    locked = [LOCK_LABELS[k] for k in DEFAULT_LOCKS if locks.get(k)]
    opened = [LOCK_LABELS[k] for k in DEFAULT_LOCKS if not locks.get(k)]
    lines = ["🔐 حالة الأقفال في القناة:",
             "🔒 مقفول: " + ("، ".join(locked) if locked else "مفيش"),
             "🔓 مفتوح: " + ("، ".join(opened) if opened else "مفيش")]
    if is_lockdown(chat_id):
        lines.append("⛔ القفل الكامل: مفعّل — كل المنشورات بتتمسح.")
    return "\n".join(lines)


def apply_lock_op(chat_id: int, mode: str, keys: List[str]) -> str:
    """ينفّذ الأمر ويرجع نص التأكيد اللي بيتكتب في القناة."""
    meta = DATA["channels"].setdefault(str(chat_id), {})
    if mode == "lockdown":
        meta["lockdown"] = True
        save_data(DATA)
        return "تم القفل ✅ — القفل الكامل"
    if mode == "unlockdown":
        meta["lockdown"] = False
        save_data(DATA)
        return "تم الفتح ✅ — القفل الكامل"
    value = (mode == "lock")
    targets = list(DEFAULT_LOCKS.keys()) if "all" in keys else _lock_order([k for k in keys if k in DEFAULT_LOCKS])
    meta.setdefault("locks", {})
    for k in targets:
        meta["locks"][k] = value
    save_data(DATA)
    labels = "، ".join(LOCK_LABELS.get(k, k) for k in targets)
    return ("تم القفل ✅ — " if value else "تم الفتح ✅ — ") + labels


def lock_prompt_text(mode: str, keys: List[str]) -> str:
    if mode == "lockdown":
        return "⛔ قفل كامل للقناة: كل المنشورات هتتمسح لحد ما توقفه.\nللتأكيد اضغط الزرار — مالك القناة بس."
    if mode == "unlockdown":
        return "✅ إيقاف القفل الكامل.\nللتأكيد اضغط الزرار — مالك القناة بس."
    targets = list(DEFAULT_LOCKS.keys()) if "all" in keys else _lock_order([k for k in keys if k in DEFAULT_LOCKS])
    labels = "، ".join(LOCK_LABELS.get(k, k) for k in targets)
    if mode == "lock":
        return f"🔐 قفل: {labels}\nللتأكيد اضغط الزرار — مالك القناة بس."
    return f"🔓 فتح: {labels}\nللتأكيد اضغط الزرار — مالك القناة بس."


async def ask_lock_confirm(bot, chat_id: int, mode: str, keys: List[str]) -> None:
    token = os.urandom(3).hex()
    ops = DATA.setdefault("lock_ops", {})
    now = time.time()
    for t in [t for t, v in list(ops.items()) if now - float(v.get("ts", 0) or 0) > 3600]:
        ops.pop(t, None)
    ops[token] = {"cid": chat_id, "mode": mode, "keys": list(keys), "ts": now}
    save_data(DATA)
    await bot.send_message(
        chat_id, lock_prompt_text(mode, keys),
        reply_markup=InlineKeyboardMarkup([[btn("✅ تأكيد", SUCCESS, callback_data=f"chlk:{token}")]]),
    )


async def handle_lock_command(bot, chat_id: int, msg, cmd: str, arg: str) -> None:
    # الأمر نفسه بيتشال من القناة عشان ميفضلش أرشيف أوامر
    enqueue_delete(chat_id, msg.message_id)

    if cmd == "locks":
        await bot.send_message(chat_id, locks_status_text(chat_id))
        return

    if cmd in ("lockdown", "unlockdown"):
        await ask_lock_confirm(bot, chat_id, cmd, [])
        return

    if cmd in ("lockall", "unlockall") and not arg:
        arg = "all"

    mode = "lock" if cmd in ("lock", "lockall") else "unlock"
    keys, unknown = parse_lock_keys(arg)
    if unknown:
        await bot.send_message(chat_id, "❌ مش عارف: " + "، ".join(unknown) + "\n\n" + lock_help_text())
        return
    if not keys:
        await bot.send_message(chat_id, lock_help_text())
        return
    await ask_lock_confirm(bot, chat_id, mode, keys)


async def handle_lock_confirm(q, data: str, context: ContextTypes.DEFAULT_TYPE) -> None:
    token = data.split(":", 1)[1] if ":" in data else ""
    ops = DATA.get("lock_ops") or {}
    op = ops.get(token)
    if not op:
        await q.answer("الطلب ده انتهت صلاحيته — ابعت الأمر تاني.", show_alert=True)
        return
    cid = op.get("cid")
    meta = get_channel(cid)
    if not meta:
        await q.answer("القناة مش مربوطة.", show_alert=True)
        return
    owner = meta.get("owner_id")
    if not owner or int(q.from_user.id) != int(owner):
        await q.answer("❌ الأمر ده لمالك القناة بس.", show_alert=True)
        return
    text = apply_lock_op(cid, op.get("mode") or "lock", list(op.get("keys") or []))
    ops.pop(token, None)
    DATA["lock_ops"] = ops
    save_data(DATA)
    logger.info("أمر قفل من جوه القناة %s نفّذه المالك: %s", cid, text)
    try:
        await q.message.edit_text(text)
    except Exception:
        try:
            await context.bot.send_message(cid, text)
        except Exception:
            pass
    await q.answer()


# ============================================================
# 11. حماية المنشورات
# ============================================================
async def on_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.channel_post or update.edited_channel_post
    if not msg:
        return
    chat_id = msg.chat_id
    meta = get_channel(chat_id)
    if not meta:
        return  # قناة غير مربوطة بالبوت

    # منشور البوت نفسه (تأكيدات الأقفال/التنبيهات): مش بنعالجه ومش بنحذفه
    if msg.from_user and msg.from_user.id == context.bot.id:
        return

    # أوامر الأقفال من جوه القناة — قبل أي فحص قفل، عشان تشتغل حتى في القفل الكامل
    if update.edited_channel_post is None:
        _cmd = parse_channel_command(msg.text or "")
        if _cmd:
            await handle_lock_command(context.bot, chat_id, msg, _cmd[0], _cmd[1])
            return

    # نفس المنشور/نفس التعديل اتعالج قبل كده؟ نتجاهله بدل ما نكرر النسخ والحذف والتنبيه
    edit_tag = ""
    if update.edited_channel_post is not None:
        edit_tag = f"e{getattr(msg, 'edit_date', None)}"
    if post_already_handled(chat_id, msg.message_id, edit_tag):
        return

    # رصد تغيير معلومات القناة عبر رسائل الخدمة
    if (getattr(msg, "new_chat_title", None) or getattr(msg, "new_chat_photo", None)
            or getattr(msg, "delete_chat_photo", None)):
        if meta.get("protect_info") and meta.get("snapshot"):
            changed = []
            if getattr(msg, "new_chat_title", None):
                changed.append("title")
            if getattr(msg, "new_chat_photo", None) or getattr(msg, "delete_chat_photo", None):
                changed.append("photo")
            await restore_and_alert(context.bot, chat_id, changed)
            enqueue_delete(chat_id, msg.message_id)
        return

    # قفل القناة كاملة
    if is_lockdown(chat_id):
        enqueue_delete(chat_id, msg.message_id)
        return

    # أقفال الأنواع
    kind = media_kind(msg)
    if not get_locks(chat_id).get(kind, False):
        return

    # الاستثناء بمعرّف موثّق فقط
    if msg.from_user and is_trusted(chat_id, msg.from_user.id):
        return
    if meta.get("owner_id") and msg.from_user and msg.from_user.id == meta.get("owner_id"):
        return

    sig = (getattr(msg, "author_signature", None) or "").strip()

    # تحديد الناشر: from_user معرّف موثّق ويُبنى عليه القرار
    punish_note = ""
    if msg.from_user:
        author_uid = msg.from_user.id
    else:
        author_uid = match_admin_by_sig(chat_id, sig)  # للعرض فقط
        if getattr(msg, "forward_origin", None) is not None:
            punish_note = ("⚠️ المنشور موجّه والهوية غير موثقة لدى تيليجرام — "
                           "حُذف المحتوى ولم تُطبق أي عقوبة.")
        elif sig:
            punish_note = ("⚠️ الهوية مستندة للتوقيع فقط (نص قابل للتزوير) — "
                           "حُذف المحتوى ولم تُطبق أي عقوبة.")
        else:
            punish_note = "⚠️ هوية الناشر مجهولة — حُذف المحتوى ولم تُطبق أي عقوبة."

    # نسخة من المحتوى لمالك القناة قبل الحذف
    copied = False
    owner = meta.get("owner_id")
    if DATA["settings"].get("copy_enabled") and owner:
        copied = await deliver_copy(context.bot, msg, chat_id, owner)

    enqueue_delete(chat_id, msg.message_id)

    # عقوبة الناشر
    punish_line = ""
    entry = DATA["trusted"].get(f"{chat_id}:{author_uid}") if author_uid else None
    if punish_note:
        punish_line = punish_note
    elif author_uid and entry and entry.get("added_by_bot"):
        try:
            _m = await context.bot.get_chat_member(chat_id, author_uid)
            editable = getattr(_m, "can_be_edited", False) is True
        except Exception:
            editable = False
        if not editable:
            punish_line = ("⚠️ لم يؤكد تيليجرام أن البوت يستطيع تعديل هذا المشرف — لم تُطبق عقوبة. "
                           "(تيليجرام لا يسمح بتنزيل مشرف لم يرقِّه البوت.)")
        else:
            ok1 = ok2 = False
            is_channel = getattr(getattr(msg, "chat", None), "type", "") == ChatType.CHANNEL
            try:
                await context.bot.promote_chat_member(
                    chat_id=chat_id, user_id=author_uid,
                    can_post_messages=False, can_edit_messages=False,
                    can_delete_messages=False, can_manage_chat=False,
                    can_manage_video_chats=False, can_restrict_members=False,
                    can_promote_members=False, can_change_info=False,
                    can_invite_users=False, is_anonymous=False,
                )
                ok1 = True
            except TelegramError as e:
                logger.error("فشل تنزيل الأدمن %s من %s: %s", author_uid, chat_id, e)
            if not is_channel:
                # الكتم (restrict) متاح في الجروبات فقط — تيليجرام بيرفضه داخل القنوات
                try:
                    await context.bot.restrict_chat_member(
                        chat_id=chat_id, user_id=author_uid,
                        permissions=ChatPermissions(
                            can_send_messages=False, can_send_audios=False,
                            can_send_documents=False, can_send_photos=False,
                            can_send_videos=False, can_send_video_notes=False,
                            can_send_voice_notes=False, can_send_polls=False,
                            can_send_other_messages=False,
                            can_add_web_page_previews=False,
                            can_invite_users=False, can_pin_messages=False,
                            can_manage_topics=False,
                        ),
                    )
                    ok2 = True
                except TelegramError as e:
                    logger.error("فشل كتم الأدمن %s في %s: %s", author_uid, chat_id, e)
            if ok1 or ok2:
                DATA["trusted"].pop(f"{chat_id}:{author_uid}", None)
                DATA["counters"]["punished"] = int(DATA["counters"].get("punished", 0)) + 1
                save_data(DATA)
            if is_channel:
                if ok1:
                    punish_line = ("👮 الناشر أدمن أضافه البوت — سُحبت كل صلاحياته. "
                                   "(تيليجرام مش بيسمح بكتم مشرف جوه قناة، فسحب الصلاحيات هو أقصى عقوبة.)")
                else:
                    punish_line = ("⚠️ حاول البوت سحب صلاحيات الأدمن لكن تيليجرام رفض — "
                                   "تأكد أن البوت مشرف بصلاحية «إضافة مشرفين».")
            elif ok1 and ok2:
                punish_line = "👮 الناشر أدمن أضافه البوت — سُحبت كل صلاحياته وكُتم تمامًا."
            else:
                punish_line = ("⚠️ حاول البوت سحب صلاحيات الأدمن وكتمه لكن تيليجرام رفض — "
                               "تأكد أن البوت مشرف بصلاحية «إضافة مشرفين».")
    elif author_uid:
        try:
            member = await context.bot.get_chat_member(chat_id, author_uid)
            foreign_admin = getattr(member, "status", "") == "administrator"
        except TelegramError:
            foreign_admin = False
        if foreign_admin:
            punish_line = ("⚠️ الناشر مشرف لكن البوت ليس من رقّاه — تيليجرام لا يسمح للبوت بتنزيل "
                           "مشرف لم يرقِّه هو.\nالحل: احذفه يدويًا من المشرفين ثم أضفه من زر "
                           "«👮 إضافة أدمن» في لوحة القناة ليتحكم البوت فيه.")

    # التنبيه الكامل
    chan_line = f"القناة: {meta.get('title') or ''}"
    if meta.get("username"):
        chan_line += f" (@{meta['username']})"
    chan_line += f" | ID: {chat_id}"
    lines = [
        "🗑️ تم حذف محتوى محظور",
        chan_line,
        f"الناشر: {sender_info(msg, chat_id)}",
    ]
    sc = getattr(msg, "sender_chat", None)
    if sc is not None and sc.id != chat_id:
        via = f"عبر قناة: {sc.title or ''}"
        via += f" (@{sc.username})" if getattr(sc, "username", None) else f" | ID: {sc.id}"
        lines.append(via)
    lines += [
        f"النوع: {media_type_label(msg)} ({kind})",
        f"الأبعاد/الحجم: {media_size_label(msg)}",
        f"وقت النشر: {msg.date.strftime('%Y-%m-%d %H:%M:%S UTC') if msg.date else '-'}",
        f"رقم الرسالة: {msg.message_id}",
        f"الرابط: {message_link(chat_id, msg.message_id)}",
        f"مصدر التوجيه: {forward_desc(msg)}",
        f"الكابشن: {(msg.caption or '-').strip()[:150]}",
        f"تم النسخ لك: {'نعم' if copied else 'لا'}",
    ]
    if not copied and DATA["settings"].get("copy_enabled") and owner:
        lines.append("⚠️ النسخة نفسها مش موجودة: الرسالة كانت اتحذفت من القناة قبل ما البوت ينسخها "
                     "أو النسخ فشل مرتين. الرابط فوق للمراجعة اليدوية.")
    if punish_line:
        lines.append(punish_line)

    uid_part = author_uid or 0
    kb = InlineKeyboardMarkup([
        [btn("⬇️ تنزيله من الإدارة", DANGER, callback_data=f"dl_admin:{chat_id}:{msg.message_id}:{uid_part}")],
        [btn("🚫 تنزيله وحظره", DANGER, callback_data=f"dl_ban:{chat_id}:{msg.message_id}:{uid_part}")],
        [btn("🔒 قفل القناة", PRIMARY, callback_data=f"lock:{chat_id}")],
        [btn("تجاهل", PRIMARY, callback_data="ignore")],
    ])
    if not owner:
        return
    try:
        await context.bot.send_message(chat_id=owner, text="\n".join(lines),
                                       reply_markup=kb, disable_web_page_preview=True)
    except TelegramError as e:
        logger.error("فشل إرسال التنبيه لمالك القناة %s: %s", owner, e)


async def on_join_request(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    req = update.chat_join_request
    if not req:
        return
    chat_id = req.chat.id
    if not get_channel(chat_id):
        return
    if is_lockdown(chat_id):
        try:
            await context.bot.decline_chat_join_request(chat_id=chat_id, user_id=req.from_user.id)
        except TelegramError as e:
            logger.warning("فشل رفض طلب انضمام: %s", e)


# ============================================================
# 12. أوامر عامة
# ============================================================
HELP_TEXT = (
    "🛡️ بوت حماية القنوات\n\n"
    "إيه اللي بيعمله:\n"
    "• بيمسح أي صورة/فيديو/GIF/ستيكر ينشره أدمن في قناتك (الوسائط المرئية مقفولة افتراضيًا).\n"
    "• بيبعتلك نسخة من المحتوى المحذوف + بيانات الناشر كاملة في الخاص.\n"
    "• لو الأدمن من اللي اترفعوا من البوت، بيسحب كل صلاحياته ويكتمه تلقائيًا.\n"
    "• بيحمي اسم القناة ووصفها وصورتها ويرجّعهم لو حد غيّرهم.\n"
    "• فيه قفل كامل للقناة يمسح كل حاجة ويرفض طلبات الانضمام.\n\n"
    "خطوات التشغيل:\n"
    "1) ضيف البوت مشرف في قناتك.\n"
    "2) فعّل للبوت الصلاحيات دي (البوت بيقولها بالتفصيل لحظة الربط):\n"
    "   مطلوبة: حذف الرسائل، تقييد الأعضاء.\n"
    "   اختيارية: تغيير معلومات القناة، دعوة المستخدمين، إضافة مشرفين، والنشر.\n"
    "ℹ️ مالك البوت (المشغّل) يقدر ينشر إعلانات في القنوات المربوطة.\n"
    "3) اضغط «➕ ربط قناة» وابعت لينك القناة أو يوزرها.\n\n"
    "أوامر: /start القائمة • /cancel إلغاء • /help المساعدة\n"
    "أوامر من جوه القناة (لمالكها): /lock و/unlock و/locks و/lockdown و/unlockdown — البوت بيسأل تأكيد بزرار الأول.\n\n"
    f"💬 محتاج مساعدة؟ اضغط «الدعم الفني» وهيفتح شات مباشر مع صاحب البوت (@{SUPPORT_USERNAME})."
)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    remember_user(user)
    if not await ensure_subscribed(update, context):
        return
    is_op = is_operator(user.id)
    text = "🛡️ أهلاً بيك في بوت حماية القنوات."
    if is_op:
        text += "\nأنت مالك البوت — عندك لوحة تحكم كاملة."
    text += "\n\nاختار من القائمة:"
    if await send_rich_menu(user.id, context):
        return
    await update.message.reply_text(text, reply_markup=main_menu_kb(user.id))


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    remember_user(update.effective_user)
    await reply_screen(update, context, HELP_TEXT, main_menu_kb(update.effective_user.id))


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.clear()
    await reply_screen(update, context, "تم الإلغاء.", main_menu_kb(update.effective_user.id))


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not await ensure_subscribed(update, context):
        return
    chans = user_channels(user.id)
    lines = ["📊 حالتك", f"القنوات المربوطة: {len(chans)}"]
    for cid in chans:
        meta = get_channel(cid) or {}
        lines.append(f"• {meta.get('title') or cid} — {'🔒 مقفلة' if meta.get('lockdown') else '🔓 مفتوحة'}")
    await update.message.reply_text("\n".join(lines), reply_markup=main_menu_kb(user.id))


# ============================================================
# 13. ربط القنوات
# ============================================================
def parse_chat_target(raw: str):
    """يحوّل لينك/يوزر/ID إلى (نوع، قيمة)."""
    t = (raw or "").strip()
    for prefix in ("https://", "http://"):
        if t.lower().startswith(prefix):
            t = t[len(prefix):]
    for host in ("t.me/", "telegram.me/", "www.t.me/"):
        if t.lower().startswith(host):
            t = t[len(host):]
    if t.startswith("joinchat/"):
        return "invite", t[len("joinchat/"):]
    if "/" in t:
        t = t.split("/", 1)[0]
    if t.startswith("+"):
        return "invite", t[1:]
    if t.startswith("@"):
        t = t[1:]
    if t.lstrip("-").isdigit():
        return "id", int(t)
    return "username", t


async def resolve_chat(context, raw: str):
    """يرجع (chat, error)."""
    kind, value = parse_chat_target(raw)
    if kind == "invite":
        return None, "روابط الدعوة الخاصة مش مدعومة — ابعت يوزر القناة العام (@name) أو ID القناة."
    try:
        if kind == "id":
            chat = await context.bot.get_chat(value)
        else:
            chat = await context.bot.get_chat("@" + value)
        return chat, None
    except TelegramError as e:
        return None, f"تعذر إيجاد القناة: {e}\nتأكد إن البوت عضو/مشرف فيها وإن اليوزر صحيح."


async def prompt_link_channel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    await q.answer()
    context.user_data["awaiting_channel_link"] = True
    await safe_edit(
        q,
        "➕ ربط قناة\n\n"
        "أي مشرف في القناة أو مالكها يقدر يربطها — مش لازم تكون المالك.\n\n"
        "1) ضيف البوت مشرف في القناة.\n"
        "2) فعّل له الصلاحيات دي:\n\n"
        + perms_requirements_text() + "\n\n"
        "ابعت يوزر القناة (@name) أو لينكها (https://t.me/name) أو ID.\n"
        "أو /cancel للإلغاء.",
        reply_markup=InlineKeyboardMarkup([[btn("🔙 رجوع", PRIMARY, callback_data="main_menu")]]),
    )


async def handle_channel_link_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """ربط القناة: بيتم على طول لأي حد — من غير ما نقفله.

    بعد الربط بنقول له حالة الحماية الحقيقية: لو البوت مش مشرف، بنطلب ترقيته
    بالصلاحيات بالاسم، والحماية بتشتغل لوحدها أول ما يترقّى (مفيش ربط تاني).
    """
    user = update.effective_user
    raw = (update.message.text or "").strip()
    context.user_data.pop("awaiting_channel_link", None)

    chat, err = await resolve_chat(context, raw)
    if err:
        await update.message.reply_text("❌ " + err)
        return
    if getattr(chat, "type", "") != ChatType.CHANNEL:
        await update.message.reply_text("❌ ده مش قناة. البوت بيحمي القنوات بس.")
        return

    existing = get_channel(chat.id)
    if existing and existing.get("owner_id") != user.id:
        await update.message.reply_text(
            "ℹ️ القناة دي مربوطة بالبوت بالفعل من حساب تاني ("
            + user_label(existing.get("owner_id")) + ").\n"
            "الحماية شغالة عليها عادي — مفيش داعي تربطها تاني.\n"
            "لو عايز تديرها من حسابك: صاحب الحساب ده يفصلها من «قنواتي» ← «فصل القناة»، "
            "وبعدها تربطها إنت."
        )
        return

    # حالة البوت نفسه في القناة (مش شرط للربط — بس بنقولها بصراحة)
    r = await bot_rights(context.bot, chat.id)
    bot_present = bool(r.get("status"))
    bot_admin = bool(r.get("is_admin"))
    protection_ok = bool(r.get("can_delete_messages"))

    # دور اللي بيربط: للعرض والتوضيح بس، مش شرط للربط
    linker_role = ""
    try:
        _m = await context.bot.get_chat_member(chat.id, user.id)
        linker_role = str(getattr(_m, "status", "") or "")
    except TelegramError:
        linker_role = ""

    snapshot = None
    if protection_ok and r.get("can_change_info"):
        try:
            snapshot = await take_info_snapshot(context.bot, chat.id)
        except TelegramError:
            snapshot = None

    DATA["channels"][str(chat.id)] = {
        "owner_id": user.id,
        "title": chat.title or "",
        "username": getattr(chat, "username", None) or "",
        "invite_link": getattr(chat, "invite_link", None) or "",
        "added_at": utcnow_str(),
        "locks": dict(DEFAULT_LOCKS),
        "lockdown": False,
        "protect_info": bool(snapshot),
        "snapshot": snapshot,
        "rights": {k: bool(r.get(k)) for k in RIGHT_KEYS},
        "is_admin": bot_admin,
        "linker_role": linker_role,
        "protection_ok": protection_ok,
        "can_post": bool(r.get("can_post_messages")),
    }
    save_data(DATA)

    link = channel_link(get_channel(chat.id), chat.id)
    lines = [f"✅ تم ربط القناة: {chat.title}", f"🔗 {link}", ""]

    if not bot_present:
        lines.append("🛑 البوت مش موجود في القناة لسه — يعني مفيش حماية دلوقتي.")
        lines.append("")
        lines.append("ارفع البوت مشرف من: القناة ← Administrators ← Add Admin ← @eskethwerbot")
        lines.append("وفعّل له الصلاحيات دي:")
        lines.append("")
        lines.append(perms_requirements_text())
        lines.append("")
        lines.append("أول ما ترفعه مشرف، الحماية بتشتغل لوحدها في خلال ٣ دقايق — "
                     "مش محتاج تربط القناة تاني.")
    elif not bot_admin:
        lines.append("🛑 البوت عضو في القناة بس مش مشرف — يعني مفيش حماية دلوقتي.")
        lines.append("")
        lines.append("ارفع البوت مشرف من: القناة ← Administrators ← Add Admin ← @eskethwerbot")
        lines.append("وفعّل له الصلاحيات دي:")
        lines.append("")
        lines.append(perms_requirements_text())
        lines.append("")
        lines.append("أول ما ترفعه مشرف، الحماية بتشتغل لوحدها في خلال ٣ دقايق — "
                     "مش محتاج تربط القناة تاني.")
    else:
        missing_required = perms_missing(r, required_only=True)
        if missing_required:
            lines.append("🛑 الحماية متوقفة: البوت مشرف بس ناقصه صلاحية مطلوبة ("
                         + "، ".join(missing_required) + ").")
            lines.append("من غيرها البوت مش قادر يمسح أي محتوى — القناة مربوطة، "
                         "لكن مفيش حماية فعلية دلوقتي.")
            lines.append("فعّلها من Administrators ← البوت ← الصلاحيات، وبعدين اضغط "
                         "«🔄 إعادة فحص الصلاحيات» في لوحة القناة.")
        else:
            lines.append("الحماية شغالة دلوقتي: أي وسائط مرئية ينشرها أدمن هتتحذف "
                         "وتوصلك نسخة منها هنا.")
        if r.get("can_change_info"):
            lines.append("🛡️ حماية معلومات القناة مفعّلة (الاسم/الوصف/الصورة).")
        else:
            lines.append("ℹ️ حماية معلومات القناة متوقفة — البوت مش معاه صلاحية "
                         "«تغيير معلومات القناة».")
        lines.append("")
        lines.append(perms_status_text(r))
        miss_opt = perms_missing(r)
        if miss_opt:
            lines.append("")
            lines.append("ℹ️ صلاحيات اختيارية مش مفعّلة: " + "، ".join(miss_opt)
                         + " — المميزات المرتبطة بيها هتفضل مقفولة لحد ما تتفعّل.")

    if linker_role and linker_role not in ("administrator", "creator"):
        lines.append("")
        lines.append("ℹ️ إنت مش مشرف في القناة، فالربط اتحفظ باسمك — بس الترقية محتاجة "
                     "مشرف أو مالك القناة يعملها.")

    lines.append("")
    lines.append("ℹ️ مالك البوت (المشغّل) يقدر ينشر إعلانات في القنوات المربوطة، "
                 "والرسالة بتظهر في القناة باسم البوت. الحماية مش متأثرة بيها.")

    await update.message.reply_text("\n".join(lines),
                                    reply_markup=channel_panel_kb(str(chat.id)))


# ============================================================
# 14. أزرار لوحة القناة
# ============================================================
async def show_channel_panel(q, cid: str) -> None:
    meta = get_channel(cid)
    if not meta:
        await q.answer("القناة مش مربوطة.", show_alert=True)
        return
    prot = meta.get("protection_ok")
    if prot is True:
        prot_line = "🟢 الحماية شغالة (البوت قادر يحذف الرسائل)."
    elif prot is False:
        prot_line = ("🛑 الحماية متوقفة: البوت مش قادر يحذف الرسائل — صلاحية «حذف الرسائل» "
                     "مش مفعّلة. اضغط «إعادة فحص الصلاحيات» بعد ما تفعّلها.")
    else:
        prot_line = "❓ حالة الحماية غير معروفة — اضغط «فحص الصلاحيات»."
    text = (f"📢 {meta.get('title') or cid}\n"
            f"🔗 {channel_link(meta, cid)}\n\n"
            f"{prot_line}\n\n"
            "الممنوع 🚫 بيتحذف فورًا، والمسموح ✅ بيعدي.")
    await safe_edit(q, text, reply_markup=channel_panel_kb(cid))


async def show_bypass_panel(q, cid: str) -> None:
    meta = get_channel(cid) or {}
    prefix = f"{cid}:"
    rows = []
    count = 0
    for key, info in DATA["trusted"].items():
        if not key.startswith(prefix) or not info.get("exempt"):
            continue
        uid = key.split(":", 1)[1]
        name = info.get("first_name") or info.get("username") or uid
        un = f" (@{info['username']})" if info.get("username") else ""
        rows.append([btn(f"❌ إزالة: {name}{un}"[:60], DANGER, callback_data=f"bypdel:{cid}:{uid}")])
        count += 1
    rows.append([btn("➕ إضافة مستثنى", SUCCESS, callback_data=f"bypadd:{cid}")])
    rows.append([btn("🔙 رجوع", PRIMARY, callback_data=f"chan:{cid}")])
    text = (f"🛡️ المستثنون من القيود في «{meta.get('title') or cid}»: {count}\n"
            "المستثنى يقدر ينشر أي نوع حتى لو مقفول — محتواه مش هيتحذف ومش هيتعاقب.\n"
            "⚠️ الاستثناء بمعرّف تيليجرام الموثّق فقط: لو نشر «باسم القناة» مجهولًا، هويته مش هتوصل وهيتحذف محتواه.\n"
            "قفل القناة الكاملة بيحذف كل حاجة بلا استثناء.")
    await safe_edit(q, text, reply_markup=InlineKeyboardMarkup(rows))


async def admin_user_input_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """يرفع أدمن بصلاحية النشر فقط بعد زر «👮 إضافة أدمن»."""
    cid = context.user_data.pop("awaiting_admin_user", None)
    if not cid:
        return
    user = update.effective_user
    if not (owns_channel(user.id, cid) or is_operator(user.id)):
        return

    fo = getattr(update.message, "forward_origin", None)
    if fo is not None and type(fo).__name__ == "MessageOriginUser":
        uid = fo.sender_user.id
        target_user = fo.sender_user
        try:
            await context.bot.get_chat_member(int(cid), uid)
        except TelegramError:
            await update.message.reply_text("❌ صاحب الرسالة الموجهة مش مشترك في القناة — ضيفه الأول.")
            return
    else:
        text = (update.message.text or "").strip()
        uid, target_user, err = await resolve_user_in_channel(context, int(cid), text)
        if err:
            await update.message.reply_text("❌ " + err)
            return

    if getattr(target_user, "is_bot", False):
        await update.message.reply_text("❌ مينفعش ترفع بوت بالطريقة دي.")
        return
    try:
        await context.bot.promote_chat_member(
            chat_id=int(cid), user_id=uid,
            can_post_messages=True, can_edit_messages=False,
            can_delete_messages=False, can_manage_chat=False,
            can_manage_video_chats=False, can_restrict_members=False,
            can_promote_members=False, can_change_info=False,
            can_invite_users=False, is_anonymous=False,
        )
    except TelegramError as e:
        report = await bot_rights_report(context.bot, int(cid))
        note = await grant_rights_note(context.bot, int(cid))
        await update.message.reply_text(f"❌ فشلت الترقية: {e}\n\n{report}{note}")
        return
    DATA["trusted"][f"{cid}:{uid}"] = {
        "username": getattr(target_user, "username", None) or "",
        "first_name": getattr(target_user, "first_name", None) or "",
        "added_by_bot": True,
        "exempt": False,
    }
    save_data(DATA)
    name = getattr(target_user, "first_name", None) or getattr(target_user, "username", None) or str(uid)
    await update.message.reply_text(
        f"✅ تم رفع {name} أدمن بصلاحية النشر فقط (بدون تعديل أو حذف أو تغيير معلومات القناة).\n"
        "هو تحت رقابة البوت: لو نشر محتوى محظور، المحتوى هيتحذف وتتسحب كل صلاحياته ويتكتم.",
        reply_markup=channel_panel_kb(cid),
    )


async def bypass_user_input_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """يسجّل مستثنى من القيود بمعرّف موثّق."""
    cid = context.user_data.pop("awaiting_bypass_user", None)
    if not cid:
        return
    user = update.effective_user
    if not (owns_channel(user.id, cid) or is_operator(user.id)):
        return
    fo = getattr(update.message, "forward_origin", None)
    if fo is not None and type(fo).__name__ == "MessageOriginUser":
        uid = fo.sender_user.id
        target_user = fo.sender_user
        try:
            await context.bot.get_chat_member(int(cid), uid)
        except TelegramError:
            await update.message.reply_text("❌ صاحب الرسالة الموجهة مش مشترك في القناة — ضيفه الأول.")
            return
    else:
        text = (update.message.text or "").strip()
        uid, target_user, err = await resolve_user_in_channel(context, int(cid), text)
        if err:
            await update.message.reply_text("❌ " + err)
            return
    key = f"{cid}:{uid}"
    existing = DATA["trusted"].get(key) or {}
    was_monitored = bool(existing.get("added_by_bot"))
    DATA["trusted"][key] = {
        "username": getattr(target_user, "username", None) or existing.get("username", ""),
        "first_name": getattr(target_user, "first_name", None) or existing.get("first_name", ""),
        "added_by_bot": was_monitored,
        "exempt": True,
    }
    save_data(DATA)
    name = getattr(target_user, "first_name", None) or getattr(target_user, "username", None) or str(uid)
    extra = ("\n⚠️ كان أدمن رقّاه البوت — دلوقتي خرج من الرقابة: محتواه مش هيتحذف ومش هيتعاقب."
             if was_monitored else "")
    await update.message.reply_text(f"✅ {name} بقى مستثنى من القيود في القناة دي.{extra}",
                                    reply_markup=channel_panel_kb(cid))


# ============================================================
# 15. أزرار التنبيه (تنزيل / حظر / قفل / تجاهل)
# ============================================================
async def alert_callbacks(q, data: str, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """يرجع True لو الزر اتعالج هنا."""
    user = q.from_user
    if data.startswith("dl_admin:") or data.startswith("dl_ban:"):
        parts = data.split(":")
        try:
            cid_int = int(parts[1])
            uid = int(parts[3]) if len(parts) > 3 else 0
        except (IndexError, ValueError):
            await q.answer("زر غير صالح.", show_alert=True)
            return True
        if not (owns_channel(user.id, cid_int) or is_operator(user.id)):
            await q.answer("⛔ الزر ده لمالك القناة بس.", show_alert=True)
            return True
        if not uid:
            await q.answer("تعذر تحديد الناشر (منشور مجهول الهوية). النسخة محفوظة فوق.", show_alert=True)
            return True
        try:
            await context.bot.promote_chat_member(
                chat_id=cid_int, user_id=uid,
                can_post_messages=False, can_edit_messages=False,
                can_delete_messages=False, can_manage_chat=False,
                can_manage_video_chats=False, can_restrict_members=False,
                can_promote_members=False, can_change_info=False,
                can_invite_users=False, is_anonymous=False,
            )
        except TelegramError as e:
            await q.answer(f"فشل التنزيل من الإدارة: {e}", show_alert=True)
            return True
        if DATA["trusted"].pop(f"{cid_int}:{uid}", None) is not None:
            save_data(DATA)
        if data.startswith("dl_ban:"):
            try:
                await context.bot.ban_chat_member(chat_id=cid_int, user_id=uid)
            except TelegramError as e:
                await q.answer(f"اتنزل من الإدارة لكن فشل الحظر: {e}", show_alert=True)
                return True
            await q.answer("تم تنزيله من الإدارة وحظره من القناة.")
        else:
            await q.answer("تم تنزيله من الإدارة.")
        return True

    if data.startswith("lock:"):
        try:
            cid_int = int(data.split(":", 1)[1])
        except ValueError:
            return True
        if not (owns_channel(user.id, cid_int) or is_operator(user.id)):
            await q.answer("⛔ الزر ده لمالك القناة بس.", show_alert=True)
            return True
        meta = get_channel(cid_int)
        if not meta:
            await q.answer("القناة مش مربوطة.", show_alert=True)
            return True
        meta["lockdown"] = True
        save_data(DATA)
        await q.answer("🔒 اتقفلت القناة: كل المنشورات هتتحذف وطلبات الانضمام هتُرفض.")
        return True

    if data == "ignore":
        await q.answer("تم التجاهل.")
        return True
    return False


# ============================================================
# 15ب. جلسة النشر (حساب المستخدم) — تشغيل/إيقاف
# ============================================================
# الجلسة بتاعت حساب المالك، وبتستخدم للنشر بس (عشان البوست يطلع باسم القناة من
# غير اسم البوت). مفيش حاجة تانية بتعملها. "إيقاف" بيعمل logout حقيقي على
# تيليجرام ويمسح الجلسة من السيرفر — مش مجرد تعطيل. سترينج الجلسة مبيتطبعش في
# أي لوج ولا بيروح لأي شات.
PUBLISH_PHONE = os.environ.get("PUBLISH_PHONE", "+201515137768")
_pub_client = None        # كلاينت شغال من الجلسة المحفوظة
_pub_login_client = None  # كلاينت في نص تسجيل الدخول (كود)
_pub_phone_hash = None


def tg_api_creds():
    """(api_id, api_hash) من متغيرات البيئة، ولو الاتنين اتبدلوا بيصلّحهم."""
    a = (os.environ.get("TG_API_ID") or os.environ.get("API_ID") or "").strip()
    b = (os.environ.get("TG_API_HASH") or os.environ.get("API_HASH") or "").strip()
    if not a or not b:
        return None
    if a.isdigit() and not b.isdigit():
        return int(a), b
    if b.isdigit() and not a.isdigit():
        return int(b), a
    return None


def _pub_session_data() -> Dict[str, Any]:
    return DATA.get("publish_session") or {}


def pub_status_line() -> str:
    sess = _pub_session_data()
    if not sess.get("session"):
        return "⛔ متوقفة"
    name = sess.get("name") or ""
    uname = sess.get("username") or ""
    who = name + (f" (@{uname})" if uname else "")
    return f"✅ شغالة — {who}".strip()


async def pub_get_client():
    """كلاينت متصل من الجلسة المحفوظة، أو None لو مفيش جلسة أو مش صالحة."""
    global _pub_client
    sess = _pub_session_data()
    if not sess.get("session"):
        return None
    creds = tg_api_creds()
    if not creds:
        return None
    if _pub_client is not None:
        try:
            if _pub_client.is_connected():
                return _pub_client
        except Exception:
            _pub_client = None
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    client = TelegramClient(StringSession(sess["session"]), creds[0], creds[1])
    await client.connect()
    if not await client.is_user_authorized():
        try:
            await client.disconnect()
        except Exception:
            pass
        return None
    _pub_client = client
    return client


async def pub_logout() -> bool:
    """إيقاف حقيقي: logout على تيليجرام + مسح الجلسة من السيرفر."""
    global _pub_client
    sess = _pub_session_data()
    done = False
    client = _pub_client
    if client is None and sess.get("session"):
        creds = tg_api_creds()
        if creds:
            try:
                from telethon import TelegramClient
                from telethon.sessions import StringSession
                client = TelegramClient(StringSession(sess["session"]), creds[0], creds[1])
                await client.connect()
            except Exception:
                logger.exception("تعذر فتح جلسة النشر للإيقاف")
                client = None
    if client is not None:
        try:
            done = bool(await client.log_out())
        except Exception:
            logger.exception("فشل تسجيل خروج جلسة النشر")
        try:
            await client.disconnect()
        except Exception:
            pass
    _pub_client = None
    DATA["publish_session"] = {}
    save_data(DATA)
    return done


def pub_panel_kb() -> InlineKeyboardMarkup:
    rows = []
    if _pub_session_data().get("session"):
        rows.append([btn("⏹ إيقاف الجلسة", DANGER, callback_data="op:pubstop")])
        rows.append([btn("🔄 تحديث الحالة", PRIMARY, callback_data="op:pubsession")])
    else:
        rows.append([btn("▶️ تشغيل الجلسة", SUCCESS, callback_data="op:pubstart")])
    rows.append([btn("🔙 رجوع", PRIMARY, callback_data="op:panel")])
    return InlineKeyboardMarkup(rows)


def pub_panel_text() -> str:
    sess = _pub_session_data()
    lines = ["📤 جلسة النشر", "", "الحالة: " + pub_status_line(), ""]
    if sess.get("session"):
        who = sess.get("name") or ""
        if sess.get("username"):
            who += f" (@{sess['username']})"
        lines.append("الحساب: " + who.strip())
        if sess.get("created_at"):
            lines.append("اتشغلت: " + str(sess.get("created_at")))
        lines.append("")
        lines.append("الجلسة دي بتاعت حسابك إنت، ومستخدمة للنشر بس. «إيقاف» بيعمل "
                     "خروج فعلي من تيليجرام ويمسح الجلسة من السيرفر — مش مجرد تعطيل.")
    else:
        lines.append("مفيش جلسة شغالة دلوقتي.")
        lines.append("لو شغلتها هتقدر تنشر في القنوات اللي إنت أدمن فيها باسم القناة، "
                     "من غير اسم البوت تحت البوست.")
    return "\n".join(lines)


async def pub_begin_login(q, context: ContextTypes.DEFAULT_TYPE) -> None:
    """يطلب كود الدخول على حساب النشر ويستقبله في الشات (الكود مؤقت وبيخلص)."""
    global _pub_login_client, _pub_phone_hash
    creds = tg_api_creds()
    if not creds:
        await q.answer("محتاج TG_API_ID و TG_API_HASH في متغيرات البيئة الأول.", show_alert=True)
        return
    if _pub_session_data().get("session"):
        await safe_edit(q, pub_panel_text(), reply_markup=pub_panel_kb())
        return
    if _pub_login_client is None:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        client = TelegramClient(StringSession(), creds[0], creds[1])
        await client.connect()
        _pub_login_client = client
    try:
        sent = await _pub_login_client.send_code_request(PUBLISH_PHONE)
        _pub_phone_hash = getattr(sent, "phone_code_hash", None)
    except Exception as e:
        logger.warning("فشل طلب كود جلسة النشر: %s", e)
        await q.answer(f"تعذر طلب الكود: {e}", show_alert=True)
        return
    context.user_data["awaiting_pub_code"] = True
    await safe_edit(
        q,
        "🔐 تشغيل جلسة النشر\n\n"
        f"بعتنا كود دخول على حساب {PUBLISH_PHONE} في تيليجرام (شات «Telegram»).\n"
        "ابعت الكود هنا في الشات (٥ أرقام) — الكود بيخلص بعد دقيقتين.\n\n"
        "أو /cancel للإلغاء.",
        reply_markup=InlineKeyboardMarkup([[btn("إلغاء", DANGER, callback_data="op:pubcancel")]]),
    )


async def pub_code_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    global _pub_login_client, _pub_phone_hash
    context.user_data.pop("awaiting_pub_code", None)
    if not is_operator(update.effective_user.id):
        return
    code = (update.message.text or "").strip()
    client = _pub_login_client
    if client is None:
        await update.message.reply_text("مفيش عملية دخول شغالة. اضغط «جلسة النشر» ← «تشغيل» تاني.")
        return
    try:
        await client.sign_in(phone=PUBLISH_PHONE, code=code, phone_code_hash=_pub_phone_hash)
    except SessionPasswordNeededError:
        context.user_data["awaiting_pub_2fa"] = True
        await update.message.reply_text(
            "🔐 الحساب عليه تحقق بخطوتين.\n\n"
            "الباسورد مش هيتكتب هنا في الشات خالص. سيبلي رسالة وهعملهالك "
            "بطريقة آمنة (باسورد في الخزنة) وأرجع أقولك."
        )
        return
    except Exception as e:
        logger.warning("فشل تسجيل دخول جلسة النشر: %s", e)
        await update.message.reply_text(
            f"❌ الكود مش مقبول: {e}\nابعت /cancel وجرب تاني.")
        return
    await pub_save_me(client, update.effective_chat.id, context)


async def pub_save_me(client, chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    global _pub_client, _pub_login_client, _pub_phone_hash
    try:
        me = await client.get_me()
        name = " ".join(
            x for x in [getattr(me, "first_name", None), getattr(me, "last_name", None)] if x
        ).strip()
        DATA["publish_session"] = {
            "session": client.session.save(),
            "user_id": me.id,
            "name": name,
            "username": getattr(me, "username", None) or "",
            "phone": getattr(me, "phone", None) or "",
            "created_at": utcnow_str(),
        }
        save_data(DATA)
        _pub_client = client
        _pub_login_client = None
        _pub_phone_hash = None
        uname = getattr(me, "username", None) or ""
        await context.bot.send_message(
            chat_id,
            f"✅ جلسة النشر شغالة باسم {name or me.id}" + (f" (@{uname})" if uname else "") +
            ".\nهتقدر تنشر في القنوات اللي إنت أدمن فيها باسم القناة.",
        )
    except Exception:
        logger.exception("فشل حفظ جلسة النشر")


# ============================================================
# 15ج. الإشعار الجماعي (لكل مستخدمي البوت) — بتأكيد قبل الإرسال
# ============================================================
def notify_recipients() -> List[int]:
    """كل اللي استخدموا البوت، من غير حساب المشغّل نفسه."""
    me = operator_id()
    out: List[int] = []
    for uid_s in DATA.get("users", {}).keys():
        try:
            uid = int(uid_s)
        except (TypeError, ValueError):
            continue
        if uid and uid != me:
            out.append(uid)
    return out


def notify_confirm_text(text: str, count: int) -> str:
    preview = text if len(text) <= 700 else text[:700] + "…"
    return ("📣 تأكيد الإرسال\n\n"
            "الرسالة اللي هتتبعت:\n"
            "«" + preview + "»\n\n"
            f"هتتبعت لـ {count} مستخدم من اللي استخدموا البوت.\n"
            "مفيش حاجة هتتبعت غير لما تضغط «ابعتها الآن».")


def notify_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [btn("✅ ابعتها الآن", SUCCESS, callback_data="op:notify_send")],
        [btn("❌ إلغاء", DANGER, callback_data="op:notify_cancel")],
    ])


async def notify_text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """بيستقبل نص الإشعار ويعرض تأكيد بعدد المستلمين — مش بيبعت حاجة."""
    if not is_operator(update.effective_user.id):
        return
    context.user_data.pop("awaiting_notify_text", None)
    text = (update.message.text or "").strip()
    if not text:
        await update.message.reply_text("الرسالة فاضية — ابعتها تاني.")
        return
    count = len(notify_recipients())
    DATA["pending_notify"] = {"text": text, "count": count, "created_at": utcnow_str()}
    save_data(DATA)
    await update.message.reply_text(notify_confirm_text(text, count), reply_markup=notify_confirm_kb())


async def notify_send_all(context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str) -> None:
    ok = 0
    fail = 0
    ids = notify_recipients()
    for uid in ids:
        try:
            await context.bot.send_message(uid, text)
            ok += 1
        except (Forbidden, BadRequest):
            fail += 1
        except TelegramError:
            fail += 1
        await asyncio.sleep(0.05)
    try:
        await context.bot.send_message(
            chat_id,
            f"📣 خلص الإرسال.\n✅ وصلت: {ok}\n❌ فشلت: {fail}\n(الإجمالي: {len(ids)})",
        )
    except Exception:
        logger.warning("تعذر إرسال ملخص الإشعار للمشغّل")


# ============================================================
# 16. لوحة تحكم المشغّل
# ============================================================
def op_panel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [btn("📊 الإحصائيات", PRIMARY, callback_data="op:stats")],
        [btn("📣 الاشتراك الإجباري", PRIMARY, callback_data="op:subs")],
        [btn("📤 نشر رسائل في قناة", SUCCESS, callback_data="op:bc")],
        [btn("📤 جلسة النشر", SUCCESS, callback_data="op:pubsession")],
        [btn("📣 إشعار جماعي", SUCCESS, callback_data="op:notify")],
        [btn("👥 المستخدمون", PRIMARY, callback_data="op:users")],
        [btn("⚙️ إعدادات عامة", PRIMARY, callback_data="op:settings")],
        [btn("🔙 رجوع", PRIMARY, callback_data="main_menu")],
    ])


def op_subs_kb() -> InlineKeyboardMarkup:
    rows = []
    for i, s in enumerate(DATA["required_subs"]):
        title = s.get("title") or str(s.get("chat_id"))
        rows.append([btn(f"❌ حذف: {title}"[:60], DANGER, callback_data=f"op:subdel:{i}")])
    rows.append([btn("➕ إضافة قناة/جروب", SUCCESS, callback_data="op:subadd")])
    rows.append([btn("🔙 رجوع", PRIMARY, callback_data="op:panel")])
    return InlineKeyboardMarkup(rows)


def op_subs_text() -> str:
    subs = DATA["required_subs"]
    if not subs:
        return ("📣 الاشتراك الإجباري\n\nمفيش قنوات مضافة دلوقتي — البوت مفتوح لكل الناس.\n\n"
                "لما تضيف قناة أو جروب هنا، أي مستخدم جديد لازم يشترك فيه الأول قبل ما البوت يفتح له.")
    lines = ["📣 قنوات/جروبات الاشتراك الإجباري:"]
    for i, s in enumerate(subs, 1):
        lines.append(f"{i}) {s.get('kind') or 'قناة'}: {s.get('title')} — {channel_link(s, s.get('chat_id'))}")
    lines.append("")
    lines.append("⚠️ البوت لازم يكون مشرف في القناة/الجروب عشان يقدر يتأكد إن المستخدم مشترك.")
    return "\n".join(lines)


async def op_stats_messages(context: ContextTypes.DEFAULT_TYPE) -> List[str]:
    """يبني رسائل الإحصائيات (مقسّمة لو طويلة)."""
    chans = DATA["channels"]
    users = DATA["users"]
    admin_count = 0
    detail = []
    checked = 0
    for cid, meta in list(chans.items()):
        if checked >= STATS_LIVE_LIMIT:
            detail.append(f"… وفيه {len(chans) - checked} قناة تانية مش ظاهرة هنا.")
            break
        checked += 1
        try:
            m = await context.bot.get_chat_member(int(cid), context.bot.id)
            status = getattr(m, "status", "")
            is_admin = status in ("administrator", "creator")
        except TelegramError:
            is_admin = None
        if is_admin:
            admin_count += 1
        members = "—"
        try:
            members = f"{await context.bot.get_chat_member_count(int(cid)):,}"
        except TelegramError:
            pass
        state = "مشرف ✅" if is_admin else ("مش مشرف ❌" if is_admin is False else "تعذر الفحص ⚠️")
        detail.append(
            f"{checked}) {meta.get('title') or cid}\n"
            f"   🔗 {channel_link(meta, cid)}\n"
            f"   المالك: {user_label(meta.get('owner_id'))} (ID: {meta.get('owner_id')})\n"
            f"   الأعضاء: {members} | البوت: {state} | {'🔒 مقفلة' if meta.get('lockdown') else '🔓 مفتوحة'}"
        )
    head = [
        "📊 إحصائيات البوت",
        f"👥 المستخدمون: {len(users):,}",
        f"📢 القنوات المربوطة: {len(chans):,}",
        f"🛡️ البوت مشرف في: {admin_count:,}",
        f"🗑️ محتوى محذوف: {int(DATA['counters'].get('deleted', 0)):,}",
        f"👮 أدمنز اتعاقبوا: {int(DATA['counters'].get('punished', 0)):,}",
        "",
        "— تفاصيل القنوات —",
    ]
    if not chans:
        head.append("مفيش قنوات مربوطة لسه.")
        return ["\n".join(head)]
    body = "\n\n".join(detail)
    full = "\n".join(head) + "\n" + body
    # تقسيم على حدود 3800 حرف
    out, cur = [], ""
    for line in full.split("\n"):
        if len(cur) + len(line) + 1 > 3800:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        out.append(cur)
    return out


async def show_op_stats(q, context: ContextTypes.DEFAULT_TYPE) -> None:
    msgs = await op_stats_messages(context)
    await safe_edit(q, msgs[0], reply_markup=InlineKeyboardMarkup(
        [[btn("🔙 رجوع", PRIMARY, callback_data="op:panel")]]))
    for extra in msgs[1:]:
        await context.bot.send_message(chat_id=q.from_user.id, text=extra)


async def op_router(q, data: str, context: ContextTypes.DEFAULT_TYPE) -> None:
    """أزرار لوحة المشغّل — كلها تتطلب صلاحية المشغّل."""
    global _pub_login_client
    user = q.from_user
    if not is_operator(user.id):
        await q.answer("⛔ لوحة التحكم لمالك البوت بس.", show_alert=True)
        return

    if data == "op:panel":
        await safe_edit(q, "🛠️ لوحة تحكم المشغّل:", reply_markup=op_panel_kb())
        return

    if data == "op:stats":
        await show_op_stats(q, context)
        return

    if data == "op:notify":
        DATA["pending_notify"] = {}
        save_data(DATA)
        context.user_data["awaiting_notify_text"] = True
        await safe_edit(q,
                        "📣 إشعار جماعي\n\n"
                        "ابعت الرسالة اللي عايز تبعتها لكل مستخدمي البوت.\n"
                        "هتطلعلك تأكيد بعدد المستلمين، ومفيش حاجة بتتبعت غير لما توافق.\n\n"
                        "أو /cancel للإلغاء.",
                        reply_markup=InlineKeyboardMarkup(
                            [[btn("🔙 رجوع", PRIMARY, callback_data="op:panel")]]))
        return

    if data == "op:notify_cancel":
        DATA["pending_notify"] = {}
        save_data(DATA)
        context.user_data.pop("awaiting_notify_text", None)
        await q.answer("اتلغى.")
        await safe_edit(q, "🛠️ لوحة تحكم المشغّل:", reply_markup=op_panel_kb())
        return

    if data == "op:notify_send":
        pending = DATA.get("pending_notify") or {}
        text = (pending.get("text") or "").strip()
        if not text:
            await q.answer("مفيش رسالة معلقة — ابعت الرسالة الأول.", show_alert=True)
            return
        DATA["pending_notify"] = {}
        save_data(DATA)
        await q.answer("بدأنا الإرسال…")
        await safe_edit(q, "📣 جاري الإرسال…", reply_markup=InlineKeyboardMarkup(
            [[btn("🔙 رجوع", PRIMARY, callback_data="op:panel")]]))
        asyncio.create_task(notify_send_all(context, q.message.chat_id, text))
        return

    if data == "op:pubsession":
        await safe_edit(q, pub_panel_text(), reply_markup=pub_panel_kb())
        return

    if data == "op:pubstart":
        await q.answer()
        await pub_begin_login(q, context)
        return

    if data == "op:pubqr":
        await q.answer("بلينك جديد…")
        await pub_begin_login(q, context)
        return

    if data == "op:pubstop":
        await q.answer("بوقف الجلسة…")
        await pub_logout()
        await safe_edit(q, pub_panel_text(), reply_markup=pub_panel_kb())
        return

    if data == "op:pubcancel":
        if _pub_login_client is not None:
            try:
                await _pub_login_client.disconnect()
            except Exception:
                pass
            _pub_login_client = None
        await safe_edit(q, pub_panel_text(), reply_markup=pub_panel_kb())
        return

    if data == "op:subs":
        await safe_edit(q, op_subs_text(), reply_markup=op_subs_kb())
        return

    if data == "op:subadd":
        context.user_data["awaiting_sub_input"] = True
        await safe_edit(q,
                        "➕ إضافة اشتراك إجباري\n\n"
                        "ابعت يوزر القناة/الجروب (@name) أو لينكها أو ID.\n"
                        "البوت لازم يكون مشرف فيها عشان يقدر يتأكد من اشتراك المستخدمين.\n"
                        "أو /cancel للإلغاء.",
                        reply_markup=InlineKeyboardMarkup(
                            [[btn("🔙 رجوع", PRIMARY, callback_data="op:subs")]]))
        return

    if data.startswith("op:subdel:"):
        try:
            idx = int(data.split(":", 2)[2])
        except (IndexError, ValueError):
            await q.answer("زر غير صالح.", show_alert=True)
            return
        subs = DATA["required_subs"]
        if 0 <= idx < len(subs):
            removed = subs.pop(idx)
            save_data(DATA)
            _sub_cache.clear()
            await q.answer(f"اتشالت: {removed.get('title')}")
        await safe_edit(q, op_subs_text(), reply_markup=op_subs_kb())
        return

    if data == "op:bc":
        # أي هدف قديم يتشال قبل ما نستقبل هدف جديد (كان بيخلي رقم قناة يتنشر كنص)
        for _k in ("bc_target", "bc_title", "bc_username"):
            context.user_data.pop(_k, None)
        context.user_data["awaiting_bc_target"] = True
        await safe_edit(q,
                        "📤 نشر رسائل في قناة\n\n"
                        "ابعت لينك القناة أو يوزرها أو ID.\n"
                        "النشر مسموح في القنوات اللي البوت مشرف فيها بصلاحية «النشر» بس.\n"
                        "أو /cancel للإلغاء.",
                        reply_markup=InlineKeyboardMarkup(
                            [[btn("🔙 رجوع", PRIMARY, callback_data="op:panel")]]))
        return

    if data == "op:users":
        users = DATA["users"]
        lines = [f"👥 المستخدمون: {len(users):,}", ""]
        items = list(users.items())[-25:]
        for uid, info in items:
            lines.append(f"• {user_label(uid)} — ID: {uid}")
        if len(users) > len(items):
            lines.append(f"… وأقدم {len(users) - len(items)} مستخدم كمان.")
        await safe_edit(q, "\n".join(lines), reply_markup=InlineKeyboardMarkup(
            [[btn("🔙 رجوع", PRIMARY, callback_data="op:panel")]]))
        return

    if data == "op:settings":
        copy_state = "✅ مفعّل" if DATA["settings"].get("copy_enabled") else "❌ معطّل"
        text = (f"⚙️ إعدادات عامة\n\n"
                f"مالك البوت (ID): {operator_id()}\n"
                f"نسخ المحتوى المحذوف للمالك: {copy_state}\n"
                f"قنوات الاشتراك الإجباري: {len(DATA['required_subs'])}")
        kb = InlineKeyboardMarkup([
            [btn(f"نسخ المحذوف للمالك: {copy_state}", SUCCESS if DATA['settings'].get('copy_enabled') else DANGER,
                 callback_data="op:togglecopy")],
            [btn("🔙 رجوع", PRIMARY, callback_data="op:panel")],
        ])
        await safe_edit(q, text, reply_markup=kb)
        return

    if data == "op:togglecopy":
        DATA["settings"]["copy_enabled"] = not DATA["settings"].get("copy_enabled", True)
        save_data(DATA)
        await op_router(q, "op:settings", context)
        return

    await q.answer()


# ============================================================
# 17. الموجّه العام للأزرار
# ============================================================
async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    data = q.data or ""
    user = q.from_user
    if not user:
        return
    remember_user(user)

    # تأكيد أوامر الأقفال من جوه القناة: الضغطة نفسها هي اللي بتحدد الهوية
    if data.startswith("chlk:"):
        await handle_lock_confirm(q, data, context)
        return

    if data == "subcheck":
        missing = await missing_subs(context.bot, user.id, force=True)
        if missing:
            text, kb = subs_prompt(missing)
            await safe_edit(q, "لسه فيه اشتراك ناقص:\n\n" + text, kb)
        else:
            await safe_edit(q, "✅ تم التحقق من الاشتراك. أهلاً بيك.", main_menu_kb(user.id))
        await q.answer()
        return

    if not await ensure_subscribed(update, context):
        await q.answer()
        return

    # أزرار القائمة الرئيسية اللي محتاجة قناة: قناة واحدة تدخل على طول،
    # وأكتر من قناة بنعرض اختيار، ومفيش قناة بنقوله يربط الأول.
    if data.startswith("go:"):
        _sec = data.split(":", 1)[1]
        _tmpl = {
            "status": "chan:{cid}",
            "settings": "chan:{cid}",
            "recheck": "recheck:{cid}",
            "admins": "chadm:{cid}",
            "except": "byp:{cid}",
        }.get(_sec)
        _chans = user_channels(user.id)
        if not _tmpl or not _chans:
            await q.answer("اربط قناة الأول 🙏", show_alert=True)
            return
        if len(_chans) == 1:
            data = _tmpl.format(cid=_chans[0])
        else:
            _rows = []
            for _cid in _chans:
                _meta = get_channel(_cid) or {}
                _title = (_meta.get("title") or str(_cid))[:40]
                _rows.append([btn(_title + " 📋", PRIMARY,
                                  callback_data=_tmpl.format(cid=_cid))])
            _rows.append([btn("رجوع 🔙", PRIMARY, callback_data="main_menu")])
            await safe_edit(q, "اختار القناة:", reply_markup=InlineKeyboardMarkup(_rows))
            await q.answer()
            return

    if data.startswith("op:"):
        await op_router(q, data, context)
        return

    if await alert_callbacks(q, data, context):
        return

    if data == "main_menu":
        if await send_rich_menu(user.id, context):
            try:
                await q.message.delete()
            except Exception:
                pass
            await q.answer()
            return
        await safe_edit(q, "🛡️ القائمة الرئيسية:", reply_markup=main_menu_kb(user.id))
        await q.answer()
        return

    if data == "help":
        await safe_edit(q, HELP_TEXT, reply_markup=InlineKeyboardMarkup(
            [[btn("الدعم الفني 💬", PRIMARY, url=SUPPORT_URL)],
             [btn("🔙 رجوع", PRIMARY, callback_data="main_menu")]]))
        await q.answer()
        return

    if data == "link_channel":
        await prompt_link_channel(update, context)
        return

    if data == "my_channels":
        chans = user_channels(user.id)
        text = ("📋 قنواتك — اختار قناة لإدارتها:" if chans
                else "مفيش قنوات مربوطة بحسابك.\nاضغط «➕ ربط قناة» وابعت يوزر القناة.")
        await safe_edit(q, text, reply_markup=channels_kb(user.id))
        await q.answer()
        return

    # كل ما يلي يخص قناة معينة — لازم المستخدم يكون مالكها
    cid = None
    for prefix in ("chan:", "lkall:", "lk:", "infotgl:", "infosnap:", "brights:",
                   "chadm:", "byp:", "bypadd:", "bypdel:", "unlink:", "unlink_yes:",
                   "recheck:"):
        if data.startswith(prefix):
            cid = data.split(":", 2)[1] if prefix in ("lk:", "bypdel:") else data.split(":", 1)[1]
            break
    if cid is not None:
        if not owns_channel(user.id, cid):
            await q.answer("⛔ القناة دي مش مربوطة بحسابك.", show_alert=True)
            return
        meta = get_channel(cid)
        if not meta:
            await q.answer("القناة مش مربوطة.", show_alert=True)
            return

        if data.startswith("chan:"):
            await show_channel_panel(q, cid)
            await q.answer()
            return

        if data.startswith("recheck:"):
            r = await bot_rights(context.bot, cid)
            meta["rights"] = {k: bool(r.get(k)) for k in RIGHT_KEYS}
            meta["protection_ok"] = bool(r.get("can_delete_messages"))
            meta["can_post"] = bool(r.get("can_post_messages"))
            save_data(DATA)
            if meta["protection_ok"]:
                await q.answer("✅ الصلاحيات اتفحصت: الحماية شغالة.")
            else:
                await q.answer("🛑 الحماية لسه متوقفة: صلاحية «حذف الرسائل» مش مفعّلة.",
                               show_alert=True)
            await show_channel_panel(q, cid)
            return

        if data.startswith("lkall:"):
            meta["lockdown"] = not bool(meta.get("lockdown"))
            save_data(DATA)
            await q.answer("🔒 القفل الكامل اتفعّل." if meta["lockdown"] else "🔓 القفل الكامل اتوقف.")
            await show_channel_panel(q, cid)
            return

        if data.startswith("lk:"):
            _, _, key = data.split(":", 2)
            if key in DEFAULT_LOCKS:
                set_lock(cid, key, not get_locks(cid).get(key))
            await q.answer()
            await show_channel_panel(q, cid)
            return

        if data.startswith("infotgl:"):
            new_val = not bool(meta.get("protect_info"))
            if new_val and not meta.get("snapshot"):
                try:
                    meta["snapshot"] = await take_info_snapshot(context.bot, int(cid))
                except TelegramError as e:
                    await q.answer(f"تعذر قراءة معلومات القناة: {e}", show_alert=True)
                    return
            meta["protect_info"] = new_val
            save_data(DATA)
            await q.answer("🛡️ حماية المعلومات اتفعّلت." if new_val else "حماية المعلومات اتوقفت.")
            await show_channel_panel(q, cid)
            return

        if data.startswith("infosnap:"):
            try:
                meta["snapshot"] = await take_info_snapshot(context.bot, int(cid))
                meta["protect_info"] = True
                save_data(DATA)
                await q.answer("📸 اتحفظت النسخة الحالية كأصل مرجعي وفعّلت الحماية.")
            except TelegramError as e:
                await q.answer(f"فشل قراءة معلومات القناة: {e}", show_alert=True)
            await show_channel_panel(q, cid)
            return

        if data.startswith("brights:"):
            report = await bot_rights_report(context.bot, int(cid))
            await safe_edit(q, report, reply_markup=InlineKeyboardMarkup(
                [[btn("🔙 رجوع", PRIMARY, callback_data=f"chan:{cid}")]]))
            await q.answer()
            return

        if data.startswith("chadm:"):
            context.user_data["awaiting_admin_user"] = cid
            await safe_edit(q,
                            "👮 إضافة أدمن\n\n"
                            "ابعت يوزر الأدمن (@username) أو ID، أو وجّه رسالة من حسابه هنا.\n"
                            "هيترفع بصلاحية النشر فقط (بدون تعديل أو حذف أو تغيير معلومات القناة) "
                            "ويبقى تحت رقابة البوت.\n"
                            "⚠️ لازم يكون مشترك في القناة الأول.\n"
                            "أو /cancel للإلغاء.",
                            reply_markup=InlineKeyboardMarkup(
                                [[btn("🔙 رجوع", PRIMARY, callback_data=f"chan:{cid}")]]))
            await q.answer()
            return

        if data.startswith("byp:"):
            await show_bypass_panel(q, cid)
            await q.answer()
            return

        if data.startswith("bypadd:"):
            context.user_data["awaiting_bypass_user"] = cid
            await safe_edit(q,
                            "➕ إضافة مستثنى\n\n"
                            "ابعت يوزر المستثنى (@username) أو ID، أو وجّه رسالة من حسابه هنا.\n"
                            "هيتسجل بمعرّفه الموثّق ويستثنى من كل أقفال المحتوى في القناة.\n"
                            "⚠️ لازم يكون مشترك في القناة الأول.\n"
                            "أو /cancel للإلغاء.",
                            reply_markup=InlineKeyboardMarkup(
                                [[btn("🔙 رجوع", PRIMARY, callback_data=f"byp:{cid}")]]))
            await q.answer()
            return

        if data.startswith("bypdel:"):
            _, _, uid_s = data.split(":", 2)
            key = f"{cid}:{uid_s}"
            info = DATA["trusted"].get(key)
            if info:
                if info.get("added_by_bot"):
                    info["exempt"] = False
                    await q.answer("اتشال الاستثناء — رجع تحت رقابة البوت.", show_alert=True)
                else:
                    DATA["trusted"].pop(key, None)
                    await q.answer("اتشال من قائمة المستثنين.", show_alert=True)
                save_data(DATA)
            await show_bypass_panel(q, cid)
            return

        if data.startswith("unlink:"):
            await safe_edit(q,
                            f"🗑️ فصل القناة «{meta.get('title') or cid}»؟\n"
                            "هيتوقف البوت عن حمايتها وهتتشال من حسابك.",
                            reply_markup=InlineKeyboardMarkup([
                                [btn("نعم، افصلها", DANGER, callback_data=f"unlink_yes:{cid}")],
                                [btn("لا، رجوع", PRIMARY, callback_data=f"chan:{cid}")],
                            ]))
            await q.answer()
            return

        if data.startswith("unlink_yes:"):
            DATA["channels"].pop(cid, None)
            for key in [k for k in DATA["trusted"] if k.startswith(f"{cid}:")]:
                DATA["trusted"].pop(key, None)
            save_data(DATA)
            await safe_edit(q, f"✅ اتفصلت القناة «{meta.get('title') or cid}».",
                            reply_markup=channels_kb(user.id))
            await q.answer()
            return

    await q.answer()


# ============================================================
# 18. إدخالات النص/الميديا في الخاص
# ============================================================
async def sub_input_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("awaiting_sub_input", None)
    if not is_operator(update.effective_user.id):
        return
    raw = (update.message.text or "").strip()
    chat, err = await resolve_chat(context, raw)
    if err:
        await update.message.reply_text("❌ " + err)
        return
    r = await bot_rights(context.bot, chat.id)
    if not r.get("is_admin"):
        await update.message.reply_text(
            "❌ البوت مش مشرف في القناة/الجروب ده.\n"
            "ضيفه مشرف الأول (محتاجه عشان يتأكد إن المستخدم مشترك)، وبعدين جرب تاني."
        )
        return
    link = channel_link({"username": getattr(chat, "username", None),
                         "invite_link": getattr(chat, "invite_link", None)}, chat.id)
    if not getattr(chat, "username", None):
        try:
            link = await context.bot.export_chat_invite_link(chat.id)
        except TelegramError:
            pass
    item = {
        "chat_id": chat.id,
        "title": chat.title or str(chat.id),
        "username": getattr(chat, "username", None) or "",
        "invite_link": link,
        "kind": chat_kind(chat),
    }
    subs = DATA["required_subs"]
    for i, s in enumerate(subs):
        if s.get("chat_id") == chat.id:
            subs[i] = item
            break
    else:
        if len(subs) >= 20:
            await update.message.reply_text("❌ وصلت الحد الأقصى (20 قناة اشتراك إجباري).")
            return
        subs.append(item)
    save_data(DATA)
    _sub_cache.clear()
    await update.message.reply_text(
        f"✅ اتضافت للاشتراك الإجباري: {item['kind']} «{item['title']}»\n{link}",
        reply_markup=op_subs_kb(),
    )


async def bc_target_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("awaiting_bc_target", None)
    if not is_operator(update.effective_user.id):
        return
    raw = (update.message.text or "").strip()
    context.user_data.pop("bc_target", None)
    context.user_data.pop("bc_title", None)
    context.user_data.pop("bc_username", None)
    chat, err = await resolve_chat(context, raw)
    if err:
        await update.message.reply_text("❌ " + err)
        return
    r = await bot_rights(context.bot, chat.id)
    if not r.get("is_admin"):
        await update.message.reply_text(
            "❌ البوت مش مشرف في القناة دي.\n"
            "تيليجرام مش بيسمح بالبوت ينشر في قناة هو مش مشرف فيها."
        )
        return
    if not r.get("can_post_messages"):
        await update.message.reply_text(
            "❌ البوت مشرف بس من غير صلاحية «النشر» في القناة دي.\n"
            "تيليجرام بيمنع النشر من غير الصلاحية دي. فعّلها من إعدادات القناة ← المشرفين."
        )
        return
    meta = get_channel(chat.id)
    context.user_data["bc_target"] = chat.id
    context.user_data["bc_title"] = chat.title or str(chat.id)
    context.user_data["bc_username"] = getattr(chat, "username", None) or ""
    await update.message.reply_text(
        f"✅ القناة: {chat.title}\n\n"
        "ابعت المحتوى اللي عايز ينزل فيها (نص/صورة/فيديو/ملف + كابشن).\n"
        "كل رسالة تبعتها هتنزل في القناة، و/cancel للخروج.",
        reply_markup=InlineKeyboardMarkup(
            [[btn("🔙 رجوع", PRIMARY, callback_data="op:panel")]]),
    )


async def bc_content_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = context.user_data.get("bc_target")
    if not target or not is_operator(update.effective_user.id):
        return
    msg = update.message
    raw = (msg.text or "").strip()
    # لو بعت مرجع قناة تانية (ID أو يوزر أو لينك) وإحنا في وضع المحتوى:
    # نلغي الهدف القديم ونقراه كهدف جديد بدل ما يتنشر كنص في القناة الحالية
    looks_like_target = (
        re.fullmatch(r"-?\d{6,}", raw) is not None
        or raw.startswith("@")
        or "t.me/" in raw
    )
    if looks_like_target:
        context.user_data.pop("bc_target", None)
        context.user_data.pop("bc_title", None)
        context.user_data.pop("bc_username", None)
        context.user_data["awaiting_bc_target"] = True
        await bc_target_handler(update, context)
        return
    try:
        sent = await context.bot.copy_message(
            chat_id=target, from_chat_id=update.effective_chat.id, message_id=msg.message_id
        )
    except TelegramError as e:
        await msg.reply_text(f"❌ فشل النشر: {e}")
        return
    meta = get_channel(target) or {}
    uname = meta.get("username") or context.user_data.get("bc_username") or ""
    mid = getattr(sent, "message_id", None)
    if uname and mid:
        link = f"https://t.me/{uname}/{mid}"
    elif mid:
        link = message_link(target, mid)
    else:
        link = channel_link(meta, target)
    await msg.reply_text(
        f"✅ اتنشر في «{context.user_data.get('bc_title') or target}»\n{link}\n\n"
        "ابعت رسالة تانية للنشر في نفس القناة، أو /cancel للخروج."
    )


async def private_input_dispatcher(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ud = context.user_data
    if ud.get("awaiting_channel_link"):
        await handle_channel_link_input(update, context)
    elif ud.get("awaiting_admin_user"):
        await admin_user_input_handler(update, context)
    elif ud.get("awaiting_bypass_user"):
        await bypass_user_input_handler(update, context)
    elif ud.get("awaiting_sub_input"):
        await sub_input_handler(update, context)
    elif ud.get("awaiting_notify_text"):
        await notify_text_handler(update, context)
    elif ud.get("awaiting_pub_code"):
        await pub_code_handler(update, context)
    elif ud.get("awaiting_bc_target"):
        await bc_target_handler(update, context)
    elif ud.get("bc_target"):
        await bc_content_handler(update, context)
    else:
        # نص عادي خارج أي خطوة: رد قصير يرجّعه للقائمة بدل ما البوت يفضل ساكت
        await reply_screen(
            update, context,
            "🛡️ مش فاهم الرسالة دي.\nاختار من القائمة تحت، أو ابعت /start.",
            main_menu_kb(update.effective_user.id),
        )


# ============================================================
# 19. التشغيل
# ============================================================
async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("استثناء أثناء المعالجة:", exc_info=context.error)
    if isinstance(context.error, TelegramError):
        return
    oid = operator_id()
    if not oid:
        return
    try:
        await context.bot.send_message(chat_id=oid, text=f"⚠️ خطأ داخلي:\n{context.error}")
    except Exception:
        pass


def _channel_post_filters():
    """مرشّحات منشورات القنوات مع توافق إصدارات PTB."""
    try:
        return filters.UpdateType.CHANNEL_POST, filters.UpdateType.EDITED_CHANNEL_POST
    except AttributeError:
        return filters.ChatType.CHANNEL, filters.ChatType.CHANNEL


def build_application() -> Application:
    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .concurrent_updates(True)
        .build()
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CommandHandler("status", cmd_status))

    app.add_handler(CallbackQueryHandler(on_callback))

    post_filter, edited_filter = _channel_post_filters()
    app.add_handler(MessageHandler(post_filter, on_channel_post))
    app.add_handler(MessageHandler(edited_filter, on_channel_post))
    app.add_handler(ChatJoinRequestHandler(on_join_request))

    media_filter = (filters.PHOTO | filters.VIDEO | filters.AUDIO | filters.VOICE
                    | filters.ANIMATION | filters.Document.ALL)
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE, private_input_dispatcher))
    app.add_handler(MessageHandler(
        media_filter & filters.ChatType.PRIVATE, private_input_dispatcher))

    app.add_error_handler(error_handler)
    return app


async def main_loop() -> None:
    """تشغيل مع إعادة محاولة تلقائية عند الأعطال."""
    errs = config_errors()
    if errs:
        for e in errs:
            logger.error(e)
        print("\n".join("❌ " + e for e in errs), file=sys.stderr)
        sys.exit(2)
    while True:
        try:
            app = build_application()
            await app.initialize()
            await app.start()
            logger.info("التخزين: %s", "Postgres (DATABASE_URL)" if USE_PG else DATA_FILE)
            logger.info("البوت يعمل الآن (polling). المشغّل: %s", operator_id() or "غير محدد")
            asyncio.create_task(delete_flusher(app.bot))
            asyncio.create_task(info_watch_loop(app.bot))
            asyncio.create_task(refresh_rights_loop(app.bot))
            await app.updater.start_polling(
                allowed_updates=[
                    "message", "edited_message", "channel_post",
                    "edited_channel_post", "callback_query", "chat_join_request",
                ],
                drop_pending_updates=True,
            )
            await asyncio.Event().wait()
        except (KeyboardInterrupt, SystemExit):
            logger.info("إيقاف يدوي.")
            break
        except Exception:
            logger.error("انهيار البوت، إعادة التشغيل بعد 5 ثوانٍ:\n%s", traceback.format_exc())
            await asyncio.sleep(5)


if __name__ == "__main__":
    try:
        asyncio.run(main_loop())
    except KeyboardInterrupt:
        pass



