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
import re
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
    code = (args.site / "boatrace/app.js").read_text(encoding="utf-8")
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


def raw_files(page, files):
    """Serve the odds branches from memory. The public API is reported as rate limited."""
    def reply(route):
        name = urlsplit(route.request.url).path.split("/-/", 1)[-1]
        if name in files:
            return route.fulfill(json=files[name], headers={"Access-Control-Allow-Origin": "*"})
        return route.fulfill(status=404, body="missing", headers={"Access-Control-Allow-Origin": "*"})
    page.route("https://raw.githubusercontent.com/**", reply)


def settle(page):
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


def steady(stats, first, last, mib, nodes):
    grown = stats[last]["js_mib"] - stats[first]["js_mib"], stats[last]["nodes"] - stats[first]["nodes"]
    assert grown[0] <= mib and grown[1] <= nodes, f"{first} to {last} grew by {grown[0]:.3f} MiB, {grown[1]} nodes"


def turfrate(page, cdp, url, args):
    """Tour every race with full odds, use each tab and editor, refresh, and repeat."""
    today = json.loads((args.site / "jra/data/today_races.json").read_text(encoding="utf-8"))
    day = today["dates"][-1]
    cards = [(venue, race) for venue, races in today["days"][day].items() for race in races]
    stamp = day + "T10:00:00+09:00"
    files, index = {}, {}
    for venue, race in cards:
        ids = [h["u"] for h in race["horses"]]
        row = {"venue": venue, "number": race["rno"], "n": len(ids), "horses": ids, "scratched": [],
               "start_time": race["time"], "deadline": None, "fetched_at": stamp, "lead_sec": 232,
               "file": "odds/" + race["rid"] + ".json"}
        index[race["rid"]] = row
        count = len(ids) * (len(ids) - 1) * (len(ids) - 2)
        files["jra-odds/" + row["file"]] = {**row, "date": day, "rid": race["rid"], "scale": 10,
            "hids": [h["hid"] for h in race["horses"]], "t": [100 + 7919 * i % 90000 for i in range(count)]}
    files["jra-odds/odds.json"] = {"date": day, "updated_at": stamp, "races": index}
    raw_files(page, files)
    code = (args.site / "jra/app.js").read_text(encoding="utf-8")
    code += """
      window.shown = rid => appState.activeRace?.race?.rid === rid && !!lastJraSim && !!activeJraAutoOdds();
      window.idle = () => !refreshing && !jraOddsIndexInFlight && !jraOddsDetailInFlight.size;"""
    page.route("**/app.js?*", lambda r: r.fulfill(body=code, content_type="text/javascript"))
    page.clock.set_fixed_time(day + "T15:00:00+09:00")
    page.goto(url.replace("boatrace/", "jra/") + "#race")
    largest = max(cards, key=lambda c: len(c[1]["horses"]))

    def show(venue, race):
        if page.locator("#today-venue").input_value() != venue:
            page.select_option("#today-venue", venue)
        page.locator(f"#today-race-buttons [data-ridx]").nth(
            [r["rid"] for r in today["days"][day][venue]].index(race["rid"])).click()
        page.wait_for_function("shown(" + json.dumps(race["rid"]) + ")")

    page.wait_for_selector("#today-race-buttons button")
    show(*largest)
    stats = {"field": len(largest[1]["horses"]), "initial": measure(cdp)}
    text = None
    for lap in range(1, 4):
        for card in cards:
            show(*card)
        show(*largest)
        for button in ("list", "formation"):
            page.click(f"[data-ev-mode={button}]")
        blocks = page.evaluate("""() => { const all = document.querySelectorAll("details.ev-form-block");
          all.forEach(d => d.open = true); return all.length; }""")
        page.wait_for_function("n => document.querySelectorAll('.ev-ticket-row').length >= n", arg=blocks)
        settle(page)
        stats["ev_open"] = measure(cdp)
        page.evaluate("document.querySelectorAll('details.ev-form-block').forEach(d => d.open = false)")
        page.wait_for_function("!document.querySelector('.ev-ticket-row')")
        page.click("#toggle-weights-btn")
        page.locator("[data-qw-hw]").first.fill("480")
        page.locator("#race-trifecta-grid input").first.fill("55.5")
        page.locator("[data-horse-odds]").first.fill("4.5")
        page.click("#toggle-weights-btn")
        page.click("#reset-race-overrides-btn")
        for view in ("predict", "courses", "analytics", "race"):
            page.click(f"#nav-{view}")
        page.click("#race-refresh-btn")
        page.wait_for_function("idle()")
        page.wait_for_function("shown(" + json.dumps(largest[1]["rid"]) + ")")
        settle(page)
        stats[f"lap_{lap}"] = measure(cdp)
        shown = digest(page.locator("#view-race").inner_text())
        assert text in (None, shown), "the same race is displayed differently after a tour"
        text = shown
    stats["display"] = text
    # The first tour fills bounded caches. Later tours must not add to them.
    steady(stats, "lap_1", "lap_3", 0.5, 150)
    return stats


