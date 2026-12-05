import asyncio
import sys

from wallhaven_tag import utils

__all__ = ["async_cli", "cli"]


async def async_cli(argv: list[str] | None = None) -> str:
    """Async implementation of the ``wallhaven-tag`` CLI.

    Exposed separately so callers that already run an event loop can
    ``await async_cli(...)`` instead of nesting ``asyncio.run``.
    """
    args = sys.argv if argv is None else argv
    if len(args) < 2:
        tag_id = input("tag id: ").strip()
        if not tag_id:
            raise SystemExit("usage: wallhaven-tag <tag_id>")
    else:
        tag_id = args[1]

    config = utils.load_config()
    key = config["wallhaven"]["key"]

    # All API access goes through the src/api client. `iter_search`
    # handles pagination (meta.last_page) for utils.
    async with utils.init_async(
        api_key=key, proxy=utils.get_proxy(config)
    ) as wallhaven:
        first_page = await wallhaven.search(q=f"id:{tag_id}", page=1)
        meta = first_page["meta"]
        tag_name = utils.get_tag_name(meta.get("query"), tag_id)
        tag_urls = [wallpaper["path"] for wallpaper in first_page["data"]]

        if meta["last_page"] > 1:
            async for wallpaper in wallhaven.iter_search(
                q=f"id:{tag_id}", page=2
            ):
                tag_urls.append(wallpaper["path"])

    file_name = f"{tag_name}_{tag_id}.txt"
    output_dir = utils.project_root() / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    file_path = output_dir / file_name

    with open(file_path, "w", encoding="utf-8") as f:
        f.writelines(f"{tag_url}\n" for tag_url in tag_urls)

    print(file_path)
    return str(file_path)


def cli(argv: list[str] | None = None) -> str:
    """Synchronous entry point for the console script and ``main.py``.

    Console entry points cannot await a coroutine, so this wrapper runs
    :func:`async_cli` on a fresh event loop.
    """
    return asyncio.run(async_cli(argv))
