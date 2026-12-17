import unittest
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from scheduler import (TZ, RowIn, Window, default_tickets, fit_minutes, next_free_day, round_q,
                       schedule, split_equal, working_days)

TUE = date(2026, 11, 17)
WED = date(2026, 11, 18)
FRI = date(2026, 11, 20)
MON = date(2026, 11, 23)


def at(d, hh, mm=0):
    return datetime.combine(d, time(hh, mm), TZ)


def spans(plan):
    return [(e.start.strftime("%d %H:%M"), e.minutes, e.row_id, e.ticket) for e in plan.entries]


class RoundTest(unittest.TestCase):
    def test_round_q(self):
        self.assertEqual(round_q(7), 15)
        self.assertEqual(round_q(0), 15)
        self.assertEqual(round_q(22), 15)
        self.assertEqual(round_q(22.5), 30)
        self.assertEqual(round_q(23), 30)
        self.assertEqual(round_q(37.5), 45)
        self.assertEqual(round_q(60), 60)
        self.assertEqual(round_q(52.4), 45)


class FitTest(unittest.TestCase):
    def test_fit_mockup(self):
        out = fit_minutes({1: 60, 2: 15, 3: 30, 4: 60, 5: 15}, 480)
        self.assertEqual(sum(out.values()), 480)
        self.assertTrue(all(v >= 15 and v % 15 == 0 for v in out.values()))
        # 160/40/80/160/40 rounded = 165/45/75/165/45 (495); -15 goes to the largest, first by order
        self.assertEqual(out, {1: 150, 2: 45, 3: 75, 4: 165, 5: 45})

    def test_fit_rounding_sums_exactly_without_remainder(self):
        out = fit_minutes({1: 10, 2: 50}, 60)
        self.assertEqual(out, {1: 15, 2: 45})

    def test_fit_negative_remainder_skips_rows_at_minimum(self):
        out = fit_minutes({1: 1, 2: 1, 3: 1, 4: 1}, 60)
        self.assertEqual(out, {1: 15, 2: 15, 3: 15, 4: 15})
        out = fit_minutes({1: 100, 2: 1, 3: 1}, 45)
        self.assertEqual(out, {1: 15, 2: 15, 3: 15})

    def test_fit_too_many_rows(self):
        with self.assertRaises(ValueError):
            fit_minutes({i: 30 for i in range(40)}, 480)

    def test_fit_remainder_round_robin_by_quantum(self):
        """Залишок округлення — по 15 хв по черзі, від найбільших (слово замовника 24.11.2026), не одному."""
        cur = [30, 105, 15, 15, 30, 30, 15, 30, 90, 105, 15, 15, 30, 60, 30]  # 23.11: 615 хв за started
        out = fit_minutes(dict(enumerate(cur)), 480)
        self.assertEqual(sum(out.values()), 480)
        self.assertEqual((out[1], out[9], out[8], out[13]), (60, 60, 60, 45))

    def test_fit_negative_remainder_spread_over_largest(self):
        # 84.3→90 ×3, 2.1→15: 285 у 255 — −30 по кванту двом найбільшим за порядком, не −30 одному
        self.assertEqual(fit_minutes({1: 40, 2: 40, 3: 40, 4: 1}, 255), {1: 75, 2: 75, 3: 90, 4: 15})

    def test_fit_positive_remainder_spread_in_order(self):
        # по 21 → 15 кожному (75), +30 — по кванту першим двом рівним за порядком входу (started, id)
        self.assertEqual(fit_minutes({5: 1, 4: 1, 3: 1, 2: 1, 1: 1}, 105), {5: 30, 4: 30, 3: 15, 2: 15, 1: 15})

    def test_fit_ties_keep_input_order(self):
        self.assertEqual(fit_minutes({"a": 50, "b": 50, "c": 50}, 120), {"a": 30, "b": 45, "c": 45})
        self.assertEqual(fit_minutes({"b": 50, "a": 50, "c": 50}, 120), {"b": 30, "a": 45, "c": 45})


