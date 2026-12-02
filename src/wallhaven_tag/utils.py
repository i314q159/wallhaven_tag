import tomllib
from pathlib import Path

# https://github.com/lucasshiva/wallhaven
from wallhaven.api import Wallhaven
from wallhaven.session import handler

__all__ = [
    "find_config",
    "get_current_page",
    "get_full_url",
    "get_proxy",
    "get_urls",
    "init",
    "load_config",
    "project_root",
]


def get_current_page(wh, t_id, page):
    wh.params["q"] = f"id:{t_id}"
    wh.params["page"] = f"{page}"
    tag_info = wh.search()

    current_page_data = tag_info.data
    meta = tag_info.meta
    print(f"page: {meta.current_page}")

    match page:
        case 1:
            last_page = meta.last_page
            name = meta.query.get("tag")
            return name, last_page, current_page_data
        case _:
            return current_page_data


def get_full_url(wallpaper):
    wallpaper_id = wallpaper.id

    file_type = wallpaper.file_type.split("/")[1]
    wallpaper_file_type = "jpg" if file_type == "jpeg" else file_type

    full_url = f"https://w.wallhaven.cc/full/{wallpaper_id[:2]}/wallhaven-{wallpaper_id}.{wallpaper_file_type}"
    return full_url


def get_proxy(config):
    proxy = config["proxy"]
    return f"http://{proxy['ip']}:{proxy['port']}"


def get_urls(current_page_data, urls):
    for wallpaper in current_page_data:
        full_url = get_full_url(wallpaper=wallpaper)
        urls.append(full_url)


def init(api_key, proxy):
    handler.session.proxies.update({"http": proxy, "https": proxy})
    wallhaven_obj = Wallhaven(api_key)
    return wallhaven_obj


def find_config() -> Path:
    search_roots = (Path(__file__).resolve().parent, Path.cwd().resolve())
    for root in search_roots:
        for parent in (root, *root.parents):
            candidate = parent / "config.toml"
            if candidate.is_file():
                return candidate
    raise FileNotFoundError("config.toml not found in project root")


def project_root() -> Path:
    return find_config().parent


def load_config(path: str | Path | None = None):
    config_path = Path(path) if path is not None else find_config()
    with open(config_path, "rb") as f:
        return tomllib.load(f)
