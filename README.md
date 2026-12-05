# wallhaven_tag

Wallhaven API v1 的 `httpx` 封装，以及按标签导出壁纸链接的 CLI。

## 安装

```sh
uv sync
```

## API 封装

实现位于 `src/api/api_v1.py`，覆盖官方文档 <https://wallhaven.cc/help/api> 的全部只读接口：

| 方法 | 对应接口 |
| --- | --- |
| `get_wallpaper(id)` | `GET /w/{id}` |
| `get_tag(id)` | `GET /tag/{id}` |
| `search(...)` | `GET /search` |
| `iter_search(...)` | `GET /search`（自动翻页） |
| `get_settings()` | `GET /settings`（需要 API key） |
| `get_collections()` | `GET /collections`（需要 API key，含私有收藏） |
| `get_collections(username)` | `GET /collections/{username}`（仅公开收藏） |
| `get_collection(user, id)` | `GET /collections/{user}/{id}` |
| `iter_collection(user, id)` | `GET /collections/{user}/{id}`（自动翻页） |

```python
from api.api_v1 import WallhavenAPI

with WallhavenAPI(api_key="YOUR_KEY") as wallhaven:
    wallpaper = wallhaven.get_wallpaper("94x38z")
    print(wallpaper["path"])

    for item in wallhaven.iter_search(q="anime", sorting="favorites"):
        print(item["id"])
```

异步版本接口完全对应，请求方法是协程，`iter_*` 是异步生成器：

```python
import asyncio

from api.api_v1 import AsyncWallhavenAPI


async def main() -> None:
    async with AsyncWallhavenAPI(api_key="YOUR_KEY") as wallhaven:
        wallpaper = await wallhaven.get_wallpaper("94x38z")
        print(wallpaper["path"])

        async for item in wallhaven.iter_search(q="anime", sorting="favorites"):
            print(item["id"])


asyncio.run(main())
```

`examples/user_collections.py` 会列出账号下的全部收藏，由用户输入编号选择要下载的收藏（支持 `1`、`1,3`、`2-4`、`all`），每个收藏下载到独立子目录；使用单个 `AsyncWallhavenAPI` + `asyncio.Semaphore` 并发下载，替代了原来的线程池方案。

说明：

- API key 通过 `X-API-Key` 请求头发送；不传时读取 `WALLHAVEN_API_KEY` 环境变量。
- 参数使用 Python 风格命名：`top_range` 会转换成官方参数 `topRange`，`None` 参数自动忽略，列表会自动用逗号拼接。
- `iter_search` / `iter_collection` 会读取 `meta.last_page` 自动翻页；随机搜索会自动复用 `meta.seed`，避免翻页重复。
- 错误统一抛出 `WallhavenAPIError` 子类：401 → `AuthenticationError`，404 → `NotFoundError`，429 → `RateLimitError`（含 `retry_after`）。
- 连接失败、超时、SSL EOF 等瞬时网络错误会自动重试（默认 3 次，线性退避），可通过构造参数 `retries` / `retry_backoff` 调整；重试用尽后抛出 `WallhavenAPIError`。
- 可通过 `proxies` 参数复用项目 `config.toml` 中的代理配置。

## CLI

```sh
python3 main.py <tag_id>
aria2c -c -i output/<tag>_<tag_id>.txt
```

CLI 内部使用 `AsyncWallhavenAPI`。实现拆成两层：

- `async_cli(argv)`：真正的异步实现，可在已有事件循环中 `await`。
- `cli(argv)`：同步入口（控制台脚本和 `main.py` 使用），内部调用 `asyncio.run(async_cli(argv))`。

```python
import asyncio

from wallhaven_tag.cli import async_cli

asyncio.run(async_cli(["wallhaven-tag", "42"]))
```

## 测试

```sh
python -m unittest discover -s tests -v
```
