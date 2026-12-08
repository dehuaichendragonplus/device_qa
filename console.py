#!/usr/bin/env python3
"""device-qa 可视化控制台：在浏览器里看设备、开会话、实时看画面并点按、查 UI 树 / GM / 日志 / 探针 / BI / 说明书 / 配置表。

    python3 console.py                 # 默认 http://127.0.0.1:8765 ，自动打开浏览器
    python3 console.py --port 9000 --no-browser

Windows 与 macOS 通用：只用 Python 3 标准库（Pillow 可选，有它截图会缩成 JPEG 传得更快）。
【我方决策】不另写一套逻辑：直接复用 mcp_server.py 的全部工具（同一套租约 / 端口 / 门禁 / 还原栈），
网页只是另一个"客户端"。所以控制台里开的会话和 AI 的 MCP 会话互相可见、互不抢设备（device_busy）。
只监听 127.0.0.1；POST 校验 Origin / Host，防止别的网页跨站调用本机的 adb。
"""
import argparse
import base64
import json
import mimetypes
import os
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_real_stdout = sys.stdout
import mcp_server as M  # noqa: E402  （导入时会把 sys.stdout 指到 stderr，控制台不走 stdio 协议，改回来）
import session as S  # noqa: E402

sys.stdout = _real_stdout
WEB = os.path.join(HERE, "web")
VERSION = M.VERSION


def tools_meta():
    out = []
    for n, t in M.TOOLS.items():
        out.append({"name": n, "title": t["title"], "description": t["desc"], "schema": t["schema"],
                    "read_only": t["annotations"]["readOnlyHint"]})
    return out


def call(name, args):
    """调 MCP 工具，转成网页好用的形状：{ok, result} / {ok:false, code, error, hint, next_tools}；截图转 data URL。"""
    r = M.call_tool(name, args or {})
    content = r.get("content") or []
    if r.get("isError"):
        try:
            return json.loads(content[0]["text"])
        except (IndexError, KeyError, ValueError):
            return {"ok": False, "code": "internal", "error": str(r)}
    img = next((c for c in content if c.get("type") == "image"), None)
    texts = [c["text"] for c in content if c.get("type") == "text"]
    body = None
    if texts:
        try:
            body = json.loads(texts[-1])
        except ValueError:
            body = texts[-1]
    if img:
        return {"ok": True, "image": f"data:{img['mimeType']};base64,{img['data']}", "result": body}
    return {"ok": True, "result": body}


def _safe_file(path):
    """只允许读会话产物目录下的文件（截图、flow.jsonl）。"""
    try:
        p = os.path.realpath(path)
        root = os.path.realpath(S.OUT_ROOT)
        if os.path.commonpath([p, root]) != root or not os.path.isfile(p):
            return None
        return p
    except (ValueError, OSError):
        return None


class Handler(BaseHTTPRequestHandler):
    server_version = "device-qa-console/" + VERSION

    def log_message(self, fmt, *a):   # 安静一点：只打错误
        pass

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost", "[::1]")

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"ok": False, "error": "只接受本机访问"})
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            with open(os.path.join(WEB, "console.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/api/meta":
            return self._send(200, {"ok": True, "version": VERSION, "platform": sys.platform, "out_root": S.OUT_ROOT,
                                    "tools": tools_meta(), "guide_topics": list(M.GUIDE)})
        if u.path == "/api/file":
            p = _safe_file((parse_qs(u.query).get("path") or [""])[0])
            if not p:
                return self._send(404, {"ok": False, "error": "文件不存在或不在会话产物目录下"})
            with open(p, "rb") as f:
                data = f.read()
            ctype = mimetypes.guess_type(p)[0] or "application/octet-stream"
            if p.endswith(".jsonl"):
                ctype = "text/plain; charset=utf-8"
            return self._send(200, data, ctype)
        return self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"ok": False, "error": "只接受本机访问"})
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost", "::1"):
            return self._send(403, {"ok": False, "error": "拒绝跨站请求"})
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._send(415, {"ok": False, "error": "需要 application/json"})
        u = urlparse(self.path)
        if not u.path.startswith("/api/call/"):
            return self._send(404, {"ok": False, "error": "not found"})
        name = u.path[len("/api/call/"):]
        try:
            n = int(self.headers.get("Content-Length") or 0)
            args = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except ValueError:
            return self._send(400, {"ok": False, "code": "bad_args", "error": "请求体不是 JSON"})
        return self._send(200, call(name, args))


def main(argv=None):
    ap = argparse.ArgumentParser(description="device-qa 可视化控制台")
    ap.add_argument("--port", type=int, default=int(os.environ.get("DEVICE_QA_CONSOLE_PORT") or 8765))
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    a = ap.parse_args(argv)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    srv.daemon_threads = True
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"device-qa 控制台 {VERSION}：{url}  （Ctrl+C 退出，退出时自动结束本控制台开的会话并还原）", flush=True)
    if not a.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        print("正在结束会话并还原……", flush=True)
        srv.server_close()
        M.close_all()


if __name__ == "__main__":
    main()
