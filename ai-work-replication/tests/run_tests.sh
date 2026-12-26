#!/usr/bin/env bash
# 端到端测试：一条命令跑完。任何一项失败都会打印原因，最后返回非零。
# 用模拟模型、模拟 Support API、假 WeLink CLI；不需要网络和真实账号。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PYTHON:-python3}"
T="$(mktemp -d)"; PASS=0; FAIL=0; FAILED=()
LLM_PORT=18765; KB_PORT=18766
cleanup() { kill $(jobs -p) 2>/dev/null; rm -rf "$T"; }
trap cleanup EXIT

ok()   { PASS=$((PASS+1)); echo "  通过  $1"; }
bad()  { FAIL=$((FAIL+1)); FAILED+=("$1"); echo "  失败  $1"; echo "        原因：$2"; }
# expect 名称 期望文字 命令...   （输出里必须包含期望文字）
expect() { local name="$1" want="$2"; shift 2; local out; out="$("$@" 2>&1)"
  if grep -qF -- "$want" <<<"$out"; then ok "$name"; else bad "$name" "没有看到「$want」。输出末尾：$(tail -3 <<<"$out" | tr '\n' ' ')"; fi; }

echo "== 0. 环境"
for m in openpyxl docx; do
  if $PY -c "import $m" 2>/dev/null; then ok "Python 包 $m"; else bad "Python 包 $m" "没有安装，运行 pip install -r requirements.txt"; fi
done
command -v ffmpeg >/dev/null && ok "ffmpeg" || bad "ffmpeg" "没有安装 ffmpeg（录屏测试需要）"
$PY -c "import rapidocr_onnxruntime, PIL" 2>/dev/null && ok "rapidocr + Pillow" || bad "rapidocr + Pillow" "运行 pip install -r requirements-capture.txt"