class TicketsTest(unittest.TestCase):
    def test_ticket_split_limits_count(self):
        tickets = [f"DEMO-{n}" for n in (84, 384, 390, 392, 393, 395, 399, 400, 403)]
        own = {"DEMO-399": 60, "DEMO-403": 30, "DEMO-400": 30, "DEMO-84": 0}
        self.assertEqual(default_tickets(tickets, 30, own), ["DEMO-399", "DEMO-400"])

    def test_default_tickets_all_when_enough(self):
        self.assertEqual(default_tickets(["DEMO-1", "DEMO-2"], 120, {}), ["DEMO-1", "DEMO-2"])

    def test_default_tickets_tie_keeps_row_order(self):
        self.assertEqual(default_tickets(["DEMO-5", "DEMO-3", "DEMO-4"], 30, {}), ["DEMO-5", "DEMO-3"])

    def test_split_equal_quarter_steps(self):
        self.assertEqual(split_equal(60, ["A", "B", "C"]), [("A", 30), ("B", 15), ("C", 15)])
        self.assertEqual(split_equal(30, ["A", "B", "C"]), [("A", 15), ("B", 15)])


class ScheduleTest(unittest.TestCase):
    def test_add_after_existing(self):
        busy = {WED: [(at(WED, 9), at(WED, 10))]}
        p = schedule([RowIn(1, 90, ["DEMO-1"])], "add", [WED], Window.default(), busy)
        self.assertEqual(p.errors, [])
        self.assertEqual(spans(p), [("18 10:00", 90, 1, "DEMO-1")])

    def test_add_after_unaligned_existing(self):
        busy = {WED: [(at(WED, 9), at(WED, 10, 20))]}
        p = schedule([RowIn(1, 30, ["DEMO-1"])], "add", [WED], Window.default(), busy)
        self.assertEqual(spans(p), [("18 10:30", 30, 1, "DEMO-1")])

    def test_add_existing_in_other_offset(self):
        # 08:00Z = 09:00 Warsaw, ends 09:30Z = 10:30 Warsaw
        busy = {WED: [(datetime(2026, 11, 18, 8, 0, tzinfo=timezone.utc),
                       datetime(2026, 11, 18, 9, 30, tzinfo=timezone.utc))]}
        p = schedule([RowIn(1, 15, ["DEMO-1"])], "add", [WED], Window.default(), busy)
        self.assertEqual(spans(p), [("18 10:30", 15, 1, "DEMO-1")])

    def test_add_existing_ends_in_lunch_starts_after_lunch(self):
        busy = {WED: [(at(WED, 9), at(WED, 13, 30))]}
        p = schedule([RowIn(1, 30, ["DEMO-1"])], "add", [WED], Window.default(), busy)
        self.assertEqual(spans(p), [("18 14:00", 30, 1, "DEMO-1")])

    def test_lunch_split(self):
        busy = {WED: [(at(WED, 9), at(WED, 12, 30))]}
        p = schedule([RowIn(7, 75, ["DEMO-2"])], "add", [WED], Window.default(), busy)
        self.assertEqual(spans(p), [("18 12:30", 30, 7, "DEMO-2"), ("18 14:00", 45, 7, "DEMO-2")])
        self.assertEqual([e.seq for e in p.entries], [0, 1])
        self.assertTrue(p.notes)

    def test_as_is_starts_at_day_start_and_warns_overlap(self):
        busy = {WED: [(at(WED, 9), at(WED, 10))]}
        p = schedule([RowIn(1, 60, ["DEMO-1"])], "as_is", [WED], Window.default(), busy)
        self.assertEqual(spans(p), [("18 09:00", 60, 1, "DEMO-1")])
        self.assertTrue(any("перетина" in w for w in p.warnings))

    def test_as_is_over_8_warns(self):
        p = schedule([RowIn(1, 300, ["DEMO-1"]), RowIn(2, 240, ["DEMO-2"])], "as_is", [WED],
                     Window.default(), {})
        self.assertEqual(p.errors, [])
        self.assertEqual(spans(p), [("18 09:00", 240, 1, "DEMO-1"), ("18 14:00", 60, 1, "DEMO-1"),
                                    ("18 15:00", 180, 2, "DEMO-2"), ("18 18:00", 60, 2, "DEMO-2")])
        self.assertTrue(any("8 год" in w for w in p.warnings))
        self.assertTrue(any("18:00" in w for w in p.warnings))

    def test_after_18_warns(self):
        busy = {WED: [(at(WED, 9), at(WED, 13)), (at(WED, 14), at(WED, 17, 30))]}
        # день з залогованим понад норму перерозподіляється (24.11); стара механіка — rebalance=False
        p = schedule([RowIn(1, 60, ["DEMO-1"])], "add", [WED], Window.default(), busy, rebalance=False)
        self.assertEqual(spans(p), [("18 17:30", 30, 1, "DEMO-1"), ("18 18:00", 30, 1, "DEMO-1")])
        self.assertTrue(any("18:00" in w for w in p.warnings))

    def test_fit_schedules_eight_hours(self):
        rows = [RowIn(i, m, [f"DEMO-{i}"]) for i, m in enumerate([60, 15, 30, 60, 15], 1)]
        p = schedule(rows, "fit", [WED], Window.default(), {}, x_hours=8)
        self.assertEqual(p.errors, [])
        self.assertEqual(sum(e.minutes for e in p.entries), 480)
        self.assertEqual(p.before, {1: 60, 2: 15, 3: 30, 4: 60, 5: 15})
        self.assertEqual(p.after, {1: 150, 2: 45, 3: 75, 4: 165, 5: 45})
        self.assertEqual(p.entries[-1].start + timedelta(minutes=p.entries[-1].minutes), at(WED, 18))
        self.assertEqual(p.warnings, [])

    def test_fit_too_many_rows(self):
        rows = [RowIn(i, 30, [f"DEMO-{i}"]) for i in range(40)]
        p = schedule(rows, "fit", [WED], Window.default(), {}, x_hours=8)
        self.assertTrue(p.errors)
        self.assertEqual(p.entries, [])

    def test_fit_x_not_on_grid(self):
        p = schedule([RowIn(1, 30, ["DEMO-1"])], "fit", [WED], Window.default(), {}, x_hours=1.1)
        self.assertTrue(p.errors)

    def test_spread_weekend_and_busy(self):
        busy = {FRI: [(at(FRI, 9), at(FRI, 13)), (at(FRI, 14), at(FRI, 16))]}
        rows = [RowIn(1, 180, ["DEMO-1"]), RowIn(2, 30, ["DEMO-2"])]
        p = schedule(rows, "spread", working_days(FRI, MON), Window.default(), busy)
        self.assertEqual(p.errors, [])
        self.assertEqual(spans(p), [("20 16:00", 120, 1, "DEMO-1"), ("23 09:00", 60, 1, "DEMO-1"),
                                    ("23 10:00", 30, 2, "DEMO-2")])

    def test_spread_fills_gap_between_busy(self):
        busy = {WED: [(at(WED, 9), at(WED, 10)), (at(WED, 11), at(WED, 13)), (at(WED, 14), at(WED, 18))]}
        p = schedule([RowIn(1, 60, ["DEMO-1"])], "spread", [WED], Window.default(), busy)
        self.assertEqual(spans(p), [("18 10:00", 60, 1, "DEMO-1")])

    def test_spread_not_enough_capacity(self):
        p = schedule([RowIn(1, 600, ["DEMO-1"])], "spread", [WED], Window.default(), {})
        self.assertTrue(p.errors)

    def test_single_day_modes_need_one_date(self):
        p = schedule([RowIn(1, 60, ["DEMO-1"])], "add", [WED, FRI], Window.default(), {})
        self.assertTrue(p.errors)

    def test_weekend_single_date_warns(self):
        p = schedule([RowIn(1, 60, ["DEMO-1"])], "add", [date(2026, 11, 21)], Window.default(), {})
        self.assertTrue(any("неробоч" in w for w in p.warnings))

    def test_manual_split_overrides(self):
        r = RowIn(1, 60, ["DEMO-1", "DEMO-2"], split={"DEMO-1": 45, "DEMO-2": 15})
        p = schedule([r], "add", [WED], Window.default(), {})
        self.assertEqual(spans(p), [("18 09:00", 45, 1, "DEMO-1"), ("18 09:45", 15, 1, "DEMO-2")])
        self.assertEqual(p.after, {1: 60})

    def test_batch_row_default_split(self):
        p = schedule([RowIn(1, 60, ["DEMO-1", "DEMO-2"])], "add", [WED], Window.default(), {})
        self.assertEqual(spans(p), [("18 09:00", 30, 1, "DEMO-1"), ("18 09:30", 30, 1, "DEMO-2")])

    def test_entries_min_15_and_grid(self):
        busy = {WED: [(at(WED, 9), at(WED, 9, 7))], FRI: [(at(FRI, 12, 52), at(FRI, 14, 3))]}
        rows = [RowIn(i, m, [f"DEMO-{i}"]) for i, m in enumerate([7, 52, 100, 33, 240, 61], 1)]
        for mode, dates in (("add", [WED]), ("as_is", [WED]), ("fit", [WED]),
                            ("spread", working_days(WED, MON))):
            p = schedule(rows, mode, dates, Window.default(), busy, x_hours=8)
            self.assertEqual(p.errors, [], mode)
            for e in p.entries:
                self.assertGreaterEqual(e.minutes, 15, mode)
                self.assertEqual(e.minutes % 15, 0, mode)
                self.assertEqual(e.start.minute % 15, 0, mode)
                self.assertFalse(time(13) <= e.start.timetz().replace(tzinfo=None) < time(14), mode)

    def test_window_validation(self):
        with self.assertRaises(ValueError):
            Window(time(9), time(18), time(14), time(13)).validate()
        with self.assertRaises(ValueError):
            Window(time(9, 10), time(18), time(13), time(14)).validate()


