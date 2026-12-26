#!/usr/bin/env python3
"""每个交付角色一个作业梳理包（xlsx），加一个团队总表。用法：python make_rolepacks.py OUT_DIR"""
import sys
from pathlib import Path
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.formatting.rule import FormulaRule
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.utils import get_column_letter as L
from roles import ROLES, COMMON_TOOLS

YH = "Microsoft YaHei"; NAVY = "1F3864"; LIGHT = "EEF2F8"; INPUT = "FFF9E6"
THIN = Side(style="thin", color="BFBFBF"); BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
F = lambda size=10, bold=False, color=None, u=None: Font(name=YH, size=size, bold=bold, color=color, underline=u)
fill = lambda c: PatternFill("solid", fgColor=c)
WRAP = Alignment(wrap_text=True, vertical="top")
DICT = {"类别": ["报告 / 文档", "数据整理 / 报表", "客户沟通", "方案编写", "工勘 / 现场", "环境部署", "问题定位", "会议", "流程 / 审批", "学习 / 考试", "其他"],
        "频率": ["每天", "每周", "每月", "每季", "不定期"],
        "可AI化": ["L0 必须人工", "L1 AI 辅助", "L2 AI 做人审", "L3 AI 自动闭环"],
        "资料类型": ["胶片", "指导书 / SOP", "模板", "案例 / 复盘", "规范 / 标准", "其他"],
        "密级": ["公开", "内部公开", "秘密", "机密"],
        "是否": ["能", "不能", "待确认"]}
DEFAULT_LINK = "https://待确认-统一投放位置（以后改成3MS知识库链接）"

def grid(ws, row, headers, widths, n, first_data=None):
    for i, (h, w) in enumerate(zip(headers, widths), 1):
        c = ws.cell(row, i, h); c.font = F(10, True, "FFFFFF"); c.fill = fill(NAVY); c.border = BOX
        c.alignment = Alignment(wrap_text=True, vertical="center"); ws.column_dimensions[L(i)].width = w
    ws.row_dimensions[row].height = 32
    a, b = row + 1, row + n
    for r in range(a, b + 1):
        for ci in range(1, len(headers) + 1):
            c = ws.cell(r, ci); c.font = F(); c.alignment = WRAP; c.border = BOX
    ws.conditional_formatting.add(f"A{a}:{L(len(headers))}{b}", FormulaRule(formula=["MOD(ROW(),2)=1"], fill=fill(LIGHT)))
    ws.freeze_panes = f"A{a}"; ws.auto_filter.ref = f"A{row}:{L(len(headers))}{b}"
    ws.page_setup.orientation = "landscape"; ws.page_setup.paperSize = 9
    ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    return a, b

def dv_list(ws, formula, rng, strict=True):
    v = DataValidation(type="list", formula1=formula, allow_blank=True, showErrorMessage=strict); ws.add_data_validation(v); v.add(rng)

def dict_sheet(wb):
    d = wb.create_sheet("字典"); refs = {}
    for ci, (k, vals) in enumerate(DICT.items(), 1):
        c = d.cell(1, ci, k); c.font = F(10, True, "FFFFFF"); c.fill = fill(NAVY); d.column_dimensions[L(ci)].width = 16
        for ri, v in enumerate(vals, 2): d.cell(ri, ci, v).font = F()
        refs[k] = f"=字典!${L(ci)}$2:${L(ci)}${len(vals) + 1}"
    return refs

def quadrant_colors(ws, col, a, b):
    for word, bg, fg in (("低垂", "C6EFCE", "006100"), ("高挂", "FFEB9C", "9C5700"), ("顺手", "DAE9F7", "1F3864"), ("暂不", "EDEDED", "595959")):
        ws.conditional_formatting.add(f"{col}{a}:{col}{b}", FormulaRule(formula=[f'ISNUMBER(SEARCH("{word}",{col}{a}))'], fill=fill(bg), font=Font(name=YH, bold=True, color=fg), stopIfTrue=True))

