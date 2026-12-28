"""Test traffic to OpenVault roles, with a budget. Loopback only. Logs counts, never text."""
import datetime as D, http.server as H, json, os, threading, time, urllib.error as E, urllib.request as U
KEY = os.environ["OPENVAULT_API_KEY"]; DAY = float(os.environ.get("DAY_USD", "24")); OUT = "/out/spend.json"
ARM = {"s56": ("codegen", 2, 10), "o56": ("escalate", 4, 20)}
lock = threading.Lock(); slots = threading.Semaphore(int(os.environ.get("SLOTS", "10")))
try: S = json.load(open(OUT))
except Exception: S = {}
def add(tag, usd, u, code):
    with lock:
        d = S.setdefault(D.datetime.now(D.timezone.utc).strftime("%Y-%m-%d"), {})
        r = d.setdefault(tag, {"usd": 0, "calls": 0, "in": 0, "cached": 0, "out": 0, "codes": {}})
        r["usd"] = round(r["usd"] + usd, 5); r["calls"] += 1; r["in"] += u[0]; r["cached"] += u[1]; r["out"] += u[2]
        r["codes"][str(code)] = r["codes"].get(str(code), 0) + 1
        json.dump(S, open(OUT + ".t", "w")); os.replace(OUT + ".t", OUT)
def spent():
    with lock: return sum(r["usd"] for r in S.get(D.datetime.now(D.timezone.utc).strftime("%Y-%m-%d"), {}).values())
class T(H.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def say(self, code, body):
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self): self.say(200, json.dumps({"spent": spent(), "days": S}).encode())
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        _, model, name = (self.path.split("/") + ["", ""])[:3]
        if model not in ARM: return self.say(404, b'{"error":{"type":"no_arm"}}')
        role, pin, pout = ARM[model]; tag = model + ":" + name
        if spent() >= DAY: add(tag, 0, (0, 0, 0), "budget"); return self.say(402, b'{"error":{"type":"tap_budget","message":"test budget spent"}}')
        b = json.loads(raw); b.pop("model", None); b["role"] = role; b["stream"] = False
        if name == "diag": b.setdefault("max_tokens", 12000)
        data = json.dumps(b).encode(); t0 = time.time()
        with slots:
            while True:
                try:
                    with U.urlopen(U.Request("http://127.0.0.1:5000/v1/chat/completions", data, {"Content-Type": "application/json", "Authorization": "Bearer " + KEY}), timeout=170) as x: code, out = x.status, x.read()
                except E.HTTPError as e: code, out = e.code, e.read()
                except Exception as e: code, out = 502, json.dumps({"error": {"type": type(e).__name__}}).encode()
                if code == 429 and time.time() - t0 < 60: add(tag, 0, (0, 0, 0), "429wait"); time.sleep(5); continue
                break
        u = (0, 0, 0)
        try:
            j = json.loads(out); q = j.get("usage") or {}; c = (q.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
            u = (q.get("prompt_tokens") or 0, c, q.get("completion_tokens") or 0)
            if code == 200 and "5-6" not in str(j.get("model")): code, out = 502, b'{"error":{"type":"wrong_model"}}'
        except Exception: pass
        add(tag, ((u[0] - u[1]) * pin + u[1] * pin * .05 + u[2] * pout) / 1e6, u, code); self.say(code, out)
if __name__ == "__main__": H.ThreadingHTTPServer(("127.0.0.1", 8132), T).serve_forever()