class DaysTest(unittest.TestCase):
    def test_working_days(self):
        self.assertEqual(working_days(FRI, MON), [FRI, MON])

    def test_next_free_day(self):
        self.assertEqual(next_free_day(TUE, {TUE: 480}), WED)
        self.assertEqual(next_free_day(TUE, {TUE: 470}), TUE)
        self.assertEqual(next_free_day(FRI, {FRI: 480}), MON)
        self.assertEqual(next_free_day(date(2026, 11, 21), {}), MON)



def at_s(d, hh, mm=0, ss=0):
    return datetime.combine(d, time(hh, mm, ss), TZ)


def spans2(p):
    return [(e.start.strftime("%d %H:%M"), e.minutes) for e in p.entries]


class MutationKillersTest(unittest.TestCase):
    """Тести з мутаційної перевірки 17.11 (M-номери — мутанти, яких вони вбивають)."""
    def test_fit_shrink_never_below_minimum(self):  # M06
        self.assertEqual(fit_minutes({1: 1, 2: 1, 3: 1, 4: 1}, 90), {1: 15, 2: 15, 3: 30, 4: 30})
    def test_fit_all_zero_rows(self):  # M09
        # з 24.11 залишок — по кванту по черзі (було {1: 45, 2: 15} — весь першому)
        self.assertEqual(fit_minutes({1: 0, 2: 0}, 60), {1: 30, 2: 30})
    def test_fit_positive_remainder_to_largest_first(self):  # M10
        self.assertEqual(fit_minutes({1: 1, 2: 1, 3: 1}, 60), {1: 30, 2: 15, 3: 15})
    def test_default_tickets_at_least_one(self):  # M12
        self.assertEqual(default_tickets(["A", "B"], 0, {}), ["A"])
    def test_default_tickets_returns_row_order(self):  # M13
        self.assertEqual(default_tickets(["A", "B", "C"], 30, {"B": 60, "A": 30}), ["A", "B"])
    def test_add_after_busy_ending_with_seconds(self):  # M22
        busy = {WED: [(at(WED, 9), at_s(WED, 10, 0, 30))]}
        p = schedule([RowIn(1, 30, ["C"])], "add", [WED], Window.default(), busy)
        self.assertEqual(spans2(p), [("18 10:15", 30)])
    def test_spread_busy_starting_off_grid(self):  # M24
        busy = {WED: [(at(WED, 10, 7), at(WED, 11))]}
        p = schedule([RowIn(1, 75, ["C"])], "spread", [WED], Window.default(), busy)
        self.assertEqual(spans2(p), [("18 09:00", 60), ("18 11:00", 15)])
    def test_add_after_busy_past_window_end(self):  # M30
        busy = {WED: [(at(WED, 9), at(WED, 18, 30))]}
        p = schedule([RowIn(1, 30, ["C"])], "add", [WED], Window.default(), busy, rebalance=False)
        self.assertEqual(spans2(p), [("18 18:30", 30)])
    def test_no_note_for_single_piece(self):  # M35
        p = schedule([RowIn(1, 60, ["C"])], "add", [WED], Window.default(), {})
        self.assertEqual(p.notes, [])
    def test_as_is_exactly_capacity_no_warning(self):  # M42
        p = schedule([RowIn(1, 480, ["C"])], "as_is", [WED], Window.default(), {})
        self.assertEqual(p.warnings, [])
    def test_as_is_touching_busy_no_overlap_warning(self):  # M44
        busy = {WED: [(at(WED, 10), at(WED, 11))]}
        p = schedule([RowIn(1, 60, ["C"])], "as_is", [WED], Window.default(), busy)
        self.assertEqual(p.warnings, [])
    def test_spread_not_enough_returns_no_entries(self):  # M45
        p = schedule([RowIn(1, 600, ["C"])], "spread", [WED], Window.default(), {})
        self.assertEqual(p.entries, [])
    def test_fit_default_x_is_8h(self):  # M49
        p = schedule([RowIn(1, 60, ["C"])], "fit", [WED], Window.default(), {})
        self.assertEqual(p.after, {1: 480})
    def test_before_is_raw_minutes(self):  # M50
        p = schedule([RowIn(1, 7, ["C"])], "add", [WED], Window.default(), {})
        self.assertEqual(p.before, {1: 7})
    def test_manual_split_drops_non_positive(self):  # M51
        r = RowIn(1, 60, ["A", "B"], split={"A": 60, "B": -15})
        p = schedule([r], "add", [WED], Window.default(), {})
        self.assertEqual(p.after, {1: 60})
    def test_fit_manual_split_mismatch_warns(self):  # M52
        r = RowIn(1, 60, ["A"], split={"A": 60})
        p = schedule([r], "fit", [WED], Window.default(), {}, x_hours=2)
        self.assertTrue(any("не дорівнює X" in w for w in p.warnings))
    def test_window_zero_length_lunch_valid(self):  # M55
        Window(time(9), time(18), time(13), time(13)).validate()



