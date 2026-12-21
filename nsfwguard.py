#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""nsfwguard.py — مسح الميديا في قنوات البوت.

القرار النهائي (21 ديسمبر 2026): مفيش موديلات ومفيش خدمة.
أي ميديا تنزل في أي قناة البوت أدمن فيها → تمسح.
البوستات النصية مبتتمسحش.

التركيب (في cg_standby.py قبل mod.main_loop()):
    import nsfwguard
    if nsfwguard.enabled():
        nsfwguard.install(mod)
"""
import asyncio
import logging
import os
import time

log = logging.getLogger("nsfw-guard")

_STATS = {"deleted": 0, "users": {}, "chat": None}
_GUARD = None
_REPORT_STARTED = False

ENABLED = (os.getenv("NSFW_ON") or "0") == "1"
FLOOD_MAX = int(os.getenv("NSFW_FLOOD") or 3)
WINDOW = float(os.getenv("NSFW_WINDOW") or 10.0)
REPORT_SECONDS = int(os.getenv("NSFW_REPORT_SECONDS") or 20)


def enabled():
    return ENABLED


def _media(msg):
    """نوع الميديا لو الرسالة فيها ميديا، وإلا None."""
    if getattr(msg, "photo", None):
        return "photo"
    st = getattr(msg, "sticker", None)
    if st is not None:
        return "sticker"
    if getattr(msg, "animation", None) is not None:
        return "animation"
    if getattr(msg, "video", None) is not None:
        return "video"
    if getattr(msg, "video_note", None) is not None:
        return "video_note"
    doc = getattr(msg, "document", None)
    if doc is not None and (getattr(doc, "mime_type", "") or "").startswith("image/"):
        return "document"
    return None


def _stat(uid, chat):
    _STATS["deleted"] += 1
    if uid:
        _STATS["users"][uid] = _STATS["users"].get(uid, 0) + 1
    _STATS["chat"] = chat


def _guard():
    global _GUARD
    if _GUARD is None:
        from guard import FloodGuard
        _GUARD = FloodGuard(max_media=FLOOD_MAX, window=WINDOW)
    return _GUARD


async def _report_loop(bot, owner_id):
    while True:
        await asyncio.sleep(REPORT_SECONDS)
        d = _STATS["deleted"]
        if not d:
            continue
        users = ", ".join("%s (%s)" % (u, n) for u, n in _STATS["users"].items()) or "-"
        chat = _STATS["chat"] or ("-", "-")
        try:
            await bot.send_message(owner_id,
                "تقرير: اتمسح %d · مستخدمين: %s · القناة: %s (%s) · %s"
                % (d, users, chat[1], chat[0], time.strftime("%H:%M:%S")))
        except Exception as e:
            log.warning("تقرير فشل: %s", e)
        _STATS.update({"deleted": 0, "users": {}, "chat": None})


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
        _stat(uid, (chat_id, title))
        log.info("flood | %s", res)
        if owner_id:
            try:
                await bot.send_message(owner_id,
                    "فلود: %d رسالة اتمسحت في %.2fث · تنزيل: %s · %s (%s)"
                    % (res["deleted"], res["seconds"], res["demoted"], title, chat_id))
            except Exception:
                pass
        return True

    kind = _media(msg)
    if not kind:
        return False

    try:
        await bot.delete_message(chat_id, msg.message_id)
    except Exception as e:
        if "not found" in str(e).lower():
            log.info("post %s | %s | اتمسحت قبل كده", msg.message_id, kind)
        else:
            log.warning("حذف فشل %s: %s", msg.message_id, e)
        return True
    dem = await g.demote(bot, chat_id, uid)
    _stat(uid, (chat_id, title))
    log.info("post %s | %s | اتمسح | تنزيل: %s", msg.message_id, kind, dem)
    return True


def install(mod):
    """يركّب الهوك على on_channel_post في موديول البوت قبل main_loop."""
    if not enabled():
        log.info("NSFW: install متخطّي (مقفول)")
        return False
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
    log.info("NSFW: الهوك اتركّب | owner=%s | وضع: مسح كل الميديا", owner)
    return True
