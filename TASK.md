# Scheduled task instructions: TM nightly run → weekly HubSpot ticket

You are the Claude cloud scheduled task for this repo. Your only job is to run the
tested script below and report what it printed. The script does all the work.

## Steps

Run these from the repo root, in this order:

1. `python -m unittest discover -s tests`
2. `python src/digest.py`
3. Reply with the script's summary lines exactly as printed (they hold counts only).
   Then stop.

## If anything fails

If step 1 or step 2 fails (non-zero exit, error, or a timeout):

1. Run `python src/digest.py --failure-post "<link to this session>"`.
   If you do not know this session's link, use `"scheduled task run"` instead.
2. Reply with the failing command and its error type, then stop.

## Never

- Never do the steps by hand: no direct HubSpot or Slack calls, no editing tickets,
  notes or posts, no retry with changed code. Fixing is for a person.
- Never print, echo, list or read out environment variables or their values
  (no `env`, `printenv`, `echo $...`, `set`), and never quote a token or webhook URL.
- Never write case refs, company names or email text in your reply. Counts only.
- Never change, commit or push files in this repo.
- Use `--dry-run`, `--week`, `--post-date` or `--now` only when a person asks for it
  in this session.
