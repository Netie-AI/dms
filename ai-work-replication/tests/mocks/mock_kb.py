#!/usr/bin/env python3
"""模拟 Support 知识库 API：GET /api/search?q=..&size=..，要求带 Authorization。"""
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if not self.headers.get("Authorization"):
            self.send_response(401); self.end_headers(); return
        out = json.dumps({"data": {"items": [{"title": "Support: OLT 告警案例", "summary": "光功率低，更换连接器后恢复。",
                                              "link": "https://support.example/case1"}]}}, ensure_ascii=False).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(out)
    def log_message(self, *a): pass

HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
