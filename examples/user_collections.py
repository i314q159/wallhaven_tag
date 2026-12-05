from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from api.api_v1 import AsyncWallhavenAPI, WallhavenAPIError
from wallhaven_tag import utils

USERNAME = "i314q159"
MAX_WORKERS = 8
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".avif"}
INVALID_NAME_CHARS = '<>:"/\\|?*'

DownloadResult = tuple[str, WallhavenAPIError | None, bool]


def resolve_output_root(value: str) -> Path:
    if not value.strip():
        return utils.project_root() / "output"

    path = Path(value.strip()).expanduser()

    return path


def collection_dir_name(label: str, collection_id: int | str) -> str:
    """Turn a collection label into a safe directory name."""
    name = "".join(
        "_" if char in INVALID_NAME_CHARS else char for char in label.strip()
    )
    # Windows rejects trailing dots/spaces in directory names.
    name = name.rstrip(" .")
    return name or f"collection_{collection_id}"


def _collection_title(
    collection: Mapping[str, Any],
    label_width: int,
) -> str:
    label = str(collection.get("label") or "(untitled)")
    count = collection.get("count", "?")
    unit = "wallpaper" if count == 1 else "wallpapers"
    return f"{label:<{label_width}}  {count:>3} {unit}  [{collection.get('id')}]"


def _parse_selection(raw: str, total: int) -> list[int]:
    """Parse a 1-based selection like ``1``, ``1,3``, ``2-4`` or ``all``."""
    value = raw.strip().lower()
    if not value:
        return []
    if value in {"a", "all", "*"}:
        return list(range(total))

    chosen: set[int] = set()
    for part in value.replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                start_text, _, end_text = part.partition("-")
                start, end = int(start_text), int(end_text)
            else:
                start = end = int(part)
        except ValueError:
            raise ValueError(f"invalid value: {part}") from None
        if not 1 <= start <= total or not 1 <= end <= total:
            raise ValueError(f"out of range 1-{total}: {part}")
        low, high = sorted((start, end))
        chosen.update(range(low - 1, high))
    return sorted(chosen)


