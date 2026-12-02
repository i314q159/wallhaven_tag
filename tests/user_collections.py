import wallhaven_tag.utils as utils

config = utils.load_config()
KEY = config["wallhaven"]["key"]
COLL_NAME = "wallpaper"

proxy = utils.get_proxy(config)
wallhaven = utils.init(api_key=KEY, proxy=proxy)

collections = wallhaven.get_all_collections()

coll = next(c for c in collections if c.label == COLL_NAME)

coll_id = coll.id

listing = wallhaven.get_private_collection_listing(
    username="i314q159", collection_id=coll_id
)

# Download wallpapers.
# Listing is currently limited to the first 24 wallpapers.
output_dir = utils.project_root() / "output" / COLL_NAME
output_dir.mkdir(parents=True, exist_ok=True)
for wallpaper in listing.data:
    print(wallpaper)
    wallpaper.save(output_dir)
