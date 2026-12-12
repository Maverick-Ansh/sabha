"""Screenshots and checks of the Code tab on a running hub: the GitHub picker, the repo code view, Overview,
Relations, and SeeEverything (fit, zoom, Ask the map, trace a block, the Files view), plus the two header moves
(Sabha goes to Watch; pressing the current tab scrolls it to the top).

Run on the box: python3 tests/ui_codex.py http://127.0.0.1:<port> <token> <job id> [repo link] [question]
Writes web/_shots/codex_*.jpg (the hub serves them at /_shots/ through the tunnel).
"""

import os
import sys

from playwright.sync_api import sync_playwright

base, token, cid = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3]
repo = sys.argv[4] if len(sys.argv) > 4 else "https://github.com/karpathy/nanoGPT"
question = sys.argv[5] if len(sys.argv) > 5 else "which part controls the GPU?"
out = os.path.join(os.path.dirname(__file__), "..", "web", "_shots")
os.makedirs(out, exist_ok=True)
FAILS = []


def shot(page, name, wait=900):
    page.wait_for_timeout(wait)
    page.screenshot(path=os.path.join(out, f"codex_{name}.jpg"), type="jpeg", quality=72)
    print("shot", name, flush=True)


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""), flush=True)
    if not ok:
        FAILS.append(name)


def tab(page, label):
    page.locator(".cx-tab", has_text=label).first.click()
    page.wait_for_timeout(500)


def open_job(page):
    page.wait_for_selector(".cx-job-chip", timeout=30000)
    chip = page.locator(".cx-job-chip.active")
    page.wait_for_selector(".cx-agents", timeout=30000)
    return chip


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    errors = []
    for theme, (w, hgt, tag) in (("dark", (1440, 900, "desk")), ("dark", (390, 844, "phone")), ("light", (1440, 900, "desk"))):
        ctx = browser.new_context(viewport={"width": w, "height": hgt}, device_scale_factor=1)
        ctx.add_init_script(f"localStorage.setItem('sabha.mode', 'codex'); localStorage.setItem('sabha.theme', '{theme}');"
                            f"localStorage.setItem('sabha.codex.source', '\"github\"'); localStorage.setItem('sabha.codex.job', '\"{cid}\"');")
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"{base}/#/codex&token={token}")
        pre = f"{tag}_{theme}"
        page.wait_for_selector(".cx-gh-in", timeout=30000)
        open_job(page)
        if theme == "dark":
            # the picker
            page.fill(".cx-gh-in", repo)
            page.click("text=Open repo")
            page.wait_for_selector(".cx-pick .cx-row", timeout=120000)
            n_rows = page.locator(".cx-pick .cx-row").count()
            check(f"{pre}: picker lists files", n_rows > 3, str(n_rows))
            page.locator(".cx-pick").scroll_into_view_if_needed()
            shot(page, f"{pre}_picker")
            if tag == "desk":
                first = page.locator(".cx-row.file").first
                first.locator(".cx-mode-b", has_text="Lines").click()
                check(f"{pre}: a file switches to Lines", "lines" in (page.locator(".cx-row.file").first.get_attribute("class") or ""))
                page.locator(".cx-chip-b", has_text="Suggested").click()
        # the job under test
        page.locator(f'.cx-job-chip[data-id="{cid}"]').click()
        page.wait_for_selector(".cx-agents", timeout=30000)
        tab(page, "Code")
        page.wait_for_selector(".cx-loc", timeout=30000)
        page.locator(".cx-toolbar").scroll_into_view_if_needed()
        shot(page, f"{pre}_code")
        tri = page.locator(".cx-tri:not(.pending)").first
        if tri.count():
            tri.click()
            page.wait_for_timeout(300)
            check(f"{pre}: a line opens its explanation", page.locator(".cx-loc-drawer").count() >= 1)
            shot(page, f"{pre}_line")
        if theme == "dark" and tag == "desk":
            tab(page, "Overview")
            shot(page, f"{pre}_overview")
            tab(page, "Relations")
            shot(page, f"{pre}_relations")
        tab(page, "SeeEverything")
        page.wait_for_selector(".se-canvas", timeout=30000)
        page.locator(".cx-toolbar").scroll_into_view_if_needed()
        shot(page, f"{pre}_see_fit", 1500)
        box = page.locator(".se-canvas").bounding_box()
        cx, cy = box["x"] + box["width"] * 0.45, box["y"] + box["height"] * 0.5
        if tag == "desk":
            page.mouse.move(cx, cy)
            for _ in range(4):
                page.mouse.wheel(0, -240)
                page.wait_for_timeout(120)
            shot(page, f"{pre}_see_zoom", 1200)
            page.click(".se-ic.wide")
            page.wait_for_timeout(800)
        page.fill(".se-ask-in", question)
        page.press(".se-ask-in", "Enter")
        try:
            page.wait_for_selector(".se-insp .se-chip.hit", timeout=180000)
            check(f"{pre}: ask the map answers", True)
        except Exception as e:  # noqa: BLE001
            check(f"{pre}: ask the map answers", False, str(e)[:120])
        shot(page, f"{pre}_see_ask", 1400)
        hit = page.locator(".se-insp .se-chip.hit").first
        if hit.count():
            hit.click()
            shot(page, f"{pre}_see_trace", 1400)
            check(f"{pre}: tracing shows the block", page.locator(".se-insp h3").count() == 1)
        if tag == "desk":
            page.click(".se-seg-b:has-text('Files')")
            shot(page, f"{pre}_see_files", 1600)
            page.keyboard.press("Escape")
            for _ in range(3):
                page.click(".se-zoom .se-ic >> nth=0")
                page.wait_for_timeout(250)
            shot(page, f"{pre}_see_far", 1400)
            page.click(".se-seg-b:has-text('Systems')")
            page.wait_for_timeout(300)
            for _ in range(2):
                page.click(".se-zoom .se-ic >> nth=0")
                page.wait_for_timeout(250)
            shot(page, f"{pre}_see_far_systems", 1400)
        if theme == "dark" and tag == "desk":
            # header moves: the Code tab, scrolled down, pressed again goes back to the top; Sabha goes to Watch
            tab(page, "Code")
            page.evaluate("document.querySelector('.cx-view').scrollTo(0, 2000)")
            page.wait_for_timeout(300)
            before = page.evaluate("document.querySelector('.cx-view').scrollTop")
            page.locator(".tb-center button", has_text="Code").first.click()
            page.wait_for_timeout(1200)
            after = page.evaluate("document.querySelector('.cx-view').scrollTop")
            check("header: pressing Code again scrolls to the top", before > 200 and after < 5, f"{before} -> {after}")
            page.click(".wordmark .wm-text")
            page.wait_for_timeout(600)
            check("header: Sabha goes to Watch", page.evaluate("location.hash").startswith("#/watch"), page.evaluate("location.hash"))
        ctx.close()
    browser.close()
    check("no page errors", not errors, "; ".join(errors)[:400])
print("UI_DONE", "ALL PASSED" if not FAILS else f"{len(FAILS)} FAILED: {', '.join(FAILS)}")
