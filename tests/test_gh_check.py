"""Replay real EMEX events through gh_check.main() with alerts stubbed out.

events_fixture.json is a snapshot of the live API: every cadet-looking event
(Malta, Hungary, UK) plus a random sample of other events. Tests mutate copies
of these rows to simulate a slot opening, then check whether an alert fires.

    python -m unittest discover tests
"""
import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import gh_check

FIXTURE = json.loads((Path(__file__).parent / "events_fixture.json").read_text(encoding="utf-8"))
MALTA_CADET_SUBTYPES = {"WAMFONTRCL", "WAMFOA320TRCL"}
REAL_NOTIFY = gh_check.notify


def odata_date(dt):
    return f"/Date({int(dt.timestamp() * 1000)})/"


def make_open(row, free=1, days_ahead=30):
    row = copy.deepcopy(row)
    row["cust_EMEX_capacity"] = "10"
    row["cust_EMEX_bookedNumber"] = str(10 - free)
    row["cust_EMEX_start"] = odata_date(datetime.now(timezone.utc) + timedelta(days=days_ahead))
    return row


def make_full(row):
    row = make_open(row)
    row["cust_EMEX_bookedNumber"] = row["cust_EMEX_capacity"]
    return row


def is_malta_cadet(row):
    return row["cust_EMEX_pilotEventSubtype"] in MALTA_CADET_SUBTYPES


class WatcherReplay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.alerts = []
        patches = [
            mock.patch.object(gh_check, "STATE_BUCKET", None),
            mock.patch.object(gh_check, "STATE_PATH", Path(tmp.name) / "state.json"),
            mock.patch.object(gh_check, "notify", lambda url, events: self.alerts.append(events)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_with(self, rows):
        """One scheduled run against the given API rows; returns codes alerted this run."""
        before = len(self.alerts)
        with mock.patch.object(gh_check, "fetch_events", return_value=rows):
            gh_check.main()
        return {e["code"] for batch in self.alerts[before:] for e in batch}

    def baseline(self):
        """Every event full, as the portal looks now; seeds state."""
        return [make_full(r) for r in FIXTURE]

    def test_every_real_malta_cadet_event_triggers_when_opened(self):
        rows = self.baseline()
        self.run_with(rows)
        malta = [i for i, r in enumerate(FIXTURE) if is_malta_cadet(r)]
        self.assertGreater(len(malta), 100)
        for i in malta:
            rows[i] = make_open(FIXTURE[i])
        alerted = self.run_with(rows)
        expected = {FIXTURE[i]["externalCode"] for i in malta}
        self.assertEqual(expected - alerted, set(), "Malta cadet events that would NOT alert")

    def test_other_bases_and_non_cadet_events_do_not_trigger(self):
        rows = self.baseline()
        self.run_with(rows)
        # Open everything except Malta cadet subtypes. Joint "WAH/WAM ... CDT ROME"
        # sessions legitimately match, so exclude anything mentioning WAM.
        others = [i for i, r in enumerate(FIXTURE)
                  if not is_malta_cadet(r) and "wam" not in gh_check.normalize(r)["haystack"]]
        self.assertGreater(len(others), 300)
        for i in others:
            rows[i] = make_open(FIXTURE[i])
        self.assertEqual(self.run_with(rows), set())

    def test_alerts_once_then_stays_quiet_while_open(self):
        row = next(r for r in FIXTURE if is_malta_cadet(r))
        rows = self.baseline()
        self.run_with(rows)
        rows = [make_open(r) if r is row else make_full(r) for r in FIXTURE]
        self.assertEqual(self.run_with(rows), {row["externalCode"]})
        self.assertEqual(self.run_with(rows), set())
        self.assertEqual(self.run_with(rows), set())

    def test_reopened_slot_alerts_again(self):
        row = next(r for r in FIXTURE if is_malta_cadet(r))
        opened = [make_open(r) if r is row else make_full(r) for r in FIXTURE]
        self.run_with(self.baseline())
        self.assertEqual(self.run_with(opened), {row["externalCode"]})
        self.assertEqual(self.run_with(self.baseline()), set())
        self.assertEqual(self.run_with(opened), {row["externalCode"]})

    def test_open_but_already_started_does_not_trigger(self):
        row = next(r for r in FIXTURE if is_malta_cadet(r))
        self.run_with(self.baseline())
        rows = [make_open(r, days_ahead=-1) if r is row else make_full(r) for r in FIXTURE]
        self.assertEqual(self.run_with(rows), set())

    def test_slot_already_open_on_very_first_run_triggers(self):
        # cron_config.json has notify_existing_on_start: true, so an empty state
        # (e.g. a fresh bucket) still alerts on what's open.
        row = next(r for r in FIXTURE if is_malta_cadet(r))
        rows = [make_open(r) if r is row else make_full(r) for r in FIXTURE]
        self.assertEqual(self.run_with(rows), {row["externalCode"]})

    def test_alert_message_contains_event_and_link(self):
        row = next(r for r in FIXTURE if is_malta_cadet(r))
        ev = gh_check.normalize(make_open(row, free=2))
        sent = []
        # setUp stubs notify(), so call the original with the senders stubbed instead.
        with mock.patch.object(gh_check, "send_telegram", sent.append), \
             mock.patch.object(gh_check, "send_email", lambda *a: None):
            REAL_NOTIFY("https://example/index.html", [ev])
        self.assertEqual(len(sent), 1)
        self.assertIn(row["externalName"], sent[0])
        self.assertIn("(2 free)", sent[0])
        self.assertIn("https://example/index.html", sent[0])


if __name__ == "__main__":
    unittest.main()
