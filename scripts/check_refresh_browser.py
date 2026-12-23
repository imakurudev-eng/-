"""Regression checks for background refreshes, stale replies and outages in both race apps.

Every remote request is answered from memory. Nothing outside the staged site is contacted.
"""

import argparse
import base64
import copy
from datetime import datetime, timedelta
import functools
import http.server
import itertools
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

CORS = {"access-control-allow-origin": "*"}
HIDE = """v => { Object.defineProperty(document, "hidden", { configurable: true, get: () => v });
  document.dispatchEvent(new Event("visibilitychange")); }"""
BLOCK_STORAGE = """Object.defineProperty(window, "localStorage", { configurable: true,
  get() { throw new DOMException("denied", "SecurityError"); } });"""


class Server(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


class Remote:
    """GitHub API and raw file replies. `rev` is None while the API limit is reached."""

    def __init__(self):
        self.rev = "a" * 40
        self.pinned = {}
        self.branch = {}
        self.calls = []

    def route(self, route):
        url = urlsplit(route.request.url)
        self.calls.append(url.netloc + url.path)
        if url.netloc == "api.github.com" and "/imakurudev-eng/" in url.path:
            if self.rev:
                return route.fulfill(body=self.rev, content_type="text/plain", headers=CORS)
            return route.fulfill(status=403, body="rate limit", headers=CORS)
        if url.netloc == "raw.githubusercontent.com" and "/imakurudev-eng/" in url.path:
            ref, name = url.path.split("/-/", 1)[1].split("/", 1)
            source = self.pinned if ref == self.rev else self.branch
            if name in source:
                return route.fulfill(json=source[name], headers=CORS)
            return route.fulfill(status=404, body="missing", headers=CORS)
        return route.abort()

    def polls(self, branch):
        return sum(path.endswith("/commits/" + branch) for path in self.calls)


def until(page, ready, message, timeout=8):
    """Poll without the page clock, which the checks move by hand."""
    limit = time.monotonic() + timeout
    while time.monotonic() < limit:
        if ready():
            return
        page.wait_for_timeout(50)
    raise AssertionError(message)


class Checks:
    def __init__(self, browser, site, url, race_json):
        self.browser, self.site, self.url = browser, site, url
        self.race_json = race_json

    def open(self, app, now, expose, *, init=None):
        page = self.browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, timezone_id="Asia/Tokyo")
        page.set_default_timeout(12000)
        page.clock.install(time=now)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        remote = Remote()
        page.route(re.compile("^https://"), remote.route)  # The glob "https://**" matches nothing here.
        code = (self.site / app / "app.js").read_text(encoding="utf-8") + "\n" + expose
        page.route("**/app.js?*", lambda r: r.fulfill(body=code, content_type="text/javascript"))
        if init:
            page.add_init_script(init)
        return page, remote, errors

    # ----- TURFRATE -----
    def jra_day(self):
        data = json.loads((self.site / "jra/data/today_races.json").read_text(encoding="utf-8"))
        day = data["dates"][-1]
        for races in data["days"][day].values():
            for race in races:
                race["result"] = None
        venue, race = max(((v, r) for v, rows in data["days"][day].items() for r in rows),
                          key=lambda x: (len(x[1]["horses"]), x[1]["time"]))
        start = datetime.fromisoformat(f"{day}T{race['time']}:00+09:00")
        # Three minutes before betting closes, while the odds are awaited.
        return data, day, venue, race, start - timedelta(minutes=4)

    def jra(self, *, now=None, init=None, today=None):
        data, day, venue, race, imminent = self.jra_day()
        page, remote, errors = self.open("jra", now or imminent, """
          window.harness = { state: appState, index: () => jraOddsIndex, held: () => pendingToday ?? null };""", init=init)
        page.route("**/data/today_races.json*", today or (lambda r: r.fulfill(json=data)))
        return page, remote, errors, data, day, venue, race

    def pick_jra(self, page, venue, race):
        page.wait_for_selector("#today-race-buttons button")
        page.select_option("#today-venue", venue)
        page.locator("#today-race-buttons button", has_text=f"{race['rno']}R").first.click()
        page.wait_for_function("rid => harness.state.activeRace?.race?.rid === rid", arg=race["rid"])
        page.wait_for_selector("#race-trifecta-grid input")

    def jra_selectors_recover(self):
        failed = []

        def today(route):
            if not failed:
                failed.append(1)
                return route.fulfill(status=500, body="error")
            return route.fulfill(json=self.jra_day()[0])

        page, _, errors, data, *_ = self.jra(today=today)
        page.goto(self.url + "jra/#race")
        page.wait_for_function("harness.state.activeRace?.isPreset")
        page.click("#race-refresh-btn")
        page.wait_for_selector("#today-race-buttons button")
        other = data["dates"][0]
        page.select_option("#today-date", other)
        assert page.evaluate("harness.state.raceDate") == other, "the date selector stays dead after recovery"
        venue = page.locator("#today-venue option").last.get_attribute("value")
        page.select_option("#today-venue", venue)
        assert page.evaluate("harness.state.raceJyo") == venue, "the venue selector stays dead after recovery"
        return page, errors

    def jra_failed_refresh_is_reported(self):
        page, _, errors, *_ = self.jra(today=lambda r: r.fulfill(status=500, body="error"))
        page.goto(self.url + "jra/#race")
        page.wait_for_function("harness.state.activeRace?.isPreset")
        page.click("#race-refresh-btn")
        until(page, lambda: page.locator("#race-refresh-btn").is_enabled(), "refresh button stays disabled")
        toast = page.locator("#toast").inner_text()
        assert "失敗" in toast and "null" not in toast and "undefined" not in toast, toast
        return page, errors

    def jra_typing_survives_poll(self):
        page, remote, errors, _, _, venue, race = self.jra()
        page.goto(self.url + "jra/#race")
        self.pick_jra(page, venue, race)
        field = page.locator("#race-trifecta-grid input").nth(2)
        key = field.get_attribute("data-ticket-key")
        field.focus()
        page.keyboard.type("12")
        for _ in range(2):
            before = remote.polls("jra-odds")
            page.clock.run_for(10_500)
            until(page, lambda: remote.polls("jra-odds") > before, "odds polling stopped while typing")
            page.wait_for_timeout(150)
        page.keyboard.type("3")
        assert page.evaluate("document.activeElement?.dataset?.ticketKey ?? null") == key, "odds poll removed the focus"
        assert page.locator(f'[data-ticket-key="{key}"]').first.input_value() == "123"
        return page, errors

    def jra_late_odds_reach_the_grid(self):
        """Odds which arrive during an edit are shown at once in the card and after the edit in the grid."""
        page, remote, errors, _, day, venue, race = self.jra()
        page.goto(self.url + "jra/#race")
        self.pick_jra(page, venue, race)
        page.locator("#race-trifecta-grid input").first.focus()
        self.jra_odds(remote, day, venue, race)
        page.clock.run_for(10_500)
        page.wait_for_function("document.getElementById('jra-ev-odds-badge').textContent.includes('取得済')")
        page.evaluate("document.activeElement.blur()")
        page.clock.run_for(200)
        page.wait_for_selector("#race-trifecta-grid .src-pill.is-api")
        return page, errors

    @staticmethod
    def jra_odds(remote, day, venue, race, *, stamp="10:00:00"):
        horses = [h["u"] for h in race["horses"]]
        row = {"venue": venue, "number": race["rno"], "n": len(horses), "horses": horses, "scratched": [],
               "start_time": race["time"], "deadline": None, "fetched_at": f"{day}T{stamp}+09:00",
               "lead_sec": 232, "file": f"odds/{race['rid']}.json"}
        remote.pinned["odds.json"] = {"date": day, "updated_at": row["fetched_at"], "races": {race["rid"]: row}}
        count = len(horses) * (len(horses) - 1) * (len(horses) - 2)
        remote.pinned[row["file"]] = {**row, "date": day, "rid": race["rid"], "hids": [h["hid"] for h in race["horses"]],
                                      "scale": 10, "t": [100 + 7 * i % 90000 for i in range(count)]}

    def jra_opened_block_survives_poll(self):
        """Every check redraws the EV card, also when only typed odds are on display."""
        page, remote, errors, _, _, venue, race = self.jra()
        page.goto(self.url + "jra/#race")
        self.pick_jra(page, venue, race)
        page.locator("#race-trifecta-grid input").first.fill("999")
        page.evaluate("document.activeElement.blur()")
        page.locator("details.ev-form-block summary").first.click()
        until(page, lambda: page.locator("details.ev-form-block[open] .ev-ticket-row").count(), "the block did not open")
        before = remote.polls("jra-odds")
        page.clock.run_for(10_500)
        until(page, lambda: remote.polls("jra-odds") > before, "odds polling stopped")
        page.wait_for_timeout(200)
        assert page.locator("details.ev-form-block[open] .ev-ticket-row").count(), "the odds check closed the opened block"
        return page, errors

    def jra_unread_odds_are_not_called_missing(self):
        """The index lists the race, but its detail file cannot be downloaded."""
        day = self.jra_day()[1]
        page, remote, errors, _, _, venue, race = self.jra(now=datetime.fromisoformat(day + "T17:30:00+09:00"))
        self.jra_odds(remote, day, venue, race)
        del remote.pinned[f"odds/{race['rid']}.json"]
        page.goto(self.url + "jra/#race")
        self.pick_jra(page, venue, race)
        until(page, lambda: "記録はありますが" in page.locator("#jra-ev-odds-status").inner_text(),
              "a failed download is reported as a missing record", 4)
        return page, errors

    def jra_older_index_is_ignored(self):
        page, remote, errors, _, day, venue, race = self.jra()
        self.jra_odds(remote, day, venue, race)
        page.goto(self.url + "jra/#race")
        self.pick_jra(page, venue, race)
        page.wait_for_function("harness.index()?.races")
        remote.rev = None
        remote.branch["odds.json"] = {"date": day, "updated_at": f"{day}T09:00:00+09:00", "races": {}}
        before = remote.polls("jra-odds")
        page.click("#jra-refresh-odds-btn")
        until(page, lambda: remote.polls("jra-odds") > before and page.locator("#jra-refresh-odds-btn").is_enabled(),
              "odds refresh did not finish")
        assert race["rid"] in page.evaluate("Object.keys(harness.index().races)"), "an older index replaced the newer one"
        return page, errors

    def jra_storage_blocked(self):
        page, _, errors, *_ = self.jra(init=BLOCK_STORAGE)
        page.goto(self.url + "jra/")
        page.wait_for_function("!document.getElementById('app-root').hidden")
        page.click("#theme-toggle")
        return page, errors

    def jra_card_copy_is_released(self):
        """A manual refresh that beats the first download must not leave a second parsed copy behind."""
        waiting = []

        def today(route):
            if not waiting:
                waiting.append(route)
            else:
                route.fulfill(json=self.jra_day()[0])

        page, _, errors, data, *_ = self.jra(today=today)
        page.goto(self.url + "jra/#race")
        page.wait_for_function("!document.getElementById('app-root').hidden")
        page.click("#race-refresh-btn")
        page.wait_for_selector("#today-race-buttons button")
        waiting[0].fulfill(json=data)
        page.wait_for_timeout(300)
        assert page.evaluate("harness.held()") is None, "the superseded racecard is still held"
        return page, errors

    # ----- BOATRATE -----
    BOAT_NOW = "2026-12-20T14:50:20+09:00"

    def boat(self, *, now=BOAT_NOW, init=None):
        raw = copy.deepcopy(self.race_json)
        for number, race in raw["programs"]["stadiums"]["2"]["races"].items():
            if int(number) >= 10:
                race["result"] = None
        page, remote, errors = self.open("boatrace", datetime.fromisoformat(now), """
          window.harness = { active: () => ACTIVE_RACE, feed: () => BOAT_ODDS_FEED, sim: () => lastBoatSim };""", init=init)
        page.route("**/branches/gh-pages*", lambda r: r.fulfill(json={"commit": {
            "sha": "b" * 40, "commit": {"committer": {"date": "2026-12-20T05:45:00Z"}}}}, headers=CORS))
        page.route("**/boatraceopenapi/api/*/docs/v1/**", lambda r: r.fulfill(json=raw, headers=CORS))
        return page, remote, errors, raw

    def pick_boat(self, page, number=10):
        page.locator("#today-venue").select_option("02")
        page.locator("#today-race-buttons button").nth(number - 1).click()
        page.wait_for_function("n => harness.active()?.race?.rno === n && harness.sim()", arg=number)
        page.wait_for_selector("#race-trifecta-grid input")

    @staticmethod
    def boat_odds(raw, number, stamp):
        racers = raw["programs"]["stadiums"]["2"]["races"][str(number)]["racers"]
        return {"date": "2026-12-20", "updated_at": stamp, "races": {f"02-{number}": {
            "venue": "02", "number": number, "ids": [racers[str(i)]["number"] for i in range(1, 7)],
            "deadline": "14:54", "odds_updated": "14:50", "fetched_at": stamp, "lead_sec": 230, "scratched": [],
            "trifecta": [10.0 + i for i in range(120)], "quinella": [3.0 + i for i in range(15)]}}}

    def boat_typing_survives_poll(self):
        page, remote, errors, _ = self.boat()
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        field = page.locator("#race-trifecta-grid input").nth(2)
        key = field.get_attribute("data-ev-key")
        field.focus()
        page.keyboard.type("12")
        for _ in range(2):
            before = remote.polls("boat-odds")
            page.clock.run_for(10_500)
            until(page, lambda: remote.polls("boat-odds") > before, "odds polling stopped while typing")
            page.wait_for_timeout(150)
        page.keyboard.type("3")
        assert page.evaluate("document.activeElement?.dataset?.evKey ?? null") == key, "odds poll removed the focus"
        assert page.locator(f'#race-trifecta-grid [data-ev-key="{key}"]').input_value() == "123"
        return page, errors

    def boat_late_odds_reach_the_grid(self):
        page, remote, errors, raw = self.boat()
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        page.locator("#race-trifecta-grid input").first.focus()
        remote.pinned["odds.json"] = self.boat_odds(raw, 10, "2026-12-20T14:50:10+09:00")
        page.clock.run_for(10_500)
        page.wait_for_selector("#ev-top10-grid .src-pill.is-api")
        page.evaluate("document.activeElement.blur()")
        page.clock.run_for(200)
        page.wait_for_selector("#race-trifecta-grid .src-pill.is-api")
        return page, errors

    def boat_older_feed_is_ignored(self):
        page, remote, errors, raw = self.boat()
        remote.pinned["odds.json"] = self.boat_odds(raw, 10, "2026-12-20T14:50:10+09:00")
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        page.wait_for_selector("#race-trifecta-grid .src-pill.is-api")
        remote.rev = None
        remote.branch["odds.json"] = {"date": "2026-12-20", "updated_at": "2026-12-20T14:44:00+09:00", "races": {}}
        before = remote.polls("boat-odds")
        page.click("#refresh-odds-btn")
        until(page, lambda: remote.polls("boat-odds") > before and page.locator("#refresh-odds-btn").is_enabled(),
              "odds refresh did not finish")
        page.wait_for_timeout(100)
        assert page.locator("#race-trifecta-grid .src-pill.is-api").count(), "an older feed erased the odds on display"
        return page, errors

    def boat_poll_resumes_after_background(self):
        page, remote, errors, _ = self.boat()
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        page.clock.run_for(10_500)
        until(page, lambda: remote.polls("boat-odds") > 0, "polling never started")
        page.wait_for_timeout(150)
        page.evaluate(HIDE, True)
        page.clock.run_for(12_000)
        hidden = remote.polls("boat-odds")
        page.evaluate(HIDE, False)
        page.clock.run_for(12_000)
        until(page, lambda: remote.polls("boat-odds") > hidden, "odds polling did not resume in the foreground", 3)
        return page, errors

    def boat_poll_resumes_after_tab_change(self):
        page, remote, errors, raw = self.boat()
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        page.click("#nav-stadiums")
        page.clock.run_for(20_000)
        page.click("#nav-race")
        remote.pinned["odds.json"] = self.boat_odds(raw, 10, "2026-12-20T14:50:10+09:00")
        page.clock.run_for(20_000)
        until(page, lambda: page.locator("#race-trifecta-grid .src-pill.is-api").count(),
              "odds polling did not resume after a tab change", 3)
        return page, errors

    def boat_manual_check_joins_automatic_one(self):
        """A press during an automatic check must still report an outcome."""
        page, remote, errors, _ = self.boat()
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        held = []
        page.route("**/commits/boat-odds", lambda r: held.append(r))
        page.clock.run_for(10_500)
        until(page, lambda: held, "the automatic check did not start")
        page.evaluate("document.getElementById('toast').textContent = ''")
        page.click("#refresh-odds-btn")
        held[0].fulfill(status=403, body="rate limit", headers=CORS)
        until(page, lambda: "締切4分前" in page.locator("#toast").text_content(), "the press had no outcome", 3)
        until(page, lambda: page.locator("#refresh-odds-btn").is_enabled(), "refresh button stays disabled", 3)
        return page, errors

    def boat_old_failure_keeps_new_race(self):
        """A full-roster failure for a race that was left must not stop the forecast now on display."""
        program = json.loads((self.site / "boatrace/data/today_races.json").read_text(encoding="utf-8"))
        day = program["date"]
        page, _, errors, _ = self.boat(now=day + "T08:00:00+09:00")
        held = []
        page.route("**/boatrace_data.json*", lambda r: held.append(r))
        page.route("**/racer_features.json*", lambda r: r.fulfill(status=503, body="error"))
        # Only the official card is published for today. An archived day needs the full roster.
        page.route("**/boatraceopenapi/api/**", lambda r: r.abort())
        page.route("**/boatraceopenapi.github.io/api/v1/**", lambda r: r.fulfill(json=self.race_json, headers=CORS)
                   if "20261220" in r.request.url else r.abort())
        page.goto(self.url + "boatrace/#compare")
        page.wait_for_function("harness.sim() && harness.active()?.date === " + json.dumps(day))
        page.fill("#today-date", "2026-12-20")
        page.dispatch_event("#today-date", "change")
        page.wait_for_function("harness.active()?.date === '2026-12-20'")
        until(page, lambda: held, "the full roster was not requested")
        page.fill("#today-date", day)
        page.dispatch_event("#today-date", "change")
        page.wait_for_function("d => harness.active()?.date === d && harness.sim()", arg=day)
        for route in held:
            route.fulfill(status=503, body="error")
        page.wait_for_function("!document.getElementById('data-reload-warning').hidden")
        assert page.evaluate("!!harness.sim()"), "an old failure stopped the forecast now on display"
        assert page.locator("#race-trifecta-grid input").count()
        return page, errors

    def boat_ocr_failure_is_released(self):
        """tesseract.js reports neither success nor failure when its language file is missing."""
        page, _, errors, _ = self.boat()
        page.route("**/ocr-assets/*.traineddata.gz", lambda r: r.fulfill(status=404, body="missing"))
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        page.evaluate("document.getElementById('race-editor').open = true")
        # Any decodable picture will do. Recognition never starts.
        pixel = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
        page.set_input_files("#race-screenshot", {"name": "card.png", "mimeType": "image/png",
                                                  "buffer": base64.b64decode(pixel)})
        until(page, lambda: page.workers, "the OCR worker did not start")
        until(page, lambda: page.locator("#race-screenshot").is_enabled(), "a failed reading never ends", 6)
        status = page.locator("#race-screenshot-status").text_content()
        assert "読み取れませんでした" in status, f"unexpected status: {status}"
        until(page, lambda: not page.workers, f"{len(page.workers)} OCR worker left running", 3)
        return page, errors

    def boat_ocr_reads_and_is_released(self):
        page, _, errors, raw = self.boat()
        racers = raw["programs"]["stadiums"]["2"]["races"]["12"]["racers"]
        ids = [racers[str(i)]["number"] for i in range(1, 7)]
        card = self.browser.new_page(viewport={"width": 420, "height": 640})
        card.set_content("<body style='margin:20px;font:26px Arial'>" + "".join(
            f"<p style='margin:0 0 60px'>{reg} / A1</p>" for reg in ids))
        picture = card.screenshot()
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        page.set_input_files("#race-screenshot", {"name": "card.png", "mimeType": "image/png", "buffer": picture})
        until(page, lambda: "6艇を反映しました" in page.locator("#race-screenshot-status").text_content(),
              "the lineup was not read", 40)
        assert page.evaluate("harness.active()?.race?.rno") == 12, "another race was selected"
        until(page, lambda: not page.workers, f"{len(page.workers)} OCR worker left running", 3)
        return page, errors

    def boat_storage_blocked(self):
        page, _, errors, _ = self.boat(init=BLOCK_STORAGE)
        page.goto(self.url + "boatrace/")
        page.wait_for_function("document.getElementById('loading-state').hidden")
        page.click("#theme-toggle")
        return page, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--race-json", type=Path, required=True, help="Pinned archive from verify_boat_real_parity.py")
    parser.add_argument("--only", help="Run the checks whose name contains this text")
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Server, directory=str(args.site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    failures = 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("BOAT_CHROMIUM", "/usr/bin/chromium"), args=["--no-sandbox"])
        checks = Checks(browser, args.site, f"http://127.0.0.1:{server.server_port}/", json.loads(args.race_json.read_bytes()))
        names = [n for n in vars(Checks) if n.startswith(("jra_", "boat_")) and n not in ("jra_day", "jra_odds", "boat_odds")]
        for name in itertools.filterfalse(lambda n: args.only and args.only not in n, names):
            try:
                _, errors = getattr(checks, name)()
                assert not errors, errors
                print("ok  ", name, flush=True)
            except Exception as exc:  # Report every regression in one run.
                failures += 1
                print("FAIL", name, "-", (str(exc) or type(exc).__name__).splitlines()[0][:220], flush=True)
            for context in browser.contexts:
                context.close()
        browser.close()
    server.shutdown()
    if failures:
        raise SystemExit(f"{failures} refresh checks failed")


if __name__ == "__main__":
    main()
