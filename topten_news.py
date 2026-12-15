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

GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash",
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
        print(f"[{now.strftime('%H:%M:%S')}] ยังดึงฟีดสดไม่ได้ — จะลองใหม่อีกครั้งใน 15 นาที (ใช้แคชเดิม {len(CACHED_NEWS)} รายการ)")
        return CACHED_NEWS

    filtered = []
    for item in events:
        if item.get("country") == "USD" and item.get("impact") == "High":
            try:
                dt_bkk = datetime.fromisoformat(item["date"]).astimezone(TZ_BANGKOK)
                filtered.append({
                    "title": item.get("title", "Unknown Event"),
                    "time_bkk": dt_bkk,
                    "actual": str(item.get("actual") or "").strip(),
                    "forecast": str(item.get("forecast") or "-").strip(),
                    "previous": str(item.get("previous") or "-").strip(),
                })
            except Exception as e:
                print(f"[WARN] แปลงเวลาข่าวผิดพลาด: {e}")

    CACHED_NEWS = filtered
    LAST_SUCCESS_FETCH = now
    print(f"[{now.strftime('%H:%M:%S')}] อัปเดตสำเร็จ! พบข่าว USD High Impact {len(CACHED_NEWS)} รายการ")
    return CACHED_NEWS


# ==========================================
# 3. ช่วยจัดรูปแบบทิศทาง / วงกลมสี / ลูกศร
# ==========================================
def normalize_direction(raw_val):
    s = str(raw_val or "").strip()
    if any(k in s for k in ["ขึ้น", "Bullish", "🟢"]):
        return "ขึ้น"
    return "ลง"


def dir_badge(direction):
    return "🟢" if normalize_direction(direction) == "ขึ้น" else "🔴"


def format_verdict_with_arrow(direction):
    d = normalize_direction(direction)
    if d == "ขึ้น":
        return "ขึ้น (Bullish) ⬆️"
    return "ลง (Bearish) ⬇️"


def format_verdict_no_arrow(direction):
    d = normalize_direction(direction)
    if d == "ขึ้น":
        return "ขึ้น (Bullish)"
    return "ลง (Bearish)"


def call_gemini_json(prompt, retries_per_model=2):
    if not GEMINI_API_KEY:
        return None

    client = genai.Client(api_key=GEMINI_API_KEY)
    last_err = None

    for model_name in GEMINI_MODELS:
        for attempt in range(1, retries_per_model + 1):
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.3,
                    ),
                )
                text = (resp.text or "").strip()
                if text.startswith("```"):
                    lines = text.splitlines()
                    lines = [ln for ln in lines if not ln.strip().startswith("```")]
                    text = "\n".join(lines).strip()
                return json.loads(text)
            except Exception as e:
                last_err = e
                print(f"[WARN] เรียก Gemini ({model_name}) รอบที่ {attempt}/{retries_per_model} ไม่สำเร็จ: {e}")
                if attempt < retries_per_model:
                    time.sleep(2 * attempt)

    print(f"[ERROR] เรียก Gemini ล้มเหลวทุกโมเดล: {last_err}")
    return None


