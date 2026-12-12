"""Browser end-to-end test of the whole workflow through the real screens: a citizen signs up and sends a report from a
phone-sized window, an administrator reviews it (full six-point checklist) and approves it in the dashboard, and the citizen's
app then shows it as published, with its photo, on the map, and as "approved" under Your reports.

What it needs (the server serves the app at / and the dashboard at /admin, so one address is enough):
  1. A database with the migrations applied and an administrator (server/devstack/reset_db.sh + serve.sh make one:
     admin@morisafe.test / Admin-Pass-123), or your own Supabase project and administrator.
  2. Both sites built to call the server they are loaded from (leave VITE_API_URL empty) and copied into server/site:
         cd app   && VITE_API_URL= npx vite build && cp -r dist ../server/site/app
         cd admin && VITE_API_URL= npx vite build && cp -r dist ../server/site/admin
  3. The API running with the human check off (the test cannot do the proof-of-work the real app does):
         cd server && HUMAN_CHECK=off RATE_LIMITS=off uvicorn server:app --port 8000
  4. pip install playwright pillow, then  playwright install chromium

Usage:  python e2e/e2e_test.py [admin-email admin-password]       (BASE=http://host:port to use another address)
Outside addresses (map tiles, street-name lookup, translation) are blocked, so the test depends only on the local stack.
The phone's camera is a fake video stream; the picture the app captures from it is what gets uploaded."""
import os
import random
import re
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