def _select_collections(
    collections: list[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Prompt for collections by number, range or ``all``."""
    label_width = max(
        len(str(collection.get("label") or "(untitled)")) for collection in collections
    )
    print("Available collections:")
    for index, collection in enumerate(collections, start=1):
        print(f"  {index:>3}. {_collection_title(collection, label_width)}")

    while True:
        try:
            raw = input(
                "Select collections to download "
                "(e.g. 1, 1,3, 2-4 or all; Enter to cancel): "
            )
        except EOFError, KeyboardInterrupt:
            return []
        try:
            indices = _parse_selection(raw, len(collections))
        except ValueError as exc:
            print(f"Invalid selection: {exc}")
            continue
        return [collections[index] for index in indices]


async def choose_collections(
    wallhaven: AsyncWallhavenAPI,
) -> list[Mapping[str, Any]]:
    """List all collections and let the user pick which ones to download.

    Ctrl+C returns an empty selection.
    """
    collections = await wallhaven.get_collections()
    if not collections:
        print("No collections found.")
        return []

    return _select_collections(collections)


async def download_one(
    client: AsyncWallhavenAPI,
    wallpaper: Mapping[str, Any],
    output_dir: Path,
    semaphore: asyncio.Semaphore,
) -> DownloadResult:
    """Download a single wallpaper.

    Returns ``(file_name, error, wrote)``; ``wrote`` is ``False`` when the
    file already existed and the download was skipped. The semaphore caps how
    many downloads are in flight at once.
    """
    file_name = wallpaper["path"].rsplit("/", 1)[-1]
    if (output_dir / file_name).exists():
        return file_name, None, False
    async with semaphore:
        size = wallpaper.get("file_size")
        size_text = f" ({size / 1024 / 1024:.1f} MB)" if isinstance(size, int) else ""
        # Print before the request so a slow download does not look like a hang.
        print(f"downloading: {file_name}{size_text}", flush=True)
        try:
            await client.download_wallpaper(wallpaper, output_dir)
        except WallhavenAPIError as exc:
            return file_name, exc, False
    return file_name, None, True


async def download_wallpapers(
    wallpapers: Iterable[Mapping[str, Any]],
    output_dir: Path,
    *,
    api_key: str,
    proxy: str | None = None,
    max_workers: int = MAX_WORKERS,
) -> tuple[int, int, int]:
    """Download wallpapers concurrently on a single async client.

    Files already present in ``output_dir`` are skipped. All downloads share
    one :class:`AsyncWallhavenAPI` (and thus one connection pool); an
    :class:`asyncio.Semaphore` limits concurrency to ``max_workers``.

    Args:
        wallpapers: Wallpaper objects (as returned by the API).
        output_dir: Directory the files are written to.
        api_key: Wallhaven API key.
        proxy: Optional proxy URL.
        max_workers: Maximum number of in-flight downloads.

    Returns:
        A ``(downloaded, skipped, failed)`` tuple.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    semaphore = asyncio.Semaphore(max_workers)
    downloaded = 0
    skipped = 0
    failed = 0

    async with utils.init_async(api_key=api_key, proxy=proxy) as client:
        tasks = [
            asyncio.create_task(download_one(client, wallpaper, output_dir, semaphore))
            for wallpaper in wallpapers
        ]
        for pending in asyncio.as_completed(tasks):
            file_name, error, wrote = await pending
            if error is not None:
                failed += 1
                print(f"failed: {file_name}: {error}", flush=True)
            elif wrote:
                downloaded += 1
                print(f"downloaded: {file_name}", flush=True)
            else:
                skipped += 1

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
    keep = {wallpaper["path"].rsplit("/", 1)[-1].casefold() for wallpaper in wallpapers}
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


async def main() -> None:
    config = utils.load_config()
    key = config["wallhaven"]["key"]
    proxy = utils.get_proxy(config)

    wallhaven_cc = (config.get("output") or {}).get("wallhaven_cc", "")
    output_root = resolve_output_root(wallhaven_cc)

    selections: list[tuple[Mapping[str, Any], list[dict[str, Any]]]] = []
    async with utils.init_async(api_key=key, proxy=proxy) as wallhaven:
        collections = await choose_collections(wallhaven)
        if not collections:
            print("Nothing selected.")
            return

        for collection in collections:
            label = collection.get("label") or "(untitled)"
            print(f"fetching: {label}")
            wallpapers = [
                wallpaper
                async for wallpaper in wallhaven.iter_collection(
                    USERNAME, collection["id"]
                )
            ]
            selections.append((collection, wallpapers))

    total_downloaded = 0
    total_skipped = 0
    total_failed = 0
    total_deleted = 0

    for collection, wallpapers in selections:
        label = collection.get("label") or "(untitled)"
        output_dir = output_root / collection_dir_name(label, collection["id"])
        output_dir.mkdir(parents=True, exist_ok=True)
        print(f"\n== {label} -> {output_dir} ({len(wallpapers)} wallpapers)")

        downloaded, skipped, failed = await download_wallpapers(
            wallpapers,
            output_dir,
            api_key=key,
            proxy=proxy,
        )
        deleted = remove_stale_images(output_dir, wallpapers)
        total_downloaded += downloaded
        total_skipped += skipped
        total_failed += failed
        total_deleted += deleted
        print(
            f"{label}: {downloaded} downloaded, {skipped} skipped, "
            f"{failed} failed, {deleted} deleted",
            flush=True,
        )

    print(
        f"\ndone: {total_downloaded} downloaded, {total_skipped} skipped, "
        f"{total_failed} failed, {total_deleted} deleted",
        flush=True,
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        # Ctrl+C: cancel in-flight downloads and exit without a traceback.
        print("\ninterrupted, exiting.", flush=True)
        raise SystemExit(130) from None