# ==========================================
# 4. วิเคราะห์ทิศทางทองคำด้วย GEMINI
# ==========================================
def analyze_gold_direction(news_list):
    default_dir = "ลง"
    default_item_impacts = [{"title": n["title"], "direction": default_dir} for n in news_list]

    fallback_result = {
        "overall_direction": default_dir,
        "news_impacts": default_item_impacts,
        "reasons": [
            "ตลาดให้น้ำหนักกับทิศทางดอกเบี้ยและบอนด์ยีลด์สหรัฐฯ ที่ส่งผลโดยตรงต่อต้นทุนการถือครองทองคำ",
            "จับตาปฏิกิริยาของดอลลาร์สหรัฐฯ หลังประกาศตัวเลขสำคัญเทียบกับคาดการณ์",
        ],
        "history": [
            "งวดก่อนหน้า 1: ตัวเลขสำคัญสหรัฐฯ ส่งแรงเหวี่ยงให้ XAUUSD เคลื่อนไหวตามทิศทางยีลด์ 🔴",
            "งวดก่อนหน้า 2: ตลาดตอบรับตัวเลขเศรษฐกิจและถ้อยแถลงเฟดก่อนปรับสมดุลราคา 🔴",
        ],
    }

    if not GEMINI_API_KEY:
        return fallback_result

    news_summary = "\n".join([
        f"- {n['time_bkk'].strftime('%d/%m %H:%M น.')} | {n['title']} | Forecast: {n['forecast']} | Prev: {n['previous']}"
        for n in news_list
    ])

    prompt = f"""
คุณคือนักวิเคราะห์ข่าวเศรษฐกิจของระบบ TOPTEN NEWS สำหรับสินทรัพย์ XAUUSD (ทองคำ)
รายการข่าวแรง USD (High Impact) สำหรับรอบนี้ (เวลาไทย UTC+7):
{news_summary}

กติกาการวิเคราะห์อย่างเคร่งครัด:
1. ฟันธงทิศทางภาพรวม XAUUSD ("overall_direction"): เลือกเพียง 1 ฝั่งเท่านั้น ห้ามแทงกั๊ก ให้เป็น "ขึ้น" หรือ "ลง"
2. ทิศทางรายข่าว ("news_impacts"): ระบุชื่อข่าว ("title") และทิศทางของข่าวนั้น ("direction": "ขึ้น" หรือ "ลง") ให้ครบทุกรายการ
3. เหตุผลที่ฟันธง ("reasons"): สรุปเหตุผล 2 ข้อ สั้น กระชับ ชัดเจน เชื่อมโยงเงินเฟ้อ ดอกเบี้ยเฟด บอนด์ยีลด์ หรือแรงซื้อขายทองคำ
4. ย้อนดู 2 ครั้งล่าสุด ("history"): ระบุวันที่/งวดย้อนหลัง 2 ครั้งล่าสุดของข่าวสำคัญพร้อมผลลัพธ์กับ XAUUSD และปิดท้ายแต่ละบรรทัดด้วยวงกลมสี "🟢" (ถ้าทองขึ้น) หรือ "🔴" (ถ้าทองลง)

ตอบกลับเป็น JSON ตามโครงสร้างนี้เท่านั้น:
{{
  "overall_direction": "ลง",
  "news_impacts": [
    {{"title": "ชื่อข่าว", "direction": "ลง"}}
  ],
  "reasons": [
    "เหตุผลข้อที่ 1",
    "เหตุผลข้อที่ 2"
  ],
  "history": [
    "งวด/วันที่ 1: สรุปผลกับ XAUUSD 🔴",
    "งวด/วันที่ 2: สรุปผลกับ XAUUSD 🟢"
  ]
}}
"""
    data = call_gemini_json(prompt, retries_per_model=2)
    if not isinstance(data, dict):
        return fallback_result

    overall = normalize_direction(data.get("overall_direction", default_dir))

    raw_impacts = data.get("news_impacts", [])
    impact_map = {}
    if isinstance(raw_impacts, list):
        for row in raw_impacts:
            if isinstance(row, dict) and row.get("title"):
                impact_map[str(row["title"]).strip()] = normalize_direction(row.get("direction", overall))

    parsed_impacts = []
    for n in news_list:
        t = n["title"]
        d = impact_map.get(t.strip(), overall)
        parsed_impacts.append({"title": t, "direction": d})

    raw_reasons = data.get("reasons", [])
    if isinstance(raw_reasons, list) and len(raw_reasons) >= 2:
        reasons = [str(raw_reasons[0]).strip(), str(raw_reasons[1]).strip()]
    elif isinstance(raw_reasons, str) and raw_reasons.strip():
        parts = [p.strip("•- \n\t") for p in raw_reasons.splitlines() if p.strip()]
        while len(parts) < 2:
            parts.append("อิงแรงขับเคลื่อนของดอลลาร์สหรัฐฯ และบอนด์ยีลด์")
        reasons = parts[:2]
    else:
        reasons = fallback_result["reasons"]

    raw_history = data.get("history", [])
    if isinstance(raw_history, list) and len(raw_history) >= 2:
        history = []
        for h in raw_history[:2]:
            h_str = str(h).strip()
            badge = "🟢" if "🟢" in h_str else ("🔴" if "🔴" in h_str else dir_badge(overall))
            clean_h = h_str.replace("🟢", "").replace("🔴", "").strip()
            history.append(f"{clean_h} {badge}")
    else:
        history = fallback_result["history"]

    return {
        "overall_direction": overall,
        "news_impacts": parsed_impacts,
        "reasons": reasons,
        "history": history,
    }


