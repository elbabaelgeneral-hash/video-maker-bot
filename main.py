#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Video maker bot: one prompt in, one talking-character video out.

Telegram bot (long polling, stdlib only) -> Fablun H3 Pro API (text-to-video with
native audio / spoken dialogue) -> sends the finished MP4 back to the owner.

Env vars:
  BOT_TOKEN        Telegram bot token (required)
  FABLUN_API_KEY   Fablun API key (required)
  OWNER_ID         Telegram user id allowed to use the bot (default 8772508181)
  START_BALANCE    free credit in USD the account started with (default 1.00)
"""

import json
import os
import sys
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
FABLUN_API_KEY = os.environ.get("FABLUN_API_KEY", "").strip()
OWNER_ID = int(os.environ.get("OWNER_ID", "8772508181"))
START_BALANCE = float(os.environ.get("START_BALANCE", "1.00"))

TG = "https://api.telegram.org/bot" + BOT_TOKEN + "/"
FABLUN = "https://fablun.com/api/v3"
STATE_PATH = os.environ.get("STATE_PATH", "state.json")

MODEL = "h3-pro"
PRICE_PER_SEC = {"480p": 0.025, "720p": 0.052}
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


# ---------------------------------------------------------------- state

def load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {"offset": 0, "spent": 0.0, "users": {}}


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    os.replace(tmp, STATE_PATH)


def user_cfg(state, uid):
    users = state.setdefault("users", {})
    cfg = users.setdefault(str(uid), {"ratio": "16:9", "duration": 5, "resolution": "480p"})
    cfg.setdefault("ratio", "16:9")
    cfg.setdefault("duration", 5)
    cfg.setdefault("resolution", "480p")
    return cfg


def remaining(state):
    return round(START_BALANCE - float(state.get("spent", 0.0)), 4)


# ---------------------------------------------------------------- telegram

def tg(method, params=None, files=None, timeout=60):
    params = params or {}
    if files:
        boundary = "----fablun" + uuid.uuid4().hex
        body = bytearray()
        for key, value in params.items():
            body += ("--" + boundary + "\r\n").encode()
            body += ('Content-Disposition: form-data; name="%s"\r\n\r\n' % key).encode()
            body += str(value).encode("utf-8") + b"\r\n"
        for key, (filename, content, ctype) in files.items():
            body += ("--" + boundary + "\r\n").encode()
            body += ('Content-Disposition: form-data; name="%s"; filename="%s"\r\n'
                     % (key, filename)).encode()
            body += ("Content-Type: %s\r\n\r\n" % ctype).encode()
            body += content + b"\r\n"
        body += ("--" + boundary + "--\r\n").encode()
        req = urllib.request.Request(TG + method, data=bytes(body), method="POST")
        req.add_header("Content-Type", "multipart/form-data; boundary=" + boundary)
    else:
        data = urllib.parse.urlencode(params).encode()
        req = urllib.request.Request(TG + method, data=data, method="POST")
    req.add_header("User-Agent", UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode())
        except Exception:
            return {"ok": False, "description": "HTTP %s" % exc.code}
    except Exception as exc:
        return {"ok": False, "description": str(exc)}


def say(chat_id, text, reply_markup=None):
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": "true"}
    if reply_markup:
        params["reply_markup"] = json.dumps(reply_markup)
    return tg("sendMessage", params)


def typing(chat_id):
    tg("sendChatAction", {"chat_id": chat_id, "action": "upload_video"}, timeout=15)


# ---------------------------------------------------------------- fablun

def fablun_post(path, payload):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(FABLUN + path, data=data, method="POST")
    req.add_header("Authorization", "Bearer " + FABLUN_API_KEY)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    req.add_header("Idempotency-Key", str(uuid.uuid4()))
    req.add_header("User-Agent", UA)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode())


def fablun_get(path):
    req = urllib.request.Request(FABLUN + path)
    req.add_header("Authorization", "Bearer " + FABLUN_API_KEY)
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", UA)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode())


def download(url, limit=45 * 1024 * 1024):
    req = urllib.request.Request(url)
    req.add_header("User-Agent", UA)
    with urllib.request.urlopen(req, timeout=180) as resp:
        chunks, total = [], 0
        while True:
            block = resp.read(1 << 16)
            if not block:
                break
            total += len(block)
            if total > limit:
                raise RuntimeError("video too large")
            chunks.append(block)
    return b"".join(chunks)


# ---------------------------------------------------------------- prompts

STYLE_HINT = ("Cinematic, natural motion, consistent characters, sharp detail. "
              "If characters speak, their mouths move in sync with the words and the speech is clear.")


def build_prompt(text, cfg):
    text = text.strip()
    hint = STYLE_HINT
    if cfg.get("ratio") == "9:16":
        hint = "Vertical 9:16 short-video framing. " + hint
    return text + "\n\n" + hint


def make_video(chat_id, text, cfg, state):
    ratio = cfg["ratio"]
    duration = int(cfg["duration"])
    resolution = cfg.get("resolution", "480p")
    cost = round(duration * PRICE_PER_SEC.get(resolution, 0.025), 4)

    left = remaining(state)
    if left < cost:
        say(chat_id, "الرصيد المجاني خلص 😅\nالباقي: <b>$%.2f</b> والفيديو الجديد محتاج <b>$%.2f</b>.\n"
                     "مش هعمل حاجة مدفوعة من غير ما تقولي." % (left, cost))
        return

    prompt = build_prompt(text, cfg)
    if len(prompt) > 2000:
        prompt = prompt[:1980] + "…"

    say(chat_id, "استلمت البرومت ✅\nبشتغل عليه دلوقتي… الفيديو بياخد من دقيقة لتلاتة.")
    typing(chat_id)

    try:
        job = fablun_post("/contents/generations/tasks", {
            "model": MODEL,
            "content": [{"type": "text", "text": prompt}],
            "resolution": resolution,
            "duration": duration,
            "ratio": ratio,
            "seed": -1,
        })
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        say(chat_id, "المزوّد رفض الطلب:\n<code>%s</code>" % escape(detail))
        return
    except Exception as exc:
        say(chat_id, "مشكلة في الاتصال بالمزوّد: %s" % escape(str(exc)))
        return

    task_id = job.get("id")
    if not task_id:
        say(chat_id, "مفيش رقم تاسك في الرد: <code>%s</code>" % escape(json.dumps(job)[:300]))
        return

    deadline = time.time() + 15 * 60
    status, info = "queued", {}
    while time.time() < deadline:
        time.sleep(5)
        try:
            info = fablun_get("/contents/generations/tasks/" + task_id)
        except Exception:
            continue
        status = info.get("status", "unknown")
        if status in ("succeeded", "failed", "cancelled"):
            break

    if status != "succeeded":
        err = info.get("error") or status
        say(chat_id, "الفيديو ما جاهزش: %s" % escape(str(err)))
        return

    url = (info.get("content") or {}).get("video_url")
    if not url:
        say(chat_id, "خلص بس مفيش لينك فيديو.")
        return

    try:
        blob = download(url)
    except Exception as exc:
        say(chat_id, "تنزيل الفيديو فشل: %s" % escape(str(exc)))
        return

    charged = float(((info.get("cost") or {}).get("amount_micros") or int(cost * 1e6)) / 1e6)
    state["spent"] = round(float(state.get("spent", 0.0)) + charged, 6)
    save_state(state)

    caption = ("🎬 الفيديو جاهز\n<b>%s</b>\n\nالموديل: %s · %ss · %s · %s\n"
               "تكلفة الفيديو: $%.3f\nالباقي من الرصيد المجاني: $%.3f"
               % (escape(text[:300]), MODEL, duration, resolution, ratio, charged, remaining(state)))

    res = tg("sendVideo", {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML",
                           "supports_streaming": "true"},
             files={"video": ("video.mp4", blob, "video/mp4")}, timeout=300)
    if not res.get("ok"):
        tg("sendDocument", {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML"},
           files={"document": ("video.mp4", blob, "video/mp4")}, timeout=300)


def escape(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


# ---------------------------------------------------------------- commands

HELP = (
    "<b>صانع الفيديوهات</b>\n"
    "ابعتلي أي برومت بالعربي أو الإنجليزي، وأنا أرجّعلك فيديو فيه شخصيات بتتحرك وبتتكلم.\n\n"
    "أوامر:\n"
    "/vertical فيديو طولي 9:16 (شورتس/تيك توك)\n"
    "/horizontal فيديو عرضي 16:9 (يوتيوب)\n"
    "/duration 5 أو 10 أو 12 ثانية\n"
    "/credit الرصيد المجاني الباقي\n"
    "/id رقم حسابك\n\n"
    "نصيحة: اكتب مين الشخصيات، هما فين، وبيقولوا إيه بالظبط بين علامات تنصيص.\n"
    "خلي الكلام قصير: سطر أو سطرين — الكلام الطويل بيتلخبط في النطق."
)


def handle_update(state, update):
    msg = update.get("message") or update.get("edited_message") or {}
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    uid = (msg.get("from") or {}).get("id")
    text = (msg.get("text") or "").strip()
    if not chat_id or not text:
        return

    if OWNER_ID and uid != OWNER_ID:
        say(chat_id, "البوت ده خاص. لو صاحبه عايز يشاركه يكلمه.")
        return

    cfg = user_cfg(state, uid)
    low = text.lower()

    if low.startswith("/start") or low.startswith("/help"):
        say(chat_id, HELP)
        return
    if low.startswith("/id"):
        say(chat_id, "ID: <code>%s</code>" % uid)
        return
    if low.startswith("/credit") or low.startswith("/رصيد"):
        say(chat_id, "الرصيد المجاني الباقي: <b>$%.3f</b>\n"
                     "الفيديو 5 ثواني 480p = $0.125 · 10 ثواني = $0.250" % remaining(state))
        return
    if low.startswith("/vertical"):
        cfg["ratio"] = "9:16"
        save_state(state)
        say(chat_id, "تمام، من دلوقتي الفيديوهات طولية 9:16 📱")
        return
    if low.startswith("/horizontal"):
        cfg["ratio"] = "16:9"
        save_state(state)
        say(chat_id, "تمام، من دلوقتي الفيديوهات عرضية 16:9 🖥")
        return
    if low.startswith("/duration"):
        parts = text.split()
        if len(parts) > 1 and parts[1].isdigit() and int(parts[1]) in (5, 10, 12):
            cfg["duration"] = int(parts[1])
            save_state(state)
            say(chat_id, "مدة الفيديو: %s ثانية" % parts[1])
        else:
            say(chat_id, "استخدم: <code>/duration 5</code> أو <code>10</code> أو <code>12</code>")
        return
    if low.startswith("/"):
        say(chat_id, "أمر مش معروف. /help")
        return

    make_video(chat_id, text, cfg, state)


def main():
    if not BOT_TOKEN or not FABLUN_API_KEY:
        print("missing BOT_TOKEN or FABLUN_API_KEY", flush=True)
        sys.exit(1)

    state = load_state()
    print("bot starting; remaining $%.3f" % remaining(state), flush=True)
    while True:
        try:
            updates = tg("getUpdates", {"offset": state["offset"], "timeout": 50}, timeout=70)
            if not updates.get("ok"):
                print("getUpdates failed:", updates.get("description"), flush=True)
                time.sleep(5)
                continue
            for update in updates.get("result", []):
                state["offset"] = update["update_id"] + 1
                save_state(state)
                try:
                    handle_update(state, update)
                except Exception as exc:
                    print("handler error:", repr(exc), flush=True)
        except KeyboardInterrupt:
            break
        except Exception as exc:
            print("loop error:", repr(exc), flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
