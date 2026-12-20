"""Mobile display regressions against the staged BOATRATE site and fixed public race inputs."""

import argparse
from datetime import datetime
import gzip
import json
import os
from urllib.parse import urlsplit
from pathlib import Path
from playwright.sync_api import sync_playwright
import functools, http.server, threading

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--site", type=Path, required=True)
parser.add_argument(
    "--race-json",
    type=Path,
    required=True,
    help="Pinned archive from verify_boat_real_parity.py",
)
parser.add_argument("--width", type=int, choices=(320, 390), default=390)
args = parser.parse_args()
root = args.site
raw = json.loads(args.race_json.read_bytes())
race = raw["programs"]["stadiums"]["2"]["races"]["8"]
preview = race["preview"]["racers"]
preview["1"]["course_number"], preview["2"]["course_number"] = 2, 1
race["result"] = None


class Server(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


srv = http.server.ThreadingHTTPServer(
    ("127.0.0.1", 0), functools.partial(Server, directory=str(root))
)
threading.Thread(target=srv.serve_forever, daemon=True).start()
with sync_playwright() as pw:
    b = pw.chromium.launch(
        executable_path=os.environ.get("BOAT_CHROMIUM", "/usr/bin/chromium"),
        args=["--no-sandbox"],
    )
    p = b.new_page(
        viewport={"width": args.width, "height": 844},
        timezone_id="Asia/Tokyo",
        is_mobile=True,
        ignore_https_errors=True,
    )
    p.set_default_timeout(12000)
    p.clock.install(time=datetime.fromisoformat("2026-12-20T14:40:00+09:00"))
    errors = []
    requests = []
    p.on("request", lambda request: requests.append(request.url))
    analytics_names = ("model_eval.json", "eval_history.json")
    analytics_requests = lambda: [url for url in requests
                                  if urlsplit(url).path.endswith(analytics_names)]
    p.on("pageerror", lambda e: errors.append(str(e)))
    stage = root / "boatrace"
    token = "8adfc51e9b2adab9b38be9ebf2a8e752b84a20ed"
    p.route(
        "**/branches/gh-pages*",
        lambda r: r.fulfill(
            json={
                "commit": {
                    "sha": token,
                    "commit": {"committer": {"date": "2026-12-20T04:42:00Z"}},
                }
            },
            headers={"access-control-allow-origin": "*"},
        ),
    )
    p.route(
        "**/boatraceopenapi/api/*/docs/v1/**",
        lambda r: r.fulfill(json=raw, headers={"access-control-allow-origin": "*"}),
    )
    app = (
        (stage / "app.js")
        .read_text()
        .replace(
            "const withoutExhibition = slots.map",
            "window.boatParitySlots = slots; const withoutExhibition = slots.map",
        )
    )
    p.route(
        "**/app.js?*", lambda r: r.fulfill(body=app, content_type="text/javascript")
    )
    p.goto(
        f"http://127.0.0.1:{srv.server_port}/boatrace/?test=1#compare",
        wait_until="domcontentloaded",
    )
    p.locator("#today-venue").select_option("02")
    p.locator("#today-race-buttons button").nth(7).click()
    p.wait_for_selector("#preview-mode-btn")
    assert p.locator("#preview-mode-btn").get_attribute("aria-pressed") == "true"
    assert "直前" in p.locator("#race-model-mode").inner_text()
    assert not analytics_requests()
    local_paths = {urlsplit(url).path for url in requests if urlsplit(url).hostname == "127.0.0.1"}
    initial_bytes = 0
    for path in local_paths:
        asset = root / path.lstrip("/")
        if asset.is_dir():
            asset /= "index.html"
        if asset.is_file():
            initial_bytes += len(gzip.compress(asset.read_bytes(), mtime=0))
    print(f"Owned assets through selected race: {initial_bytes / 1024:.1f} KiB gzip")
    assert initial_bytes <= 722 * 1024, f"Initial transfer {initial_bytes / 1024:.1f} KiB exceeds 722 KiB target"
    assert not any(urlsplit(u).path.endswith(("boatrace_data.json", "racer_features.json")) for u in requests)
    assert not p.locator("#race-editor").get_attribute("open")
    assert p.locator("#race-forecast-summary").evaluate(
        "(n)=>n.compareDocumentPosition(document.getElementById('race-editor')) & 4"
    )
    p.locator("#preview-mode-btn").click()
    assert "出走表" in p.locator("#race-model-mode").inner_text()
    p.locator("#preview-mode-btn").click()
    p.locator("#race-editor > summary").click()
    p.locator("#apply-api-course-btn").click()
    expected = [2, 1, 3, 4, 5, 6]
    assert p.evaluate("boatParitySlots.map(s => s[1])") == list(range(1, 7))
    assert p.evaluate("boatParitySlots.map(s => s[11][0])") == expected
    assert p.locator('[data-slot="course"]').first.input_value() == "2"
    odds = p.locator("#race-table-wrap [data-ev-key]").first
    odds.fill("3.7")
    odds_key = odds.get_attribute("data-ev-key")
    p.locator("#clear-exh-btn").click()
    token = "f" * 40
    preview["2"]["exhibition_time"] += 0.01
    p.clock.fast_forward(181_000)
    p.wait_for_function(
        """document.getElementById("today-freshness").textContent.includes("14:43")"""
    )
    assert p.locator("#quick-exh-1").input_value() == ""
    assert p.locator(f'[data-ev-key="{odds_key}"]').first.input_value() == "3.7"
    assert p.locator("#data-reload-warning").is_hidden()
    p.locator("#today-race-buttons button").nth(8).click()
    p.locator("#today-race-buttons button").nth(7).click()
    assert p.locator(f'[data-ev-key="{odds_key}"]').first.input_value() == "3.7"
    p.reload(wait_until="domcontentloaded")
    p.locator("#today-venue").select_option("02")
    p.locator("#today-race-buttons button").nth(7).click()
    assert p.locator(f'[data-ev-key="{odds_key}"]').first.input_value() == "3.7"
    assert not analytics_requests()
    p.locator("#race-detail-mode").click()
    assert p.locator("#view-race").evaluate("(n) => n.classList.contains('simple-race')")
    p.locator("#race-detail-mode").click()
    p.locator("#all-tickets-btn").click()
    assert p.locator("#race-trifecta-grid .combo-item").count() == 120
    p.locator("#all-tickets-btn").click()
    with p.expect_response(lambda r: urlsplit(r.url).path.endswith("model_eval.json")), \
         p.expect_response(lambda r: urlsplit(r.url).path.endswith("eval_history.json")):
        p.locator("#nav-analytics").click()
    assert len(analytics_requests()) == 2
    p.locator('[data-view="race"]').click()
    width, height = p.evaluate(
        "[document.documentElement.scrollWidth,document.querySelector('.site-header').getBoundingClientRect().height]"
    )
    print("mobile width and header", width, height)
    assert width <= args.width and height <= 110
    p.route(
        "**/generation/*/racer_features*.json",
        lambda r: r.fulfill(json={"as_of": "2000-01-01"}),
    )
    p.reload(wait_until="domcontentloaded")
    p.locator("#nav-race").click()
    p.wait_for_selector("#data-reload-warning")
    print("bundle warning visible")
    p.clock.set_system_time(datetime.fromisoformat("2026-12-21T00:01:00+09:00"))
    p.evaluate("window.dispatchEvent(new Event('online'))")
    assert p.locator("#today-date").input_value() == "2026-12-21"
    print("JST rollover", p.locator("#today-date").input_value(), "errors", errors)
    assert not errors
    b.close()
