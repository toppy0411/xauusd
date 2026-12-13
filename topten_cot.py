import os
import sys
import time
import json
import requests
from datetime import datetime
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright
from google import genai
from google.genai import types

sys.stdout.reconfigure(line_buffering=True)

# ==========================================
# 1. การตั้งค่า (ดึงจาก Railway Variables)
# ==========================================
DISCORD_COT_WEBHOOK_URL = os.getenv("DISCORD_COT_WEBHOOK_URL") or os.getenv("DISCORD_WEBHOOK_URL", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
COT_URL = os.getenv("COT_URL", "https://www.tradingster.com/cot/futures/disagg/088691")

# รองรับทั้ง TEST_ON_START และ TEST_COT_ON_START
TEST_ON_START = (
    os.getenv("TEST_ON_START") or os.getenv("TEST_COT_ON_START") or "false"
).lower() == "true"

TZ_BANGKOK = ZoneInfo("Asia/Bangkok")
COT_SCREENSHOT_PATH = "tradingster_gold_disagg_table.png"


# ==========================================
# 2. เปิดเว็บ Tradingster Disaggregated COT (088691) และแคปเฉพาะในตาราง
# ==========================================
def capture_tradingster_cot_table(url, output_path):
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1440, "height": 1200},
                user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )
            page = context.new_page()
            print(f"[BROWSER] กำลังเปิดหน้าเว็บ Disaggregated COT: {url}", flush=True)
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(5000)

            # ปิด Pop-up / Cookie Banner / โฆษณาที่อาจบังตาราง
            try:
                page.keyboard.press("Escape")
                page.evaluate("""
                    document.querySelectorAll('[class*="cookie"], [class*="consent"], [class*="modal"], [class*="popup"], ins, iframe').forEach(el => {
                        el.style.display = 'none';
                    });
                """)
                page.wait_for_timeout(500)
            except Exception:
                pass

            # เลือก Element ตารางข้อมูล COT โดยตรงและแคปเฉพาะกรอบตาราง
            table_locator = page.locator("table").first
            table_locator.wait_for(state="visible", timeout=15000)
            table_locator.scroll_into_view_if_needed()
            page.wait_for_timeout(1000)

            table_locator.screenshot(path=output_path)
            print(f"[BROWSER] แคปเฉพาะตาราง Disaggregated COT สำเร็จ -> {output_path}", flush=True)

            browser.close()
            return True
    except Exception as e:
        print(f"[ERROR] แคปตาราง Tradingster COT ไม่สำเร็จ: {e}", flush=True)
        return False


# ==========================================
# 3. ให้ Gemini อ่านตาราง Disaggregated COT และสรุปทิศทางทองคำ
# ==========================================
def analyze_cot_with_gemini(image_path):
    fallback = {
        "report_date": "อัปเดตล่าสุด",
        "verdict": "ติดตามสถานะกองทุน 📊",
        "summary_positions": "• อ่านตัวเลข Long / Short และ Change ของกลุ่ม Managed Money และ Swap Dealers จากตารางด้านล่าง",
        "gold_outlook": "• สังเกตการเพิ่ม/ลดของสัญญา Long และ Short ในกลุ่ม Managed Money เพื่อประเมินทิศทางทองคำสัปดาห์นี้"
    }
    if not GEMINI_API_KEY:
        print("[WARN] ไม่พบ GEMINI_API_KEY ใน Railway Variables", flush=True)
        return fallback

    client = genai.Client(api_key=GEMINI_API_KEY)
    with open(image_path, "rb") as f:
        image_bytes = f.read()

    prompt = """
คุณคือนักวิเคราะห์รายงาน Disaggregated COT ตลาดทองคำ Comex (088691) ของระบบ TOPTEN
จากภาพตาราง Disaggregated COT นี้ กรุณาอ่านตัวเลขสัญญา Long / Short / Spreading / Change ของแต่ละกลุ่ม (เช่น Managed Money, Swap Dealers, Producer/Merchant, Other Reportables) และสรุปเป็นภาษาไทยที่เข้าใจง่าย (ห้ามใส่ลิงก์เว็บไซต์ใดๆ):
1. วันที่ของรายงาน COT ที่ปรากฏในตาราง (report_date) เช่น "8 ธ.ค. 2026"
2. ฟันธงมุมมองทิศทางทองคำ (XAUUSD) จากสถานะกองทุน Managed Money (verdict): เลือก "ขึ้น (Bullish) 🟢" หรือ "ลง (Bearish) 🔴"
3. สรุปสถานะสัญญาสำคัญ (summary_positions): ระบุตัวเลข Long, Short และการเปลี่ยนแปลง (Change) ของกลุ่ม Managed Money (กองทุนเก็งกำไร) และ Swap Dealers (สถาบันการเงิน)
4. วิเคราะห์แนวโน้มทองคำสัปดาห์นี้ 2 ข้อ (gold_outlook)

ตอบกลับเฉพาะ JSON โครงสร้างนี้เท่านั้น:
{
  "report_date": "8 ธ.ค. 2026",
  "verdict": "ขึ้น (Bullish) 🟢",
  "summary_positions": "• Managed Money (กองทุน): ...\\n• Swap Dealers (สถาบัน): ...",
  "gold_outlook": "• มุมมอง 1: ...\\n• มุมมอง 2: ..."
}
"""
    for model_name in ["gemini-2.5-flash", "gemini-3.5-flash-lite"]:
        try:
            print(f"[GEMINI] กำลังวิเคราะห์ตาราง COT ด้วย {model_name}...", flush=True)
            resp = client.models.generate_content(
                model=model_name,
                contents=[
                    types.Part.from_bytes(data=image_bytes, mime_type="image/png"),
                    prompt,
                ],
                config=types.GenerateContentConfig(response_mime_type="application/json"),
            )
            data = json.loads(resp.text)
            if isinstance(data, list) and len(data) > 0:
                data = data[0]
            print(f"[GEMINI] วิเคราะห์ตาราง COT สำเร็จด้วย {model_name}!", flush=True)
            return data
        except Exception as e:
            print(f"[ERROR] โมเดล {model_name} ไม่สำเร็จ: {e}", flush=True)
            time.sleep(2)

    return fallback


