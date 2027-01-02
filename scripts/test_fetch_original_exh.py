"""Reading the venues' own exhibition times (one lap, turn, straight) from their pages."""
import unittest
from unittest.mock import patch

import fetch_original_exh as F


def page(rows):
    """A venue's table: one row per boat, frame first."""
    return "<table><tr><th>枠</th><th>選手</th><th>一周</th><th>まわり足</th><th>直線</th></tr>" + "".join(
        f"<tr><td>{frame}</td><td>選手</td>" + "".join(f"<td>{v}</td>" for v in row) + "</tr>"
        for frame, row in enumerate(rows, 1)) + "</table>"


class ParseTest(unittest.TestCase):
    def test_all_three_times(self):
        self.assertEqual(F.parse_original_exh(page([("36.75", "5.80", "6.90")] * 6)), [[36.75, 5.8, 6.9]] * 6)

    def test_a_race_shortened_to_two_laps_keeps_the_turn_and_the_straight(self):
        """2027-01-01/02: shortened races had a dash or 測定不能 (Omura) for the lap."""
        for token in ("--.--", "---", "-", "−−.−−", "測定不能", "計測不能"):
            self.assertEqual(F.parse_original_exh(page([(token, "5.80", "6.90")] * 6)), [[None, 5.8, 6.9]] * 6, token)

    def test_omura_shortened_race_table_keeps_turn_and_straight(self):
        """大村 1R on 2027-01-02: header uses 回り足 and untimed lap says 測定不能 after ST and exhibition time."""
        html = (
            "<table><tr><th>枠</th><th>選手名</th><th>ST</th><th>展示タイム</th><th>一周</th><th>回り足</th><th>直線</th><th>チルト</th></tr>"
            + "".join(f"<tr><td>{i}</td><td>選手{i}</td><td>.20</td><td>6.85</td><td>測定不能</td><td>6.4{i}</td><td>7.2{i}</td><td>0.0</td></tr>"
                      for i in range(1, 7))
            + "</table>"
        )
        self.assertEqual(F.parse_original_exh(html), [[None, float(f"6.4{i}"), float(f"7.2{i}")] for i in range(1, 7)])

    def test_a_slow_turn_of_ten_seconds(self):
        """鳴門 6R on 2027-01-01: 10.83 for the turn of boat 1."""
        rows = [("37.20", "10.83", "7.10")] + [("36.90", "5.90", "7.00")] * 5
        self.assertEqual(F.parse_original_exh(page(rows))[0], [37.2, 10.83, 7.1])

    def test_no_numbers_before_the_exhibition(self):
        self.assertIsNone(F.parse_original_exh(page([("--.--", "--.--", "--.--")] * 6)))
        self.assertIsNone(F.parse_original_exh(page([("測定不能", "測定不能", "測定不能")] * 6)))
        self.assertIsNone(F.parse_original_exh(page([("6.75", "0.5", ".15")] * 6)), "the exhibition time, tilt and start")
        self.assertIsNone(F.parse_original_exh(page([("36.75", "5.80", "6.90")] * 3)), "fewer than four boats")

    def test_a_missing_boat_is_left_out(self):
        rows = [("36.75", "5.80", "6.90")] * 5 + [("--.--", "--.--", "--.--")]
        self.assertEqual(F.parse_original_exh(page(rows))[5], None)


class NightTest(unittest.TestCase):
    """After the races: the numbers of every race of the day."""

    def collect(self, venue, pages, races=12):
        asked = []

        def read(url):
            asked.append(url)
            number = int(url.split("race=")[1].split("&")[0])
            return pages(number)

        with patch.object(F, "_get_html", side_effect=read), patch.object(F.time, "sleep"):
            rows, snaps = F._collect_venue_day("2027-01-01", venue, list(range(1, races + 1)))
        return [row[3] for row in rows], asked

    def test_a_venue_that_shows_the_numbers_is_read_past_a_race_without_them(self):
        """下関 on 2027-01-01: no numbers for 1R, all three from 7R on."""
        numbers = lambda n: page([("--.--" if n < 7 else "36.80", "5.80", "6.90")] * 6) if n > 1 else "<p>準備中</p>"
        found, asked = self.collect("19", numbers)
        self.assertEqual((found, len(asked)), (list(range(2, 13)), 12))

    def test_other_venues_are_tried_with_the_first_race_only(self):
        found, asked = self.collect("12", lambda n: "<p>none</p>", races=3)
        self.assertEqual((found, len(asked)), ([], len(F.STADIUM_TEMPLATES["12"][1])))


if __name__ == "__main__":
    unittest.main()
