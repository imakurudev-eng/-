"""Profile a staged site using an offline race-records archive and Chromium.

Run the same script against both builds. CDP heap plus backing storage is
not total browser memory. Nodes include hidden and detached documents.
"""
import argparse
import functools
import hashlib
import http.server
import json
import os
from pathlib import Path
import threading
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def measure(cdp):
    cdp.send("HeapProfiler.collectGarbage")
    heap = cdp.send("Runtime.getHeapUsage")
    return {
        "js_mib": round((heap["usedSize"] + heap["backingStorageSize"]) / 2**20, 3),
        "nodes": cdp.send("Memory.getDOMCounters")["nodes"],
    }


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def venues(page, cdp, url, args):
    # Expose only readiness to the harness. Do not issue extra data requests.
    code = (args.site / "boatrace/app.js").read_text()
    code += "\nwindow.ready=()=>!!MODEL && venues.has(appState.jcd);"
    page.route("**/app.js?*", lambda r: r.fulfill(body=code, content_type="text/javascript"))
    page.goto(url)
    page.wait_for_function("window.ready?.()")
    stats = {"initial": measure(cdp)}
    displays = []
    for number in range(1, 25):
        page.select_option("#stadium-select", f"{number:02d}")
        page.wait_for_function('window.ready() && document.querySelector("#predict-venue-status").hidden')
        displays.append(page.locator("#view-predict").inner_text())
    stats["after_24"] = measure(cdp)
    page.context.set_offline(True)
    for number in (1, 2, 24):
        page.select_option("#stadium-select", f"{number:02d}")
        page.wait_for_function('window.ready() && document.querySelector("#predict-venue-status").hidden')
        assert displays[number-1] == page.locator("#view-predict").inner_text()
    stats["display"] = digest(displays)
    return stats


def records(page, cdp, url, args, app):
    def archive(route):
        name = Path(urlsplit(route.request.url).path).name
        route.fulfill(path=args.records / app / name, headers={"Access-Control-Allow-Origin": "*"})

    page.route("https://raw.githubusercontent.com/**", archive)
    page.goto(url + "forecast-records.html?app=" + app)
    page.select_option("#records-period", "all")
    if app == "jra":
        page.select_option("#records-mode", "reference")
    page.select_option("#records-day", args.day)
    page.wait_for_selector("details.race")
    stats = {"loaded": measure(cdp)}
    for state in ("open", "closed", "reopened", "closed_again"):
        opened = not state.startswith("closed")
        page.evaluate("""v => document.querySelectorAll('details.race').forEach(d => d.open = v)""", opened)
        # Wait until all queued toggle events have run, including builds
        # which retain the closed rows instead of removing them.
        page.evaluate("""() => new Promise(resolve => {
          const d = document.createElement("details");
          d.ontoggle = () => resolve(true);
          d.open = true;
        })""")
        # Let layout and painting release the previous frame's DOM references.
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        if opened:
            assert page.locator(".race-info").count() == page.locator("details.race").count() > 0
            text = digest(page.locator("#records-detail").inner_text())
            assert stats.setdefault("display", text) == text
        stats[state] = measure(cdp)
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--records", type=Path, required=True)
    parser.add_argument("--day", default="2026-12-20")
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(args.site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/boatrace/"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("BOAT_CHROMIUM", "/usr/bin/chromium"))
        for case in ("venues", "boatrace", "jra"):
            page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, timezone_id="Asia/Tokyo")
            page.set_default_timeout(12000)
            errors = []
            page.on("pageerror", lambda e: errors.append(e.message))
            page.route("https://**", lambda r: r.abort())
            cdp = page.context.new_cdp_session(page)
            result = venues(page, cdp, url, args) if case == "venues" else records(page, cdp, url, args, case)
            assert not errors, errors
            print(json.dumps({case: result}), flush=True)
            page.close()
        browser.close()
    server.shutdown()


if __name__ == "__main__":
    main()
