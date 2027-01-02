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
FOREGROUND = """v => { Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
  window.dispatchEvent(v === "pageshow" ? new PageTransitionEvent(v, { persisted: true }) : new Event(v)); }"""
BLOCK_STORAGE = """Object.defineProperty(window, "localStorage", { configurable: true,
  get() { throw new DOMException("denied", "SecurityError"); } });"""
# The page clock moves by leaps, which would time out every request under way.
NO_TIMEOUT = "AbortSignal.timeout = () => new AbortController().signal;"
# Any decodable picture will do where recognition never starts.
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
# Until 180 seconds before the deadline the odds are checked every 20 seconds, then every 45 seconds.
FIRST_CHECK, NEXT_CHECK = 20_500, 45_500
HELPERS = "jra_day", "jra_odds", "jra_note_of_delay", "jra_odds_of_a_delayed_race_arrive", "boat_odds"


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


def settle(page):
    """Wait for the odds check under way. A timer that runs out meanwhile joins it instead of starting another."""
    until(page, lambda: not page.evaluate("harness.busy()"), "an odds check never ends")


class Checks:
    def __init__(self, browser, site, url, race_json):
        self.browser, self.site, self.url = browser, site, url
        self.race_json = race_json

    def open(self, app, now, expose, *, init=None):
        page = self.browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, timezone_id="Asia/Tokyo")
        page.set_default_timeout(12000)
        page.clock.install(time=now)
        page.add_init_script(NO_TIMEOUT)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        remote = Remote()
        page.route(re.compile("^https://"), remote.route)  # The glob "https://**" matches nothing here.
        code = (self.site / app / "app.js").read_text(encoding="utf-8") + "\n" + expose
        page.route("**/app.js?*", lambda r: r.fulfill(body=code, content_type="text/javascript"))
        if init:
            page.add_init_script(init)
        return page, remote, errors

    @staticmethod
    def leave_search_without_a_choice(page, field, options, none_found):
        """Text left in a search field must not stand for the person the forecast is about."""
        name = field.input_value()
        field.fill("ぬゐ")
        page.clock.run_for(200)
        assert not options.count()
        assert none_found in page.locator(".ac-list.is-open").inner_text(), "a search without a match says nothing"
        field.blur()
        page.clock.run_for(300)
        assert not page.locator(".ac-list.is-open").count(), "the candidates stay open"
        assert field.input_value() == name, "the field names nobody, or another person than the forecast"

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
        # 220 seconds before betting closes, while the odds are awaited.
        return data, day, venue, race, start - timedelta(minutes=4, seconds=40)

    def jra(self, *, now=None, init=None, today=None):
        data, day, venue, race, imminent = self.jra_day()
        page, remote, errors = self.open("jra", now or imminent, """
          window.harness = { state: appState, index: () => jraOddsIndex, held: () => pendingToday ?? null,
            today: () => currentRacecard(appState.activeRace),
            busy: () => !!jraOddsIndexInFlight || jraOddsDetailInFlight.size > 0 };""", init=init)
        page.route("**/data/today_races.json*", today or (lambda r: r.fulfill(json=data)))
        return page, remote, errors, data, day, venue, race

    def pick_jra(self, page, venue, race):
        page.wait_for_selector("#today-race-buttons button")
        page.select_option("#today-venue", venue)
        page.locator("#today-race-buttons button", has_text=f"{race['rno']}R").first.click()
        page.wait_for_function("rid => harness.state.activeRace?.race?.rid === rid", arg=race["rid"])
        page.wait_for_selector("#race-trifecta-grid input")
        settle(page)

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
        for wait in (FIRST_CHECK, NEXT_CHECK):
            before = remote.polls("jra-odds")
            page.clock.run_for(wait)
            until(page, lambda: remote.polls("jra-odds") > before, "odds polling stopped while typing")
            settle(page)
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
        page.clock.run_for(FIRST_CHECK)
        page.wait_for_function("document.getElementById('jra-ev-odds-badge').textContent.includes('取得済')")
        page.evaluate("document.activeElement.blur()")
        page.clock.run_for(200)
        page.wait_for_selector("#race-trifecta-grid .src-pill.is-api")
        return page, errors

    def jra_forecast_follows_the_odds(self):
        """The mixed forecast uses the win odds of the card, then those read with the weights. v3 is one tap away."""
        data, day, venue, race, now = self.jra_day()
        for i, horse in enumerate(race["horses"]):
            horse.update(mk=-.1 * i, odds=2.0 + i, pop=i + 1)
        race.update(fetched_at=(now - timedelta(minutes=95)).isoformat(), odds_at=(now - timedelta(minutes=95)).isoformat())
        page, remote, errors, *_ = self.jra(today=lambda r: r.fulfill(json=data))
        page.goto(self.url + "jra/#race")
        self.pick_jra(page, venue, race)
        summary, table = page.locator("#race-forecast-summary"), page.locator("#race-table-wrap tbody")
        assert "（発走の約2時間前）の単勝オッズ" in summary.inner_text(), summary.inner_text()
        early = table.inner_text()
        page.click('[data-forecast="model"]')
        assert "TURFRATE v3" in summary.inner_text() and table.inner_text() != early, "the switch does not reach the table"
        page.click('[data-forecast="market"]')
        assert table.inner_text() == early, "switching back shows another forecast"

        page.locator("#race-trifecta-grid input").first.focus()
        market = [[h["odds"], h["pop"]] for h in reversed(race["horses"])]
        row = {"dcn": race["dcn"], "time": race["time"], "fetched_at": now.isoformat(), "deadline": None,
               "runners": [[h["u"], h["hid"], h["hw"], h["hwd"]] for h in race["horses"]],
               "scratched": [[s["u"], s["reason"]] for s in race.get("scratched", [])], "market": market}
        remote.pinned["weights.json"] = remote.branch["weights.json"] = {"date": day, "races": {race["rid"]: row}}
        page.clock.run_for(62_000)  # The weights are checked every minute.
        until(page, lambda: page.evaluate("harness.today().horses[0].odds") == market[0][0], "the odds did not arrive", 4)
        assert page.evaluate("document.activeElement.matches('#race-trifecta-grid input')"), "new odds took the focus"
        assert table.inner_text() == early, "the table changed during an edit"
        page.evaluate("document.activeElement.blur()")
        page.clock.run_for(200)
        until(page, lambda: "（発走の5分前）の単勝オッズ" in summary.inner_text(), "the later odds are not used", 4)
        assert table.inner_text() != early

        # The next reading leaves the reader where they were.
        page.click(".forecast-test summary")
        page.click('[data-forecast="market"]')
        row.update(market=market[::-1], fetched_at=(now + timedelta(minutes=1)).isoformat())
        page.clock.run_for(62_000)
        until(page, lambda: "（発走の4分前）の単勝オッズ" in summary.inner_text(), "the last odds are not used", 4)
        assert page.evaluate("document.activeElement.dataset.forecast") == "market", "new odds took the focus of the switch"
        assert page.locator(".forecast-test[open]").count(), "new odds closed the table of the test results"
        return page, errors

    @staticmethod
    def jra_odds(remote, day, venue, race, *, stamp="10:00:00", start=None):
        horses = [h["u"] for h in race["horses"]]
        row = {"venue": venue, "number": race["rno"], "n": len(horses), "horses": horses, "scratched": [],
               "start_time": start or race["time"], "deadline": None, "fetched_at": f"{day}T{stamp}+09:00",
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
        page.clock.run_for(FIRST_CHECK)
        until(page, lambda: remote.polls("jra-odds") > before, "odds polling stopped")
        settle(page)
        assert page.locator("details.ev-form-block[open] .ev-ticket-row").count(), "the odds check closed the opened block"
        return page, errors

    def jra_order_of_the_tickets(self):
        """The likeliest tickets come first, also for the stakes. One tap sorts by EV, which does not change the odds."""
        page, remote, errors, _, day, venue, race = self.jra()
        self.jra_odds(remote, day, venue, race)
        page.goto(self.url + "jra/#race")
        self.pick_jra(page, venue, race)
        heading, meta = page.locator("#ev-formation-heading"), page.locator("#jra-alloc-summary-meta")
        page.click('[data-ev-mode="list"]')
        tickets = page.locator("#jra-ev-body .ev-rank-card")
        until(page, lambda: tickets.count() == 60, "the list of tickets is missing", 4)

        def numbers(label):
            return [float(re.search(label + r" ([\d.]+)", text)[1]) for text in tickets.all_text_contents()]

        assert numbers("確率") == sorted(numbers("確率"), reverse=True), "the likeliest ticket is not first"
        assert "的中確率の上位60点" in heading.inner_text() and "的中確率の上位10点" in meta.text_content(), meta.text_content()
        page.click('[data-ev-order="ev"]')
        assert numbers("EV") == sorted(numbers("EV"), reverse=True), "the highest EV is not first"
        assert "期待値の上位60点" in heading.inner_text() and "期待値の上位10点" in meta.text_content(), meta.text_content()
        page.click('[data-ev-mode="wide"]')
        assert not page.locator("#jra-ev-order").is_visible(), "ワイド has one order only"
        page.click('[data-ev-mode="list"]')
        assert page.locator('[data-ev-order="ev"]').get_attribute("aria-pressed") == "true", "the choice is lost"
        return page, errors

    def jra_place_board_follows_the_day(self):
        """割安な複勝: a bet comes with the odds of its race, closes on time and is settled by the result."""
        page, remote, errors, data, day, venue, race = self.jra()
        now = self.jra_day()[-1]
        remote.pinned["odds.json"] = {"date": day, "updated_at": None, "races": {}}
        page.goto(self.url + "jra/#race")
        other = next(v for v in data["days"][day] if v != venue)
        self.pick_jra(page, other, data["days"][day][other][0])
        status, rows = page.locator("#place-board-status"), page.locator("#place-board-rows button")
        page.locator("#place-board > summary").click()
        until(page, lambda: "次の確認は" in status.inner_text(), "the next look is not announced", 4)
        settle(page)
        assert not rows.count()

        # All horses have the same win odds, but the place odds of the first are far better.
        self.jra_odds(remote, day, venue, race)
        horses = race["horses"]
        remote.pinned["odds.json"]["races"][race["rid"]]["win_place"] = {
            "odds_updated": "10:00", "paid": 3, "win": [100] * len(horses), "place": [70, 90] + [20, 30] * (len(horses) - 1)}
        before = remote.polls("jra-odds")
        page.clock.run_for(6_000)
        until(page, lambda: rows.count() == 1, "the bet did not arrive with the odds", 4)
        assert remote.polls("jra-odds") == before + 1, "one look takes more than one call"
        row = rows.first
        text = row.text_content()
        assert "受付中" in text and horses[0]["name"] in text and f"{race['rno']}R" in text, text
        assert "受付中 1点" in page.locator("#place-board-date").inner_text()

        page.clock.run_for(4 * 60_000)
        until(page, lambda: "結果待ち" in row.text_content(), "a bet after the close is still offered", 4)
        fetched = now + timedelta(minutes=12)
        compact = day.replace("-", "")
        remote.pinned["results.json"] = {"date": day, "races": {race["rid"]: {
            "venue": venue, "number": race["rno"], "fetched_at": fetched.isoformat(),
            "result": {"result_cname": f"pw01sde10{venue}{race['rid'][:4]}{race['rid'][6:]}{compact}/00", "time": race["time"],
                       "starters": [[h["u"], h["hid"]] for h in horses],
                       "podium": [{"fin": i + 1, "u": h["u"]} for i, h in enumerate(horses[:3])],
                       "payouts": {"複勝": [{"c": str(h["u"]), "p": 760, "pop": 9} for h in horses[:3]]}}}}}
        page.clock.run_for(10 * 60_000)
        until(page, lambda: "的中 760円" in row.text_content(), "the result does not reach the bet", 4)
        assert "1点・的中1点・回収率 760.0%" in page.locator("#place-board-totals").inner_text()

        # On return after a while the board does not wait for the next race.
        page.evaluate(HIDE, True)
        page.clock.run_for(60_000)
        before = remote.polls("jra-odds")
        page.evaluate(HIDE, False)
        until(page, lambda: remote.polls("jra-odds") == before + 1, "the board is not brought up to date on return", 4)
        settle(page)

        # The bet leads to its race, also from another day.
        page.select_option("#today-date", data["dates"][0])
        row.click()
        page.wait_for_function("rid => harness.state.activeRace?.race?.rid === rid", arg=race["rid"])
        assert page.locator("#today-date").input_value() == day and page.locator("#today-venue").input_value() == venue
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "the board is wider than the screen"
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

    def jra_note_of_delay(self, remote, day, race, noticed):
        """What the collector publishes when a start moves by 20 minutes. No odds have been taken yet."""
        start = datetime.fromisoformat(f"{day}T{race['time']}:00+09:00") + timedelta(minutes=20)
        note = {"start_time": f"{start:%H:%M}", "explicit_deadline": None,
                "deadline": f"{start - timedelta(minutes=1):%H:%M}", "updated_at": noticed.isoformat()}
        remote.pinned["odds.json"] = {"date": day, "updated_at": note["updated_at"], "races": {},
                                      "shifted_deadlines": {race["rid"]: note}}
        return start

    def jra_odds_of_a_delayed_race_arrive(self, page, remote, day, venue, race, start):
        """From a time before the new deadline: nothing is asked until the odds are due, and they are shown then."""
        status = page.locator("#jra-ev-odds-status")
        until(page, lambda: f"変更後の締切予定 {start - timedelta(minutes=1):%H:%M}" in status.inner_text(),
              "the page still waits for the former deadline", 4)
        settle(page)
        before = remote.polls("jra-odds")
        due = (start - timedelta(minutes=1, seconds=235)).timestamp() * 1000 - page.evaluate("Date.now()")
        page.clock.run_for(int(due) - 10_000)
        page.wait_for_timeout(150)
        assert remote.polls("jra-odds") == before, "the odds are checked long before they are due"
        remote.rev = "d" * 40
        self.jra_odds(remote, day, venue, race, stamp=f"{start - timedelta(minutes=5):%H:%M:%S}", start=f"{start:%H:%M}")
        page.clock.run_for(12_000)
        until(page, lambda: page.locator("#race-trifecta-grid .src-pill.is-api").count(), "the odds did not arrive", 4)
        assert "変更後" not in status.inner_text() and f"{start:%H:%M}発走" in status.inner_text(), status.inner_text()
        settle(page)
        before = remote.polls("jra-odds")
        page.clock.run_for(3 * NEXT_CHECK)
        page.wait_for_timeout(150)
        assert remote.polls("jra-odds") == before, "polling goes on after the odds"

    def jra_delay_is_followed(self):
        """The delay is noted while the page waits for the odds."""
        page, remote, errors, _, day, venue, race = self.jra()
        now = self.jra_day()[-1]
        remote.pinned["odds.json"] = {"date": day, "updated_at": None, "races": {}}
        page.goto(self.url + "jra/#race")
        self.pick_jra(page, venue, race)
        assert "変更後" not in page.locator("#jra-ev-odds-status").inner_text()
        remote.rev = "c" * 40
        start = self.jra_note_of_delay(remote, day, race, now)
        page.clock.run_for(FIRST_CHECK)
        self.jra_odds_of_a_delayed_race_arrive(page, remote, day, venue, race, start)
        return page, errors

    def jra_delay_is_found_after_the_former_deadline(self):
        now = self.jra_day()[-1] + timedelta(minutes=8)
        page, remote, errors, _, day, venue, race = self.jra(now=now)
        start = self.jra_note_of_delay(remote, day, race, now - timedelta(minutes=8))
        page.goto(self.url + "jra/#race")
        self.pick_jra(page, venue, race)
        self.jra_odds_of_a_delayed_race_arrive(page, remote, day, venue, race, start)
        return page, errors

    def jra_index_without_a_time_is_ignored(self):
        page, remote, errors, _, day, venue, race = self.jra()
        self.jra_odds(remote, day, venue, race)
        page.goto(self.url + "jra/#race")
        self.pick_jra(page, venue, race)
        page.wait_for_function("harness.index()?.races")

        def refresh(letter, stamp, races):
            remote.rev = letter * 40
            remote.pinned["odds.json"] = {"date": day, "updated_at": stamp, "races": races}
            before = remote.polls("jra-odds")
            page.click("#jra-refresh-odds-btn")
            until(page, lambda: remote.polls("jra-odds") > before and page.locator("#jra-refresh-odds-btn").is_enabled(),
                  "odds refresh did not finish")
            return page.evaluate("Object.keys(harness.index().races)")

        shown = remote.pinned["odds.json"]
        assert race["rid"] in refresh("c", None, {}), "an index without a time erased the odds"
        assert race["rid"] in refresh("d", shown["updated_at"], {}), "a poorer index of the same second erased the odds"
        assert "202600000000" in refresh("e", f"{day}T23:00:00+09:00", {**shown["races"], "202600000000": {}}), \
            "a newer index was refused"
        return page, errors

    def jra_search_names_the_jockey_in_use(self):
        page, _, errors, *_ = self.jra()
        page.goto(self.url + "jra/")
        page.click("#nav-predict")
        field, options = page.locator("#jockey-input"), page.locator("#jockey-ac-list.is-open [data-ac-jid]")
        until(page, field.input_value, "the first jockey is not shown")
        first = field.input_value()
        field.click()
        assert options.count() == 12
        self.leave_search_without_a_choice(page, field, options, "該当する騎手が見つかりません")
        field.focus()
        for key in ("ArrowDown", "Enter"):
            page.keyboard.press(key)
        assert field.input_value() != first and not options.count(), "no jockey can be chosen from the keyboard"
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
          window.harness = { active: () => ACTIVE_RACE, feed: () => BOAT_ODDS_FEED, sim: () => lastBoatSim,
            busy: () => !!boatOddsFetchInFlight, allRacers: () => fullRosterLoaded };""", init=init)
        page.route("**/branches/gh-pages*", lambda r: r.fulfill(json={"commit": {
            "sha": "b" * 40, "commit": {"committer": {"date": "2026-12-20T05:45:00Z"}}}}, headers=CORS))
        page.route("**/boatraceopenapi/api/*/docs/v1/**", lambda r: r.fulfill(json=raw, headers=CORS))
        return page, remote, errors, raw

    def pick_boat(self, page, number=10):
        page.locator("#today-venue").select_option("02")
        page.locator("#today-race-buttons button").nth(number - 1).click()
        page.wait_for_function("n => harness.active()?.race?.rno === n && harness.sim()", arg=number)
        page.wait_for_selector("#race-trifecta-grid input")
        settle(page)

    @staticmethod
    def boat_odds(raw, number, stamp, *, deadline="14:54", lead_sec=230):
        racers = raw["programs"]["stadiums"]["2"]["races"][str(number)]["racers"]
        return {"date": "2026-12-20", "updated_at": stamp, "races": {f"02-{number}": {
            "venue": "02", "number": number, "ids": [racers[str(i)]["number"] for i in range(1, 7)],
            "deadline": deadline, "odds_updated": stamp[11:16], "fetched_at": stamp, "lead_sec": lead_sec, "scratched": [],
            "trifecta": [10.0 + i for i in range(120)], "quinella": [3.0 + i for i in range(15)]}}}

    def boat_typing_survives_poll(self):
        page, remote, errors, _ = self.boat()
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        field = page.locator("#race-trifecta-grid input").nth(2)
        key = field.get_attribute("data-ev-key")
        field.focus()
        page.keyboard.type("12")
        for wait in (FIRST_CHECK, NEXT_CHECK):
            before = remote.polls("boat-odds")
            page.clock.run_for(wait)
            until(page, lambda: remote.polls("boat-odds") > before, "odds polling stopped while typing")
            settle(page)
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
        page.clock.run_for(FIRST_CHECK)
        page.wait_for_selector("#ev-top10-grid .src-pill.is-api")
        page.evaluate("document.activeElement.blur()")
        page.clock.run_for(200)
        page.wait_for_selector("#race-trifecta-grid .src-pill.is-api")
        return page, errors

    def boat_venue_times_offer_a_second_forecast(self):
        """They come with the odds. The standard forecast stays until the switch is used, and comes back unchanged."""
        page, remote, errors, raw = self.boat()
        code, whole = (self.site / "boatrace/app.js").read_text(encoding="utf-8"), "Boolean(site && long &&"
        assert whole in code
        code = code.replace(whole, "Boolean(site && (long || harness.whole) &&") + """
          window.harness = { active: () => ACTIVE_RACE, sim: () => lastBoatSim, busy: () => !!boatOddsFetchInFlight,
            tickets: () => JSON.stringify(lastBoatSim.race.trifecta), render: renderRaceSimulation,
            site: times => { BOAT_ODDS_FEED.races[`${ACTIVE_RACE.jcd}-${ACTIVE_RACE.race.rno}`].site = times; showBoatOdds(); } };"""
        page.route("**/app.js?*", lambda r: r.fulfill(body=code, content_type="text/javascript"))
        loaded = []
        page.on("request", lambda r: loaded.append(r.url))
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        switch, mode = page.locator("#site-mode-btn"), page.locator("#race-model-mode")
        standard = page.evaluate("harness.tickets()")
        feed = self.boat_odds(raw, 10, "2026-12-20T14:50:10+09:00")
        feed["races"]["02-10"]["site"] = [[37.5 - .2 * i, 5.7 - .05 * i, 7.2 - .03 * i] for i in range(6)]
        remote.pinned["odds.json"] = feed
        last, typed = page.locator("#race-table-wrap .boat-mini-meta").nth(5), page.locator("#race-table-wrap input").first
        typed.focus()
        page.keyboard.type("3")
        page.clock.run_for(FIRST_CHECK)
        page.wait_for_selector("#ev-top10-grid .src-pill.is-api")
        page.keyboard.type(".7")
        assert typed.input_value() == "3.7" and "周" not in last.text_content(), "the times removed the field being typed in"
        page.evaluate("document.activeElement.blur()")
        page.clock.run_for(200)
        page.wait_for_selector("#race-trifecta-grid .src-pill.is-api")
        assert "周36.50・5.45・7.05" in last.text_content() and typed.input_value() == "3.7"
        assert switch.is_hidden(), "offered without the long-run forecast"  # published for the day of the site, not of this race
        page.evaluate("harness.whole = true; harness.render()")
        assert page.evaluate("harness.tickets()") == standard and "独自展示" not in mode.inner_text()
        assert not any("site" in u.rsplit("/", 1)[-1] for u in loaded), "loaded before it is asked for"
        page.evaluate("const button = document.getElementById('site-mode-btn'); button.click(); button.click()")
        page.wait_for_function("document.getElementById('race-model-mode').textContent.includes('＋独自展示 直前')")
        page.wait_for_timeout(300)
        assert switch.get_attribute("aria-pressed") == "true", "a second press while loading switched it back"
        assert sum("site_exhibition" in u for u in loaded) == 1 and switch.is_enabled()
        assert page.evaluate("harness.tickets()") != standard
        assert "試験中の予想" in page.locator("#race-forecast-summary").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
        first = page.evaluate("harness.tickets()")
        page.evaluate("harness.site([...Array(6).keys()].map(i => [37 - .1 * i, 5.6 - .02 * i, 7.1 - .01 * i]))")
        assert "周36.50・5.50・7.05" in last.text_content(), "changed times were not shown"
        assert page.evaluate("harness.tickets()") not in (first, standard)
        switch.click()
        assert page.evaluate("harness.tickets()") == standard, "the standard forecast has changed"
        return page, errors

    def boat_manual_course_moves_the_forecast(self):
        """Manual course changes must move probabilities and displayed courses in both PRE and LIVE modes."""
        page, _, errors, _ = self.boat()
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        live_before = page.evaluate("harness.sim().race.probabilities[0][0]")
        page.click("#preview-mode-btn")
        assert "出走表モード" in page.locator("#race-model-mode").text_content()
        pre_before = page.evaluate("harness.sim().race.probabilities[0][0]")
        page.evaluate("document.getElementById('race-editor').open = true")
        page.locator('#race-slots [data-slot="course"]').first.select_option("6")
        pre_after = page.evaluate("harness.sim().race.probabilities[0][0]")
        assert pre_after < pre_before - 0.15, f"PRE manual course did not move win%: {pre_before:.3f} -> {pre_after:.3f}"
        rows = page.locator("#race-table-wrap tbody tr")
        assert "6C" in rows.nth(0).locator("td").first.text_content() and "手" in rows.nth(0).locator("td").first.text_content()
        assert "1C" in rows.nth(5).locator("td").first.text_content()
        page.click("#preview-mode-btn")
        assert "直前モード" in page.locator("#race-model-mode").text_content()
        live_after = page.evaluate("harness.sim().race.probabilities[0][0]")
        assert live_after < live_before - 0.15, f"LIVE manual course stayed frame-bound: {live_before:.3f} -> {live_after:.3f}"
        assert "6C" in rows.nth(0).locator("td").first.text_content() and "1C" in rows.nth(5).locator("td").first.text_content()
        for frame in (3, 4, 5, 6):
            page.locator(f"#quick-exh-{frame}").fill("")
        page.clock.run_for(300)
        assert "展示モデルは3艇以上で反映" in page.locator("#race-forecast-summary").text_content(), "2-boat notice missing"
        return page, errors

    def boat_stabilizer_and_shortened_alerts_render(self):
        """Stabilizer and shortened-distance markers from odds/OpenAPI must appear without overflow."""
        page, remote, errors, raw = self.boat()
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        assert "安定板使用" not in page.locator("#today-race-summary").text_content()
        feed = self.boat_odds(raw, 10, "2026-12-20T14:50:10+09:00")
        feed["races"]["02-10"].update(stabilizer=True, distance=1200)
        remote.pinned["odds.json"] = feed
        page.clock.run_for(FIRST_CHECK)
        until(page, lambda: "安定板使用" in page.locator("#today-race-summary").text_content(), "stabilizer chip missing", 4)
        assert "1200m短縮" in page.locator("#today-race-summary").text_content()
        assert "安定板使用" in page.locator("#race-forecast-summary").text_content()
        assert "2周短縮(1200m)" in page.locator("#race-tactics-panel").text_content()
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
        return page, errors

    def boat_rough_water_adjusts_live_forecast(self):
        """Rough-water correction loads from rough_water.json, activates only on live wind>3/wave>3 with long, and stays inert when calm."""
        page, _, errors, raw = self.boat()
        loaded = []
        page.on("request", lambda r: loaded.append(r.url))
        # Inject a matching long-run forecast and form_state date for 2026-12-20 venue 02 race 10.
        race10 = raw["programs"]["stadiums"]["2"]["races"]["10"]
        ids = [race10["racers"][str(f)]["number"] for f in range(1, 7)]
        rp = json.loads((self.site / "boatrace/data/refine_params.json").read_bytes())
        meta = json.loads((self.site / "boatrace/data/boatrace_data.json").read_bytes())["meta"]
        as_of = meta.get("features_as_of") or meta["model_as_of"]
        logs = [350 + (17 * k) % 700 for k in range(120)]
        # Make sure venue 02 shard carries matching form/long for 2026-12-20 so refinedRace uses long+rough!
        def patch_venue(route):
            resp = route.fetch()
            body = json.loads(resp.text())
            body["as_of"] = as_of
            body["form"] = {"version": 1, "as_of": as_of, "racers": {}, "motors": {}, "hulls": {}, "meets": {}}
            body["long"] = {"version": 1, "model": rp["long"]["model"], "date": "2026-12-20", "as_of": as_of,
                            "venues": {"02": {"10": {"ids": ids, "logs": logs}}}}
            route.fulfill(response=resp, body=json.dumps(body), content_type="application/json")
        def patch_as_of(route):
            resp = route.fetch()
            body = json.loads(resp.text())
            if "meta" in body:
                body["meta"]["features_as_of"] = as_of
                body["meta"]["form_as_of"] = as_of
            if "as_of" in body:
                body["as_of"] = as_of
            route.fulfill(response=resp, body=json.dumps(body), content_type="application/json")
        as_of = "2026-12-19"
        for pat in ("**/boatrace_active.json*", "**/boatrace_data.json*", "**/racer_features_active.json*", "**/racer_features.json*", "**/form_state.json*"):
            page.route(pat, patch_as_of)
        page.route("**/data/venues/02-*.json*", patch_venue)
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        assert any("rough_water.json" in u for u in loaded), "rough_water.json was not fetched"
        summary = page.locator("#race-forecast-summary")
        assert "荒天水面補正反映" not in summary.text_content(), "rough-water active on calm race"
        page.evaluate("document.getElementById('race-editor').open = true")
        page.fill("#race-wind-speed", "2")
        page.fill("#race-wave-height", "1")
        page.clock.run_for(300)
        calm_c1 = page.evaluate("harness.sim().race.probabilities[0][0]")
        assert "荒天水面補正反映" not in summary.text_content()
        page.fill("#race-wind-speed", "8")
        page.fill("#race-wave-height", "7")
        page.clock.run_for(300)
        rough_c1 = page.evaluate("harness.sim().race.probabilities[0][0]")
        assert "荒天水面補正反映" in summary.text_content(), "rough-water note did not appear on wind=8m/wave=7cm"
        assert rough_c1 < calm_c1 - 0.01, f"rough water did not reduce 1C win prob: {calm_c1:.4f} -> {rough_c1:.4f}"
        page.fill("#race-wind-speed", "2")
        page.fill("#race-wave-height", "1")
        page.clock.run_for(300)
        assert "荒天水面補正反映" not in summary.text_content()
        assert abs(page.evaluate("harness.sim().race.probabilities[0][0]") - calm_c1) < 1e-9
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

    def boat_feed_without_a_time_is_ignored(self):
        page, remote, errors, raw = self.boat()
        remote.pinned["odds.json"] = shown = self.boat_odds(raw, 10, "2026-12-20T14:50:10+09:00")
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        page.wait_for_selector("#race-trifecta-grid .src-pill.is-api")

        def refresh(letter, feed):
            remote.rev = letter * 40
            remote.pinned["odds.json"] = feed
            before = remote.polls("boat-odds")
            page.click("#refresh-odds-btn")
            until(page, lambda: remote.polls("boat-odds") > before and page.locator("#refresh-odds-btn").is_enabled(),
                  "odds refresh did not finish")
            page.wait_for_timeout(100)
            assert page.locator("#race-trifecta-grid .src-pill.is-api").count(), "the odds on display were erased"
            return page.evaluate("harness.feed().updated_at")

        refresh("c", {**shown, "updated_at": None, "races": {}})
        refresh("d", {**shown, "races": {}})
        assert refresh("e", {**shown, "updated_at": "2026-12-20T14:50:30+09:00"}) == "2026-12-20T14:50:30+09:00", \
            "a newer feed was refused"
        return page, errors

    def boat_provisional_odds_are_replaced(self):
        """The deadline moved by 16 minutes after the odds had been taken. The race page still shows the old one."""
        page, remote, errors, raw = self.boat()
        remote.pinned["odds.json"] = self.boat_odds(raw, 10, "2026-12-20T14:50:10+09:00", deadline="15:10", lead_sec=1190)
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        grids = "#ev-top10-grid", "#ev-quinella-grid", "#race-trifecta-grid"
        for grid in grids:
            page.wait_for_selector(f"{grid} .src-pill.is-missing:text-is('仮')")
            assert not page.locator(f"{grid} .src-pill.is-api").count(), f"provisional odds are shown as final in {grid}"
        assert "仮オッズ" in page.locator("#ev-top10-badge").inner_text()
        assert "15:06" in page.locator("#ev-top10-status").inner_text()
        # A field in use holds back the racecard check every three minutes, which reads the odds as well.
        page.locator("#trifecta-head-filter").focus()
        before = remote.polls("boat-odds")
        page.clock.run_for(14 * 60_000)
        page.wait_for_timeout(150)
        assert remote.polls("boat-odds") == before, "the odds are checked long before they are due"
        remote.rev = "c" * 40
        remote.pinned["odds.json"] = self.boat_odds(raw, 10, "2026-12-20T15:06:02+09:00", deadline="15:10", lead_sec=238)
        page.clock.run_for(2 * 60_000)
        for grid in grids[:2]:
            until(page, lambda: page.locator(f"{grid} .src-pill.is-api").count(), f"the regular odds did not reach {grid}", 3)
        assert "仮" not in page.locator("#race-ev-top10-card").inner_text()
        settle(page)
        before = remote.polls("boat-odds")
        page.clock.run_for(3 * NEXT_CHECK)
        page.wait_for_timeout(150)
        assert remote.polls("boat-odds") == before, "polling goes on after the regular odds"
        page.evaluate("document.activeElement.blur()")
        page.clock.run_for(200)
        page.wait_for_selector("#race-trifecta-grid .src-pill.is-api")
        assert not page.locator("#race-trifecta-grid .src-pill.is-missing").count()
        return page, errors

    def boat_day_without_races_is_cleared(self):
        page, remote, errors, raw = self.boat()
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        page.locator("#race-trifecta-grid input").first.fill("77")
        slots = page.evaluate("[...document.querySelectorAll('.quick-exh-name')].map(e => e.textContent)")
        blank = """() => !harness.sim() && !harness.active()
          && ["race-ev-top10-card", "race-forecast-summary", "race-tactics-panel", "preview-mode-btn", "ticket-coverage",
              "scratch-mode-btn", "today-race-summary", "race-result-review"].every(id => document.getElementById(id).hidden)
          && !document.querySelector("#race-trifecta-grid > *, #race-exacta-grid > *, #race-table-wrap table")
          && document.querySelector("#race-table-wrap .scratch-banner")?.textContent.includes("非開催")
          && document.getElementById("race-model-mode").textContent.includes("手入力")"""

        def choose(day):
            page.fill("#today-date", day)
            page.dispatch_event("#today-date", "change")
            until(page, lambda: page.locator("#today-refresh-btn").is_enabled(), "the racecard check did not finish")

        choose("2026-12-25")
        until(page, lambda: page.evaluate(blank), "an earlier forecast stays on a day without races", 4)
        assert page.evaluate("[...document.querySelectorAll('.quick-exh-name')].map(e => e.textContent)") == slots
        assert page.locator("#race-slots > *").count() == 6
        before = remote.polls("boat-odds")
        page.clock.run_for(2 * NEXT_CHECK)
        page.click("#nav-stadiums")
        page.click("#nav-race")
        page.wait_for_timeout(300)
        assert page.evaluate(blank), "a change of tab brought the earlier forecast back"
        assert remote.polls("boat-odds") == before, "odds are checked without a race"

        # Any of the six slots starts a forecast from manual input, which a repeated check must not erase.
        page.click("#race-editor > summary")
        page.fill("#quick-exh-1", "6.70")
        page.clock.run_for(1000)
        until(page, lambda: page.evaluate("!!harness.sim()"), "manual input does not bring a forecast back", 5)
        assert page.locator("#race-trifecta-grid .combo-item").count()
        assert not page.locator("#race-table-wrap .scratch-banner").count()
        assert not page.locator("#race-trifecta-grid .src-pill").count(), "odds of the earlier race are still in use"
        page.click("#today-refresh-btn")
        until(page, lambda: page.locator("#today-refresh-btn").is_enabled(), "the racecard check did not finish")
        assert page.evaluate("!!harness.sim()") and page.locator("#quick-exh-1").input_value() == "6.70", \
            "a repeated check erased the manual forecast"

        # Another day without races starts afresh, and a day with races works as before.
        choose("2026-12-26")
        until(page, lambda: page.evaluate(blank), "a manual forecast stays on another day without races", 4)
        remote.pinned["odds.json"] = self.boat_odds(raw, 10, "2026-12-20T14:50:10+09:00")
        choose("2026-12-20")
        self.pick_boat(page)
        until(page, lambda: page.locator("#race-trifecta-grid .src-pill.is-api").count(), "the odds did not return", 5)
        assert page.locator("#race-trifecta-grid input").first.input_value() == "77", "the odds typed for this race are lost"
        assert not page.locator("#race-table-wrap .scratch-banner").count()
        assert page.locator("#race-ev-top10-card").is_visible() and page.locator("#race-forecast-summary").is_visible()
        return page, errors

    def boat_poll_resumes_after_background(self):
        page, remote, errors, _ = self.boat()
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        page.clock.run_for(FIRST_CHECK)
        until(page, lambda: remote.polls("boat-odds") > 0, "polling never started")
        settle(page)
        page.evaluate(HIDE, True)
        shown = remote.polls("boat-odds")
        page.clock.run_for(2 * NEXT_CHECK)
        page.wait_for_timeout(150)
        assert remote.polls("boat-odds") == shown, "a hidden page keeps checking the odds"
        page.evaluate(HIDE, False)
        until(page, lambda: remote.polls("boat-odds") > shown, "the return to the foreground did not check the odds", 3)
        settle(page)
        caught_up = remote.polls("boat-odds")
        page.clock.run_for(NEXT_CHECK)
        until(page, lambda: remote.polls("boat-odds") > caught_up, "odds polling did not resume in the foreground", 3)
        return page, errors

    def boat_poll_resumes_without_a_visibility_event(self):
        """A page restored by the back button, or a phone that is online again, checks at once and keeps checking."""
        for event in ("pageshow", "online"):
            page, remote, errors, _ = self.boat()
            page.goto(self.url + "boatrace/#compare")
            self.pick_boat(page)
            until(page, lambda: page.locator("#today-refresh-btn").is_enabled(), "the racecard was not loaded")
            page.evaluate(HIDE, True)
            before = remote.polls("boat-odds")
            page.evaluate(FOREGROUND, event)
            until(page, lambda: remote.polls("boat-odds") > before, f"{event} did not check the odds", 3)
            settle(page)
            before = remote.polls("boat-odds")
            page.clock.run_for(NEXT_CHECK)
            until(page, lambda: remote.polls("boat-odds") > before, f"odds polling did not resume after {event}", 3)
            assert not errors, errors
        return page, errors

    def boat_poll_resumes_after_tab_change(self):
        page, remote, errors, raw = self.boat()
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        page.click("#nav-stadiums")
        page.clock.run_for(20_000)
        before = remote.polls("boat-odds")
        page.click("#nav-race")
        # The return checks at once. Let that check end before the odds are published for the next one.
        until(page, lambda: remote.polls("boat-odds") > before, "the return to the tab did not check the odds", 3)
        settle(page)
        remote.pinned["odds.json"] = self.boat_odds(raw, 10, "2026-12-20T14:50:10+09:00")
        page.clock.run_for(NEXT_CHECK)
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
        page.clock.run_for(FIRST_CHECK)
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

    def boat_ocr_reports_one_failure_once(self):
        """tesseract.js may report an error and then throw. The report must not end up as an unhandled rejection."""
        page, _, errors, _ = self.boat()
        page.route("**/ocr-assets/tesseract.esm.min.js", lambda r: r.fulfill(content_type="text/javascript", body="""
          export default { OEM: {}, PSM: {}, createWorker(language, mode, { errorHandler }) {
            errorHandler("the worker reported an error");
            throw new Error("the worker did not start");
          } };"""))
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        page.set_input_files("#race-screenshot", {"name": "card.png", "mimeType": "image/png", "buffer": base64.b64decode(PIXEL)})
        until(page, lambda: "読み取れませんでした" in page.locator("#race-screenshot-status").text_content(),
              "a failed reading never ends", 6)
        page.wait_for_timeout(300)
        return page, errors

    def boat_ocr_failure_is_released(self):
        """tesseract.js reports neither success nor failure when its language file is missing."""
        page, _, errors, _ = self.boat()
        page.route("**/ocr-assets/*.traineddata.gz", lambda r: r.fulfill(status=404, body="missing"))
        page.goto(self.url + "boatrace/#compare")
        self.pick_boat(page)
        page.evaluate("document.getElementById('race-editor').open = true")
        page.set_input_files("#race-screenshot", {"name": "card.png", "mimeType": "image/png",
                                                  "buffer": base64.b64decode(PIXEL)})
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

    def boat_names_are_complete(self):
        """The official program cuts names after four characters."""
        program = json.loads((self.site / "boatrace/data/today_races.json").read_bytes())
        rows = json.loads((self.site / "boatrace/data/boatrace_data.json").read_bytes())["racers"]
        squeeze = lambda text: re.sub(r"\s", "", text)
        full = {r[0]: squeeze(r[1]) for r in rows}
        cut = [(venue, race[0], boat[1]) for venue, races in program["venues"].items() for race in races for boat in race[3]
               if full.get(boat[1], "").startswith(squeeze(boat[2])) and full[boat[1]] != squeeze(boat[2])]
        venue, number, reg = cut[0]
        page, _, errors, _ = self.boat(now=f"{program['date']}T07:00:00+09:00")
        page.route("**/boatraceopenapi/api/*/docs/v1/**", lambda r: r.fulfill(status=404, body="missing", headers=CORS))
        page.goto(self.url + "boatrace/#compare")
        page.locator("#today-venue").select_option(venue)
        page.locator("#today-race-buttons button").nth(number - 1).click()
        page.wait_for_function("n => harness.active()?.race?.rno === n && harness.sim()", arg=number)
        assert full[reg] in squeeze(page.locator("#race-table-wrap").text_content()), "a name is cut in the forecast"
        names = page.locator("#race-slots input[type=text]").evaluate_all("rows => rows.map(e => e.value)")
        assert f"{full[reg]}({reg})" in map(squeeze, names), "a name is cut in the racer field"
        page.evaluate("document.getElementById('compare').open = true")
        while page.locator("#board-more").is_visible():
            page.click("#board-more")
        shown = page.locator(".board-fav > span:last-child").evaluate_all("rows => rows.map(e => e.firstChild.textContent)")
        known = {boat[1] for races in program["venues"].values() for race in races for boat in race[3]} & full.keys()
        complete = {full[r] for r in known}
        short = [name for name in map(squeeze, shown) if name not in complete
                 and any(other.startswith(name) for other in complete)]
        assert shown and not short, f"names are cut in the comparison: {short[:3]}"
        return page, errors

    def boat_search_names_the_racer_in_use(self):
        """The page starts with the racers of the day. All others arrive once a search field is opened."""
        held = []
        for choose_first in (False, True):
            page, _, errors, _ = self.boat()
            page.route("**/boatrace_data.json*", lambda r: held.append(r))
            page.goto(self.url + "boatrace/")
            page.wait_for_function("document.getElementById('loading-state').hidden")
            page.click("#nav-predict")
            field, options = page.locator("#racer-input"), page.locator("#racer-ac-list.is-open [data-idx]")
            first = field.input_value()
            field.click()
            until(page, lambda: held, "the other racers are not requested")
            assert options.count() == 12
            if choose_first:
                options.nth(1).click()
                chosen = field.input_value()
                assert chosen != first and not options.count()
            held.pop().continue_()
            until(page, lambda: page.evaluate("harness.allRacers()"), "the other racers did not arrive")
            page.wait_for_timeout(100)
            if choose_first:
                assert not page.locator(".ac-list.is-open").count(), "the candidates open again after the choice"
                assert field.input_value() == chosen
            else:
                assert options.count() == 12, "the candidates disappear once the other racers arrive"
                self.leave_search_without_a_choice(page, field, options, "該当する選手が見つかりません")
            assert not errors, errors

        # The address the page writes for a chosen racer may be opened on a day without that racer.
        rows = {name: {r[0] for r in json.loads(path.read_bytes())["racers"]} for name, path in (
            ("day", next(self.site.glob("boatrace/data/generation/*/boatrace_active.json"))),
            ("all", self.site / "boatrace/data/boatrace_data.json"))}
        absent = min(rows["all"] - rows["day"])
        page, _, errors, _ = self.boat()
        page.goto(self.url + f"boatrace/?r={absent}")
        page.click("#nav-predict")
        until(page, lambda: str(absent) in page.locator("#res-badges").inner_text(), "the racer in the address is not shown")
        assert f"({absent})" in page.locator("#racer-input").input_value(), "the field names another racer than the forecast"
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
        names = [n for n in vars(Checks) if n.startswith(("jra_", "boat_")) and n not in HELPERS]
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
