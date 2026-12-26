#!/usr/bin/env python3
"""多 agent 协作：几个角色 agent 在同一个"频道"里按顺序接力，每一步交接都留记录，关键节点由人审核。

用法：
  python crew_runner.py crews/工勘到移交.json 现场记录.txt          # 每步停下来等人审
  python crew_runner.py crews/工勘到移交.json 现场记录.txt --auto   # 不停（只用于测试）
  python crew_runner.py crews/工勘到移交.json 现场记录.txt --dry-run # 不调模型，只生成每步提示词
  python crew_runner.py --show channels/工勘到移交.jsonl            # 查看频道记录
  加 --no-welink 可以临时不发 WeLink 群

频道是一个 .jsonl 文件，每行一条消息：时间、谁发的、发给谁、类型（任务/结果/审核/停止）、内容摘要、文件。
以后可以把"写频道"换成发 WeLink 群消息（接口待确认），协作逻辑不用改。
"""
import json, subprocess, sys
from datetime import datetime
from pathlib import Path
from agent_runner import BASE, read_files, run_agent

WELINK = None  # 在 crew 配置里写 "welink": {"command": [...], "group": "..."} 时启用

def post(channel, frm, to, kind, text, file=""):
    channel.parent.mkdir(parents=True, exist_ok=True)
    msg = {"时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "发送": frm, "接收": to, "类型": kind,
           "内容": text[:300] + ("…" if len(text) > 300 else ""), "文件": str(file)}
    if WELINK:  # 同步发到 WeLink 群（用团队的 WeLink CLI），失败不影响协作链，但会记下来
        line = f"【{frm} → {to}｜{kind}】{msg['内容'][:200]}"
        cmd = [c.replace("{group}", WELINK.get("group", "")).replace("{text}", line) for c in WELINK["command"]]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            msg["WeLink"] = "已发送" if r.returncode == 0 else f"发送失败：{(r.stderr or r.stdout).strip()[:120]}"
        except Exception as e: msg["WeLink"] = f"发送失败：{e}"
        if msg["WeLink"] != "已发送": print("  WeLink " + msg["WeLink"])
    with open(channel, "a", encoding="utf-8") as f: f.write(json.dumps(msg, ensure_ascii=False) + "\n")
    print(f"[{msg['时间'][11:]}] {frm} → {to}（{kind}）{msg['内容'][:80]}")

def show(path):
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = json.loads(line); print(f"{m['时间']}  {m['发送']} → {m['接收']}  [{m['类型']}]  {m['内容'][:100]}  {m['文件']}")

def review(step, out_file, auto):
    if auto or not step.get("approve", True): return "通过", out_file.read_text(encoding="utf-8") if out_file.exists() else ""
    print(f"\n请检查：{out_file}\n可以直接改这个文件。输入 y 通过并交给下一步；n 停止。")
    ans = input("> ").strip().lower()
    return ("通过" if ans in ("y", "yes", "通过") else "停止"), out_file.read_text(encoding="utf-8")

def main():
    if "--show" in sys.argv: return show(sys.argv[sys.argv.index("--show") + 1])
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) < 2: sys.exit(__doc__)
    auto, dry = "--auto" in sys.argv, "--dry-run" in sys.argv
    crew = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    global WELINK; WELINK = crew.get("welink") if "--no-welink" not in sys.argv else None
    channel = BASE / crew["channel"]; original = read_files(args[1:], 200000)
    post(channel, "人", crew["steps"][0]["agent_name"], "任务", f"{crew['name']} 开始。原始输入：{', '.join(Path(a).name for a in args[1:])}")
    handoff = ""
    for i, step in enumerate(crew["steps"], 1):
        nxt = crew["steps"][i]["agent_name"] if i < len(crew["steps"]) else "人"
        user = f"# 原始输入\n{original}\n\n# 上一步交来的结果\n{handoff or '（无，这是第一步）'}\n\n# 本步要求\n{step.get('instruction', '')}"
        try:
            out_file, text = run_agent(BASE / step["agent"], step["skill"], user, f"{crew['name']} 第{i}步", dry)
        except BaseException as e:
            post(channel, step["agent_name"], "人", "停止", f"第 {i} 步失败：{e}。后续步骤没有执行。"); sys.exit(1)
        post(channel, step["agent_name"], nxt, "结果", text or "（dry-run：只生成了提示词）", out_file)
        if dry: handoff = f"（第 {i} 步的结果，dry-run 时为空）"; continue
        verdict, handoff = review(step, out_file, auto)
        post(channel, f"人（{step.get('reviewer', '审核人')}）", nxt, "审核", f"第 {i} 步{verdict}")
        if verdict != "通过": print("已停止。"); return
    post(channel, "协作链", "人", "结果", f"{crew['name']} 全部完成，共 {len(crew['steps'])} 步。")

if __name__ == "__main__":
    main()
