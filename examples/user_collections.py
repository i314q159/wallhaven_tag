from pathlib import Path

import wallhaven_tag.utils as utils
from api.api_v1 import WallhavenAPIError

USERNAME = "i314q159"
COLL_NAME = "wallpaper"


def resolve_output_root(value: str) -> Path:
    if not value.strip():
        return utils.project_root() / "output"

    path = Path(value.strip()).expanduser()

    return path


def main() -> None:
    config = utils.load_config()
    key = config["wallhaven"]["key"]

    wallhaven_cc = (config.get("output") or {}).get("wallhaven_cc", "")

    output_dir = resolve_output_root(wallhaven_cc) / COLL_NAME
    output_dir.mkdir(parents=True, exist_ok=True)
    print(f"output: {output_dir}")

    with utils.init(api_key=key, proxy=utils.get_proxy(config)) as wallhaven:
        collections = wallhaven.get_collections()
        coll = next(c for c in collections if c["label"] == COLL_NAME)

        for wallpaper in wallhaven.iter_collection(USERNAME, coll["id"]):
            file_name = wallpaper["path"].rsplit("/", 1)[-1]
            file_path = output_dir / file_name
            if file_path.exists():
                continue
            try:
                wallhaven.download_wallpaper(wallpaper, output_dir)
            except WallhavenAPIError as exc:
                print(f"failed: {file_name}: {exc}", flush=True)
                continue
            print(file_name, flush=True)


if __name__ == "__main__":
    main()
