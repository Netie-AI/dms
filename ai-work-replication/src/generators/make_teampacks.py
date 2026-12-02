#!/usr/bin/env python3
"""按 部门 → 团队 生成作业梳理包（每个团队一个 xlsx，团队内按角色细分）。用法：python make_teampacks.py OUT_DIR"""
import sys
from pathlib import Path
import openpyxl
from openpyxl.styles import Alignment
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.utils import get_column_letter as L
from make_rolepacks import F, fill, grid, dv_list, dict_sheet, quadrant_colors, BOX, WRAP, NAVY, INPUT, DEFAULT_LINK
from roles import COMMON_TOOLS
from org import ORG, GLOSSARY

TASK_HDR = ["#", "部门", "团队", "角色", "作业名称", "类别", "频率", "每次耗时(分钟)", "每月次数", "每月小时", "用到的工具", "输入（拿到什么）", "输出物（交出什么）",
            "最费时的一步", "初判可AI化", "价值(自动)", "难度 1-5", "象限(自动)", "实测小时(来自记录)", "确认人", "备注"]
TASK_W = [5, 14, 16, 18, 24, 13, 8, 9, 8, 8, 16, 18, 18, 20, 13, 7, 7, 15, 10, 9, 16]
LOG_HDR = ["日期", "姓名", "角色", "作业名称（从下拉选）", "开始", "结束", "耗时(分钟)", "最费时的一步", "如果有助手，最想交给它哪一步", "备注"]

def safe(s): return s.split("（")[0].replace(" / ", "-").replace("/", "-").replace(" ", "").replace("&", "和")

