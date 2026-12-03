from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import wallhaven_tag.utils as utils
from api.api_v1 import WallhavenAPI, WallhavenAPIError

USERNAME = "i314q159"
COLL_NAME = "wallpaper"
MAX_WORKERS = 8
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".avif"}

# A requests.Session is not safe to share between threads, so each worker
# thread gets its own client. Clients are tracked here so they can be closed
# once the pool finishes.
_thread_local = threading.local()
_clients_lock = threading.Lock()
_clients: list[WallhavenAPI] = []


def resolve_output_root(value: str) -> Path:
    if not value.strip():
        return utils.project_root() / "output"

    path = Path(value.strip()).expanduser()

    return path


def _client(api_key: str, proxy: str | None) -> WallhavenAPI:
    """Return this thread's API client, creating it on first use."""
    client = getattr(_thread_local, "client", None)
    if client is None:
        client = utils.init(api_key=api_key, proxy=proxy)
        _thread_local.client = client
        with _clients_lock:
            _clients.append(client)
    return client


def _close_clients() -> None:
    with _clients_lock:
        clients = list(_clients)
        _clients.clear()
    for client in clients:
        client.close()


def download_one(
    wallpaper: Mapping[str, Any],
    output_dir: Path,
    api_key: str,
    proxy: str | None,
) -> tuple[str, WallhavenAPIError | None, bool]:
    """Download a single wallpaper.

    Returns ``(file_name, error, wrote)``; ``wrote`` is ``False`` when the
    file already existed and the download was skipped.
    """
    file_name = wallpaper["path"].rsplit("/", 1)[-1]
    if (output_dir / file_name).exists():
        return file_name, None, False
    try:
        _client(api_key, proxy).download_wallpaper(wallpaper, output_dir)
    except WallhavenAPIError as exc:
        return file_name, exc, False
    return file_name, None, True


def download_wallpapers(
    wallpapers: Iterable[Mapping[str, Any]],
    output_dir: Path,
    *,
    api_key: str,
    proxy: str | None = None,
    max_workers: int = MAX_WORKERS,
) -> tuple[int, int, int]:
    """Download wallpapers concurrently with a thread pool.

    Files already present in ``output_dir`` are skipped. Each worker thread
    uses its own :class:`WallhavenAPI` client, sharing the same API key and
    proxy.

    Args:
        wallpapers: Wallpaper objects (as returned by the API).
        output_dir: Directory the files are written to.
        api_key: Wallhaven API key.
        proxy: Optional proxy URL.
        max_workers: Number of download threads.

    Returns:
        A ``(downloaded, skipped, failed)`` tuple.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    downloaded = 0
    skipped = 0
    failed = 0

    pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="wallhaven")
    try:
        futures: list[Future[tuple[str, WallhavenAPIError | None, bool]]] = [
            pool.submit(download_one, wallpaper, output_dir, api_key, proxy)
            for wallpaper in wallpapers
        ]
        for future in as_completed(futures):
            file_name, error, wrote = future.result()
            if error is not None:
                failed += 1
                print(f"failed: {file_name}: {error}", flush=True)
            elif wrote:
                downloaded += 1
                print(file_name, flush=True)
            else:
                skipped += 1
    finally:
        # On Ctrl-C this cancels queued downloads and waits for the ones
        # already in flight before the sessions are closed.
        pool.shutdown(wait=True, cancel_futures=True)
        _close_clients()

    return downloaded, skipped, failed


def remove_stale_images(
    output_dir: Path,
    wallpapers: Iterable[Mapping[str, Any]],
) -> int:
    """Delete downloaded images that are no longer in the collection.

    Wallpapers removed from the collection leave their files behind; this
    prunes them so ``output_dir`` mirrors the collection. Only files whose
    suffix is in :data:`IMAGE_SUFFIXES` are considered, so unrelated files
    are left untouched.

    Returns:
        The number of deleted files.
    """
    # Windows file names are case-insensitive, so compare casefolded.
    keep = {
        wallpaper["path"].rsplit("/", 1)[-1].casefold()
        for wallpaper in wallpapers
    }
    deleted = 0
    for entry in output_dir.iterdir():
        if not entry.is_file():
            continue
        if entry.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        if entry.name.casefold() in keep:
            continue
        entry.unlink()
        deleted += 1
        print(f"deleted: {entry.name}", flush=True)
    return deleted


def main() -> None:
    config = utils.load_config()
    key = config["wallhaven"]["key"]
    proxy = utils.get_proxy(config)

    wallhaven_cc = (config.get("output") or {}).get("wallhaven_cc", "")

    output_dir = resolve_output_root(wallhaven_cc) / COLL_NAME
    output_dir.mkdir(parents=True, exist_ok=True)
    print(f"output: {output_dir}")

    with utils.init(api_key=key, proxy=proxy) as wallhaven:
        collections = wallhaven.get_collections()
        coll = next(c for c in collections if c["label"] == COLL_NAME)
        wallpapers = list(wallhaven.iter_collection(USERNAME, coll["id"]))

    downloaded, skipped, failed = download_wallpapers(
        wallpapers,
        output_dir,
        api_key=key,
        proxy=proxy,
    )
    deleted = remove_stale_images(output_dir, wallpapers)
    print(
        f"done: {downloaded} downloaded, {skipped} skipped, {failed} failed, "
        f"{deleted} deleted",
        flush=True,
    )


if __name__ == "__main__":
    main()
