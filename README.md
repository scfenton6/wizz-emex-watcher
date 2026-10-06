# Wizz EMEX pilot-slot watcher

Watches the Wizz Air EMEX recruiting portal and sends a **Telegram + email**
alert when a bookable pilot event appears. Alert-only — you book manually on the
page.

An event counts as an **open spot** when the portal reports
`bookedNumber < capacity` for a future event, which is exactly the rule the site
itself uses to decide what to show you.

There are two ways to run it:

- **GitHub Actions (recommended)** — runs in GitHub's cloud for free, no laptop,
  no server. Checks every ~5 min. Uses `gh_check.py` + `.github/workflows/watch.yml`.
- **Local / your own machine** — `watcher_lite.py` (no dependencies) or
  `watcher.py` (headless browser). Checks every ~10s, but only while the machine
  is awake and online.

---

## Option 1 — GitHub Actions (cloud, free)

### A. Credentials

**Telegram:** message `@BotFather` → `/newbot` → copy the token. Then send your
new bot any message, open
`https://api.telegram.org/bot<token>/getUpdates`, and copy the numeric
`chat.id`.

**Email:** create a Gmail App Password at
https://myaccount.google.com/apppasswords (requires 2-Step Verification). It's
16 characters.

### B. Push this folder to a **private** GitHub repo

Private, because the URL in `cron_config.json` carries your personal invite
token.

```powershell
cd C:\Users\scfen\PythonProjects\wizz-emex-watcher
git init
git add .
git commit -m "EMEX watcher"
git branch -M main
git remote add origin https://github.com/<you>/wizz-emex-watcher.git
git push -u origin main
```

### C. Add repo secrets

Repo → **Settings → Secrets and variables → Actions → New repository secret**:

| Secret | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | BotFather token |
| `TELEGRAM_CHAT_ID` | your numeric chat id |
| `GMAIL_USER` | your Gmail address |
| `GMAIL_APP_PASSWORD` | 16-char app password |
| `GMAIL_TO` | where to send alerts (your email) |

Skip the Telegram pair or the Gmail set to disable that channel.

### D. Set your filter

Edit `cron_config.json` → `event_type_filter` to your base/subtype, e.g.
`["rome"]` or `["budapest"]` or `["WAMDECNTR"]`. Empty = any open pilot slot.
Commit and push.

### E. Turn it on / test

- Repo → **Actions** → enable workflows if prompted.
- Run **EMEX pilot-slot watcher → Run workflow** once. The first run seeds
  current openings silently and writes `state.json`.
- **To prove alerts work:** set `"notify_existing_on_start": true` in
  `cron_config.json`, push, delete `state.json` from the repo, and Run workflow —
  you'll get a Telegram + email alert for everything currently open. Then set it
  back to `false` and push.

After that it runs every ~5 min on its own and alerts only on **new** openings.

> **GitHub notes:**
> - Scheduled runs are best-effort and commonly delayed 5–30 min at the top of
>   the hour; the cron here is offset to off-peak minutes to reduce that.
> - Schedules fire only from the workflow file on the **default branch** (`main`),
>   so merge it to `main` — a schedule on a feature branch never runs.
> - The "auto-disabled after 60 days of inactivity" rule is **public-repos only**.
>   Since this is a **private** repo it does not apply. (If you ever make it
>   public, push something every ~50 days or it silently stops.)
> - For a hard timing guarantee you'd move to a 1-min scheduler (Cloudflare
>   Workers cron, AWS EventBridge) — overkill for a 10–20 min window.

---

## Option 1b — Always-on VM (continuous, tightest timing)

Best when the booking window is short and you don't want scheduler jitter. The
script loops continuously (e.g. every 30s), so an opening is seen within ~1 min.
Works on an **Oracle Cloud Always Free** VM ($0) or any Ubuntu VPS (~$4/mo).

1. Create an **Ubuntu 22.04+** VM and SSH in. (Python 3 is preinstalled; the
   script has no other dependencies.)

2. From your laptop, copy the project up and set your config:

   ```powershell
   scp -r C:\Users\scfen\PythonProjects\wizz-emex-watcher ubuntu@<vm-ip>:~/emex
   ```

   On the VM:

   ```bash
   cd ~/emex
   cp config.example.json config.json
   nano config.json      # fill Telegram + Gmail, set "event_type_filter" and "poll_seconds": 30
   ```

3. Install it as a service (auto-starts on boot, auto-restarts on crash):

   ```bash
   sudo bash deploy/setup.sh
   ```

4. Watch it:

   ```bash
   journalctl -u emex-watcher -f
   ```

To change settings later: edit `/opt/emex-watcher/config.json`, then
`sudo systemctl restart emex-watcher`.

> On restart the "already alerted" memory resets, but the first cycle re-seeds
> current openings silently, so a reboot never spams you.

---

## Option 2 — Local

```powershell
cd C:\Users\scfen\PythonProjects\wizz-emex-watcher
copy config.example.json config.json   # then fill in creds + filter
python watcher_lite.py                  # no dependencies, checks every ~10s
```

`watcher.py` is the heavier headless-browser variant (needs
`pip install -r requirements.txt` + `playwright install chromium`); only useful
if the portal ever starts requiring a real browser session, which it currently
does not.

Logs go to `watcher.log`. Stop with `Ctrl+C`.

---

## Finding your filter value

Both runners log every open subtype they see, e.g.
`Open subtype available: RECEMEXPILOT/WAMDECNTR  e.g. 17 NOVEMBER 2026 WAM NTR DEC ROME`.
Pick the base (ROME / BUDAPEST) or subtype code that's yours and put it in the
filter.

## Notes

- The URL's token scopes events to a candidacy. The shared link works for
  reading the event list; for a view that matches your exact eligibility, use
  your own personal invite link.
- Alert-only. It does **not** auto-book — when alerted you still book on the page
  (you have roughly 10–20 min based on past releases).
