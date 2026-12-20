import unittest

from fetch_jra import keep_verified_payouts, parse_jra_payouts


class PayoutsTest(unittest.TestCase):
    def test_official_aria_markup_and_dead_heat(self):
        html = """<section>
        <div class="refund_area mt30"><dl><dt aria-hidden="true">３連単</dt><dd>
        <div class="line" aria-label="3連単、14番9番6番、13300円、37番人気">
          <div class="num" aria-hidden="true">14-9-6</div>
          <div class="yen" aria-hidden="true">13,300<span class="unit">円</span></div>
          <div class="pop" aria-hidden="true">37<span>番人気</span></div>
        </div>
        <div class="line" aria-label="同着"><div class="num">9-14-6</div><div class="yen">17,000円</div></div>
        <div class="line"><div class="num">14-9-8</div><div class="pop">200番人気</div></div>
        <div class="line"><div class="num">14-14-6</div><div class="yen">100円</div></div>
        </dd></dl>
        <dl><dt>返還</dt><dd><div class="line"><div class="num">2</div><div class="yen">100円</div></div></dd></dl>
        <div class="caution narrow"></div></div></section>"""
        self.assertEqual(parse_jra_payouts(html), {"3連単": [
            {"c": "14-9-6", "p": 13300, "pop": 37}, {"c": "9-14-6", "p": 17000, "pop": None}]})

    def test_legacy_and_no_payouts(self):
        self.assertEqual(parse_jra_payouts("""
        <section><div class="refund_area"><dl><dt>単勝</dt><dd>
        <div class="line"><div class="num">3</div><div class="yen">200円</div></div>
        </dd></dl></div></section>"""), {"単勝": [{"c": "3", "p": 200, "pop": None}]})
        self.assertEqual(parse_jra_payouts("<title>結果未公開</title>"), {})

    def test_missing_refresh_preserves_same_podium_only(self):
        previous = {"podium": [{"fin": 1, "u": 14}], "payouts": {"単勝": [{"c": "14", "p": 150}]}}
        self.assertEqual(keep_verified_payouts(None, previous), previous)
        self.assertEqual(keep_verified_payouts({**previous, "payouts": {}}, previous), previous)
        corrected = {"podium": [{"fin": 1, "u": 7}], "payouts": {}}
        self.assertEqual(keep_verified_payouts(corrected, previous), corrected)

    def test_incomplete_or_conflicting_refresh_of_existing_payout(self):
        previous = {"result_cname": "pw01sde0106202605050120261219/04", "time": "10:05",
                    "starters": [[6, "a"], [9, "b"], [14, "c"]], "exception": False,
                    "podium": [{"fin": 1, "u": 14}, {"fin": 2, "u": 9}, {"fin": 3, "u": 6}],
                    "payouts": {"3連単": [{"c": "14-9-6", "p": 13300}]}}
        update = {**previous, "result_cname": "pw01sde1006202605050120261219/E3", "payouts": {}}
        for tickets in ([], [{"c": "14-9-6", "p": 0}], [{"c": "14-6-9", "p": 100}]):
            fresh = {**update, "payouts": {"3連単": tickets}}
            self.assertEqual(keep_verified_payouts(fresh, previous)["payouts"], previous["payouts"])
        for change in ({"time": "10:09"}, {"starters": [[6, "x"], [9, "b"], [14, "c"]]},
                       {"exception": True}, {"result_cname": "pw01sde1006202605050220261219/AA"}):
            self.assertEqual(keep_verified_payouts({**update, **change}, previous)["payouts"], {})
        revised = {**update, "payouts": {"3連単": [{"c": "14-9-6", "p": 13400}]}}
        self.assertEqual(keep_verified_payouts(revised, previous), revised)
