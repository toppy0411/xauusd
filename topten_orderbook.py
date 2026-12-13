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
DISCORD_OB_WEBHOOK_URL = os.getenv("DISCORD_OB_WEBHOOK_URL", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
TARGET_URL = os.getenv("TARGET_URL", "https://www.fastbull.com/list-position?orderType=0&pairId=28")
TEST_ON_START = os.getenv("TEST_ON_START", "false").lower() == "true"

TZ_BANGKOK = ZoneInfo("Asia/Bangkok")
SCREENSHOT_PATH = "fastbull_xauusd_crop.png"


# ==========================================
# 2. เปิดหน้า FastBull XAUUSD ปิดป๊อปอัป และแคปเฉพาะ Open Orders & Open Positions
# ==========================================
def capture_fastbull_cropped(url, output_path):
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )
            page = context.new_page()
            print(f"[BROWSER] กำลังเปิดหน้าเว็บ: {url}", flush=True)
            page.goto(url, wait_until="domcontentloaded", timeout=45000)

            page.wait_for_timeout(6000)

            # 1. ปิดหน้าต่าง Pop-up "Chart Updates"
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)

                if page.locator("text=Chart Updates").count() > 0:
                    modal_box = page.locator("div").filter(has_text="Chart Updates").last
                    modal_close = modal_box.locator("[class*='close'], [class*='Close'], img, svg, button").first
                    if modal_close.count() > 0 and modal_close.is_visible():
                        modal_close.click(force=True)
                        page.wait_for_timeout(1000)
                        print("[BROWSER] คลิกปิดหน้าต่าง Chart Updates สำเร็จ", flush=True)
            except Exception as e:
                print(f"[WARN] ปิดปุ่ม X ไม่สำเร็จ: {e}", flush=True)

            # 2. ซ่อน Modal / Backdrop สีดำทั้งหมดด้วย JavaScript
            try:
                page.evaluate("""
                    document.querySelectorAll('[class*="modal"], [class*="dialog"], [class*="popup"], [class*="mask"], [class*="overlay"]').forEach(el => {
                        if (el.innerText && el.innerText.includes('Chart Updates')) {
                            el.style.display = 'none';
                        }
                    });
                    document.querySelectorAll('div').forEach(el => {
                        const style = window.getComputedStyle(el);
                        if (style.position === 'fixed' && parseInt(style.zIndex || '0') > 100) {
                            el.style.display = 'none';
                        }
                    });
                """)
                page.wait_for_timeout(500)
            except Exception:
                pass

            # 3. ตรวจสอบให้แน่ใจว่าเลือกแท็บ Order Book อยู่
            try:
                ob_btn = page.get_by_text("Order Book", exact=True).first
                if ob_btn.is_visible():
                    ob_btn.click()
                    page.wait_for_timeout(2000)
            except Exception:
                pass

            # 4. เลื่อนขึ้นบนสุดและแคปเฉพาะกรอบ Open Orders & Open Positions
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(1500)

            page.screenshot(
                path=output_path,
                clip={
                    "x": 455,
                    "y": 325,
                    "width": 945,
                    "height": 485
                }
            )
            print(f"[BROWSER] แคปเฉพาะกรอบ Open Orders & Open Positions สำเร็จ -> {output_path}", flush=True)

            browser.close()
            return True
    except Exception as e:
        print(f"[ERROR] แคปหน้าจอ FastBull ไม่สำเร็จ: {e}", flush=True)
        return False


# ==========================================
# 3. ส่งรูปภาพให้ Gemini อ่านตัวเลขและตีความ (เน้นคำว่า limit เป็นหลัก)
# ==========================================
def analyze_screenshot_with_gemini(image_path):
    fallback = {
        "current_price": "XAUUSD",
        "verdict": "อัปเดตข้อมูลล่าสุด 📊",
        "liquidity_analysis": "• อ่านค่า Open Orders (ซ้าย) และ Open Positions (ขวา) จากภาพด้านล่าง",
        "action_plan": "• สังเกตโซน Buy Limit และ Sell Limit ที่กระจุกตัวหนาแน่นเพื่อดูแนวรับแนวต้าน"
    }
    if not GEMINI_API_KEY:
        print("[WARN] ไม่พบ GEMINI_API_KEY ใน Railway Variables", flush=True)
        return fallback

    client = genai.Client(api_key=GEMINI_API_KEY)
    with open(image_path, "rb") as f:
        image_bytes = f.read()

    prompt = """
คุณคือนักวิเคราะห์ Order Book และสภาพคล่องทองคำ (XAUUSD) ของระบบ TOPTEN
จากภาพหน้าจอตาราง Open Orders (ซ้าย) และ Open Positions (ขวา) นี้ กรุณาอ่านตัวเลขราคาจริงจากแกนกลางตารางและตีความแผนเทรดภาษาไทย โดยเน้นคำว่า "limit" (Buy Limit / Sell Limit) เป็นหลัก:
1. ระบุราคาปัจจุบันที่แสดงในแถบสีเขียวของตาราง Order Book (current_price) เช่น "$3,732.06"
2. ฟันธงทิศทางระยะสั้นจากสภาพคล่อง (verdict): เลือก "ขึ้น (Bullish) 🟢" หรือ "ลง (Bearish) 🔴"
3. วิเคราะห์ Open Orders & Open Positions (liquidity_analysis): อธิบายโดยใช้คำว่า limit (Buy Limit / Sell Limit) เป็นหลัก ชี้โซนวาง limit รอซื้อด้านล่างและโซนวาง limit รอขายด้านบน รวมถึงความหนาแน่นของ Profit/Loss ใน Open Positions พร้อมตัวเลขราคาจริงจากแกนตาราง
4. สรุปโซนราคาสำคัญและแผนตั้ง limit รับมือ 2 ข้อ (action_plan)

ตอบกลับเฉพาะ JSON โครงสร้างนี้เท่านั้น:
{
  "current_price": "$3,732.06",
  "verdict": "ขึ้น (Bullish) 🟢",
  "liquidity_analysis": "• Open Orders (โซน limit): ...\\n• Open Positions: ...",
  "action_plan": "• แผน 1 (Buy Limit): ...\\n• แผน 2 (Sell Limit): ..."
}
"""
    for model_name in ["gemini-2.5-flash", "gemini-3.5-flash-lite"]:
        try:
            print(f"[GEMINI] กำลังวิเคราะห์ภาพด้วย {model_name}...", flush=True)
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
            print(f"[GEMINI] วิเคราะห์สำเร็จด้วย {model_name}!", flush=True)
            return data
        except Exception as e:
            print(f"[ERROR] โมเดล {model_name} ไม่สำเร็จ: {e}", flush=True)
            time.sleep(2)

    return fallback


