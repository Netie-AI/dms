#!/usr/bin/env python3
"""把所有团队包汇总成一张总表，可以按部门、团队、角色筛选和排名。
只读各包里人手填的原始值（每次耗时、每月次数、难度、开始结束时间），自己重新计算，不依赖 Excel 公式缓存。

用法：python merge_packs.py 团队包目录 输出.xlsx [--people 人数表.csv]
人数表.csv（可选）两列：角色,人数 ；没有就按 1 人算团队小时。
"""
import csv, sys
from collections import defaultdict
from datetime import datetime, time
from pathlib import Path
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.formatting.rule import FormulaRule

YH = "Microsoft YaHei"; NAVY = "1F3864"; LIGHT = "EEF2F8"
THIN = Side(style="thin", color="BFBFBF"); BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

def num(v):
    try: return float(v)
    except (TypeError, ValueError): return None

def value_score(h): return None if h is None else 5 if h >= 20 else 4 if h >= 10 else 3 if h >= 5 else 2 if h >= 2 else 1
def quadrant(v, d):
    if v is None or d is None: return ""
    return "低垂果实（先做）" if v >= 3 and d <= 2 else "高挂果实（排期攻坚）" if v >= 3 else "顺手做" if d <= 2 else "暂不做"

def minutes(s, e):
    if not isinstance(s, time) or not isinstance(e, time): return None
    m = (e.hour * 60 + e.minute) - (s.hour * 60 + s.minute)
    return m + 1440 if m < 0 else m

def read_pack(p, problems):
    wb = openpyxl.load_workbook(p, data_only=False); tasks, logs = [], []
    try:
        ws = wb["作业清单"]
        for row in ws.iter_rows(min_row=2, values_only=True):
            if not row[4]: continue
            mins, times, diff = num(row[7]), num(row[8]), num(row[16])
            hours = round(mins * times / 60, 1) if mins is not None and times is not None else None
            tasks.append({"部门": row[1], "团队": row[2], "角色": row[3], "作业名称": row[4], "类别": row[5], "频率": row[6],
                          "每月小时": hours, "可AI化": row[14], "价值": value_score(hours), "难度": diff, "工具": row[10],
                          "最费时的一步": row[13], "备注": row[20], "文件": p.name})
        lg = wb["每日作业记录"]
        for row in lg.iter_rows(min_row=2, values_only=True):
            if not row[3]: continue
            logs.append({"日期": row[0], "姓名": row[1], "角色": row[2], "作业名称": row[3], "分钟": minutes(row[4], row[5]),
                         "最费时的一步": row[7], "想交给助手": row[8], "文件": p.name})
    except KeyError as e:
        problems.append(f"{p.name}：缺少工作表 {e}，已跳过")
    return tasks, logs

def sheet(wb, name, rows, cols, widths):
    ws = wb.create_sheet(name)
    for i, (c, w) in enumerate(zip(cols, widths), 1):
        x = ws.cell(1, i, c); x.font = Font(name=YH, size=10, bold=True, color="FFFFFF"); x.fill = PatternFill("solid", fgColor=NAVY)
        x.border = BOX; x.alignment = Alignment(wrap_text=True, vertical="center"); ws.column_dimensions[x.column_letter].width = w
    for r, row in enumerate(rows, 2):
        for i, c in enumerate(cols, 1):
            x = ws.cell(r, i, row.get(c) if isinstance(row, dict) else row[i - 1]); x.font = Font(name=YH, size=10); x.border = BOX
            x.alignment = Alignment(wrap_text=True, vertical="top")
    end = ws.cell(1, len(cols)).column_letter
    if rows: ws.conditional_formatting.add(f"A2:{end}{len(rows) + 1}", FormulaRule(formula=["MOD(ROW(),2)=1"], fill=PatternFill("solid", fgColor=LIGHT)))
    ws.freeze_panes = "A2"; ws.auto_filter.ref = f"A1:{end}{max(len(rows) + 1, 2)}"
    return ws

