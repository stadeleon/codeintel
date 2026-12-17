"""Pure day arithmetic (dayclose.py): calendar-day totals, union per day and per ticket, DST days, open records."""
import random
import unittest
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import dayclose
from dayclose import Iv, compute, day_bounds, input_hash

TZ = ZoneInfo("Europe/Warsaw")
UTC = timezone.utc
H = 3600


def loc(y, mo, d, h=0, mi=0, s=0, us=0):
    """Local (Warsaw) wall time -> aware UTC."""
    return datetime(y, mo, d, h, mi, s, us, tzinfo=TZ).astimezone(UTC)


def iv(wid, tickets, start, end, **kw):
    return Iv(wid, tuple(tickets), start, end, **kw)


def sec(r, key):
    return next(t.us for t in r.tickets if t.key == key) / 1e6


class SplitAndUnionTest(unittest.TestCase):
    def test_split_across_midnight(self):
        ivs = [iv(1, ["SMP-01"], loc(2026, 11, 27, 22), loc(2026, 11, 28, 2))]
        d1, d2 = compute(date(2026, 11, 27), TZ, ivs), compute(date(2026, 11, 28), TZ, ivs)
        self.assertEqual((d1.calendar_us, d2.calendar_us), (2 * H * 10**6, 2 * H * 10**6))
        self.assertEqual((d1.first, d1.last, d2.first, d2.last), ("22:00", "24:00", "00:00", "02:00"))

    def test_interval_outside_day_ignored(self):
        r = compute(date(2026, 11, 28), TZ, [iv(1, ["SMP-01"], loc(2026, 11, 26, 10), loc(2026, 11, 26, 12))])
        self.assertEqual((r.calendar_us, r.tickets, r.works, r.first, r.last), (0, [], [], None, None))

    def test_parallel_tickets_counted_as_is(self):
        ivs = [iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 12)),
               iv(2, ["SMP-02"], loc(2026, 11, 28, 11), loc(2026, 11, 28, 13))]
        r = compute(date(2026, 11, 28), TZ, ivs)
        self.assertEqual(r.calendar_us, 3 * H * 10**6)
        self.assertEqual((sec(r, "SMP-01"), sec(r, "SMP-02")), (2 * H, 2 * H))
        self.assertEqual((r.tickets_sum_us, r.parallel_us, r.raw_us), (4 * H * 10**6, H * 10**6, 4 * H * 10**6))
        self.assertEqual(r.parallel_segments, [(11 * H * 10**6, 12 * H * 10**6)])

    def test_same_ticket_two_works_is_union_not_sum(self):
        ivs = [iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 12)),
               iv(2, ["SMP-01"], loc(2026, 11, 28, 11), loc(2026, 11, 28, 13))]
        r = compute(date(2026, 11, 28), TZ, ivs)
        self.assertEqual(sec(r, "SMP-01"), 3 * H)
        self.assertEqual((r.parallel_us, r.calendar_us), (0, 3 * H * 10**6))
        self.assertEqual(r.raw_us, 4 * H * 10**6)
        self.assertEqual(r.tickets[0].works, [1, 2])

    def test_batch_gives_each_ticket_full_time(self):
        r = compute(date(2026, 11, 28), TZ, [iv(1, ["SMP-01", "SMP-02"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 12))])
        self.assertEqual((sec(r, "SMP-01"), sec(r, "SMP-02")), (2 * H, 2 * H))
        self.assertEqual(r.calendar_us, 2 * H * 10**6)
        self.assertEqual((r.tickets_sum_us, r.parallel_us), (4 * H * 10**6, 2 * H * 10**6))
        self.assertTrue(all(t.batch for t in r.tickets))

    def test_ticketless_row_is_separate_and_last(self):
        ivs = [iv(1, [], loc(2026, 11, 28, 9), loc(2026, 11, 28, 9, 30)),
               iv(2, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11)),
               iv(3, [], loc(2026, 11, 28, 9, 15), loc(2026, 11, 28, 9, 45))]
        r = compute(date(2026, 11, 28), TZ, ivs)
        self.assertEqual([t.key for t in r.tickets], ["SMP-01", None])
        self.assertEqual(sec(r, None), 45 * 60)   # union of the two ticketless works

    def test_self_overlap_of_one_work_counted_once(self):
        ivs = [iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 12)),
               iv(1, ["SMP-01"], loc(2026, 11, 28, 11), loc(2026, 11, 28, 13))]
        r = compute(date(2026, 11, 28), TZ, ivs)
        self.assertEqual(r.works[0].us, 3 * H * 10**6)
        self.assertEqual(sec(r, "SMP-01"), 3 * H)
        self.assertEqual(r.raw_us, 4 * H * 10**6)

    def test_touching_intervals_merge_without_gap(self):
        ivs = [iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11)),
               iv(2, ["SMP-02"], loc(2026, 11, 28, 11), loc(2026, 11, 28, 12))]
        r = compute(date(2026, 11, 28), TZ, ivs)
        self.assertEqual(r.segments, [(10 * H * 10**6, 12 * H * 10**6)])
        self.assertEqual((r.parallel_us, r.parallel_segments), (0, []))

    def test_no_window_no_rounding_on_a_sunday(self):
        # 23:07-23:52 on a Sunday: no 09-18 window, no 15-minute grid, workdays ignored
        r = compute(date(2026, 11, 29), TZ, [iv(1, ["SMP-01"], loc(2026, 11, 29, 23, 7), loc(2026, 11, 29, 23, 52))])
        self.assertEqual(date(2026, 11, 29).weekday(), 6)
        self.assertEqual(r.calendar_us, 45 * 60 * 10**6)
        self.assertEqual((r.first, r.last), ("23:07", "23:52"))

    def test_microsecond_precision(self):
        r = compute(date(2026, 11, 28), TZ, [iv(1, ["SMP-01"], loc(2026, 11, 28, 10, 0, 0, 250000),
                                                loc(2026, 11, 28, 10, 0, 1, 1))])
        self.assertEqual(r.calendar_us, 750001)
        self.assertEqual(r.to_snapshot()["calendar_sec"], 0.75)

    def test_no_length_cap_long_interval_counted_in_full(self):
        r = compute(date(2026, 11, 28), TZ, [iv(1, ["SMP-01"], loc(2026, 11, 27, 1), loc(2026, 11, 29, 23))])
        self.assertEqual(r.calendar_us, 24 * H * 10**6)


