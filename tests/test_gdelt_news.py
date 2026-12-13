import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from sportsodds.gdelt_news import MAX_BYTES, discovery_request, parse_discovery
from sportsodds.transport import validate

NOW = datetime(2026, 12, 7, 16, tzinfo=timezone.utc)


def sample(**override):
    return dict(url="https://sports.example.com/story#top", seendate="20261207T120000Z",
                title="Not retained", socialimage="https://example.com/image.png") | override


def body(*articles):
    return json.dumps({"articles": articles}).encode()


class GdeltDiscoveryTest(unittest.TestCase):
    def test_request_uses_only_public_api_and_fixed_query_shape(self):
        for league in ("NBA", "NFL", "MLB"):
            req = discovery_request("José  Ramírez", league)
            validate(req)
            parts = urlsplit(req.url)
            self.assertEqual(("https", "api.gdeltproject.org", "/api/v2/doc/doc"),
                             (parts.scheme, parts.netloc, parts.path))
            self.assertEqual({"api.gdeltproject.org"}, req.allowed_hosts)
            self.assertEqual([f'"José Ramírez" {league}'], parse_qs(parts.query)["query"])
            self.assertEqual(["artlist"], parse_qs(parts.query)["mode"])
            self.assertIsNone(req.credential)
        for name in ('A" OR "B', "Joe site:example.com", "Joe &mode=TimelineVol", "  "):
            with self.subTest(name=name), self.assertRaises(ValueError):
                discovery_request(name, "NFL")
        with self.assertRaises(ValueError):
            discovery_request("A Person", "NHL")

    def test_only_links_and_provenance_retained_with_deduplication(self):
        first = sample(seendate="20261207T110000Z", domain="mismatch.example.net")
        records = parse_discovery(body(sample(), first), retrieved_at=NOW)
        self.assertEqual(1, len(records))
        link = records[0]
        self.assertEqual("https://sports.example.com/story", link.url)
        self.assertEqual("sports.example.com", link.publisher_host)
        self.assertEqual(11, link.first_seen_at.hour)
        self.assertEqual(NOW, link.retrieved_at)
        self.assertFalse(hasattr(link, "title"))
        self.assertEqual((), parse_discovery(body(), retrieved_at=NOW))

    def test_fails_closed_on_missing_schema_future_and_malformed_responses(self):
        for bad in (b"", b"rate limited", b"{}", b"[]", b"x" * (MAX_BYTES + 1),
                    body(*[sample()] * 21), body(sample(seendate="20261207T170000Z")),
                    body(sample(seendate="20261207")), body(sample(seendate="20261307T120000Z"))):
            with self.subTest(size=len(bad)), self.assertRaises(ValueError):
                parse_discovery(bad, retrieved_at=NOW)
        with self.assertRaises(ValueError):
            parse_discovery(body(), retrieved_at=NOW.replace(tzinfo=None))

    def test_rejects_ambiguous_saved_json(self):
        for raw in (
            b'{"articles": [{"not": "a link"}], "articles": []}',
            b'{"articles": [{"url": "https://wrong.example.org/story", '
            b'"url": "https://news.example.org/story", "seendate": "20261207T120000Z"}]}',
            b'{"articles": [], "ignored": NaN}',
            '{"articles": []}'.encode("utf-16"),
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_discovery(raw, retrieved_at=NOW)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires a named pipe")
    def test_offline_preview_refuses_pipe_without_waiting_for_a_writer(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "response.json"
            os.mkfifo(path)
            preview = subprocess.run([
                sys.executable, "-m", "sportsodds.gdelt_news", str(path),
                "--retrieved-at", NOW.isoformat(),
            ], capture_output=True, text=True, timeout=2, check=False)
        self.assertEqual(2, preview.returncode)
        self.assertEqual("", preview.stdout)

    def test_rejects_ambiguous_or_non_https_publisher_links(self):
        for url in ("http://news.example.com", "https://127.0.0.1/story",
                    "https://user@news.example.com/story", "https://site.example.com:8080",
                    "https://a.example.com\\@fake.example.com", "javascript:alert(1)"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                parse_discovery(body(sample(url=url)), retrieved_at=NOW)

    def test_preview_refuses_lossy_or_noncanonical_acquisition_time(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "sample.json"
            path.write_bytes(body(sample()))
            for stamp in ("2026-12-07T16:00:00.0000001Z", "2026-12-07 16:00:00Z",
                          "2026-12-07T15:00:00+00:60", "2026-12-07T16:00:00-00:00:00"):
                with self.subTest(stamp=stamp):
                    r = subprocess.run([
                        sys.executable, "-m", "sportsodds.gdelt_news", str(path),
                        "--retrieved-at", stamp,
                    ], capture_output=True, text=True, timeout=5, check=False)
                    self.assertEqual(2, r.returncode)
                    self.assertEqual("", r.stdout)

    def test_offline_preview_outputs_only_attributed_links_and_actual_acquisition_time(self):
        def run_preview(path, timestamp):
            return subprocess.run([
                sys.executable, "-m", "sportsodds.gdelt_news", str(path), "--retrieved-at", timestamp,
            ], capture_output=True, text=True, timeout=5, check=False)

        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "sample.json"
            path.write_bytes(body(sample()))
            good = run_preview(path, "2026-12-07T11:00:00-05:00")
            self.assertEqual(0, good.returncode, good.stderr)
            result = json.loads(good.stdout)
            self.assertTrue(result["discovery_only"])
            self.assertEqual("https://www.gdeltproject.org/", result["attribution_url"])
            self.assertEqual(NOW.isoformat(), result["retrieved_at"])
            self.assertEqual("https://sports.example.com/story", result["links"][0]["url"])
            self.assertNotIn("Not retained", good.stdout)
            for wrong_time in ("2026-12-07T16:00:00", "2026-12-07T11:00:00Z"):
                result = run_preview(path, wrong_time)
                self.assertNotEqual(0, result.returncode)
                self.assertEqual("", result.stdout)
            path.write_bytes(b"sensitive untrusted payload")
            bad = run_preview(path, NOW.isoformat())
            self.assertNotEqual(0, bad.returncode)
            self.assertEqual("", bad.stdout)
            self.assertNotIn("sensitive", bad.stderr)
