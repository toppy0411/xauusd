import os
import re
import sys
import time
import threading
import requests
from datetime import datetime
from zoneinfo import ZoneInfo
from flask import Flask, request, jsonify

sys.stdout.reconfigure(line_buffering=True)

# ==========================================
# 1. การตั้งค่า (ดึงจาก Railway Variables)
# ==========================================
DISCORD_1234_WEBHOOK_URL = os.getenv("DISCORD_1234_WEBHOOK_URL", "").strip()
DISCORD_BOT_TOKEN = os.getenv("DISCORD_BOT_TOKEN", "").strip()
SIGNAL_CHANNEL_ID = os.getenv("SIGNAL_CHANNEL_ID", "1583061230459945021").strip()
PRICE_API_KEY = os.getenv("PRICE_API_KEY", "").strip()
PRICE_SIDE = os.getenv("PRICE_SIDE", "mid").strip().lower()  # bid | ask | mid

MAX_PRICE_AGE_SEC = float(os.getenv("MAX_PRICE_AGE_SEC", "45"))
POLL_SECONDS = float(os.getenv("POLL_SECONDS", "3"))
ALERT_COOLDOWN_SEC = float(os.getenv("ALERT_COOLDOWN_SEC", "180"))
PORT = int(os.getenv("PORT", "8080"))

TZ_BANGKOK = ZoneInfo("Asia/Bangkok")

app = Flask(__name__)

state_lock = threading.Lock()
latest_price = {
    "symbol": None,
    "bid": None,
    "ask": None,
    "mid": None,
    "mt5_time": None,
    "received_at": 0.0,
}
latest_fibo = {
    "fibo0": None,
    "fibo1": None,
    "message_id": None,
    "updated_at": 0.0,
}
last_alert_info = {
    "key": None,
    "sent_at": 0.0,
    "side": None,
    "price": None,
}


# ==========================================
# 2. HTTP Endpoints (/health, /price)
# ==========================================
@app.get("/health")
def health():
    now = time.time()
    with state_lock:
        age = (now - latest_price["received_at"]) if latest_price["received_at"] > 0 else None
        is_fresh = (age is not None) and (age <= MAX_PRICE_AGE_SEC)
        return jsonify({
            "ok": True,
            "price_fresh": is_fresh,
            "price_age_sec": round(age, 2) if age is not None else None,
            "max_price_age_sec": MAX_PRICE_AGE_SEC,
            "price_side": PRICE_SIDE,
            "latest_price": {
                "symbol": latest_price["symbol"],
                "bid": latest_price["bid"],
                "ask": latest_price["ask"],
                "mid": latest_price["mid"],
            },
            "latest_fibo": {
                "fibo0": latest_fibo["fibo0"],
                "fibo1": latest_fibo["fibo1"],
            },
            "last_alert": {
                "side": last_alert_info["side"],
                "price": last_alert_info["price"],
                "sent_at": last_alert_info["sent_at"],
            },
        }), 200


