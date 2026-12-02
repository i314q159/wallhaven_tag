import unittest

import requests

from api.api_v1 import (
    API_BASE_URL,
    AuthenticationError,
    NotFoundError,
    RateLimitError,
    WallhavenAPI,
    WallhavenAPIError,
)


class FakeResponse:
    def __init__(self, payload=None, *, status_code=200, headers=None, text=""):
        self._payload = payload
        self.status_code = status_code
        self.headers = headers or {}
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}
        self.proxies = {}
        self.calls = []
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def close(self):
        self.closed = True


def make_client(*responses, api_key="test-key", **client_kwargs):
    session = FakeSession(responses)
    return (
        WallhavenAPI(api_key=api_key, session=session, **client_kwargs),
        session,
    )


class WallhavenAPITests(unittest.TestCase):
    def test_get_retries_transient_connection_errors(self):
        client, session = make_client(
            requests.ConnectionError("SSL EOF"),
            requests.Timeout("timed out"),
            FakeResponse({"data": {"id": "94x38z"}}),
            retries=3,
            retry_backoff=0,
        )

        self.assertEqual(client.get_wallpaper("94x38z"), {"id": "94x38z"})
        self.assertEqual(len(session.calls), 3)

    def test_get_raises_after_retries_exhausted(self):
        client, session = make_client(
            requests.ConnectionError("SSL EOF"),
            requests.ConnectionError("SSL EOF"),
            retries=2,
            retry_backoff=0,
        )

        with self.assertRaises(WallhavenAPIError) as ctx:
            client.get_wallpaper("94x38z")
        self.assertIn("after 2 attempt(s)", str(ctx.exception))
        self.assertEqual(len(session.calls), 2)

    def test_get_does_not_retry_permanent_errors(self):
        client, session = make_client(
            requests.exceptions.InvalidURL("bad url"),
            retry_backoff=0,
        )

        with self.assertRaises(WallhavenAPIError):
            client.get_wallpaper("94x38z")
        self.assertEqual(len(session.calls), 1)

    def test_get_wallpaper_sends_api_key_header(self):
        client, session = make_client(
            FakeResponse({"data": {"id": "94x38z"}})
        )

        wallpaper = client.get_wallpaper("94x38z")

        self.assertEqual(wallpaper["id"], "94x38z")
        self.assertEqual(session.calls[0]["url"], f"{API_BASE_URL}/w/94x38z")
        self.assertEqual(session.headers["X-API-Key"], "test-key")

    def test_get_tag(self):
        client, session = make_client(FakeResponse({"data": {"id": 1}}))

        self.assertEqual(client.get_tag(1), {"id": 1})
        self.assertEqual(session.calls[0]["url"], f"{API_BASE_URL}/tag/1")

    def test_search_maps_parameters_and_drops_none(self):
        client, session = make_client(FakeResponse({"data": [], "meta": {}}))

        client.search(q="anime", categories="111", top_range="1M", page=2)

        self.assertEqual(
            session.calls[0]["params"],
            {"q": "anime", "categories": "111", "topRange": "1M", "page": 2},
        )

    def test_search_joins_sequences(self):
        client, session = make_client(FakeResponse({"data": [], "meta": {}}))

        client.search(resolutions=["1920x1080", "2560x1440"])

        self.assertEqual(
            session.calls[0]["params"],
            {"resolutions": "1920x1080,2560x1440"},
        )

    def test_settings_requires_api_key(self):
        client, session = make_client(api_key=None)

        with self.assertRaises(AuthenticationError):
            client.get_settings()
        self.assertEqual(session.calls, [])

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
                    FakeResponse(
                        {"error": "boom"},
                        status_code=status,
                        headers={"Retry-After": "30"},
                    )
                )
                with self.assertRaises(expected) as ctx:
                    client.get_wallpaper("missing")
                self.assertEqual(ctx.exception.status_code, status)
                self.assertEqual(str(ctx.exception), "boom")

    def test_rate_limit_exposes_retry_after(self):
        client, _ = make_client(
            FakeResponse(
                {"error": "slow down"},
                status_code=429,
                headers={"Retry-After": "12"},
            )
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
        client, session = make_client(FakeResponse(first), FakeResponse(second))

        ids = [item["id"] for item in client.iter_search(q="anime", sorting="random")]

        self.assertEqual(ids, ["a", "b"])
        self.assertEqual(session.calls[0]["params"]["page"], 1)
        self.assertEqual(session.calls[1]["params"]["page"], 2)
        self.assertEqual(session.calls[1]["params"]["seed"], "abc123")

    def test_get_collections_without_username_requires_api_key(self):
        client, session = make_client(api_key=None)

        with self.assertRaises(AuthenticationError):
            client.get_collections()
        self.assertEqual(session.calls, [])

    def test_get_collection_url(self):
        client, session = make_client(
            FakeResponse({"data": [], "meta": {"last_page": 1}})
        )

        client.get_collection("some user", 42, page=3, purity="100")

        self.assertEqual(
            session.calls[0]["url"],
            f"{API_BASE_URL}/collections/some%20user/42",
        )
        self.assertEqual(session.calls[0]["params"], {"page": 3, "purity": "100"})

    def test_iter_collection_follows_pages(self):
        first = {
            "data": [{"id": "a"}],
            "meta": {"current_page": 1, "last_page": 2},
        }
        second = {
            "data": [{"id": "b"}],
            "meta": {"current_page": 2, "last_page": 2},
        }
        client, session = make_client(FakeResponse(first), FakeResponse(second))

        ids = [item["id"] for item in client.iter_collection("user", 7)]

        self.assertEqual(ids, ["a", "b"])
        self.assertEqual(session.calls[0]["params"], {"page": 1})
        self.assertEqual(session.calls[1]["params"], {"page": 2})


if __name__ == "__main__":
    unittest.main()