class ProjectParamsTest(unittest.TestCase):
    """Параметри дня з проєкту: пояс, вікно, робочі дні, норма."""

    def test_tz_and_window_from_project(self):
        from zoneinfo import ZoneInfo
        kyiv = ZoneInfo("Europe/Kyiv")
        w = Window(time(10), time(19), time(14), time(15))
        p = schedule([RowIn(1, 300, ["X-1"])], "add", [WED], w, {}, tz=kyiv)
        self.assertEqual([(e.start.astimezone(kyiv).strftime("%H:%M"), e.minutes) for e in p.entries],
                         [("10:00", 240), ("15:00", 60)])
        self.assertEqual(p.entries[0].start.utcoffset().total_seconds(), 7200)

    def test_spread_custom_workdays_and_cap(self):
        sat = date(2026, 11, 21)
        mon_sat = frozenset(range(6))
        days = working_days(FRI, MON, mon_sat)
        self.assertEqual(days, [FRI, sat, MON])
        busy = {FRI: [(at(FRI, 9), at(FRI, 10))]}
        p = schedule([RowIn(1, 600, ["X-1"])], "spread", days, Window.default(), busy,
                     workdays=mon_sat, day_cap=360)
        self.assertEqual(p.errors, [])
        self.assertEqual(spans(p), [("20 10:00", 180, 1, "X-1"), ("20 14:00", 120, 1, "X-1"),
                                    ("21 09:00", 240, 1, "X-1"), ("21 14:00", 60, 1, "X-1")])

    def test_add_over_norm_warns(self):
        busy = {WED: [(at(WED, 9), at(WED, 13))]}
        p = schedule([RowIn(1, 180, ["X-1"])], "add", [WED], Window.default(), busy, day_cap=360, rebalance=False)
        self.assertTrue(any("норми" in w for w in p.warnings))

    def test_next_free_day_custom(self):
        sat = date(2026, 11, 21)
        self.assertEqual(next_free_day(FRI, {FRI: 360}, cap=360, workdays=frozenset(range(6))), sat)

    def test_non_workday_warns(self):
        p = schedule([RowIn(1, 60, ["X-1"])], "add", [MON], Window.default(), {}, workdays=frozenset({1, 2}))
        self.assertTrue(any("неробоч" in w for w in p.warnings))



