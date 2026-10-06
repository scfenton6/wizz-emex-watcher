import json
import logging
import random
import re
import smtplib
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
PROFILE_DIR = ROOT / ".profile"
LOG_PATH = ROOT / "watcher.log"

ODATA_PATH = "/sf_bcs/odata/v2/"
EVENT_ENTITY = "cust_REC_EMEX_Event"
RELOAD_EVERY = 30

log = logging.getLogger("emex")


def setup_logging():
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s  %(levelname)-5s  %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.FileHandler(LOG_PATH, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.addHandler(fh)
    log.addHandler(sh)


def load_config():
    if not CONFIG_PATH.exists():
        log.error("config.json not found. Copy config.example.json to config.json and fill it in.")
        sys.exit(1)
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def service_root(url):
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{ODATA_PATH}"


def send_telegram(cfg, text):
    tg = cfg.get("telegram", {})
    if not tg.get("enabled"):
        return
    try:
        payload = urllib.parse.urlencode(
            {"chat_id": tg["chat_id"], "text": text, "disable_web_page_preview": "true"}
        ).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{tg['bot_token']}/sendMessage", data=payload
        )
        urllib.request.urlopen(req, timeout=15).read()
        log.info("Telegram alert sent.")
    except Exception as exc:
        log.error("Telegram send failed: %s", exc)


def send_email(cfg, subject, body):
    em = cfg.get("email", {})
    if not em.get("enabled"):
        return
    try:
        msg = EmailMessage()
        msg["From"] = em["username"]
        msg["To"] = em["to"]
        msg["Subject"] = subject
        msg.set_content(body)
        with smtplib.SMTP(em["smtp_host"], int(em["smtp_port"]), timeout=20) as s:
            s.starttls()
            s.login(em["username"], em["app_password"])
            s.send_message(msg)
        log.info("Email alert sent.")
    except Exception as exc:
        log.error("Email send failed: %s", exc)


def notify(cfg, events):
    lines = ["\U0001F6A8 Wizz EMEX: open pilot spot(s) detected!\n"]
    for e in events:
        lines.append(f"- {e['label']}  (start: {e['start_str']}, {e['free']} free)")
    lines.append("\nBook now:\n" + cfg["url"])
    text = "\n".join(lines)
    send_telegram(cfg, text)
    send_email(cfg, "Wizz EMEX: open pilot spot!", text)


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


def extract_results(body):
    try:
        data = json.loads(body)
    except (TypeError, json.JSONDecodeError):
        return None
    d = data.get("d", data)
    if isinstance(d, dict) and "results" in d:
        return d["results"]
    if isinstance(d, list):
        return d
    if isinstance(d, dict):
        return [d]
    return None


def fetch_events(page, root):
    query = (
        f"{EVENT_ENTITY}?$format=json&$top=500"
        "&$orderby=cust_EMEX_start desc"
        "&$select=externalCode,externalName,cust_EMEX_eventType,"
        "cust_EMEX_pilotEventSubtype,cust_EMEX_bookedNumber,cust_EMEX_capacity,"
        "cust_EMEX_start,cust_EMEX_start_text,cust_EMEX_additionalInformation"
    )
    result = page.evaluate(
        """async (url) => {
            try {
                const r = await fetch(url, { headers: { Accept: 'application/json' }, credentials: 'include' });
                return { status: r.status, body: await r.text() };
            } catch (err) {
                return { status: 0, body: String(err) };
            }
        }""",
        root + query,
    )
    if result["status"] != 200:
        log.warning("Event query returned status %s", result["status"])
        return None
    return extract_results(result["body"])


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
        "type": str(etype),
        "subtype": str(subtype),
        "label": label,
        "haystack": f"{etype} {subtype} {name} {start_text} {info}".lower(),
        "booked": booked,
        "capacity": capacity,
        "start": start,
        "start_str": start.strftime("%Y-%m-%d %H:%M UTC") if start else "?",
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


def run():
    setup_logging()
    cfg = load_config()
    root = service_root(cfg["url"])
    needles = cfg.get("event_type_filter", [])
    poll = int(cfg.get("poll_seconds", 10))
    jitter = int(cfg.get("jitter_seconds", 0))

    log.info("Starting EMEX watcher. Poll ~%ss, filter=%s", poll, needles or "ANY")

    notified = set()
    seen_types = set()
    cycle = 0

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(PROFILE_DIR), headless=bool(cfg.get("headless", True))
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(cfg["url"], wait_until="networkidle", timeout=60000)
        log.info("Page loaded; session warm.")

        while True:
            cycle += 1
            try:
                if cycle % RELOAD_EVERY == 0:
                    page.goto(cfg["url"], wait_until="networkidle", timeout=60000)

                raw_events = fetch_events(page, root)
                if raw_events is None:
                    log.warning("No event data this cycle; reloading page.")
                    page.goto(cfg["url"], wait_until="networkidle", timeout=60000)
                else:
                    events = [normalize(r) for r in raw_events]
                    open_events = [e for e in events if is_open(e)]
                    for ev in open_events:
                        tag = f"{ev['type']}/{ev['subtype']}"
                        if tag not in seen_types:
                            seen_types.add(tag)
                            log.info("Open subtype available: %s  e.g. %s", tag, ev["label"])

                    open_matches = [e for e in open_events if matches_filter(e, needles)]
                    current = {e["code"] for e in open_matches}

                    if cycle == 1 and not cfg.get("notify_existing_on_start", False):
                        notified.update(e["code"] for e in open_matches)
                        log.info("Startup: %d slot(s) already open; seeded silently, will alert on NEW ones only.", len(open_matches))

                    new = [e for e in open_matches if e["code"] not in notified]
                    if new:
                        for e in new:
                            log.info("OPEN SPOT: %s (%s free)", e["label"], e["capacity"] - e["booked"])
                        notify(cfg, new)
                        notified.update(e["code"] for e in new)

                    notified.intersection_update(current)
                    log.info("Cycle %d: %d events, %d open-matching.", cycle, len(events), len(open_matches))
            except Exception as exc:
                log.error("Cycle %d error: %s", cycle, exc)

            time.sleep(poll + random.uniform(0, jitter))


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        log.info("Stopped by user.")
