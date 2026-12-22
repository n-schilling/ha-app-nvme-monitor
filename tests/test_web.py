"""Tests for the web page. Run inside the built image:
  docker run --rm -v "$PWD/tests:/tests:ro" <image> python3 -m unittest discover -s /tests -p 'test_*.py'
The status files are made from the SMART logs in tests/fixtures, as the
monitor service writes them.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
from urllib.parse import parse_qs
import urllib.request

TESTS = Path(__file__).resolve().parent
sys.path[:0] = ["/usr/local/lib", str(TESTS.parent / "nvme_monitor/rootfs/usr/local/lib")]

import nvme_web as w

NOW = 1_800_000_000.0
HOUR = 3600
DAY = 86400
THRESHOLDS = {
    "warning_temp_c": 70,
    "critical_temp_c": 85,
    "throttle_stage1_c": 78,
    "throttle_stage2_c": 83,
}


def smart(name: str = "smart-log.json", **changes) -> dict:
    return {**json.loads((TESTS / "fixtures" / name).read_text()), **changes}


def status(drive: str = "nvme0", at: float = NOW, readable: bool = True, **changes) -> dict:
    return {
        "drive": drive,
        "name": "Host NVMe",
        "model": "Patriot M.2 P300 256GB",
        "firmware": "H240220a",
        "capacity": 256060514304,
        "at": at,
        "readable": readable,
        "smart": smart(),
        "thresholds": THRESHOLDS,
        "heat_margin": 10,
        "throttling": None,
        "reasons": [],
        "errors": [],
        **changes,
    }


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "status"
        self.dir.mkdir()
        self.path = Path(self.tmp.name) / "history.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, value: dict) -> None:
        (self.dir / f"{value['drive']}.json").write_text(json.dumps(value))

    def state(self, now: float = NOW) -> w.State:
        state = w.State(w.History(self.path), self.dir, clock=lambda: now)
        state.refresh()
        return state

    def page(
        self, state: w.State, lang: str = "en", now: float = NOW, tab: str | None = None
    ) -> str:
        """One view; without tab every view one after the other, for what is somewhere on the page."""
        tabs = [tab] if tab else [t for t, _ in w.TABS]
        return "".join(
            w.render(state, lang, "a4b1f1df_nvme_monitor", now=now, every=60, tab=t) for t in tabs
        )


class Problems(unittest.TestCase):
    """The page judges a drive with the same rule as the Drive problem sensor."""

    def test_healthy(self) -> None:
        self.assertEqual(w.problems(status()), [])

    def test_worn_drive_names_every_reason(self) -> None:
        found = w.problems(status(smart=smart("smart-log-worn.json")))
        self.assertEqual([key for key, _ in found], ["media_errors", "spare", "worn"])
        self.assertEqual(dict(found)["spare"], (8, 10))

    def test_critical_warning_and_heat(self) -> None:
        found = w.problems(
            status(
                smart=smart("smart-log-throttling.json"),
                throttling={"kind": "heat", "detail": "the drive reports a temperature warning"},
            )
        )
        self.assertEqual([key for key, _ in found], ["warning", "heat"])

    def test_counters_without_heat_are_no_problem(self) -> None:
        self.assertEqual(w.problems(status(throttling={"kind": "counter", "detail": "41"})), [])

    def test_error_log_entries_alone_are_no_problem(self) -> None:
        self.assertEqual(w.problems(status(smart=smart(num_err_log_entries=3))), [])


class History(Fixture):
    def test_lowest_and_highest_temperature_per_hour(self) -> None:
        h = w.History(self.path)
        hour = int(NOW) // HOUR * HOUR
        for at, kelvin in (
            (hour + 10, 314),
            (hour + 600, 320),
            (hour + 1200, 312),
            (hour + HOUR, 316),
        ):
            h.add("nvme0", status(at=at, smart=smart(temperature=kelvin)))
        self.assertEqual(
            h.data["nvme0"]["hours"], {str(hour): [39, 47], str(hour + HOUR): [43, 43]}
        )

    def test_counters_as_they_stood_at_the_end_of_the_day(self) -> None:
        h = w.History(self.path)
        h.add("nvme0", status(at=NOW, smart=smart(unsafe_shutdowns=61)))
        h.add("nvme0", status(at=NOW + 60, smart=smart(unsafe_shutdowns=62)))
        day = h.data["nvme0"]["days"][w.local_day(NOW)]
        self.assertEqual((day["unsafe_shutdowns"], day["data_units_written"]), (62, 6538944))
        self.assertNotIn("temperature", day)

    def test_unreadable_drive_adds_nothing(self) -> None:
        h = w.History(self.path)
        h.add("nvme0", status(readable=False))
        self.assertEqual(h.data, {})

    def test_old_hours_and_days_go(self) -> None:
        h = w.History(self.path)
        for i in range(w.DAYS_KEPT + 5):
            h.add("nvme0", status(at=NOW + i * DAY))
        entry = h.data["nvme0"]
        self.assertEqual((len(entry["days"]), len(entry["hours"])), (w.DAYS_KEPT, w.DAYS_KEPT + 5))
        self.assertEqual(min(entry["days"]), w.local_day(NOW + 5 * DAY))
        for i in range(w.HOURS_KEPT):
            h.add("nvme0", status(at=NOW + w.DAYS_KEPT * DAY + i * HOUR))
        self.assertEqual(len(h.data["nvme0"]["hours"]), w.HOURS_KEPT)

    def test_kept_across_restarts(self) -> None:
        h = w.History(self.path)
        h.add("nvme0", status())
        h.save(NOW)
        self.assertEqual(w.History(self.path).data, h.data)

    def broken(self) -> Path:
        return self.path.with_name("history.json.broken")

    def test_first_start_without_a_warning(self) -> None:
        with self.assertNoLogs(w.LOGGER, "WARNING"):
            self.assertEqual(w.History(self.path).data, {})
        self.assertFalse(self.broken().exists())

    def test_damaged_file_is_set_aside(self) -> None:
        for content in (
            b"",
            b'{"drives": {"nvme0": {"hou',
            b"\0" * 64,
            b'{"drives": {"nvme\xff": {}}}',  # not UTF-8
            b"[" * 200_000,
            b"[]",
            b"{}",
            b'{"drives": null}',
            b'{"drives": ["nvme0"]}',
        ):
            with self.subTest(content[:30]):
                # One set aside before is replaced
                self.broken().write_bytes(b"older")
                self.path.write_bytes(content)
                with self.assertLogs(w.LOGGER, "WARNING") as logs:
                    h = w.History(self.path)
                self.assertEqual(h.data, {})
                self.assertEqual(len(logs.output), 1)
                self.assertIn("It is kept as history.json.broken", logs.output[0])
                h.add("nvme0", status())
                h.save(NOW)
                self.assertEqual(self.broken().read_bytes(), content)
                # The next start is a normal one
                with self.assertNoLogs(w.LOGGER, "WARNING"):
                    self.assertEqual(w.History(self.path).data, h.data)

    def test_unreadable_file_is_left_alone(self) -> None:
        w.History(self.path).save(NOW)
        stored = self.path.read_bytes()
        with (
            unittest.mock.patch.object(Path, "read_text", side_effect=PermissionError("denied")),
            self.assertLogs(w.LOGGER, "WARNING") as logs,
        ):
            h = w.History(self.path)
        self.assertIn("Cannot read", logs.output[0])
        # The page shows the new readings, the file stays
        h.add("nvme0", status())
        h.maybe_save(NOW)
        h.save(NOW)
        self.assertIn("nvme0", h.data)
        self.assertEqual(self.path.read_bytes(), stored)
        self.assertFalse(self.broken().exists())

    def test_damaged_file_that_cannot_be_set_aside_is_not_overwritten(self) -> None:
        self.path.write_text("{")
        self.broken().mkdir()
        with self.assertLogs(w.LOGGER, "WARNING") as logs:
            h = w.History(self.path)
        self.assertIn("cannot be set aside", logs.output[0])
        h.add("nvme0", status())
        h.save(NOW)
        self.assertEqual(self.path.read_text(), "{")

    def test_entries_in_the_wrong_form_are_left_out(self) -> None:
        day = w.local_day(NOW)
        self.path.write_text(
            json.dumps(
                {
                    "drives": {
                        "nvme0": {
                            "hours": {
                                "7200": [40, 44],
                                "x": [1, 2],
                                "3600": [1],
                                "10800": ["a", 2],
                                "14400": [float("nan"), 2],
                                "18000": [1, float("inf")],
                                "21600": [True, 2],
                                "²": [1, 2],
                                "99999999999999999999": [1, 2],
                            },
                            "days": {
                                day: {"media_errors": 1, "bogus": 2, "unsafe_shutdowns": "3"},
                                "never": {},
                                "2026-01-02": 5,
                                "2026-W01-1": {},
                                "2026-01-03": {"media_errors": -1, "percent_used": 2**128},
                            },
                        },
                        "nvme1": {"hours": []},
                        "nvme2": "broken",
                    }
                }
            )
        )
        with self.assertLogs(w.LOGGER, "WARNING") as logs:
            h = w.History(self.path)
        self.assertEqual(
            h.data,
            {
                "nvme0": {
                    "hours": {"7200": [40, 44]},
                    "days": {day: {"media_errors": 1}, "2026-01-03": {}},
                }
            },
        )
        self.assertIn("17 entries not in the expected form", logs.output[0])
        self.assertIn("It is kept as history.json.broken", logs.output[0])
        self.assertIn('"bogus": 2', self.broken().read_text())
        # And it grows from there
        h.add("nvme0", status())
        h.add("nvme1", status("nvme1"))
        self.assertEqual(sorted(h.data), ["nvme0", "nvme1"])
        self.assertEqual(h.data["nvme0"]["days"][day]["unsafe_shutdowns"], 61)

    def test_saved_at_most_every_five_minutes(self) -> None:
        h = w.History(self.path)
        h.add("nvme0", status())
        h.maybe_save(NOW)
        h.add("nvme0", status(at=NOW + 60, smart=smart(unsafe_shutdowns=99)))
        h.maybe_save(NOW + 60)
        self.assertEqual(
            w.History(self.path).data["nvme0"]["days"][w.local_day(NOW)]["unsafe_shutdowns"], 61
        )
        h.maybe_save(NOW + w.SAVE_EVERY)
        self.assertEqual(
            w.History(self.path).data["nvme0"]["days"][w.local_day(NOW)]["unsafe_shutdowns"], 99
        )


class Status(Fixture):
    def test_reads_every_drive(self) -> None:
        self.write(status())
        self.write(status("nvme1", name="Host NVMe 1"))
        self.assertEqual(sorted(self.state().drives), ["nvme0", "nvme1"])

    def test_broken_and_foreign_files_are_skipped(self) -> None:
        (self.dir / "nvme0.json").write_text("{")
        (self.dir / "nvme1.json").write_text(json.dumps({"drive": "nvme1"}))
        (self.dir / "nvme2.json.tmp").write_text(json.dumps(status("nvme2")))
        self.assertEqual(self.state().drives, {})

    def test_only_values_of_the_expected_type(self) -> None:
        # No reading time: not a status file
        self.write(status("nvme1", at=None))
        self.write(
            status(
                model=None,
                capacity="256 GB",
                smart={"temperature": 314, "media_errors": "3", "percent_used": None},
                thresholds={"warning_temp_c": 70, "critical_temp_c": None},
                heat_margin=None,
                throttling="heat",
                errors=[{"error_count": 2, "lba": "x"}, "broken"],
            )
        )
        drives = self.state().drives
        self.assertEqual(list(drives), ["nvme0"])
        drive = drives["nvme0"]
        self.assertEqual((drive["model"], drive["capacity"]), ("", None))
        self.assertEqual(drive["smart"], {"temperature": 314})
        self.assertEqual(drive["thresholds"], {"warning_temp_c": 70})
        self.assertEqual((drive["heat_margin"], drive["throttling"]), (10, None))
        self.assertEqual(drive["errors"], [{"error_count": 2}])
        self.write(status(smart="none"))
        self.assertEqual(self.state().drives, {})
        self.write(status(thresholds=None, errors=None))
        drive = self.state().drives["nvme0"]
        self.assertEqual((drive["thresholds"], drive["errors"]), ({}, []))

    def test_each_reading_counts_once(self) -> None:
        self.write(status(smart=smart(temperature=330)))
        state = self.state()
        # The monitor stopped: the same reading again, here with a changed value
        self.write(status(smart=smart(temperature=300)))
        state.refresh()
        hours = state.history.data["nvme0"]["hours"]
        self.assertEqual(list(hours.values()), [[57, 57]])


class Page(Fixture):
    def test_healthy_drive(self) -> None:
        self.write(status())
        page = self.page(self.state())
        self.assertIn("The drive is healthy", page)
        for text in (
            "Patriot M.2 P300 256GB",
            "256 GB",
            "3.35 TB",
            "61",
            "41 °C",
            "64 °C",
            "70 °C",
            "78 °C",
            "252,869 transitions",
            "3 h 30 min",
        ):
            self.assertIn(text, page)
        # One drive: no heading with its name
        self.assertNotIn("<h2>Host NVMe</h2>", page)

    def test_german(self) -> None:
        self.write(status())
        page = self.page(self.state(), "de")
        for text in (
            '<html lang="de">',
            "Das Laufwerk ist in Ordnung",
            "3,35 TB",
            "252.869 Übergänge",
            "Unsaubere Abschaltungen",
            "Gesamt",
            "41 °C",
        ):
            self.assertIn(text, page)

    def test_problem_with_its_reasons(self) -> None:
        self.write(status(smart=smart("smart-log-worn.json")))
        page = self.page(self.state())
        self.assertIn("The drive needs attention", page)
        for text in (
            "3 media errors",
            "Spare at 8 %, threshold 10 %",
            "Rated endurance used up (104 %)",
        ):
            self.assertIn(text, page)

    def test_critical_warning_bits_by_name(self) -> None:
        self.write(status(smart=smart(critical_warning=6)))
        page = self.page(self.state(), "de")
        self.assertIn("Kritische Warnung: Temperatur, Zuverlässigkeit gesunken", page)

    def test_throttling_states(self) -> None:
        self.write(status(throttling={"kind": "heat", "detail": "at 60 °C, threshold 70 °C"}))
        self.assertIn("Throttling: at 60 °C, threshold 70 °C", self.page(self.state()))
        self.write(status(throttling={"kind": "counter", "detail": "41"}))
        page = self.page(self.state(), "de")
        self.assertIn("Zähler steigen bei 41 °C ohne Hitze", page)
        self.assertIn("höchstens 10 °C unter", page)

    def test_unreadable_drive(self) -> None:
        errors = [
            {"error_count": 2, "sqid": 1, "cmdid": 12, "status_field": 8194, "lba": 4096, "nsid": 1}
        ]
        self.write(
            status(
                readable=False,
                failing_since=NOW - 3600,
                errors=errors,
                throttling={"kind": "counter", "detail": "41"},
            )
        )
        page = self.page(self.state())
        self.assertIn("SMART log not readable since " + w.Format("en").when(NOW - 3600), page)
        # What the last reading found stays on the page
        self.assertIn("<h2>Error log</h2>", page)
        self.assertIn("Counters grow at 41 °C without heat", page)
        self.assertNotIn("the monitor does not run", page)

    def test_unreadable_drive_and_monitor_stopped(self) -> None:
        self.write(status(readable=False, at=NOW - 600, failing_since=NOW - 3600))
        page = self.page(self.state())
        self.assertIn("SMART log not readable since", page)
        self.assertIn("No reading for 10 min: the monitor does not run", page)

    def test_drive_never_read(self) -> None:
        self.write(status(readable=False, smart={}, failing_since=NOW - 120, read_at=None))
        page = self.page(self.state())
        self.assertIn("SMART log not readable since", page)
        # Nothing is known: no verdict on its health and no values
        self.assertNotIn("The drive is healthy", page)
        self.assertNotIn("<h2>Health</h2>", page)

    def test_shared_stylesheet_then_own_rules(self) -> None:
        self.write(status())
        page = self.page(self.state(), tab="overview")
        # ha.css in a first <style> block, the page's own rules in a second one
        blocks = re.findall(r"<style>(.*?)</style>", page, re.S)
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0], w.STYLESHEET.read_text())
        self.assertIn("svg.chart .band", blocks[1])
        self.assertNotIn("header", blocks[1])
        self.assertIn('class="icon-button" title="Refresh"', page)

    def test_version_at_the_bottom(self) -> None:
        self.write(status())
        with unittest.mock.patch.dict(os.environ, {"APP_VERSION": "9.8.7"}):
            page = self.page(self.state())
        self.assertIn('<footer class="version">NVMe Monitor 9.8.7</footer></body>', page)
        with unittest.mock.patch.dict(os.environ, {"APP_VERSION": ""}):
            self.assertIn('<footer class="version">NVMe Monitor</footer>', self.page(self.state()))

    def test_monitor_stopped(self) -> None:
        self.write(status(at=NOW - 600))
        self.assertIn("No reading for 10 min: the monitor does not run", self.page(self.state()))
        self.write(status(at=NOW - 120))
        self.assertNotIn("the monitor does not run", self.page(self.state()))

    def test_error_log(self) -> None:
        errors = [
            {"error_count": 2, "sqid": 1, "cmdid": 12, "status_field": 8194, "lba": 4096, "nsid": 1}
        ]
        self.write(status(errors=errors))
        page = self.page(self.state())
        self.assertIn("<h2>Error log</h2>", page)
        self.assertIn("0x2002", page)
        self.write(status())
        self.assertNotIn("<h2>Error log</h2>", self.page(self.state()))

    def test_values_are_escaped(self) -> None:
        self.write(status(model='<script>alert("x")</script>'))
        page = self.page(self.state())
        self.assertNotIn('<script>alert("x")', page)
        self.assertIn("&lt;script&gt;", page)

    def test_several_drives_have_headings(self) -> None:
        self.write(status())
        self.write(status("nvme1", name="Host NVMe 1"))
        page = self.page(self.state())
        self.assertIn("<h2>Host NVMe</h2>", page)
        self.assertIn("<h2>Host NVMe 1</h2>", page)

    def test_no_drive_yet(self) -> None:
        state = w.State(w.History(self.path), self.dir, clock=lambda: NOW)
        self.assertIn("Waiting for the first reading", self.page(state))
        state.refresh()
        self.assertIn("No readable NVMe drive.", self.page(state))

    def test_settings_link_leaves_the_frame(self) -> None:
        self.write(status())
        self.assertIn(
            'href="/config/app/a4b1f1df_nvme_monitor/config" target="_top"', self.page(self.state())
        )
        # Without a slug there is no settings button
        self.assertNotIn("/config/app/", w.render(self.state(), "en", None, now=NOW, every=60))

    def test_header_like_every_app(self) -> None:
        # The menu button, the app's name (hidden beside the tabs by ha.css), no icon, the tabs, then
        # stamp, refresh and settings, also before the first reading (STANDARD.md, section 7)
        state = w.State(w.History(self.path), self.dir, clock=lambda: NOW)
        stamp = time.strftime("%H:%M:%S", time.localtime(NOW))
        for lang, as_of in (("en", "As of"), ("de", "Stand")):
            page = self.page(state, lang)
            header = page[page.index("<header>") : page.index("</header>")]
            menu = "Menü" if lang == "de" else "Menu"
            self.assertRegex(
                header,
                f'^<header><a class="icon-button menu" href="" data-ha-menu role="button"'
                f' title="{menu}" aria-label="{menu}"><svg[^>]*><path d="{w.ICONS["menu"]}"/></svg></a>'
                '<h1 class="name">NVMe Monitor</h1><nav class="tabs">',
            )
            self.assertNotIn("<img", header)
            self.assertLess(
                header.index(f'<span class="stamp opt">{as_of} {stamp}</span>'),
                header.index('id="refresh"'),
            )
            self.assertLess(header.index('id="refresh"'), header.index('target="_top"'))
        self.assertIn("<title>NVMe Monitor</title>", page)
        # Up to the edges of a phone; ha.css keeps the header and the bar clear of the notch
        self.assertIn(
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">',
            page,
        )


class Charts(Fixture):
    def history(
        self, days: int, written_per_day: int = 2000, errors_on: int | None = None
    ) -> w.State:
        state = self.state()
        for i in range(days):
            at = NOW - (days - 1 - i) * DAY
            changes = {
                "data_units_written": 6_000_000 + i * written_per_day,
                "media_errors": 1 if errors_on is not None and i >= errors_on else 0,
                "temperature": 314 + i % 5,
            }
            state.history.add("nvme0", status(at=at, smart=smart(**changes)))
        return state

    def test_empty_history(self) -> None:
        self.write(status(readable=False))
        self.assertIn("The history begins with the first reading", self.page(self.state()))

    def test_temperature_band_and_written_bars(self) -> None:
        self.write(status())
        page = self.page(self.history(40))
        self.assertIn("Temperature, lowest and highest per hour, last 30 days", page)
        self.assertIn('class="band"', page)
        # 1.02 GB a day: one bar per day after the first, the chart keeps 90 days
        self.assertEqual(page.count('class="bar"'), 39)
        self.assertIn("1.02 GB</title>", page)

    def test_a_day_without_writes_has_no_bar_but_a_tooltip(self) -> None:
        self.write(status())
        page = self.page(self.history(3, written_per_day=0))
        self.assertEqual(page.count('class="bar"'), 0)
        self.assertIn("· 0 kB</title>", page)

    def test_written_chart_keeps_ninety_days(self) -> None:
        self.write(status())
        self.assertEqual(self.page(self.history(120)).count('class="bar"'), w.WRITTEN_DAYS)

    def test_days_on_which_a_counter_of_trouble_grew(self) -> None:
        self.write(status())
        page = self.page(self.history(10, errors_on=7))
        self.assertIn("Media errors: 0 → 1", page)
        self.assertEqual(page.count("Media errors: 0 → 1"), 1)
        page = self.page(self.history(10))
        self.assertIn("No counter of trouble grew since the history began.", page)

    def test_gap_in_the_readings(self) -> None:
        # Readings on days 0 to 4 and 10 to 14: 12 GB written while the app was off
        self.write(status())
        state = self.state()
        for i in [*range(5), *range(10, 15)]:
            written = 6_000_000 + i * 2000 + (11718 if i >= 10 else 0)
            state.history.add(
                "nvme0",
                status(
                    at=NOW - (14 - i) * DAY,
                    smart=smart(data_units_written=written, unsafe_shutdowns=61 + (i >= 10)),
                ),
            )
        page = self.page(state)
        f = w.Format("en")
        first, last = w.local_day(NOW - 9 * DAY), w.local_day(NOW - 4 * DAY)
        # Spread over the six days of the gap, lighter, with the whole amount in the tooltip
        self.assertEqual(page.count('class="bar gap"'), 6)
        self.assertEqual(page.count('class="bar"'), 8)
        self.assertIn(f"{first} – {last} · 12.1 GB in 6 days, not read in between</title>", page)
        self.assertIn("Lighter bars: days without a reading", page)
        # A counter that grew in the gap: the whole gap, not the day after it
        self.assertIn(f"{f.day(first)} – {f.day(last)}</td><td>Unsafe shutdowns: 61 → 62", page)

    def test_no_gap_no_note(self) -> None:
        self.write(status())
        self.assertNotIn("Lighter bars", self.page(self.history(5)))

    def test_ticks_are_round(self) -> None:
        self.assertEqual(w.ticks(38, 49), [38, 40, 42, 44, 46, 48])
        self.assertEqual(w.ticks(0, 1.3e9), [0, 5e8, 1e9])


class Views(Charts):
    def test_tabs_in_the_header(self) -> None:
        self.write(status())
        state = self.state()
        for tab, _ in w.TABS:
            page = self.page(state, tab=tab)
            header = page[page.index("<header>") : page.index("</header>")]
            self.assertEqual(
                re.findall(r'<a class="tab(?: active)?" href="([^"]*)"', header),
                ["?tab=overview", "?tab=health", "?tab=temperature", "?tab=history"],
            )
            self.assertEqual(
                re.findall(r'<a class="tab active" href="([^"]*)" aria-current="page">', header),
                [f"?tab={tab}"],
            )
        de = self.page(state, "de", tab="history")
        self.assertIn("<span>Übersicht</span>", de)
        self.assertIn("<span>Temperatur</span>", de)

    def test_each_detail_once(self) -> None:
        self.write(status())
        state = self.history(10)
        overview, health, temperature, history = (self.page(state, tab=t) for t, _ in w.TABS)
        self.assertIn('href="?tab=health">', overview)
        self.assertIn("Firmware", overview)
        self.assertNotIn("Firmware", health + temperature + history)
        self.assertIn("Wear", health)
        self.assertNotIn("<th>Wear", overview + temperature + history)
        self.assertIn("No throttling", temperature)
        self.assertIn("Temperature, lowest and highest per hour", temperature)
        self.assertNotIn("Temperature, lowest and highest per hour", overview + health + history)
        self.assertIn('class="bar"', history)
        self.assertNotIn('class="bar"', overview + health + temperature)

    def test_unknown_tab_is_the_overview(self) -> None:
        self.assertEqual(w.tab_of({"tab": ["nothing"]}), "overview")
        self.assertEqual(w.tab_of({"tab": ["history"]}), "history")
        # Without a view (no query, or a bare "?") the page shows the first one
        self.assertEqual(w.tab_of(parse_qs("")), "overview")
        self.assertEqual(w.tab_of({"tab": ["overview"]}), "overview")


class Format(unittest.TestCase):
    def test_sizes(self) -> None:
        en, de = w.Format("en"), w.Format("de")
        self.assertEqual(en.size(3_858_190_000_000), "3.86 TB")
        self.assertEqual(de.size(3_858_190_000_000), "3,86 TB")
        self.assertEqual(en.size(256_060_514_304), "256 GB")
        self.assertEqual(de.size(12_345_678_901_234), "12,3 TB")
        self.assertEqual(en.size(5000), "5 kB")

    def test_numbers(self) -> None:
        self.assertEqual(w.Format("de").int(270496), "270.496")
        self.assertEqual(w.Format("en").int(270496), "270,496")
        self.assertEqual(w.Format("de").dec(1234.5, 1), "1.234,5")

    def test_language(self) -> None:
        # The cookie of share/ha-app/ha-lang.js decides; the browser's languages only without it
        self.assertEqual(w.lang_of("a=b; ha_lang=de", "en-US"), "de")
        self.assertEqual(w.lang_of("ha_lang=en", "de-DE,de"), "en")
        self.assertEqual(w.lang_of("ha_lang=fr", "de-DE,de"), "en")
        self.assertEqual(w.lang_of(None, "de-DE,de;q=0.9,en;q=0.8"), "de")
        self.assertEqual(w.lang_of("other=1", "en-US,de;q=0.5"), "en")
        self.assertEqual(w.lang_of(None, None), "en")

    def test_shared_language_script_first(self) -> None:
        shared = w.SHARED_SCRIPT.read_text()
        self.assertIn("ha_lang", shared)
        self.assertTrue(w.SCRIPT.startswith(shared))

    def test_shared_frame_script_after_the_language(self) -> None:
        """ha-frame.js right after ha-lang.js, before the page's own code, in the one hashed script."""
        lang, frame = w.SHARED_SCRIPT.read_text(), w.FRAME_SCRIPT.read_text()
        self.assertIn("home-assistant/subscribe-properties", frame)
        self.assertIn("handleSafeArea: true", frame)
        self.assertTrue(w.SCRIPT.startswith(lang + frame))