def team_pack(dept, tname, t, out):
    wb = openpyxl.Workbook(); g = wb.active; g.title = "说明"; g.sheet_view.showGridLines = False
    refs = dict_sheet(wb)
    rl = wb.create_sheet("角色"); rl["A1"] = "本团队角色（可增删，下拉会跟着变）"; rl["A1"].font = F(10, True, "FFFFFF"); rl["A1"].fill = fill(NAVY)
    rl.column_dimensions["A"].width = 30
    for i, r in enumerate(t["roles"], 2): rl.cell(i, 1, r).font = F(); rl.cell(i, 1).fill = fill(INPUT)
    ROLE_REF = "=角色!$A$2:$A$30"
    g.column_dimensions["A"].width = 3; g.column_dimensions["B"].width = 20; g.column_dimensions["C"].width = 90
    g["B1"] = f"{dept} · {tname} 作业梳理包"; g["B1"].font = F(16, True, NAVY)
    g["B2"] = "新加坡交付与服务 · AI 作业复制试点 v3.0 · 预置内容是初稿，请团队确认、修改、补充"; g["B2"].font = F(10, color="595959")
    g["B3"] = "本团队角色"; g["B3"].font = F(10, True); g["C3"] = "、".join(t["roles"]); g["C3"].font = F(10); g["C3"].alignment = WRAP
    g["B4"] = "资料投放位置"; g["B4"].font = F(11, True); g["C4"] = DEFAULT_LINK; g["C4"].fill = fill(INPUT)
    g["B5"] = "点这里打开"; g["B5"].font = F(10, True)
    g["C5"] = '=HYPERLINK(C4,"打开投放位置（以后统一换成 3MS 知识库，只改上面黄色格子）")'; g["C5"].font = F(10, color="0563C1", u="single")
    steps = [("第 1 步（10 分钟）", "「作业清单」按角色确认预置作业：不对就改，没有就删，漏了就加。每月小时自动算。"),
             ("第 2 步（10 分钟）", "「工具清单」补上系统名称、链接、能否导出数据。"),
             ("第 3 步（随时）", "胶片、指导书、模板、案例放到投放位置，在「资料投放」登记。机密资料不放。"),
             ("第 4 步（每天 3 分钟，4 周）", "「每日作业记录」先选角色，再从下拉选作业名称。"),
             ("第 5 步（评审会）", "一起打难度分 1 到 5，自动分出低垂果实、高挂果实、顺手做、暂不做。")]
    r = 7
    for a, b in [("步骤", "怎么做")] + steps:
        for ci, v in ((2, a), (3, b)):
            c = g.cell(r, ci, v); c.border = BOX; c.alignment = WRAP
            c.font = F(10, True, "FFFFFF") if r == 7 else F(10, ci == 2)
            if r == 7: c.fill = fill(NAVY)
        g.row_dimensions[r].height = 22 if r == 7 else 32; r += 1

    ws = wb.create_sheet("作业清单", 1); a, b = grid(ws, 1, TASK_HDR, TASK_W, 60)
    for i, (role, name, cat, freq, mins, times, lvl) in enumerate(t["tasks"]):
        rr = a + i
        for col, v in zip("DEFGHIO", (role, name, cat, freq, mins, times, lvl)): ws[f"{col}{rr}"] = v
        ws[f"U{rr}"] = "预置，请确认或删除"
    for rr in range(a, b + 1):
        ws[f"A{rr}"] = f'=IF(E{rr}="","",ROW()-1)'; ws[f"B{rr}"] = dept; ws[f"C{rr}"] = tname
        ws[f"J{rr}"] = f'=IF(OR(H{rr}="",I{rr}=""),"",ROUND(H{rr}*I{rr}/60,1))'
        ws[f"P{rr}"] = f'=IF(J{rr}="","",IF(J{rr}>=20,5,IF(J{rr}>=10,4,IF(J{rr}>=5,3,IF(J{rr}>=2,2,1)))))'
        ws[f"R{rr}"] = f'=IF(OR(P{rr}="",Q{rr}=""),"",IF(AND(P{rr}>=3,Q{rr}<=2),"低垂果实（先做）",IF(P{rr}>=3,"高挂果实（排期攻坚）",IF(Q{rr}<=2,"顺手做","暂不做"))))'
        ws[f"S{rr}"] = f'=IF(E{rr}="","",ROUND(SUMIFS(每日作业记录!$G$2:$G$501,每日作业记录!$D$2:$D$501,E{rr},每日作业记录!$C$2:$C$501,D{rr})/60,1))'
        for col in "DEHIKLMNQ": ws[f"{col}{rr}"].fill = fill(INPUT)
    dv_list(ws, ROLE_REF, f"D{a}:D{b}", strict=False); dv_list(ws, refs["类别"], f"F{a}:F{b}"); dv_list(ws, refs["频率"], f"G{a}:G{b}")
    dv_list(ws, refs["可AI化"], f"O{a}:O{b}")
    v = DataValidation(type="whole", operator="between", formula1="1", formula2="5", allow_blank=True); ws.add_data_validation(v); v.add(f"Q{a}:Q{b}")
    quadrant_colors(ws, "R", a, b)

    tl = wb.create_sheet("工具清单", 2)
    a2, b2 = grid(tl, 1, ["工具 / 系统", "链接", "用途", "能导出数据吗", "有 API 吗", "账号负责人", "哪些角色用", "备注"], [26, 30, 24, 11, 10, 11, 18, 18], 30)
    for i, row in enumerate(COMMON_TOOLS + [[x, "", "本团队专用", "待确认", "待确认"] for x in t["tools"]]):
        for ci, val in enumerate(row, 1): tl.cell(a2 + i, ci, val)
    for rr in range(a2, b2 + 1): tl[f"B{rr}"].fill = fill(INPUT)
    dv_list(tl, refs["是否"], f"D{a2}:E{b2}")

    zl = wb.create_sheet("资料投放", 3); zl["A1"] = "统一投放位置"; zl["A1"].font = F(10, True); zl["B1"] = "=说明!C4"; zl["B1"].font = F(10, color="0563C1")
    a3, b3 = grid(zl, 3, ["资料名称", "类型", "角色", "对应作业", "存放链接", "上传人", "日期", "密级", "可给 AI 用(自动)"], [26, 13, 16, 22, 30, 10, 11, 9, 12], 100)
    for rr in range(a3, b3 + 1):
        zl[f"G{rr}"].number_format = "yyyy-mm-dd"; zl[f"I{rr}"] = f'=IF(H{rr}="","",IF(H{rr}="机密","否（不进 AI）","可以"))'
        for col in "AEF": zl[f"{col}{rr}"].fill = fill(INPUT)
    dv_list(zl, refs["资料类型"], f"B{a3}:B{b3}"); dv_list(zl, ROLE_REF, f"C{a3}:C{b3}", strict=False)
    dv_list(zl, f"=作业清单!$E${a}:$E${b}", f"D{a3}:D{b3}", strict=False); dv_list(zl, refs["密级"], f"H{a3}:H{b3}")

    lg = wb.create_sheet("每日作业记录", 4); a4, b4 = grid(lg, 1, LOG_HDR, [11, 10, 16, 24, 8, 8, 9, 24, 26, 16], 500)
    for rr in range(a4, b4 + 1):
        lg[f"A{rr}"].number_format = "yyyy-mm-dd"
        for col in "EF": lg[f"{col}{rr}"].number_format = "hh:mm"
        lg[f"G{rr}"] = f'=IF(OR(E{rr}="",F{rr}=""),"",ROUND(MOD(F{rr}-E{rr},1)*1440,0))'
        for col in "ABCDEF": lg[f"{col}{rr}"].fill = fill(INPUT)
    dv_list(lg, ROLE_REF, f"C{a4}:C{b4}", strict=False); dv_list(lg, f"=作业清单!$E${a}:$E${b}", f"D{a4}:D{b4}", strict=False)

    for name in ("角色", "字典"): wb.move_sheet(name, offset=len(wb.sheetnames) - 1 - wb.sheetnames.index(name))
    wb.active = 0; wb.save(out)

def glossary_book(out):
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "术语表"
    a, b = grid(ws, 1, ["术语", "中文", "说明", "来源 / 确认状态"], [18, 20, 70, 24], len(GLOSSARY) + 20)
    for i, row in enumerate(GLOSSARY):
        for ci, v in enumerate(row, 1): ws.cell(a + i, ci, v)
    og = wb.create_sheet("组织结构")
    a2, b2 = grid(og, 1, ["部门", "团队 / 业务线", "角色", "预置作业数", "角色包文件"], [22, 26, 30, 10, 46], 200); rr = a2
    for dept, teams in ORG.items():
        for tname, t in teams.items():
            for role in t["roles"]:
                n = sum(1 for x in t["tasks"] if x[0] == role)
                for ci, v in enumerate((dept, tname, role, n, f"团队包/{safe(dept)}/{safe(dept)}_{safe(tname)}.xlsx"), 1): og.cell(rr, ci, v)
                rr += 1
    wb.save(out)

if __name__ == "__main__":
    out = Path(sys.argv[1]); n = 0
    for dept, teams in ORG.items():
        d = out / "团队包" / safe(dept); d.mkdir(parents=True, exist_ok=True)
        for tname, t in teams.items():
            team_pack(dept, tname, t, d / f"{safe(dept)}_{safe(tname)}.xlsx"); n += 1
    glossary_book(out / "06_术语表与组织结构.xlsx")
    print("ok", n, "team packs,", sum(len(t["roles"]) for ts in ORG.values() for t in ts.values()), "roles")
