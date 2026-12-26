#!/usr/bin/env python3
"""AI 作业平台总入口：所有 agent、skill、协作链、知识库、采集工具都从这里调用。

  python hub.py list                                   # 看平台上有什么
  python hub.py ask "帮我把这份现场记录写成工勘报告，再出交付计划" 现场记录.txt
                                                       # 调度员（模型）选择用哪个 agent / 协作链 / 工具，你确认后执行
  python hub.py agent TD-工勘助手 SK-001 输入.txt      # 直接调用某个 agent 的某个 skill
  python hub.py crew 工勘到移交 输入.txt               # 跑协作链（每步人审）
  python hub.py kb "OLT 光功率告警"                    # 查知识库
  python hub.py rec 录屏.mp4                           # 录屏 → 时间线 → SOP → SKILL
  python hub.py merge ../团队包 汇总.xlsx              # 汇总所有团队包
加 --yes 跳过 ask 的确认（只建议测试时用）；加 --no-welink 临时不发 WeLink 群。
"""
import json, re, subprocess, sys
from pathlib import Path
from agent_runner import BASE, call_llm, load_env, read_files, run_agent
import kb_cli

TOOLS = BASE.parent / "capture"

def registry():
    agents = {}
    for p in sorted((BASE / "agents").glob("*.json")):
        c = json.loads(p.read_text(encoding="utf-8"))
        agents[c["name"]] = {"file": str(p.relative_to(BASE)), "role": c.get("role", ""), "skills": {k: skill_name(v) for k, v in c["skills"].items()}}
    crews = {}
    for p in sorted((BASE / "crews").glob("*.json")):
        c = json.loads(p.read_text(encoding="utf-8"))
        crews[c["name"]] = {"file": str(p.relative_to(BASE)), "steps": [f"{s['agent_name']}:{s['skill']}" for s in c["steps"]]}
    tools = {"kb": "按问题查知识库（资料投放、Support、3MS）", "rec": "录屏视频 → 作业时间线 → SOP 和 SKILL 初稿",
             "merge": "汇总所有团队包的作业和记录，按部门 / 团队 / 角色排名"}
    return {"agents": agents, "crews": crews, "tools": tools}

def skill_name(path):
    t = (BASE / path).read_text(encoding="utf-8"); m = re.search(r"^name:\s*(.+)$", t, re.M)
    return m.group(1).strip() if m else path

def show(reg):
    print("Agent：")
    for n, a in reg["agents"].items(): print(f"  {n}（{a['role']}）  " + "，".join(f"{k} {v}" for k, v in a["skills"].items()))
    print("协作链：")
    for n, c in reg["crews"].items(): print(f"  {n}：" + " → ".join(c["steps"]))
    print("工具：")
    for n, d in reg["tools"].items(): print(f"  {n}：{d}")

ROUTER = """你是 AI 作业平台的调度员。根据用户需求，从平台清单里选一个最合适的动作，只输出 JSON，不要别的文字：
{"action": "agent" | "crew" | "kb" | "rec" | "merge" | "none",
 "agent": "agent 名（action=agent 时）", "skill": "skill ID（action=agent 时）",
 "crew": "协作链名（action=crew 时）", "query": "检索词（action=kb 时）",
 "reason": "一句话说明为什么这样选"}
清单里没有合适的，就用 "none" 并在 reason 里说缺什么。只能用清单里已有的名字。
平台清单：
"""

def plan(request, reg):
    cfg = {"temperature": 0, "timeout": 120}
    text, _ = call_llm(ROUTER + json.dumps(reg, ensure_ascii=False), request, cfg)
    m = re.search(r"\{.*\}", text, re.S)
    if not m: raise ValueError(f"调度员没有返回 JSON：{text[:200]}")
    p = json.loads(m.group(0))
    # 信任边界：模型给的名字必须在清单里，否则不执行
    if p["action"] == "agent" and (p.get("agent") not in reg["agents"] or p.get("skill") not in reg["agents"][p["agent"]]["skills"]):
        raise ValueError(f"调度员选了不存在的 agent 或 skill：{p.get('agent')} / {p.get('skill')}")
    if p["action"] == "crew" and p.get("crew") not in reg["crews"]: raise ValueError(f"调度员选了不存在的协作链：{p.get('crew')}")
    return p

def do_agent(reg, name, skill, files):
    out, _ = run_agent(BASE / reg["agents"][name]["file"], skill, read_files(files, 200000), ";".join(Path(f).name for f in files))
    print("输出（初稿，请核对）：", out)

def do_crew(reg, name, files, auto=False, extra=()):
    cmd = [sys.executable, str(BASE / "crew_runner.py"), str(BASE / reg["crews"][name]["file"]), *files, *extra] + (["--auto"] if auto else [])
    subprocess.run(cmd, check=False)

def do_kb(q):
    for h in kb_cli.search(q, 5): print(f"\n[{h['source']}] {h['title']}\n{h['text'][:200]}…\n{h['url']}")

def main():
    load_env(); a = [x for x in sys.argv[1:] if not x.startswith("--")]; yes = "--yes" in sys.argv
    passthru = [x for x in sys.argv[1:] if x in ("--no-welink",)]
    if not a: sys.exit(__doc__)
    reg = registry(); cmd = a[0]
    if cmd == "list": show(reg)
    elif cmd == "agent": do_agent(reg, a[1], a[2], a[3:])
    elif cmd == "crew": do_crew(reg, a[1], a[2:], extra=passthru)
    elif cmd == "kb": do_kb(a[1])
    elif cmd == "rec": subprocess.run([sys.executable, str(TOOLS / "recording_to_sop.py"), a[1]])
    elif cmd == "merge": subprocess.run([sys.executable, str(TOOLS / "merge_packs.py"), *a[1:]])
    elif cmd == "ask":
        request, files = a[1], a[2:]
        try: p = plan(request + (f"\n（附带文件：{', '.join(Path(f).name for f in files)}）" if files else ""), reg)
        except Exception as e: sys.exit(f"调度失败：{e}\n可以改用 hub.py list 查看后直接调用。")
        print(f"调度员建议：{json.dumps(p, ensure_ascii=False)}")
        if p["action"] == "none": return
        if not yes and input("执行吗？y / n > ").strip().lower() not in ("y", "yes"): print("已取消。"); return
        if p["action"] == "agent": do_agent(reg, p["agent"], p["skill"], files)
        elif p["action"] == "crew": do_crew(reg, p["crew"], files, auto=yes, extra=passthru)
        elif p["action"] == "kb": do_kb(p.get("query") or request)
        elif p["action"] == "rec": subprocess.run([sys.executable, str(TOOLS / "recording_to_sop.py"), *files])
        elif p["action"] == "merge": print("汇总需要指定目录：python hub.py merge <团队包目录> <输出.xlsx>")
    else: sys.exit(__doc__)

if __name__ == "__main__":
    main()
