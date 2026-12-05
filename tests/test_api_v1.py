import unittest

import httpx

from api.api_v1 import (
    API_BASE_URL,
    AsyncWallhavenAPI,
    AuthenticationError,
    NotFoundError,
    RateLimitError,
    WallhavenAPI,
    WallhavenAPIError,
)


class FakeTransport(httpx.BaseTransport):
    """Replay queued responses/exceptions and record outgoing requests."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def response(payload=None, *, status_code=200, headers=None, text=""):
    if payload is not None:
        return httpx.Response(status_code, json=payload, headers=headers)
    return httpx.Response(status_code, text=text, headers=headers)


def make_client(case, *responses, api_key="test-key", **client_kwargs):
    transport = FakeTransport(responses)
    http_client = httpx.Client(transport=transport)
    case.addCleanup(http_client.close)
    return (
        WallhavenAPI(api_key=api_key, client=http_client, **client_kwargs),
        transport,
    )


def query(request: httpx.Request) -> dict[str, str]:
    return dict(request.url.params)


class WallhavenAPITests(unittest.TestCase):
    def test_get_retries_transient_connection_errors(self):
        client, transport = make_client(
            self,
            httpx.ConnectError("SSL EOF"),
            httpx.ReadTimeout("timed out"),
            response({"data": {"id": "94x38z"}}),
            retries=3,
            retry_backoff=0,
        )

        self.assertEqual(client.get_wallpaper("94x38z"), {"id": "94x38z"})
        self.assertEqual(len(transport.requests), 3)

    def test_get_raises_after_retries_exhausted(self):
        client, transport = make_client(
            self,
            httpx.ConnectError("SSL EOF"),
            httpx.ConnectError("SSL EOF"),
            retries=2,
            retry_backoff=0,
        )

        with self.assertRaises(WallhavenAPIError) as ctx:
            client.get_wallpaper("94x38z")
        self.assertIn("after 2 attempt(s)", str(ctx.exception))
        self.assertEqual(len(transport.requests), 2)

    def test_get_does_not_retry_permanent_errors(self):
        client, transport = make_client(
            self,
            httpx.InvalidURL("bad url"),
            retry_backoff=0,
        )

        with self.assertRaises(WallhavenAPIError):
            client.get_wallpaper("94x38z")
        self.assertEqual(len(transport.requests), 1)

    def test_get_wallpaper_sends_api_key_header(self):
        client, transport = make_client(
            self, response({"data": {"id": "94x38z"}})
        )

        wallpaper = client.get_wallpaper("94x38z")

        self.assertEqual(wallpaper["id"], "94x38z")
        self.assertEqual(
            str(transport.requests[0].url), f"{API_BASE_URL}/w/94x38z"
        )
        self.assertEqual(client.headers["X-API-Key"], "test-key")

    def test_request_headers_override_httpx_defaults(self):
        client, transport = make_client(self, response({"data": {"id": "x"}}))

        client.get_wallpaper("x")

        headers = transport.requests[0].headers
        self.assertEqual(headers["Accept"], "application/json")
        self.assertEqual(headers["User-Agent"], "wallhaven-tag/0.1.0")
        self.assertEqual(headers["X-API-Key"], "test-key")

    def test_get_tag(self):
        client, transport = make_client(self, response({"data": {"id": 1}}))

        self.assertEqual(client.get_tag(1), {"id": 1})
        self.assertEqual(str(transport.requests[0].url), f"{API_BASE_URL}/tag/1")

    def test_search_maps_parameters_and_drops_none(self):
        client, transport = make_client(self, response({"data": [], "meta": {}}))

        client.search(q="anime", categories="111", top_range="1M", page=2)

        self.assertEqual(
            query(transport.requests[0]),
            {"q": "anime", "categories": "111", "topRange": "1M", "page": "2"},
        )

    def test_search_joins_sequences(self):
        client, transport = make_client(self, response({"data": [], "meta": {}}))

        client.search(resolutions=["1920x1080", "2560x1440"])

        self.assertEqual(
            query(transport.requests[0]),
            {"resolutions": "1920x1080,2560x1440"},
        )

    def test_settings_requires_api_key(self):
        client, transport = make_client(self, api_key=None)

        with self.assertRaises(AuthenticationError):
            client.get_settings()
        self.assertEqual(transport.requests, [])

    def test_http_error_mapping(self):
        cases = [
            (401, AuthenticationError),
            (404, NotFoundError),
            (429, RateLimitError),
            (500, WallhavenAPIError),
        ]
        for status, expected in cases:
            with self.subTest(status=status):
                client, _ = make_client(
                    self,
                    response(
                        {"error": "boom"},
                        status_code=status,
                        headers={"Retry-After": "30"},
                    ),
                )
                with self.assertRaises(expected) as ctx:
                    client.get_wallpaper("missing")
                self.assertEqual(ctx.exception.status_code, status)
                self.assertEqual(str(ctx.exception), "boom")

    def test_rate_limit_exposes_retry_after(self):
        client, _ = make_client(
            self,
            response(
                {"error": "slow down"},
                status_code=429,
                headers={"Retry-After": "12"},
            ),
        )

        with self.assertRaises(RateLimitError) as ctx:
            client.get_wallpaper("94x38z")
        self.assertEqual(ctx.exception.retry_after, 12)

    def test_iter_search_follows_pages_and_reuses_seed(self):
        first = {
            "data": [{"id": "a"}],
            "meta": {"current_page": 1, "last_page": 2, "seed": "abc123"},
        }
        second = {
            "data": [{"id": "b"}],
            "meta": {"current_page": 2, "last_page": 2, "seed": "abc123"},
        }
        client, transport = make_client(
            self, response(first), response(second)
        )

        ids = [item["id"] for item in client.iter_search(q="anime", sorting="random")]

        self.assertEqual(ids, ["a", "b"])
        self.assertEqual(query(transport.requests[0])["page"], "1")
        self.assertEqual(query(transport.requests[1])["page"], "2")
        self.assertEqual(query(transport.requests[1])["seed"], "abc123")

    def test_get_collections_without_username_requires_api_key(self):
        client, transport = make_client(self, api_key=None)

        with self.assertRaises(AuthenticationError):
            client.get_collections()
        self.assertEqual(transport.requests, [])

    def test_get_collection_url(self):
        client, transport = make_client(
            self, response({"data": [], "meta": {"last_page": 1}})
        )

        client.get_collection("some user", 42, page=3, purity="100")

        self.assertEqual(
            str(transport.requests[0].url.copy_with(query=None)),
            f"{API_BASE_URL}/collections/some%20user/42",
        )
        self.assertEqual(
            query(transport.requests[0]), {"page": "3", "purity": "100"}
        )

    def test_download_streams_to_destination(self):
        import tempfile
        from pathlib import Path

        body = b"wallpaper-bytes" * 10_000
        client, transport = make_client(self, httpx.Response(200, content=body))

        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "picture.jpg"
            written = client.download(
                "https://example.com/full/picture.jpg",
                destination,
                chunk_size=1024,
            )
            self.assertEqual(written, destination)
            self.assertEqual(destination.read_bytes(), body)
            self.assertFalse(destination.with_name("picture.jpg.part").exists())

        self.assertEqual(
            str(transport.requests[0].url),
            "https://example.com/full/picture.jpg",
        )

    def test_download_removes_partial_file_on_error(self):
        import tempfile
        from pathlib import Path

        client, _ = make_client(
            self,
            httpx.Response(500, text="boom"),
            retries=1,
        )

        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "picture.jpg"
            with self.assertRaises(WallhavenAPIError) as ctx:
                client.download(
                    "https://example.com/full/picture.jpg",
                    destination,
                    retries=1,
                )
            self.assertIn("boom", str(ctx.exception))
            self.assertFalse(destination.exists())
            self.assertFalse(destination.with_name("picture.jpg.part").exists())

    def test_iter_collection_follows_pages(self):
        first = {
            "data": [{"id": "a"}],
            "meta": {"current_page": 1, "last_page": 2},
        }
        second = {
            "data": [{"id": "b"}],
            "meta": {"current_page": 2, "last_page": 2},
        }
        client, transport = make_client(
            self, response(first), response(second)
        )

        ids = [item["id"] for item in client.iter_collection("user", 7)]

        self.assertEqual(ids, ["a", "b"])
        self.assertEqual(query(transport.requests[0]), {"page": "1"})
        self.assertEqual(query(transport.requests[1]), {"page": "2"})


class FakeAsyncTransport(httpx.AsyncBaseTransport):
    """Async counterpart of :class:`FakeTransport`."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_async_client(case, *responses, api_key="test-key", **client_kwargs):
    transport = FakeAsyncTransport(responses)
    http_client = httpx.AsyncClient(transport=transport)
    case.addAsyncCleanup(http_client.aclose)
    return (
        AsyncWallhavenAPI(api_key=api_key, client=http_client, **client_kwargs),
        transport,
    )


