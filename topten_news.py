import os
import sys
import time
import json
import requests
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from google import genai
from google.genai import types

# พิมพ์ log แบบเรียลไทม์บน Railway
sys.stdout.reconfigure(line_buffering=True)

# ==========================================
# 1. การตั้งค่าระบบ (ENV VARIABLES)
# ==========================================
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
FOREX_FACTORY_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
TZ_BANGKOK = ZoneInfo("Asia/Bangkok")

# ตัวแปรแคชสำหรับเก็บข่าว เพื่อป้องกัน Error 429
CACHED_NEWS = []
LAST_FETCH_TIME = None


# ==========================================
# 2. ฟังก์ชันดึงข่าว (พร้อมระบบ Cache 30 นาที)
# ==========================================
def fetch_news_from_api():
    """ดึงข้อมูลดิบจาก ForexFactory โดยจำลอง Header บราวเซอร์เต็มรูปแบบ"""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.forexfactory.com/"
    }
    try:
        res = requests.get(FOREX_FACTORY_URL, headers=headers, timeout=15)
        res.raise_for_status()
        events = res.json()
    except Exception as e:
        print(f"[ERROR] ดึงข้อมูล ForexFactory ไม่สำเร็จ: {e}")
        return None

    filtered = []
    for item in events:
        if item.get("country") == "USD" and item.get("impact") == "High":
            try:
                dt_bkk = datetime.fromisoformat(item["date"]).astimezone(TZ_BANGKOK)
                filtered.append({
                    "title": item.get("title", "Unknown Event"),
                    "time_bkk": dt_bkk,
                    "forecast": item.get("forecast") or "-",
                    "previous": item.get("previous") or "-"
                })
            except Exception as e:
                print(f"[WARN] แปลงเวลาข่าวผิดพลาด: {e}")
    return filtered


def get_high_impact_usd_news():
    """อ่านข่าวจากหน่วยความจำ หากเก่าเกิน 30 นาที จึงจะยิงขอข้อมูลใหม่"""
    global CACHED_NEWS, LAST_FETCH_TIME
    now = datetime.now(TZ_BANGKOK)
    
    if LAST_FETCH_TIME is None or (now - LAST_FETCH_TIME).total_seconds() > 1800:
        print(f"[{now.strftime('%H:%M:%S')}] กำลังอัปเดตปฏิทินข่าวใหม่จาก ForexFactory...")
        fresh_data = fetch_news_from_api()
        if fresh_data is not None:
            CACHED_NEWS = fresh_data
            LAST_FETCH_TIME = now
            print(f"[{now.strftime('%H:%M:%S')}] อัปเดตข้อมูลสำเร็จ พบข่าว USD High Impact {len(CACHED_NEWS)} รายการ")
    
    return CACHED_NEWS


# ==========================================
# 3. วิเคราะห์ทิศทางทองคำด้วย GEMINI
# ==========================================
def analyze_gold_direction(news_list):
    if not GEMINI_API_KEY:
        return {
            "verdict": "ลง (Bearish)",
            "reasons": "• ยังไม่ได้ระบุ GEMINI_API_KEY ใน Environment Variables\n• ฟันธงทิศทางตามค่าเริ่มต้น",
            "history": "• กรุณาเพิ่ม GEMINI_API_KEY เพื่อเปิดระบบวิเคราะห์อัตโนมัติ"
        }

    client = genai.Client(api_key=GEMINI_API_KEY)
    news_summary = "\n".join([
        f"- {n['time_bkk'].strftime('%d/%m %H:%M น.')} | {n['title']} | Forecast: {n['forecast']} | Prev: {n['previous']}"
        for n in news_list
    ])

    prompt = f"""
คุณคือนักวิเคราะห์ข่าวเศรษฐกิจของระบบ TOPTEN NEWS สำหรับสินทรัพย์ XAUUSD (ทองคำ)
รายการข่าวแรง USD (High Impact) สำหรับวันนี้ถึงเช้าวันพรุ่งนี้ (เวลาไทย UTC+7):
{news_summary}

กติกาการวิเคราะห์:
1. ฟันธงทิศทาง XAUUSD: เลือกเพียง 1 คำตอบ ห้ามแทงกั๊ก ("ลง (Bearish)" หรือ "ขึ้น (Bullish)")
2. เหตุผลที่ฟันธง: สรุป 2 ข้อ กระชับ ชี้ความเชื่อมโยงต่อเงินเฟ้อ ดอกเบี้ย บอนด์ยีลด์ หรือพฤติกรรมราคา
3. ย้อนดู 2 ครั้งล่าสุด: สรุปตัวเลขย้อนหลัง 2 ครั้งของข่าวหลักและปฏิกิริยาของทองคำแบบสั้นๆ

ตอบกลับเฉพาะ JSON โครงสร้างนี้เท่านั้น:
{{
  "verdict": "ลง (Bearish)",
  "reasons": "• เหตุผล 1\\n• เหตุผล 2",
  "history": "• **รอบก่อนหน้า 1:** ... → **...**\\n• **รอบก่อนหน้า 2:** ... → **...**"
}}
"""
    try:
        resp = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json")
        )
        return json.loads(resp.text)
    except Exception as e:
        print(f"[ERROR] Gemini API ขัดข้อง: {e}")
        return {
            "verdict": "ลง (Bearish)",
            "reasons": "• ระบบดึงบทวิเคราะห์จาก AI ชั่วคราวไม่สำเร็จ\n• อิงแรงกดดันของดอลลาร์และยีลด์สหรัฐฯ",
            "history": "• ไม่สามารถดึงสถิติย้อนหลังได้ในรอบนี้"
        }