# ---- з повторної мутаційної перевірки 17.11 (N-номери — мутанти wl-mut2) ----
KYIV = ZoneInfo("Europe/Kyiv")
KYIV_W = Window(time(10), time(19), time(14), time(15))


def k(d, hh, mm=0):
    return datetime.combine(d, time(hh, mm), KYIV)


def local_spans(p):
    """Час запису як його бачить проєкт: годинник і зсув самого datetime, без перерахунку."""
    return [(e.start.strftime("%H:%M %z"), e.minutes) for e in p.entries]


class ProjectTzTest(unittest.TestCase):
    def test_spread_uses_project_tz_window_and_offset(self):  # N18, N04, N19, N02
        busy = {WED: [(k(WED, 10), k(WED, 12))]}
        p = schedule([RowIn(1, 240, ["X-1"])], "spread", [WED], KYIV_W, busy, tz=KYIV)
        self.assertEqual(p.errors, [])
        self.assertEqual(local_spans(p), [("12:00 +0200", 120), ("15:00 +0200", 120)])

    def test_add_overflow_tail_and_end_warning_in_project_tz(self):  # N07, N47, N45, N02
        busy = {WED: [(k(WED, 10), k(WED, 18, 30))]}
        p = schedule([RowIn(1, 60, ["X-1"])], "add", [WED], KYIV_W, busy, tz=KYIV, rebalance=False)
        self.assertEqual(local_spans(p), [("18:30 +0200", 30), ("19:00 +0200", 30)])
        self.assertTrue(any("за 19:00" in w for w in p.warnings), p.warnings)


