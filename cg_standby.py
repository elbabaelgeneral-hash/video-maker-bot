#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cg_standby.py — وضع استعداد لـchannelguard.

بيتحقق من التوكن (getMe) وبيحمّل الحالة من قاعدة البيانات وبيطبع الأرقام،
من غير ما يفتح polling — يعني مفيش تعارض مع النسخة اللي شغالة على FadeHost.

التحويل بيحصل من غير أي deploy: أول ما الصف بتاع cg_control يبقى live=true،
العملية دي بتشغّل polling في نفسها على طول.
"""
import asyncio
import importlib.util
import logging
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "channelguard_bot.py")
POLL_SECONDS = 10

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s - cg-standby - %(levelname)s - %(message)s")
log = logging.getLogger("cg-standby")

spec = importlib.util.spec_from_file_location("channelguard_main", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)  # تحميل الحالة بيحصل هنا (Postgres أو ملف)


def report():
    d = mod.DATA
    ch = d.get("channels", {}) or {}
    us = d.get("users", {}) or {}
    tr = d.get("trusted", {}) or {}
    rs = d.get("required_subs", []) or []
    q = d.get("delete_queue", {}) or {}
    log.info("STORAGE=%s", "postgres" if getattr(mod, "USE_PG", False) else mod.DATA_FILE)
    log.info("COUNTS channels=%d users=%d trusted=%d required_subs=%d queue_chats=%d counters=%s",
             len(ch), len(us), len(tr), len(rs), len(q), d.get("counters"))
    for cid, meta in ch.items():
        log.info("CHANNEL %s | %s | owner=%s | protection_ok=%s",
                 cid, (meta.get("title") or "")[:40], meta.get("owner_id"),
                 meta.get("protection_ok"))


async def check_bot():
    from telegram import Bot
    bot = Bot(mod.BOT_TOKEN)
    me = await bot.get_me()
    log.info("TOKEN OK: @%s (id=%s)", me.username, me.id)


def control_ready():
    """يتأكد إن جدول التحكم موجود، ويرجّع قيمته."""
    with mod._pg().cursor() as cur:
        cur.execute(
            "CREATE TABLE IF NOT EXISTS cg_control ("
            " id integer PRIMARY KEY,"
            " live boolean NOT NULL DEFAULT false,"
            " updated_at timestamptz NOT NULL DEFAULT now())"
        )
        cur.execute("INSERT INTO cg_control (id, live) VALUES (1, false) "
                    "ON CONFLICT (id) DO NOTHING")
        cur.execute("SELECT live FROM cg_control WHERE id = 1")
        row = cur.fetchone()
    return bool(row and row[0])


def live_requested():
    if not getattr(mod, "USE_PG", False):
        return (os.getenv("CG_STANDBY", "0").strip() == "0")
    try:
        return control_ready()
    except Exception:
        log.exception("مش قادر أقرأ جدول التحكم — هفضل في وضع استعداد")
        mod._pg_close()
        return False


try:
    asyncio.run(check_bot())
except Exception:
    log.exception("فشل التحقق من التوكن")

try:
    report()
except Exception:
    log.exception("فشل تقرير الأرقام")

if live_requested():
    log.info("التحويل مطلوب من الأول — بشغّل polling على طول")
else:
    log.info("وضع استعداد: مفيش polling. بستنى إشارة التحويل في cg_control")
    while True:
        time.sleep(POLL_SECONDS)
        if live_requested():
            log.info("إشارة التحويل وصلت — بشغّل polling في نفس العملية")
            break

if os.getenv("CG_DRYRUN") == "1":
    # تجربة دخول الحلقة من غير polling حقيقي: بنركّب تطبيق وهمي ونتأكد إن الكود
    # بيوصل لبداية polling بالاسم الصح (main_loop) وبعدها بيخرج بنظافة.
    log.info("DRYRUN: بنجرّب دخول الحلقة من غير polling حقيقي")

    class _FakeUpdater:
        async def start_polling(self, **kwargs):
            log.info("DRYRUN: وصلنا لبداية polling — الحلقة اشتغلت وبعدها بنخرج")
            raise SystemExit(0)

    class _FakeApp:
        bot = None
        updater = _FakeUpdater()

        async def initialize(self):
            return None

        async def start(self):
            return None

    mod.build_application = lambda: _FakeApp()
    mod.delete_flusher = lambda bot: asyncio.sleep(0)
    mod.info_watch_loop = lambda bot: asyncio.sleep(0)
    asyncio.run(mod.main_loop())
    log.info("DRYRUN: خلصت التجربة بنجاح")
    raise SystemExit(0)

# ---- NSFW guard hook (كشف الإباحي + flood guard) ----
try:
    import nsfwguard
    if nsfwguard.enabled():
        nsfwguard.install(mod)
    else:
        log.info("NSFW: مقفول (NSFW_ON != 1)")
except Exception:
    log.exception("NSFW: الهوك مش اتحمّل — البوت هيكمل من غيره")

asyncio.run(mod.main_loop())
