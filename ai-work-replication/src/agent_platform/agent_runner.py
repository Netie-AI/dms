#!/usr/bin/env python3
"""个人 / 角色 agent 运行器：agent 配置 + skill + 知识库 + 输入 -> 调用内网模型 -> 输出 + 运行日志。
模型接口用 OpenAI 兼容格式（vLLM / vllm-ascend、DeepSeek、千问的常见服务方式都兼容）。只用标准库。

用法：
  python agent_runner.py agents/FAE-余建宏.json SK-001 输入1.txt 输入2.md
  python agent_runner.py agents/FAE-余建宏.json SK-001 输入.txt --dry-run   # 不调模型，只拼出完整提示词
--dry-run 生成的提示词可以直接贴进公司的 agent 创建平台。
环境变量：LLM_BASE_URL  LLM_API_KEY  LLM_MODEL（见 .env.example）
"""
import csv, json, os, sys, time, urllib.request
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).parent
TEXT = {".txt", ".md", ".csv", ".json", ".log"}

def load_env(path=BASE / ".env"):
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1); os.environ.setdefault(k.strip(), v.strip())

def read_files(paths, limit):
    out, used = [], 0
    for p in paths:
        p = Path(p)
        files = sorted(x for x in p.rglob("*") if x.suffix.lower() in TEXT) if p.is_dir() else [p]
        for f in files:
            t = f.read_text(encoding="utf-8", errors="replace")
            if used + len(t) > limit:
                out.append(f"\n[超过 {limit} 字，后面的文件未放入。大资料请改用平台知识库检索。]"); return "\n".join(out)
            out.append(f"\n### 文件：{f.name}\n{t}"); used += len(t)
    return "\n".join(out)

def build_prompt(cfg, skill_id, user_text=""):
    if skill_id not in cfg["skills"]: raise SystemExit(f"{cfg['name']} 没有 {skill_id}。可用：{', '.join(cfg['skills'])}")
    skill = (BASE / cfg["skills"][skill_id]).read_text(encoding="utf-8")
    if cfg.get("kb_search"):  # 检索模式：只放和这次输入最相关的段落（kb_cli.py）
        import kb_cli
        notes = []
        hits = kb_cli.search(user_text[:800], cfg["kb_search"].get("top_k", 5), warn=notes.append)
        for n in notes: print(n)
        kb = kb_cli.as_context(hits) + ("\n\n[知识库提示] " + "；".join(notes) if notes else "")
    else:
        kb = read_files([BASE / k for k in cfg.get("knowledge", [])], cfg.get("max_knowledge_chars", 60000))
    return f"{cfg['persona']}\n\n# 当前 skill\n{skill}\n\n# 个人适配\n{cfg.get('personal_notes', '')}\n\n# 知识库\n{kb or '（无）'}"

def call_llm(system, user, cfg):
    url, key = os.environ.get("LLM_BASE_URL"), os.environ.get("LLM_API_KEY", "none")
    model = os.environ.get("LLM_MODEL") or cfg.get("model")
    if not url or not model: raise SystemExit("没有设置 LLM_BASE_URL / LLM_MODEL。先填 .env，或用 --dry-run。")
    body = json.dumps({"model": model, "temperature": cfg.get("temperature", 0.2),
                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}).encode()
    req = urllib.request.Request(url.rstrip("/") + "/chat/completions", body, {"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=cfg.get("timeout", 300)) as r: return json.load(r)["choices"][0]["message"]["content"], model

def log_run(stamp, cfg, skill_id, inputs, model, secs, status):
    log = BASE / "运行日志.csv"; new = not log.exists()
    with open(log, "a", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        if new: w.writerow(["时间", "agent", "使用人", "skill", "输入", "模型", "秒数", "状态"])
        w.writerow([stamp, cfg["name"], cfg["owner"], skill_id, inputs, model, secs, status])

def run_agent(cfg_path, skill_id, user_text, input_label="", dry=False):
    """返回 (输出文件路径, 输出文本)。失败时抛出异常，并在运行日志里写明失败原因。"""
    load_env(); cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    system = build_prompt(cfg, skill_id, user_text)
    out_dir = BASE / cfg.get("output_dir", "outputs"); out_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if dry:
        f = out_dir / f"{cfg['name']}_{skill_id}_{stamp}_提示词.md"
        f.write_text(f"# SYSTEM\n{system}\n\n# USER\n{user_text}", encoding="utf-8"); return f, ""
    t0 = time.time(); model = os.environ.get("LLM_MODEL") or cfg.get("model")
    try:
        answer, model = call_llm(system, user_text, cfg)
    except Exception as e:
        log_run(stamp, cfg, skill_id, input_label, model, round(time.time() - t0, 1), f"失败：{e}"); raise
    f = out_dir / f"{cfg['name']}_{skill_id}_{stamp}.md"; f.write_text(answer, encoding="utf-8")
    log_run(stamp, cfg, skill_id, input_label, model, round(time.time() - t0, 1), "成功")
    return f, answer

def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]; dry = "--dry-run" in sys.argv
    if len(args) < 3: sys.exit(__doc__)
    cfg_path, skill_id, inputs = args[0], args[1], args[2:]
    try:
        f, _ = run_agent(cfg_path, skill_id, read_files(inputs, 200000), ";".join(Path(i).name for i in inputs), dry)
    except SystemExit: raise
    except Exception as e: sys.exit(f"失败：{e}")
    print(("已生成提示词：" if dry else "输出（初稿，请人工核对后再发出）：") + str(f))

if __name__ == "__main__":
    main()