def role_pack(code, role, line, tasks, tools, out):
    wb = openpyxl.Workbook(); g = wb.active; g.title = "说明"; g.sheet_view.showGridLines = False
    refs = dict_sheet(wb)
    g.column_dimensions["A"].width = 3; g.column_dimensions["B"].width = 20; g.column_dimensions["C"].width = 86
    g["B1"] = f"{role} 作业梳理包"; g["B1"].font = F(16, True, NAVY)
    g["B2"] = f"主线：{line} · 新加坡交付与服务 · AI 作业复制试点 v1.0（预置内容是初稿，请本角色确认、修改、补充）"; g["B2"].font = F(10, color="595959")
    g["B4"] = "资料投放位置"; g["B4"].font = F(11, True)
    g["C4"] = DEFAULT_LINK; g["C4"].fill = fill(INPUT); g["C4"].font = F(10)
    g["B5"] = "点这里打开"; g["B5"].font = F(10, True)
    g["C5"] = '=HYPERLINK(C4,"打开投放位置（链接以后统一换成 3MS 知识库，只改上面黄色格子）")'; g["C5"].font = F(10, color="0563C1", u="single")
    steps = [("第 1 步（10 分钟）", "打开「作业清单」，确认预置作业：不对就改，没有就删，漏了就加。填每次耗时和每月次数，每月小时自动算。"),
             ("第 2 步（10 分钟）", "打开「工具清单」，补上你用的系统和链接，写清楚能不能导出数据。"),
             ("第 3 步（随时）", "把你常用的胶片、指导书、模板、案例放到上面的投放位置，再在「资料投放」登记一行。机密资料不要放。"),
             ("第 4 步（每天 3 分钟，4 周）", "在「每日作业记录」填当天做的作业，作业名称从下拉选，保证名字统一。"),
             ("第 5 步（评审会上）", "大家一起给每个作业打难度分（1 到 5），自动分出：低垂果实（先做）、高挂果实（排期攻坚）、顺手做、暂不做。")]
    r = 7
    for a, b in [("步骤", "怎么做")] + steps:
        for ci, v in ((2, a), (3, b)):
            c = g.cell(r, ci, v); c.border = BOX; c.alignment = WRAP
            c.font = F(10, True, "FFFFFF") if r == 7 else F(10, ci == 2)
            if r == 7: c.fill = fill(NAVY)
        g.row_dimensions[r].height = 22 if r == 7 else 36; r += 1
    notes = ["价值分：按每月小时自动算（≥20 小时=5，≥10=4，≥5=3，≥2=2，其余=1）。难度分：数据难拿、逻辑复杂、出错代价大，越难分越高。",
             "低垂果实 = 价值 ≥3 且难度 ≤2；高挂果实 = 价值 ≥3 且难度 ≥3；顺手做 = 价值 ≤2 且难度 ≤2；其余暂不做。",
             "可AI化：L0 必须人工 · L1 AI 辅助 · L2 AI 做人审 · L3 AI 自动闭环。只是初判，评审会上再定。"]
    for n in notes: g.cell(r + 1, 2, "说明").font = F(10, True); c = g.cell(r + 1, 3, n); c.font = F(9, color="595959"); c.alignment = WRAP; g.row_dimensions[r + 1].height = 30; r += 1

    # 作业清单
    ws = wb.create_sheet("作业清单", 1)
    hdr = ["#", "作业名称", "类别", "频率", "每次耗时(分钟)", "每月次数", "每月小时", "用到的工具", "输入（拿到什么）", "输出物（交出什么）", "最费时的一步",
           "初判可AI化", "价值(自动)", "难度 1-5", "象限(自动)", "实测小时(来自记录)", "确认人", "备注"]
    wid = [5, 24, 14, 8, 10, 8, 9, 18, 20, 20, 22, 14, 8, 8, 16, 11, 9, 18]
    a, b = grid(ws, 1, hdr, wid, 40)
    for i, t in enumerate(tasks):
        rr = a + i; name, cat, freq, mins, times, lvl = t
        for col, v in zip("BCDEFL", (name, cat, freq, mins, times, lvl)): ws[f"{col}{rr}"] = v
        ws[f"R{rr}"] = "预置，请确认或删除"
    for rr in range(a, b + 1):
        ws[f"A{rr}"] = f'=IF(B{rr}="","",ROW()-1)'
        ws[f"G{rr}"] = f'=IF(OR(E{rr}="",F{rr}=""),"",ROUND(E{rr}*F{rr}/60,1))'
        ws[f"M{rr}"] = f'=IF(G{rr}="","",IF(G{rr}>=20,5,IF(G{rr}>=10,4,IF(G{rr}>=5,3,IF(G{rr}>=2,2,1)))))'
        ws[f"O{rr}"] = (f'=IF(OR(M{rr}="",N{rr}=""),"",IF(AND(M{rr}>=3,N{rr}<=2),"低垂果实（先做）",IF(M{rr}>=3,"高挂果实（排期攻坚）",'
                        f'IF(N{rr}<=2,"顺手做","暂不做"))))')
        ws[f"P{rr}"] = f'=IF(B{rr}="","",ROUND(SUMIFS(每日作业记录!$F$2:$F$301,每日作业记录!$C$2:$C$301,B{rr})/60,1))'
        for col in "BEFHIJKN": ws[f"{col}{rr}"].fill = fill(INPUT)
    dv_list(ws, refs["类别"], f"C{a}:C{b}"); dv_list(ws, refs["频率"], f"D{a}:D{b}"); dv_list(ws, refs["可AI化"], f"L{a}:L{b}")
    v = DataValidation(type="whole", operator="between", formula1="1", formula2="5", allow_blank=True); ws.add_data_validation(v); v.add(f"N{a}:N{b}")
    quadrant_colors(ws, "O", a, b)
    TASKS = f"=作业清单!$B${a}:$B${b}"

    # 工具清单
    tl = wb.create_sheet("工具清单", 2)
    a2, b2 = grid(tl, 1, ["工具 / 系统", "链接", "用途", "能导出数据吗", "有 API 吗", "账号负责人", "备注"], [26, 30, 26, 11, 10, 11, 22], 30)
    rows = COMMON_TOOLS + [[t, "", "本角色专用", "待确认", "待确认"] for t in tools]
    for i, row in enumerate(rows):
        for ci, val in enumerate(row, 1): tl.cell(a2 + i, ci, val)
    for rr in range(a2, b2 + 1): tl[f"B{rr}"].fill = fill(INPUT)
    dv_list(tl, refs["是否"], f"D{a2}:E{b2}")

    # 资料投放
    zl = wb.create_sheet("资料投放", 3)
    zl["A1"] = "统一投放位置"; zl["A1"].font = F(10, True)
    zl["B1"] = "=说明!C4"; zl["B1"].font = F(10, color="0563C1")
    a3, b3 = grid(zl, 3, ["资料名称", "类型", "对应作业", "存放链接", "上传人", "日期", "密级", "可给 AI 用(自动)"], [28, 14, 24, 32, 10, 11, 10, 12], 100)
    for rr in range(a3, b3 + 1):
        zl[f"F{rr}"].number_format = "yyyy-mm-dd"
        zl[f"H{rr}"] = f'=IF(G{rr}="","",IF(G{rr}="机密","否（不进 AI）","可以"))'
        for col in "ADE": zl[f"{col}{rr}"].fill = fill(INPUT)
    dv_list(zl, refs["资料类型"], f"B{a3}:B{b3}"); dv_list(zl, TASKS, f"C{a3}:C{b3}", strict=False); dv_list(zl, refs["密级"], f"G{a3}:G{b3}")

    # 每日作业记录
    lg = wb.create_sheet("每日作业记录", 4)
    a4, b4 = grid(lg, 1, ["日期", "姓名", "作业名称（从下拉选）", "开始", "结束", "耗时(分钟)", "最费时的一步", "如果有助手，最想交给它哪一步", "备注"],
                  [11, 10, 26, 8, 8, 9, 26, 28, 18], 300)
    for rr in range(a4, b4 + 1):
        lg[f"A{rr}"].number_format = "yyyy-mm-dd"
        for col in "DE": lg[f"{col}{rr}"].number_format = "hh:mm"
        lg[f"F{rr}"] = f'=IF(OR(D{rr}="",E{rr}=""),"",ROUND(MOD(E{rr}-D{rr},1)*1440,0))'
        for col in "ABCDE": lg[f"{col}{rr}"].fill = fill(INPUT)
    dv_list(lg, TASKS, f"C{a4}:C{b4}", strict=False)

    wb.move_sheet("字典", offset=len(wb.sheetnames) - 1 - wb.sheetnames.index("字典")); wb.active = 0
    wb.save(out)