class DstTest(unittest.TestCase):
    def test_bounds_of_dst_days(self):
        for d, hours in ((date(2026, 3, 28), 24), (date(2026, 3, 29), 23), (date(2026, 3, 30), 24),
                         (date(2026, 10, 25), 25), (date(2026, 10, 26), 24)):
            a, b = day_bounds(d, TZ)
            self.assertEqual((b - a) / timedelta(hours=1), hours, d)
            self.assertEqual(a.astimezone(TZ).time().isoformat(), "00:00:00")

    def test_spring_day_is_23h_and_full_day_interval_is_82800_s(self):
        a, b = day_bounds(date(2026, 3, 29), TZ)
        r = compute(date(2026, 3, 29), TZ, [iv(1, ["SMP-01"], a - timedelta(hours=5), b + timedelta(hours=5))])
        self.assertEqual((r.calendar_us, r.day_us), (82_800 * 10**6, 82_800 * 10**6))
        self.assertEqual(r.to_snapshot()["day_seconds"], 82800.0)

    def test_autumn_day_is_25h_and_full_day_interval_is_90000_s(self):
        a, b = day_bounds(date(2026, 10, 25), TZ)
        r = compute(date(2026, 10, 25), TZ, [iv(1, ["SMP-01"], a - timedelta(hours=5), b + timedelta(hours=5))])
        self.assertEqual((r.calendar_us, r.day_us), (90_000 * 10**6, 90_000 * 10**6))

    def test_interval_across_autumn_fallback_counts_three_real_hours(self):
        # 01:30 CEST -> 03:30 CET on 2026-10-25 is 3 real hours (the 02:00-03:00 hour happens twice)
        s = datetime(2026, 10, 25, 1, 30, tzinfo=TZ)   # 01:30 CEST (before the fallback)
        e = datetime(2026, 10, 25, 3, 30, tzinfo=TZ)   # 03:30 CET
        self.assertEqual(e.astimezone(UTC) - s.astimezone(UTC), timedelta(hours=3))
        s_utc, e_utc = datetime(2026, 10, 24, 23, 30, tzinfo=UTC), datetime(2026, 10, 25, 2, 30, tzinfo=UTC)
        r = compute(date(2026, 10, 25), TZ, [iv(1, ["SMP-01"], s_utc, e_utc)])
        self.assertEqual(r.calendar_us, 3 * H * 10**6)

    def test_interval_across_spring_gap_counts_one_real_hour(self):
        # 01:30 CET -> 03:30 CEST on 2026-03-29 is 1 real hour (02:00-03:00 does not exist)
        s_utc, e_utc = datetime(2026, 3, 29, 0, 30, tzinfo=UTC), datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
        r = compute(date(2026, 3, 29), TZ, [iv(1, ["SMP-01"], s_utc, e_utc)])
        self.assertEqual(r.calendar_us, H * 10**6)
        self.assertEqual((r.first, r.last), ("01:30", "03:30"))

    def test_midnight_split_on_dst_boundary_days_sums_to_whole(self):
        a, _ = day_bounds(date(2026, 3, 28), TZ)
        _, e = day_bounds(date(2026, 3, 30), TZ)
        ivs = [iv(1, ["SMP-01"], a, e)]
        total = sum(compute(date(2026, 3, d), TZ, ivs).calendar_us for d in (28, 29, 30))
        self.assertEqual(total, (e - a) // timedelta(microseconds=1))
        self.assertEqual(total, (24 + 23 + 24) * H * 10**6)


class OpenRecordTest(unittest.TestCase):
    def test_open_interval_split_no_cap(self):
        ivs = [iv(1, ["SMP-01"], loc(2026, 11, 24, 8), None)]
        out = {d: compute(date(2026, 11, d), TZ, ivs) for d in (23, 24, 25, 26)}
        self.assertEqual(out[23].calendar_us, 0)
        self.assertEqual(out[24].calendar_us, 16 * H * 10**6)
        self.assertEqual(out[25].calendar_us, 24 * H * 10**6)
        self.assertEqual(out[26].calendar_us, 24 * H * 10**6)
        for d in (24, 25, 26):
            self.assertTrue(out[d].works[0].open_at_midnight, d)
            self.assertEqual(out[d].tickets[0].open_segments, out[d].tickets[0].segments)
        self.assertEqual(out[24].works[0].open_from, "2026-11-24T08:00")

    def test_open_at_close_is_independent_of_close_time(self):
        ivs = [iv(1, ["SMP-01"], loc(2026, 11, 28, 21, 30), None)]
        r = compute(date(2026, 11, 28), TZ, ivs)   # now omitted: a closed day
        self.assertEqual(r.calendar_us, int(2.5 * H * 10**6))
        self.assertTrue(r.works[0].open_at_midnight)

    def test_live_view_of_unfinished_day_stops_at_now(self):
        ivs = [iv(1, ["SMP-01"], loc(2026, 11, 28, 21, 30), None)]
        now = loc(2026, 11, 28, 22, 30)
        self.assertEqual(compute(date(2026, 11, 28), TZ, ivs, now).calendar_us, H * 10**6)
        # a closed day (now past midnight) is not affected by `now`
        self.assertEqual(compute(date(2026, 11, 28), TZ, ivs, loc(2026, 11, 30)).calendar_us, int(2.5 * H * 10**6))

    def test_closed_interval_not_flagged_open(self):
        r = compute(date(2026, 11, 28), TZ, [iv(1, ["SMP-01"], loc(2026, 11, 28, 9), loc(2026, 11, 28, 10))])
        self.assertFalse(r.works[0].open_at_midnight)
        self.assertIsNone(r.works[0].open_from)


class FlagsTest(unittest.TestCase):
    def test_override_ignored_and_flagged(self):
        ivs = [iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11), override_min=180)]
        r = compute(date(2026, 11, 28), TZ, ivs)
        self.assertEqual(r.calendar_us, H * 10**6)   # the 180 minutes are not placed on the calendar
        self.assertEqual(r.flags, [{"kind": "override", "work_id": 1, "override_min": 180}])
        self.assertEqual(r.works[0].override_min, 180)

    def test_estimate_flag(self):
        r = compute(date(2026, 11, 28), TZ, [iv(7, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11), estimate=True)])
        self.assertEqual(r.flags, [{"kind": "estimate", "work_id": 7}])

    def test_no_flags_for_plain_work(self):
        r = compute(date(2026, 11, 28), TZ, [iv(7, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11))])
        self.assertEqual(r.flags, [])


