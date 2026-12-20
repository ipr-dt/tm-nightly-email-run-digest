# TM nightly run → weekly HubSpot ticket

Copies the nightly trademark run emails into one HubSpot ticket per week, so CX no longer has to find them in HubSpot spam.

Plan and decisions: [Notion – Collect all Trademark skipped Invoice / RNOT in HS ticket](https://app.notion.com/p/42fff6354f858099b6b7cb9c622f1273)

## What it does

1. Reads the emails from `back-end-admin@patentrenewal.com` to help@ (HubSpot Help desk → Spam) with the subjects
   - `Automatic trademark RenewalNotification creation for <date>`
   - `Automatic trademark Invoice creation for <date>`
2. Each night has two messages per subject. The ~00:00 one lists only the test company `AIP Genius Test FZ-LLC` (another environment) and is left out. The later one is the prod run and is used.
3. Keeps one ticket per week (email dates Tuesday to Monday) in CX>OX/LT, stage AWAITING CX, owner DT:
   - **Description**: the causes, in the email's exact wording, with the company and trademark cases under each (all cases of the week, no duplicates).
   - **Notes**: one note per email date with that night's prod-run text of both emails. A night with no email gets a "No prod run email found" note.
4. Posts once per email date in #trademark-ops: the email date, the ticket (linked) and ✅ / ⚠️ per email. No case refs or company names. A failed run posts ❌ with a link to the run.
5. Runs every morning: a Claude cloud scheduled task at 05:00, 07:00 and 08:30 Copenhagen, plus GitHub Actions at 10:00 UTC as a backstop. Each run is safe to repeat: it finds the week's ticket and notes, and only adds what is missing. It also checks the previous week, so a missed Monday is caught up on Tuesday.

## Public repo rules

- No data in the repo. Test data uses made-up companies and refs.
- Logs show counts only, never case refs, company names or email text (Actions logs of a public repo are public).
- Claude cloud environment `tm-nightly-run`: the HubSpot token is a **network secret** for `api.hubapi.com` (header `Authorization`, prefix `Bearer`), so sessions never see it; `HUBSPOT_ACCESS_TOKEN` is left unset there. `SLACK_WEBHOOK_URL` is an environment variable.
- GitHub secrets (until cutover): `HUBSPOT_ACCESS_TOKEN` (private app token with `conversations.read` and `tickets`; if it is ever rotated, update it here too) and `SLACK_WEBHOOK_URL` (#trademark-ops incoming webhook).

## Run it

```bash
python -m unittest discover -s tests
HUBSPOT_ACCESS_TOKEN=... python src/digest.py --dry-run --week 2026-12-01 --out ./out   # local only: writes the ticket + notes as text
python src/digest.py                                                                   # real run (what the schedule does)
```

`--post-date 2026-12-07` (re)sends only the Slack post for that email date. `--now 2026-12-07T08:00` acts as if it were that Copenhagen time (testing).

The Claude cloud scheduled task follows [TASK.md](TASK.md): tests → script → counts-only summary; on failure it sends the ❌ post and stops.

No dependencies beyond the Python 3.11 standard library.
