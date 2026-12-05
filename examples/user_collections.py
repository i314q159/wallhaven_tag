from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import wallhaven_tag.utils as utils
from api.api_v1 import AsyncWallhavenAPI, WallhavenAPIError

USERNAME = "i314q159"
COLL_NAME = "wallpaper"
MAX_WORKERS = 8
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".avif"}

DownloadResult = tuple[str, WallhavenAPIError | None, bool]


def resolve_output_root(value: str) -> Path:
    if not value.strip():
        return utils.project_root() / "output"

    path = Path(value.strip()).expanduser()

    return path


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
                print(file_name, flush=True)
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


async def main() -> None:
    config = utils.load_config()
    key = config["wallhaven"]["key"]
    proxy = utils.get_proxy(config)

    wallhaven_cc = (config.get("output") or {}).get("wallhaven_cc", "")

    output_dir = resolve_output_root(wallhaven_cc) / COLL_NAME
    output_dir.mkdir(parents=True, exist_ok=True)
    print(f"output: {output_dir}")

    async with utils.init_async(api_key=key, proxy=proxy) as wallhaven:
        collections = await wallhaven.get_collections()
        coll = next(c for c in collections if c["label"] == COLL_NAME)
        wallpapers = [
            wallpaper
            async for wallpaper in wallhaven.iter_collection(USERNAME, coll["id"])
        ]

    downloaded, skipped, failed = await download_wallpapers(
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
    asyncio.run(main())