def main():
    if len(sys.argv) < 3: sys.exit(__doc__)
    src, out = Path(sys.argv[1]), Path(sys.argv[2]); people = {}
    if "--people" in sys.argv:
        with open(sys.argv[sys.argv.index("--people") + 1], encoding="utf-8-sig") as f:
            people = {r["角色"]: num(r["人数"]) or 1 for r in csv.DictReader(f)}
    tasks, logs, problems = [], [], []
    for p in sorted(src.rglob("*.xlsx")):
        if p.name.startswith("~$"): continue
        t, l = read_pack(p, problems); tasks += t; logs += l
    # 实测小时：每个 (角色, 作业) 的记录分钟合计 / 60
    real = defaultdict(float)
    for l in logs:
        if l["分钟"] is not None: real[(l["文件"], l["角色"], l["作业名称"])] += l["分钟"] / 60
    for t in tasks:
        t["实测小时"] = round(real.get((t["文件"], t["角色"], t["作业名称"]), 0), 1)
        t["人数"] = people.get(t["角色"], 1)
        t["团队每月小时"] = round(t["每月小时"] * t["人数"], 1) if t["每月小时"] is not None else None
        t["象限"] = quadrant(t["价值"], t["难度"])
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    cols = ["部门", "团队", "角色", "作业名称", "类别", "频率", "每月小时", "人数", "团队每月小时", "实测小时", "价值", "难度", "象限", "可AI化", "工具", "最费时的一步", "备注", "文件"]
    ranked = sorted(tasks, key=lambda t: -(t["团队每月小时"] or 0))
    ws = sheet(wb, "作业总表", ranked, cols, [16, 18, 18, 24, 12, 7, 8, 6, 10, 8, 6, 6, 15, 13, 16, 20, 16, 30])
    for word, bg, fg in (("低垂", "C6EFCE", "006100"), ("高挂", "FFEB9C", "9C5700"), ("顺手", "DAE9F7", "1F3864"), ("暂不", "EDEDED", "595959")):
        ws.conditional_formatting.add(f"M2:M{len(ranked) + 1}", FormulaRule(formula=[f'ISNUMBER(SEARCH("{word}",M2))'], fill=PatternFill("solid", fgColor=bg), font=Font(name=YH, bold=True, color=fg), stopIfTrue=True))
    def rollup(key):
        agg = defaultdict(lambda: [0.0, 0, 0, 0.0])
        for t in tasks:
            k = tuple(t[x] for x in key); a = agg[k]
            a[0] += t["团队每月小时"] or 0; a[1] += 1; a[2] += t["象限"].startswith("低垂"); a[3] += t["实测小时"]
        return [list(k) + [round(v[0], 1), v[1], v[2], round(v[3], 1)] for k, v in sorted(agg.items(), key=lambda x: -x[1][0])]
    extra = ["团队每月小时", "作业数", "低垂果实数", "实测小时"]
    sheet(wb, "按部门", rollup(["部门"]), ["部门"] + extra, [24, 12, 9, 10, 10])
    sheet(wb, "按团队", rollup(["部门", "团队"]), ["部门", "团队"] + extra, [22, 24, 12, 9, 10, 10])
    sheet(wb, "按角色", rollup(["部门", "团队", "角色"]), ["部门", "团队", "角色"] + extra, [22, 24, 22, 12, 9, 10, 10])
    sheet(wb, "记录总表", logs, ["日期", "姓名", "角色", "作业名称", "分钟", "最费时的一步", "想交给助手", "文件"], [11, 10, 18, 24, 8, 24, 26, 30])
    sheet(wb, "汇总问题", [[x] for x in problems] or [["无"]], ["问题"], [80])
    wb.save(out)
    print(f"汇总完成：{len(tasks)} 个作业、{len(logs)} 条记录，来自 {len(set(t['文件'] for t in tasks))} 个包。问题 {len(problems)} 个。")

if __name__ == "__main__":
    main()
