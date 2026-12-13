def capture_fastbull_full_first_view(url, output_path):
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )
            page = context.new_page()
            print(f"[BROWSER] กำลังเปิดหน้าเว็บ: {url}")
            page.goto(url, wait_until="domcontentloaded", timeout=45000)

            # รอให้ข้อมูลตาราง Open Orders และ Open Positions โหลดครบ
            page.wait_for_timeout(6000)

            # 1. ปิดหน้าต่าง Pop-up "Chart Updates" (คลิกปุ่มกากบาท X หรือซ่อน Modal)
            try:
                # ลองกด Escape ก่อน
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)

                # หากยังมีหน้าต่าง Chart Updates อยู่ ให้คลิกปุ่มปิด (X)
                if page.locator("text=Chart Updates").count() > 0:
                    close_btn = page.locator(
                        "[class*='close'], [class*='Close'], button:has-text('×'), svg"
                    ).first
                    # ค้นหาปุ่มปิดภายในกล่องเดียวกับคำว่า Chart Updates
                    modal_box = page.locator("div").filter(has_text="Chart Updates").last
                    modal_close = modal_box.locator("[class*='close'], [class*='Close'], img, svg, button").first
                    if modal_close.count() > 0 and modal_close.is_visible():
                        modal_close.click(force=True)
                        page.wait_for_timeout(1000)
                        print("[BROWSER] คลิกปิดหน้าต่าง Chart Updates สำเร็จ")
            except Exception as e:
                print(f"[WARN] ปิดปุ่ม X ไม่สำเร็จ: {e}")

            # 2. บังคับซ่อน Modal / Backdrop สีดำทั้งหมดด้วย JavaScript (กันเหนียว 100%)
            try:
                page.evaluate("""
                    document.querySelectorAll('[class*="modal"], [class*="dialog"], [class*="popup"], [class*="mask"], [class*="overlay"]').forEach(el => {
                        if (el.innerText && el.innerText.includes('Chart Updates')) {
                            el.style.display = 'none';
                        }
                    });
                    // ซ่อนฉากหลังสีดำทึบ (Backdrop) ที่บังหน้าจอ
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

            # 4. เลื่อนขึ้นบนสุดและแคปภาพเต็มหน้าแรก
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(1500)

            page.screenshot(path=output_path, full_page=False)
            print(f"[BROWSER] แคปภาพเต็มหน้าแรกแบบไม่มี Pop-up บังสำเร็จ -> {output_path}")

            browser.close()
            return True
    except Exception as e:
        print(f"[ERROR] แคปหน้าจอ FastBull ไม่สำเร็จ: {e}")
        return False
