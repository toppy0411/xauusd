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


def normalize_circle_tag(text):
    t = str(text or "")
    if "ขึ้น" in t or "Bullish" in t or "🟢" in t or "⬆" in t:
        return "ขึ้น 🟢"
    return "ลง 🔴"


def normalize_overall_verdict(text):
    t = str(text or "").strip()
    if "ขึ้น" in t or "Bullish" in t:
        return "ขึ้น (Bullish)"
    return "ลง (Bearish)"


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
                print(f"[WARN] ติด Rate Limit (429) ที่ {url}")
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
        print(f"[{now.strftime('%H:%M:%S')}] ยังดึงฟีดสดไม่ได้ — รอ 15 นาที (ใช้แคชเดิม {len(CACHED_NEWS)} รายการ)")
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
    print(f"[{now.strftime('%H:%M:%S')}] อัปเดตสำเร็จ! พบข่าว USD High Impact {len(CACHED_NEWS)} รายการ")
    return CACHED_NEWS


# ==========================================
# 3. วิเคราะห์ทิศทางทองคำด้วย GEMINI
# ==========================================
def analyze_gold_direction(news_list):
    fallback_items = [
        {"id": i, "tag": "ลง 🔴"} for i in range(len(news_list))
    ]
    if not GEMINI_API_KEY:
        return {
            "verdict": "ลง (Bearish)",
            "reasons": "• ยังไม่ได้ตั้งค่า GEMINI_API_KEY\n• อิงมุมมองพื้นฐานตามค่าเริ่มต้น",
            "history": "• กรุณาเพิ่ม GEMINI_API_KEY ใน Railway Variables ลง 🔴",
            "items": fallback_items,
        }

    client = genai.Client(api_key=GEMINI_API_KEY)
    news_summary = "\n".join([
        f"- ID_{i}: {n['time_bkk'].strftime('%d/%m %H:%M น.')} | {n['title']} | Forecast: {n['forecast']} | Prev: {n['previous']}"
        for i, n in enumerate(news_list)
    ])

    prompt = f"""
คุณคือนักวิเคราะห์ข่าวเศรษฐกิจของระบบ TOPTEN NEWS สำหรับสินทรัพย์ XAUUSD (ทองคำ)
รายการข่าวแรง USD (High Impact):
{news_summary}

กติกาการวิเคราะห์:
1. ฟันธงทิศทาง XAUUSD ภาพรวม: เลือกเพียง 1 คำตอบ ห้ามแทงกั๊ก ("ลง (Bearish)" หรือ "ขึ้น (Bullish)")
2. ฟันธงแต่ละข่าวตาม ID: ใส่ค่า "tag" เป็น "ขึ้น 🟢" หรือ "ลง 🔴" เท่านั้น (ห้ามใส่ลูกศร)
3. เหตุผลที่ฟันธง: สรุป 2 ข้อ กระชับ เชื่อมโยงเงินเฟ้อ ดอกเบี้ยเฟด บอนด์ยีลด์ หรือพฤติกรรมราคา
4. ย้อนดู 2 ครั้งล่าสุด และผลลัพธ์กับ XAUUSD: ต้องระบุ "วันที่" ของแต่ละครั้งย้อนหลังให้ชัดเจน พร้อมสรุปตัวเลขและปฏิกิริยาของ XAUUSD แบบสั้นๆ และปิดท้ายแต่ละบรรทัดด้วยวงกลมสี "ขึ้น 🟢" หรือ "ลง 🔴" เท่านั้น (ห้ามใช้ลูกศร)

ตอบกลับเฉพาะ JSON โครงสร้างนี้เท่านั้น:
{{
  "verdict": "ลง (Bearish)",
  "items": [
    {{"id": 0, "tag": "ลง 🔴"}}
  ],
  "reasons": "• เหตุผล 1\\n• เหตุผล 2",
  "history": "• **13 พ.ย. 2569:** ... → ... ขึ้น 🟢\\n• **15 ต.ค. 2569:** ... → ... ลง 🔴"
}}
"""
    try:
        resp = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        data = json.loads(resp.text)
        verdict = normalize_overall_verdict(data.get("verdict"))
        tag_map = {}
        for it in data.get("items", []):
            idx = it.get("id")
            if idx is not None:
                tag_map[idx] = normalize_circle_tag(it.get("tag"))

        parsed_items = [
            {"id": i, "tag": tag_map.get(i, normalize_circle_tag(verdict))}
            for i in range(len(news_list))
        ]
        return {
            "verdict": verdict,
            "items": parsed_items,
            "reasons": str(data.get("reasons", "-")),
            "history": str(data.get("history", "-")),
        }
    except Exception as e:
        print(f"[ERROR] เรียก Gemini ไม่สำเร็จ: {e}")
        return {
            "verdict": "ลง (Bearish)",
            "items": fallback_items,
            "reasons": "• เกิดข้อผิดพลาดในการเรียก Gemini ชั่วคราว\n• อิงแรงกดดันด้านดอกเบี้ยและยีลด์สหรัฐฯ",
            "history": "• ไม่สามารถดึงสถิติย้อนหลังอัตโนมัติได้ในรอบนี้ ลง 🔴",
        }


