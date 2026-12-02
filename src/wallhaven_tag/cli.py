import sys

from wallhaven_tag import utils

__all__ = ["cli"]


def cli(argv: list[str] | None = None) -> str:
    args = sys.argv if argv is None else argv
    if len(args) < 2:
        tag_id = input("tag id: ").strip()
        if not tag_id:
            raise SystemExit("usage: wallhaven-tag <tag_id>")
    else:
        tag_id = args[1]
    tag_urls = []

    config = utils.load_config()
    key = config["wallhaven"]["key"]

    proxy = utils.get_proxy(config)
    wallhaven = utils.init(api_key=key, proxy=proxy)

    tag_name, tag_last_page, first_page_data = utils.get_current_page(
        wh=wallhaven, t_id=tag_id, page=1
    )
    utils.get_urls(current_page_data=first_page_data, urls=tag_urls)

    if tag_last_page != 1:
        for current_page in range(2, tag_last_page + 1):  # type: ignore
            other_page_data = utils.get_current_page(
                wh=wallhaven, t_id=tag_id, page=current_page
            )
            utils.get_urls(current_page_data=other_page_data, urls=tag_urls)

    file_name = f"{tag_name}_{tag_id}.txt"
    output_dir = utils.project_root() / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    file_path = output_dir / file_name

    with open(file_path, "w", encoding="utf-8") as f:
        f.writelines(f"{tag_url}\n" for tag_url in tag_urls)

    print(file_path)
    return str(file_path)
