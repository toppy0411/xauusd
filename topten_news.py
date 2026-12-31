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

# ระยะเวลารอสูงสุดหลังข่าวออกก่อนยอมแพ้ (วินาที) ค่าเริ่มต้น 3600 = 1 ชม.
POST_WAIT_MAX_SECONDS = int(os.getenv("POST_WAIT_MAX_SECONDS", "3600"))
# เว้นระยะบังคับดึงฟีดสดขั้นต่ำระหว่างรอบรอ Actual (วินาที)
POST_POLL_INTERVAL_SECONDS = int(os.getenv("POST_POLL_INTERVAL_SECONDS", "60"))
# หน่วงเวลาก่อนส่งสรุปหลังข่าวสำหรับข่าวประเภท Minutes / Statement (วินาที)
TEXT_EVENT_POST_DELAY_SEC = int(os.getenv("TEXT_EVENT_POST_DELAY_SEC", "900"))
# หากหมดเวลา POST_WAIT_MAX_SECONDS แล้วยังไม่ได้ Actual จะส่งการ์ดแจ้งสถานะหรือไม่
POST_SEND_ON_TIMEOUT = os.getenv("POST_SEND_ON_TIMEOUT", "false").lower() == "true"

FF_URLS = [
    "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
    "https://cdn-nfs.faireconomy.media/ff_calendar_thisweek.json",
]

GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash",
]

TEXT_EVENT_KEYWORDS = (
    "minutes",
    "statement",
    "press conference",
    "projections",
    "speech",
    "testimony",
    "remarks",
)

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


def get_high_impact_usd_news(force=False, min_attempt_interval=900):
    global CACHED_NEWS, LAST_SUCCESS_FETCH, LAST_ATTEMPT_FETCH
    now = datetime.now(TZ_BANGKOK)

    if not force and LAST_SUCCESS_FETCH is not None:
        if (now - LAST_SUCCESS_FETCH).total_seconds() < 3600:
            return CACHED_NEWS

    if not force and LAST_ATTEMPT_FETCH is not None:
        if (now - LAST_ATTEMPT_FETCH).total_seconds() < min_attempt_interval:
            return CACHED_NEWS

    LAST_ATTEMPT_FETCH = now
    print(f"[{now.strftime('%H:%M:%S')}] กำลังดึงปฏิทินข่าว ForexFactory...")
    events = fetch_raw_calendar()

    if events is None:
        print(
            f"[{now.strftime('%H:%M:%S')}] ยังดึงฟีดสดไม่ได้ — จะลองใหม่อีกครั้งในภายหลัง "
            f"(ใช้แคชเดิม {len(CACHED_NEWS)} รายการ)"
        )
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


def make_event_key(news_item):
    return f"{news_item['title']}_{news_item['time_bkk'].isoformat()}"


def is_text_based_event(title):
    t = str(title or "").lower()
    return any(k in t for k in TEXT_EVENT_KEYWORDS)


# ==========================================
# 3. ช่วยจัดรูปแบบทิศทาง / วงกลมสี / ลูกศร
# ==========================================
def normalize_direction(raw_val):
    s = str(raw_val or "").strip()
    if any(k in s for k in ["ขึ้น", "Bullish", "🟢"]):
        return "ขึ้น"
    return "ลง"


