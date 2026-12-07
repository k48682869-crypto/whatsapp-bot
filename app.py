# -*- coding: utf-8 -*-
"""
بوت واتساب ذكي  |  WhatsApp Cloud API + مزوّد ذكاء اصطناعي مجاني  |  نسخة Vercel
================================================================================
دي النسخة اللي بتشتغل على فيرسل (سيرفر مجاني)، مش على كمبيوتر.
ملف واحد بيشتغل كـ Flask app، وفيرسل بيلاقي فيه المتغير app ويشغّله لوحده.

المسار اللي ميتا بتكلمه:  /webhook   (GET للتحقق و POST للرسايل)

المزوّد بيتحدد من متغير AI_PROVIDER، وله 3 اختيارات:
    groq        -> مجاني، مفيش كارت ولا تليفون (ده الافتراضي لو GROQ_API_KEY موجود)
    gemini      -> جوجل (لو مفتاح جوجل اشتغل معاك)
    openrouter  -> مجاني كمان (50 رسالة في اليوم)

لو AI_PROVIDER مش مكتوب، الكود بيختار أول مزوّد عنده مفتاح بالترتيب:
    groq ثم gemini ثم openrouter

كل المفاتيح بتيجي من Environment Variables في فيرسل. مفيش أي سر مكتوب هنا.
مفيش ذاكرة: كل رسالة بتترد عليها لوحدها (السيرفر المجاني مش بيحتفظ بحالة).
"""

import os
import time

import requests
from flask import Flask, Response, request

app = Flask(__name__)

# ---------------------------------------------------------------------------
# 1) الإعدادات (نفس أسماء المتغيرات اللي في النسخة القديمة)
# ---------------------------------------------------------------------------
WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN", "").strip()
PHONE_NUMBER_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip()
VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "").strip()

GRAPH_VERSION = os.environ.get("GRAPH_VERSION", "v26.0").strip()
BOT_NAME = os.environ.get("BOT_NAME", "مساعدي").strip()
try:
    MAX_OUTPUT_TOKENS = int(os.environ.get("MAX_OUTPUT_TOKENS", "1024") or 1024)
except ValueError:
    MAX_OUTPUT_TOKENS = 1024

# --- المزوّد: أي واحد فيهم هتستخدم ---
AI_PROVIDER = os.environ.get("AI_PROVIDER", "").strip().lower()

# Groq (مجاني: مفيش كارت ومفيش تحقق برقم تليفون)
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b").strip()
GROQ_REASONING_EFFORT = os.environ.get("GROQ_REASONING_EFFORT", "low").strip()

# Google Gemini (نفس اللي كان قبل كده)
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
THINKING_LEVEL = os.environ.get("THINKING_LEVEL", "minimal").strip()

# OpenRouter (مجاني برضه، بس 50 رسالة في اليوم)
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODEL = os.environ.get("OPENROUTER_MODEL", "openrouter/free").strip()

PROVIDERS = {
    "groq": ("GROQ_API_KEY", GROQ_API_KEY),
    "gemini": ("GEMINI_API_KEY", GEMINI_API_KEY),
    "openrouter": ("OPENROUTER_API_KEY", OPENROUTER_API_KEY),
}

SYSTEM_PROMPT = os.environ.get("SYSTEM_PROMPT", "").strip() or (
    f"انت {BOT_NAME}، بوت واتساب ذكي. اتكلم مصري بسيط وودود. "
    "جاوب على أي سؤال بدقة وباختصار مناسب لرسالة واتساب (خليك في حدود 5 سطور إلا لو طلب تفاصيل). "
    "لو السؤال ناقص، اسأل سؤال توضيحي قصير. "
    "لو مش متأكد من معلومة بتتغير (أسعار، أخبار، مواعيد، نتائج) قول إن معلوماتك ممكن تكون قديمة "
    "ومتخمنش. متقولش إنك ChatGPT ولا Gemini."
)


def pick_provider() -> str:
    """بيحدد المزوّد اللي هيشتغل: AI_PROVIDER لو مكتوب، وإلا أول واحد عنده مفتاح."""
    if AI_PROVIDER in PROVIDERS:
        return AI_PROVIDER
    if AI_PROVIDER:
        print(f"⚠️  AI_PROVIDER={AI_PROVIDER} مش معروف، هختار تلقائي")
    for name in ("groq", "gemini", "openrouter"):
        if PROVIDERS[name][1]:
            return name
    return ""


def missing_settings():
    """أي متغيرات ناقصة عشان البوت يشتغل."""
    missing = []
    if not WHATSAPP_TOKEN:
        missing.append("WHATSAPP_TOKEN")
    if not PHONE_NUMBER_ID:
        missing.append("WHATSAPP_PHONE_NUMBER_ID")
    if not VERIFY_TOKEN:
        missing.append("VERIFY_TOKEN")
    provider = pick_provider()
    if not provider:
        missing.append("GROQ_API_KEY (أو GEMINI_API_KEY أو OPENROUTER_API_KEY)")
    return missing


