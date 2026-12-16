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
DISCORD_WEBHOOK_URL = (
    os.getenv("DISCORD_OF_WEBHOOK_URL")
    or os.getenv("DISCORD_OB_WEBHOOK_URL")
    or os.getenv("DISCORD_WEBHOOK_URL")
    or ""
)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
TARGET_URL = os.getenv(
    "TARGET_URL",
    "https://www.fastbull.com/list-position?orderType=0&pairId=28",
)
TEST_ON_START = os.getenv("TEST_ON_START", "false").lower() == "true"

GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
]

TZ_BANGKOK = ZoneInfo(os.getenv("TZ", "Asia/Bangkok"))
SCREENSHOT_PATH = "fastbull_xauusd_orderflow.png"


# ==========================================
# 2. เปิดหน้า FastBull XAUUSD ปิดป๊อปอัป และแคปเฉพาะ Open Orders & Open Positions
# ==========================================
def capture_fastbull_orderflow(url, output_path):
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                user_agent=(
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                ),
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
                    modal_close = modal_box.locator(
                        "[class*='close'], [class*='Close'], img, svg, button"
                    ).first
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
                    "height": 485,
                },
            )
            print(
                f"[BROWSER] แคปเฉพาะกรอบ Open Orders & Open Positions สำเร็จ -> {output_path}",
                flush=True,
            )

            browser.close()
            return True
    except Exception as e:
        print(f"[ERROR] แคปหน้าจอ FastBull ไม่สำเร็จ: {e}", flush=True)
        return False


# ==========================================
# 3. ส่งรูปภาพให้ Gemini อ่านตัวเลขและตีความ Order Flow
# ==========================================
def analyze_orderflow_with_gemini(image_path):
    fallback = {
        "current_price": "XAUUSD",
        "verdict": "ลง (Bearish) 🔴",
        "liquidity_analysis": (
            "• Open Orders (โซน limit): ตรวจสอบโซน Buy Limit และ Sell Limit ที่หนาแน่นจากภาพด้านล่าง\n"
            "• Open Positions: ตรวจสอบโซน Profit และ Loss เทียบระดับราคาแกนกลางจากภาพด้านล่าง"
        ),
        "action_plan": (
            "• แผน 1 (Buy Limit): รอจังหวะย่อตัวเข้าโซน Buy Limit ที่มีแรงรับหนุนและวาง SL ใต้โซน\n"
            "• แผน 2 (Sell Limit): รอจังหวะเด้งทดสอบโซน Sell Limit ด้านบนที่มีแรงต้านหนาแน่น"
        ),
    }

    if not GEMINI_API_KEY:
        print("[WARN] ไม่พบ GEMINI_API_KEY ใน Railway Variables", flush=True)
        return fallback

    client = genai.Client(api_key=GEMINI_API_KEY)
    with open(image_path, "rb") as f:
        image_bytes = f.read()

    prompt = """
คุณคือนักวิเคราะห์ Order Flow, Order Book และสภาพคล่องทองคำ (XAUUSD) ของระบบ TOPTEN
จากภาพหน้าจอตาราง Open Orders (ซ้าย) และ Open Positions (ขวา) นี้ กรุณาอ่านตัวเลขราคาจริงจากแกนกลางตารางอย่างละเอียดและตีความแผนเทรดภาษาไทย โดยเน้นคำว่า "limit" (Buy Limit / Sell Limit) เป็นหลัก (ห้ามใส่ลิงก์เว็บไซต์ใดๆ):
1. ระบุราคาปัจจุบันที่แสดงในแถบสีเขียวของตาราง Order Book (current_price) เช่น "$3,703.11"
2. ฟันธงทิศทางระยะสั้นจากสภาพคล่อง (verdict): เลือก "ขึ้น (Bullish) 🟢" หรือ "ลง (Bearish) 🔴"
3. วิเคราะห์ Open Orders & Open Positions (liquidity_analysis):
   - ระบุตัวเลขโซนราคาจริงของฝั่งซ้าย (Open Orders) ชี้โซน Buy Limit ด้านล่างและ Sell Limit ด้านบนที่หนาแน่น
   - ระบุตัวเลขโซนราคาจริงของฝั่งขวา (Open Positions) ชี้ความหนาแน่นของ Profit และ Loss เทียบกับราคาปัจจุบัน
4. สรุปแผนเทรดแยกข้อให้ชัดเจน (action_plan) อย่างน้อย 2 ข้อ ระบุระดับราคาตัวเลขจริงและจุดวาง limit

ตอบกลับเฉพาะ JSON โครงสร้างนี้เท่านั้น:
{
  "current_price": "$3,703.11",
  "verdict": "ขึ้น (Bullish) 🟢",
  "liquidity_analysis": "• Open Orders (โซน limit): ...\\n• Open Positions: ...",
  "action_plan": "• แผน 1 (Buy Limit): ...\\n• แผน 2 (Sell Limit): ..."
}
"""
    max_retries = 2

    for model_name in GEMINI_MODELS:
        for attempt in range(1, max_retries + 1):
            try:
                print(
                    f"[GEMINI] กำลังวิเคราะห์ภาพด้วย {model_name} (รอบที่ {attempt}/{max_retries})...",
                    flush=True,
                )
                resp = client.models.generate_content(
                    model=model_name,
                    contents=[
                        types.Part.from_bytes(data=image_bytes, mime_type="image/png"),
                        prompt,
                    ],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.2,
                    ),
                )
                raw_text = (resp.text or "").strip()
                if raw_text.startswith("```"):
                    lines = [
                        ln for ln in raw_text.splitlines() if not ln.strip().startswith("```")
                    ]
                    raw_text = "\n".join(lines).strip()

                data = json.loads(raw_text)
                if isinstance(data, list) and len(data) > 0:
                    data = data[0]

                if (
                    not isinstance(data, dict)
                    or not data.get("liquidity_analysis")
                    or not data.get("action_plan")
                ):
                    raise ValueError(f"JSON ไม่ครบถ้วน: {raw_text[:300]}")

                print(f"[GEMINI] วิเคราะห์สำเร็จด้วย {model_name} (รอบที่ {attempt})!", flush=True)
                return data
            except Exception as e:
                print(
                    f"[ERROR] เรียก {model_name} รอบที่ {attempt}/{max_retries} ล้มเหลว: {type(e).__name__}: {e}",
                    flush=True,
                )
                if attempt < max_retries:
                    time.sleep(2 * attempt)

    print(
        "[WARN] วิเคราะห์ด้วย Gemini ไม่สำเร็จทุกรุ่นและทุกรอบ — ใช้ค่าสำรอง (Fallback)",
        flush=True,
    )
    return fallback


