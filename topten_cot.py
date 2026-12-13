import os
import sys
import time
import json
import requests
from bs4 import BeautifulSoup
from datetime import datetime
from zoneinfo import ZoneInfo
from google import genai
from google.genai import types

sys.stdout.reconfigure(line_buffering=True)

# ==========================================
# 1. การตั้งค่า (ดึงจาก Railway Variables)
# ==========================================
DISCORD_COT_WEBHOOK_URL = os.getenv("DISCORD_COT_WEBHOOK_URL", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
TEST_COT_ON_START = os.getenv("TEST_COT_ON_START", "false").lower() == "true"

COT_URL = "https://www.tradingster.com/cot/futures/disagg/088691"
TZ_BANGKOK = ZoneInfo("Asia/Bangkok")


# ==========================================
# 2. ดึงตารางข้อมูล COT จาก Tradingster
# ==========================================
def fetch_cot_data():
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    }
    try:
        res = requests.get(COT_URL, headers=headers, timeout=20)
        res.raise_for_status()
        soup = BeautifulSoup(res.text, "html.parser")

        # ดึงวันที่รายงานและตารางข้อมูลหลัก
        tables = soup.find_all("table")
        if not tables:
            print("[WARN] ไม่พบตารางข้อมูลในหน้า Tradingster")
            return None

        extracted_rows = []
        for table in tables[:2]:  # ดึงตารางหลักด้านบน
            for tr in table.find_all("tr"):
                cols = [td.get_text(strip=True) for td in tr.find_all(["th", "td"])]
                if any(cols):
                    extracted_rows.append(" | ".join(cols))

        raw_text = "\n".join(extracted_rows)
        return raw_text[:6000]  # จำกัดความยาวข้อความก่อนส่งให้ AI
    except Exception as e:
        print(f"[ERROR] ดึงข้อมูล Tradingster ไม่สำเร็จ: {e}")
        return None


# ==========================================
# 3. สรุปข้อมูลและฟันธงด้วย Gemini
# ==========================================
def summarize_cot_with_gemini(raw_cot_text):
    if not GEMINI_API_KEY:
        return {
            "report_date": "ล่าสุด",
            "verdict": "ไม่สามารถวิเคราะห์ได้ (ขาด GEMINI_API_KEY)",
            "managed_money": "-",
            "summary": "กรุณาตั้งค่า GEMINI_API_KEY ในระบบ",
        }

    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = f"""
คุณคือนักวิเคราะห์ข้อมูล COT (Commitment of Traders) สำหรับทองคำ (Gold - รหัส 088691) ของระบบ TOPTEN
นี่คือข้อมูลดิบจากตาราง Disaggregated COT ล่าสุด:
{raw_cot_text}

กรุณาสรุปข้อมูลนี้ให้อ่านง่าย กระชับ สำหรับส่งเข้า Discord:
1. ระบุวันที่ของรายงาน (report_date)
2. ฟันธงทิศทางทองคำจากแรงซื้อ-ขายของกองทุนรายใหญ่ (verdict): เลือก "ขึ้น (Bullish) 🟢" หรือ "ลง (Bearish) 🔴"
3. สรุปตัวเลขสำคัญของกลุ่ม Managed Money (Long, Short, การเปลี่ยนแปลง Change) แบบสั้นๆ (managed_money)
4. สรุปภาพรวมการวางสถานะของรายใหญ่และสิ่งที่ต้องจับตา 2-3 ข้อ (summary)

ตอบกลับเฉพาะ JSON โครงสร้างนี้เท่านั้น:
{{
  "report_date": "เช่น As of Dec 08, 2026",
  "verdict": "ขึ้น (Bullish) 🟢",
  "managed_money": "• Long: ... (Change: ...)\\n• Short: ... (Change: ...)",
  "summary": "• ข้อสรุป 1\\n• ข้อสรุป 2"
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
        print(f"[ERROR] วิเคราะห์ COT ด้วย Gemini ไม่สำเร็จ: {e}")
        return None


# ==========================================
# 4. ส่งการ์ด Embed เข้า Discord
# ==========================================
def send_cot_to_discord(summary_data):
    if not DISCORD_COT_WEBHOOK_URL:
        print("[WARN] ยังไม่ได้ตั้งค่า DISCORD_COT_WEBHOOK_URL")
        return

    verdict = summary_data.get("verdict", "ลง (Bearish) 🔴")
    color = 3066993 if "ขึ้น" in verdict or "Bullish" in verdict else 15158332

    payload = {
        "username": "TOPTEN COT",
        "embeds": [
            {
                "title": f"📊 สรุปรายงาน COT ทองคำ (088691) — {summary_data.get('report_date', '')}",
                "description": f"**มุมมองจากสถานะรายใหญ่: {verdict}**\n🔗 [ดูตารางฉบับเต็มบน Tradingster]({COT_URL})",
                "color": color,
                "fields": [
                    {
                        "name": "🏦 สถานะกลุ่ม Managed Money (กองทุนเก็งกำไร)",
                        "value": str(summary_data.get("managed_money", "-"))[:1020],
                        "inline": False,
                    },
                    {
                        "name": "📝 สรุปภาพรวม & จุดสังเกต",
                        "value": str(summary_data.get("summary", "-"))[:1020],
                        "inline": False,
                    },
                ],
                "footer": {
                    "text": "TOPTEN COT • อัปเดตทุกวันอาทิตย์ 20:05 น. (เวลาไทย)",
                },
            }
        ],
    }

    try:
        r = requests.post(DISCORD_COT_WEBHOOK_URL, json=payload, timeout=15)
        r.raise_for_status()
        print(f"[DISCORD] ส่งรายงาน COT สำเร็จ (HTTP {r.status_code})")
    except Exception as e:
        print(f"[ERROR] ส่งเข้า Discord ไม่สำเร็จ: {e}")


def run_cot_job():
    print(f"[{datetime.now(TZ_BANGKOK).strftime('%H:%M:%S')}] กำลังดึงข้อมูล COT ทองคำ...")
    raw_text = fetch_cot_data()
    if raw_text:
        analysis = summarize_cot_with_gemini(raw_text)
        if analysis:
            send_cot_to_discord(analysis)


# ==========================================
# 5. ลูปตั้งเวลา (ทุกวันอาทิตย์ 20:05 น.)
# ==========================================
def main():
    print("🚀 ระบบ TOPTEN COT เริ่มทำงาน...")
    last_sent_date = None

    if TEST_COT_ON_START:
        run_cot_job()

    while True:
        now = datetime.now(TZ_BANGKOK)
        today_str = now.strftime("%Y-%m-%d")

        # วันอาทิตย์ (weekday == 6) เวลา 20:05 - 20:09 น.
        if now.weekday() == 6 and now.hour == 20 and 5 <= now.minute < 10 and last_sent_date != today_str:
            run_cot_job()
            last_sent_date = today_str

        time.sleep(30)


if __name__ == "__main__":
    main()