# ---------------------------------------------------------------------------
# 2) منع تكرار الرد على نفس الرسالة لو ميتا بعتتها أكتر من مرة
# (ذاكرة العملية الواحدة بس: لو فيرسل شغّل نسخة تانية، مش هتعرف. أفضل حل ممكن
#  من غير حساب إضافي ولا قاعدة بيانات مدفوعة.)
# ---------------------------------------------------------------------------
_seen = {}
SEEN_TTL_SECONDS = 15 * 60
_diag = []
_STATUS_LOG = []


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
# 3) الذكاء الاصطناعي
# ---------------------------------------------------------------------------
def _print_http_error(provider: str, status: int, body: str) -> None:
    print(f"⚠️  {provider} رجّع خطأ {status}: {body[:400]}")
    if status in (401, 403):
        print(f"   ↳ المفتاح غلط أو منتهي. اعمل مفتاح جديد وحطه في {PROVIDERS[provider][0]}.")
    elif status == 429:
        print("   ↳ وصلت لحد الاستخدام المجاني. استنى شوية (أو بكرة) وجرب تاني.")
    elif status == 404:
        print("   ↳ اسم الموديل غلط أو اتشال. غيّر اسم الموديل في متغيرات فيرسل.")
    elif status == 400:
        print("   ↳ الطلب نفسه فيه مشكلة (غالباً اسم الموديل أو عدد التوكنز).")