class Server(Fixture):
    def serve(self, allowed: set[str]) -> str:
        self.write(status())
        server = w.Server(("127.0.0.1", 0), w.handler(self.state(time.time()), None, allowed))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def get(self, url: str, method: str = "GET", **headers) -> tuple[int, str]:
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, method=method, headers=headers)
            ) as answer:
                return answer.status, answer.read().decode()
        except urllib.error.HTTPError as err:
            with err:
                return err.code, err.read().decode()

    def test_only_the_ingress_proxy(self) -> None:
        self.assertEqual(
            self.get(self.serve({w.INGRESS_PEER}) + "/"), (403, "only through Home Assistant")
        )

    def test_page_in_the_browsers_language(self) -> None:
        base = self.serve(set())
        code, page = self.get(base + "/", **{"Accept-Language": "de-DE,de;q=0.9"})
        self.assertEqual(code, 200)
        self.assertIn("Das Laufwerk ist in Ordnung", page)
        self.assertEqual(self.get(base + "/other")[0], 404)
        self.assertEqual(self.get(base + "/../../data/options.json")[0], 404)

    def test_view_in_the_url(self) -> None:
        # Every view is ?tab=<view>; without one (no query or a bare "?") the first view
        base = self.serve(set())
        overview = '<a class="tab active" href="?tab=overview" aria-current="page">'
        for path in ("/", "/?", "/?tab=overview", "/?tab=nothing"):
            self.assertIn(overview, self.get(base + path)[1], path)
        self.assertIn(
            '<a class="tab active" href="?tab=history" aria-current="page">',
            self.get(base + "/?tab=history")[1],
        )

    def test_app_icon(self) -> None:
        # The store icon, copied into the image; the page links it relative to the ingress path
        # (in the image the checkout is not there; the image's copy is then the one to serve)
        repo = TESTS.parent / "nvme_monitor/icon.png"
        icon = repo.read_bytes() if repo.exists() else w.APP_ICON
        self.assertTrue(
            icon and icon.startswith(b"\x89PNG"), "icon.png in the image or the checkout"
        )
        base = self.serve(set())
        w.APP_ICON, saved = icon, w.APP_ICON
        try:
            with urllib.request.urlopen(base + "/icon.png") as answer:
                self.assertEqual(
                    (answer.status, answer.headers["Content-Type"], answer.read()),
                    (200, "image/png", icon),
                )
                self.assertEqual(answer.headers["Cache-Control"], "max-age=86400")
            w.APP_ICON = None
            self.assertEqual(self.get(base + "/icon.png")[0], 404)
        finally:
            w.APP_ICON = saved
        self.assertIn('<h1 class="name">NVMe Monitor</h1>', self.get(base + "/")[1])

    def test_page_in_home_assistants_language(self) -> None:
        base = self.serve(set())
        self.assertIn(
            '<html lang="de">',
            self.get(base + "/", Cookie="ha_lang=de", **{"Accept-Language": "en"})[1],
        )
        self.assertIn(
            '<html lang="en">',
            self.get(base + "/", Cookie="ha_lang=en", **{"Accept-Language": "de"})[1],
        )

    def test_security_headers(self) -> None:
        # STANDARD.md §3: on every answer; the one inline script by its hash, never 'unsafe-inline'
        base = self.serve(set())
        for path in ("/", "/?tab=history", "/other"):
            try:
                answer = urllib.request.urlopen(base + path)
            except urllib.error.HTTPError as err:
                answer = err
            with answer:
                headers, page = answer.headers, answer.read().decode()
            csp = {
                part.split()[0]: part.split()[1:]
                for part in headers["Content-Security-Policy"].split(";")
            }
            self.assertEqual(
                csp,
                {
                    "default-src": ["'none'"],
                    "style-src": ["'unsafe-inline'"],
                    "script-src": [f"'{w.SCRIPT_HASH}'"],
                    "connect-src": ["'self'"],
                    "img-src": ["'self'"],
                    "base-uri": ["'none'"],
                    "form-action": ["'none'"],
                    "frame-ancestors": ["'self'"],
                },
                path,
            )
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff", path)
            self.assertEqual(headers["Referrer-Policy"], "same-origin", path)
            self.assertEqual(headers["Cache-Control"], "no-store", path)
            self.assertNotIn("X-Frame-Options", headers)
            if path != "/other":
                # The hash is the one of the script the page carries
                script = re.findall(r"<script>(.*?)</script>", page, re.S)
                self.assertEqual(script, [w.SCRIPT], path)
                digest = base64.b64encode(hashlib.sha256(script[0].encode()).digest()).decode()
                self.assertEqual(w.SCRIPT_HASH, f"sha256-{digest}")

    def test_interval_from_the_environment(self) -> None:
        with unittest.mock.patch.dict(os.environ, {"NVME_INTERVAL": "300"}):
            self.assertEqual(w.interval(), 300)
        with unittest.mock.patch.dict(os.environ, {"NVME_INTERVAL": "x"}):
            self.assertEqual(w.interval(), 60)

    def test_read_only(self) -> None:
        base = self.serve(set())
        for method in ("POST", "PUT", "DELETE"):
            self.assertEqual(self.get(base + "/", method)[0], 501)


