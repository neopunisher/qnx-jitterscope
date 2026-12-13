# /// script
# dependencies = ["playwright"]
# ///
"""record_html.py - screen-record jitterscope HTML reports with scripted interaction (Playwright).
usage: uv run video/tools/record_html.py REPORT.html OUT_DIR SCRIPT(inv|mfx)"""
import glob, os, sys, shutil
from playwright.sync_api import sync_playwright

html, outdir, which = sys.argv[1], sys.argv[2], sys.argv[3]
exe = (glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome")) or [None])[0]
os.makedirs(outdir, exist_ok=True)
with sync_playwright() as p:
    b = p.chromium.launch(executable_path=exe)
    ctx = b.new_context(viewport={"width": 1920, "height": 1080}, device_scale_factor=1,
                        record_video_dir=outdir, record_video_size={"width": 1920, "height": 1080})
    pg = ctx.new_page()
    pg.goto("file://" + os.path.abspath(html))
    # 125% page zoom so the text is readable in a 1080p video
    pg.evaluate("document.body.style.zoom = '1.25'; window.dispatchEvent(new Event('resize'))")
    pg.wait_for_timeout(1200)
    if which == "inv":
        pg.wait_for_timeout(3500)                      # worst miss selected and zoomed
        pg.click("#fit"); pg.wait_for_timeout(2500)    # whole 4 s trace
        tl = pg.locator("#tl").bounding_box()
        x, y = tl["x"] + tl["width"] * 0.45, tl["y"] + 60
        pg.mouse.move(x, y)
        for _ in range(14):                            # zoom into the middle of the trace
            pg.mouse.wheel(0, -260); pg.wait_for_timeout(120)
        pg.wait_for_timeout(1500)
        pg.locator(".miss").nth(1).click(); pg.wait_for_timeout(3500)
        pg.wait_for_timeout(2000)
        pg.mouse.wheel(0, 0)
        pg.evaluate("window.scrollTo({top: 520, behavior: 'smooth'})"); pg.wait_for_timeout(3000)
        pg.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})"); pg.wait_for_timeout(1500)
    else:
        pg.wait_for_timeout(5000)
        pg.wait_for_timeout(2000)
    path = pg.video.path()
    ctx.close(); b.close()
    shutil.move(path, os.path.join(outdir, which + ".webm"))
