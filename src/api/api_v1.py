"""Wallhaven API v1 client built on :mod:`requests`.

API reference: https://wallhaven.cc/help/api

The API only exposes ``GET`` endpoints. Authentication is done either with the
``apikey`` query parameter or with the ``X-API-Key`` header; this client uses
the header so the key never ends up in URLs or logs.

Usage::

    from api.api_v1 import WallhavenAPI

    with WallhavenAPI(api_key="...") as wallhaven:
        wallpaper = wallhaven.get_wallpaper("94x38z")
        for item in wallhaven.iter_search(q="anime", sorting="random"):
            print(item["id"])

Errors are raised as :class:`WallhavenAPIError` (or one of its subclasses)
instead of leaking ``requests`` exceptions to the caller.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

API_BASE_URL = "https://wallhaven.cc/api/v1"
DEFAULT_TIMEOUT = 30.0
DEFAULT_RETRIES = 3
DEFAULT_RETRY_BACKOFF = 1.0
DEFAULT_USER_AGENT = "wallhaven-tag/0.1.0"

__all__ = [
    "API_BASE_URL",
    "DEFAULT_TIMEOUT",
    "AuthenticationError",
    "NotFoundError",
    "RateLimitError",
    "WallhavenAPI",
    "WallhavenAPIError",
    "get_tag_info",
    "get_wallpaper_info",
]


class WallhavenAPIError(Exception):
    """Base exception for all Wallhaven API failures.

    Attributes:
        status_code: HTTP status code, when the error came from a response.
        response: The originating :class:`requests.Response`, when available.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response: requests.Response | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response = response


class AuthenticationError(WallhavenAPIError):
    """Raised for HTTP 401 (missing, invalid or insufficient API key)."""


class NotFoundError(WallhavenAPIError):
    """Raised for HTTP 404 (unknown wallpaper, tag, collection, ...)."""


class RateLimitError(WallhavenAPIError):
    """Raised for HTTP 429 (more than 45 API calls per minute).

    Attributes:
        retry_after: Seconds to wait before retrying, if the server sent a
            ``Retry-After`` header.
    """

    def __init__(
        self,
        message: str,
        *,
        retry_after: int | None = None,
        status_code: int | None = None,
        response: requests.Response | None = None,
    ) -> None:
        super().__init__(message, status_code=status_code, response=response)
        self.retry_after = retry_after


def _clean_params(params: Mapping[str, Any] | None) -> dict[str, Any]:
    """Drop ``None`` values and turn sequences into comma-separated strings."""
    cleaned: dict[str, Any] = {}
    for key, value in (params or {}).items():
        if value is None:
            continue
        if isinstance(value, (list, tuple, set, frozenset)):
            value = ",".join(str(item) for item in value)
        elif isinstance(value, bool):
            value = "1" if value else "0"
        cleaned[key] = value
    return cleaned


