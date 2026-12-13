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

            # 1. ปิด Pop-up ที่อาจเด้งบัง
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass

            # 2. กดปุ่ม Order Book (เผื่อหน้าเว็บเปิดแท็บอื่นค้างไว้)
            try:
                ob_btn = page.get_by_text("Order Book", exact=True).first
                if ob_btn.is_visible():
                    ob_btn.click()
                    page.wait_for_timeout(2000)
            except Exception:
                pass

            # รอให้แท่งกราฟ Open Orders และ Open Positions โหลดครบสมบูรณ์
            page.wait_for_timeout(4000)

            # 3. เลื่อนหน้าจอให้คำว่า "Open Orders" ขึ้นมาอยู่ส่วนบนของเฟรมพอดี
            open_orders_header = page.get_by_text("Open Orders", exact=True).last
            if open_orders_header.count() > 0:
                box = open_orders_header.bounding_box()
                if box:
                    # เลื่อนให้หัวข้อ Open Orders อยู่ห่างจากขอบบน 40px
                    page.evaluate(f"window.scrollBy(0, {box['y'] - 40})")
                    page.wait_for_timeout(1000)

                    # แคปครอบคลุมทั้งตาราง Open Orders (ซ้าย) และ Open Positions (ขวา) แบบเต็มตาราง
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

            # โหมดสำรองหากหาหัวข้อไม่เจอ
            page.screenshot(
                path=output_path,
                clip={"x": 420, "y": 320, "width": 980, "height": 640}
            )
            browser.close()
            return True
    except Exception as e:
        print(f"[ERROR] แคปหน้าจอ FastBull ไม่สำเร็จ: {e}")
        return False