class TargetTest(unittest.TestCase):
    def test_target_is_fit_result_not_manual_split(self):  # N28, N29
        r = RowIn(1, 60, ["A"], split={"A": 60})
        p = schedule([r], "fit", [WED], Window.default(), {}, x_hours=2)
        self.assertEqual(p.target, {1: 120})
        self.assertEqual(p.after, {1: 60})

    def test_target_is_rounded_hours_in_add(self):  # N28, N29
        p = schedule([RowIn(1, 7, ["A"])], "add", [WED], Window.default(), {})
        self.assertEqual(p.target, {1: 15})


class NormTest(unittest.TestCase):
    def test_as_is_warns_over_project_norm(self):  # N33, N40
        p = schedule([RowIn(1, 420, ["A"])], "as_is", [WED], Window.default(), {}, day_cap=360)
        self.assertIn("Разом 7 год — понад 6 год норми дня", p.warnings)

    def test_as_is_norm_ignores_already_logged(self):  # N38
        busy = {WED: [(datetime.combine(WED, time(9), ZoneInfo("Europe/Warsaw")),
                       datetime.combine(WED, time(10), ZoneInfo("Europe/Warsaw")))]}
        p = schedule([RowIn(1, 480, ["A"])], "as_is", [WED], Window.default(), busy)
        self.assertFalse(any(w.startswith("Разом із залогованим") for w in p.warnings), p.warnings)

    def test_add_norm_warning_text_counts_logged_and_project_norm(self):  # N41, N42
        w = ZoneInfo("Europe/Warsaw")
        busy = {WED: [(datetime.combine(WED, time(9), w), datetime.combine(WED, time(13), w))]}
        p = schedule([RowIn(1, 180, ["A"])], "add", [WED], Window.default(), busy, day_cap=360, rebalance=False)
        self.assertIn("Разом із залогованим 7 год — понад 6 год норми дня", p.warnings)



if __name__ == "__main__":
    unittest.main()
