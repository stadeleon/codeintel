"""standup.day_text against DESIGN §4: the closed-day report in Ukrainian, deterministic, no LLM, no Jira."""
import copy
import re
import unittest

import standup
from day_fixture import big_day, c, iv, snapshot
from standup import hm

GOLDEN = """Підсумок дня: субота, 28.11.2026
Фактичний час дня: 7 год 18 хв (09:12–24:00, перекриття пораховано один раз).
За тікетами разом: 9 год 33 хв — більше за фактичний час, бо 2 год 15 хв роботи йшли паралельно (кілька агентів).

Зроблено:
- SMP-35 — 6 год 23 хв: Генератор: крок «Підготовка до стріму».
  Крок підготовки до стріму: тло SAM, рот і очі з колекції.
  Довга.
  Коміти: e724d0f docs(SMP-35): design.md і tasks.md; a1a1a1a feat(SMP-35): крок підготовки; b2b2b2b fix(SMP-35): тло SAM; ще 2.
- SMP-38 — 2 год 15 хв: Повторні спроби.
  Правлено руками.
  Повторні спроби показати активний образ.
- SMP-01 — 30 хв: Оцінка з комітів.
- Без тікета — 25 хв: Реєстр оверлею: sample індексується з dev.

Коміти без записаного часу:
- SMP-40: 3 (aad08b9 docs(SMP-40): бриф макета; a2a2a2a docs(SMP-40): макет; a3a3a3a docs(SMP-40): ок).
- інше: 1 (f5f5f5f chore: оновлено залежності).

Робиться (запис відкритий на кінець дня, триває далі):
- SMP-35 — запис #430 з 21:30.

Примітки:
- Робота #301 — оцінка з дат комітів (seed).
- Робота #377: години правлено вручну (3 год) — у дні враховано фактичні інтервали.
"""


class HoursFormatTest(unittest.TestCase):
    def test_hm(self):
        cases = {0: "0 хв", -5: "0 хв", 1500: "25 хв", 7500: "2 год 05 хв", 7200: "2 год", 3600: "1 год",
                 60: "1 хв", 59.4 * 60: "59 хв", 3599: "1 год", 90 * 60: "1 год 30 хв", 25 * 3600 + 60: "25 год 01 хв",
                 10: "менше хвилини", 29: "менше хвилини", 30: "1 хв", 31: "1 хв", 89: "1 хв", 90: "2 хв", 150: "3 хв", 29.999: "менше хвилини", 3570: "1 год", 3630: "1 год 01 хв", 3569: "59 хв"}
        for sec, want in cases.items():
            with self.subTest(sec=sec):
                self.assertEqual(hm(sec), want)

    def test_half_minutes_round_up_like_the_page(self):
        # the page uses Math.round (half-up); Python round() would go to even: 30 s -> 0, 150 s -> 2
        for k in range(0, 200):
            self.assertEqual(hm(k * 60 + 30), hm((k + 1) * 60) if k < 200 else None, k)
        self.assertEqual(hm(30), "1 хв")
        self.assertEqual(hm(150), "3 хв")
        self.assertEqual(hm(210), "4 хв")

    def test_minutes_have_two_digits_after_hours(self):
        self.assertEqual(hm(3600 + 5 * 60), "1 год 05 хв")
        self.assertEqual(hm(3600 + 59 * 60), "1 год 59 хв")