class SnapshotShapeTest(unittest.TestCase):
    def test_snapshot_shape_and_seconds_rounding(self):
        ivs = [iv(412, ["SMP-35"], loc(2026, 11, 28, 9, 12), loc(2026, 11, 28, 9, 12, 1, 234567), description="d")]
        s = compute(date(2026, 11, 28), TZ, ivs).to_snapshot()
        self.assertEqual((s["algo"], s["day"], s["tz"], s["day_seconds"]), (1, "2026-11-28", "Europe/Warsaw", 86400.0))
        self.assertEqual((s["calendar_sec"], s["tickets_sum_sec"], s["raw_sec"], s["parallel_sec"]),
                         (1.235, 1.235, 1.235, 0.0))
        self.assertEqual(s["tickets"][0]["key"], "SMP-35")
        self.assertEqual(s["works"][0]["id"], 412)
        self.assertEqual(s["start_utc"], "2026-11-27T23:00:00Z")
        self.assertIn("segments", s)
        self.assertNotIn("commits", s)   # added by the closer


class PureFunctionTest(unittest.TestCase):
    def ivs(self):
        return [iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 12), description="a"),
                iv(2, ["SMP-02", "SMP-03"], loc(2026, 11, 28, 11), loc(2026, 11, 28, 13), description="b"),
                iv(3, [], loc(2026, 11, 28, 23), None, description="c"),
                iv(1, ["SMP-01"], loc(2026, 11, 28, 15), loc(2026, 11, 28, 16), description="a")]

    def test_order_of_input_changes_neither_result_nor_hash(self):
        base = self.ivs()
        want_snap = compute(date(2026, 11, 28), TZ, base).to_snapshot()
        want_hash = input_hash(date(2026, 11, 28), TZ, base)
        rnd = random.Random(7)
        for _ in range(20):
            shuffled = base[:]
            rnd.shuffle(shuffled)
            self.assertEqual(compute(date(2026, 11, 28), TZ, shuffled).to_snapshot(), want_snap)
            self.assertEqual(input_hash(date(2026, 11, 28), TZ, shuffled), want_hash)

    def test_hash_changes_when_an_interval_end_changes(self):
        base = self.ivs()
        other = base[:]
        other[0] = iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 12, 0, 1), description="a")
        self.assertNotEqual(input_hash(date(2026, 11, 28), TZ, base), input_hash(date(2026, 11, 28), TZ, other))

    def test_hash_changes_with_tickets_flags_and_interval_but_not_description(self):
        d = date(2026, 11, 28)
        a = [iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11), description="x")]
        h = input_hash(d, TZ, a)
        changes = {"ticket reassigned": iv(1, ["SMP-02"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11), description="x"),
                   "estimate flag": iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11), description="x", estimate=True),
                   "end moved": iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11, 0, 1), description="x"),
                   "start moved": iv(1, ["SMP-01"], loc(2026, 11, 28, 9, 59), loc(2026, 11, 28, 11), description="x"),
                   "other work id": iv(2, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11), description="x")}
        for what, v in changes.items():
            with self.subTest(what):
                self.assertNotEqual(h, input_hash(d, TZ, [v]))

    def test_hash_ignores_override_minutes(self):
        d = date(2026, 11, 28)
        a = [iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11), description="x")]
        for minutes in (5, 180, 0):
            b = [iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11), description="x", override_min=minutes)]
            self.assertEqual(input_hash(d, TZ, a), input_hash(d, TZ, b), minutes)
        # ... while the snapshot still flags the override (the note on the day page)
        self.assertEqual(compute(d, TZ, b).flags, [{"kind": "override", "work_id": 1, "override_min": 0}])

    def test_hash_ignores_description_only(self):
        d = date(2026, 11, 28)
        a = [iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11), description="x")]
        b = [iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11), description="completely different")]
        self.assertEqual(input_hash(d, TZ, a), input_hash(d, TZ, b))

    def test_hash_ignores_the_open_flag_when_the_clipped_segment_is_the_same(self):
        d = date(2026, 11, 28)
        still_open = [iv(1, ["SMP-01"], loc(2026, 11, 28, 21), None, description="x")]
        stopped_next_day = [iv(1, ["SMP-01"], loc(2026, 11, 28, 21), loc(2026, 11, 29, 10), description="final")]
        self.assertEqual(input_hash(d, TZ, still_open), input_hash(d, TZ, stopped_next_day))
        stopped_same_day = [iv(1, ["SMP-01"], loc(2026, 11, 28, 21), loc(2026, 11, 28, 22), description="x")]
        self.assertNotEqual(input_hash(d, TZ, still_open), input_hash(d, TZ, stopped_same_day))   # the numbers changed

    def test_hash_ignores_intervals_outside_the_day(self):
        a = [iv(1, ["SMP-01"], loc(2026, 11, 28, 10), loc(2026, 11, 28, 11))]
        b = a + [iv(2, ["SMP-02"], loc(2026, 11, 20, 10), loc(2026, 11, 20, 11))]
        self.assertEqual(input_hash(date(2026, 11, 28), TZ, a), input_hash(date(2026, 11, 28), TZ, b))

    def test_hash_is_hex_sha256_and_algo_is_one(self):
        self.assertEqual(dayclose.ALGO, 1)
        self.assertRegex(input_hash(date(2026, 11, 28), TZ, []), r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