def _error_message(response: requests.Response) -> str:
    """Extract a useful message from an error response."""
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, Mapping):
        for key in ("error", "message"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()

    text = (response.text or "").strip()
    if text:
        return text[:200]
    return f"HTTP {response.status_code}"


def _parse_retry_after(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


class WallhavenAPI:
    """A thin, typed wrapper around the Wallhaven API v1.

    Args:
        api_key: API key from the account settings. Falls back to the
            ``WALLHAVEN_API_KEY`` environment variable when omitted.
        timeout: Per-request timeout in seconds.
        proxies: Proxy URL or a ``requests`` proxies mapping.
        retries: Attempts for transient connection/TLS failures on API
            requests.
        retry_backoff: Seconds of linear backoff between retries.
        session: Optional pre-configured :class:`requests.Session` (useful for
            tests or shared connection pools).
        base_url: Override the API root, mainly for testing.
        user_agent: Value for the ``User-Agent`` header.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        proxies: str | Mapping[str, str] | None = None,
        retries: int = DEFAULT_RETRIES,
        retry_backoff: float = DEFAULT_RETRY_BACKOFF,
        session: requests.Session | None = None,
        base_url: str = API_BASE_URL,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self.api_key = api_key or os.environ.get("WALLHAVEN_API_KEY")
        self.timeout = timeout
        self.retries = max(1, retries)
        self.retry_backoff = retry_backoff
        self.base_url = base_url.rstrip("/")
        self.session = session if session is not None else requests.Session()

        self.session.headers.setdefault("Accept", "application/json")
        if user_agent:
            self.session.headers.setdefault("User-Agent", user_agent)
        if self.api_key:
            self.session.headers["X-API-Key"] = self.api_key

        if proxies:
            if isinstance(proxies, str):
                proxies = {"http": proxies, "https": proxies}
            self.session.proxies.update(proxies)

    @property
    def headers(self) -> Any:
        """Headers sent with every request (includes ``X-API-Key``)."""
        return self.session.headers

    def __enter__(self) -> WallhavenAPI:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP session."""
        self.session.close()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _require_api_key(self, action: str) -> None:
        if not self.api_key:
            raise AuthenticationError(f"An API key is required to {action}.")

    def _raise_for_status(self, response: requests.Response) -> None:
        status = response.status_code
        if status < 400:
            return

        message = _error_message(response)
        kwargs = {"status_code": status, "response": response}
        if status == 401:
            raise AuthenticationError(message, **kwargs)
        if status == 404:
            raise NotFoundError(message, **kwargs)
        if status == 429:
            raise RateLimitError(
                message,
                retry_after=_parse_retry_after(response.headers.get("Retry-After")),
                **kwargs,
            )
        raise WallhavenAPIError(message, **kwargs)

    def _get(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/{path.lstrip('/')}"
        attempts = self.retries
        for attempt in range(1, attempts + 1):
            try:
                response = self.session.get(
                    url,
                    params=_clean_params(params) or None,
                    timeout=self.timeout,
                )
                break
            except (requests.ConnectionError, requests.Timeout) as exc:
                # Proxies and TLS tunnels drop connections occasionally; treat
                # timeouts/SSL EOFs as transient instead of aborting the run.
                if attempt >= attempts:
                    raise WallhavenAPIError(
                        f"Request to {url} failed after {attempts} "
                        f"attempt(s): {exc}"
                    ) from exc
                time.sleep(self.retry_backoff * attempt)
            except requests.RequestException as exc:
                # Non-transient failures (bad URL, missing schema, ...) are not
                # worth retrying.
                raise WallhavenAPIError(f"Request to {url} failed: {exc}") from exc

        self._raise_for_status(response)

        try:
            payload = response.json()
        except ValueError as exc:
            raise WallhavenAPIError(
                f"Response from {url} is not valid JSON.",
                status_code=response.status_code,
                response=response,
            ) from exc

        if not isinstance(payload, dict):
            raise WallhavenAPIError(
                f"Unexpected response shape from {url}.",
                status_code=response.status_code,
                response=response,
            )
        return payload

    # ------------------------------------------------------------------
    # Wallpapers
    # ------------------------------------------------------------------
    def get_wallpaper(self, wallpaper_id: str) -> dict[str, Any]:
        """Return the ``data`` object for a wallpaper, e.g. ``94x38z``.

        NSFW wallpapers require a valid API key.
        """
        return self._get(f"w/{quote(str(wallpaper_id), safe='')}")["data"]

    # ------------------------------------------------------------------
    # Tags
    # ------------------------------------------------------------------
    def get_tag(self, tag_id: int | str) -> dict[str, Any]:
        """Return the ``data`` object for a tag, e.g. ``1``."""
        return self._get(f"tag/{quote(str(tag_id), safe='')}")["data"]

    # ------------------------------------------------------------------
    # Search / listings
    # ------------------------------------------------------------------
    def search(
        self,
        *,
        q: str | None = None,
        categories: str | None = None,
        purity: str | None = None,
        sorting: str | None = None,
        order: str | None = None,
        top_range: str | None = None,
        atleast: str | None = None,
        resolutions: str | None = None,
        ratios: str | None = None,
        colors: str | None = None,
        page: int | None = None,
        seed: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Search wallpapers and return the full ``{data, meta}`` payload.

        Parameter notes (see the official docs for the complete reference):

        * ``q``: ``tagname``, ``-tagname``, ``+tag1 +tag2``, ``@username``,
          ``id:123``, ``type:png``, ``like:<wallpaper id>``.
        * ``categories``: three bits, e.g. ``"111"`` (general/anime/people).
        * ``purity``: three bits, e.g. ``"100"`` (sfw/sketchy/nsfw). NSFW
          requires a valid API key.
        * ``sorting``: ``date_added``, ``relevance``, ``random``, ``views``,
          ``favorites``, ``toplist``.
        * ``order``: ``desc`` or ``asc``.
        * ``top_range``: ``1d``, ``3d``, ``1w``, ``1M``, ``3M``, ``6M``,
          ``1y`` (``sorting`` must be ``toplist``).
        * ``atleast``: minimum resolution, e.g. ``"1920x1080"``.
        * ``resolutions`` / ``ratios`` / ``colors``: comma-separated values.
        * ``page``: 1-based page number (24 results per page by default).
        * ``seed``: reuse the ``meta["seed"]`` returned by a random search to
          page through a stable random result set.
        """
        params = {
            "q": q,
            "categories": categories,
            "purity": purity,
            "sorting": sorting,
            "order": order,
            "topRange": top_range,
            "atleast": atleast,
            "resolutions": resolutions,
            "ratios": ratios,
            "colors": colors,
            "page": page,
            "seed": seed,
        }
        # Forward unknown keywords unchanged, so new API parameters keep working.
        params.update(extra)
        return self._get("search", params)

    def iter_search(self, **params: Any) -> Iterator[dict[str, Any]]:
        """Yield every wallpaper matching :meth:`search`, page by page.

        Accepts the same keyword arguments as :meth:`search`, except ``page``.
        Random searches reuse the seed returned in ``meta`` so pages do not
        overlap.
        """
        page = int(params.pop("page", 1) or 1)
        while True:
            payload = self.search(page=page, **params)
            yield from payload.get("data") or []

            meta = payload.get("meta") or {}
            last_page = int(meta.get("last_page") or page)
            if page >= last_page:
                return
            page += 1
            if meta.get("seed") and not params.get("seed"):
                params["seed"] = meta["seed"]

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_settings(self) -> dict[str, Any]:
        """Return the authenticated user's settings. Requires an API key."""
        self._require_api_key("read the authenticated user's settings")
        return self._get("settings")["data"]

    # ------------------------------------------------------------------
    # Collections
    # ------------------------------------------------------------------
    def get_collections(self, username: str | None = None) -> list[dict[str, Any]]:
        """Return a user's collections.

        Without ``username`` this lists all collections of the authenticated
        user (private ones included) and requires an API key. With a
        ``username`` it lists that user's public collections.
        """
        if username is None:
            self._require_api_key("list your own collections")
            payload = self._get("collections")
        else:
            payload = self._get(f"collections/{quote(str(username), safe='')}")
        return payload.get("data") or []

    def get_collection(
        self,
        username: str,
        collection_id: int | str,
        *,
        page: int | None = None,
        purity: str | None = None,
    ) -> dict[str, Any]:
        """Return one page of a collection as ``{data, meta}``.

        Only the ``purity`` filter is supported for collection listings.
        Authenticated users can read their own private collections.
        """
        path = (
            f"collections/{quote(str(username), safe='')}/"
            f"{quote(str(collection_id), safe='')}"
        )
        return self._get(path, {"page": page, "purity": purity})

    def iter_collection(
        self,
        username: str,
        collection_id: int | str,
        *,
        purity: str | None = None,
        page: int = 1,
    ) -> Iterator[dict[str, Any]]:
        """Yield every wallpaper in a collection, page by page."""
        current = int(page or 1)
        while True:
            payload = self.get_collection(
                username,
                collection_id,
                page=current,
                purity=purity,
            )
            yield from payload.get("data") or []

            meta = payload.get("meta") or {}
            last_page = int(meta.get("last_page") or current)
            if current >= last_page:
                return
            current += 1

    # ------------------------------------------------------------------
    # Downloads
    # ------------------------------------------------------------------
    def download(
        self,
        url: str,
        destination: str | Path,
        *,
        chunk_size: int = 64 * 1024,
        overwrite: bool = False,
        retries: int = 3,
        retry_backoff: float = 1.0,
    ) -> Path:
        """Download ``url`` to ``destination`` and return the written path.

        If ``destination`` is an existing directory, the file name from the
        URL is used. Downloads go through the same session (and thus the same
        proxies) as API requests. Transient network/TLS failures are retried
        up to ``retries`` attempts with linear backoff.
        """
        destination = Path(destination)
        if destination.is_dir():
            name = url.rstrip("/").rsplit("/", 1)[-1]
            destination = destination / name

        if destination.exists() and not overwrite:
            return destination

        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + ".part")
        attempts = max(1, retries)

        for attempt in range(1, attempts + 1):
            try:
                with self.session.get(
                    url, timeout=self.timeout, stream=True
                ) as response:
                    self._raise_for_status(response)
                    with partial.open("wb") as file:
                        for chunk in response.iter_content(chunk_size=chunk_size):
                            if chunk:
                                file.write(chunk)
                partial.replace(destination)
                return destination
            except requests.exceptions.RequestException as exc:
                partial.unlink(missing_ok=True)
                if attempt >= attempts:
                    raise WallhavenAPIError(
                        f"Download failed after {attempts} attempt(s): "
                        f"{url} ({exc})"
                    ) from exc
                time.sleep(retry_backoff * attempt)
            finally:
                partial.unlink(missing_ok=True)

        raise AssertionError("unreachable")  # pragma: no cover

    def download_wallpaper(
        self,
        wallpaper: Mapping[str, Any],
        directory: str | Path,
        *,
        overwrite: bool = False,
        retries: int = 3,
        retry_backoff: float = 1.0,
    ) -> Path:
        """Download the full-size file of a wallpaper into ``directory``."""
        url = str(wallpaper["path"])
        filename = url.rstrip("/").rsplit("/", 1)[-1]
        if not filename:
            filename = f"wallhaven-{wallpaper['id']}"
        return self.download(
            url,
            Path(directory) / filename,
            overwrite=overwrite,
            retries=retries,
            retry_backoff=retry_backoff,
        )


# ----------------------------------------------------------------------
# Module-level convenience helpers (kept from the original stub module)
# ----------------------------------------------------------------------
def get_wallpaper_info(
    wallpaper_id: str,
    api_key: str | None = None,
    **client_kwargs: Any,
) -> dict[str, Any]:
    """Fetch one wallpaper without managing a client explicitly."""
    with WallhavenAPI(api_key=api_key, **client_kwargs) as wallhaven:
        return wallhaven.get_wallpaper(wallpaper_id)


def get_tag_info(
    tag_id: int | str,
    api_key: str | None = None,
    **client_kwargs: Any,
) -> dict[str, Any]:
    """Fetch one tag without managing a client explicitly."""
    with WallhavenAPI(api_key=api_key, **client_kwargs) as wallhaven:
        return wallhaven.get_tag(tag_id)
