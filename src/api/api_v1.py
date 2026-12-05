"""Wallhaven API v1 client built on :mod:`httpx`.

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
instead of leaking ``httpx`` exceptions to the caller.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator, Iterator, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

API_BASE_URL = "https://wallhaven.cc/api/v1"
DEFAULT_TIMEOUT = 30.0
DEFAULT_RETRIES = 3
DEFAULT_RETRY_BACKOFF = 1.0
DEFAULT_USER_AGENT = "wallhaven-tag/0.1.0"

__all__ = [
    "API_BASE_URL",
    "DEFAULT_TIMEOUT",
    "AsyncWallhavenAPI",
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
        response: The originating :class:`httpx.Response`, when available.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response: httpx.Response | None = None,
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
        response: httpx.Response | None = None,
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


def _search_params(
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
    """Build the query mapping for ``/search`` (shared by sync and async)."""
    params: dict[str, Any] = {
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
    return params


def _error_message(response: httpx.Response) -> str:
    """Extract a useful message from an error response."""
    try:
        payload = response.json()
    except (ValueError, httpx.ResponseNotRead):
        payload = None
    if isinstance(payload, Mapping):
        for key in ("error", "message"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()

    try:
        text = (response.text or "").strip()
    except httpx.ResponseNotRead:
        text = ""
    if text:
        return text[:200]
    return f"HTTP {response.status_code}"


def _status_error(response: httpx.Response) -> WallhavenAPIError | None:
    """Map an error response to the matching exception (body must be read)."""
    status = response.status_code
    if status < 400:
        return None

    message = _error_message(response)
    kwargs = {"status_code": status, "response": response}
    if status == 401:
        return AuthenticationError(message, **kwargs)
    if status == 404:
        return NotFoundError(message, **kwargs)
    if status == 429:
        return RateLimitError(
            message,
            retry_after=_parse_retry_after(response.headers.get("Retry-After")),
            **kwargs,
        )
    return WallhavenAPIError(message, **kwargs)


def _build_client(
    timeout: float,
    proxies: str | Mapping[str, str] | None,
) -> httpx.Client:
    """Create the underlying :class:`httpx.Client`.

    ``httpx`` dropped the ``proxies`` mapping in favour of a single ``proxy``
    or per-scheme ``mounts``; translate both forms here.
    """
    kwargs: dict[str, Any] = {
        "timeout": timeout,
        # ``requests`` followed redirects by default; keep that behaviour.
        "follow_redirects": True,
    }
    if isinstance(proxies, str):
        kwargs["proxy"] = proxies
    elif proxies:
        mounts: dict[str, httpx.BaseTransport] = {}
        for scheme, proxy_url in proxies.items():
            if not proxy_url:
                continue
            key = scheme if "://" in scheme else f"{scheme}://"
            mounts[key] = httpx.HTTPTransport(proxy=proxy_url)
        if mounts:
            kwargs["mounts"] = mounts
    return httpx.Client(**kwargs)


def _build_async_client(
    timeout: float,
    proxies: str | Mapping[str, str] | None,
) -> httpx.AsyncClient:
    """Create the underlying :class:`httpx.AsyncClient` (see `_build_client`)."""
    kwargs: dict[str, Any] = {
        "timeout": timeout,
        "follow_redirects": True,
    }
    if isinstance(proxies, str):
        kwargs["proxy"] = proxies
    elif proxies:
        mounts: dict[str, httpx.AsyncBaseTransport] = {}
        for scheme, proxy_url in proxies.items():
            if not proxy_url:
                continue
            key = scheme if "://" in scheme else f"{scheme}://"
            mounts[key] = httpx.AsyncHTTPTransport(proxy=proxy_url)
        if mounts:
            kwargs["mounts"] = mounts
    return httpx.AsyncClient(**kwargs)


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
        proxies: Proxy URL or a ``{scheme: proxy_url}`` mapping.
        retries: Attempts for transient connection/TLS failures on API
            requests.
        retry_backoff: Seconds of linear backoff between retries.
        client: Optional pre-configured :class:`httpx.Client` (useful for
            tests or shared connection pools). When given, ``proxies`` is
            ignored; ``timeout`` is still applied per request.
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
        client: httpx.Client | None = None,
        base_url: str = API_BASE_URL,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self.api_key = api_key or os.environ.get("WALLHAVEN_API_KEY")
        self.timeout = timeout
        self.retries = max(1, retries)
        self.retry_backoff = retry_backoff
        self.base_url = base_url.rstrip("/")
        self.client = client if client is not None else _build_client(timeout, proxies)

        # ``httpx`` seeds its own defaults (``*/*``, ``python-httpx/x.y``), so
        # assign rather than ``setdefault`` to actually send these values.
        self.client.headers["Accept"] = "application/json"
        if user_agent:
            self.client.headers["User-Agent"] = user_agent
        if self.api_key:
            self.client.headers["X-API-Key"] = self.api_key

    @property
    def headers(self) -> httpx.Headers:
        """Headers sent with every request (includes ``X-API-Key``)."""
        return self.client.headers

    def __enter__(self) -> WallhavenAPI:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self.client.close()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _require_api_key(self, action: str) -> None:
        if not self.api_key:
            raise AuthenticationError(f"An API key is required to {action}.")

    def _raise_for_status(self, response: httpx.Response) -> None:
        if response.status_code < 400:
            return

        # Streamed responses must be read before their body can be inspected.
        if not response.is_stream_consumed:
            try:
                response.read()
            except httpx.HTTPError:
                pass

        error = _status_error(response)
        if error is not None:
            raise error

    def _get(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/{path.lstrip('/')}"
        attempts = self.retries
        for attempt in range(1, attempts + 1):
            try:
                response = self.client.get(
                    url,
                    params=_clean_params(params) or None,
                    timeout=self.timeout,
                )
                break
            except (httpx.UnsupportedProtocol, httpx.InvalidURL) as exc:
                # Non-transient failures (bad URL, missing schema, ...) are not
                # worth retrying.
                raise WallhavenAPIError(f"Request to {url} failed: {exc}") from exc
            except httpx.TransportError as exc:
                # Proxies and TLS tunnels drop connections occasionally; treat
                # timeouts/SSL EOFs as transient instead of aborting the run.
                if attempt >= attempts:
                    raise WallhavenAPIError(
                        f"Request to {url} failed after {attempts} "
                        f"attempt(s): {exc}"
                    ) from exc
                time.sleep(self.retry_backoff * attempt)
            except httpx.RequestError as exc:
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
        return self._get(
            "search",
            _search_params(
                q=q,
                categories=categories,
                purity=purity,
                sorting=sorting,
                order=order,
                top_range=top_range,
                atleast=atleast,
                resolutions=resolutions,
                ratios=ratios,
                colors=colors,
                page=page,
                seed=seed,
                **extra,
            ),
        )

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
        URL is used. Downloads go through the same client (and thus the same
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
                with self.client.stream("GET", url, timeout=self.timeout) as response:
                    self._raise_for_status(response)
                    with partial.open("wb") as file:
                        for chunk in response.iter_bytes(chunk_size=chunk_size):
                            if chunk:
                                file.write(chunk)
                partial.replace(destination)
                return destination
            except (httpx.UnsupportedProtocol, httpx.InvalidURL) as exc:
                raise WallhavenAPIError(
                    f"Download failed: {url} ({exc})"
                ) from exc
            except httpx.TransportError as exc:
                if attempt >= attempts:
                    raise WallhavenAPIError(
                        f"Download failed after {attempts} attempt(s): "
                        f"{url} ({exc})"
                    ) from exc
                time.sleep(retry_backoff * attempt)
            except httpx.RequestError as exc:
                raise WallhavenAPIError(
                    f"Download failed: {url} ({exc})"
                ) from exc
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


class AsyncWallhavenAPI:
    """Async counterpart of :class:`WallhavenAPI` built on ``httpx.AsyncClient``.

    The interface mirrors :class:`WallhavenAPI`, except that request methods
    are coroutines and ``iter_search`` / ``iter_collection`` are async
    generators::

        async with AsyncWallhavenAPI(api_key="...") as wallhaven:
            async for item in wallhaven.iter_search(q="anime"):
                print(item["id"])

    Args are the same as :class:`WallhavenAPI`; ``client`` is an
    :class:`httpx.AsyncClient`.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        proxies: str | Mapping[str, str] | None = None,
        retries: int = DEFAULT_RETRIES,
        retry_backoff: float = DEFAULT_RETRY_BACKOFF,
        client: httpx.AsyncClient | None = None,
        base_url: str = API_BASE_URL,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self.api_key = api_key or os.environ.get("WALLHAVEN_API_KEY")
        self.timeout = timeout
        self.retries = max(1, retries)
        self.retry_backoff = retry_backoff
        self.base_url = base_url.rstrip("/")
        self.client = (
            client if client is not None else _build_async_client(timeout, proxies)
        )

        # ``httpx`` seeds its own defaults (``*/*``, ``python-httpx/x.y``), so
        # assign rather than ``setdefault`` to actually send these values.
        self.client.headers["Accept"] = "application/json"
        if user_agent:
            self.client.headers["User-Agent"] = user_agent
        if self.api_key:
            self.client.headers["X-API-Key"] = self.api_key

    @property
    def headers(self) -> httpx.Headers:
        """Headers sent with every request (includes ``X-API-Key``)."""
        return self.client.headers

    async def __aenter__(self) -> AsyncWallhavenAPI:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying async HTTP client."""
        await self.client.aclose()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _require_api_key(self, action: str) -> None:
        if not self.api_key:
            raise AuthenticationError(f"An API key is required to {action}.")

    async def _raise_for_status(self, response: httpx.Response) -> None:
        if response.status_code < 400:
            return

        # Streamed responses must be read before their body can be inspected.
        if not response.is_stream_consumed:
            try:
                await response.aread()
            except httpx.HTTPError:
                pass

        error = _status_error(response)
        if error is not None:
            raise error

    async def _get(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/{path.lstrip('/')}"
        attempts = self.retries
        for attempt in range(1, attempts + 1):
            try:
                response = await self.client.get(
                    url,
                    params=_clean_params(params) or None,
                    timeout=self.timeout,
                )
                break
            except (httpx.UnsupportedProtocol, httpx.InvalidURL) as exc:
                raise WallhavenAPIError(f"Request to {url} failed: {exc}") from exc
            except httpx.TransportError as exc:
                if attempt >= attempts:
                    raise WallhavenAPIError(
                        f"Request to {url} failed after {attempts} "
                        f"attempt(s): {exc}"
                    ) from exc
                await asyncio.sleep(self.retry_backoff * attempt)
            except httpx.RequestError as exc:
                raise WallhavenAPIError(f"Request to {url} failed: {exc}") from exc

        await self._raise_for_status(response)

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
    # Wallpapers / tags
    # ------------------------------------------------------------------
    async def get_wallpaper(self, wallpaper_id: str) -> dict[str, Any]:
        """Async version of :meth:`WallhavenAPI.get_wallpaper`."""
        payload = await self._get(f"w/{quote(str(wallpaper_id), safe='')}")
        return payload["data"]

    async def get_tag(self, tag_id: int | str) -> dict[str, Any]:
        """Async version of :meth:`WallhavenAPI.get_tag`."""
        payload = await self._get(f"tag/{quote(str(tag_id), safe='')}")
        return payload["data"]

    # ------------------------------------------------------------------
    # Search / listings
    # ------------------------------------------------------------------
    async def search(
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
        """Async version of :meth:`WallhavenAPI.search`."""
        return await self._get(
            "search",
            _search_params(
                q=q,
                categories=categories,
                purity=purity,
                sorting=sorting,
                order=order,
                top_range=top_range,
                atleast=atleast,
                resolutions=resolutions,
                ratios=ratios,
                colors=colors,
                page=page,
                seed=seed,
                **extra,
            ),
        )

    async def iter_search(self, **params: Any) -> AsyncIterator[dict[str, Any]]:
        """Async version of :meth:`WallhavenAPI.iter_search`."""
        page = int(params.pop("page", 1) or 1)
        while True:
            payload = await self.search(page=page, **params)
            for item in payload.get("data") or []:
                yield item

            meta = payload.get("meta") or {}
            last_page = int(meta.get("last_page") or page)
            if page >= last_page:
                return
            page += 1
            if meta.get("seed") and not params.get("seed"):
                params["seed"] = meta["seed"]

    # ------------------------------------------------------------------
    # Settings / collections
    # ------------------------------------------------------------------
    async def get_settings(self) -> dict[str, Any]:
        """Async version of :meth:`WallhavenAPI.get_settings`."""
        self._require_api_key("read the authenticated user's settings")
        payload = await self._get("settings")
        return payload["data"]

    async def get_collections(
        self, username: str | None = None
    ) -> list[dict[str, Any]]:
        """Async version of :meth:`WallhavenAPI.get_collections`."""
        if username is None:
            self._require_api_key("list your own collections")
            payload = await self._get("collections")
        else:
            payload = await self._get(
                f"collections/{quote(str(username), safe='')}"
            )
        return payload.get("data") or []

    async def get_collection(
        self,
        username: str,
        collection_id: int | str,
        *,
        page: int | None = None,
        purity: str | None = None,
    ) -> dict[str, Any]:
        """Async version of :meth:`WallhavenAPI.get_collection`."""
        path = (
            f"collections/{quote(str(username), safe='')}/"
            f"{quote(str(collection_id), safe='')}"
        )
        return await self._get(path, {"page": page, "purity": purity})

    async def iter_collection(
        self,
        username: str,
        collection_id: int | str,
        *,
        purity: str | None = None,
        page: int = 1,
    ) -> AsyncIterator[dict[str, Any]]:
        """Async version of :meth:`WallhavenAPI.iter_collection`."""
        current = int(page or 1)
        while True:
            payload = await self.get_collection(
                username,
                collection_id,
                page=current,
                purity=purity,
            )
            for item in payload.get("data") or []:
                yield item

            meta = payload.get("meta") or {}
            last_page = int(meta.get("last_page") or current)
            if current >= last_page:
                return
            current += 1

    # ------------------------------------------------------------------
    # Downloads
    # ------------------------------------------------------------------
    async def download(
        self,
        url: str,
        destination: str | Path,
        *,
        chunk_size: int = 64 * 1024,
        overwrite: bool = False,
        retries: int = 3,
        retry_backoff: float = 1.0,
    ) -> Path:
        """Async version of :meth:`WallhavenAPI.download`."""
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
                async with self.client.stream(
                    "GET", url, timeout=self.timeout
                ) as response:
                    await self._raise_for_status(response)
                    with partial.open("wb") as file:
                        async for chunk in response.aiter_bytes(
                            chunk_size=chunk_size
                        ):
                            if chunk:
                                file.write(chunk)
                partial.replace(destination)
                return destination
            except (httpx.UnsupportedProtocol, httpx.InvalidURL) as exc:
                raise WallhavenAPIError(
                    f"Download failed: {url} ({exc})"
                ) from exc
            except httpx.TransportError as exc:
                if attempt >= attempts:
                    raise WallhavenAPIError(
                        f"Download failed after {attempts} attempt(s): "
                        f"{url} ({exc})"
                    ) from exc
                await asyncio.sleep(retry_backoff * attempt)
            except httpx.RequestError as exc:
                raise WallhavenAPIError(
                    f"Download failed: {url} ({exc})"
                ) from exc
            finally:
                partial.unlink(missing_ok=True)

        raise AssertionError("unreachable")  # pragma: no cover

    async def download_wallpaper(
        self,
        wallpaper: Mapping[str, Any],
        directory: str | Path,
        *,
        overwrite: bool = False,
        retries: int = 3,
        retry_backoff: float = 1.0,
    ) -> Path:
        """Async version of :meth:`WallhavenAPI.download_wallpaper`."""
        url = str(wallpaper["path"])
        filename = url.rstrip("/").rsplit("/", 1)[-1]
        if not filename:
            filename = f"wallhaven-{wallpaper['id']}"
        return await self.download(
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