def normalize_comparison(raw_val):
    s = str(raw_val or "").strip().lower()
    if any(k in s for k in ["สูงกว่าคาด", "beat", "above", "higher", "stronger"]):
        return "สูงกว่าคาด"
    if any(k in s for k in ["ต่ำกว่าคาด", "miss", "below", "lower", "weaker"]):
        return "ต่ำกว่าคาด"
    return "ตามคาด"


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
    """วิเคราะห์ผลลัพธ์ของข่าวหลังได้ตัวเลข Actual จริง หรือสรุปโทนสำหรับข่าวประเภท Minutes/Statement"""
    actual_str = str(news_item.get("actual") or "").strip()
    forecast_str = str(news_item.get("forecast") or "-").strip()
    previous_str = str(news_item.get("previous") or "-").strip()
    text_mode = is_text_based_event(news_item.get("title", "")) and not actual_str

    fallback = {
        "comparison": "รายงานโทน" if text_mode else "ตามคาด",
        "direction": "ลง",
        "summary": (
            f"รายงาน/แถลงการณ์ `{news_item['title']}` เผยแพร่แล้ว ให้จับตาปฏิกิริยาของดอลลาร์และบอนด์ยีลด์ต่อราคาทองคำ XAUUSD"
            if text_mode
            else f"ผลจริง `{actual_str}` เทียบคาดการณ์ `{forecast_str}` (ครั้งก่อน `{previous_str}`) ส่งผลต่อค่าเงินดอลลาร์และบอนด์ยีลด์ที่กดดันราคาทองคำ XAUUSD ในระยะสั้น"
        ),
    }

    if not GEMINI_API_KEY:
        return fallback

    if text_mode:
        prompt = f"""
คุณคือนักวิเคราะห์ข่าวเศรษฐกิจของระบบ TOPTEN NEWS สำหรับสินทรัพย์ XAUUSD (ทองคำ)
ข่าวประเภทเอกสาร/แถลงการณ์เผยแพร่แล้ว (ไม่มีตัวเลข Actual เดี่ยว):
- ชื่อข่าว: {news_item['title']} (USD High Impact)
- เวลาประกาศ (ไทย): {news_item['time_bkk'].strftime('%d/%m %H:%M น.')}

คำสั่ง:
1. ฟันธงผลกระทบต่อ XAUUSD ("direction"): เลือกเพียง "ขึ้น" หรือ "ลง"
2. สรุปผลกระทบ ("summary"): สั้นกระชับ 2-3 ประโยค วิเคราะห์โทนความเสี่ยงของรายงานต่อดอกเบี้ยเฟด ดอลลาร์ และ XAUUSD

ตอบกลับเป็น JSON โครงสร้างนี้เท่านั้น:
{{
  "direction": "ลง",
  "summary": "คำวิเคราะห์ผลกระทบของรายงานต่อ XAUUSD"
}}
"""
    else:
        prompt = f"""
คุณคือนักวิเคราะห์ข่าวเศรษฐกิจของระบบ TOPTEN NEWS สำหรับสินทรัพย์ XAUUSD (ทองคำ)
ข่าว USD (High Impact) ประกาศตัวเลขจริงแล้ว กรุณาเปรียบเทียบตัวเลขจริงกับคาดการณ์และครั้งก่อน:
- ชื่อข่าว: {news_item['title']}
- เวลาประกาศ (ไทย): {news_item['time_bkk'].strftime('%d/%m %H:%M น.')}
- ตัวเลขจริง (Actual): {actual_str}
- คาดการณ์ (Forecast): {forecast_str}
- ครั้งก่อน (Previous): {previous_str}

คำสั่ง:
1. เปรียบเทียบผลลัพธ์ ("comparison"): เลือกเพียง 1 คำจาก "สูงกว่าคาด", "ต่ำกว่าคาด", หรือ "ตามคาด" (เทียบ Actual กับ Forecast เป็นหลัก และพิจารณา Previous ประกอบ)
2. ฟันธงผลกระทบต่อ XAUUSD ("direction"): เลือกเพียง "ขึ้น" หรือ "ลง" (ห้ามแทงกั๊ก)
3. สรุปผลกระทบ ("summary"): สั้นกระชับ 2-3 ประโยค ระบุชัดว่าผลจริงเทียบกับ Forecast และ Previous เป็นอย่างไร และกระทบดอลลาร์/บอนด์ยีลด์/XAUUSD อย่างไร

ตอบกลับเป็น JSON โครงสร้างนี้เท่านั้น:
{{
  "comparison": "ตามคาด",
  "direction": "ลง",
  "summary": "คำวิเคราะห์เปรียบเทียบ Actual กับ Forecast/Previous และผลต่อ XAUUSD"
}}
"""
    data = call_gemini_json(prompt, retries_per_model=2)
    if not isinstance(data, dict):
        return fallback

    comp = "รายงานโทน" if text_mode else normalize_comparison(data.get("comparison", "ตามคาด"))
    d = normalize_direction(data.get("direction", "ลง"))
    summary_txt = str(data.get("summary") or "").strip() or fallback["summary"]
    return {
        "comparison": comp,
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


def send_post_news_analysis(news_item, result, fetched_at, is_timeout_fallback=False):
    d = normalize_direction(result.get("direction", "ลง"))
    comp = normalize_comparison(result.get("comparison", "ตามคาด")) if not is_timeout_fallback else "รอผลเกินกำหนด"
    badge = dir_badge(d)
    color = 3066993 if d == "ขึ้น" else 15158332
    actual_display = str(news_item.get("actual") or "").strip() or ("N/A (รายงานข้อความ)" if is_text_based_event(news_item.get("title", "")) else "ยังไม่ขึ้นในฟีด")
    forecast_display = str(news_item.get("forecast") or "-").strip()
    previous_display = str(news_item.get("previous") or "-").strip()
    summary_str = str(result.get("summary") or "-")[:1020]

    footer_txt = (
        f"TOPTEN NEWS • สรุปรายงานหลังข่าวเวลา {fetched_at.strftime('%H:%M น.')} "
        f"(ข่าวออก {news_item['time_bkk'].strftime('%H:%M น.')})"
        if is_text_based_event(news_item.get("title", "")) and not str(news_item.get("actual") or "").strip()
        else (
            f"TOPTEN NEWS • ดึงผลจริงเวลา {fetched_at.strftime('%H:%M น.')} "
            f"(ข่าวออก {news_item['time_bkk'].strftime('%H:%M น.')})"
        )
    )

    payload = {
        "username": "TOPTEN NEWS",
        "embeds": [
            {
                "title": f"📊 ผลลัพธ์ข่าว USD: {news_item['title']} — {comp} ({d} {badge})",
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
                    "text": footer_txt,
                },
            }
        ],
    }
    post_discord(payload)


