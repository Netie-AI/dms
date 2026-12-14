#!/usr/bin/env python3
"""把报告 spec（make_full_report.py 用的 JSON）转成 Markdown，方便 Cursor 等 AI 工具阅读。
用法：python spec_to_md.py spec.json out.md [图片相对路径前缀]"""
import json, sys

def cell(v): return str(v).replace("\n", "<br>").replace("|", "\\|")

def table(headers, rows):
    out = ["| " + " | ".join(cell(h) for h in headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(cell(v) for v in r) + " |" for r in rows]
    return "\n".join(out)

def convert(spec, img_prefix=""):
    d = spec["docx"]; md = [f"# {d['title']}", ""] + [f"> {m}" for m in d.get("meta", [])] + [""]
    if d.get("intro"): md += ["## 写在前面", ""] + [p + "\n" for p in d["intro"]]
    if d.get("stats"): md += [table([s[1] for s in d["stats"]], [[s[0] for s in d["stats"]]]), ""]
    for b in d["blocks"]:
        k = b["type"]
        if k == "h1": md += ["", f"## {b['text']}", ""]
        elif k == "h2": md += ["", f"### {b['text']}", ""]
        elif k in ("p", "note"): md += [b["text"], ""]
        elif k == "bullets": md += [f"- {x}" for x in b["items"]] + [""]
        elif k == "leads": md += [f"- **{a}** {t}" for a, t in b["items"]] + [""]
        elif k == "table": md += [table(b["headers"], b["rows"]), ""]
        elif k == "callout": md += [f"> **{b['label']}：** {b['text']}", ""]
        elif k == "image": md += [f"![{b.get('caption', '')}]({img_prefix}{b['path']})", ""]
    if "xlsx" in spec:
        x = spec["xlsx"]; o = x["overview"]
        md += ["", "---", "", "## 配套 Excel 内容", "", f"**一句话总结：** {o['summary']}", ""] + [f"- 下一阶段：{n}" for n in o["next"]]
        for sh in x["sheets"]:
            md += ["", f"### Excel：{sh['name']}", "", table(sh["headers"], sh["rows"]), ""]
    return "\n".join(md) + "\n"

if __name__ == "__main__":
    spec = json.load(open(sys.argv[1], encoding="utf-8"))
    open(sys.argv[2], "w", encoding="utf-8").write(convert(spec, sys.argv[3] if len(sys.argv) > 3 else ""))