# ==========================================
# 4. ส่งผลสรุป + แนบภาพเข้า Discord (ไม่มีลิงก์เชื่อมเว็บไซต์)
# ==========================================
def send_to_discord_with_image(analysis, image_path):
    if not DISCORD_OB_WEBHOOK_URL:
        print("[WARN] ยังไม่ได้ตั้งค่า DISCORD_OB_WEBHOOK_URL", flush=True)
        return

    verdict = analysis.get("verdict", "ลง (Bearish) 🔴")
    color = 3066993 if "ขึ้น" in verdict or "Bullish" in verdict else 15158332

    embed_payload = {
        "username": "TOPTEN ORDERBOOK",
        "embeds": [
            {
                "title": f"📊 วิเคราะห์ Order Book ทองคำ (XAUUSD) — {analysis.get('current_price', '')}",
                "description": f"**มุมมองสภาพคล่อง: {verdict}**",
                "color": color,
                "image": {"url": f"attachment://{os.path.basename(image_path)}"},
                "fields": [
                    {
                        "name": "🔍 วิเคราะห์ Open Orders & Positions",
                        "value": str(analysis.get("liquidity_analysis", "-"))[:1020],
                        "inline": False,
                    },
                    {
                        "name": "🎯 โซนสำคัญ & แผนเทรด",
                        "value": str(analysis.get("action_plan", "-"))[:1020],
                        "inline": False,
                    },
                ],
                "footer": {
                    "text": f"TOPTEN ORDERBOOK • อัปเดตเวลา {datetime.now(TZ_BANGKOK).strftime('%H:%M น.')}",
                },
            }
        ],
    }

    try:
        print("[DISCORD] กำลังส่งภาพเข้า Discord...", flush=True)
        with open(image_path, "rb") as img_file:
            files = {
                "file": (os.path.basename(image_path), img_file, "image/png"),
                "payload_json": (None, json.dumps(embed_payload)),
            }
            r = requests.post(DISCORD_OB_WEBHOOK_URL, files=files, timeout=25)
            r.raise_for_status()
            print(f"[DISCORD] ส่งรูปภาพและบทวิเคราะห์สำเร็จ (HTTP {r.status_code})", flush=True)
    except Exception as e:
        print(f"[ERROR] ส่งเข้า Discord ไม่สำเร็จ: {e}", flush=True)


def run_orderbook_job():
    print(f"[{datetime.now(TZ_BANGKOK).strftime('%H:%M:%S')}] เริ่มแคปหน้าจอ FastBull Order Book...", flush=True)
    if capture_fastbull_cropped(TARGET_URL, SCREENSHOT_PATH):
        analysis = analyze_screenshot_with_gemini(SCREENSHOT_PATH)
        if analysis:
            send_to_discord_with_image(analysis, SCREENSHOT_PATH)


# ==========================================
# 5. ลูปตั้งเวลา (วันละครั้ง: จันทร์–ศุกร์ 07:00 น. และวันอาทิตย์ 20:10 น.)
# ==========================================
def main():
    print("🚀 ระบบ TOPTEN ORDERBOOK เริ่มทำงาน...", flush=True)
    last_sent_date = None

    if TEST_ON_START:
        run_orderbook_job()

    while True:
        now = datetime.now(TZ_BANGKOK)
        today_str = now.strftime("%Y-%m-%d")

        # วันจันทร์ - ศุกร์ เวลา 07:00 น. (เช็กช่วง 07:00 - 07:04 น. และส่งแค่วันละ 1 ครั้ง)
        is_weekday_morning = (now.weekday() < 5 and now.hour == 7 and now.minute < 5)

        # วันอาทิตย์ เวลา 20:10 น. (เช็กช่วง 20:10 - 20:14 น. และส่งแค่วันละ 1 ครั้ง)
        is_sunday_night = (now.weekday() == 6 and now.hour == 20 and 10 <= now.minute < 15)

        if (is_weekday_morning or is_sunday_night) and last_sent_date != today_str:
            run_orderbook_job()
            last_sent_date = today_str

        time.sleep(30)


if __name__ == "__main__":
    main()
