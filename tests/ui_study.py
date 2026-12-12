"""Screenshots of the Study view (Council tab) on a running hub: each guide's window, desktop and phone, dark and light.

Run on the box: python3 tests/ui_study.py http://127.0.0.1:<port> <token> <study id>
Writes web/_shots/study_*.jpg (the hub serves them at /_shots/ through the tunnel).
"""

import os
import sys

from playwright.sync_api import sync_playwright

base, token, sid = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3]
out = os.path.join(os.path.dirname(__file__), "..", "web", "_shots")
os.makedirs(out, exist_ok=True)


def shot(page, name):
    page.wait_for_timeout(900)
    page.screenshot(path=os.path.join(out, f"study_{name}.jpg"), type="jpeg", quality=72)
    print("shot", name, flush=True)


def tour(page, hue, steps=0):
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    page.locator(f'.st-card[data-hue="{hue}"] .st-card-go').click()
    page.wait_for_timeout(700)
    for _ in range(steps):
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(500)


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for theme in ("dark", "light"):
        for w, hgt, tag in ((1440, 900, "desk"), (390, 844, "phone")):
            if theme == "light" and tag == "phone":
                continue
            ctx = browser.new_context(viewport={"width": w, "height": hgt}, device_scale_factor=1)
            ctx.add_init_script(f"localStorage.setItem('sabha.study', '{sid}'); localStorage.setItem('sabha.mode', 'council');"
                                f"localStorage.setItem('sabha.theme', '{theme}');")
            page = ctx.new_page()
            page.goto(f"{base}/#/council&token={token}")
            page.wait_for_selector(".st-card .st-card-go", timeout=30000)
            page.wait_for_selector(".st-p", timeout=30000)
            pre = f"{tag}_{theme}"
            shot(page, f"{pre}_open")
            tour(page, "sky", 0)
            shot(page, f"{pre}_atlas1")
            if theme == "light":
                ctx.close()
                continue
            for _ in range(2):
                page.keyboard.press("ArrowRight")
                page.wait_for_timeout(500)
            shot(page, f"{pre}_atlas3")
            tour(page, "mint", 1)
            shot(page, f"{pre}_vernier2")
            tour(page, "sun", 0)
            page.wait_for_selector(".st-lantern .st-md", timeout=120000)
            shot(page, f"{pre}_lantern1")
            page.keyboard.press("ArrowRight")
            page.wait_for_selector(".st-lantern .st-md", timeout=120000)
            shot(page, f"{pre}_lantern2")
            tour(page, "rose", 1)
            shot(page, f"{pre}_horizon2")
            if tag == "desk":  # the stop dots are hidden on phones (Back / Next only)
                page.locator(".st-dot").last.click()
                shot(page, f"{pre}_horizon_last")
            if tag == "desk":
                page.keyboard.press("Escape")
                page.get_by_title("Read a new paper").click()
                shot(page, f"{pre}_hero")
            ctx.close()
    browser.close()
print("UI_DONE")