class AsyncWallhavenAPITests(unittest.IsolatedAsyncioTestCase):
    async def test_get_wallpaper(self):
        client, transport = make_async_client(
            self, response({"data": {"id": "94x38z"}})
        )

        wallpaper = await client.get_wallpaper("94x38z")

        self.assertEqual(wallpaper["id"], "94x38z")
        self.assertEqual(
            str(transport.requests[0].url), f"{API_BASE_URL}/w/94x38z"
        )
        self.assertEqual(client.headers["X-API-Key"], "test-key")

    async def test_get_retries_transient_connection_errors(self):
        client, transport = make_async_client(
            self,
            httpx.ConnectError("SSL EOF"),
            httpx.ReadTimeout("timed out"),
            response({"data": {"id": "94x38z"}}),
            retries=3,
            retry_backoff=0,
        )

        self.assertEqual(await client.get_wallpaper("94x38z"), {"id": "94x38z"})
        self.assertEqual(len(transport.requests), 3)

    async def test_iter_search_follows_pages_and_reuses_seed(self):
        first = {
            "data": [{"id": "a"}],
            "meta": {"current_page": 1, "last_page": 2, "seed": "abc123"},
        }
        second = {
            "data": [{"id": "b"}],
            "meta": {"current_page": 2, "last_page": 2, "seed": "abc123"},
        }
        client, transport = make_async_client(
            self, response(first), response(second)
        )

        ids = [
            item["id"]
            async for item in client.iter_search(q="anime", sorting="random")
        ]

        self.assertEqual(ids, ["a", "b"])
        self.assertEqual(query(transport.requests[0])["page"], "1")
        self.assertEqual(query(transport.requests[1])["page"], "2")
        self.assertEqual(query(transport.requests[1])["seed"], "abc123")

    async def test_http_error_mapping(self):
        client, _ = make_async_client(
            self, response({"error": "missing"}, status_code=404)
        )

        with self.assertRaises(NotFoundError):
            await client.get_wallpaper("missing")

    async def test_download_streams_to_destination(self):
        import tempfile
        from pathlib import Path

        body = b"wallpaper-bytes" * 10_000
        client, transport = make_async_client(
            self, httpx.Response(200, content=body)
        )

        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "picture.jpg"
            written = await client.download(
                "https://example.com/full/picture.jpg",
                destination,
                chunk_size=1024,
            )
            self.assertEqual(written, destination)
            self.assertEqual(destination.read_bytes(), body)
            self.assertFalse(destination.with_name("picture.jpg.part").exists())

        self.assertEqual(
            str(transport.requests[0].url),
            "https://example.com/full/picture.jpg",
        )


if __name__ == "__main__":
    unittest.main()