def analyze_weekly_news(news_list):
    """ฟันธงภาพรวมสัปดาห์ (ไม่เอาลูกศร) และทิศทางรายข่าว (ไม่เอาวงกลมสี)"""
    default_dir = "ลง"
    fallback = {
        "overall_direction": default_dir,
        "news_impacts": [{"title": n["title"], "direction": default_dir} for n in news_list],
    }

    if not GEMINI_API_KEY:
        return fallback

    news_summary = "\n".join([
        f"- {n['time_bkk'].strftime('%a %d/%m %H:%M น.')} | {n['title']} | Forecast: {n['forecast']} | Prev: {n['previous']}"
        for n in news_list
    ])

    prompt = f"""
คุณคือระบบ TOPTEN NEWS สำหรับสินทรัพย์ XAUUSD (ทองคำ)
รายการข่าวแรง USD (High Impact) ของสัปดาห์หน้า:
{news_summary}

คำสั่ง:
1. ฟันธงทิศทางภาพรวมทองคำสัปดาห์หน้า ("overall_direction"): เลือกเพียง "ขึ้น" หรือ "ลง" (ไม่ต้องเขียนเหตุผล)
2. ระบุทิศทางของแต่ละข่าว ("news_impacts"): เลือก "ขึ้น" หรือ "ลง" สำหรับแต่ละรายการข่าว

ตอบกลับเป็น JSON โครงสร้างนี้เท่านั้น:
{{
  "overall_direction": "ลง",
  "news_impacts": [
    {{"title": "ชื่อข่าว", "direction": "ลง"}}
  ]
}}
"""
    data = call_gemini_json(prompt, retries_per_model=2)
    if not isinstance(data, dict):
        return fallback

    overall = normalize_direction(data.get("overall_direction", default_dir))
    raw_impacts = data.get("news_impacts", [])
    impact_map = {}
    if isinstance(raw_impacts, list):
        for row in raw_impacts:
            if isinstance(row, dict) and row.get("title"):
                impact_map[str(row["title"]).strip()] = normalize_direction(row.get("direction", overall))

    parsed_impacts = []
    for n in news_list:
        t = n["title"]
        d = impact_map.get(t.strip(), overall)
        parsed_impacts.append({"title": t, "direction": d})

    return {
        "overall_direction": overall,
        "news_impacts": parsed_impacts,
    }


def analyze_single_news_direction(news_item):
    """ฟันธงทิศทางของข่าวที่กำลังจะออกในอีก 5 นาที เพื่อใส่สี 🟢 / 🔴"""
    default_dir = "ลง"
    if not GEMINI_API_KEY:
        return default_dir

    prompt = f"""
วิเคราะห์ผลกระทบของข่าว USD (High Impact) ต่อราคาทองคำ XAUUSD:
ข่าว: {news_item['title']}
เวลาไทย: {news_item['time_bkk'].strftime('%d/%m %H:%M น.')}
Forecast: {news_item['forecast']} | Previous: {news_item['previous']}

ฟันธงทิศทาง XAUUSD เพียง "ขึ้น" หรือ "ลง" เท่านั้น
ตอบกลับเป็น JSON:
{{
  "direction": "ลง"
}}
"""
    data = call_gemini_json(prompt, retries_per_model=1)
    if isinstance(data, dict) and data.get("direction"):
        return normalize_direction(data["direction"])
    return default_dir


def analyze_post_news_result(news_item):
    """วิเคราะห์ผลลัพธ์ของข่าวที่เพิ่งประกาศเสร็จ (แจ้งเตือนหลังข่าวออก 1 นาที)"""
    actual_str = news_item.get("actual") or "รอตัวเลขจริง"
    forecast_str = news_item.get("forecast") or "-"
    previous_str = news_item.get("previous") or "-"

    fallback = {
        "direction": "ลง",
        "summary": f"ตัวเลขจริง (Actual): `{actual_str}` เทียบคาดการณ์ `{forecast_str}` (ครั้งก่อน `{previous_str}`) ส่งผลต่อค่าเงินดอลลาร์และบอนด์ยีลด์ที่กดดันราคาทองคำ XAUUSD ในระยะสั้น",
    }

    if not GEMINI_API_KEY:
        return fallback

    prompt = f"""
คุณคือนักวิเคราะห์ข่าวเศรษฐกิจของระบบ TOPTEN NEWS สำหรับสินทรัพย์ XAUUSD (ทองคำ)
ข่าวเพิ่งประกาศเมื่อ 1 นาทีที่ผ่านมา:
- ชื่อข่าว: {news_item['title']} (USD High Impact)
- เวลาประกาศ (ไทย): {news_item['time_bkk'].strftime('%d/%m %H:%M น.')}
- ตัวเลขจริง (Actual): {actual_str}
- คาดการณ์ (Forecast): {forecast_str}
- ครั้งก่อน (Previous): {previous_str}

คำสั่ง:
1. ระบุทิศทางผลกระทบต่อ XAUUSD ("direction"): เลือกเพียง "ขึ้น" หรือ "ลง"
2. วิเคราะห์ผลลัพธ์ของข่าวที่เกิดขึ้น ("summary"): สรุปสั้นกระชับ 2-3 ประโยค อธิบายว่าตัวเลขจริงเทียบกับคาดการณ์และครั้งก่อนเป็นอย่างไร และส่งผลต่อดอลลาร์/ยีลด์/ราคาทองคำ XAUUSD อย่างไร (หาก Actual ยังว่าง ให้วิเคราะห์ตามตัวเลขคาดการณ์และบริบทข่าว)

ตอบกลับเป็น JSON โครงสร้างนี้เท่านั้น:
{{
  "direction": "ลง",
  "summary": "คำวิเคราะห์ผลลัพธ์ของข่าวต่อ XAUUSD"
}}
"""
    data = call_gemini_json(prompt, retries_per_model=2)
    if not isinstance(data, dict):
        return fallback

    d = normalize_direction(data.get("direction", "ลง"))
    summary_txt = str(data.get("summary") or "").strip() or fallback["summary"]
    return {
        "direction": d,
        "summary": summary_txt,
    }


