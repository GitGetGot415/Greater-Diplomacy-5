"""BC dates, year 0, and the date text that events and messages read back."""

import json
import os
import tempfile
import unittest

from data import queries
from map_logic import scenario_options, scenario_rules
from map_logic.system32.time_handler import DAYS_PER_MONTH, MONTHS_PER_YEAR, TimeHandler, date_from_day_number, day_number


def clock(year, month_index=0, day=1):
    time = TimeHandler(start_year=year)
    time.month_index, time.day = month_index, day
    return time


class BCDateTests(unittest.TestCase):
    def test_the_calendar_counts_from_bc_through_year_zero_to_ad(self):
        time = clock(-1)
        shown = []
        for _ in range(3):
            shown.append((time.year, time.get_date_string()))
            time.process_time(DAYS_PER_MONTH * MONTHS_PER_YEAR)
        self.assertEqual(shown, [(-1, "1 January, 1 BC"), (0, "1 January, 0 AD"), (1, "1 January, 1 AD")])

    def test_message_dates_read_back_in_order_with_no_missing_or_extra_days(self):
        time, step = clock(-2, 10, 20), 15
        previous = day_number(time.get_date_string())
        for _ in range(4 * DAYS_PER_MONTH * MONTHS_PER_YEAR // step):
            time.process_time(step)
            current = day_number(time.get_date_string())
            self.assertEqual(current - previous, step, time.get_date_string())
            previous = current
        self.assertGreater(time.year, 0)
        self.assertIsNone(day_number("Unknown"))

    def test_a_day_number_gives_back_the_text_of_its_date(self):
        time = clock(-1, 10, 20)
        for _ in range(3 * DAYS_PER_MONTH * MONTHS_PER_YEAR // 7):
            text = time.get_date_string()
            self.assertEqual(date_from_day_number(day_number(text)), text)
            time.process_time(7)
        self.assertGreater(time.year, 0)

    def test_event_dates_round_trip_and_compare_across_year_zero(self):
        dates = [(-218, 2, 15), (-1, 11, 30), (0, 0, 1), (1, 0, 1), (1939, 8, 1)]
        parsed = []
        for date in dates:
            text = scenario_options.date_text(clock(*date))
            with self.subTest(text=text):
                year, month_index, day = date
                parsed.append(scenario_options.parse_date(text))
                self.assertEqual(parsed[-1], (year, month_index + 1, day))
                self.assertEqual(scenario_options.parse_until(text), {"date": text})
        for earlier, later in zip(parsed, parsed[1:]):
            self.assertTrue(scenario_rules.compare_values(later, ">=", earlier))
            self.assertFalse(scenario_rules.compare_values(earlier, ">=", later))
        for text in ("-218-03-15", "-0000-01-01", "--0218-03-15", "-0218-13-01", "-0218-03-31", "0218-3-15", "-5", ""):
            with self.subTest(text=text):
                self.assertIsNone(scenario_options.parse_date(text))

    def test_the_content_browser_labels_a_bc_start_date(self):
        for year, label in ((-218, "15/3/218 BC"), (0, "15/3/0"), (1939, "15/3/1939")):
            with self.subTest(year=year), tempfile.TemporaryDirectory() as folder:
                with open(os.path.join(folder, "meta.json"), "w", encoding="utf-8") as target:
                    json.dump({"date": {"day": 15, "month": 2, "year": year}}, target)
                self.assertEqual(queries.read_saved_content_summary(folder)["date_label"], label)


if __name__ == "__main__":
    unittest.main()