class DayTextTest(unittest.TestCase):
    def test_golden_against_design_section_4(self):
        self.assertEqual(standup.day_text(big_day()), GOLDEN)

    def test_deterministic_and_independent_of_dict_order(self):
        s = big_day()
        shuffled = {k: s[k] for k in reversed(list(s))}
        self.assertEqual(standup.day_text(s), standup.day_text(shuffled))
        self.assertEqual(standup.day_text(s), standup.day_text(copy.deepcopy(s)))

    def test_frame_and_trailing_newline(self):
        t = standup.day_text(big_day())
        self.assertTrue(t.startswith("Підсумок дня: субота, 28.11.2026\n"))
        self.assertTrue(t.endswith(".\n") and not t.endswith("\n\n"))

    def test_weekday_names(self):
        for day, name in (("2026-11-28", "субота"), ("2026-11-29", "неділя"), ("2026-11-30", "понеділок"),
                          ("2026-12-02", "середа"), ("2026-12-03", "четвер"), ("2026-12-04", "пʼятниця"),
                          ("2026-12-01", "вівторок")):
            with self.subTest(day=day):
                self.assertIn(f": {name}, ", standup.day_text(snapshot(day, [])).splitlines()[0])

    def test_parallel_line_only_when_ticket_sum_exceeds_actual(self):
        one = snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "A.")])
        sequential = snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "A."),
                                             iv(2, ["SMP-2"], "2026-11-28T11:00", "2026-11-28T12:00", "B.")])
        overlapping = snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "A."),
                                              iv(2, ["SMP-2"], "2026-11-28T10:30", "2026-11-28T11:30", "B.")])
        for s in (one, sequential):
            self.assertNotIn("За тікетами разом", standup.day_text(s))
        t = standup.day_text(overlapping)
        self.assertIn("За тікетами разом: 2 год — більше за фактичний час, бо 30 хв роботи йшли паралельно", t)
        self.assertIn("Фактичний час дня: 1 год 30 хв (10:00–11:30,", t)

    def test_same_ticket_two_overlapping_works_is_not_a_parallel_line(self):
        s = snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T12:00", "A."),
                                    iv(2, ["SMP-1"], "2026-11-28T11:00", "2026-11-28T13:00", "B.")])
        t = standup.day_text(s)
        self.assertNotIn("За тікетами разом", t)
        self.assertIn("- SMP-1 — 3 год:", t)

    def test_batch_gives_each_ticket_full_time_note_and_describes_once(self):
        s = snapshot("2026-11-28", [iv(1, ["SMP-1", "SMP-2", "SMP-3"], "2026-11-28T10:00", "2026-11-28T11:00",
                                       "Релізна пачка.")])
        t = standup.day_text(s)
        self.assertEqual(t.count("Релізна пачка."), 1)
        for key in ("SMP-1", "SMP-2", "SMP-3"):
            self.assertRegex(t, rf"- {key} — 1 год \(пачка")
        self.assertEqual(t.count("час кожному повністю"), 3)
        self.assertEqual(t.count("тікетів: 3"), 3)     # DESIGN §4: «пачка з N тікетів, час кожному повністю»
        self.assertIn("За тікетами разом: 3 год — більше за фактичний час, бо 2 год роботи йшли паралельно", t)
        self.assertLess(t.index("- SMP-1 "), t.index("Релізна пачка."))
        self.assertLess(t.index("Релізна пачка."), t.index("- SMP-2 "))     # under the FIRST ticket

    def test_batch_description_is_not_repeated_when_a_title_replaces_it(self):
        s = snapshot("2026-11-28", [iv(1, ["SMP-1", "SMP-2"], "2026-11-28T10:00", "2026-11-28T11:00", "Пачка.")],
                     titles={"SMP-1": "Перша задача", "SMP-2": "Друга задача"})
        t = standup.day_text(s)
        self.assertIn("- SMP-1 — 1 год (пачка, тікетів: 2; час кожному повністю): Перша задача.", t)
        self.assertIn("- SMP-2 — 1 год (пачка, тікетів: 2; час кожному повністю): Друга задача.", t)
        self.assertEqual(t.count("Пачка."), 1)

    def test_work_without_batch_marker_has_no_pachka_note(self):
        t = standup.day_text(snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "A.")]))
        self.assertNotIn("пачка", t)

    def test_rows_sorted_by_time_desc_then_key_and_ticketless_last(self):
        s = snapshot("2026-11-28", [iv(1, [], "2026-11-28T09:00", "2026-11-28T13:00", "Без."),
                                    iv(2, ["SMP-2"], "2026-11-28T10:00", "2026-11-28T11:00", "b."),
                                    iv(3, ["SMP-1"], "2026-11-28T12:00", "2026-11-28T13:00", "a."),
                                    iv(4, ["SMP-3"], "2026-11-28T14:00", "2026-11-28T15:30", "c.")])
        heads = re.findall(r"^- ([^ ]+ ?[^ ]*) —", standup.day_text(s), re.M)
        self.assertEqual(heads, ["SMP-3", "SMP-1", "SMP-2", "Без тікета"])

    def test_commit_lines_three_subjects_then_more(self):
        commits = [c(f"{i:08x}", "10:00", ["SMP-1"], f"fix(SMP-1): n{i}") for i in range(1, 7)]
        s = snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "A.")], commits)
        line = [x for x in standup.day_text(s).splitlines() if x.strip().startswith("Коміти:")][0]
        self.assertEqual(line.count("fix(SMP-1)"), 3)
        self.assertTrue(line.endswith("; ще 3."))
        two = snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "A.")], commits[:2])
        self.assertNotIn("ще", [x for x in standup.day_text(two).splitlines() if "Коміти:" in x][0])

    def test_commit_sha_is_cut_to_seven_and_long_subject_to_ninety(self):
        long = "x" * 200
        s = snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "A.")],
                     [c("0123456789abcdef", "10:00", ["SMP-1"], long)])
        line = [x for x in standup.day_text(s).splitlines() if "Коміти:" in x][0]
        self.assertIn("0123456 " + "x" * 89 + "…", line)
        self.assertNotIn("0123456789", line)

    def test_commits_without_time_grouped_by_ticket_with_other_last(self):
        s = snapshot("2026-11-28", [], [c("a" * 8, "10:00", ["SMP-9"], "feat(SMP-9): x"), c("b" * 8, "11:00", [], "chore: y"),
                                        c("c" * 8, "12:00", ["SMP-2"], "feat(SMP-2): z")])
        t = standup.day_text(s)
        self.assertLess(t.index("- SMP-2: 1"), t.index("- SMP-9: 1"))
        self.assertLess(t.index("- SMP-9: 1"), t.index("- інше: 1"))
        self.assertIn("Фактичний час дня: 0 хв (записів часу немає).", t)
        self.assertNotIn("Зроблено:", t)

    def test_commit_of_a_ticket_with_time_is_under_that_ticket_not_in_the_loose_list(self):
        s = snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "A.")],
                     [c("a" * 8, "10:00", ["SMP-1"], "feat(SMP-1): x")])
        self.assertNotIn("Коміти без записаного часу", standup.day_text(s))

    def test_open_record_is_in_doing_with_start_time_or_date(self):
        same_day = snapshot("2026-11-28", [iv(7, ["SMP-1"], "2026-11-28T21:30", None, "A.")])
        self.assertIn("- SMP-1 — запис #7 з 21:30.", standup.day_text(same_day))
        carried = snapshot("2026-11-29", [iv(7, ["SMP-1"], "2026-11-28T21:30", None, "A.")])
        self.assertIn("- SMP-1 — запис #7 з 28.11 21:30.", standup.day_text(carried))
        ticketless = snapshot("2026-11-28", [iv(8, [], "2026-11-28T21:30", None, "A.")])
        self.assertIn("- Без тікета — запис #8 з 21:30.", standup.day_text(ticketless))

    def test_no_doing_section_without_open_records(self):
        t = standup.day_text(snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "A.")]))
        self.assertNotIn("Робиться", t)
        self.assertNotIn("Примітки", t)

    def test_notes_override_estimate_and_git_error(self):
        s = snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "A.", override_min=125)],
                     None, error="репозиторій не читається (NotGitRepository)")
        t = standup.day_text(s)
        self.assertIn("- Робота #1: години правлено вручну (2 год 05 хв) — у дні враховано фактичні інтервали.", t)
        self.assertIn("- Коміти недоступні: репозиторій не читається (NotGitRepository).", t)

    def test_git_not_configured_is_not_an_error_note(self):
        t = standup.day_text(snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "A.")]))
        self.assertNotIn("Коміти", t)

    def test_description_is_one_sentence_without_backticks_or_hash_and_with_a_final_period(self):
        s = snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00",
                                       "## Зробив `код`\n  у   два рядки")])
        t = standup.day_text(s)
        self.assertIn("  Зробив код у два рядки.", t.replace("- SMP-1 — 1 год: ", "  "))
        self.assertNotIn("`", t)
        self.assertNotIn("#", t)

    def test_titles_argument_overrides_snapshot_titles(self):
        s = snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "A.")], titles={"SMP-1": "Зі знімка"})
        self.assertIn("- SMP-1 — 1 год: Зі знімка.", standup.day_text(s))
        self.assertIn("- SMP-1 — 1 год: З параметра.", standup.day_text(s, {"SMP-1": "З параметра"}))
        self.assertIn("- SMP-1 — 1 год: A.", standup.day_text(s, {}))

    def test_work_without_description_or_title_ends_with_a_period(self):
        t = standup.day_text(snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "")]))
        self.assertIn("- SMP-1 — 1 год.", t)

    def test_frame_has_no_latin_letters_outside_keys_shas_and_subjects(self):
        s = snapshot("2026-11-28", [iv(1, ["SMP-1"], "2026-11-28T10:00", "2026-11-28T11:00", "Опис українською."),
                                    iv(2, [], "2026-11-28T12:00", None, "Ще один."),
                                    iv(3, ["SMP-3"], "2026-11-28T13:00", "2026-11-28T13:20", "x", override_min=30,
                                       estimate=True)],
                     [], titles={"SMP-1": "Назва"})
        s["parallel_sec"] = 100.0   # force the parallel line too
        s["tickets_sum_sec"] = s["calendar_sec"] + 100
        text = standup.day_text(s)
        stripped = re.sub(r"SMP-\d+", "", text)
        stripped = stripped.replace("Опис", "").replace("x.", "").replace("(seed)", "")
        self.assertIsNone(re.search(r"[A-Za-z]", stripped), re.findall(r"[A-Za-z]+", stripped))

    def test_snapshot_from_closer_has_titles_key_used_when_no_argument(self):
        s = big_day()
        self.assertIn("Генератор: крок «Підготовка до стріму»", standup.day_text(s))
        s["titles"] = {}
        self.assertNotIn("Генератор: крок", standup.day_text(s))


if __name__ == "__main__":
    unittest.main()