@app.post("/price")
def ingest_price():
    if PRICE_API_KEY:
        req_key = (request.headers.get("X-PRICE-KEY") or "").strip()
        if req_key != PRICE_API_KEY:
            return jsonify({"ok": False, "error": "unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    try:
        bid = float(data.get("bid", 0))
        ask = float(data.get("ask", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "invalid bid/ask"}), 400

    if bid <= 0 or ask <= 0:
        return jsonify({"ok": False, "error": "bid/ask must be > 0"}), 400

    symbol = str(data.get("symbol") or "XAUUSD").strip()
    mt5_time = data.get("time")
    mid = (bid + ask) / 2.0

    with state_lock:
        latest_price.update({
            "symbol": symbol,
            "bid": bid,
            "ask": ask,
            "mid": mid,
            "mt5_time": mt5_time,
            "received_at": time.time(),
        })

    return jsonify({"ok": True, "symbol": symbol, "bid": bid, "ask": ask, "mid": round(mid, 5)}), 200


# ==========================================
# 3. อ่าน Fibo0 / Fibo1 ล่าสุดจาก Discord (Read-Only)
# ==========================================
def extract_message_text(msg: dict) -> str:
    parts = [msg.get("content") or ""]
    for emb in msg.get("embeds") or []:
        if emb.get("title"):
            parts.append(emb["title"])
        if emb.get("description"):
            parts.append(emb["description"])
        for f in emb.get("fields") or []:
            parts.append(f"{f.get('name', '')} {f.get('value', '')}")
        footer = emb.get("footer") or {}
        if footer.get("text"):
            parts.append(footer["text"])
    return "\n".join(parts)


def is_topten_1234_message(msg: dict) -> bool:
    author = msg.get("author") or {}
    name = f"{author.get('username', '')} {author.get('global_name', '')}".lower()
    if "1234" in name:
        return True
    text = extract_message_text(msg).lower()
    return ("topten 1234" in text) or ("sell1234" in text) or ("buy1234" in text)


def parse_fibo_0_and_1(text: str):
    m_f0 = re.search(r"\(0\.0\)[^0-9\-]*([0-9]+(?:\.[0-9]+)?)", text)
    m_f1 = re.search(r"\(1\.0\)[^0-9\-]*([0-9]+(?:\.[0-9]+)?)", text)
    if not (m_f0 and m_f1):
        return None
    f0 = float(m_f0.group(1))
    f1 = float(m_f1.group(1))
    if f0 <= 0 or f1 <= 0 or f0 == f1:
        return None
    return f0, f1


def fetch_latest_fibo_from_discord():
    if not (DISCORD_BOT_TOKEN and SIGNAL_CHANNEL_ID):
        return None

    url = f"https://discord.com/api/v10/channels/{SIGNAL_CHANNEL_ID}/messages?limit=20"
    headers = {"Authorization": f"Bot {DISCORD_BOT_TOKEN}"}
    try:
        r = requests.get(url, headers=headers, timeout=10)
        if r.status_code != 200:
            print(f"[WARN] Discord GET status={r.status_code}", flush=True)
            return None
        messages = r.json()
        for msg in messages:
            if is_topten_1234_message(msg):
                continue
            parsed = parse_fibo_0_and_1(extract_message_text(msg))
            if parsed:
                f0, f1 = parsed
                return f0, f1, msg.get("id")
    except Exception as e:
        print(f"[ERROR] อ่าน Discord ไม่สำเร็จ: {e}", flush=True)
    return None


def get_live_xauusd_price():
    now = time.time()
    with state_lock:
        if latest_price["received_at"] <= 0:
            return None
        if (now - latest_price["received_at"]) > MAX_PRICE_AGE_SEC:
            return None
        if PRICE_SIDE == "bid":
            return latest_price["bid"]
        if PRICE_SIDE == "ask":
            return latest_price["ask"]
        return latest_price["mid"]


# ==========================================
# 4. ส่งแจ้งเตือน Sell1234 / Buy1234 เข้า Discord
# ==========================================
def send_1234_alert(signal_label: str, price: float, fibo0: float, fibo1: float):
    if not DISCORD_1234_WEBHOOK_URL:
        print("[WARN] ไม่พบ DISCORD_1234_WEBHOOK_URL", flush=True)
        return False

    is_sell = "Sell" in signal_label
    color = 15158332 if is_sell else 3066993
    now_str = datetime.now(TZ_BANGKOK).strftime("%H:%M:%S น.")

    payload = {
        "username": "TOPTEN 1234",
        "embeds": [
            {
                "title": f"🚨 จังหวะ {signal_label} ในดิสคอร์สห้อง signal",
                "color": color,
                "fields": [
                    {"name": "ราคาปัจจุบัน (MT5)", "value": f"`{price:.2f}`", "inline": True},
                    {"name": "Fibo 0.0", "value": f"`{fibo0:.2f}`", "inline": True},
                    {"name": "Fibo 1.0", "value": f"`{fibo1:.2f}`", "inline": True},
                ],
                "footer": {"text": f"TOPTEN 1234 • {now_str}"},
            }
        ],
    }

    try:
        r = requests.post(DISCORD_1234_WEBHOOK_URL, json=payload, timeout=10)
        if 200 <= r.status_code < 300:
            print(
                f"[SENT] จังหวะ {signal_label} ในดิสคอร์สห้อง signal | price={price:.2f} fibo0={fibo0:.2f} fibo1={fibo1:.2f}",
                flush=True,
            )
            return True
        print(f"[WARN] Webhook status={r.status_code} {r.text}", flush=True)
    except Exception as e:
        print(f"[ERROR] ส่ง Webhook ไม่สำเร็จ: {e}", flush=True)
    return False


# ==========================================
# 5. Background Watcher Loop
# ==========================================
def watcher_loop():
    print("🚀 TOPTEN 1234 Watcher (MT5 /price mode) เริ่มทำงาน...", flush=True)
    last_fibo_fetch = 0.0

    while True:
        now = time.time()

        # อัปเดต Fibo ล่าสุดจาก Discord ทุก 10 วินาที
        if (now - last_fibo_fetch) >= 10.0:
            res = fetch_latest_fibo_from_discord()
            last_fibo_fetch = now
            if res:
                f0, f1, msg_id = res
                with state_lock:
                    latest_fibo["fibo0"] = f0
                    latest_fibo["fibo1"] = f1
                    latest_fibo["message_id"] = msg_id
                    latest_fibo["updated_at"] = now

        price = get_live_xauusd_price()
        with state_lock:
            f0 = latest_fibo["fibo0"]
            f1 = latest_fibo["fibo1"]

        if price is not None and f0 is not None and f1 is not None:
            signal_label = None
            if f0 > f1 and price > f0:
                signal_label = "Sell1234"
            elif f0 < f1 and price < f0:
                signal_label = "Buy1234"

            if signal_label:
                alert_key = f"{signal_label}:{round(f0, 2)}:{round(f1, 2)}"
                with state_lock:
                    same_key = (last_alert_info["key"] == alert_key)
                    in_cooldown = (now - last_alert_info["sent_at"]) < ALERT_COOLDOWN_SEC
                if not (same_key and in_cooldown):
                    if send_1234_alert(signal_label, price, f0, f1):
                        with state_lock:
                            last_alert_info["key"] = alert_key
                            last_alert_info["sent_at"] = now
                            last_alert_info["side"] = signal_label
                            last_alert_info["price"] = price

        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    t = threading.Thread(target=watcher_loop, daemon=True)
    t.start()
    app.run(host="0.0.0.0", port=PORT, threaded=True)