class Usage(Fixture):
    """The counters nvme-cli reports beside the basic SMART fields."""

    def test_power_on_cycles_busy_and_time_above_the_thresholds(self) -> None:
        self.write(
            status(
                smart=smart(
                    power_on_hours=1234,
                    power_cycles=1520,
                    controller_busy_time=150,
                    warning_temp_time=1500,
                    critical_comp_time=2880,
                )
            )
        )
        page = self.page(self.state(), tab="overview") + self.page(self.state(), tab="temperature")
        for label, value in (
            ("Powered on", "51 d 10 h"),
            ("Power cycles", "1,520"),
            ("Controller busy", "2 h 30 min"),
            ("Time above warning temperature", "1 d 1 h"),
            ("Time above critical temperature", "2 d"),
        ):
            self.assertRegex(page, re.escape(label) + r"<.*?>" + re.escape(value) + "<")

    def test_rows_only_for_what_the_drive_reports(self) -> None:
        self.write(status())
        page = self.page(self.state())
        for label in (
            "Powered on",
            "Power cycles",
            "Controller busy",
            "Time above warning temperature",
        ):
            self.assertNotIn(label, page)


class Durations(unittest.TestCase):
    def test_two_units_at_most(self) -> None:
        f = w.Format("en")
        self.assertEqual(
            [
                f.duration(s)
                for s in (
                    45,
                    12 * 60,
                    3 * HOUR,
                    3 * HOUR + 5 * 60,
                    2 * DAY,
                    2 * DAY + 4 * HOUR,
                    2 * DAY + 4 * HOUR + 59 * 60,
                )
            ],
            ["45 s", "12 min", "3 h", "3 h 5 min", "2 d", "2 d 4 h", "2 d 4 h"],
        )