# ==========================================
# 4. ฟังก์ชันส่งเข้า DISCORD WEBHOOK
# ==========================================
def post_discord(payload):
    if not DISCORD_WEBHOOK_URL:
        print("[WARN] ยังไม่ได้ตั้งค่า DISCORD_WEBHOOK_URL")
        return
    try:
        r = requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=15)
        r.raise_for_status()
        print(f"[DISCORD] ส่งข้อความสำเร็จ (HTTP {r.status_code})")
    except Exception as e:
        print(f"[ERROR] ยิงเข้า Discord ล้มเหลว: {e}")


def send_morning_card(news_list, analysis):
    lines = "\n".join([
        f"• **{n['time_bkk'].strftime('%H:%M น.')}** — {n['title']} (Forecast: `{n['forecast']}` | Prev: `{n['previous']}`)"
        for n in news_list
    ])
    verdict = analysis.get("verdict", "ลง (Bearish)")
    color = 15158332 if "ลง" in verdict else 3066993

    payload = {
        "username": "TOPTEN NEWS",
        "embeds": [
            {
                "title": "📌 สรุปข่าวแรง USD วันนี้–เช้าพรุ่งนี้ (High Impact)",
                "description": f"**ฟันธงทิศทางทองคำ: {verdict}**",
                "color": color,
                "fields": [
                    {
                        "name": "รายการข่าวสำคัญ (เวลาไทย)",
                        "value": lines[:1020],
                        "inline": False
                    },
                    {
                        "name": "เหตุผลที่ฟันธง",
                        "value": str(analysis.get("reasons", "-"))[:1020],
                        "inline": False
                    },
                    {
                        "name": "ย้อนดู 2 ครั้งล่าสุด และผลลัพธ์กับ XAUUSD",
                        "value": str(analysis.get("history", "-"))[:1020],
                        "inline": False
                    }
                ],
                "footer": {
                    "text": "TOPTEN NEWS • เวลาไทย (UTC+7)"
                }
            }
        ]
    }
    post_discord(payload)


def send_pre_news_alert(news_item):
    payload = {
        "username": "TOPTEN NEWS",
        "content": f"⏰ อีก 5 นาทีจะมีข่าว **{news_item['title']}** (`High Impact` — USD)"
    }
    post_discord(payload)


# ==========================================
# 5. ลูปตั้งเวลาทำงาน (SCHEDULER LOOP)
# ==========================================
def main():
    print("🚀 ระบบ TOPTEN NEWS เริ่มต้นทำงานแบบสแตนด์อโลน...")
    last_morning_date = None
    notified_events = set()

    # ดึงข้อมูลรอบแรกทันทีตอนเปิดระบบ
    get_high_impact_usd_news()

    while True:
        now = datetime.now(TZ_BANGKOK)
        today_str = now.strftime("%Y-%m-%d")

        # 1. แจ้งเตือนรอบเช้า (07:00 - 07:05 น.)
        if now.hour == 7 and now.minute < 5 and last_morning_date != today_str:
            all_news = get_high_impact_usd_news()
            next_morning = (now + timedelta(days=1)).replace(hour=7, minute=0, second=0, microsecond=0)
            window_news = [n for n in all_news if now <= n["time_bkk"] <= next_morning]

            if window_news:
                analysis = analyze_gold_direction(window_news)
                send_morning_card(window_news, analysis)
            else:
                print(f"[{now.strftime('%H:%M:%S')}] ไม่มีข่าว High Impact USD ในช่วง 24 ชม. ข้างหน้า")
            last_morning_date = today_str

        # 2. แจ้งเตือนล่วงหน้า 5 นาทีก่อนข่าวออก (เช็กจากข้อมูลใน Cache)
        all_news = get_high_impact_usd_news()
        for n in all_news:
            diff_seconds = (n["time_bkk"] - now).total_seconds()
            event_key = f"{n['title']}_{n['time_bkk'].isoformat()}"
            if 240 <= diff_seconds <= 300 and event_key not in notified_events:
                send_pre_news_alert(n)
                alerted_events.add(event_key)
                print(f"[{now.strftime('%H:%M:%S')}] แจ้งเตือนล่วงหน้า 5 นาที: {n['title']}")

        time.sleep(25)


if __name__ == "__main__":
    main()
