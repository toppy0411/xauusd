import os
import re
import sys
import time
import json
import requests
import yfinance as yf

sys.stdout.reconfigure(line_buffering=True)

WEBHOOK_URL = os.getenv("DISCORD_1234_WEBHOOK_URL", "")
DISCORD_BOT_TOKEN = os.getenv("DISCORD_BOT_TOKEN", "")  # ใช้กรณีอ่านการ์ดล่าสุดจากห้อง signal
SIGNAL_CHANNEL_ID = os.getenv("SIGNAL_CHANNEL_ID", "")  # ID ห้อง #xauusd-signal

POLL_SECONDS = int(os.getenv("POLL_SECONDS", "20"))
COOLDOWN_SECONDS = int(os.getenv("COOLDOWN_SECONDS", "900"))  # กันสแปม 15 นาทีต่อเงื่อนไขเดิม

# ค่าสำรองกรณีไม่ได้เปิดโหมดอ่านจาก Discord API
FIBO0_FALLBACK = os.getenv("FIBO0", "")
FIBO1_FALLBACK = os.getenv("FIBO1", "")


def fetch_latest_fibo_from_discord():
    if not (DISCORD_BOT_TOKEN and SIGNAL_CHANNEL_ID):
        if FIBO0_FALLBACK and FIBO1_FALLBACK:
            return float(FIBO0_FALLBACK), float(FIBO1_FALLBACK)
        return None

    url = f"https://discord.com/api/v10/channels/{SIGNAL_CHANNEL_ID}/messages?limit=15"
    headers = {"Authorization": f"Bot {DISCORD_BOT_TOKEN}"}
    r = requests.get(url, headers=headers, timeout=15)
    r.raise_for_status()

    for msg in r.json():
        chunks = [msg.get("content", "")]
        for emb in msg.get("embeds", []):
            chunks.append(emb.get("title", ""))
            chunks.append(emb.get("description", ""))
            for f in emb.get("fields", []):
                chunks.append(f"{f.get('name', '')} {f.get('value', '')}")
        text = "\n".join(chunks)

        m0 = re.search(r"\(0\.0\)[^0-9\-]*([0-9]+(?:\.[0-9]+)?)", text)
        m1 = re.search(r"\(1\.0\)[^0-9\-]*([0-9]+(?:\.[0-9]+)?)", text)
        if m0 and m1:
            return float(m0.group(1)), float(m1.group(1))
    return None


def fetch_xauusd_price():
    for sym in ("XAUUSD=X", "GC=F"):
        try:
            df = yf.download(sym, period="1d", interval="1m", progress=False)
            if df is not None and not df.empty:
                close_col = df["Close"]
                if hasattr(close_col, "iloc"):
                    val = close_col.iloc[-1]
                    price = float(val.iloc[0] if hasattr(val, "iloc") else val)
                    if price > 0:
                        return price
        except Exception as e:
            print(f"[WARN] ดึงราคา {sym} ไม่สำเร็จ: {e}", flush=True)
    return None


def send_alert(side_msg, fibo0, fibo1, price, is_sell):
    if not WEBHOOK_URL:
        print("[WARN] ยังไม่ได้ตั้งค่า DISCORD_1234_WEBHOOK_URL", flush=True)
        return

    payload = {
        "username": "TOPTEN 1234",
        "content": side_msg,
        "embeds": [
            {
                "title": f"{'🔴' if is_sell else '🟢'} {side_msg}",
                "color": 15158332 if is_sell else 3066993,
                "fields": [
                    {"name": "Asset", "value": "`XAUUSD`", "inline": True},
                    {"name": "Fibo0 ล่าสุด", "value": f"`{fibo0:.2f}`", "inline": True},
                    {"name": "Fibo1 ล่าสุด", "value": f"`{fibo1:.2f}`", "inline": True},
                    {"name": "ราคาปัจจุบัน", "value": f"`{price:.2f}`", "inline": True},
                ],
            }
        ],
    }
    r = requests.post(WEBHOOK_URL, json=payload, timeout=15)
    r.raise_for_status()
    print(f"[SENT] {side_msg} | price={price:.2f} fibo0={fibo0:.2f} fibo1={fibo1:.2f}", flush=True)


def main():
    print("🚀 TOPTEN 1234 Watcher เริ่มทำงาน...", flush=True)
    last_key = None
    last_sent_at = 0.0

    while True:
        try:
            fibo_pair = fetch_latest_fibo_from_discord()
            price = fetch_xauusd_price()

            if fibo_pair and price:
                fibo0, fibo1 = fibo_pair
                now = time.time()

                if fibo0 > fibo1 and price > fibo0:
                    msg = "จังหวะ Sell1234 ในดิสคอร์สห้อง signal"
                    key = ("SELL", fibo0, fibo1)
                    if key != last_key or (now - last_sent_at) >= COOLDOWN_SECONDS:
                        send_alert(msg, fibo0, fibo1, price, is_sell=True)
                        last_key, last_sent_at = key, now

                elif fibo0 < fibo1 and price < fibo0:
                    msg = "จังหวะ Buy1234 ในดิสคอร์สห้อง signal"
                    key = ("BUY", fibo0, fibo1)
                    if key != last_key or (now - last_sent_at) >= COOLDOWN_SECONDS:
                        send_alert(msg, fibo0, fibo1, price, is_sell=False)
                        last_key, last_sent_at = key, now
        except Exception as e:
            print(f"[ERROR] {e}", flush=True)

        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
