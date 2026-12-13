import os
import sys
import time
import json
import requests
import pandas as pd
import yfinance as yf
from datetime import datetime
from zoneinfo import ZoneInfo

sys.stdout.reconfigure(line_buffering=True)

# ==========================================
# 1. การตั้งค่า (ดึงจาก Railway Variables)
# ==========================================
DISCORD_TREND_WEBHOOK_URL = (
    os.getenv("DISCORD_TREND_WEBHOOK_URL")
    or os.getenv("DISCORD_WEBHOOK_URL", "")
)
TREND_TF = os.getenv("TREND_TF", "1d")  # ตั้งเป็น "1d" หรือ "1h" ตามที่ต้องการ
INVERT_SIGNAL = os.getenv("INVERT_SIGNAL", "false").lower() == "true"
TEST_ON_START = os.getenv("TEST_ON_START", "false").lower() == "true"

TZ_BANGKOK = ZoneInfo("Asia/Bangkok")


# ==========================================
# 2. ดึงราคา XAUUSD และคำนวณลอจิก Dow Theory ของ TOPTEN Trendtable
# ==========================================
def calculate_topten_trendtable(tf="1d"):
    # ใช้ XAUUSD=X เป็นหลัก และสำรองด้วย GC=F (Gold Futures)
    tickers = ["XAUUSD=X", "GC=F"]
    df = None
    used_symbol = "XAUUSD"

    period = "1y" if tf == "1d" else "60d"
    interval = "1d" if tf == "1d" else "1h"

    for sym in tickers:
        try:
            data = yf.download(sym, period=period, interval=interval, progress=False)
            if data is not None and not data.empty and len(data) > 30:
                if isinstance(data.columns, pd.MultiIndex):
                    data.columns = data.columns.get_level_values(0)
                df = data.dropna().copy()
                used_symbol = "XAUUSD" if sym == "XAUUSD=X" else "XAUUSD (COMEX)"
                break
        except Exception as e:
            print(f"[WARN] ดึงข้อมูล {sym} ไม่สำเร็จ: {e}", flush=True)

    if df is None or df.empty:
        print("[ERROR] ไม่สามารถดึงข้อมูลราคา XAUUSD ได้", flush=True)
        return None

    # คำนวณ Fast Stochastic %K (14, 1) เหมือน Pine Script
    low_14 = df["Low"].rolling(window=14).min()
    high_14 = df["High"].rolling(window=14).max()
    df["k"] = 100 * ((df["Close"] - low_14) / (high_14 - low_14))

    # ลอจิก Dow Theory & Swing High/Low ของ TOPTEN V.3
    tbl_last_high = None
    tbl_last_low = None
    cur_high = None
    cur_low = None
    in_ob = False
    in_os = False
    trend_state = 0  # 1 = Buy, -1 = Sell

    for i in range(14, len(df)):
        row = df.iloc[i]
        h = float(row["High"])
        l = float(row["Low"])
        k = float(row["k"])

        # รอบ Overbought (> 80) เก็บจุด High สูงสุดของรอบ
        if k > 80:
            if not in_ob:
                in_ob = True
                cur_high = h
            else:
                if cur_high is None or h > cur_high:
                    cur_high = h
        else:
            if in_ob:
                tbl_last_high = cur_high
                in_ob = False

        # รอบ Oversold (< 20) เก็บจุด Low ต่ำสุดของรอบ
        if k < 20:
            if not in_os:
                in_os = True
                cur_low = l
            else:
                if cur_low is None or l < cur_low:
                    cur_low = l
        else:
            if in_os:
                tbl_last_low = cur_low
                in_os = False

        # เช็กการเบรกโครงสร้าง Dow Theory
        if tbl_last_high is not None and h > tbl_last_high:
            trend_state = 1
        if tbl_last_low is not None and l < tbl_last_low:
            trend_state = -1

    if trend_state == 0:
        trend_state = 1 if float(df["Close"].iloc[-1]) >= float(df["Close"].iloc[-5]) else -1

    if INVERT_SIGNAL:
        trend_state = -trend_state

    last_close = float(df["Close"].iloc[-1])
    status_text = "Buy" if trend_state == 1 else "Sell"

    return {
        "symbol": used_symbol,
        "tf": tf.upper(),
        "status": status_text,
        "trend_state": trend_state,
        "close": f"{last_close:,.2f}",
        "last_high": f"{tbl_last_high:,.2f}" if tbl_last_high else "-",
        "last_low": f"{tbl_last_low:,.2f}" if tbl_last_low else "-",
    }


