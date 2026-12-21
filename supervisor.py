#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""supervisor.py — يشغّل بوت الفيديو و channelguard في نفس الكونتينر.

كل بوت عملية منفصلة: لو واحدة وقعت السوبيرفايزر بيرجّعها لوحدها من غير ما يوقف التانية.

المتغيرات:
  BOT_TOKEN        توكن بوت الفيديو (موجود في المشروع أصلاً)
  CG_BOT_TOKEN     توكن channelguard
  OWNER_ID         آيدي المالك (مشترك بين الاتنين)
  VIDEO_ENABLED    "1" (افتراضي) أو "0" لإيقاف بوت الفيديو
  CG_ENABLED       "1" (افتراضي) أو "0" لإيقاف channelguard
  SHOP_BOT_TOKEN   توكن بوت بيع الأرقام (اختياري)
  SHOP_OWNER_IDS   آيدي مالك بوت الأرقام
  SHOP_PG_SCHEMA   سكيما البوستجرس الخاصة بالبوت (افتراضي shop)
  SHOP_ENABLED     "1" (افتراضي) أو "0" لإيقاف بوت الأرقام
  MEMORY_LIMIT_MB  حد الذاكرة للكونتينر (افتراضي 256) — لو قربنا منه،
                   بوت الفيديو هو اللي بيتوقف الأول
  CG_STANDBY       "1" يشغّل channelguard في وضع استعداد: يتحقق من التوكن ويحمّل
                   الحالة من قاعدة البيانات ويطبع الأرقام، من غير polling
