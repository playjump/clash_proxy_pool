"""测试脚手架：本地假 HTTP 代理 listener，按路径返回 204/500/慢 204/挂起。

模拟真实架构：探测请求经代理（绝对形式请求行）到达 listener，
listener 按请求路径决定响应行为。
"""

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OK = "/ok"          # 立即 204
BAD = "/bad"        # 立即 500
SLOW_OK = "/slow204"  # 睡 0.3s 后 204
HANG = "/hang"      # 睡 30s 不响应


class ListenerHandler(BaseHTTPRequestHandler):
    active = 0      # 当前在途请求数
    max_active = 0
    lock = threading.Lock()

    def _path(self):
        path = self.path
        if path.startswith("http://"):  # 代理绝对形式请求行归一化
            path = "/" + path.split("/", 3)[-1]
        return path

    def do_GET(self):
        with ListenerHandler.lock:
            ListenerHandler.active += 1
            ListenerHandler.max_active = max(
                ListenerHandler.max_active, ListenerHandler.active
            )
        try:
            path = self._path()
            if path == OK:
                self.send_response(204)
                self.end_headers()
            elif path == BAD:
                self.send_response(500)
                self.end_headers()
            elif path == SLOW_OK:
                time.sleep(0.3)
                self.send_response(204)
                self.end_headers()
            else:  # HANG 及其他路径
                time.sleep(30)
        finally:
            with ListenerHandler.lock:
                ListenerHandler.active -= 1

    def log_message(self, *args):
        pass


class FakeListener:
    def __init__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), ListenerHandler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