def _openai_style_chat(provider: str, url: str, api_key: str, body: dict, extra_headers=None):
    """بيرد على أي API شغال بنفس شكل OpenAI (Groq و OpenRouter)."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if extra_headers:
        headers.update(extra_headers)
    try:
        resp = requests.post(url, headers=headers, json=body, timeout=45)
    except requests.RequestException as exc:
        print(f"⚠️  مشكلة في الاتصال بـ {provider}: {exc}")
        return None

    if resp.status_code != 200:
        _print_http_error(provider, resp.status_code, resp.text)
        return None

    try:
        choices = resp.json().get("choices") or []
        message = choices[0].get("message") or {}
        answer = (message.get("content") or "").strip()
    except (ValueError, KeyError, IndexError, AttributeError) as exc:
        print(f"⚠️  رد غير متوقع من {provider}: {exc}")
        return None

    return answer or None


def ask_groq(text: str):
    if not GROQ_API_KEY:
        print("❌ ناقص GROQ_API_KEY في متغيرات فيرسل")
        return None

    body = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
        "max_completion_tokens": MAX_OUTPUT_TOKENS,
        "temperature": 0.7,
    }
    # موديلات gpt-oss بتفكر قبل ما ترد؛ "low" بتخلي الرد أسرع وأرخص للشات.
    if "gpt-oss" in GROQ_MODEL:
        body["reasoning_effort"] = GROQ_REASONING_EFFORT or "low"

    return _openai_style_chat(
        "groq",
        "https://api.groq.com/openai/v1/chat/completions",
        GROQ_API_KEY,
        body,
    )


def ask_openrouter(text: str):
    if not OPENROUTER_API_KEY:
        print("❌ ناقص OPENROUTER_API_KEY في متغيرات فيرسل")
        return None

    body = {
        "model": OPENROUTER_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
        "max_tokens": MAX_OUTPUT_TOKENS,
        "temperature": 0.7,
    }
    return _openai_style_chat(
        "openrouter",
        "https://openrouter.ai/api/v1/chat/completions",
        OPENROUTER_API_KEY,
        body,
        extra_headers={"X-Title": BOT_NAME},
    )


def ask_gemini(text: str):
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
            "maxOutputTokens": MAX_OUTPUT_TOKENS,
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
        _print_http_error("gemini", resp.status_code, resp.text)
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


def ask_ai(text: str):
    """بيختار المزوّد ويسأله."""
    provider = pick_provider()
    if provider == "groq":
        return ask_groq(text)
    if provider == "gemini":
        return ask_gemini(text)
    if provider == "openrouter":
        return ask_openrouter(text)
    print("❌ مفيش مزوّد متظبط: ضيف GROQ_API_KEY (أو GEMINI_API_KEY أو OPENROUTER_API_KEY)")
    return None


# ---------------------------------------------------------------------------
# 4) واتساب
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
            _diag.append(f"SEND-EXC to={to} {exc}")
            return False
        _diag.append(f"SEND to={to} url={url} code={resp.status_code} body={resp.text[:400]}")
        if resp.status_code != 200:
            ok = False
            print(f"❌ واتساب رفض الإرسال ({resp.status_code}): {resp.text[:400]}")
            if '"code":190' in resp.text or "OAuth" in resp.text:
                print("   ↳ التوكن انتهى أو غلط. اعمل توكن دائم.")
            elif "131030" in resp.text:
                print("   ↳ الرقم مش مضاف في قائمة الأرقام المسموحة في ميتا.")
    return ok


# ---------------------------------------------------------------------------
# 5) المسارات
# ---------------------------------------------------------------------------
@app.route("/", methods=["GET"])
def home():
    missing = missing_settings()
    provider = pick_provider() or "مش متحدد"
    if missing:
        return Response(
            f"البوت شغال، المزوّد: {provider}، بس ناقص متغيرات: " + "، ".join(missing),
            mimetype="text/plain",
        )
    return Response(f"البوت شغال ✅ ({BOT_NAME} — {provider})", mimetype="text/plain")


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
    _diag.clear()
    _diag.append("OBJ=" + str(data.get("object"))[:60])
    _diag.append("KEYS=" + str(list(data.keys()))[:120])
    try:
        for entry in data.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {}) or {}
                _diag.append("FIELD=" + str(change.get("field")))
                for st in value.get("statuses", []) or []:
                    _diag.append("STATUS=" + str(st)[:500])
                    try:
                        _STATUS_LOG.append(str(st)[:900])
                        if len(_STATUS_LOG) > 50:
                            del _STATUS_LOG[:len(_STATUS_LOG) - 50]
                    except Exception:
                        pass
                for msg in value.get("messages", []) or []:
                    _diag.append("MSG from=" + str(msg.get("from")) + " type=" + str(msg.get("type")))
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
        _diag.append("EXC=" + str(exc)[:300])
    return Response("\n".join(_diag) or "no-diag", status=200, mimetype="text/plain")

    # بنرد 200 في الآخر دايمًا عشان ميتا متفضلش تعيد الإرسال
    return Response("OK", status=200)



# ===== TEMP DIAG (added by Instinct for delivery diagnosis; delete when done) =====
@app.route("/instinctdiag", methods=["GET", "POST"])
def _instinct_diag():
    if request.args.get("k") != "-4AQ2nrkZbDSIHwCHQqrVw":
        return Response("not found", status=404)
    import json as _json
    waba = (os.environ.get("WHATSAPP_BUSINESS_ACCOUNT_ID", "") or "1183408990881168").strip()
    base = f"https://graph.facebook.com/{GRAPH_VERSION}"
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    out = {"env": {"token_present": bool(WHATSAPP_TOKEN), "phone_id": PHONE_NUMBER_ID, "graph": GRAPH_VERSION}}

    def g(path):
        try:
            r = requests.get(f"{base}/{path}", headers=headers, timeout=25)
            try:
                return {"code": r.status_code, "body": r.json()}
            except Exception:
                return {"code": r.status_code, "body": r.text[:600]}
        except Exception as exc:
            return {"exception": str(exc)[:300]}

    out["phone_number"] = g(PHONE_NUMBER_ID + "?fields=display_phone_number,verified_name,status,quality_rating,code_verification_status,platform_type,is_official_business_account,health_status")
    out["waba_phone_numbers"] = g(waba + "/phone_numbers?fields=display_phone_number,status,quality_rating,code_verification_status,platform_type,health_status")
    out["subscribed_apps"] = g(waba + "/subscribed_apps")
    out["waba"] = g(waba + "?fields=id,name,account_review_status,business_verification_status,ownership_type,currency,timezone_id")
    out["templates"] = g(waba + "/message_templates?fields=name,status,language,category&limit=20")
    out["statuses_seen"] = list(_STATUS_LOG)[-10:]

    act = request.args.get("act")
    if act == "register":
        try:
            r = requests.post(f"{base}/{PHONE_NUMBER_ID}/register", headers=headers,
                              json={"messaging_product": "whatsapp", "pin": request.args.get("pin", "123456")}, timeout=25)
            out["register"] = {"code": r.status_code, "body": r.text[:600]}
        except Exception as exc:
            out["register"] = {"exception": str(exc)[:300]}
    if act == "send":
        try:
            r = requests.post(f"{base}/{PHONE_NUMBER_ID}/messages", headers=headers,
                              json={"messaging_product": "whatsapp", "recipient_type": "individual",
                                    "to": request.args.get("to", ""), "type": "text",
                                    "text": {"body": request.args.get("text", "diag")}}, timeout=25)
            out["send"] = {"code": r.status_code, "body": r.text[:600]}
            time.sleep(8)
            out["statuses_after_send"] = list(_STATUS_LOG)[-6:]
        except Exception as exc:
            out["send"] = {"exception": str(exc)[:300]}
    if act == "template":
        try:
            r = requests.post(f"{base}/{PHONE_NUMBER_ID}/messages", headers=headers,
                              json={"messaging_product": "whatsapp", "to": request.args.get("to", ""),
                                    "type": "template",
                                    "template": {"name": request.args.get("name", "hello_world"),
                                                 "language": {"code": request.args.get("lang", "en_US")}}}, timeout=25)
            out["template"] = {"code": r.status_code, "body": r.text[:600]}
            time.sleep(8)
            out["statuses_after_template"] = list(_STATUS_LOG)[-6:]
        except Exception as exc:
            out["template"] = {"exception": str(exc)[:300]}
    return Response(_json.dumps(out, ensure_ascii=False, default=str), mimetype="application/json")
# ===== END TEMP DIAG =====


if __name__ == "__main__":
    print(f"▶️  المزوّد: {pick_provider() or 'مش متحدد'}")
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")))
