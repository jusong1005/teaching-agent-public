"""安装版的本机服务入口：PyInstaller 把它打成 `lectio-backend.exe`（配方见 `desktop/backend.spec`）。

一个 exe 两种用法。打成两个 exe 会把 Flask、Pillow、ffmpeg 这些依赖各带一份，安装包大一倍：

    lectio-backend.exe serve --port 8765    本机 API，桌面壳起的就是这个
    lectio-backend.exe cli --ppt ...        生成任务，由本机服务的任务中心起（见 `jobs.cli_command`）

不带子命令等于 `serve`。源码运行照旧用 `python -m backend.server` 与 `python -m backend.cli`，不经过这里；
这个文件在源码里也能直接跑（`python backend/sidecar.py cli --help`），用来在打包前检查入口。
"""

from __future__ import annotations

import sys
from pathlib import Path

# 源码里直接跑时把 src/ 与 backend/ 加进 sys.path（server.py 也是这么做的）；打包后这两个目录不存在，跳过
_HERE = Path(__file__).resolve().parent
for _path in (_HERE / "src", _HERE):
    if _path.is_dir() and str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

COMMANDS = ("serve", "cli")


def main(argv: list[str] | None = None) -> int:
    import lectio

    lectio.ensure_ssl_certs()
    args = list(sys.argv[1:] if argv is None else argv)
    command = args.pop(0) if args and args[0] in COMMANDS else "serve"
    if command == "cli":
        import cli

        return cli.main(args)
    import server

    return server.main(args)


if __name__ == "__main__":
    raise SystemExit(main())
