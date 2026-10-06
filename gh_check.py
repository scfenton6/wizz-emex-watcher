import json
import os
import re
import smtplib
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "cron_config.json"
STATE_PATH = ROOT / "state.json"

ODATA_PATH = "/sf_bcs/odata/v2/"
EVENT_ENTITY = "cust_REC_EMEX_Event"
USER_AGENT = "Mozilla/5.0 (compatible; emex-watcher/1.0)"

# When set (Cloud Run), state lives in gs://$STATE_BUCKET/$STATE_OBJECT instead of state.json.
STATE_BUCKET = os.environ.get("STATE_BUCKET")
STATE_OBJECT = os.environ.get("STATE_OBJECT", "state.json")
METADATA_TOKEN_URL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"


def log(msg):
    print(f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S}Z  {msg}", flush=True)


def service_root(url):
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{ODATA_PATH}"


def send_telegram(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat_id):
        return
    try:
        payload = urllib.parse.urlencode(
            {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
        ).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=payload)
        urllib.request.urlopen(req, timeout=15).read()
        log("Telegram alert sent.")
    except Exception as exc:
        log(f"Telegram send failed: {exc}")


def send_email(subject, body):
    user = os.environ.get("GMAIL_USER")
    pw = os.environ.get("GMAIL_APP_PASSWORD")
    to = os.environ.get("GMAIL_TO", user)
    if not (user and pw):
        return
    try:
        msg = EmailMessage()
        msg["From"] = user
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        with smtplib.SMTP(os.environ.get("SMTP_HOST", "smtp.gmail.com"),
                          int(os.environ.get("SMTP_PORT", "587")), timeout=20) as s:
            s.starttls()
            s.login(user, pw)
            s.send_message(msg)
        log("Email alert sent.")
    except Exception as exc:
        log(f"Email send failed: {exc}")


def notify(url, events):
    lines = ["\U0001F6A8 Wizz EMEX: open pilot spot(s) detected!\n"]
    for e in events:
        lines.append(f"- {e['label']}  ({e['free']} free)")
    lines.append("\nBook now:\n" + url)
    text = "\n".join(lines)
    send_telegram(text)
    send_email("Wizz EMEX: open pilot spot!", text)


def gcs_token():
    req = urllib.request.Request(METADATA_TOKEN_URL, headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))["access_token"]


def read_state_text():
    if not STATE_BUCKET:
        return STATE_PATH.read_text(encoding="utf-8") if STATE_PATH.exists() else None
    url = (f"https://storage.googleapis.com/storage/v1/b/{STATE_BUCKET}/o/"
           f"{urllib.parse.quote(STATE_OBJECT, safe='')}?alt=media")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {gcs_token()}"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def write_state_text(text):
    if not STATE_BUCKET:
        STATE_PATH.write_text(text, encoding="utf-8")
        return
    url = (f"https://storage.googleapis.com/upload/storage/v1/b/{STATE_BUCKET}/o?"
           + urllib.parse.urlencode({"uploadType": "media", "name": STATE_OBJECT}))
    req = urllib.request.Request(url, data=text.encode("utf-8"), method="POST", headers={
        "Authorization": f"Bearer {gcs_token()}",
        "Content-Type": "application/json",
    })
    urllib.request.urlopen(req, timeout=15).read()


def parse_odata_date(value):
    if not value:
        return None
    m = re.search(r"/Date\((-?\d+)", str(value))
    if m:
        return datetime.fromtimestamp(int(m.group(1)) / 1000, tz=timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def to_int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def fetch_events(root):
    query = {
        "$format": "json",
        "$top": "500",
        "$orderby": "cust_EMEX_start desc",
        "$select": (
            "externalCode,externalName,cust_EMEX_eventType,cust_EMEX_pilotEventSubtype,"
            "cust_EMEX_bookedNumber,cust_EMEX_capacity,cust_EMEX_start,"
            "cust_EMEX_start_text,cust_EMEX_additionalInformation"
        ),
    }
    url = root + EVENT_ENTITY + "?" + urllib.parse.urlencode(query, safe="$ ,")
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    d = data.get("d", data)
    return d.get("results", []) if isinstance(d, dict) else d


def normalize(raw):
    booked = to_int(raw.get("cust_EMEX_bookedNumber"))
    capacity = to_int(raw.get("cust_EMEX_capacity"))
    start = parse_odata_date(raw.get("cust_EMEX_start"))
    etype = raw.get("cust_EMEX_eventType") or ""
    subtype = raw.get("cust_EMEX_pilotEventSubtype") or ""
    name = raw.get("externalName") or ""
    start_text = raw.get("cust_EMEX_start_text") or ""
    info = raw.get("cust_EMEX_additionalInformation") or ""
    label = name or " / ".join(p for p in [str(etype), str(subtype)] if p) or str(raw.get("externalCode"))
    if start_text:
        label = f"{label} ({start_text})"
    return {
        "code": str(raw.get("externalCode")),
        "label": label,
        "haystack": f"{etype} {subtype} {name} {start_text} {info}".lower(),
        "booked": booked,
        "capacity": capacity,
        "free": (capacity - booked) if (booked is not None and capacity is not None) else 0,
        "start": start,
    }


def is_open(ev):
    if ev["booked"] is None or ev["capacity"] is None:
        return False
    if ev["start"] and ev["start"] < datetime.now(timezone.utc):
        return False
    return ev["booked"] < ev["capacity"]


def matches_filter(ev, needles):
    if not needles:
        return True
    h = ev["haystack"]
    return any(all(tok in h for tok in n.lower().split()) for n in needles)


def main():
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    url = cfg["url"]
    needles = cfg.get("event_type_filter", [])
    notify_existing = bool(cfg.get("notify_existing_on_start", False))
    root = service_root(url)

    events = [normalize(r) for r in fetch_events(root)]
    open_matches = [e for e in events if is_open(e) and matches_filter(e, needles)]
    current = {e["code"] for e in open_matches}
    log(f"{len(events)} events, {len(open_matches)} open-matching: {sorted(current) or '[]'}")

    state = {}
    raw_state = read_state_text()
    if raw_state:
        try:
            state = json.loads(raw_state)
        except json.JSONDecodeError:
            state = {}
    seeded = state.get("seeded", False)
    previous = set(state.get("open", []))

    if not seeded and not notify_existing:
        log(f"First run: seeding {len(current)} already-open slot(s) silently.")
    else:
        new = [e for e in open_matches if e["code"] not in previous]
        if new:
            for e in new:
                log(f"OPEN SPOT: {e['label']} ({e['free']} free)")
            notify(url, new)
        else:
            log("No new openings.")

    write_state_text(
        json.dumps({"seeded": True, "open": sorted(current),
                    "updated": datetime.now(timezone.utc).isoformat()}, indent=2)
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log(f"ERROR: {exc}")
        sys.exit(1)
