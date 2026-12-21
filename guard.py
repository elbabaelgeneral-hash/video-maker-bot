#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""guard.py — flood guard + تقييد + تنزيل، موديول مستقل جاهز للتركيب في أي بوت حماية.

مش مربوط بأي بوت اختبار ولا بموديلات. بياخد `bot` (python-telegram-bot) وبيشتغل.

الاستخدام:
    from guard import FloodGuard
    guard = FloodGuard()                       # الإعدادات الافتراضية من البيئة
    ...
    if guard.is_flood(msg):                    # بيسجّل الرسالة ويرجّع True لو دفعة
        res = await guard.punish(context.bot, msg, guard.batch(msg))
        # res = {"deleted": n, "seconds": 0.6, "demoted": "...", "restricted": True}

السلوك:
  • دفعة (أكتر من max_media صورة في window ثانية من نفس المستخدم، أو ألبوم أكبر من album_max):
    تقييد فوري للوسائط + مسح الدفعة كلها في نداء واحد لكل 100 + محاولة تنزيل اللي نزّل.
  • صورة عادية إباحية: المستدعي يمسحها، وينادي `await guard.demote(bot, chat, uid)`.
  • التنزيل: تليجرام بيسمح للبوت ينزّل بس الأدمن اللي هو رفّعه، والملك (creator) مستحيل يتنزّل.
    الفشل بيترجع كنص واضح بدل ما يترمي استثناء.

متغيرات البيئة (كلها اختيارية):
  GUARD_MAX_MEDIA=3  GUARD_WINDOW=10  GUARD_ALBUM_MAX=3  GUARD_RESTRICT_SECONDS=3600
"""
import os
import time
from collections import deque

from telegram import ChatPermissions
from telegram.error import TelegramError

MEDIA_OFF = dict(can_send_messages=True, can_send_photos=False, can_send_videos=False,
                 can_send_audios=False, can_send_documents=False, can_send_video_notes=False,
                 can_send_voice_notes=False, can_send_polls=False, can_send_other_messages=False,
                 can_add_web_page_previews=False)
MEDIA_ON = dict(can_send_messages=True, can_send_photos=True, can_send_videos=True,
                can_send_audios=True, can_send_documents=True, can_send_video_notes=True,
                can_send_voice_notes=True, can_send_polls=True, can_send_other_messages=True,
                can_add_web_page_previews=True)


def _uid(msg):
    return msg.from_user.id if getattr(msg, "from_user", None) else 0


class FloodGuard:
    def __init__(self, max_media=None, window=None, album_max=None, restrict_seconds=None):
        self.max_media = int(max_media if max_media is not None else os.getenv("GUARD_MAX_MEDIA") or 3)
        self.window = float(window if window is not None else os.getenv("GUARD_WINDOW") or 10.0)
        self.album_max = int(album_max if album_max is not None else os.getenv("GUARD_ALBUM_MAX") or 3)
        self.restrict_seconds = int(restrict_seconds if restrict_seconds is not None
                                    else os.getenv("GUARD_RESTRICT_SECONDS") or 3600)
        self._recent = {}   # uid -> deque[(ts, msg)]
        self._albums = {}   # media_group_id -> [msg]
        self._last_batch = {}  # uid -> آخر دفعة اتكشفت

    # ---------- كشف ----------
    def is_flood(self, msg):
        uid = _uid(msg)
        now = time.time()
        dq = self._recent.setdefault(uid, deque())
        dq.append((now, msg))
        while dq and now - dq[0][0] > self.window:
            dq.popleft()
        flood = len(dq) > self.max_media
        gid = getattr(msg, "media_group_id", None)
        if gid:
            alb = self._albums.setdefault(gid, [])
            alb.append(msg)
            if len(alb) > self.album_max:
                flood = True
        if flood:
            msgs = [m for _, m in dq]
            if gid:
                msgs += [m for m in self._albums.get(gid, []) if m not in msgs]
                self._albums.pop(gid, None)
            self._last_batch[uid] = msgs
            self._recent[uid] = deque()
        return flood

    def batch(self, msg):
        uid = _uid(msg)
        return self._last_batch.get(uid) or [msg]

    # ---------- عقاب ----------
    async def bulk_delete(self, bot, chat_id, ids):
        ids = sorted(set(ids))
        t0 = time.time()
        done, err = 0, None
        try:
            for i in range(0, len(ids), 100):
                await bot.delete_messages(chat_id, ids[i:i + 100])
                done += len(ids[i:i + 100])
        except TelegramError as e:
            err = str(e)
            for mid in ids:
                try:
                    await bot.delete_message(chat_id, mid)
                    done += 1
                except TelegramError as e2:
                    err = str(e2)
        return done, time.time() - t0, err

    async def restrict(self, bot, chat_id, uid, allow_media):
        if not uid:
            return False
        try:
            await bot.restrict_chat_member(
                chat_id, uid,
                permissions=ChatPermissions(**(MEDIA_ON if allow_media else MEDIA_OFF)),
                until_date=int(time.time()) + self.restrict_seconds)
            return True
        except TelegramError:
            return False

    async def demote(self, bot, chat_id, uid):
        if not uid:
            return "مفيش آيدي لللي نزّل"
        try:
            await bot.promote_chat_member(
                chat_id, uid,
                can_manage_chat=False, can_delete_messages=False, can_restrict_members=False,
                can_promote_members=False, can_change_info=False, can_invite_users=False,
                can_pin_messages=False, can_post_messages=False, can_edit_messages=False,
                can_manage_video_chats=False, can_manage_topics=False)
            return "اتنزّل"
        except TelegramError as e:
            return "فشل: %s" % e

    async def punish(self, bot, msg, msgs=None):
        """تقييد فوري + مسح الدفعة + تنزيل. بيرجّع dict للتقارير."""
        msgs = msgs or self.batch(msg)
        uid = _uid(msg)
        chat_id = msg.chat_id
        restricted = await self.restrict(bot, chat_id, uid, allow_media=False)
        deleted, secs, err = await self.bulk_delete(bot, chat_id, [m.message_id for m in msgs])
        demoted = await self.demote(bot, chat_id, uid)
        return {"ids": len(msgs), "deleted": deleted, "seconds": round(secs, 2),
                "restricted": restricted, "demoted": demoted, "error": err, "uid": uid}