class SharedFiles(unittest.TestCase):
    """The page still comes when a file all the apps share cannot be read."""

    def setUp(self) -> None:
        self.missing = Path(tempfile.mkdtemp()) / "missing"
        self.addCleanup(self.missing.parent.rmdir)

    def test_stylesheet_unreadable(self) -> None:
        w.stylesheet.cache_clear()
        self.addCleanup(w.stylesheet.cache_clear)
        with (
            unittest.mock.patch.object(w, "STYLESHEET", self.missing / "ha.css"),
            self.assertLogs(w.LOGGER, "WARNING") as logs,
        ):
            self.assertEqual(w.stylesheet(), "")
        self.assertIn("Cannot read the stylesheet", logs.output[0])

    def test_shared_script_unreadable_leaves_the_other(self) -> None:
        with (
            unittest.mock.patch.object(w, "FRAME_SCRIPT", self.missing / "ha-frame.js"),
            self.assertLogs(w.LOGGER, "WARNING") as logs,
        ):
            self.assertEqual(w.shared_script(), w.SHARED_SCRIPT.read_text())
        self.assertIn("Cannot read the shared script ha-frame.js", logs.output[0])


class Saving(Fixture):
    def test_failed_save_is_logged_and_tried_again(self) -> None:
        path = Path(self.tmp.name) / "web" / "history.json"
        history = w.History(path)
        history.add("nvme0", status())
        with self.assertLogs(w.LOGGER, "WARNING") as logs:
            history.maybe_save(NOW)
        self.assertIn("Cannot save", logs.output[0])
        self.assertFalse(path.exists())
        # The folder is there again: the next poll saves, without waiting five minutes
        path.parent.mkdir()
        history.maybe_save(NOW + w.POLL)
        self.assertIn("nvme0", json.loads(path.read_text())["drives"])