OUT = Path(__file__).resolve().parent / "screenshots"
OUT.mkdir(exist_ok=True)
BASE = os.getenv("BASE", "http://localhost:8000").rstrip("/")
APP, ADMIN = BASE, BASE
EMAIL, PASSWORD = sys.argv[1:3] if len(sys.argv) > 2 else ("admin@morisafe.test", "Admin-Pass-123")
RUN = "%06x" % random.randrange(16 ** 6)  # unique per run, so earlier runs' reports and accounts never match
DESC = f"Water across both lanes near the bus station (end-to-end test {RUN})"
CITIZEN_EMAIL, CITIZEN_PW = f"citizen{RUN}@example.com", f"Flood-Test-{RUN}-ok"
NID = f"E{random.randint(1, 28):02d}{random.randint(1, 12):02d}{random.randint(70, 99)}{random.randint(0, 9999999):07d}"[:14]
LOCAL = re.compile(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?/")
# Where the phone "is": a random spot (about 1 km grid, so runs never land within 500 m of an earlier run's report, which
# would be merged into it as a duplicate) with the incident at the same place, so the 500 m rule is met.
HERE = {"latitude": -20.10 - random.randint(0, 35) / 100, "longitude": 57.35 + random.randint(0, 35) / 100}


def block_external(context):
    context.route(lambda url: not LOCAL.match(url), lambda route: route.abort())


def main():
    errors = []
    with sync_playwright() as pw:
        exe = os.getenv("CHROMIUM_PATH") or None   # only needed when the installed browser is not the one Playwright expects
        browser = pw.chromium.launch(executable_path=exe, args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])

        # ---- 1. A member of the public signs up and submits a report from a phone
        phone = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
                                    geolocation=HERE, permissions=["geolocation", "camera"])
        block_external(phone)
        # Headless Chromium never answers a one-off position request while the app's background position watch is also
        # running (real phones do). Switch the watch off here; the app's "Use my location" request still runs for real.
        phone.add_init_script("navigator.geolocation.watchPosition = () => 0; navigator.geolocation.clearWatch = () => {};")
        page = phone.new_page()
        page.on("console", lambda m: m.type == "error" and "ERR_FAILED" not in m.text and errors.append(("app", m.text)))
        page.goto(APP)
        page.screenshot(path=OUT / "01-app-sign-up.png")
        page.fill("#afn", "Test Citizen")
        page.fill("#aem", CITIZEN_EMAIL)
        page.fill("#anid", NID)
        page.fill("#apw", CITIZEN_PW)
        page.fill("#apw2", CITIZEN_PW)
        page.check("#acon")
        page.click("#authform button[type=submit], #authform button.pri")
        expect(page.locator("h1", has_text="MoriSafe")).to_be_visible(timeout=15000)
        expect(page.locator(".hdr small")).to_contain_text("Updated", timeout=15000)
        page.screenshot(path=OUT / "02-app-alerts.png")
        print("PASS 1  citizen signed up (email, NID, password) and reached the Alerts screen")

        page.get_by_role("navigation").get_by_role("button", name="Report a hazard").click()
        page.click("button[data-cat='Flooding']")
        page.click("button[data-a='geo']")
        expect(page.locator(".notice.ok")).to_contain_text("from you", timeout=15000)   # the place is within 500 m of the phone
        page.screenshot(path=OUT / "03-app-report-step1.png")
        page.click("button[data-a='next']")
        page.click("button[data-a='cam']")                                                # step 2: a photo, live from the camera
        page.wait_for_function("(() => { const v = document.querySelector('#cam-video'); return v && v.videoWidth > 0 })()", timeout=15000)
        page.click("button[data-a='takecapture']")
        expect(page.locator(".ph.has")).to_be_visible(timeout=15000)
        page.fill("#rd", DESC)
        page.screenshot(path=OUT / "04-app-report-step2.png")
        page.click("button[data-a='next']")
        page.screenshot(path=OUT / "05-app-report-step3.png")
        page.click("#sendbtn")
        expect(page.locator("h1", has_text="Report received")).to_be_visible(timeout=30000)
        page.screenshot(path=OUT / "06-app-report-received.png")
        print("PASS 1b report sent through the three steps; success shown only after the server saved it")

        page.click("button[data-a='anew']")
        page.get_by_role("navigation").get_by_role("button", name="Alerts").click()
        page.click("button[data-a='refresh']")
        page.wait_for_timeout(800)
        assert DESC not in page.content(), "pending report must not be public"
        print("PASS 1c pending report is not in the public alerts")

        # ---- 2. An administrator reviews it, ticks the six-point checklist and approves it in the dashboard
        desk = browser.new_context(viewport={"width": 1366, "height": 900})
        block_external(desk)
        adm = desk.new_page()
        adm.on("console", lambda m: m.type == "error" and "ERR_FAILED" not in m.text and errors.append(("admin", m.text)))
        adm.goto(ADMIN + "/admin")
        adm.fill("input[type=email]", EMAIL)
        adm.fill("input[type=password]", "wrong-password")
        adm.click("button:has-text('Sign in')")
        expect(adm.get_by_role("alert")).to_contain_text("incorrect")
        adm.fill("input[type=password]", PASSWORD)
        adm.click("button:has-text('Sign in')")
        expect(adm.locator("h1", has_text="Welcome")).to_be_visible()
        adm.fill("input[placeholder='Search reports, places, people']", RUN)
        row = adm.locator("tbody tr").first
        expect(row).to_contain_text(re.compile("pending", re.I))
        expect(row).to_contain_text("Test Citizen")                 # the account that sent it is named for the reviewer
        adm.screenshot(path=OUT / "07-admin-overview.png")
        row.locator("td").last.get_by_role("button").click()
        img = adm.locator("img[alt^='Photo:']").first
        expect(img).to_be_visible()
        adm.wait_for_function("(() => { const i = document.querySelector(\"img[alt^='Photo:']\"); return i && i.complete && i.naturalWidth > 0 })()")
        adm.screenshot(path=OUT / "08-admin-report-detail.png")
        print("PASS 2  admin signed in (wrong password rejected), opened the report and its photo loaded")

        adm.locator("[role=dialog]").get_by_role("button", name="Approve & publish").click()
        review = adm.get_by_role("dialog", name="Review checklist: approve and publish")
        confirm = review.get_by_role("button", name="Approve & publish")
        expect(confirm).to_be_disabled()                       # nothing ticked yet
        boxes = review.locator("input[type=checkbox]")
        assert boxes.count() == 6, "the checklist has six points"
        for i in range(5):
            boxes.nth(i).check()
        expect(confirm).to_be_disabled()                       # five of six is not enough
        boxes.nth(5).check()
        adm.screenshot(path=OUT / "09-admin-checklist.png")
        confirm.click()
        expect(adm.get_by_role("status")).to_contain_text("approved and published")
        expect(adm.locator("[role=dialog]").first).to_contain_text("from pending to approved")
        adm.screenshot(path=OUT / "10-admin-approved.png")
        print("PASS 2b approval needs all six checklist points, was saved, and is recorded in the report history")
        adm.keyboard.press("Escape")
        adm.goto(ADMIN + "/admin/map")
        expect(adm.locator(".leaflet-marker-icon").first).to_be_visible()
        adm.screenshot(path=OUT / "11-admin-map.png")

        # ---- 3. The approved report appears in the citizen's app with its photo
        page.click("button[data-a='refresh']")
        card = page.locator("article.inc", has_text=DESC)
        expect(card).to_be_visible(timeout=10000)
        card.scroll_into_view_if_needed()
        page.wait_for_function("[...document.querySelectorAll('article.inc .thumb img')].some(i => i.complete && i.naturalWidth > 0)")
        page.screenshot(path=OUT / "12-app-alert-published.png")
        card.locator("button[data-a='detail']").click()
        expect(page.locator(".bsheet.detail .hero img")).to_be_visible()
        page.click("button[data-a='seemap']")
        expect(page.locator(".ipin").first).to_be_visible()
        page.screenshot(path=OUT / "13-app-map.png")
        print("PASS 3  approved report shown in Alerts with its photo and on the map")

        page.get_by_role("navigation").get_by_role("button", name="Profile").click()
        expect(page.locator(".card", has_text="Your reports")).to_contain_text("APPROVED")
        page.screenshot(path=OUT / "14-app-profile.png")
        print("PASS 3b the reporter's own account shows the report as approved")

        page.get_by_role("navigation").get_by_role("button", name="Contacts").click()
        expect(page.locator("a[href='tel:114']")).to_contain_text("SAMU")
        browser.close()

    # the deliberate wrong-password attempt makes the browser log one 401; anything else is a failure
    first_401 = next((e for e in errors if e[0] == "admin" and "401" in e[1]), None)
    if first_401:
        errors.remove(first_401)
    if errors:
        print("Console errors:", *errors, sep="\n  ")
        sys.exit(1)
    print("All end-to-end checks passed. Screenshots in", OUT)


if __name__ == "__main__":
    main()