"""
import os
import signal
import tarfile
import subprocess
import sys
import time
import logging

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s - supervisor - %(levelname)s - %(message)s")
log = logging.getLogger("supervisor")

HERE = os.path.dirname(os.path.abspath(__file__))
VIDEO_SCRIPT = os.path.join(HERE, "main.py")
CG_SCRIPT = os.path.join(HERE, "channelguard_bot.py")
CG_STANDBY_SCRIPT = os.path.join(HERE, "cg_standby.py")
SHOP_DIR = os.path.join(HERE, "numbers_bot")
SHOP_SCRIPT = os.path.join(SHOP_DIR, "bot.py")
def _shop_tarball():
    """The shop ships as numbers_shop.tar.gz, but GitHub's upload widget
    renames a re-upload to "numbers_shop.tar (N).gz", so take the newest."""
    exact = os.path.join(HERE, "numbers_shop.tar.gz")
    if os.path.exists(exact):
        return exact
    import glob
    found = sorted(glob.glob(os.path.join(HERE, "numbers_shop*.gz")))
    return found[-1] if found else exact


SHOP_TARBALL = _shop_tarball()

RESTART_DELAY = 10
WATCH_EVERY = 5


def flag(name, default="1"):
    return (os.getenv(name, default) or default).strip().lower()


def unpack_shop():
    """The shop ships as a tarball in the repo; the container has no disk to keep
    an extraction, so it is unpacked at every boot."""
    if os.path.exists(SHOP_SCRIPT):
        return True
    if not os.path.exists(SHOP_TARBALL):
        log.error("shop: التار مش موجود: %s", SHOP_TARBALL)
        return False
    try:
        with tarfile.open(SHOP_TARBALL, "r:gz") as tar:
            tar.extractall(HERE)
        log.info("shop: اتفتح من %s", os.path.basename(SHOP_TARBALL))
    except Exception:
        log.exception("shop: فشل فتح التار")
        return False
    return os.path.exists(SHOP_SCRIPT)


def total_rss_mb():
    total = 0
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/status" % pid, "r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if line.startswith("VmRSS:"):
                        total += int(line.split()[1])
                        break
        except Exception:
            continue
    return total // 1024


def child_env(bot_token, standby=False):
    env = os.environ.copy()
    if bot_token:
        env["BOT_TOKEN"] = bot_token
    env.pop("CG_BOT_TOKEN", None)
    if standby:
        env["CG_STANDBY"] = "1"
    return env


def start(name, script, bot_token, standby=False):
    if not os.path.exists(script):
        log.error("%s: الملف مش موجود: %s", name, script)
        return None
    env = child_env(bot_token, standby=standby)
    try:
        p = subprocess.Popen([sys.executable, script], env=env, cwd=HERE)
    except Exception:
        log.exception("%s: فشل التشغيل", name)
        return None
    log.info("%s: اتشغّل pid=%s (%s)", name, p.pid, os.path.basename(script))
    return p


def main():
    video_enabled = flag("VIDEO_ENABLED") != "0"
    cg_enabled = flag("CG_ENABLED") != "0"
    cg_standby = flag("CG_STANDBY", "0") == "1"
    video_token = (os.getenv("BOT_TOKEN") or "").strip()
    cg_token = (os.getenv("CG_BOT_TOKEN") or "").strip()

    log.info("الإعداد: video=%s channelguard=%s (standby=%s) storage=%s",
             video_enabled, cg_enabled, cg_standby,
             "postgres" if os.getenv("DATABASE_URL") else "file")

    children = {}

    if video_enabled:
        if video_token:
            children["video"] = start("video", VIDEO_SCRIPT, video_token)
        else:
            log.error("video: BOT_TOKEN مش موجود — مش هيشتغل")
    else:
        log.info("video: متوقف بـVIDEO_ENABLED=0")

    if cg_enabled:
        if not cg_token:
            log.error("channelguard: CG_BOT_TOKEN مش موجود — مش هيشتغل")
        elif cg_standby:
            children["channelguard-standby"] = start(
                "channelguard-standby", CG_STANDBY_SCRIPT, cg_token, standby=True)
        else:
            children["channelguard"] = start("channelguard", CG_SCRIPT, cg_token)
    else:
        log.info("channelguard: متوقف بـCG_ENABLED=0")

    shop_enabled = flag("SHOP_ENABLED") != "0"
    shop_token = (os.getenv("SHOP_BOT_TOKEN") or "").strip()
    if shop_enabled:
        if not shop_token:
            log.error("shop: SHOP_BOT_TOKEN مش موجود — مش هيشتغل")
        elif not unpack_shop():
            log.error("shop: الكود مش جاهز — مش هيشتغل")
        else:
            children["shop"] = start("shop", SHOP_SCRIPT, "")
    else:
        log.info("shop: متوقف بـSHOP_ENABLED=0")

    if not any(children.values()):
        log.error("مفيش أي بوت اشتغل — الكونتينر هيقفل")
        return 1

    stopping = {"now": False}

    def _stop(signum, frame):
        stopping["now"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    specs = {
        "video": (VIDEO_SCRIPT, video_token, False),
        "channelguard": (CG_SCRIPT, cg_token, False),
        "channelguard-standby": (CG_STANDBY_SCRIPT, cg_token, True),
        "shop": (SHOP_SCRIPT, "", False),
    }

    limit_mb = int(os.getenv("MEMORY_LIMIT_MB", "256") or 256)
    video_cut = False

    while not stopping["now"]:
        time.sleep(WATCH_EVERY)
        # memory guard: the video bot is the one that goes first, never protection
        # and never the shop.
        if not video_cut and "video" in children and children["video"] is not None:
            used = total_rss_mb()
            if used > limit_mb - 40:
                log.warning("الذاكرة %sMB من %sMB — بوقف بوت الفيديو عشان أحافظ على "
                            "channelguard والـ shop", used, limit_mb)
                try:
                    children["video"].terminate()
                except Exception:
                    pass
                children["video"] = None
                video_cut = True
        for name, proc in list(children.items()):
            if proc is None:
                continue
            if name == "video" and video_cut:
                continue
            code = proc.poll()
            if code is None:
                continue
            log.warning("%s: وقف بكود %s — إعادة تشغيل بعد %s ثانية", name, code, RESTART_DELAY)
            time.sleep(RESTART_DELAY)
            if stopping["now"]:
                break
            script, token, standby = specs[name]
            children[name] = start(name, script, token, standby=standby)

    log.info("جالي SIGTERM — بقفل العمليات")
    for name, proc in children.items():
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
    deadline = time.time() + 10
    for name, proc in children.items():
        if proc is None:
            continue
        try:
            proc.wait(timeout=max(1, deadline - time.time()))
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    log.info("خلص")
    return 0


if __name__ == "__main__":
    sys.exit(main())
