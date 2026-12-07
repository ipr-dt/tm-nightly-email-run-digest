"""Offline tests. All companies and refs here are made up."""
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import digest as dg  # noqa: E402

PROD = """Skipped trademark RenewalNotification(s) needing manual handling:
Acme Ltd: 1 US renewal(s) whose due date our trademark provider does not list, left for manual handling: R-20-T-1000000001-WO-US

Acme Ltd: 2 renewal(s) have no payment date, left for manual handling: R-20-T-1000000002-US, R-20-T-1000000003-EM

Beta AB: 1 renewal(s) have no payment date, left for manual handling: R-20-T-2000000001-CN

Errors while creating trademark RenewalNotification(s):
Gamma Oy: 1 renewal(s) have no ideal send date and were skipped: R-30-T-3000000001-US
"""
TEST_ENV = """Skipped trademark RenewalNotification(s) needing manual handling:
AIP Genius Test FZ-LLC: 2 renewal(s) have no payment date, left for manual handling: R-00-T-9000000001-AE, R-00-T-9000000002-SA
"""


def msg(kind, d, hour_utc, text):
    # sent the evening before the email date (UTC)
    received = datetime(d.year, d.month, d.day, hour_utc, 0, tzinfo=timezone.utc) - timedelta(days=1)
    return dg.Message(kind, d, received, dg.SUBJECTS[kind] + d.isoformat(), text, dg.parse_email(text))


class Week(unittest.TestCase):
    def test_tuesday_to_monday(self):
        self.assertEqual(dg.week_start(date(2026, 12, 7)), date(2026, 12, 1))   # Mon -> Tue before
        self.assertEqual(dg.week_start(date(2026, 12, 1)), date(2026, 12, 1))   # Tue
        self.assertEqual(dg.week_start(date(2026, 12, 8)), date(2026, 12, 8))   # next Tue
        self.assertEqual(dg.ticket_subject(date(2026, 12, 1)),
                         "TM nightly run: skipped cases, week 1 Dec 2026 – 7 Dec 2026")

    def test_due_and_missing(self):
        now = datetime(2026, 12, 3, 3, 0, tzinfo=dg.CPH)
        self.assertEqual(dg.due_dates(date(2026, 12, 1), now),
                         [date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)])
        self.assertFalse(dg.missing_due(date(2026, 12, 3), now))               # before 04:00
        self.assertTrue(dg.missing_due(date(2026, 12, 2), now))


class Parse(unittest.TestCase):
    def test_lines_and_sections(self):
        p = dg.parse_email(PROD)
        self.assertEqual(len(p.lines), 4)
        self.assertEqual(p.unparsed, [])
        self.assertEqual(p.lines[0].cause,
                         "US renewal(s) whose due date our trademark provider does not list, left for manual handling")
        self.assertEqual(p.lines[1].refs, ["R-20-T-1000000002-US", "R-20-T-1000000003-EM"])
        self.assertTrue(p.lines[3].section.startswith("Errors while creating"))

    def test_unknown_line_kept(self):
        p = dg.parse_email("Something new happened to R-20-T-1-US")
        self.assertEqual(len(p.unparsed), 1)

    def test_subject(self):
        self.assertEqual(dg.subject_kind_date("Automatic trademark Invoice creation for 2026-12-07"),
                         ("inv", date(2026, 12, 7)))
        self.assertIsNone(dg.subject_kind_date("Missing deal data"))


class Prod(unittest.TestCase):
    def test_test_env_message_dropped(self):
        d = date(2026, 12, 7)
        early = msg("rnot", d, 23, TEST_ENV)
        late = msg("rnot", d, 23, PROD)
        late.received = early.received.replace(minute=43)
        best = dg.pick_prod([early, late])
        self.assertIs(best[("rnot", d)], late)
        self.assertEqual(dg.pick_prod([early]), {})


class Description(unittest.TestCase):
    def test_union_without_duplicates(self):
        start = date(2026, 12, 1)
        d1, d2 = date(2026, 12, 1), date(2026, 12, 2)
        prod = {("rnot", d1): msg("rnot", d1, 23, PROD), ("rnot", d2): msg("rnot", d2, 23, PROD),
                ("inv", d1): msg("inv", d1, 23, "")}
        text = dg.build_description(start, [d1, d2], prod)
        self.assertEqual(text.count("R-20-T-1000000002-US"), 1)
        self.assertIn("RenewalNotification 2 of 2, Invoice 1 of 2", text)
        self.assertIn("Missing: 2026-12-02", text)
        self.assertIn("2. renewal(s) have no payment date, left for manual handling (3 cases)", text)
        self.assertIn("[Errors while creating trademark RenewalNotification(s)]", text)
        self.assertNotIn("AIP Genius", text)


class Notes(unittest.TestCase):
    def test_roundtrip(self):
        d = date(2026, 12, 7)
        text = dg.note_text(d, {"rnot": msg("rnot", d, 23, PROD)})
        self.assertEqual(dg.classify_note(dg.to_html(text)), (d, "run"))
        miss = dg.missing_note_text(d).replace("{checked}", "x")
        self.assertEqual(dg.classify_note(dg.to_html(miss)), (d, "missing"))
        self.assertIsNone(dg.classify_note("<p>Some other note</p>"))
        self.assertIn("No prod run email found.", text)      # invoice part absent


class Slack(unittest.TestCase):
    def test_post(self):
        d = date(2026, 12, 7)
        m = msg("rnot", d, 23, PROD)          # 23:00 UTC the day before = 00:00 CET
        text = dg.slack_post_text(d, {"rnot": m}, dg.ticket_subject(date(2026, 12, 1)), dg.ticket_url("123"))
        self.assertIn("email date 2026-12-07", text)
        self.assertIn("<https://app.hubspot.com/contacts/8124475/record/0-5/123|TM nightly run", text)
        self.assertIn("RenewalNotification email ✅ 00:00", text)
        self.assertIn("Invoice email ⚠️ not found", text)
        self.assertNotIn("R-20-T-", text)       # no case data in Slack
        self.assertNotIn("Acme", text)

    def test_no_webhook_is_not_fatal(self):
        import os
        os.environ.pop(dg.SLACK_ENV, None)
        self.assertFalse(dg.send_slack("x"))


if __name__ == "__main__":
    unittest.main()