def master(out, files):
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "角色目录"
    a, b = grid(ws, 1, ["代号", "角色", "主线", "预置作业数", "预置作业（初稿）", "角色牵头人", "人数", "角色包文件", "资料投放位置", "状态"],
                [6, 26, 18, 9, 56, 11, 7, 30, 30, 10], len(ROLES))
    for i, (code, role, line, tasks, _t) in enumerate(ROLES):
        rr = a + i
        for col, v in zip("ABCDEH", (code, role, line, len(tasks), "；".join(t[0] for t in tasks), files[i])): ws[f"{col}{rr}"] = v
        ws[f"I{rr}"] = DEFAULT_LINK; ws[f"J{rr}"] = "未开始"
        for col in "FGI": ws[f"{col}{rr}"].fill = fill(INPUT)
        ws.row_dimensions[rr].height = 34

    fr = wb.create_sheet("果实汇总")
    fr["A1"] = "把各角色包「作业清单」评审后的行贴进来（只贴值）。团队每月小时 = 每月小时 × 人数。"; fr["A1"].font = F(9, color="595959")
    a2, b2 = grid(fr, 3, ["角色", "作业名称", "每月小时/人", "人数", "团队每月小时", "价值", "难度", "象限", "可AI化", "对应 skill ID", "负责人", "状态"],
                  [22, 26, 11, 7, 12, 7, 7, 16, 14, 11, 10, 10], 200)
    for rr in range(a2, b2 + 1):
        fr[f"E{rr}"] = f'=IF(OR(C{rr}="",D{rr}=""),"",ROUND(C{rr}*D{rr},1))'
        fr[f"H{rr}"] = (f'=IF(OR(F{rr}="",G{rr}=""),"",IF(AND(F{rr}>=3,G{rr}<=2),"低垂果实（先做）",IF(F{rr}>=3,"高挂果实（排期攻坚）",IF(G{rr}<=2,"顺手做","暂不做"))))')
    quadrant_colors(fr, "H", a2, b2)
    sm = b2 + 2
    for i, q in enumerate(["低垂果实（先做）", "高挂果实（排期攻坚）", "顺手做", "暂不做"]):
        fr.cell(sm + i, 7, q).font = F(10, True)
        fr.cell(sm + i, 8, f'=SUMIFS($E${a2}:$E${b2},$H${a2}:$H${b2},G{sm + i})').font = F(10, True)
    fr.cell(sm - 1, 8, "团队每月小时").font = F(9, color="595959")

    mt = wb.create_sheet("会议计划")
    a3, b3 = grid(mt, 1, ["#", "会议", "目的", "参加人", "时长", "输入", "输出", "日期", "状态"], [5, 18, 34, 22, 8, 26, 30, 11, 10], 12)
    meets = [["1", "角色启动会", "讲清目的，确认预置作业，补工具和资料", "同一角色全员", "30 分钟", "角色包", "确认后的作业清单、工具清单", "待确认", "未开始"],
             ["2", "低垂果实评审会", "按 4 周记录打难度分，选出每个角色 1 到 2 个先做的", "角色牵头人 + 余建宏", "60 分钟", "作业清单（含实测小时）", "果实汇总、首批 skill 名单", "待确认", "未开始"],
             ["3", "skill 共创会", "同类角色讨论逻辑，写需求卡", "同一角色 3 到 5 人", "90 分钟", "首批 skill 名单、录屏 SOP", "Skill 需求卡 v1", "待确认", "未开始"],
             ["4", "双周 skill 迭代会", "看问题、改一版、看抽检", "skill 负责人", "30 分钟", "迭代日志、运行日志", "新版本 skill", "每两周", "未开始"],
             ["5", "月度成效复盘", "看节省工时和抽检，决定扩展或停", "清涛总 + 角色牵头人", "45 分钟", "成效追踪", "下月计划", "每月", "未开始"]]
    for i, row in enumerate(meets):
        for ci, v in enumerate(row, 1): mt.cell(a3 + i, ci, v)

    ag = wb.create_sheet("Agent注册")
    a4, b4 = grid(ag, 1, ["Agent 名称", "类型", "服务角色", "使用的 skill", "知识库", "可在哪个频道", "可以交接给谁", "需要人审吗", "负责人", "状态"],
                  [20, 12, 18, 22, 18, 16, 22, 10, 10, 10], 60)
    for i, row in enumerate([["TD-工勘助手", "角色 agent", "TD 交付技术总监", "SK-001 工勘报告初稿", "工勘规范", "项目频道", "PM-计划助手", "是", "待确认", "未开始"],
                             ["PM-计划助手", "角色 agent", "PM 项目经理", "SK-002 计划与周报（待写）", "项目模板", "项目频道", "SPM-维护助手", "是", "待确认", "未开始"],
                             ["SPM-维护助手", "角色 agent", "SPM 服务项目经理", "SK-003 移交与 SLA（待写）", "服务合同", "项目频道", "（人工）", "是", "待确认", "未开始"],
                             ["知识助手", "知识 agent", "全员", "检索 3MS / 资料投放", "3MS（待确认）", "所有频道", "—", "否", "待确认", "未开始"],
                             ["协调员", "协调 agent", "全员", "拆任务、派给角色 agent", "无", "项目频道", "所有角色 agent", "是", "待确认", "未开始"]]):
        for ci, v in enumerate(row, 1): ag.cell(a4 + i, ci, v)

    ch = wb.create_sheet("协作链")
    a5, b5 = grid(ch, 1, ["链名", "步骤", "Agent", "Skill", "交出什么", "交给谁", "人审节点", "备注"], [16, 6, 16, 22, 26, 16, 10, 24], 40)
    for i, row in enumerate([["工勘到移交", 1, "TD-工勘助手", "SK-001", "工勘报告初稿", "PM-计划助手", "TD 确认", "Day1 起点"],
                             ["工勘到移交", 2, "PM-计划助手", "SK-002", "交付计划与风险清单", "SPM-维护助手", "PM 确认", ""],
                             ["工勘到移交", 3, "SPM-维护助手", "SK-003", "Day2 移交清单与 SLA 草案", "（人工）", "SPM 确认", "Day1 到 Day2 交接"]]):
        for ci, v in enumerate(row, 1): ch.cell(a5 + i, ci, v)
    wb.save(out)

if __name__ == "__main__":
    out = Path(sys.argv[1]); (out / "角色包").mkdir(parents=True, exist_ok=True); files = []
    for code, role, line, tasks, tools in ROLES:
        name = f"{code}_{role.split('（')[0].replace(' / ', '-').replace(' ', '')}_作业梳理包.xlsx"; files.append("角色包/" + name)
        role_pack(code, role, line, tasks, tools, out / "角色包" / name)
    master(out / "04_角色总表.xlsx", files); print("ok", len(files), "role packs")