def boat_odds(page, cdp, url, args):
    """Tour today's cards with trifecta and quinella odds published for every race."""
    program = json.loads((args.site / "boatrace/data/today_races.json").read_text(encoding="utf-8"))
    day = program["date"]
    stamp = day + "T08:00:00+09:00"
    races = {f"{venue}-{row[0]}": {
        "venue": venue, "number": row[0], "ids": [b[1] for b in row[3]], "deadline": row[1], "odds_updated": "07:59",
        "fetched_at": stamp, "lead_sec": 232, "scratched": [], "trifecta": [5.0 + 37 * i % 900 for i in range(120)],
        "quinella": [2.0 + 3 * i for i in range(15)]} for venue, rows in program["venues"].items() for row in rows}
    raw_files(page, {"boat-odds/odds.json": {"date": day, "updated_at": stamp, "races": races}})
    code = (args.site / "boatrace/app.js").read_text(encoding="utf-8")
    code += "\nwindow.shown=(v,n)=>ACTIVE_RACE?.jcd===v && ACTIVE_RACE.race.rno===n && !!lastBoatSim && !!activeAutoOdds();"
    page.route("**/app.js?*", lambda r: r.fulfill(body=code, content_type="text/javascript"))
    page.clock.set_fixed_time(stamp)
    page.goto(url + "#compare")
    venues_today = sorted(program["venues"])
    stats, text = {"races": len(races)}, None

    def show(venue, button):
        if page.locator("#today-venue").input_value() != venue:
            page.select_option("#today-venue", venue)
        page.locator("#today-race-buttons button").nth(button).click()
        page.wait_for_function("([v, n]) => shown(v, n)", arg=[venue, program["venues"][venue][button][0]])

    page.wait_for_selector("#today-race-buttons button")
    show(venues_today[0], 0)
    stats["initial"] = measure(cdp)
    for lap in range(1, 4):
        for venue in venues_today:
            for button in (0, len(program["venues"][venue]) - 1):
                show(venue, button)
        show(venues_today[0], 0)
        page.click("#all-tickets-btn")
        settle(page)
        stats["all_tickets"] = measure(cdp)
        page.click("#all-tickets-btn")
        page.locator("#race-trifecta-grid input").first.fill("55.5")
        page.click("#clear-ev-odds-btn")
        for view in ("predict", "race"):
            page.click(f".nav-btn[data-view={view}]")
        page.click("#refresh-odds-btn")
        page.wait_for_function("!document.getElementById('refresh-odds-btn').disabled")
        settle(page)
        stats[f"lap_{lap}"] = measure(cdp)
        shown = digest(page.locator("#view-race").inner_text())
        assert text in (None, shown), "the same race is displayed differently after a tour"
        text = shown
    stats["display"] = text
    steady(stats, "lap_1", "lap_3", 0.5, 150)
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--records", type=Path, required=True)
    parser.add_argument("--day", default="2026-12-20")
    parser.add_argument("--case", action="append", choices=("venues", "boatrace", "jra", "turfrate", "boat_odds"),
                        help="Run only this case. May be repeated")
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(args.site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/boatrace/"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("BOAT_CHROMIUM", "/usr/bin/chromium"))
        apps = {"venues": venues, "turfrate": turfrate, "boat_odds": boat_odds}
        for case in args.case or ("venues", "boatrace", "jra", "turfrate", "boat_odds"):
            page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, timezone_id="Asia/Tokyo")
            page.set_default_timeout(12000)
            errors = []
            page.on("pageerror", lambda e: errors.append(e.message))
            # The glob "https://**" matches nothing in current Playwright releases.
            page.route(re.compile("^https://"), lambda r: r.abort())
            cdp = page.context.new_cdp_session(page)
            result = apps[case](page, cdp, url, args) if case in apps else records(page, cdp, url, args, case)
            assert not errors, errors
            print(json.dumps({case: result}), flush=True)
            page.close()
        browser.close()
    server.shutdown()


if __name__ == "__main__":
    main()
