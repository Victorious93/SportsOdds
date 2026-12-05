import io
import socket
import unittest
import urllib.error

from sportsodds import transport
from sportsodds.transport import Request, TransportError

HOSTS = frozenset({"api.example.test"})
URL = "https://api.example.test/v1/stats?date=2026-12-01"


class FakeResp(io.BytesIO):
    def __init__(self, body, status=200):
        super().__init__(body)
        self.status = status


class FakeOpener:
    def __init__(self, body=b"{}", status=200, exc=None):
        self.body, self.status, self.exc, self.seen = body, status, exc, None

    def open(self, req, timeout):
        self.seen = (req, timeout)
        if self.exc:
            raise self.exc
        return FakeResp(self.body, self.status)


class ValidateTests(unittest.TestCase):
    def refused(self, **kw):
        args = dict(url=URL, allowed_hosts=HOSTS) | kw
        with self.assertRaises(TransportError):
            transport.validate(Request(**args))

    def test_refusals(self):
        self.refused(url="http://api.example.test/v1")
        self.refused(url="https://evil.test/v1")
        self.refused(url="https://user:pw@api.example.test/v1")
        for name in ("api_key", "APIKEY", "token", "key"):
            self.refused(url=f"https://api.example.test/v1?{name}=x")
        self.refused(credential="s3cret")
        self.refused(credential_header="Authorization")
        self.refused(timeout_s=0)
        self.refused(timeout_s=61)
        self.refused(max_bytes=0)
        self.refused(max_bytes=transport.MAX_BYTES_LIMIT + 1)
        self.refused(max_bytes=True)

    def test_accepts_and_host_case_insensitive(self):
        transport.validate(Request("https://API.example.test/v1?date=x", HOSTS))


class GetTests(unittest.TestCase):
    def test_headers_and_credential(self):
        op = FakeOpener(b'{"ok":1}')
        req = Request(URL, HOSTS, "Authorization", "s3cret", timeout_s=5)
        resp = transport.get(req, opener=op)
        self.assertEqual((resp.status, resp.body, resp.request_id), (200, b'{"ok":1}', req.request_id))
        sent, timeout = op.seen
        self.assertEqual(timeout, 5)
        self.assertEqual(sent.get_header("Authorization"), "s3cret")
        self.assertEqual(sent.get_header("X-request-id"), req.request_id)
        self.assertNotIn("s3cret", repr(req))

    def test_size_cap_rejects(self):
        req = Request(URL, HOSTS, max_bytes=4)
        transport.get(req, opener=FakeOpener(b"1234"))
        with self.assertRaises(TransportError):
            transport.get(req, opener=FakeOpener(b"12345"))

    def test_errors_redacted(self):
        req = Request(URL, HOSTS, "Authorization", "s3cret")
        errs = (urllib.error.HTTPError(URL, 401, "s3cret bad", {}, None),
                socket.timeout("s3cret"), OSError("s3cret"))
        for exc in errs:
            with self.assertRaises(TransportError) as ctx:
                transport.get(req, opener=FakeOpener(exc=exc))
            self.assertNotIn("s3cret", str(ctx.exception))
            self.assertIsNone(ctx.exception.__cause__)

    def test_redirects_refused(self):
        handler = transport._NoRedirect()
        with self.assertRaises(TransportError):
            handler.redirect_request(None, None, 302, "Found", {}, "https://evil.test/")


if __name__ == "__main__":
    unittest.main()