# ==========================================
# 5. ส่งข้อความเข้า DISCORD WEBHOOK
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
    overall_dir = normalize_direction(analysis.get("overall_direction", "ลง"))
    verdict_txt = format_verdict_with_arrow(overall_dir)
    color = 3066993 if overall_dir == "ขึ้น" else 15158332

    impacts = analysis.get("news_impacts", [])
    impact_by_title = {item.get("title", ""): normalize_direction(item.get("direction", overall_dir)) for item in impacts}

    lines = []
    for n in news_list:
        d = impact_by_title.get(n["title"], overall_dir)
        badge = dir_badge(d)
        lines.append(
            f"• **{n['time_bkk'].strftime('%H:%M น.')}** — {n['title']} (Forecast: `{n['forecast']}` | Prev: `{n['previous']}`) {d} {badge}"
        )
    news_lines_str = "\n".join(lines)[:1020]

    reasons = analysis.get("reasons", [])
    reasons_str = "\n".join([f"• {r}" for r in reasons[:2]])[:1020]

    history = analysis.get("history", [])
    history_str = "\n".join([f"• {h}" for h in history[:2]])[:1020]

    payload = {
        "username": "TOPTEN NEWS",
        "embeds": [
            {
                "title": "📌 สรุปข่าวแรง USD วันนี้–เช้าพรุ่งนี้ (High Impact)",
                "description": f"**ฟันธงทิศทางทองคำ: {verdict_txt}**",
                "color": color,
                "fields": [
                    {
                        "name": "รายการข่าวสำคัญ (เวลาไทย)",
                        "value": news_lines_str or "-",
                        "inline": False,
                    },
                    {
                        "name": "เหตุผลที่ฟันธง",
                        "value": reasons_str or "-",
                        "inline": False,
                    },
                    {
                        "name": "ย้อนดู 2 ครั้งล่าสุด และผลลัพธ์กับ XAUUSD",
                        "value": history_str or "-",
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


def send_sunday_weekly_card(news_list, weekly_analysis):
    overall_dir = normalize_direction(weekly_analysis.get("overall_direction", "ลง"))
    verdict_txt = format_verdict_no_arrow(overall_dir)
    color = 3066993 if overall_dir == "ขึ้น" else 15158332

    impacts = weekly_analysis.get("news_impacts", [])
    impact_by_title = {item.get("title", ""): normalize_direction(item.get("direction", overall_dir)) for item in impacts}

    thai_days = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]
    if news_list:
        lines = []
        for n in news_list:
            d = impact_by_title.get(n["title"], overall_dir)
            day_th = thai_days[n["time_bkk"].weekday()]
            lines.append(
                f"• **{day_th} {n['time_bkk'].strftime('%d/%m %H:%M น.')}** — {n['title']} {d}"
            )
        lines_str = "\n".join(lines)[:1020]
    else:
        lines_str = "• ไม่พบรายการข่าว High Impact USD ในปฏิทินสัปดาห์หน้า"

    payload = {
        "username": "TOPTEN NEWS",
        "embeds": [
            {
                "title": "🗓️ สรุปข่าวแรง USD สัปดาห์หน้า (High Impact)",
                "description": f"**ฟันธงทิศทางทองคำภาพรวม: {verdict_txt}**",
                "color": color,
                "fields": [
                    {
                        "name": "รายการข่าวสำคัญสัปดาห์หน้า (เวลาไทย)",
                        "value": lines_str,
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


def send_pre_news_alert(news_item, direction):
    d = normalize_direction(direction)
    badge = dir_badge(d)
    payload = {
        "username": "TOPTEN NEWS",
        "content": f"⏰ อีก 5 นาทีจะมีข่าว **{news_item['title']}** (`High Impact` — USD) {d} {badge}",
    }
    post_discord(payload)


def send_post_news_analysis(news_item, result):
    d = normalize_direction(result.get("direction", "ลง"))
    badge = dir_badge(d)
    color = 3066993 if d == "ขึ้น" else 15158332
    actual_display = news_item.get("actual") or "รอตัวเลขจริง"
    forecast_display = news_item.get("forecast") or "-"
    previous_display = news_item.get("previous") or "-"
    summary_str = str(result.get("summary") or "-")[:1020]

    payload = {
        "username": "TOPTEN NEWS",
        "embeds": [
            {
                "title": f"📊 ผลลัพธ์ข่าว USD: {news_item['title']} ({d} {badge})",
                "description": summary_str,
                "color": color,
                "fields": [
                    {
                        "name": "Actual (จริง)",
                        "value": f"`{actual_display}`",
                        "inline": True,
                    },
                    {
                        "name": "Forecast (คาดการณ์)",
                        "value": f"`{forecast_display}`",
                        "inline": True,
                    },
                    {
                        "name": "Previous (ครั้งก่อน)",
                        "value": f"`{previous_display}`",
                        "inline": True,
                    },
                ],
                "footer": {
                    "text": f"TOPTEN NEWS • วิเคราะห์หลังข่าวออก 1 นาที ({news_item['time_bkk'].strftime('%H:%M น.')})",
                },
            }
        ],
    }
    post_discord(payload)


# ==========================================
# 6. ลูปหลัก (07:00 น. + ก่อนข่าว 5 นาที + หลังข่าว 1 นาที + อาทิตย์ 20:00 น.)
# ==========================================
def main():
    print("🚀 ระบบ TOPTEN NEWS เริ่มทำงานแบบสแตนด์อโลน...")
    last_morning_date = None
    last_sunday_weekly_date = None
    pre_notified_events = set()
    post_notified_events = set()

    news_now = get_high_impact_usd_news(force=True)

    if TEST_ON_START:
        sample_news = news_now[:5] if news_now else [{
            "title": "CPI m/m (Sample Test)",
            "time_bkk": datetime.now(TZ_BANGKOK) + timedelta(hours=6),
            "actual": "",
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
            diff_to_release = (n["time_bkk"] - now).total_seconds()
            event_key = f"{n['title']}_{n['time_bkk'].isoformat()}"
            if 240 <= diff_to_release <= 300 and event_key not in pre_notified_events:
                direction = analyze_single_news_direction(n)
                send_pre_news_alert(n, direction)
                pre_notified_events.add(event_key)
                print(f"[{now.strftime('%H:%M:%S')}] แจ้งเตือนล่วงหน้า 5 นาที: {n['title']} ({direction})")

        # 3. แจ้งเตือนหลังข่าวออก 1 นาที (เช่น ข่าวออก 20:30 แจ้งตอน 20:31)
        has_recent_release = any(
            60 <= (now - n["time_bkk"]).total_seconds() <= 180
            for n in all_news
        )
        live_news = get_high_impact_usd_news(force=True) if has_recent_release else all_news

        for n in live_news:
            elapsed_since_release = (now - n["time_bkk"]).total_seconds()
            event_key = f"{n['title']}_{n['time_bkk'].isoformat()}"
            if 60 <= elapsed_since_release <= 180 and event_key not in post_notified_events:
                result = analyze_post_news_result(n)
                send_post_news_analysis(n, result)
                post_notified_events.add(event_key)
                print(f"[{now.strftime('%H:%M:%S')}] วิเคราะห์หลังข่าวออก 1 นาที: {n['title']} ({result['direction']})")

        # 4. สรุปสัปดาห์หน้า ทุกวันอาทิตย์ เวลา 20:00 - 20:05 น.
        if now.weekday() == 6 and now.hour == 20 and now.minute < 5 and last_sunday_weekly_date != today_str:
            all_news = get_high_impact_usd_news(force=True)
            next_week_end = now + timedelta(days=7)
            weekly_news = [n for n in all_news if now <= n["time_bkk"] <= next_week_end]
            weekly_analysis = analyze_weekly_news(weekly_news if weekly_news else all_news)
            send_sunday_weekly_card(weekly_news, weekly_analysis)
            last_sunday_weekly_date = today_str

        time.sleep(30)


if __name__ == "__main__":
    main()
