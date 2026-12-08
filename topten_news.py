import os
import sys
import time
import json
import requests
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from google import genai
from google.genai import types

sys.stdout.reconfigure(line_buffering=True)

# ==========================================
# 1. การตั้งค่าระบบ (ENV VARIABLES)
# ==========================================
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
TEST_ON_START = os.getenv("TEST_ON_START", "false").lower() == "true"

FF_URLS = [
    "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
    "https://cdn-nfs.faireconomy.media/ff_calendar_thisweek.json",
]

TZ_BANGKOK = ZoneInfo("Asia/Bangkok")

CACHED_NEWS = []
LAST_SUCCESS_FETCH = None
LAST_ATTEMPT_FETCH = None


# ==========================================
# 2. ดึงข่าว USD HIGH IMPACT (Smart Cache & Backoff)
# ==========================================
def fetch_raw_calendar():
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
    }

    for url in FF_URLS:
        try:
            res = requests.get(url, headers=headers, timeout=15)
            if res.status_code == 429:
                print(f"[WARN] โดนจำกัดสิทธิ์ (429 Too Many Requests) ที่ {url}")
                continue
            res.raise_for_status()
            data = res.json()
            if isinstance(data, list) and len(data) > 0:
                return data
        except Exception as e:
            print(f"[ERROR] ดึงข้อมูลจาก {url} ไม่สำเร็จ: {e}")

    return None


def get_high_impact_usd_news(force=False):
    global CACHED_NEWS, LAST_SUCCESS_FETCH, LAST_ATTEMPT_FETCH
    now = datetime.now(TZ_BANGKOK)

    if not force and LAST_SUCCESS_FETCH is not None:
        if (now - LAST_SUCCESS_FETCH).total_seconds() < 3600:
            return CACHED_NEWS

    if not force and LAST_ATTEMPT_FETCH is not None:
        if (now - LAST_ATTEMPT_FETCH).total_seconds() < 900:
            return CACHED_NEWS

    LAST_ATTEMPT_FETCH = now
    print(f"[{now.strftime('%H:%M:%S')}] กำลังดึงปฏิทินข่าว ForexFactory...")
    events = fetch_raw_calendar()

    if events is None:
        print(f"[{now.strftime('%H:%M:%S')}] ยังดึงฟีดสดไม่ได้ — จะลองใหม่อีกครั้งใน 15 นาที (ใช้ข้อมูลแคชเดิม {len(CACHED_NEWS)} รายการ)")
        return CACHED_NEWS

    filtered = []
    for item in events:
        if item.get("country") == "USD" and item.get("impact") == "High":
            try:
                dt_bkk = datetime.fromisoformat(item["date"]).astimezone(TZ_BANGKOK)
                filtered.append({
                    "title": item.get("title", "Unknown Event"),
                    "time_bkk": dt_bkk,
                    "forecast": item.get("forecast") or "-",
                    "previous": item.get("previous") or "-",
                })
            except Exception as e:
                print(f"[WARN] แปลงเวลาข่าวผิดพลาด: {e}")

    CACHED_NEWS = filtered
    LAST_SUCCESS_FETCH = now
    print(f"[{now.strftime('%H:%M:%S')}] อัปเดตสำเร็จ! พบข่าว USD High Impact ทั้งสัปดาห์ {len(CACHED_NEWS)} รายการ")
    return CACHED_NEWS


