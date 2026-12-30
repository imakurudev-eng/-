"""Mobile display regressions against the staged BOATRATE site and fixed public race inputs."""

import argparse
from datetime import datetime
import gzip
import json
import os
import re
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
    today_meta = json.loads((stage / "data/today_races.json").read_bytes())
    today_day = today_meta["date"]
    if today_day == "2026-12-20":
        local_paths = {urlsplit(url).path for url in requests if urlsplit(url).hostname == "127.0.0.1"}
        initial_bytes = 0
        for path in local_paths:
            asset = root / path.lstrip("/")
            if asset.is_dir():
                asset /= "index.html"
            if asset.is_file():
                initial_bytes += len(gzip.compress(asset.read_bytes(), mtime=0))
        print(f"Owned assets through selected race (2026-12-20): {initial_bytes / 1024:.1f} KiB gzip")
        assert initial_bytes <= 722 * 1024, f"Initial transfer {initial_bytes / 1024:.1f} KiB exceeds 722 KiB target"
        assert not any(urlsplit(u).path.endswith(("boatrace_data.json", "racer_features.json")) for u in requests)
    assert not p.locator("#race-editor").get_attribute("open")
    assert p.locator("#race-table-wrap .boat-mini-meta").count() == 6
    meta_txt = p.locator("#race-table-wrap .boat-mini-meta").first.text_content() or ""
    assert "展" in meta_txt and "ST" in meta_txt, meta_txt
    assert p.locator("#race-result-review").evaluate(
        "(n)=>n.compareDocumentPosition(document.getElementById('race-forecast-summary')) & 4"
    )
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
    # The daily correction is used, and its check shown, only while its form state ends with the published results.
    corrected = len({json.loads((stage / f"data/{name}.json").read_bytes())["as_of"] for name in ("form_state", "racer_features")}) == 1
    p.wait_for_function("document.querySelectorAll('#eval-table-wrap tbody tr').length > 0")
    assert p.locator("#refine-eval tbody tr").count() == (2 if corrected else 0)
    assert p.evaluate("document.documentElement.scrollWidth") <= args.width
    p.locator('[data-view="race"]').click()
    width, height = p.evaluate(
        "[document.documentElement.scrollWidth,document.querySelector('.site-header').getBoundingClientRect().height]"
    )
    print("mobile width and header", width, height)
    squeezed = p.evaluate("""() => {
        document.getElementById("race-slots").closest("details")?.setAttribute("open", "");
        const lines = node => { const r = document.createRange(); r.selectNodeContents(node); return r.getClientRects().length; };
        return [...document.querySelectorAll("#race-slots .slot-mini-field")].filter(field => {
            const input = field.querySelector("input");
            if (input) input.value = "100.00";
            return lines(field.querySelector("span")) !== 1 || (input && input.scrollWidth > input.clientWidth);
        }).map(field => field.textContent.trim().slice(0, 8));
    }""")
    assert not squeezed, f"labels or values of the racer fields do not fit: {squeezed}"
    assert not p.locator(".nav-btn:not([role=tab])").count(), "a button that is no tab loses its colour with every tab change"
    assert width <= args.width and height <= 110
    p.route(
        "**/generation/*/racer_features*.json",
        lambda r: r.fulfill(json={"as_of": "2000-01-01"}),
    )
    p.reload(wait_until="domcontentloaded")
    p.locator("#nav-race").click()
    p.wait_for_selector("#data-reload-warning")
    assert "停止" in p.locator("#race-model-mode").inner_text() or "エラー" in p.locator("#race-model-mode").inner_text()
    print("bundle warning visible and incomplete race prediction halted")
    p.clock.set_system_time(datetime.fromisoformat("2026-12-21T00:01:00+09:00"))
    p.evaluate("window.dispatchEvent(new Event('online'))")
    assert p.locator("#today-date").input_value() == "2026-12-21"
    print("JST rollover", p.locator("#today-date").input_value(), "errors", errors)
    assert not errors

    def owned_gzip_bytes(req_urls):
        paths = {urlsplit(u).path for u in req_urls if urlsplit(u).hostname == "127.0.0.1"}
        total = 0
        for path in paths:
            asset = root / path.lstrip("/")
            if asset.is_dir():
                asset /= "index.html"
            if asset.is_file():
                total += len(gzip.compress(asset.read_bytes(), mtime=0))
        return total

    # 0. #compare startup on staged today_races.json date: must stay <= 722 KiB and NOT fetch full roster.
    p_cmp = b.new_page(
        viewport={"width": args.width, "height": 844},
        timezone_id="Asia/Tokyo",
        is_mobile=True,
        ignore_https_errors=True,
    )
    p_cmp.set_default_timeout(12000)
    p_cmp.clock.install(time=datetime.fromisoformat(f"{today_day}T10:00:00+09:00"))
    cmp_errors = []
    cmp_requests = []
    p_cmp.on("pageerror", lambda e: cmp_errors.append(str(e)))
    p_cmp.on("request", lambda r: cmp_requests.append(r.url))
    first_venue = sorted(today_meta["venues"])[0]
    first_race = today_meta["venues"][first_venue][0]
    mock_odds_feed = {
        "date": today_day,
        "updated_at": f"{today_day}T09:56:05+09:00",
        "target_lead_sec": 240,
        "races": {
            f"{first_venue}-{first_race[0]}": {
                "venue": first_venue,
                "number": first_race[0],
                "ids": [b[1] for b in first_race[3]],
                "deadline": first_race[1],
                "odds_updated": "09:56",
                "fetched_at": f"{today_day}T09:56:05+09:00",
                "lead_sec": 235,
                "scratched": [],
                "trifecta": [round(12.0 + i * 2.5, 1) for i in range(120)],
                "quinella": [round(3.2 + i * 2.0, 1) for i in range(15)],
            }
        },
    }
    p_cmp.route(re.compile(r"^https://"), lambda r: (
        r.fulfill(json=mock_odds_feed, headers={"access-control-allow-origin": "*"})
        if r.request.url.endswith("/odds.json")
        else r.abort("failed")
    ))
    p_cmp.goto(f"http://127.0.0.1:{srv.server_port}/boatrace/#compare", wait_until="domcontentloaded")
    p_cmp.locator("#today-venue").select_option(first_venue)
    p_cmp.locator("#today-race-buttons button").first.click()
    p_cmp.wait_for_selector("#race-trifecta-grid .combo-item")
    p_cmp.wait_for_selector("#ev-top10-grid .ev-top10-item")
    p_cmp.wait_for_selector("#ev-quinella-grid .ev-quinella-item")
    assert p_cmp.locator("#ev-top10-grid .ev-top10-item").count() == 10
    ev_vals = p_cmp.evaluate(
        "Array.from(document.querySelectorAll('#ev-top10-grid .ev-val-strong')).map(n => parseFloat(n.textContent.replace('EV ', '')))"
    )
    assert len(ev_vals) == 10 and all(ev_vals[i] >= ev_vals[i + 1] for i in range(9)), f"EV not sorted desc: {ev_vals}"
    q_ev_vals = p_cmp.evaluate(
        "Array.from(document.querySelectorAll('#ev-quinella-grid .ev-val-strong')).map(n => parseFloat(n.textContent.replace('EV ', '')))"
    )
    assert len(q_ev_vals) >= 1 and all(q_ev_vals[i] >= q_ev_vals[i + 1] for i in range(len(q_ev_vals) - 1)), f"Quinella EV not sorted desc: {q_ev_vals}"
    if p_cmp.locator("#ev-quinella-toggle-btn").is_visible():
        p_cmp.locator("#ev-quinella-toggle-btn").click()
        assert p_cmp.locator("#ev-quinella-grid .ev-quinella-item").count() == 15
    mode = p_cmp.locator("#race-model-mode").inner_text()
    assert mode.startswith("v") and mode.endswith("出走表モード") and ("＋調子補正" in mode) == corrected, mode
    board = json.loads((stage / "data/program_scores.json").read_bytes())
    assert ("＋長期" in mode) == bool(corrected and board.get("long_model")), mode
    if bool(board.get("refine_sha256")) != corrected:
        assert "片方だけ" in p_cmp.locator("#board-alert").text_content()
    # The odds cover both pools: every view shows the same EV, from the corrected chance and the expected payout.
    p_cmp.locator("#all-tickets-btn").click()
    views = p_cmp.evaluate(r"""() => {
        const ev = text => text.match(/EV ([0-9.]+)/)[1];
        const cell = code => document.querySelector(`#race-trifecta-grid [data-ev-key="${code}"]`).closest("label").querySelector("output").textContent;
        const text = selector => document.querySelector(selector).textContent;
        return {
            top: [...document.querySelectorAll("#ev-top10-grid .ev-top10-item")].map(n => [n.textContent, cell(n.querySelector(".ev-top10-code").textContent)])
                .map(([item, ticket]) => [ev(item) === ev(ticket), /補正確率.*確定見込/s.test(item), ticket]),
            pairs: [...document.querySelectorAll("#ev-quinella-grid .ev-quinella-item")].every(n => n.textContent.includes("確定見込")),
            plus: [document.querySelectorAll("#race-trifecta-grid .has-value").length,
                Number(text('[data-ev-filter="plus"]').match(/\((\d+)\)/)?.[1] ?? 0), Number(text("#ev-top10-status").match(/EV≥1.00: (\d+)/)[1])],
        };
    }""")
    assert all(same and labelled and re.fullmatch(r"EV [0-9.]+（補正[0-9.]+%×[0-9.]+倍）", ticket) for same, labelled, ticket in views["top"]), views
    assert views["pairs"] and len(set(views["plus"])) == 1, views
    p_cmp.locator("#all-tickets-btn").click()
    cmp_width = p_cmp.evaluate("document.documentElement.scrollWidth")
    assert cmp_width <= args.width, f"EV Top 10 / Quinella caused overflow: {cmp_width} > {args.width}"
    cmp_bytes = owned_gzip_bytes(cmp_requests)
    print(
        f"Owned assets through selected today race ({today_day} #compare): {cmp_bytes / 1024:.1f} KiB gzip "
        f"(EV Top 10: {ev_vals[0]:.2f}..{ev_vals[-1]:.2f}, 2連複 pickup: {len(q_ev_vals)}/{15} EV {q_ev_vals[0]:.2f})"
    )
    assert cmp_bytes <= 722 * 1024, f"#compare transfer {cmp_bytes / 1024:.1f} KiB exceeds 722 KiB target"
    assert not any(urlsplit(u).path.endswith(("boatrace_data.json", "racer_features.json")) for u in cmp_requests), \
        f"Unexpected full roster fetch on #compare today race: {cmp_requests}"
    assert not any(urlsplit(u).path.endswith(analytics_names) for u in cmp_requests)
    # Stake planner: closed by default with empty DOM, opens cleanly, persists settings, and releases DOM on close.
    assert not p_cmp.locator("#boat-stake-panel").get_attribute("open")
    assert p_cmp.locator("#boat-stake-body").evaluate("n => n.childElementCount") == 0
    p_cmp.locator("#boat-stake-panel > summary").click()
    p_cmp.wait_for_selector("#boat-stake-body .boat-stake-table")
    p_cmp.locator('#boat-stake-body [data-stake-preset="5000"]').click()
    p_cmp.locator('#boat-stake-body [data-stake-mode="equal"]').click()
    assert p_cmp.evaluate("document.documentElement.scrollWidth") <= args.width
    p_cmp.locator("#boat-stake-panel > summary").click()
    p_cmp.wait_for_function("document.getElementById('boat-stake-body').childElementCount === 0")
    # Compare board filters & inline badges (zero extra fetch, DOM cleared on close).
    if not p_cmp.locator("#compare").evaluate("n => n.open"):
        p_cmp.locator("#compare > summary").click()
    p_cmp.locator("#board-open").uncheck()
    p_cmp.wait_for_selector("#board-rows .board-race")
    p_cmp.locator("#board-tag").select_option("odds")
    p_cmp.wait_for_selector("#board-rows .board-tag.is-odds")
    assert p_cmp.evaluate("document.documentElement.scrollWidth") <= args.width
    p_cmp.locator("#compare > summary").click()
    p_cmp.wait_for_function("document.getElementById('board-rows').childElementCount === 0")
    # Reload preserves stake planner settings in localStorage, and racer jump navigates to View 1.
    p_cmp.reload(wait_until="domcontentloaded")
    p_cmp.locator("#today-venue").select_option(first_venue)
    p_cmp.locator("#today-race-buttons button").first.click()
    p_cmp.wait_for_selector("#boat-stake-panel")
    p_cmp.locator("#boat-stake-panel > summary").click()
    p_cmp.wait_for_selector("#boat-stake-budget")
    assert p_cmp.locator("#boat-stake-budget").input_value() == "5000"
    assert p_cmp.locator('#boat-stake-body [data-stake-mode="equal"]').get_attribute("aria-pressed") == "true"
    p_cmp.locator("#race-table-wrap .racer-jump-btn").first.click()
    p_cmp.wait_for_function("document.getElementById('view-predict').classList.contains('is-active')")
    assert not cmp_errors, cmp_errors
    p_cmp.close()

    # The trees for the exhibition load with the first race that has its times. Without them the night's forecast stays.
    if corrected and board.get("long_model"):
        def with_habits(route):
            body = route.fetch().json()
            for races in body.get("long", {}).get("venues", {}).values():
                for one in races.values():  # files before 2026-12-31 have none
                    one.setdefault("exh", [[0] * 6, [0] * 6, [0] * 6, [0, 1, 2, 3, 4, 5]])
            route.fulfill(json=body)

        for broken in (False, True):
            p_exh = b.new_page(viewport={"width": args.width, "height": 844}, timezone_id="Asia/Tokyo", is_mobile=True)
            p_exh.set_default_timeout(12000)
            p_exh.clock.install(time=datetime.fromisoformat(f"{today_day}T07:30:00+09:00"))
            exh_errors, exh_requests = [], []
            p_exh.on("pageerror", lambda e: exh_errors.append(str(e)))
            p_exh.on("request", lambda r: exh_requests.append(r.url))
            p_exh.route(re.compile(r"^https://"), lambda r: r.abort("failed"))
            p_exh.route("**/data/venues/*.json", with_habits)
            if broken:
                p_exh.route("**/long_live.json", lambda r: r.fulfill(status=503, body="unavailable"))
            loads = lambda: sum(urlsplit(u).path.endswith("/long_live.json") for u in exh_requests)
            says = lambda text: p_exh.wait_for_function(
                "text => document.getElementById('race-model-mode').textContent.includes(text)", arg=text)
            p_exh.goto(f"http://127.0.0.1:{srv.server_port}/boatrace/#race", wait_until="domcontentloaded")
            p_exh.locator("#today-venue").select_option(first_venue)
            p_exh.locator("#today-race-buttons button").first.click()
            says("＋長期 出走表モード")
            if not p_exh.locator("#race-editor").evaluate("n => n.open"):
                p_exh.locator("#race-editor > summary").click()
            for i, value in enumerate(("6.95", "6.70", "6.80")):
                p_exh.locator(f"#quick-exh-{i + 1}").fill(value)
            says("展示 3/6艇")
            assert loads() == 0, "three times cannot correct the long-run forecast"
            for i, value in enumerate(("6.82", "6.78", "6.90")):
                p_exh.locator(f"#quick-exh-{i + 4}").fill(value)
            says("＋長期 直前モード" if broken else "＋長期（展示で補正） 直前モード")
            p_exh.wait_for_timeout(300)
            assert loads() == 1, exh_requests
            assert p_exh.evaluate("document.documentElement.scrollWidth") <= args.width
            assert not exh_errors, exh_errors
            p_exh.close()
        print("trees for the exhibition: loaded once when needed, night forecast kept without them")

    # 1. Normal startup (without #compare): must stay <= 722 KiB and NOT fetch full roster.
    p_norm = b.new_page(
        viewport={"width": args.width, "height": 844},
        timezone_id="Asia/Tokyo",
        is_mobile=True,
        ignore_https_errors=True,
    )
    p_norm.set_default_timeout(12000)
    norm_errors = []
    norm_requests = []
    p_norm.on("pageerror", lambda e: norm_errors.append(str(e)))
    p_norm.on("request", lambda r: norm_requests.append(r.url))
    p_norm.goto(f"http://127.0.0.1:{srv.server_port}/boatrace/", wait_until="domcontentloaded")
    p_norm.wait_for_function('document.getElementById("res-meta-line").textContent.includes("出走表モード")')
    norm_bytes = owned_gzip_bytes(norm_requests)
    print(f"Normal startup owned assets (no #compare): {norm_bytes / 1024:.1f} KiB gzip")
    assert norm_bytes <= 722 * 1024, f"Normal startup transfer {norm_bytes / 1024:.1f} KiB exceeds 722 KiB target"
    assert not any(urlsplit(u).path.endswith(("boatrace_data.json", "racer_features.json")) for u in norm_requests), \
        f"Unexpected full roster fetch on normal startup: {norm_requests}"
    assert p_norm.locator("#data-reload-warning").is_hidden()
    # Switching to stadiums must NOT eagerly pull full roster.
    p_norm.locator("#nav-stadiums").click()
    p_norm.wait_for_selector("#hm-table-wrap table")
    assert not any(urlsplit(u).path.endswith(("boatrace_data.json", "racer_features.json")) for u in norm_requests)
    p_norm.locator("#nav-predict").click()
    # Fault injection: full racer_features.json returns 503 while boatrace_data.json succeeds.
    # Valid active-roster generation must be preserved untouched and warning shown.
    before_win = p_norm.locator("#res-win-val").inner_text()
    p_norm.route("**/generation/*/racer_features.json", lambda r: r.fulfill(status=503, body="unavailable"))
    p_norm.locator("#racer-input").focus()
    p_norm.wait_for_selector("#data-reload-warning")
    assert "保持" in p_norm.locator("#data-reload-warning").inner_text()
    p_norm.locator("#racer-input").press("Escape")
    p_norm.locator("#racer-input").blur()
    # Active-roster quick-chip prediction still works cleanly without corrupting features.
    p_norm.locator("#quick-racers button").nth(1).click()
    p_norm.locator("#quick-racers button").nth(0).click()
    assert p_norm.locator("#res-win-val").inner_text() == before_win
    assert "出走表モード" in p_norm.locator("#res-meta-line").inner_text()
    # Recovery after network returns: retry succeeds and warning clears.
    p_norm.unroute("**/generation/*/racer_features.json")
    with p_norm.expect_response(lambda r: urlsplit(r.url).path.endswith("racer_features.json") and r.status == 200):
        p_norm.locator("#racer-input").focus()
    p_norm.wait_for_function('document.getElementById("data-reload-warning").hidden === true')
    assert not norm_errors, norm_errors
    p_norm.close()
    print("normal startup + atomic full-feature failure + recovery verified")

    # 2. Active roster network failure -> automatic fallback to full boatrace_data.json.
    p_fb1 = b.new_page(viewport={"width": args.width, "height": 844}, timezone_id="Asia/Tokyo", is_mobile=True)
    p_fb1.set_default_timeout(12000)
    fb1_errors = []
    fb1_requests = []
    p_fb1.on("pageerror", lambda e: fb1_errors.append(str(e)))
    p_fb1.on("request", lambda r: fb1_requests.append(r.url))
    p_fb1.route("**/generation/*/boatrace_active.json", lambda r: r.abort("failed"))
    p_fb1.goto(f"http://127.0.0.1:{srv.server_port}/boatrace/", wait_until="domcontentloaded")
    p_fb1.wait_for_function('document.getElementById("res-meta-line").textContent.includes("出走表モード")')
    assert any(urlsplit(u).path.endswith("boatrace_data.json") for u in fb1_requests)
    assert p_fb1.locator("#data-reload-warning").is_hidden()
    p_fb1.locator("#nav-analytics").click()
    p_fb1.wait_for_function("document.querySelectorAll('#eval-table-wrap tbody tr').length > 0")
    assert p_fb1.locator("#refine-eval tbody tr").count() == (2 if corrected else 0)
    assert not fb1_errors, fb1_errors
    p_fb1.close()
    print("boatrace_active abort -> boatrace_data fallback verified")

    # 3. Active features 503 -> automatic fallback to full racer_features.json.
    p_fb2 = b.new_page(viewport={"width": args.width, "height": 844}, timezone_id="Asia/Tokyo", is_mobile=True)
    p_fb2.set_default_timeout(12000)
    fb2_errors = []
    fb2_requests = []
    p_fb2.on("pageerror", lambda e: fb2_errors.append(str(e)))
    p_fb2.on("request", lambda r: fb2_requests.append(r.url))
    p_fb2.route("**/generation/*/racer_features_active.json", lambda r: r.fulfill(status=503, body="unavailable"))
    p_fb2.goto(f"http://127.0.0.1:{srv.server_port}/boatrace/", wait_until="domcontentloaded")
    p_fb2.wait_for_function('document.getElementById("res-meta-line").textContent.includes("出走表モード")')
    assert any(urlsplit(u).path.endswith("racer_features.json") for u in fb2_requests)
    assert p_fb2.locator("#data-reload-warning").is_hidden()
    assert not fb2_errors, fb2_errors
    p_fb2.close()
    print("racer_features_active 503 -> racer_features fallback verified")

    b.close()
