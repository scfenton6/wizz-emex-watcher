# Wizz EMEX pilot-slot watcher

Watches the Wizz Air EMEX recruiting portal and sends a **Telegram** alert when a
new bookable cadet event appears. Alert-only — you book manually on the page.

An event counts as an **open spot** when the portal reports
`bookedNumber < capacity` for a future event whose text matches the filter in
`cron_config.json`. You're alerted once per newly opened event (an event that
fills up and later reopens alerts again).

## How it runs

Google Cloud project `emex-watcher`, region `europe-west1`:

- **Cloud Scheduler** job `emex-watcher-every-5m` calls the function every 5 min.
- **Cloud Run function** `emex-watcher` runs `gh_check.py` once per call
  (`cloud/main.py` is the HTTP entry point).
- **Cloud Storage** bucket `emex-watcher-emex-watcher-state` holds `state.json`
  (which event IDs were open on the last run).
- **Secret Manager** holds `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`, exposed
  to the function as env vars.

## Files

| File | Purpose |
|---|---|
| `gh_check.py` | Fetch events, filter, diff against state, alert |
| `cron_config.json` | Portal URL, `event_type_filter`, `notify_existing_on_start` |
| `cloud/main.py` | Cloud Run function entry point |
| `cloud/requirements.txt` | Function dependencies (`functions-framework`) |
| `cloud/deploy.sh` | Creates/updates all the Google Cloud resources |

## Deploy / redeploy

From Git Bash, after any change to `gh_check.py` or `cron_config.json`:

```bash
PROJECT=emex-watcher bash cloud/deploy.sh
```

It's idempotent. Secrets are only prompted for if they don't exist yet. To
enable email alerts, add `GMAIL_USER GMAIL_APP_PASSWORD GMAIL_TO` to the
`SECRETS=(...)` list in `cloud/deploy.sh` and redeploy.

## Monitoring

```bash
# When the job last ran, next run, and whether it succeeded (status {} = OK)
gcloud scheduler jobs describe emex-watcher-every-5m --location europe-west1 --project emex-watcher \
  --format="yaml(lastAttemptTime,scheduleTime,status)"

# Recent logs
gcloud functions logs read emex-watcher --region europe-west1 --project emex-watcher --gen2 --limit 20

# Run a check right now
gcloud scheduler jobs run emex-watcher-every-5m --location europe-west1 --project emex-watcher

# Current state
gcloud storage cat gs://emex-watcher-emex-watcher-state/state.json
```

Log lines to look for: `N events, M open-matching: [...]` every run,
`OPEN SPOT: ...` + `Telegram alert sent.` on a new opening, `ERROR: ...` if the
portal request fails (e.g. the API changed).

## Running locally

```bash
python gh_check.py
```

Without `STATE_BUCKET` set it uses a local `state.json`; set
`TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` to send alerts.

## Tests

```bash
python -m unittest discover tests
```

Replays real portal events (`tests/events_fixture.json`, a snapshot of every
cadet event across bases plus a sample of others) through `gh_check.main()` with
alerts stubbed out — nothing is sent. Checks that every real Malta and Hungary cadet event
alerts when it opens, other bases/roles don't, an open slot alerts only once,
reopened slots alert again, and past events are ignored. Uses the real
`cron_config.json`, so run it after changing the filter.

## How the check works

`gh_check.py` calls the portal's public OData API directly (no login):

```
GET https://emexprod-c6t5hv8lbf.dispatcher.hana.ondemand.com/sf_bcs/odata/v2/cust_REC_EMEX_Event
    ?$format=json&$top=500&$orderby=cust_EMEX_start desc&$select=...
```

The 500 latest-starting events cover all upcoming ones. Each filter entry (e.g.
`"WAM CDT"`) matches an event if all its words appear in the event's type,
subtype, name, time or info text (case-insensitive).