# ==========================================
# 6. ลูปหลัก (07:00 น. + ก่อนข่าว 5 นาที + รอผลจริงหลังข่าว + อาทิตย์ 20:00 น.)
# ==========================================
def main():
    print("🚀 ระบบ TOPTEN NEWS เริ่มทำงานแบบสแตนด์อโลน...")
    last_morning_date = None
    last_sunday_weekly_date = None
    pre_notified_events = set()
    post_notified_events = set()
    pending_post_news = {}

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

        # 2. แจ้งเตือนล่วงหน้า 5 นาทีก่อนข่าวออก + ลงคิวรอผลหลังข่าว
        all_news = get_high_impact_usd_news()
        for n in all_news:
            event_key = make_event_key(n)
            diff_to_release = (n["time_bkk"] - now).total_seconds()

            if 240 <= diff_to_release <= 300 and event_key not in pre_notified_events:
                direction = analyze_single_news_direction(n)
                send_pre_news_alert(n, direction)
                pre_notified_events.add(event_key)
                print(f"[{now.strftime('%H:%M:%S')}] แจ้งเตือนล่วงหน้า 5 นาที: {n['title']} ({direction})")

            elapsed = (now - n["time_bkk"]).total_seconds()
            if (
                60 <= elapsed <= POST_WAIT_MAX_SECONDS
                and event_key not in post_notified_events
                and event_key not in pending_post_news
            ):
                pending_post_news[event_key] = {
                    "news": n,
                    "queued_at": now,
                    "last_poll_at": None,
                }
                mode_label = "รายงานโทน (ยกเว้นรอ Actual)" if is_text_based_event(n["title"]) else "รอตัวเลข Actual"
                print(f"[{now.strftime('%H:%M:%S')}] เพิ่มเข้าคิวหลังข่าว [{mode_label}]: {n['title']}")

        # 3. ตรวจคิวหลังข่าว
        if pending_post_news:
            due_keys = []
            for key, entry in list(pending_post_news.items()):
                latest_item = entry["news"]
                elapsed_since_release = (now - latest_item["time_bkk"]).total_seconds()
                elapsed_wait = (now - entry["queued_at"]).total_seconds()

                if is_text_based_event(latest_item["title"]) and not str(latest_item.get("actual") or "").strip():
                    if elapsed_since_release >= TEXT_EVENT_POST_DELAY_SEC:
                        result = analyze_post_news_result(latest_item)
                        send_post_news_analysis(latest_item, result, now)
                        post_notified_events.add(key)
                        del pending_post_news[key]
                        print(f"[{now.strftime('%H:%M:%S')}] ส่งสรุปรายงานหลังข่าว: {latest_item['title']}")
                    continue

                if elapsed_wait > POST_WAIT_MAX_SECONDS:
                    print(
                        f"[{now.strftime('%H:%M:%S')}] [CANCEL_QUEUE] เกินเวลารอ Actual ({POST_WAIT_MAX_SECONDS}s) "
                        f"สำหรับ {latest_item['title']} (Forecast={latest_item.get('forecast')}, Prev={latest_item.get('previous')})"
                    )
                    if POST_SEND_ON_TIMEOUT:
                        timeout_result = {
                            "direction": "ลง",
                            "summary": (
                                f"ครบกำหนดรอตัวเลข Actual ({POST_WAIT_MAX_SECONDS // 60} นาที) แล้วไม่พบค่าจริงในฟีด "
                                f"(Forecast: `{latest_item.get('forecast')}` | Prev: `{latest_item.get('previous')}`)"
                            ),
                        }
                        send_post_news_analysis(latest_item, timeout_result, now, is_timeout_fallback=True)
                    post_notified_events.add(key)
                    del pending_post_news[key]
                    continue

                last_poll = entry["last_poll_at"]
                if last_poll is None or (now - last_poll).total_seconds() >= POST_POLL_INTERVAL_SECONDS:
                    due_keys.append(key)

            if due_keys:
                live_news = get_high_impact_usd_news(force=True, min_attempt_interval=0)
                fetch_time = LAST_SUCCESS_FETCH or now
                live_map = {make_event_key(item): item for item in live_news}

                for key in due_keys:
                    if key not in pending_post_news:
                        continue
                    entry = pending_post_news[key]
                    entry["last_poll_at"] = now

                    latest_item = live_map.get(key, entry["news"])
                    entry["news"] = latest_item
                    actual_val = str(latest_item.get("actual") or "").strip()

                    if not actual_val:
                        print(
                            f"[{now.strftime('%H:%M:%S')}] Actual ยังว่างสำหรับ {latest_item['title']} "
                            f"— ลองใหม่ใน {POST_POLL_INTERVAL_SECONDS} วินาที"
                        )
                        continue

                    result = analyze_post_news_result(latest_item)
                    send_post_news_analysis(latest_item, result, fetch_time)
                    post_notified_events.add(key)
                    del pending_post_news[key]
                    print(
                        f"[{now.strftime('%H:%M:%S')}] วิเคราะห์ผลจริงสำเร็จ: {latest_item['title']} "
                        f"(Actual={actual_val} | {result['comparison']} | {result['direction']})"
                    )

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