echo "== 1. 语法"
if out=$($PY -m py_compile "$ROOT"/src/*/*.py 2>&1); then ok "全部 .py 能编译"; else bad "全部 .py 能编译" "$out"; fi

echo "== 2. 团队包生成与汇总"
cp -r "$ROOT/src/generators" "$T/gen"
( cd "$T/gen" && $PY make_teampacks.py "$T/packs" >/dev/null 2>&1 )
n=$(find "$T/packs/团队包" -name '*.xlsx' | wc -l | tr -d ' ')
[ "$n" = "21" ] && ok "生成 21 个团队包" || bad "生成 21 个团队包" "实际 $n 个"
$PY - "$T/packs/团队包" <<'EOF'
import sys, glob, datetime, openpyxl
p = [f for f in glob.glob(sys.argv[1] + "/*/*.xlsx") if "AI算力" in f][0]
wb = openpyxl.load_workbook(p); ws = wb["作业清单"]; ws["Q2"] = 2; ws["Q3"] = 4
lg = wb["每日作业记录"]; lg["A2"] = datetime.date(2026, 12, 2); lg["B2"] = "测试"; lg["C2"] = "AI FAE / SA"
lg["D2"] = "日报 / 周报"; lg["E2"] = datetime.time(9, 0); lg["F2"] = datetime.time(9, 40); wb.save(p)
EOF
printf '角色,人数\nAI FAE / SA,3\n' > "$T/people.csv"
expect "汇总 167 个作业" "167 个作业、1 条记录，来自 21 个包" $PY "$ROOT/src/capture/merge_packs.py" "$T/packs/团队包" "$T/merged.xlsx" --people "$T/people.csv"
expect "汇总结果：低垂果实和团队小时" "OK" $PY - "$T/merged.xlsx" <<'EOF'
import sys, openpyxl
ws = openpyxl.load_workbook(sys.argv[1])["作业总表"]; rows = list(ws.iter_rows(min_row=2, values_only=True))
r = [x for x in rows if x[3] == "客户需求澄清与方案编写"][0]
assert r[7] == 3 and r[8] == 24.0 and r[12] == "低垂果实（先做）", r
assert [x for x in rows if x[3] == "日报 / 周报" and x[2] == "AI FAE / SA"][0][9] == 0.7
print("OK")
EOF

echo "== 3. 知识库连接器"
A="$T/ap"; cp -r "$ROOT/src/agent_platform" "$A"; rm -rf "$A/outputs"/* "$A/channels" "$A/运行日志.csv"
printf '# OLT 光功率告警处理\nONT 光功率低于 -27dBm 时触发告警。先检查光纤连接器。\n' > "$A/knowledge/共享/olt.md"
$PY -c "
import sqlite3; c=sqlite3.connect('$A/support_export.db'); c.execute('create table documents(title,body,url)')
c.execute(\"insert into documents values('NFV 平台巡检指导书','NFV 平台每月巡检：检查 VNF 状态。','https://support.example/nfv')\"); c.commit()"
$PY - "$A" "$KB_PORT" <<'EOF'
import json, sys
a, port = sys.argv[1], sys.argv[2]
c = json.load(open(f"{a}/kb_sources.example.json", encoding="utf-8"))
c["sources"][2]["url"] = f"http://127.0.0.1:{port}/api/search?q={{q}}&size={{k}}"
json.dump(c, open(f"{a}/kb_sources.json", "w", encoding="utf-8"), ensure_ascii=False)
EOF
expect "建索引（文件夹 + 数据库）" "索引完成" bash -c "cd '$A' && $PY kb_cli.py index"
expect "API 挂了要说出来" "调用失败" bash -c "cd '$A' && $PY kb_cli.py search '光功率 告警'"
$PY "$ROOT/tests/mocks/mock_kb.py" $KB_PORT & sleep 1
expect "检索命中文件夹" "olt.md" bash -c "cd '$A' && SUPPORT_API_TOKEN=x $PY kb_cli.py search '光功率 告警'"
expect "检索命中数据库" "NFV 平台巡检指导书" bash -c "cd '$A' && SUPPORT_API_TOKEN=x $PY kb_cli.py search 'NFV 巡检'"
expect "检索命中 Support API" "Support: OLT 告警案例" bash -c "cd '$A' && SUPPORT_API_TOKEN=x $PY kb_cli.py search '光功率'"

echo "== 4. agent 运行器"
expect "dry-run 生成提示词" "已生成提示词" bash -c "cd '$A' && printf '勘测记录：A 机房，市电 2 路，ONT 光功率告警。' > in.txt && SUPPORT_API_TOKEN=x $PY agent_runner.py agents/TD-工勘助手.json SK-001 in.txt --dry-run"
expect "提示词里有知识库段落" "来源：" bash -c "cat '$A'/outputs/*提示词.md"
expect "没有模型配置要报错" "没有设置 LLM_BASE_URL" bash -c "cd '$A' && env -u LLM_BASE_URL -u LLM_MODEL $PY agent_runner.py agents/TD-工勘助手.json SK-001 in.txt"
export LLM_BASE_URL="http://127.0.0.1:$LLM_PORT/v1" LLM_MODEL=mock LLM_API_KEY=x SUPPORT_API_TOKEN=x
$PY "$ROOT/tests/mocks/mock_llm.py" $LLM_PORT & LLM_PID=$!; sleep 1
expect "调用模型并输出" "输出（初稿" bash -c "cd '$A' && $PY agent_runner.py agents/TD-工勘助手.json SK-001 in.txt"
expect "运行日志记成功" "成功" cat "$A/运行日志.csv"

echo "== 5. 协作链"
mkdir -p "$T/bin"; printf '#!/bin/sh\necho "$@" >> "%s/welink_sent.log"\n' "$T" > "$T/bin/welink"; chmod +x "$T/bin/welink"
expect "三步接力完成" "全部完成，共 3 步" bash -c "cd '$A' && PATH='$T/bin':\$PATH $PY crew_runner.py crews/工勘到移交.json in.txt --auto"
c=$(wc -l < "$T/welink_sent.log" 2>/dev/null | tr -d ' '); [ "${c:-0}" -ge 7 ] && ok "每条交接都发到 WeLink（$c 条）" || bad "每条交接都发到 WeLink" "只发了 ${c:-0} 条"
expect "WeLink CLI 不存在要说出来" "WeLink 发送失败" bash -c "cd '$A' && PATH=/usr/bin:/bin $PY crew_runner.py crews/工勘到移交.json in.txt --auto"
expect "人在第 2 步拒绝就停" "已停止" bash -c "cd '$A' && printf 'y\nn\n' | $PY crew_runner.py crews/工勘到移交.json in.txt --no-welink"
expect "频道记录可查看" "审核" bash -c "cd '$A' && $PY crew_runner.py --show channels/工勘到移交.jsonl"

echo "== 6. 平台入口 hub"
expect "list 列出协作链" "工勘到移交：TD-工勘助手:SK-001" bash -c "cd '$A' && $PY hub.py list"
expect "ask 调度到协作链" "全部完成" bash -c "cd '$A' && MOCK_ROUTE=crew $PY hub.py ask '工勘报告和交付计划' in.txt --yes --no-welink"
kill $LLM_PID; MOCK_ROUTE=bad $PY "$ROOT/tests/mocks/mock_llm.py" $LLM_PORT & LLM_PID=$!; sleep 1
expect "ask 拒绝不存在的 agent" "选了不存在的 agent" bash -c "cd '$A' && $PY hub.py ask '随便' in.txt --yes"
kill $LLM_PID; MOCK_ROUTE=agent $PY "$ROOT/tests/mocks/mock_llm.py" $LLM_PORT & LLM_PID=$!; sleep 1
expect "ask 调度到单个 agent" "输出（初稿" bash -c "cd '$A' && $PY hub.py ask '只要工勘报告' in.txt --yes --no-welink"
expect "ask 用户回答 n 就取消" "已取消" bash -c "cd '$A' && echo n | $PY hub.py ask '只要工勘报告' in.txt"
kill $LLM_PID; sleep 0.5
expect "模型挂了协作链要停并说明" "后续步骤没有执行" bash -c "cd '$A' && $PY crew_runner.py crews/工勘到移交.json in.txt --auto --no-welink"

echo "== 7. 录屏转 SOP（模拟 4 页屏幕，无声音）"
V="$T/rec"; mkdir -p "$V"
$PY - "$V" <<'EOF'
import sys
from PIL import Image, ImageDraw, ImageFont
font = ImageFont.load_default(size=56) if hasattr(ImageFont, "load_default") else None
for i in range(1, 5):
    im = Image.new("RGB", (1280, 720), (255, 255, 255)); d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 1280, 90], fill=(31, 56, 100)); d.text((40, 15), f"ISDP PORTAL PAGE {i}", fill="white", font=font)
    d.text((80, 300), f"STEP {i} CHECK SITE STATUS", fill="black", font=font)
    im.save(f"{sys.argv[1]}/s{i}.png")
EOF
ffmpeg -v error -y -framerate 1/6 -i "$V/s%d.png" -vf "format=yuv420p" -r 10 "$V/screen.mp4" 2>/dev/null
expect "录屏生成时间线" "截图 4 张" $PY "$ROOT/src/capture/recording_to_sop.py" "$V/screen.mp4"
expect "OCR 读到屏幕文字" "SITE STATUS" cat "$V/screen_时间线.md"
expect "OCR 区分每一页" "PAGE3" bash -c "tr -d ' ' < '$V/screen_时间线.md'"
expect "模型挂了录屏要说明" "模型调用失败" cat "$V/screen_时间线.md"
expect "没有声音要写明" "没有得到讲解文字" cat "$V/screen_时间线.md"

echo
echo "通过 $PASS 项，失败 $FAIL 项。"
if [ "$FAIL" -gt 0 ]; then printf '失败：%s\n' "${FAILED[@]}"; exit 1; fi