# ==========================================
# 4. ส่งสรุป COT + แนบภาพเฉพาะตารางเข้า Discord (ไม่มีลิงก์เชื่อมเว็บไซต์)
# ==========================================
def send_cot_to_discord(analysis, image_path):
    if not DISCORD_COT_WEBHOOK_URL:
        print("[WARN] ยังไม่ได้ตั้งค่า DISCORD_COT_WEBHOOK_URL", flush=True)
        return

    verdict = analysis.get("verdict", "ขึ้น (Bullish) 🟢")
    color = 3066993 if "ขึ้น" in verdict or "Bullish" in verdict else 15158332

    embed_payload = {
        "username": "TOPTEN COT",
        "embeds": [
            {
                "title": f"📑 รายงาน Disaggregated COT ทองคำ (XAUUSD) — {analysis.get('report_date', '')}",
                "description": f"**มุมมองกองทุน (Managed Money): {verdict}**",
                "color": color,
                "image": {"url": f"attachment://{os.path.basename(image_path)}"},
                "fields": [
                    {
                        "name": "📊 สรุปสถานะสัญญาในตาราง (Comex Gold)",
                        "value": str(analysis.get("summary_positions", "-"))[:1020],
                        "inline": False,
                    },
                    {
                        "name": "🎯 แนวโน้มทองคำ (XAUUSD) ประจำสัปดาห์",
                        "value": str(analysis.get("gold_outlook", "-"))[:1020],
                        "inline": False,
                    },
                ],
                "footer": {
                    "text": f"TOPTEN COT • อัปเดตเวลา {datetime.now(TZ_BANGKOK).strftime('%H:%M น.')}",
                },
            }
        ],
    }

    try:
        print("[DISCORD] กำลังส่งภาพตารางและสรุป COT เข้า Discord...", flush=True)
        with open(image_path, "rb") as img_file:
            files = {
                "file": (os.path.basename(image_path), img_file, "image/png"),
                "payload_json": (None, json.dumps(embed_payload)),
            }
            r = requests.post(DISCORD_COT_WEBHOOK_URL, files=files, timeout=25)
            r.raise_for_status()
            print(f"[DISCORD] ส่งภาพตารางและสรุป COT สำเร็จ (HTTP {r.status_code})", flush=True)
    except Exception as e:
        print(f"[ERROR] ส่งเข้า Discord ไม่สำเร็จ: {e}", flush=True)


def run_cot_job():
    print(f"[{datetime.now(TZ_BANGKOK).strftime('%H:%M:%S')}] เริ่มดึงและแคปตาราง Disaggregated COT...", flush=True)
    if capture_tradingster_cot_table(COT_URL, COT_SCREENSHOT_PATH):
        analysis = analyze_cot_with_gemini(COT_SCREENSHOT_PATH)
        if analysis:
            send_cot_to_discord(analysis, COT_SCREENSHOT_PATH)


# ==========================================
# 5. ลูปตั้งเวลา (ทุกวันอาทิตย์ เวลา 20:05 น.)
# ==========================================
def main():
    print("🚀 ระบบ TOPTEN COT เริ่มทำงาน...", flush=True)
    last_sent_date = None

    if TEST_ON_START:
        run_cot_job()

    while True:
        now = datetime.now(TZ_BANGKOK)
        today_str = now.strftime("%Y-%m-%d")

        # วันอาทิตย์ เวลา 20:05 น. (เช็กช่วง 20:05 - 20:09 น. และส่งสัปดาห์ละ 1 ครั้ง)
        is_sunday_night = (now.weekday() == 6 and now.hour == 20 and 5 <= now.minute < 10)

        if is_sunday_night and last_sent_date != today_str:
            run_cot_job()
            last_sent_date = today_str

        time.sleep(30)


if __name__ == "__main__":
    main()