class Loop(Fixture):
    def test_a_failed_read_does_not_stop_the_loop(self) -> None:
        state = w.State(w.History(self.path), self.dir, clock=lambda: NOW)

        class Stop(Exception):
            pass

        with (
            unittest.mock.patch.object(
                state, "refresh", side_effect=[OSError("gone"), None]
            ) as refresh,
            unittest.mock.patch.object(w.time, "sleep", side_effect=[None, Stop]) as sleep,
            self.assertLogs(w.LOGGER, "ERROR") as logs,
            self.assertRaises(Stop),
        ):
            state.run()
        self.assertEqual(refresh.call_count, 2)
        sleep.assert_called_with(w.POLL)
        self.assertIn("Reading the status files failed", logs.output[0])


class Main(Fixture):
    def test_serves_and_saves_the_history_when_stopped(self) -> None:
        self.write(status())
        made = {}
        real_handler = w.handler

        def handler(state, slug, allowed):
            made.update(state=state, slug=slug, allowed=allowed)
            state.history.add("nvme0", status())
            return real_handler(state, slug, allowed)

        def serve_forever(server):
            made["address"] = server.server_address
            server.server_close()
            raise SystemExit(0)  # as the TERM handler leaves

        with (
            unittest.mock.patch.multiple(w, PORT=0, HISTORY=self.path, handler=handler),
            unittest.mock.patch.dict(os.environ, {"HOSTNAME": "a4b1f1df-nvme-monitor"}),
            unittest.mock.patch.object(w.State, "run"),
            unittest.mock.patch.object(w.Server, "serve_forever", serve_forever),
            unittest.mock.patch.object(w.signal, "signal") as signal,
            unittest.mock.patch.object(w.logging, "basicConfig"),
            self.assertLogs(w.LOGGER, "INFO") as logs,
            self.assertRaises(SystemExit),
        ):
            w.main()
        self.assertEqual(
            (made["slug"], made["allowed"]), ("a4b1f1df_nvme_monitor", {w.INGRESS_PEER})
        )
        self.assertEqual(made["address"][0], "0.0.0.0")
        self.assertEqual(signal.call_args[0][0], w.signal.SIGTERM)
        self.assertIn("Web page on port 0 (ingress)", logs.output[0])
        self.assertIn("nvme0", json.loads(self.path.read_text())["drives"])


if __name__ == "__main__":
    unittest.main()
