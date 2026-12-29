#!/usr/bin/env python3
"""知识库连接器：把 Support 数据库 / Support API / 资料文件夹（以后 3MS）接到 agent 上，按问题检索最相关的段落。
只用标准库。中文按字的二元组切词，英文按单词，用 BM25 排序。

用法：
  python kb_cli.py index                    # 读 kb_sources.json 里的文件夹和数据库，建本地索引
  python kb_cli.py search "OLT 光功率 告警" -k 5
  python kb_cli.py sources                  # 看配置了哪些来源
三种来源（kb_sources.json）：
  folder  资料投放文件夹 / 3MS 导出：.md .txt .csv .json .docx .pptx .pdf（pdf 需要 pdftotext）
  sqlite  有权限直连的数据库：一条 SQL，返回 标题、正文、链接 三列
  http    有权限的 API（例如 Support 知识库接口）：每次检索实时调用，地址和字段在配置里写
只接已授权的数据源，不绕过登录或权限。
"""
import json, math, os, re, sqlite3, subprocess, sys, urllib.parse, urllib.request, zipfile
from collections import Counter
from pathlib import Path

BASE = Path(__file__).parent
CONF, INDEX = BASE / "kb_sources.json", BASE / "kb_index.json"
CHUNK = 600

def tokens(text):
    text = text.lower(); out = re.findall(r"[a-z0-9][a-z0-9_.\-/]*", text)
    for run in re.findall(r"[一-鿿]+", text):
        out += [run[i:i + 2] for i in range(len(run) - 1)] or [run]
    return out

def xml_text(z, names):
    parts = []
    for n in names:
        parts += re.findall(r"<(?:w|a):t[^>]*>([^<]*)</(?:w|a):t>", z.read(n).decode("utf-8", "ignore"))
    return " ".join(parts)

def read_file(p):
    s = p.suffix.lower()
    if s in (".md", ".txt", ".csv", ".json", ".log"): return p.read_text(encoding="utf-8", errors="replace")
    if s == ".docx":
        with zipfile.ZipFile(p) as z: return xml_text(z, ["word/document.xml"])
    if s == ".pptx":
        with zipfile.ZipFile(p) as z:
            slides = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml", n)), key=lambda n: int(re.findall(r"\d+", n)[0]))
            return xml_text(z, slides)
    if s == ".pdf":
        r = subprocess.run(["pdftotext", "-layout", str(p), "-"], capture_output=True, text=True)
        return r.stdout
    return None

def chunks(text, title, url):
    text = re.sub(r"\s+", " ", text).strip()
    for i in range(0, len(text), CHUNK):
        yield {"title": title, "url": url, "text": text[i:i + CHUNK + 100]}

def load_conf():
    if not CONF.exists(): sys.exit(f"没有 {CONF.name}。复制 kb_sources.example.json 改名后填写。")
    return json.loads(CONF.read_text(encoding="utf-8"))

def index():
    docs, skipped = [], []
    for src in load_conf()["sources"]:
        if src["type"] == "folder":
            root = (BASE / src["path"]).resolve()
            for p in sorted(root.rglob("*")):
                if not p.is_file(): continue
                try: t = read_file(p)
                except Exception as e: skipped.append(f"{p.name}：{e}"); continue
                if t is None: continue
                if not t.strip(): skipped.append(f"{p.name}：没有可读文字（可能是扫描件）"); continue
                docs += [dict(c, source=src["name"]) for c in chunks(t, p.name, str(p))]
        elif src["type"] == "sqlite":
            db = BASE / src["path"]
            if not db.exists(): skipped.append(f"来源 {src['name']}：找不到数据库 {db.name}，本次没有收录"); continue
            try:
                con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                for title, text, url in con.execute(src["query"]):
                    docs += [dict(c, source=src["name"]) for c in chunks(text or "", title, url or "")]
            except sqlite3.Error as e: skipped.append(f"来源 {src['name']}：查询失败 {e}，本次没有收录")
    for d in docs: d["tok"] = tokens(d["title"] + " " + d["text"])
    INDEX.write_text(json.dumps(docs, ensure_ascii=False), encoding="utf-8")
    print(f"索引完成：{len(docs)} 段。跳过 {len(skipped)} 个文件。"); [print("  跳过：" + s) for s in skipped]

def bm25(query, docs, k):
    q = tokens(query); N = len(docs) or 1
    avg = sum(len(d["tok"]) for d in docs) / N if docs else 1
    df = Counter(t for d in docs for t in set(d["tok"]))
    scored = []
    for d in docs:
        tf = Counter(d["tok"]); s = 0.0
        for t in q:
            if t in tf:
                idf = math.log(1 + (N - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * tf[t] * 2.2 / (tf[t] + 1.2 * (0.25 + 0.75 * len(d["tok"]) / avg))
        if s > 0: scored.append((s, d))
    return [dict(d, score=round(s, 2)) for s, d in sorted(scored, key=lambda x: -x[0])[:k]]

def http_search(src, query, k):
    url = src["url"].replace("{q}", urllib.parse.quote(query)).replace("{k}", str(k))
    headers = {h: os.environ.get(env, "") for h, env in src.get("headers_from_env", {}).items()}
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=src.get("timeout", 30)) as r:
        data = json.load(r)
    for key in src.get("results_path", []): data = data[key]
    f = src["fields"]
    return [{"title": x.get(f["title"], ""), "text": x.get(f["text"], ""), "url": x.get(f.get("url", ""), ""), "source": src["name"], "score": None} for x in data[:k]]

def search(query, k=5, warn=print):
    """给 agent_runner 用：返回 [{title, text, url, source, score}]。某个来源失败时照常返回其他来源，并通过 warn 说明。"""
    hits = []
    if INDEX.exists(): hits += bm25(query, json.loads(INDEX.read_text(encoding="utf-8")), k)
    else: warn("提示：还没有本地索引，先运行 python kb_cli.py index")
    for src in (load_conf()["sources"] if CONF.exists() else []):
        if src["type"] == "http":
            try: hits += http_search(src, query, k)
            except Exception as e: warn(f"知识来源 {src['name']} 调用失败：{e}（本次结果不含该来源）")
    for h in hits: h.pop("tok", None)
    return hits

def as_context(hits):
    return "\n\n".join(f"[{i}] {h['title']}（来源：{h['source']}）\n{h['text']}\n链接：{h['url']}" for i, h in enumerate(hits, 1)) or "（知识库没有找到相关内容）"

if __name__ == "__main__":
    a = sys.argv[1:]
    if not a: sys.exit(__doc__)
    if a[0] == "index": index()
    elif a[0] == "sources": [print(f"{s['name']}  [{s['type']}]") for s in load_conf()["sources"]]
    elif a[0] == "search":
        k = int(a[a.index("-k") + 1]) if "-k" in a else 5
        for h in search(a[1], k): print(f"\n[{h['source']}] {h['title']}  score={h['score']}\n{h['text'][:200]}…\n{h['url']}")
    else: sys.exit(__doc__)