# ==========================================
# 3. วิเคราะห์ทิศทางทองคำด้วย GEMINI
# ==========================================
def analyze_gold_direction(news_list):
    if not GEMINI_API_KEY:
        return {
            "verdict": "ลง (Bearish)",
            "reasons": "• ยังไม่ได้ตั้งค่า GEMINI_API_KEY\n• อิงมุมมองพื้นฐานตามค่าเริ่มต้น",
            "history": "• กรุณาเพิ่ม GEMINI_API_KEY ใน Railway Variables",
        }

    client = genai.Client(api_key=GEMINI_API_KEY)
    news_summary = "\n".join([
        f"- {n['time_bkk'].strftime('%d/%m %H:%M น.')} | {n['title']} | Forecast: {n['forecast']} | Prev: {n['previous']}"
        for n in news_list
    ])

    prompt = f"""
คุณคือนักวิเคราะห์ข่าวเศรษฐกิจของระบบ TOPTEN NEWS สำหรับสินทรัพย์ XAUUSD (ทองคำ)
รายการข่าวแรง USD (High Impact):
{news_summary}

กติกาการวิเคราะห์:
1. ฟันธงทิศทาง XAUUSD: เลือกเพียง 1 คำตอบ ห้ามแทงกั๊ก ("ลง (Bearish)" หรือ "ขึ้น (Bullish)")
2. เหตุผลที่ฟันธง: สรุป 2 ข้อ กระชับ เชื่อมโยงเงินเฟ้อ ดอกเบี้ยเฟด บอนด์ยีลด์ หรือพฤติกรรมราคา
3. ย้อนดู 2 ครั้งล่าสุด: สรุปตัวเลขย้อนหลัง 2 ครั้งของข่าวหลักและปฏิกิริยาของ XAUUSD แบบสั้นๆ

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
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        return json.loads(resp.text)
    except Exception as e:
        print(f"[ERROR] เรียก Gemini ไม่สำเร็จ: {e}")
        return {
            "verdict": "ลง (Bearish)",
            "reasons": "• เกิดข้อผิดพลาดในการเรียก Gemini ชั่วคราว\n• อิงแรงกดดันด้านดอกเบี้ยและยีลด์สหรัฐฯ",
            "history": "• ไม่สามารถดึงสถิติย้อนหลังอัตโนมัติได้ในรอบนี้",
        }


# ==========================================
# 4. ส่งข้อความเข้า DISCORD WEBHOOK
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
        print(f"[ERROR] ยิงเข้า Discord ไม่สำเร็จ: {e}")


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
                "title": "📌 สรุปข่าวแรง USD (High Impact) & มุมมอง XAUUSD",
                "description": f"**ฟันธงทิศทางทองคำ: {verdict}**",
                "color": color,
                "fields": [
                    {
                        "name": "รายการข่าวสำคัญ (เวลาไทย)",
                        "value": lines[:1020],
                        "inline": False,
                    },
                    {
                        "name": "เหตุผลที่ฟันธง",
                        "value": str(analysis.get("reasons", "-"))[:1020],
                        "inline": False,
                    },
                    {
                        "name": "ย้อนดู 2 ครั้งล่าสุด และผลลัพธ์กับ XAUUSD",
                        "value": str(analysis.get("history", "-"))[:1020],
                        "inline": False,
                    },
                ],
                "footer": {
                    "text": "TOPTEN NEWS • เวลาไทย (UTC+7)",
                },
            }
        ],
    }
    post_discord(payload)


def send_pre_news_alert(news_item):
    payload = {
        "username": "TOPTEN NEWS",
        "content": f"⏰ อีก 5 นาทีจะมีข่าว **{news_item['title']}** (`High Impact` — USD)",
    }
    post_discord(payload)


# ==========================================
# 5. ลูปหลัก (07:00 น. + แจ้งเตือนก่อนข่าว 5 นาที)
# ==========================================
def main():
    print("🚀 ระบบ TOPTEN NEWS เริ่มทำงานแบบสแตนด์อโลน...")
    last_morning_date = None
    notified_events = set()

    news_now = get_high_impact_usd_news(force=True)

    if TEST_ON_START:
        sample_news = news_now[:5] if news_now else [{
            "title": "CPI m/m (Sample Test)",
            "time_bkk": datetime.now(TZ_BANGKOK) + timedelta(hours=6),
            "forecast": "0.3%",
            "previous": "0.3%",
        }]
        analysis = analyze_gold_direction(sample_news)
        send_morning_card(sample_news, analysis)

    while True:
        now = datetime.now(TZ_BANGKOK)
        today_str = now.strftime("%Y-%m-%d")

        # 1. รอบเช้า 07:00 - 07:05 น.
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

        # 2. แจ้งเตือนล่วงหน้า 5 นาทีก่อนข่าวออก
        all_news = get_high_impact_usd_news()
        for n in all_news:
            diff_seconds = (n["time_bkk"] - now).total_seconds()
            event_key = f"{n['title']}_{n['time_bkk'].isoformat()}"
            if 240 <= diff_seconds <= 300 and event_key not in notified_events:
                send_pre_news_alert(n)
                notified_events.add(event_key)
                print(f"[{now.strftime('%H:%M:%S')}] แจ้งเตือนล่วงหน้า 5 นาที: {n['title']}")

        time.sleep(30)


if __name__ == "__main__":
    main()
