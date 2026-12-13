def analyze_screenshot_with_gemini(image_path):
    fallback = {
        "current_price": "XAUUSD",
        "verdict": "อัปเดตข้อมูลล่าสุด 📊",
        "liquidity_analysis": "• อ่านค่า Open Orders (ซ้าย) และ Open Positions (ขวา) จากภาพด้านล่าง",
        "action_plan": "• สังเกตแถบสีเขียว/แดงหนาแน่นเพื่อดูจุดสะสม Stop Loss และ Take Profit"
    }
    if not GEMINI_API_KEY:
        print("[WARN] ไม่พบ GEMINI_API_KEY ใน Railway Variables", flush=True)
        return fallback

    client = genai.Client(api_key=GEMINI_API_KEY)
    with open(image_path, "rb") as f:
        image_bytes = f.read()

    prompt = """
คุณคือนักวิเคราะห์ Order Book และสภาพคล่องทองคำ (XAUUSD) ของระบบ TOPTEN
จากภาพหน้าจอตาราง Open Orders (ซ้าย) และ Open Positions (ขวา) นี้ กรุณาอ่านตัวเลขราคาจริงจากแกนกลางตารางและตีความแผนเทรดภาษาไทย:
1. ระบุราคาปัจจุบันที่แสดงในแถบสีเขียวของตาราง Order Book (current_price) เช่น "$3,732.06"
2. ฟันธงทิศทางระยะสั้นจากสภาพคล่อง (verdict): เลือก "ขึ้น (Bullish) 🟢" หรือ "ลง (Bearish) 🔴"
3. วิเคราะห์ Open Orders & Open Positions (liquidity_analysis): ชี้โซน Buy Stop / Sell Stop และต้นทุน Buy/Sell (Profit/Loss) ที่กระจุกตัวหนาแน่นพร้อมตัวเลขราคาจริงจากแกนตาราง
4. สรุปโซนราคาสำคัญและแผนรับมือ 2 ข้อ (action_plan)

ตอบกลับเฉพาะ JSON โครงสร้างนี้เท่านั้น:
{
  "current_price": "$3,732.06",
  "verdict": "ขึ้น (Bullish) 🟢",
  "liquidity_analysis": "• Open Positions: ...\\n• Open Orders: ...",
  "action_plan": "• แผน 1: ...\\n• แผน 2: ..."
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
