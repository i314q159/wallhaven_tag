import wallhaven_tag.utils as utils

config = utils.load_config()
KEY = config["wallhaven"]["key"]
USERNAME = "i314q159"
COLL_NAME = "wallpaper"

wallhaven = utils.init(api_key=KEY, proxy=utils.get_proxy(config))

# Authenticated call: includes private collections too.
collections = wallhaven.get_collections()
coll = next(c for c in collections if c["label"] == COLL_NAME)

output_dir = utils.project_root() / "output" / COLL_NAME
output_dir.mkdir(parents=True, exist_ok=True)

# iter_collection follows meta.last_page, so every page is fetched.
for wallpaper in wallhaven.iter_collection(USERNAME, coll["id"]):
    file_name = wallpaper["path"].rsplit("/", 1)[-1]
    file_path = output_dir / file_name
    if file_path.exists():
        print(f"skip (exists): {file_path.name}")
        continue
    print(wallpaper)
    wallhaven.download_wallpaper(wallpaper, output_dir)
