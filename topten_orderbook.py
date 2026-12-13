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
SCREENSHOT_PATH = "fastbull_xauusd_ob.png"


# ==========================================
# 2. เปิด FastBull (pairId=28 = XAUUSD) และแคปตาราง Open Orders & Open Positions
# ==========================================
def capture_fastbull_orderbook(url, output_path):
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1440, "height": 1100},
                user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )
            page = context.new_page()
            print(f"[BROWSER] กำลังเปิดหน้าเว็บ XAUUSD Order Book: {url}")
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(4000)

            try:
                page.keyboard.press("Escape")
            except Exception:
                pass

            try:
                ob_btn = page.get_by_text("Order Book", exact=True).first
                if ob_btn.is_visible():
                    ob_btn.click()
                    page.wait_for_timeout(2000)
            except Exception:
                pass

            page.wait_for_timeout(4000)

            open_orders_header = page.get_by_text("Open Orders", exact=True).last
            if open_orders_header.count() > 0:
                box = open_orders_header.bounding_box()
                if box:
                    page.evaluate(f"window.scrollBy(0, {box['y'] - 40})")
                    page.wait_for_timeout(1000)

                    clip_x = max(0, box["x"] - 230)
                    page.screenshot(
                        path=output_path,
                        clip={
                            "x": clip_x,
                            "y": 20,
                            "width": 980,
                            "height": 640
                        }
                    )
                    print(f"[BROWSER] แคปตาราง Open Orders & Open Positions สำเร็จ -> {output_path}")
                    browser.close()
                    return True

            page.screenshot(
                path=output_path,
                clip={"x": 420, "y": 320, "width": 980, "height": 640}
            )
            print(f"[BROWSER] แคปภาพโหมดสำรองสำเร็จ -> {output_path}")
            browser.close()
            return True
    except Exception as e:
        print(f"[ERROR] แคปหน้าจอ FastBull ไม่สำเร็จ: {e}")
        return False


# ==========================================
# 3. ส่งรูปภาพให้ Gemini อ่านตัวเลขและตีความ
# ==========================================
def analyze_screenshot_with_gemini(image_path):
    if not GEMINI_API_KEY:
        print("[WARN] ไม่พบ GEMINI_API_KEY")
        return None

    client = genai.Client(api_key=GEMINI_API_KEY)
    with open(image_path, "rb") as f:
        image_bytes = f.read()

    prompt = """
คุณคือนักวิเคราะห์ Order Book และสภาพคล่องทองคำ (XAUUSD) ของระบบ TOPTEN
จากภาพหน้าจอ FastBull Order Book (Open Orders / Open Positions) นี้ กรุณาอ่านตัวเลขราคาและตีความแผนเทรดภาษาไทย:
1. ระบุราคาปัจจุบันที่แสดงในแถบสีเขียว (current_price)
2. ฟันธงทิศทางระยะสั้นจากสภาพคล่อง (verdict): เลือก "ขึ้น (Bullish) 🟢" หรือ "ลง (Bearish) 🔴"
3. วิเคราะห์ Open Orders & Open Positions (liquidity_analysis): ชี้โซน Buy Stop / Sell Stop และต้นทุน Buy/Sell (Profit/Loss) ที่กระจุกตัวหนาแน่นพร้อมตัวเลขราคาจริงจากภาพ
4. สรุปโซนราคาสำคัญและแผนรับมือ 2-3 ข้อ (action_plan)

ตอบกลับเฉพาะ JSON โครงสร้างนี้เท่านั้น:
{
  "current_price": "เช่น $3,732.06",
  "verdict": "ลง (Bearish) 🔴",
  "liquidity_analysis": "• โซนบน: ...\\n• โซนล่าง: ...",
  "action_plan": "• แผน 1: ...\\n• แผน 2: ..."
}
"""
    try:
        resp = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=[
                types.Part.from_bytes(data=image_bytes, mime_type="image/png"),
                prompt,
            ],
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        return json.loads(resp.text)
    except Exception as e:
        print(f"[ERROR] Gemini วิเคราะห์ภาพไม่สำเร็จ: {e}")
        return None


# ==========================================
# 4. ส่งผลสรุป + แนบภาพที่แคปเข้า Discord
# ==========================================
def send_to_discord_with_image(analysis, image_path):
    if not DISCORD_OB_WEBHOOK_URL:
        print("[WARN] ยังไม่ได้ตั้งค่า DISCORD_OB_WEBHOOK_URL")
        return

    verdict = analysis.get("verdict", "ลง (Bearish) 🔴")
    color = 3066993 if "ขึ้น" in verdict or "Bullish" in verdict else 15158332

    embed_payload = {
        "username": "TOPTEN ORDERBOOK",
        "embeds": [
            {
                "title": f"📊 วิเคราะห์ Order Book ทองคำ (XAUUSD) — {analysis.get('current_price', '')}",
                "description": f"**มุมมองสภาพคล่อง: {verdict}**\n🔗 [เปิดหน้า FastBull Order Book]({TARGET_URL})",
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
        with open(image_path, "rb") as img_file:
            files = {
                "file": (os.path.basename(image_path), img_file, "image/png"),
                "payload_json": (None, json.dumps(embed_payload)),
            }
            r = requests.post(DISCORD_OB_WEBHOOK_URL, files=files, timeout=25)
            r.raise_for_status()
            print(f"[DISCORD] ส่งรูปภาพและบทวิเคราะห์สำเร็จ (HTTP {r.status_code})")
    except Exception as e:
        print(f"[ERROR] ส่งเข้า Discord ไม่สำเร็จ: {e}")


def run_orderbook_job():
    print(f"[{datetime.now(TZ_BANGKOK).strftime('%H:%M:%S')}] เริ่มแคปหน้าจอ FastBull Order Book...")
    if capture_fastbull_orderbook(TARGET_URL, SCREENSHOT_PATH):
        analysis = analyze_screenshot_with_gemini(SCREENSHOT_PATH)
        if analysis:
            send_to_discord_with_image(analysis, SCREENSHOT_PATH)


# ==========================================
# 5. ลูปตั้งเวลา (ทุกวันอาทิตย์ 20:10 น. และเช้าวันจันทร์–ศุกร์ 07:05 น.)
# ==========================================
def main():
    print("🚀 ระบบ TOPTEN ORDERBOOK เริ่มทำงาน...")
    last_sent_slot = None

    if TEST_ON_START:
        run_orderbook_job()

    while True:
        now = datetime.now(TZ_BANGKOK)
        slot_key = now.strftime("%Y-%m-%d-%H")

        is_sunday_night = (now.weekday() == 6 and now.hour == 20 and 10 <= now.minute < 15)
        is_weekday_morning = (now.weekday() < 5 and now.hour == 7 and 5 <= now.minute < 10)

        if (is_sunday_night or is_weekday_morning) and last_sent_slot != slot_key:
            run_orderbook_job()
            last_sent_slot = slot_key

        time.sleep(30)


if __name__ == "__main__":
    main()
