# -*- coding: utf-8 -*-
"""
بوت واتساب ذكي  |  WhatsApp Cloud API + Google Gemini  |  نسخة Vercel
=====================================================================
دي النسخة اللي بتشتغل على فيرسل (سيرفر مجاني)، مش على كمبيوتر.
ملف واحد بيشتغل كـ Flask app، وفيرسل بيلاقي فيه المتغير app ويشغّله لوحده.

المسار اللي ميتا بتكلمه:  /webhook   (GET للتحقق و POST للرسايل)

كل المفاتيح بتيجي من Environment Variables في فيرسل. مفيش أي سر مكتوب هنا.
مفيش ذاكرة: كل رسالة بتترد عليها لوحدها (السيرفر المجاني مش بيحتفظ بحالة).
"""

import os
import time

import requests
from flask import Flask, Response, request

app = Flask(__name__)

# ---------------------------------------------------------------------------
# الإعدادات (نفس أسماء المتغيرات اللي في ملف .env بتاع النسخة القديمة)
# ---------------------------------------------------------------------------
WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN", "").strip()
PHONE_NUMBER_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip()
VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
THINKING_LEVEL = os.environ.get("THINKING_LEVEL", "minimal").strip()
GRAPH_VERSION = os.environ.get("GRAPH_VERSION", "v26.0").strip()
BOT_NAME = os.environ.get("BOT_NAME", "مساعدي").strip()

SYSTEM_PROMPT = os.environ.get("SYSTEM_PROMPT", "").strip() or (
    f"انت {BOT_NAME}، بوت واتساب ذكي. اتكلم مصري بسيط وودود. "
    "جاوب على أي سؤال بدقة وباختصار مناسب لرسالة واتساب (خليك في حدود 5 سطور إلا لو طلب تفاصيل). "
    "لو السؤال ناقص، اسأل سؤال توضيحي قصير. "
    "لو مش متأكد من معلومة بتتغير (أسعار، أخبار، مواعيد، نتائج) قول إن معلوماتك ممكن تكون قديمة "
    "ومتخمنش. متقولش إنك ChatGPT ولا Gemini."
)

# ---------------------------------------------------------------------------
# منع تكرار الرد على نفس الرسالة لو ميتا بعتتها أكتر من مرة
# (ذاكرة العملية الواحدة بس: لو فيرسل شغّل نسخة تانية، مش هتعرف. أفضل حل ممكن
#  من غير حساب إضافي ولا قاعدة بيانات مدفوعة.)
# ---------------------------------------------------------------------------
_seen = {}
SEEN_TTL_SECONDS = 15 * 60


def already_seen(message_id: str) -> bool:
    now = time.time()
    if len(_seen) > 500:
        for key, ts in list(_seen.items()):
            if now - ts > SEEN_TTL_SECONDS:
                _seen.pop(key, None)
        if len(_seen) > 2000:
            _seen.clear()
    ts = _seen.get(message_id)
    if ts and now - ts < SEEN_TTL_SECONDS:
        return True
    _seen[message_id] = now
    return False


# ---------------------------------------------------------------------------
# Gemini
# ---------------------------------------------------------------------------
def ask_ai(text: str):
    if not GEMINI_API_KEY:
        print("❌ ناقص GEMINI_API_KEY في متغيرات فيرسل")
        return None

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent"
    )
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": {
            "maxOutputTokens": 1024,
            "thinkingConfig": {"thinkingLevel": THINKING_LEVEL},
        },
    }
    try:
        resp = requests.post(
            url,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": GEMINI_API_KEY,
            },
            json=body,
            timeout=45,
        )
    except requests.RequestException as exc:
        print(f"⚠️  مشكلة في الاتصال بجوجل: {exc}")
        return None

    if resp.status_code != 200:
        print(f"⚠️  Gemini رجّع خطأ {resp.status_code}: {resp.text[:400]}")
        return None

    try:
        candidates = resp.json().get("candidates") or []
        parts = (candidates[0].get("content") or {}).get("parts") or []
        answer = "".join(
            p.get("text", "") for p in parts if p.get("text") and not p.get("thought")
        ).strip()
    except (ValueError, KeyError, IndexError) as exc:
        print(f"⚠️  رد غير متوقع من Gemini: {exc}")
        return None

    return answer or None