def analyze_single_news_tag(news_item):
    if not GEMINI_API_KEY:
        return "ลง 🔴"

    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = f"""
คุณคือระบบ TOPTEN NEWS สำหรับสินทรัพย์ XAUUSD (ทองคำ)
ข่าวกำลังจะออกในอีก 5 นาที: {news_item['title']} (Forecast: {news_item['forecast']} | Prev: {news_item['previous']})
ฟันธงทิศทางทองคำสำหรับข่าวนี้เพียงอย่างเดียวโดยห้ามมีลูกศร:
ตอบกลับเฉพาะ JSON โครงสร้างนี้เท่านั้น:
{{
  "tag": "ลง 🔴"
}}
"""
    try:
        resp = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        data = json.loads(resp.text)
        return normalize_circle_tag(data.get("tag"))
    except Exception as e:
        print(f"[ERROR] ฟันธงข่าวล่วงหน้า 5 นาทีไม่สำเร็จ: {e}")
        return "ลง 🔴"


def analyze_weekly_items_with_circles(news_list):
    """ฟันธงทิศทางทองคำภาพรวมสัปดาห์ และฟันธงแยกทีละข่าวพร้อมวงกลมสี 🟢 / 🔴 (ไม่มีลูกศร)"""
    default_res = {
        "overall_verdict": "ลง (Bearish)",
        "items": [
            {"title": n["title"], "time_bkk": n["time_bkk"], "direction": "ลง 🔴"} for n in news_list
        ]
    }
    if not GEMINI_API_KEY:
        return default_res

    client = genai.Client(api_key=GEMINI_API_KEY)
    news_lines = "\n".join([
        f"- ID_{i}: {n['title']} (เวลาไทย {n['time_bkk'].strftime('%a %d/%m %H:%M น.')})"
        for i, n in enumerate(news_list)
    ])

    prompt = f"""
คุณคือนักวิเคราะห์ระบบ TOPTEN NEWS สำหรับสินทรัพย์ XAUUSD (ทองคำ)
รายการข่าวแรง USD (High Impact) สำหรับสัปดาห์หน้า:
{news_lines}

กติกา:
1. ฟันธงทิศทางทองคำภาพรวมทั้งสัปดาห์: เลือกเพียง "ขึ้น (Bullish)" หรือ "ลง (Bearish)"
2. ฟันธงทิศทางทองคำของแต่ละข่าวตาม ID โดยห้ามบอกเหตุผลและห้ามใช้ลูกศร:
   - ถ้าฟันธงขึ้น ให้ใส่ค่า "direction": "ขึ้น 🟢"
   - ถ้าฟันธงลง ให้ใส่ค่า "direction": "ลง 🔴"

ตอบกลับเฉพาะ JSON โครงสร้างนี้เท่านั้น:
{{
  "overall_verdict": "ลง (Bearish)",
  "items": [
    {{"id": 0, "direction": "ลง 🔴"}}
  ]
}}
"""
    try:
        resp = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        data = json.loads(resp.text)
        overall_clean = normalize_overall_verdict(data.get("overall_verdict"))

        dir_map = {}
        for it in data.get("items", []):
            idx = it.get("id")
            if idx is not None:
                dir_map[idx] = normalize_circle_tag(it.get("direction"))

        parsed_items = [
            {
                "title": n["title"],
                "time_bkk": n["time_bkk"],
                "direction": dir_map.get(i, "ลง 🔴")
            }
            for i, n in enumerate(news_list)
        ]

        return {
            "overall_verdict": overall_clean,
            "items": parsed_items
        }
    except Exception as e:
        print(f"[ERROR] Gemini ฟันธงรายสัปดาห์ไม่สำเร็จ: {e}")
        return default_res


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
    verdict = normalize_overall_verdict(analysis.get("verdict"))
    arrow_overall = "⬆️" if "ขึ้น" in verdict or "Bullish" in verdict else "⬇️"
    item_tags = {it["id"]: it["tag"] for it in analysis.get("items", [])}

    lines = "\n".join([
        f"• **{n['time_bkk'].strftime('%H:%M น.')}** — {n['title']} (Forecast: `{n['forecast']}` | Prev: `{n['previous']}`) {item_tags.get(i, 'ลง 🔴')}"
        for i, n in enumerate(news_list)
    ])
    color = 15158332 if "ลง" in verdict else 3066993

    payload = {
        "username": "TOPTEN NEWS",
        "embeds": [
            {
                "title": "📌 สรุปข่าวแรง USD วันนี้–เช้าพรุ่งนี้ (High Impact)",
                "description": f"**ฟันธงทิศทางทองคำ: {verdict} {arrow_overall}**",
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


def send_sunday_weekly_card(weekly_data):
    thai_days = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]
    items = weekly_data.get("items", [])
    overall = normalize_overall_verdict(weekly_data.get("overall_verdict"))
    arrow_overall = "⬆️" if "ขึ้น" in overall or "Bullish" in overall else "⬇️"

    lines = "\n".join([
        f"• **{thai_days[it['time_bkk'].weekday()]} {it['time_bkk'].strftime('%d/%m %H:%M น.')}** — {it['title']} {it['direction']}"
        for it in items
    ]) if items else "• ไม่พบรายการข่าว High Impact USD ในปฏิทินสัปดาห์หน้า"

    color = 15158332 if "ลง" in overall else 3066993

    payload = {
        "username": "TOPTEN NEWS",
        "embeds": [
            {
                "title": "🗓️ สรุปข่าวแรง USD สัปดาห์หน้า (High Impact)",
                "description": f"**ฟันธงทิศทางทองคำภาพรวม: {overall} {arrow_overall}**",
                "color": color,
                "fields": [
                    {
                        "name": "รายการข่าวสำคัญสัปดาห์หน้า (เวลาไทย)",
                        "value": lines[:1020],
                        "inline": False,
                    }
                ],
                "footer": {
                    "text": "TOPTEN NEWS • สรุปประจำสัปดาห์ (วันอาทิตย์ 20:00 น.)",
                },
            }
        ],
    }
    post_discord(payload)


def send_pre_news_alert(news_item, tag_str):
    payload = {
        "username": "TOPTEN NEWS",
        "content": f"⏰ อีก 5 นาทีจะมีข่าว **{news_item['title']}** (`High Impact` — USD) {tag_str}",
    }
    post_discord(payload)


# ==========================================
# 5. ลูปหลัก
# ==========================================
def main():
    print("🚀 ระบบ TOPTEN NEWS เริ่มทำงานแบบสแตนด์อโลน...")
    last_morning_date = None
    last_sunday_weekly_date = None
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
                tag_str = analyze_single_news_tag(n)
                send_pre_news_alert(n, tag_str)
                notified_events.add(event_key)
                print(f"[{now.strftime('%H:%M:%S')}] แจ้งเตือนล่วงหน้า 5 นาที: {n['title']} ({tag_str})")

        # 3. สรุปสัปดาห์หน้า ทุกวันอาทิตย์ เวลา 20:00 - 20:05 น.
        if now.weekday() == 6 and now.hour == 20 and now.minute < 5 and last_sunday_weekly_date != today_str:
            all_news = get_high_impact_usd_news(force=True)
            next_week_end = now + timedelta(days=7)
            weekly_news = [n for n in all_news if now <= n["time_bkk"] <= next_week_end]
            target_list = weekly_news if weekly_news else all_news
            weekly_data = analyze_weekly_items_with_circles(target_list)
            send_sunday_weekly_card(weekly_data)
            last_sunday_weekly_date = today_str

        time.sleep(30)


if __name__ == "__main__":
    main()
