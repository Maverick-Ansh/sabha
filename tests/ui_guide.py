"""The guide in a real browser (Playwright): orb, port, predicted questions, the walkthrough (spotlight, arrow, card,
an answer on the card), the map, a "take me to" question, a follow-up and asking about selected words. Writes <out>/g_<theme>_N_*.jpg and logs
timings and console errors. Needs a hub with a report and ready models; easiest with --no-auth on a test port.
Run: python tests/ui_guide.py http://127.0.0.1:8791 dark web/_shots
"""
import asyncio, sys, time
from playwright.async_api import async_playwright
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8791"
THEME = sys.argv[2] if len(sys.argv) > 2 else "dark"
OUT = (sys.argv[3] if len(sys.argv) > 3 else "web/_shots") + "/g_" + THEME + "_"
T0 = time.time()
def log(*a): print(f"[{time.time()-T0:6.1f}s]", *a, flush=True)
async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        ctx = await b.new_context(viewport={"width": 1440, "height": 900})
        await ctx.add_init_script(f"try {{ localStorage.setItem('sabha.theme', '{THEME}'); localStorage.removeItem('sabha.guide') }} catch (e) {{}}")
        page = await ctx.new_page()
        page.on("console", lambda m: log("CONSOLE", m.type, m.text[:220]) if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: log("PAGEERROR", str(e)[:400]))
        shot = lambda n: page.screenshot(path=OUT + n + ".jpg", type="jpeg", quality=82)
        await page.goto(BASE + "/#/research/report"); await page.wait_for_timeout(9000)
        log("orb visible:", await page.locator(".gd-orb").is_visible()); await shot("1_orb")
        await page.click(".gd-orb"); await page.wait_for_timeout(1500); await shot("2_port")
        await page.mouse.wheel(0, 900); await page.wait_for_timeout(9000)
        log("on screen:", await page.locator(".gd-now-l").inner_text(), "| chips:", await page.locator(".gd-sug .gd-chip").count()); await shot("3_suggest")
        await page.click(".gd-head .gd-hbtn >> nth=0"); t = time.time()
        await page.wait_for_selector(".gd-card:not([hidden])", timeout=200000); log("tour card after", round(time.time() - t, 1), "s")
        await page.wait_for_timeout(2600); await shot("4_tour1")
        log("marks on page:", await page.locator(".gd-hls i").count(), "| stops:", await page.locator(".gd-dot").count())
        await page.click(".gd-card button:has-text('Next')"); await page.wait_for_timeout(2600); await shot("5_tour2")
        chip = page.locator(".gd-card-ask .gd-chip").first
        if await chip.count():
            q = await chip.inner_text(); await chip.click(); t = time.time()
            await page.wait_for_function("() => { const a = document.querySelector('.gd-card-ans'); return a && !a.querySelector('.gd-thinking') && a.textContent.length > 40 }", timeout=200000)
            log("card answer after", round(time.time() - t, 1), "s for:", q)
            await page.wait_for_timeout(800); await shot("6_card_answer")
        await page.keyboard.press("Escape"); await page.wait_for_timeout(700)
        log("tour ended, reader still open:", await page.locator(".rp.open").count())
        await page.click(".gd-hbtn:has-text('Map')"); await page.wait_for_timeout(1200); await shot("7_map")
        await page.click(".gd-hbtn:has-text('Map')"); await page.wait_for_timeout(400)
        await page.fill(".gd-input", "Take me to the part about what is still open"); await page.keyboard.press("Enter"); t = time.time()
        await page.wait_for_function("() => { const m = [...document.querySelectorAll('.gd-msg.ai')].pop(); return m && !m.querySelector('.gd-thinking') && m.textContent.length > 40 }", timeout=200000)
        log("goto answer after", round(time.time() - t, 1), "s; went:", await page.locator(".gd-went").count())
        await page.wait_for_timeout(1500); await shot("8_goto")
        await page.fill(".gd-input", "What does this mean for me in plain words?"); await page.keyboard.press("Enter"); t = time.time()
        await page.wait_for_function("() => { const m = [...document.querySelectorAll('.gd-msg.ai')].pop(); return m && !m.querySelector('.gd-thinking') && m.textContent.length > 40 }", timeout=200000)
        log("followup answer after", round(time.time() - t, 1), "s; cites:", await page.locator(".gd-cite").count())
        await page.wait_for_timeout(800); await shot("9_followup")
        # select words on the page: the pill offers to explain them
        ok = await page.evaluate(r'''() => {
          const el = [...document.querySelectorAll('.rp-md [data-g]')].find((e) => { const r = e.getBoundingClientRect();
            return r.top > 120 && r.bottom < innerHeight - 120 && r.right < innerWidth - 460 && e.textContent.trim().length > 80; });
          if (!el) return false;
          const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); let n;
          while ((n = w.nextNode()) && n.data.trim().length < 40) {}
          if (!n) return false;
          const i = n.data.search(/\S/), r = document.createRange();
          r.setStart(n, i); r.setEnd(n, Math.min(n.data.length, i + 48));
          const s = getSelection(); s.removeAllRanges(); s.addRange(r);
          document.querySelector('.rp-scroll').dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
          return true; }''')
        await page.wait_for_timeout(500)
        log("selection made:", ok, "| pill visible:", await page.locator(".gd-selask").is_visible())
        await shot("10_select")
        if await page.locator(".gd-selask").is_visible():
            await page.click(".gd-selask"); t = time.time()
            await page.wait_for_function("() => { const m = [...document.querySelectorAll('.gd-msg.ai')].pop(); return m && !m.querySelector('.gd-thinking') && m.textContent.length > 40 }", timeout=200000)
            log("selection answer after", round(time.time() - t, 1), "s")
            await page.wait_for_timeout(800); await shot("11_select_answer")
        await b.close()
asyncio.run(main())