# ---------------------------------------------------------------------------
# واتساب
# ---------------------------------------------------------------------------
def split_text(text: str, limit: int = 3800):
    if len(text) <= limit:
        return [text]
    chunks, current = [], ""
    for line in text.splitlines(keepends=True):
        if len(current) + len(line) > limit:
            if current:
                chunks.append(current)
            while len(line) > limit:
                chunks.append(line[:limit])
                line = line[limit:]
            current = line
        else:
            current += line
    if current:
        chunks.append(current)
    return chunks


def send_whatsapp(to: str, text: str) -> bool:
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        print("❌ ناقص WHATSAPP_TOKEN أو WHATSAPP_PHONE_NUMBER_ID في متغيرات فيرسل")
        return False

    url = f"https://graph.facebook.com/{GRAPH_VERSION}/{PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json",
    }
    ok = True
    for chunk in split_text(text):
        body = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "text",
            "text": {"body": chunk, "preview_url": False},
        }
        try:
            resp = requests.post(url, headers=headers, json=body, timeout=20)
        except requests.RequestException as exc:
            print(f"❌ مشكلة في الاتصال بواتساب: {exc}")
            return False
        if resp.status_code != 200:
            ok = False
            print(f"❌ واتساب رفض الإرسال ({resp.status_code}): {resp.text[:400]}")
            if '"code":190' in resp.text or "OAuth" in resp.text:
                print("   ↳ التوكن انتهى أو غلط. اعمل توكن دائم.")
            elif "131030" in resp.text:
                print("   ↳ الرقم مش مضاف في قائمة الأرقام المسموحة في ميتا.")
    return ok


# ---------------------------------------------------------------------------
# المسارات
# ---------------------------------------------------------------------------
@app.route("/", methods=["GET"])
def home():
    missing = [
        name
        for name, value in [
            ("WHATSAPP_TOKEN", WHATSAPP_TOKEN),
            ("WHATSAPP_PHONE_NUMBER_ID", PHONE_NUMBER_ID),
            ("VERIFY_TOKEN", VERIFY_TOKEN),
            ("GEMINI_API_KEY", GEMINI_API_KEY),
        ]
        if not value
    ]
    if missing:
        return Response(
            "البوت شغال، بس ناقص متغيرات: " + "، ".join(missing), mimetype="text/plain"
        )
    return Response(f"البوت شغال ✅ ({BOT_NAME})", mimetype="text/plain")


@app.route("/webhook", methods=["GET"])
def verify_webhook():
    mode = request.args.get("hub.mode")
    token = request.args.get("hub.verify_token")
    challenge = request.args.get("hub.challenge", "")
    if mode == "subscribe" and token and token == VERIFY_TOKEN:
        print("✅ ميتا أكّدت الويب هوك بنجاح")
        return Response(challenge, status=200, mimetype="text/plain")
    print("❌ محاولة تحقق فاشلة: الـ verify token مش مطابق")
    return Response("Forbidden", status=403)


@app.route("/webhook", methods=["POST"])
def receive_webhook():
    data = request.get_json(silent=True) or {}
    try:
        for entry in data.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {}) or {}
                for msg in value.get("messages", []) or []:
                    message_id = msg.get("id") or ""
                    if message_id and already_seen(message_id):
                        print(f"↩️  رسالة مكررة، اتجاهلت: {message_id}")
                        continue

                    sender = msg.get("from")
                    if not sender:
                        continue

                    if msg.get("type") != "text":
                        send_whatsapp(sender, "معلش، أنا برد على الرسايل النصية بس دلوقتي 🙂")
                        continue

                    body = ((msg.get("text") or {}).get("body") or "").strip()
                    if not body:
                        continue

                    print(f"📩 رسالة من {sender}: {body[:80]}")
                    answer = ask_ai(body)
                    if answer:
                        send_whatsapp(sender, answer)
                    else:
                        send_whatsapp(
                            sender,
                            "معلش، حصلت مشكلة مؤقتة وأنا بفكر في الرد 🙏 جرّب تبعت تاني بعد شوية.",
                        )
    except Exception as exc:  # ماينفعش أي رسالة توقّع الويب هوك
        print(f"⚠️  خطأ في قراءة الويب هوك: {exc}")

    # بنرد 200 في الآخر دايمًا عشان ميتا متفضلش تعيد الإرسال
    return Response("OK", status=200)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")))
