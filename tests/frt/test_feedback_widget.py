"""Browser regression tests for FRT feedback button, responsive layout, and silent context capture."""
import functools
import http.server
import json
import os
import threading
import subprocess
import tempfile
import sys
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
WEB_DIR = ROOT / "web"
SCREENSHOT_DIR = Path(os.environ["FRT_TEST_SCREENSHOT_DIR"]) if os.environ.get("FRT_TEST_SCREENSHOT_DIR") else None


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


class FeedbackWidgetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stage = tempfile.TemporaryDirectory()
        subprocess.run([sys.executable, str(ROOT / "frt/prepare_web.py"), "--out", cls.stage.name], check=True)
        handler = functools.partial(QuietHandler, directory=cls.stage.name)
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.port}/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.stage.cleanup()

    def _open_page(
        self,
        browser,
        width,
        height,
        imgbb_fail=False,
        cf_trace_ip="2402:7500::1",
        ipify_ip="203.0.113.42",
        ipify_v6=None,
        ipwho_payload=None,
        geojs_payload=None,
        user_agent=None,
    ):
        ctx_kwargs = {"viewport": {"width": width, "height": height}}
        if user_agent:
            ctx_kwargs["user_agent"] = user_agent
        context = browser.new_context(**ctx_kwargs)
        page = context.new_page()
        captured = []
        imgbb_calls = []
        default_geo = {"success": True, "ip": ipify_ip, "country_code": "TW", "country": "台湾", "region": "臺北市", "city": "臺北"}
        effective_ipwho = default_geo if ipwho_payload is None else ipwho_payload

        def handle_route(route):
            req = route.request
            if "/cdn-cgi/trace" in req.url:
                if cf_trace_ip:
                    route.fulfill(
                        status=200,
                        content_type="text/plain",
                        body=f"fl=123f45\nh=discount.monsterport.com\nip={cf_trace_ip}\nloc=TW\n",
                    )
                else:
                    route.fulfill(status=404, body="Not Found")
                return
            if "api.ipify.org" in req.url:
                if ipify_ip:
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps({"ip": ipify_ip}),
                    )
                else:
                    route.abort()
                return
            if "api64.ipify.org" in req.url:
                if ipify_v6:
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps({"ip": ipify_v6}),
                    )
                else:
                    route.abort()
                return
            if "ipwho.is" in req.url:
                if effective_ipwho:
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(effective_ipwho),
                    )
                else:
                    route.abort()
                return
            if "get.geojs.io" in req.url:
                if geojs_payload:
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(geojs_payload),
                    )
                else:
                    route.abort()
                return
            if "api.imgbb.com/1/upload" in req.url:
                idx = len(imgbb_calls) + 1
                imgbb_calls.append({
                    "url": req.url,
                    "method": req.method,
                    "content_type": req.headers.get("content-type", ""),
                })
                if imgbb_fail:
                    route.fulfill(
                        status=500,
                        content_type="application/json",
                        body=json.dumps({"success": False, "status": 500, "error": {"message": "ImgBB mock failure"}}),
                    )
                else:
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps({
                            "data": {"url": f"https://i.ibb.co/mock{idx}/shot{idx}.png"},
                            "success": True,
                            "status": 200,
                        }),
                    )
                return
            if "supabase.co/rest/v1/feedback" in req.url:
                captured.append({
                    "method": req.method,
                    "headers": dict(req.headers),
                    "body": json.loads(req.post_data or "{}"),
                })
                route.fulfill(status=201, body="")
                return
            if req.url.startswith(self.base_url):
                route.continue_()
                return
            # Block external CDNs so test stays fast & deterministic
            route.abort()

        page.route("**/*", handle_route)
        page.goto(self.base_url, wait_until="domcontentloaded")
        page.wait_for_selector("#frt-feedback-fab", state="visible", timeout=5000)
        return context, page, captured, imgbb_calls

    def test_landing_and_results_desktop_and_mobile(self):
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                # 1. Desktop landing screen (before searching)
                ctx, page, captured, imgbb_calls = self._open_page(browser, 1280, 800)
                try:
                    fab = page.locator("#frt-feedback-fab")
                    self.assertTrue(fab.is_visible())
                    box = fab.bounding_box()
                    self.assertIsNotNone(box)
                    self.assertGreaterEqual(box["x"], 0)
                    self.assertLessEqual(box["x"] + box["width"], 1280)
                    self.assertLessEqual(box["y"] + box["height"], 800)

                    if SCREENSHOT_DIR:
                        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
                        page.screenshot(path=str(SCREENSHOT_DIR / "desktop_landing.png"))

                    fab.click()
                    dialog = page.locator("#frt-feedback-dialog")
                    self.assertTrue(dialog.is_visible())

                    # Environment info must NOT be shown to the user
                    dialog_text = dialog.inner_text()
                    for forbidden in ("自動夾帶環境資訊", "座標：", "範圍：", "篩選："):
                        self.assertNotIn(forbidden, dialog_text)

                    if SCREENSHOT_DIR:
                        page.screenshot(path=str(SCREENSHOT_DIR / "desktop_dialog.png"))

                    # Empty submit validation
                    page.locator("#frt-fb-submit").click()
                    self.assertEqual(len(captured), 0)
                    self.assertIn("請填寫回饋內容", page.locator("#frt-fb-status").inner_text())

                    # Select category & submit on landing screen
                    page.locator('[data-frt-fb-cat="功能許願"]').click()
                    page.locator("#frt-fb-message").fill("希望首頁也能直接回饋")
                    self.assertEqual(page.locator("#frt-fb-counter").inner_text(), "10 / 500")
                    page.locator("#frt-fb-contact").fill("test@example.com")
                    page.locator("#frt-fb-submit").click()

                    page.wait_for_selector("#frt-fb-success", state="visible", timeout=5000)
                    self.assertEqual(len(imgbb_calls), 0)
                    self.assertEqual(len(captured), 1)
                    req = captured[0]
                    self.assertEqual(req["headers"].get("content-profile"), "FRT")
                    body = req["body"]
                    self.assertEqual(body["category"], "功能許願")
                    self.assertEqual(body["message"], "希望首頁也能直接回饋")
                    self.assertEqual(body["contact"], "test@example.com")
                    self.assertEqual(body["image_urls"], [])
                    for removed_col in ("page_stage", "current_tab", "latitude", "longitude", "radius_km", "filter_summary", "sort_mode", "sort_summary", "device_type", "viewport", "user_agent"):
                        self.assertNotIn(removed_col, body)
                    ctx_data = body["context"]
                    self.assertNotIn("images", ctx_data)
                    self.assertNotIn("all_filters", ctx_data)
                    self.assertEqual(ctx_data["stage"], "landing")
                    self.assertIsNone(ctx_data["location"]["lat"])
                    self.assertIsNone(ctx_data["location"]["lng"])
                    self.assertEqual(ctx_data["location"]["radius_km"], 3)
                    self.assertEqual(body["client_ip"], "203.0.113.42 (2402:7500::1)")
                    self.assertEqual(body["location"], "台灣(台北)")
                    self.assertTrue(body["device"])
                    self.assertTrue(body["browser"])
                    self.assertEqual(ctx_data["device"]["type"], "desktop")

                    # Simulate results screen with location + multi-sort active
                    page.locator("#frt-fb-another").click()
                    page.evaluate("""() => {
                      document.documentElement.classList.add('frt-location-ready');
                      APP_STATE.locationFilter = {
                        latitude: 25.053099,
                        longitude: 121.549210,
                        radiusKm: 3,
                        enabled: true
                      };
                      APP_STATE.currentTab = 'tab-discounts';
                      APP_STATE.filters.discountMinPct = 30;
                      APP_STATE.filters.discountMinSavings = 0;
                      APP_STATE.filters.discountSort = 'discount_desc,price_asc';
                      if (window.__FRT_DISCOUNT_SORT__) {
                        window.__FRT_DISCOUNT_SORT__.setRules([
                          { key: 'discount', dir: 'desc' },
                          { key: 'price', dir: 'asc' }
                        ], true);
                      }
                    }""")
                    page.locator('[data-frt-fb-cat="價格/優惠有誤"]').click()
                    page.locator("#frt-fb-message").fill("這家店價格怪怪的")
                    page.locator("#frt-fb-submit").click()
                    page.wait_for_selector("#frt-fb-success", state="visible", timeout=5000)

                    self.assertEqual(len(captured), 2)
                    res_ctx = captured[1]["body"]["context"]
                    self.assertEqual(res_ctx["stage"], "results")
                    self.assertEqual(res_ctx["tab"], "tab-discounts")
                    self.assertAlmostEqual(res_ctx["location"]["lat"], 25.053099, places=6)
                    self.assertAlmostEqual(res_ctx["location"]["lng"], 121.549210, places=6)
                    self.assertEqual(res_ctx["location"]["radius_km"], 3)
                    self.assertIn("降幅", res_ctx["filter_summary"])
                    self.assertEqual(res_ctx["sort"]["mode"], "discount_desc,price_asc")
                    self.assertIn("降幅 ↓", res_ctx["sort"]["summary"])
                    self.assertIn("價格變化 ↑", res_ctx["sort"]["summary"])
                    self.assertEqual(len(res_ctx["sort"]["rules"]), 2)
                finally:
                    ctx.close()

                # 2. Mobile viewport (390x844 iPhone size)
                ctx, page, captured, _ = self._open_page(browser, 390, 844)
                try:
                    fab = page.locator("#frt-feedback-fab")
                    self.assertTrue(fab.is_visible())
                    overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
                    self.assertFalse(overflow)

                    if SCREENSHOT_DIR:
                        page.screenshot(path=str(SCREENSHOT_DIR / "mobile_landing.png"))

                    fab.click()
                    dialog = page.locator("#frt-feedback-dialog")
                    self.assertTrue(dialog.is_visible())
                    dbox = dialog.bounding_box()
                    self.assertAlmostEqual(dbox["width"], 390, delta=2)
                    self.assertAlmostEqual(dbox["y"] + dbox["height"], 844, delta=2)

                    # iOS zoom guard: input & textarea must be >= 16px on mobile
                    font_sizes = page.evaluate("""() => [
                      parseFloat(getComputedStyle(document.getElementById('frt-fb-message')).fontSize),
                      parseFloat(getComputedStyle(document.getElementById('frt-fb-contact')).fontSize)
                    ]""")
                    self.assertGreaterEqual(font_sizes[0], 16)
                    self.assertGreaterEqual(font_sizes[1], 16)

                    # FAB is hidden while mobile sheet is open so it doesn't cover submit
                    fab_pe = page.evaluate("getComputedStyle(document.getElementById('frt-feedback-fab')).pointerEvents")
                    self.assertEqual(fab_pe, "none")

                    if SCREENSHOT_DIR:
                        page.screenshot(path=str(SCREENSHOT_DIR / "mobile_dialog.png"))

                    page.locator("#frt-fb-message").fill("手機版測試回饋")
                    page.locator("#frt-fb-submit").click()
                    page.wait_for_selector("#frt-fb-success", state="visible", timeout=5000)
                    self.assertEqual(captured[0]["body"]["context"]["device"]["type"], "mobile")
                    self.assertEqual(captured[0]["body"]["context"]["device"]["viewport"], "390x844")
                finally:
                    ctx.close()
            finally:
                browser.close()

    def test_image_upload_flow_and_error_handling(self):
        # 1x1 valid PNG bytes
        png_bytes = bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
            "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082"
        )
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                # 1. Happy path: select, preview, remove, validate limits, paste, upload to ImgBB, submit to Supabase
                ctx, page, captured, imgbb_calls = self._open_page(browser, 1280, 800)
                try:
                    page.locator("#frt-feedback-fab").click()
                    dropzone = page.locator("#frt-fb-dropzone")
                    self.assertTrue(dropzone.is_visible())
                    self.assertIn("附加截圖（選填，支援點擊、拖曳或 Ctrl+V 貼上，最多 3 張，單張最大 32MB）", dropzone.inner_text())

                    # Verify placement: below counter, above contact input
                    counter_box = page.locator("#frt-fb-counter").bounding_box()
                    drop_box = dropzone.bounding_box()
                    contact_box = page.locator("#frt-fb-contact").bounding_box()
                    self.assertLessEqual(counter_box["y"], drop_box["y"])
                    self.assertLessEqual(drop_box["y"] + drop_box["height"], contact_box["y"] + 2)

                    # Reject non-image file
                    page.locator("#frt-fb-file-input").set_input_files([
                        {"name": "note.txt", "mimeType": "text/plain", "buffer": b"hello"}
                    ])
                    self.assertIn("僅支援上傳圖片格式", page.locator("#frt-fb-status").inner_text())
                    self.assertEqual(page.locator(".frt-fb-thumb").count(), 0)

                    # Select 2 valid images: must preview locally without calling ImgBB yet
                    page.locator("#frt-fb-file-input").set_input_files([
                        {"name": "shot1.png", "mimeType": "image/png", "buffer": png_bytes},
                        {"name": "shot2.png", "mimeType": "image/png", "buffer": png_bytes},
                    ])
                    self.assertEqual(len(imgbb_calls), 0)
                    self.assertEqual(page.locator(".frt-fb-thumb").count(), 2)

                    # Remove first thumbnail
                    page.locator(".frt-fb-thumb-remove").first.click()
                    self.assertEqual(page.locator(".frt-fb-thumb").count(), 1)

                    # Ctrl+V paste 1 image via ClipboardEvent
                    page.evaluate("""(bytes) => {
                      const file = new File([new Uint8Array(bytes)], 'pasted.png', { type: 'image/png' });
                      const dt = new DataTransfer();
                      dt.items.add(file);
                      const evt = new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true });
                      document.dispatchEvent(evt);
                    }""", list(png_bytes))
                    self.assertEqual(page.locator(".frt-fb-thumb").count(), 2)

                    # Selecting 2 more when 2 already attached caps at 3 and shows limit error
                    page.locator("#frt-fb-file-input").set_input_files([
                        {"name": "shot3.png", "mimeType": "image/png", "buffer": png_bytes},
                        {"name": "shot4.png", "mimeType": "image/png", "buffer": png_bytes},
                    ])
                    self.assertEqual(page.locator(".frt-fb-thumb").count(), 3)
                    self.assertIn("最多只能附加 3 張圖片", page.locator("#frt-fb-status").inner_text())

                    # Submit uploads 3 images to ImgBB then posts URLs to Supabase
                    page.locator("#frt-fb-message").fill("附圖回報價格異常")
                    page.locator("#frt-fb-submit").click()
                    page.wait_for_selector("#frt-fb-success", state="visible", timeout=5000)

                    self.assertEqual(len(imgbb_calls), 3)
                    for call in imgbb_calls:
                        self.assertIn("key=b4b27635234ffd87e62d656266984900", call["url"])
                        self.assertIn("multipart/form-data", call["content_type"])

                    self.assertEqual(len(captured), 1)
                    expected_urls = [
                        "https://i.ibb.co/mock1/shot1.png",
                        "https://i.ibb.co/mock2/shot2.png",
                        "https://i.ibb.co/mock3/shot3.png",
                    ]
                    self.assertEqual(captured[0]["body"]["image_urls"], expected_urls)
                    self.assertNotIn("images", captured[0]["body"]["context"])
                finally:
                    ctx.close()

                # 2. Failure path: ImgBB error preserves user text & images and re-enables submit button
                ctx, page, captured, imgbb_calls = self._open_page(browser, 1280, 800, imgbb_fail=True)
                try:
                    page.locator("#frt-feedback-fab").click()
                    page.locator("#frt-fb-message").fill("這段文字不能被清空")
                    page.locator("#frt-fb-file-input").set_input_files([
                        {"name": "fail.png", "mimeType": "image/png", "buffer": png_bytes},
                    ])
                    page.locator("#frt-fb-submit").click()

                    page.wait_for_function(
                        "() => document.getElementById('frt-fb-status').textContent.includes('圖片上傳失敗')",
                        timeout=5000,
                    )
                    self.assertEqual(len(imgbb_calls), 1)
                    self.assertEqual(len(captured), 0)
                    self.assertFalse(page.locator("#frt-fb-submit").is_disabled())
                    self.assertEqual(page.locator("#frt-fb-message").input_value(), "這段文字不能被清空")
                    self.assertEqual(page.locator(".frt-fb-thumb").count(), 1)
                finally:
                    ctx.close()
            finally:
                browser.close()

    def test_ip_device_and_browser_capture(self):
        iphone_safari_ua = (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
        )
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                # 1. iPhone Safari + ipify v4/v6 + geojs fallback returning 中國(重慶)
                ctx, page, captured, _ = self._open_page(
                    browser,
                    390,
                    844,
                    cf_trace_ip=None,
                    ipify_ip="198.51.100.77",
                    ipify_v6="2402:7500:406::1",
                    ipwho_payload=False,
                    geojs_payload={"ip": "198.51.100.77", "country_code": "CN", "country": "China", "city": "Chongqing"},
                    user_agent=iphone_safari_ua,
                )
                try:
                    page.locator("#frt-feedback-fab").click()
                    page.locator("#frt-fb-message").fill("iPhone Safari 回報測試")
                    page.locator("#frt-fb-submit").click()
                    page.wait_for_selector("#frt-fb-success", state="visible", timeout=5000)

                    self.assertEqual(len(captured), 1)
                    body = captured[0]["body"]
                    ctx_data = body["context"]
                    self.assertEqual(body["client_ip"], "198.51.100.77 (2402:7500:406::1)")
                    self.assertEqual(body["location"], "中國(重慶)")
                    self.assertEqual(body["device"], "iPhone")
                    self.assertEqual(body["browser"], "Safari")
                    self.assertEqual(ctx_data["device"]["os"], "iOS 18.1")

                    # Verify parseUserAgent matrix across common devices & browsers
                    cases = [
                        (
                            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/125.0.0.0 Mobile/15E148 Safari/604.1",
                            {},
                            {"device": "iPhone", "browser": "Chrome", "os": "iOS 17.5"},
                        ),
                        (
                            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Safari Line/14.5.0",
                            {},
                            {"device": "iPhone", "browser": "LINE", "os": "iOS 17.4"},
                        ),
                        (
                            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
                            {"maxTouchPoints": 5},
                            {"device": "iPad", "browser": "Safari", "os": "iPadOS 10.15.7"},
                        ),
                        (
                            "Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/AP1A.240405.002) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36",
                            {},
                            {"device": "Android (Pixel 8)", "browser": "Chrome", "os": "Android 14"},
                        ),
                        (
                            "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/25.0 Chrome/121.0.0.0 Mobile Safari/537.36",
                            {},
                            {"device": "Android", "browser": "Samsung Internet", "os": "Android 10"},
                        ),
                        (
                            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36 Edg/125.0.0.0",
                            {},
                            {"device": "Windows", "browser": "Edge", "os": "Windows 10/11"},
                        ),
                        (
                            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:126.0) Gecko/20100101 Firefox/126.0",
                            {},
                            {"device": "Mac", "browser": "Firefox", "os": "macOS 10.15"},
                        ),
                    ]
                    for ua, opts, expected in cases:
                        actual = page.evaluate(
                            "([ua, opts]) => window.__FRT_FEEDBACK__.parseUserAgent(ua, opts)",
                            [ua, opts],
                        )
                        self.assertEqual(actual, expected, f"Mismatch for UA: {ua}")
                finally:
                    ctx.close()

                # 2. All IP & geo endpoints fail -> feedback still submits with client_ip = None, location = None
                ctx, page, captured, _ = self._open_page(
                    browser,
                    1280,
                    800,
                    cf_trace_ip=None,
                    ipify_ip=None,
                    ipify_v6=None,
                    ipwho_payload=False,
                    geojs_payload=None,
                )
                try:
                    page.locator("#frt-feedback-fab").click()
                    page.locator("#frt-fb-message").fill("IP 取得失敗也要能送出")
                    page.locator("#frt-fb-submit").click()
                    page.wait_for_selector("#frt-fb-success", state="visible", timeout=5000)
                    self.assertEqual(len(captured), 1)
                    self.assertIsNone(captured[0]["body"]["client_ip"])
                    self.assertIsNone(captured[0]["body"]["location"])
                finally:
                    ctx.close()
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
