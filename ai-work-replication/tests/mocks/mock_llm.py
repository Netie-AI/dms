#!/usr/bin/env python3
"""模拟 OpenAI 兼容模型接口。调度员请求按 MOCK_ROUTE 返回不同计划：crew / agent / bad / none。"""
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

PLANS = {"crew": {"action": "crew", "crew": "工勘到移交", "reason": "既要工勘报告又要交付计划"},
         "agent": {"action": "agent", "agent": "TD-工勘助手", "skill": "SK-001", "reason": "只要工勘报告"},
         "bad": {"action": "agent", "agent": "不存在的助手", "skill": "SK-999", "reason": "测试"},
         "none": {"action": "none", "reason": "清单里没有合适的"}}

class H(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        first = body["messages"][0]["content"]
        if isinstance(first, str) and "调度员" in first:
            text = "计划如下：\n" + json.dumps(PLANS[os.environ.get("MOCK_ROUTE", "crew")], ensure_ascii=False)
        else:
            text = f"# 模拟输出\n模型={body['model']}，消息数={len(body['messages'])}"
        out = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(out)
    def log_message(self, *a): pass

HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
