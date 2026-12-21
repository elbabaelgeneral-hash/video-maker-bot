#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""nsfw_guard.py — كشف الإباحي + flood guard لبوت الحماية.

مفيش إرسال صور نهائيًا. القرار: مسح الإباحي بس، النضيف يفضل.

التركيب (في cg_standby.py قبل mod.main_loop()):
    import nsfw_guard
    nsfw_guard.install(mod)
"""
import asyncio
import logging
import os
import tempfile
import time

import shutil
import urllib.request

import numpy as np
from PIL import Image

try:
    import onnxruntime as ort
except Exception:
    ort = None

log = logging.getLogger("nsfw-guard")

_HERE = os.path.dirname(os.path.abspath(__file__))
_SESS = {}
_STATS = {"deleted": 0, "clean": 0, "users": {}, "chat": None}
_GUARD = None
_REPORT_STARTED = False

ENABLED = (os.getenv("NSFW_ON") or "0") == "1"
FAST = os.getenv("NSFW_MODEL_FAST") or os.path.join(_HERE, "320n.onnx")
MAIN = os.getenv("NSFW_MODEL_MAIN") or os.path.join(_HERE, "640m_int8.onnx")
HIGH = float(os.getenv("NSFW_HIGH") or 0.60)
TH = float(os.getenv("NSFW_TH") or 0.10)
THREADS = int(os.getenv("NSFW_THREADS") or 1)
FLOOD_MAX = int(os.getenv("NSFW_FLOOD") or 3)
WINDOW = float(os.getenv("NSFW_WINDOW") or 10.0)
REPORT_SECONDS = int(os.getenv("NSFW_REPORT_SECONDS") or 20)
LAZY_FAST = (os.getenv("NSFW_LAZY_FAST") or "0") == "1"
SVC_URL = (os.getenv("NSFW_SVC_URL") or "").strip()      # http://host:port/score
SVC_TOKEN = (os.getenv("NSFW_SVC_TOKEN") or "").strip()
SVC_TIMEOUT = float(os.getenv("NSFW_SVC_TIMEOUT") or 5.0)

EXPOSED_IDX = list(range(1, 17))


def enabled():
    return ENABLED and ort is not None


MODEL_URLS = {
    "320n.onnx": os.getenv("NSFW_URL_FAST") or
                 "https://huggingface.co/SimonJoz/nudenet/resolve/main/320n.onnx",
    "640m.onnx": os.getenv("NSFW_URL_MAIN") or
                 "https://huggingface.co/SimonJoz/nudenet/resolve/main/640m.onnx",
}


def ensure(path):
    """بينزّل الموديل من Hugging Face مرة واحدة لو مش موجود (مفيش ملفات كبيرة في الريبو)."""
    if os.path.exists(path):
        return path
    url = MODEL_URLS.get(os.path.basename(path))
    if not url:
        return path
    try:
        log.info("NSFW: بنزّل %s", os.path.basename(path))
        tmp = path + ".part"
        with urllib.request.urlopen(url, timeout=600) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        os.replace(tmp, path)
        log.info("NSFW: اتنزّل %s (%.1f MB)", os.path.basename(path), os.path.getsize(path) / 1e6)
    except Exception as e:
        log.warning("NSFW: تنزيل %s فشل: %s", os.path.basename(path), e)
    return path


def _session(path):
    if path in _SESS:
        return _SESS[path]
    if not os.path.exists(path):
        ensure(path)
    if not os.path.exists(path):
        log.warning("NSFW: الموديل مش موجود %s", path)
        return None
    so = ort.SessionOptions()
    so.intra_op_num_threads = THREADS
    so.inter_op_num_threads = 1
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    _SESS[path] = ort.InferenceSession(path, sess_options=so, providers=["CPUExecutionProvider"])
    log.info("NSFW: اتحمّل %s", os.path.basename(path))
    return _SESS[path]


def _rss():
    try:
        for line in open("/proc/self/status"):
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024.0
    except Exception:
        pass
    return -1.0


def init():
    if not enabled():
        log.info("NSFW: مقفول (NSFW_ON=%s)", os.getenv("NSFW_ON"))
        return False
    if SVC_URL:
        # وضع الخدمة: مفيش موديلات محلية على سيرفر الإنتاج (الذاكرة 256MB)
        _h = "?"
        try:
            import urllib.request as _ur
            _u = SVC_URL.rsplit("/", 1)[0] + "/health"
            _t = time.time()
            with _ur.urlopen(_u, timeout=8) as _r:
                _h = "HTTP %s في %.2fث" % (getattr(_r, "status", 200), time.time() - _t)
        except Exception as _e:
            _h = "فشل: %s: %s" % (type(_e).__name__, _e)
        log.info("NSFW: شغال عبر الخدمة %s | فحص الصحة=%s | rss=%.0fMB", SVC_URL, _h, _rss())
        return True
    main_ok = _session(MAIN) is not None
    if not LAZY_FAST:
        _session(FAST)
    log.info("NSFW: شغال | main=%s fast=%s lazy_fast=%s th=%.2f high=%.2f threads=%d rss=%.0fMB",
             os.path.basename(MAIN), os.path.basename(FAST), LAZY_FAST, TH, HIGH, THREADS, _rss())
    return main_ok


def _prep(im, size):
    im = im.convert("RGB")
    w, h = im.size
    m = max(w, h)
    canvas = Image.new("RGB", (m, m), (0, 0, 0))
    canvas.paste(im, (0, 0))
    canvas = canvas.resize((size, size), Image.BILINEAR)
    arr = np.asarray(canvas, dtype=np.float32) / 255.0
    return arr.transpose(2, 0, 1)[None, ...]


def _score(sess, im, size):
    out = np.asarray(sess.run(None, {sess.get_inputs()[0].name: _prep(im, size)})[0])
    if out.ndim == 3 and out.shape[1] < out.shape[2]:
        out = out[0].T
    best = 0.0
    for row in out:
        for ci in EXPOSED_IDX:
            if 4 + ci < row.shape[0]:
                v = float(row[4 + ci])
                if v > best:
                    best = v
    return best


def svc_post(endpoint, payload):
    """طلب واحد للخدمة: endpoint مثل /fast_id أو /deep_id."""
    import json as _json
    import urllib.request
    url = SVC_URL.rsplit("/", 1)[0] + endpoint if SVC_URL.endswith("/score") else SVC_URL.rstrip("/") + endpoint
    body = _json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "X-Auth": SVC_TOKEN})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=SVC_TIMEOUT) as r:
        obj = _json.loads(r.read().decode())
    return obj, time.time() - t0


def svc_post_bytes(endpoint, path):
    """يرسل بايتس الصورة نفسها للخدمة (مش file_id) — الـfile_id مربوط بالبوت اللي استلمه."""
    import json as _json
    import urllib.request
    url = SVC_URL.rsplit("/", 1)[0] + endpoint if SVC_URL.endswith("/score") else SVC_URL.rstrip("/") + endpoint
    with open(path, "rb") as fh:
        body = fh.read()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "image/jpeg",
                                          "X-Auth": SVC_TOKEN})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=SVC_TIMEOUT) as r:
        obj = _json.loads(r.read().decode())
    return obj, time.time() - t0


def scan(path):
    t0 = time.time()
    im = Image.open(path).convert("RGB")
    s_fast = _score(_session(FAST), im, 320)
    if s_fast >= HIGH:
        return s_fast, "320n", time.time() - t0
    s_main = _score(_session(MAIN), im, 640)
    if s_main >= TH:
        return s_main, "640m", time.time() - t0
    return s_fast, "ensemble", time.time() - t0


_FAILS = {"n": 0}


async def _service_failed(bot, msg, owner_id, chat_id, title, uid, err):
    """لو الخدمة فشلت: مسح احتياطي، بس بعد 3 فشل متتالي نوقف المسح ونبلّغ (حماية من مسح كل حاجة)."""
    _FAILS["n"] += 1
    log.warning("خدمة التحليل فشلت (%s) — فشل متتالي %d", err, _FAILS["n"])
    if _FAILS["n"] <= 3:
        try:
            await bot.delete_message(chat_id, msg.message_id)
            _stat(True, uid, (chat_id, title))
        except Exception:
            pass
    if owner_id:
        try:
            await bot.send_message(owner_id, "خدمة التحليل مش ردت (%d مرة) — %s (%s)%s"
                                   % (_FAILS["n"], title, chat_id,
                                      "" if _FAILS["n"] <= 3 else " · وقفت المسح الاحتياطي"))
        except Exception:
            pass


def _stat(porn, uid, chat):
    if porn:
        _STATS["deleted"] += 1
        if uid:
            _STATS["users"][uid] = _STATS["users"].get(uid, 0) + 1
    else:
        _STATS["clean"] += 1
    _STATS["chat"] = chat


def _media(msg):
    """(file_id, suffix, kind) لأي ميديا فيها صورة، أو None."""
    if getattr(msg, "photo", None):
        return msg.photo[-1].file_id, ".jpg", "photo"
    st = getattr(msg, "sticker", None)
    if st is not None and not getattr(st, "is_video", False):
        return st.file_id, ".webp", "sticker"
    an = getattr(msg, "animation", None)
    if an is not None:
        return an.file_id, ".mp4", "animation"
    vd = getattr(msg, "video", None)
    if vd is not None:
        return vd.file_id, ".mp4", "video"
    doc = getattr(msg, "document", None)
    if doc is not None and (getattr(doc, "mime_type", "") or "").startswith("image/"):
        return doc.file_id, ".jpg", "document"
    return None


def _guard():
    global _GUARD
    if _GUARD is None:
        from guard import FloodGuard
        _GUARD = FloodGuard(max_media=FLOOD_MAX, window=WINDOW)
    return _GUARD


async def _report_loop(bot, owner_id):
    while True:
        await asyncio.sleep(REPORT_SECONDS)
        d, c = _STATS["deleted"], _STATS["clean"]
        if not d and not c:
            continue
        users = ", ".join("%s (%s)" % (u, n) for u, n in _STATS["users"].items()) or "-"
        chat = _STATS["chat"] or ("-", "-")
        try:
            await bot.send_message(owner_id,
                "تقرير: اتمسح %d · نضيف %d · مستخدمين: %s · القناة: %s (%s) · %s"
                % (d, c, users, chat[1], chat[0], time.strftime("%H:%M:%S")))
        except Exception as e:
            log.warning("تقرير فشل: %s", e)
        _STATS.update({"deleted": 0, "clean": 0, "users": {}, "chat": None})


async def _deep_check(bot, msg, owner_id, uid, chat_id, title, path):
    """المرحلة التانية: 640m على نفس الصورة، ولو عدّى → مسح + تنبيه."""
    try:
        obj, secs = await asyncio.to_thread(svc_post_bytes, "/deep_bytes", path)
        score = float(obj.get("score") or 0.0)
        hit = bool(obj.get("verdict"))
        log.info("deep %s | %.3f | %.2fs | hit=%s", msg.message_id, score, secs, hit)
        if hit:
            try:
                await bot.delete_message(chat_id, msg.message_id)
            except Exception as e:
                if "not found" in str(e).lower():
                    log.info("post %s | اتمسحت بالقفل قبل التأكيد", msg.message_id)
                else:
                    log.warning("حذف (تأكيد) فشل %s: %s", msg.message_id, e)
            dem = await _guard().demote(bot, chat_id, uid)
            if owner_id:
                try:
                    await bot.send_message(owner_id, "تأكيد: الصورة %s طلعت إباحية (%.2f) واتمسحت · تنزيل: %s · %s (%s)"
                                           % (msg.message_id, score, dem, title, chat_id))
                except Exception:
                    pass
    except Exception as e:
        log.warning("deep فشل %s: %s", msg.message_id, e)
    finally:
        try:
            if os.path.exists(path):
                os.unlink(path)
        except OSError:
            pass


async def handle(bot, msg, owner_id=0):
    global _REPORT_STARTED
    if not _REPORT_STARTED and owner_id:
        _REPORT_STARTED = True
        asyncio.create_task(_report_loop(bot, owner_id))
    g = _guard()
    uid = msg.from_user.id if getattr(msg, "from_user", None) else 0
    chat = getattr(msg, "chat", None)
    chat_id = getattr(chat, "id", None)
    title = getattr(chat, "title", "") or ""

    if g.is_flood(msg):
        res = await g.punish(bot, msg, g.batch(msg))
        _stat(True, uid, (chat_id, title))
        log.info("flood | %s", res)
        if owner_id:
            try:
                await bot.send_message(owner_id,
                    "فلود: %d رسالة اتمسحت في %.2fث · تنزيل: %s · %s (%s)"
                    % (res["deleted"], res["seconds"], res["demoted"], title, chat_id))
            except Exception:
                pass
        return True

    tmp = None
    try:
        _m = _media(msg)
        if not _m:
            return False
        _fid, _suffix, _kind = _m
        f = await bot.get_file(_fid)
        tmp = tempfile.NamedTemporaryFile(suffix=_suffix, delete=False)
        tmp.close()
        await f.download_to_drive(tmp.name)
        if SVC_URL:
            fid = _fid
            try:
                obj, secs = await asyncio.to_thread(svc_post_bytes, "/fast_bytes", tmp.name)
            except Exception as e:
                if _kind in ("video", "animation"):
                    log.warning("%s: الخدمة مش بتقدر تفحصه (%s) — مش بمسح", _kind, e)
                    return False
                await _service_failed(bot, msg, owner_id, chat_id, title, uid, e)
                return True
            _FAILS["n"] = 0
            fast_score = float(obj.get("score") or 0.0)
            fast_hit = bool(obj.get("verdict"))
            log.info("%s fast %.3f | %.2fs | hit=%s", _kind, fast_score, secs, fast_hit)
            if fast_hit:
                try:
                    await bot.delete_message(chat_id, msg.message_id)
                except Exception as e:
                    log.warning("حذف فشل %s: %s", msg.message_id, e)
                dem = await _guard().demote(bot, chat_id, uid)
                _stat(True, uid, (chat_id, title))
                log.info("post %s | fast %.3f | %.2fs | اتمسح | تنزيل: %s", msg.message_id, fast_score, secs, dem)
                return True
            # مش واضح → تأكيد في الخلفية بالموديل الدقيق
            _dp = tmp.name + ".deep"
            try:
                import shutil as _sh
                _sh.copyfile(tmp.name, _dp)
                asyncio.create_task(_deep_check(bot, msg, owner_id, uid, chat_id, title, _dp))
            except Exception as e:
                log.warning("deep copy فشل %s: %s", msg.message_id, e)
            _stat(False, uid, (chat_id, title))
            return True
        else:
            score, used, secs = await asyncio.to_thread(scan, tmp.name)
        porn = score >= TH
        if porn:
            try:
                await bot.delete_message(chat_id, msg.message_id)
            except Exception as e:
                if "not found" in str(e).lower():
                    log.info("post %s | اتمسحت بالقفل قبل المسح", msg.message_id)
                else:
                    log.warning("حذف فشل %s: %s", msg.message_id, e)
            dem = await g.demote(bot, chat_id, uid)
            log.info("post %s | %.3f | %s | %.2fs | اتمسح | تنزيل: %s", msg.message_id, score, used, secs, dem)
        else:
            log.info("post %s | %.3f | %s | %.2fs | نضيف", msg.message_id, score, used, secs)
        _stat(porn, uid, (chat_id, title))
        return True
    except Exception as e:
        log.warning("فحص فشل %s: %s", msg.message_id, e)
        return False
    finally:
        if tmp and os.path.exists(tmp.name):
            try:
                os.unlink(tmp.name)
            except OSError:
                pass


def install(mod):
    """يركّب الهوك على on_channel_post في موديول البوت قبل main_loop."""
    if not enabled():
        log.info("NSFW: install متخطّي (مقفول)")
        return False
    init()
    orig = getattr(mod, "on_channel_post", None)
    if orig is None:
        log.warning("NSFW: مفيش on_channel_post")
        return False
    owner = 0
    for attr in ("OPERATOR_ID", "OWNER_ID", "ADMIN_ID", "BOT_OWNER"):
        if getattr(mod, attr, None):
            try:
                owner = int(getattr(mod, attr))
                break
            except Exception:
                pass

    async def _wrapped(update, context):
        msg = getattr(update, "channel_post", None) or getattr(update, "edited_channel_post", None)
        if msg is not None and _media(msg) is not None:
            try:
                if await handle(context.bot, msg, owner):
                    return
            except Exception:
                log.exception("nsfw handle فشل")
        return await orig(update, context)

    mod.on_channel_post = _wrapped
    log.info("NSFW: الهوك اتركّب | owner=%s", owner)
    return True

# deploy marker 20:24

# deploy marker 20:37

# rollback: NSFW off 20:47
