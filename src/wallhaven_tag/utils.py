import tomllib
from pathlib import Path

from api.api_v1 import AsyncWallhavenAPI, WallhavenAPI

__all__ = [
    "get_proxy",
    "get_tag_name",
    "init",
    "init_async",
    "load_config",
    "project_root",
]


def get_tag_name(query, tag_id):
    name = query.get("tag") if isinstance(query, dict) else None
    if not isinstance(name, str) or not name.strip():
        return f"tag_{tag_id}"
    return "".join("_" if char in '<>:"/\\|?*' else char for char in name.strip())


def get_proxy(config):
    proxy = config.get("proxy")
    if not proxy:
        return None
    return f"http://{proxy['ip']}:{proxy['port']}"


def init(api_key, proxy=None):
    """Create the synchronous API client from :mod:`api.api_v1`."""
    proxies = {"http": proxy, "https": proxy} if proxy else None
    return WallhavenAPI(api_key=api_key, proxies=proxies)


def init_async(api_key, proxy=None):
    """Create the asynchronous API client from :mod:`api.api_v1`."""
    proxies = {"http": proxy, "https": proxy} if proxy else None
    return AsyncWallhavenAPI(api_key=api_key, proxies=proxies)


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def load_config(path: str | Path | None = None):
    config_path = Path(path) if path is not None else project_root() / "config.toml"
    with open(config_path, "rb") as f:
        return tomllib.load(f)