# ==========================================
# 4. ส่งผลสรุป + แนบภาพเข้า Discord (ไม่มีลิงก์เชื่อมเว็บไซต์)
# ==========================================
def send_to_discord_with_image(analysis, image_path):
    if not DISCORD_WEBHOOK_URL:
        print(
            "[WARN] ยังไม่ได้ตั้งค่า Webhook URL (DISCORD_OF_WEBHOOK_URL หรือ DISCORD_OB_WEBHOOK_URL)",
            flush=True,
        )
        return

    verdict = analysis.get("verdict", "ลง (Bearish) 🔴")
    color = 3066993 if ("ขึ้น" in verdict or "Bullish" in verdict) else 15158332

    embed_payload = {
        "username": "TOPTEN ORDERFLOW",
        "embeds": [
            {
                "title": f"📊 วิเคราะห์ Order Flow ทองคำ (XAUUSD) — {analysis.get('current_price', '')}",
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
                    "text": f"TOPTEN ORDERFLOW • อัปเดตเวลา {datetime.now(TZ_BANGKOK).strftime('%H:%M น.')}",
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
            r = requests.post(DISCORD_WEBHOOK_URL, files=files, timeout=25)
            r.raise_for_status()
            print(f"[DISCORD] ส่งรูปภาพและบทวิเคราะห์สำเร็จ (HTTP {r.status_code})", flush=True)
    except Exception as e:
        print(f"[ERROR] ส่งเข้า Discord ไม่สำเร็จ: {e}", flush=True)


def run_orderflow_job():
    print(
        f"[{datetime.now(TZ_BANGKOK).strftime('%H:%M:%S')}] เริ่มแคปหน้าจอ FastBull Order Flow...",
        flush=True,
    )
    if capture_fastbull_orderflow(TARGET_URL, SCREENSHOT_PATH):
        analysis = analyze_orderflow_with_gemini(SCREENSHOT_PATH)
        if analysis:
            send_to_discord_with_image(analysis, SCREENSHOT_PATH)


# ==========================================
# 5. ลูปตั้งเวลา (จันทร์–ศุกร์ เวลา 00:05, 06:05, 15:05, 20:05 น.)
# ==========================================
def main():
    print(
        "🚀 ระบบ TOPTEN ORDERFLOW เริ่มทำงาน (จันทร์-ศุกร์ 00:05, 06:05, 15:05, 20:05 น.)...",
        flush=True,
    )
    last_sent_slot = None

    if TEST_ON_START:
        run_orderflow_job()

    target_hours = {0, 6, 15, 20}

    while True:
        now = datetime.now(TZ_BANGKOK)
        slot_key = now.strftime("%Y-%m-%d-%H")

        is_weekday = now.weekday() < 5
        is_target_time = (now.hour in target_hours) and (5 <= now.minute < 10)

        if is_weekday and is_target_time and last_sent_slot != slot_key:
            run_orderflow_job()
            last_sent_slot = slot_key

        time.sleep(30)


if __name__ == "__main__":
    main()