# ==========================================
# 3. ส่งการ์ดอัปเดตสถานะเข้า Discord (ในชื่อ TOPTEN V.3)
# ==========================================
def send_trendtable_to_discord(result):
    if not DISCORD_TREND_WEBHOOK_URL:
        print("[WARN] ยังไม่ได้ตั้งค่า DISCORD_TREND_WEBHOOK_URL", flush=True)
        return

    is_buy = result["trend_state"] == 1
    emoji = "🟢" if is_buy else "🔴"
    color = 3066993 if is_buy else 15158332

    payload = {
        "username": "TOPTEN V.3",
        "embeds": [
            {
                "title": f"{emoji} อัปเดต TOPTEN Trendtable ประจำสัปดาห์ ({result['tf']})",
                "description": f"สถานะปัจจุบันของ Trend Table: **{result['status']}**",
                "color": color,
                "fields": [
                    {"name": "Asset", "value": f"`{result['symbol']}`", "inline": True},
                    {"name": "Trend TF", "value": f"`{result['tf']}`", "inline": True},
                    {"name": "ราคาล่าสุด", "value": f"`${result['close']}`", "inline": True},
                    {"name": "Swing High ล่าสุด", "value": f"`${result['last_high']}`", "inline": True},
                    {"name": "Swing Low ล่าสุด", "value": f"`${result['last_low']}`", "inline": True},
                ],
                "footer": {
                    "text": f"TOPTEN Trendtable • อัปเดตเวลา {datetime.now(TZ_BANGKOK).strftime('%H:%M น.')}",
                },
            }
        ],
    }

    try:
        r = requests.post(DISCORD_TREND_WEBHOOK_URL, json=payload, timeout=20)
        r.raise_for_status()
        print(f"[DISCORD] ส่งอัปเดต TOPTEN Trendtable ({result['status']}) สำเร็จ!", flush=True)
    except Exception as e:
        print(f"[ERROR] ส่งเข้า Discord ไม่สำเร็จ: {e}", flush=True)


def run_trendtable_job():
    print(f"[{datetime.now(TZ_BANGKOK).strftime('%H:%M:%S')}] กำลังคำนวณสถานะ TOPTEN Trendtable ({TREND_TF})...", flush=True)
    res = calculate_topten_trendtable(TREND_TF)
    if res:
        send_trendtable_to_discord(res)


# ==========================================
# 4. ลูปตั้งเวลา (ทุกวันอาทิตย์ เวลา 20:00 น.)
# ==========================================
def main():
    print("🚀 ระบบ TOPTEN Trendtable (Sunday 20:00) เริ่มทำงาน...", flush=True)
    last_sent_date = None

    if TEST_ON_START:
        run_trendtable_job()

    while True:
        now = datetime.now(TZ_BANGKOK)
        today_str = now.strftime("%Y-%m-%d")

        # วันอาทิตย์ เวลา 20:00 น. (เช็กช่วง 20:00 - 20:04 น. และส่งสัปดาห์ละ 1 ครั้ง)
        is_sunday_8pm = (now.weekday() == 6 and now.hour == 20 and now.minute < 5)

        if is_sunday_8pm and last_sent_date != today_str:
            run_trendtable_job()
            last_sent_date = today_str

        time.sleep(30)


if __name__ == "__main__":
    main()
