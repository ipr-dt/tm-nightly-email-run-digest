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
        self.assertEqual(dg.classify_note(dg.to_html(text)), (d, frozenset({"rnot"})))
        miss = dg.missing_note_text(d).replace("{checked}", "x")
        self.assertEqual(dg.classify_note(dg.to_html(miss)), (d, frozenset()))
        self.assertIsNone(dg.classify_note("<p>Some other note</p>"))
        self.assertIn("No prod run email found.", text)      # invoice part absent


    def test_both_kinds_read_back(self):
        d = date(2026, 12, 7)
        text = dg.note_text(d, {"rnot": msg("rnot", d, 23, PROD), "inv": msg("inv", d, 23, "")})
        self.assertEqual(dg.classify_note(dg.to_html(text)), (d, frozenset({"rnot", "inv"})))

    def test_follow_up_holds_only_the_late_email(self):
        d = date(2026, 12, 7)
        text = dg.note_text(d, {"inv": msg("inv", d, 23, "")}, follow_up=True)
        self.assertIn("Added later", text)
        self.assertNotIn("RenewalNotification", text)
        self.assertNotIn("No prod run email found", text)
        self.assertEqual(dg.classify_note(dg.to_html(text)), (d, frozenset({"inv"})))


D = date(2026, 12, 15)                                   # a Tuesday
NOW = datetime(2026, 12, 15, 5, 0, tzinfo=dg.CPH)


class PlanNotes(unittest.TestCase):
    """F4: a date is done only when both emails are on its notes."""

    def prod(self, *kinds):
        return {(k, D): msg(k, D, 23, PROD if k == "rnot" else "") for k in kinds}

    def test_both_in_one_note(self):
        notes = dg.plan_notes([D], self.prod("rnot", "inv"), {}, NOW)
        self.assertEqual(len(notes), 1)
        self.assertEqual(dg.classify_note(dg.to_html(notes[0][1]))[1], {"rnot", "inv"})

    def test_only_rnot_then_invoice_later(self):
        first = dg.plan_notes([D], self.prod("rnot"), {}, NOW)
        self.assertEqual(len(first), 1)
        self.assertIn("No prod run email found.", first[0][1])         # invoice not in yet
        have = {D: set(dg.classify_note(dg.to_html(first[0][1]))[1])}
        self.assertEqual(have, {D: {"rnot"}})
        second = dg.plan_notes([D], self.prod("rnot", "inv"), have, NOW)
        self.assertEqual(len(second), 1)
        self.assertIn("Invoice creation", second[0][1])
        self.assertNotIn("RenewalNotification creation", second[0][1])  # not repeated
        have[D] |= dg.classify_note(dg.to_html(second[0][1]))[1]
        self.assertEqual(dg.plan_notes([D], self.prod("rnot", "inv"), have, NOW), [])

    def test_only_invoice_then_rnot_later(self):
        first = dg.plan_notes([D], self.prod("inv"), {}, NOW)
        have = {D: set(dg.classify_note(dg.to_html(first[0][1]))[1])}
        second = dg.plan_notes([D], self.prod("rnot", "inv"), have, NOW)
        self.assertEqual(len(second), 1)
        self.assertIn("RenewalNotification creation", second[0][1])
        self.assertNotIn("Invoice creation", second[0][1])

    def test_missing_note_then_emails(self):
        miss = dg.plan_notes([D], {}, {}, NOW)                          # 05:00, nothing in
        self.assertEqual(len(miss), 1)
        self.assertIn("No prod run email found for", miss[0][1])
        have = {D: set(dg.classify_note(dg.to_html(miss[0][1]))[1])}   # {} -> empty set
        self.assertEqual(dg.plan_notes([D], {}, have, NOW), [])         # no second "missing"
        full = dg.plan_notes([D], self.prod("rnot", "inv"), have, NOW)
        self.assertEqual(len(full), 1)
        self.assertNotIn("Added later", full[0][1])                     # first note with email text
        self.assertEqual(dg.classify_note(dg.to_html(full[0][1]))[1], {"rnot", "inv"})

    def test_old_style_notes_count_as_done(self):
        # notes written before this change hold both sections with "Received:" lines
        old = dg.note_text(D, {"rnot": msg("rnot", D, 23, PROD), "inv": msg("inv", D, 23, "")})
        have = {D: set(dg.classify_note(dg.to_html(old))[1])}
        self.assertEqual(dg.plan_notes([D], self.prod("rnot", "inv"), have, NOW), [])


class FakeHubSpot:
    def __init__(self):
        self.tickets, self.notes = {}, {}

    def find_ticket(self, subject):
        return next((i for i, s in self.tickets.items() if s == subject), None)

    def create_ticket(self, subject, description):
        tid = str(len(self.tickets) + 1)
        self.tickets[tid], self.notes[tid] = subject, []
        return tid

    def update_description(self, ticket_id, description):
        pass

    def ticket_notes(self, ticket_id):
        return list(self.notes.get(ticket_id, []))

    def add_note(self, ticket_id, text, when):
        self.notes[ticket_id].append(dg.to_html(text))


class RunWeek(unittest.TestCase):
    def test_05_07_0830_runs(self):
        import os
        os.environ.pop(dg.SLACK_ENV, None)
        hs, start = FakeHubSpot(), dg.week_start(D)
        rnot, inv = msg("rnot", D, 23, PROD), msg("inv", D, 23, "")
        dg.run_week(hs, start, NOW, [rnot], False, None)                # 05:00: RNOT only
        dg.run_week(hs, start, NOW, [rnot, inv], False, None)           # 07:00: invoice in
        dg.run_week(hs, start, NOW, [rnot, inv], False, None)           # 08:30: nothing new
        notes = [dg.from_html(n) for n in hs.notes["1"]]
        self.assertEqual(len(notes), 2)
        self.assertEqual(sum(n.count("=== Automatic trademark RenewalNotification") for n in notes), 1)
        self.assertEqual(sum(n.count("Received:") for n in notes), 2)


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


class Auth(unittest.TestCase):
    """The token header is sent only when the script has a token (else the network secret adds it)."""

    def headers_sent(self, token):
        sent = {}

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b"{}"

        def fake_urlopen(req, timeout=None):
            sent.update({k.lower(): v for k, v in req.header_items()})
            return Resp()

        orig = dg.urllib.request.urlopen
        dg.urllib.request.urlopen = fake_urlopen
        try:
            dg.HubSpot(token).call("GET", "/x")
        finally:
            dg.urllib.request.urlopen = orig
        return sent

    def test_with_token(self):
        self.assertEqual(self.headers_sent("abc")["authorization"], "Bearer abc")

    def test_without_token(self):
        self.assertNotIn("authorization", self.headers_sent(None))


if __name__ == "__main__":
    unittest.main()
