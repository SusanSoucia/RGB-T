#!/usr/bin/env python3
"""静态站点服务器（给前端加 no-store）。

为什么不用 `python -m http.server`：它不发 Cache-Control，浏览器会对
HTML/JS/CSS 做启发式缓存——改完前端后用户"刷新了还是旧界面"，
表现为"新功能没生效"，排查成本很高（本项目已经踩过两次）。

这里统一加 `Cache-Control: no-store`，保证每次刷新都拿最新文件；
静态资源本来就不大，局域网内传输成本可以忽略。
"""

from __future__ import annotations

import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

# Windows 上 mimetypes 从注册表读映射，常常不认识 .webp，
# 会以 application/octet-stream 返回，个别浏览器会拒绝渲染
import mimetypes
mimetypes.add_type("image/webp", ".webp")


class NoCacheHandler(SimpleHTTPRequestHandler):
    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Pragma", "no-cache")
        super().end_headers()

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 5173
    directory = sys.argv[2] if len(sys.argv) > 2 else "."
    handler = partial(NoCacheHandler, directory=directory)
    server = ThreadingHTTPServer(("0.0.0.0", port), handler)
    print(f"[web] serving {directory} on :{port} (no-store)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
