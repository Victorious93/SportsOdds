import contextlib
import io
import json
from hashlib import sha256
from pathlib import Path
import tempfile
from unittest import TestCase

from sportsodds import news_review_import as review


class NewsReviewPreviewTest(TestCase):
    payload = (b'{"version":1,"reviewed_at":"2026-12-11T12:00:00+00:00",'
               b'"players":{"private-player":"private-note"}}')

    def test_preview_returns_only_bounded_metadata_of_exact_bytes(self):
        self.assertEqual(review.preview_news_review(self.payload), {
            "status": "shape_valid_not_approved",
            "sha256": sha256(self.payload).hexdigest(),
            "reviewed_at": "2026-12-11T12:00:00+00:00",
            "player_count": 1,
        })
        self.assertNotEqual(review.preview_news_review(self.payload + b" ")["sha256"],
                            review.preview_news_review(self.payload)["sha256"])

    def test_invalid_or_discovery_payload_is_refused_without_echo(self):
        for body in (b'{"items":[]}', self.payload.replace(b'"private-note"', b"123"),
                     self.payload.replace(b"private-note", b" "), b"x" * (review.MAX_BYTES + 1)):
            with self.subTest(length=len(body)), self.assertRaisesRegex(
                    review.NewsReviewDenied, "^Invalid offline news review$"):
                review.preview_news_review(body)

    def test_timestamp_must_be_representable_in_store_utc(self):
        original = b"2026-12-11T12:00:00+00:00"
        for stamp in (b"0001-01-01T00:00:00+01:00", b"9999-12-31T23:59:59-01:00"):
            with self.subTest(stamp=stamp), self.assertRaisesRegex(
                    review.NewsReviewDenied, "^Invalid offline news review$"):
                review.preview_news_review(self.payload.replace(original, stamp))
        stamp = b"2026-12-11T07:00:00-05:00"
        result = review.preview_news_review(self.payload.replace(original, stamp))
        self.assertEqual(result["reviewed_at"], stamp.decode())

    def test_preview_does_not_parse_lossy_or_normalizing_timestamps(self):
        original = b"2026-12-11T12:00:00+00:00"
        for stamp in (
            b"2026-12-11T12:00:00.0000009+00:00",
            b"2026-12-11T12:00:00+00:60",
            b"2026-12-11T12:00:00+01:00:01",
            b"2026-12-11 12:00:00+00:00",
        ):
            with self.subTest(stamp=stamp), self.assertRaisesRegex(
                    review.NewsReviewDenied, "^Invalid offline news review$"):
                review.preview_news_review(self.payload.replace(original, stamp))
        for stamp, expected in (
            (b"2026-12-11T12:00:00.000001Z", "2026-12-11T12:00:00.000001+00:00"),
            (b"2026-12-11T07:00:00.25-05:00", "2026-12-11T07:00:00.250000-05:00"),
        ):
            result = review.preview_news_review(self.payload.replace(original, stamp))
            self.assertEqual(result["reviewed_at"], expected)

    def test_cli_neither_echoes_evidence_nor_creates_an_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "review.json"
            path.write_bytes(self.payload)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(review.main([str(path)]), 0)
                self.assertEqual(review.main([str(path.with_name("missing"))]), 1)
            self.assertEqual(json.loads(out.getvalue())["status"], "shape_valid_not_approved")
            self.assertNotIn("private", out.getvalue())
            self.assertEqual(err.getvalue().strip(), "Offline news review unavailable")
            self.assertEqual(list(Path(directory).iterdir()), [path])
