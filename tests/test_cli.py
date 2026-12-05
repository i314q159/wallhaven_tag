import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wallhaven_tag import utils
from wallhaven_tag.cli import cli


class FakeClient:
    """Minimal async stand-in for :class:`AsyncWallhavenAPI`."""

    def __init__(self):
        self.search_calls = []
        self.iter_calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return None

    async def search(self, *, q=None, page=None, **kwargs):
        self.search_calls.append({"q": q, "page": page})
        return {
            "data": [{"path": "https://example.com/1.jpg"}],
            "meta": {"query": {"tag": "anime"}, "last_page": 2},
        }

    async def iter_search(self, **params):
        self.iter_calls.append(params)
        yield {"path": "https://example.com/2.jpg"}


class CLITests(unittest.TestCase):
    def test_cli_collects_all_pages(self):
        client = FakeClient()
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(
                utils, "load_config", return_value={"wallhaven": {"key": "k"}}
            ),
            mock.patch.object(utils, "get_proxy", return_value=None),
            mock.patch.object(utils, "project_root", return_value=Path(tmp)),
            mock.patch.object(utils, "init_async", return_value=client),
        ):
            result = cli(["wallhaven-tag", "42"])

            path = Path(result)
            self.assertEqual(path.name, "anime_42.txt")
            self.assertEqual(
                path.read_text(encoding="utf-8").splitlines(),
                ["https://example.com/1.jpg", "https://example.com/2.jpg"],
            )

        self.assertEqual(client.search_calls, [{"q": "id:42", "page": 1}])
        self.assertEqual(client.iter_calls, [{"q": "id:42", "page": 2}])


if __name__ == "__main__":
    unittest.main()
