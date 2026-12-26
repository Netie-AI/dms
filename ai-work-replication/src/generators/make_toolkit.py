#!/usr/bin/env python3
"""AI 作业复制工具包.xlsx: daily work log -> scenario scoring -> skill cards -> agents -> results."""
import sys
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.formatting.rule import FormulaRule
from openpyxl.worksheet.datavalidation import DataValidation

YH = "Microsoft YaHei"; NAVY = "1F3864"; LIGHT = "EEF2F8"; INPUT = "FFF9E6"
THIN = Side(style="thin", color="BFBFBF"); BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
N = 300  # empty rows prepared per input sheet
F = lambda size=10, bold=False, color=None: Font(name=YH, size=size, bold=bold, color=color)
fill = lambda c: PatternFill("solid", fgColor=c)
WRAP = Alignment(wrap_text=True, vertical="top")

wb = openpyxl.Workbook()

# ---------- 字典 (dropdown lists) ----------
DICT = {
    "角色": ["FAE", "项目经理 / PCM", "交付工程师", "售前 / 解决方案", "网优 / 运维", "财经 / PFC", "供应链", "其他"],
    "作业类别": ["报告 / 文档", "数据整理 / 报表", "客户沟通", "方案编写", "工勘 / 现场", "环境部署", "问题定位", "会议", "流程 / 审批", "学习 / 考试", "其他"],
    "频率": ["每天", "每周", "每月", "不定期"],
    "可AI化": ["L0 必须人工", "L1 AI 辅助", "L2 AI 做人审", "L3 AI 自动闭环"],
    "替代率": [0, 0.2, 0.6, 0.9],
    "状态": ["未开始", "进行中", "已完成", "待确认", "暂停"],
    "接入方式": ["系统直连 API", "定时邮件 / 公共邮箱", "手工导出上传", "平台知识库", "录屏讲解转 SOP"],
    "数据密级": ["公开", "内部公开", "秘密", "机密（不接入 AI）"],
    "资源类型": ["模型 API Key", "算力配额", "系统账号 / 权限", "知识库空间", "插件 / 工具", "存储", "其他"],
    "是否": ["是", "否"],
}
dct = wb.active; dct.title = "字典"
for ci, (k, vals) in enumerate(DICT.items(), 1):
    c = dct.cell(1, ci, k); c.font = F(10, True, "FFFFFF"); c.fill = fill(NAVY)
    dct.column_dimensions[c.column_letter].width = 18
    for ri, v in enumerate(vals, 2): dct.cell(ri, ci, v).font = F()
dct.cell(1, len(DICT) + 2, "说明").font = F(10, True)
dct.cell(2, len(DICT) + 2, "替代率是 L0 到 L3 对应的假设值，可按实际测量修改。下拉选项改这里即可。").font = F(9, color="595959")
def ref(key):
    col = openpyxl.utils.get_column_letter(list(DICT).index(key) + 1)
    return f"字典!${col}$2:${col}${len(DICT[key]) + 1}"

# ---------- helpers ----------
def sheet(name, headers, widths, rows=(), header_row=1, n=N, input_cols=()):
    ws = wb.create_sheet(name)
    for i, (h, w) in enumerate(zip(headers, widths), 1):
        c = ws.cell(header_row, i, h); c.font = F(10, True, "FFFFFF"); c.fill = fill(NAVY); c.border = BOX
        c.alignment = Alignment(wrap_text=True, vertical="center"); ws.column_dimensions[c.column_letter].width = w
    ws.row_dimensions[header_row].height = 32
    first = header_row + 1; last = header_row + n
    for ri, row in enumerate(rows, first):
        for ci, v in enumerate(row, 1):
            if v is not None: ws.cell(ri, ci, v)
    for r in range(first, last + 1):
        for ci in range(1, len(headers) + 1):
            c = ws.cell(r, ci); c.font = F(); c.alignment = WRAP; c.border = BOX
    end = openpyxl.utils.get_column_letter(len(headers))
    ws.conditional_formatting.add(f"A{first}:{end}{last}", FormulaRule(formula=["MOD(ROW(),2)=1"], fill=fill(LIGHT)))
    ws.freeze_panes = ws.cell(first, 1).coordinate
    ws.auto_filter.ref = f"A{header_row}:{end}{last}"
    ws.page_setup.orientation = "landscape"; ws.page_setup.paperSize = 9
    ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    return ws, first, last

def dv(ws, key, col, first, last):
    v = DataValidation(type="list", formula1=f"={ref(key)}", allow_blank=True); ws.add_data_validation(v)
    v.add(f"{col}{first}:{col}{last}")

def status_colors(ws, col, first, last):
    rng = f"{col}{first}:{col}{last}"
    for words, bg, fg in ((("进行中", "待确认", "暂停"), "FFEB9C", "9C5700"), (("未开始",), "FFC7CE", "9C0006"), (("已完成", "已批准", "是"), "C6EFCE", "006100")):
        cond = "OR(" + ",".join(f'ISNUMBER(SEARCH("{w}",{col}{first}))' for w in words) + ")"
        ws.conditional_formatting.add(rng, FormulaRule(formula=[cond], fill=fill(bg), font=Font(name=YH, bold=True, color=fg), stopIfTrue=True))

# ---------- 说明 ----------
guide = wb.create_sheet("说明", 0); guide.sheet_view.showGridLines = False
guide.column_dimensions["A"].width = 4; guide.column_dimensions["B"].width = 22; guide.column_dimensions["C"].width = 90
guide["B1"] = "AI 作业复制工具包（参考南非 MTN 方法）"; guide["B1"].font = F(16, True, NAVY)
guide["B2"] = "目标：先把作业数据化，再挑高耗时场景写成 skill，最后按人组装 agent，并用数据证明节省了多少时间。"; guide["B2"].font = F(10, color="595959")
steps = [
    ("第 1 步 记录", "每日作业记录", "每人每天下班前花 3 分钟，填当天做过的作业（开始、结束时间会自动算耗时）。坚持 4 周。黄色列必填。"),
    ("第 2 步 汇总", "作业汇总", "自动按人、按类别统计耗时，不用填。把人员名单填到 A 列即可。"),
    ("第 3 步 评分", "场景评分", "把高耗时作业列进来，打 3 个分（数据可获取、逻辑清晰、出错风险），自动算优先级和可释放工时。"),
    ("第 4 步 写 skill", "Skill需求卡 / Skill迭代日志", "同类角色坐下来讨论逻辑，填需求卡，再写成 skill。每改一版记一行，好用的 skill 一般 50 版以上。"),
    ("第 5 步 接数据", "数据源接入清单 / 资源申请清单", "列出 skill 要用的系统和资源，逐项申请权限、API Key、算力。机密数据不接入 AI。"),
    ("第 6 步 组 agent", "人员与Agent", "每人一个个人 agent，由共享 skill（约 80% 通用）加个人适配组成。"),
    ("第 7 步 看成效", "成效追踪", "记录使用前后的耗时和抽检结果。样本量少于 300 时，不写 100% 准确。"),
    ("录屏授权", "录屏授权登记", "只录本人同意、信息安全批准范围内的作业；可随时撤回。"),
]
r = 4
for a, b, c in [("步骤", "对应工作表", "怎么做")] + steps:
    for ci, v in enumerate((a, b, c), 2):
        x = guide.cell(r, ci, v); x.border = BOX; x.alignment = WRAP
        x.font = F(10, True, "FFFFFF") if r == 4 else F(10, ci == 2)
        if r == 4: x.fill = fill(NAVY)
    guide.row_dimensions[r].height = 22 if r == 4 else 34; r += 1
guide.cell(r + 1, 2, "颜色说明").font = F(10, True)
guide.cell(r + 2, 2, "黄色列").fill = fill(INPUT); guide.cell(r + 2, 3, "需要手填。其他列多为公式或下拉，不要改公式。").font = F()
guide.cell(r + 3, 2, "可AI化等级").font = F(10, True)
guide.cell(r + 3, 3, "L0 必须人工 · L1 AI 辅助（人做，AI 帮忙）· L2 AI 做人审（AI 做，人检查）· L3 AI 自动闭环（结果自动回写系统，人抽检）").font = F()
guide.cell(r + 4, 2, "版本").font = F(10, True); guide.cell(r + 4, 3, "v1.0 · 2026-12-02 · 余建宏").font = F(10, color="595959")

# ---------- 每日作业记录 ----------
hdr = ["日期", "姓名", "角色", "作业名称（用固定叫法）", "作业类别", "开始", "结束", "耗时(分钟)", "用到的系统 / 工具", "输入（拿到什么）", "输出物（交出什么）", "频率", "最费时的一步", "可AI化(自评)", "备注"]
wid = [11, 10, 14, 26, 14, 8, 8, 9, 20, 22, 22, 9, 26, 15, 18]
ex = [["2026-12-02", "余建宏", "FAE", "写工勘报告", "报告 / 文档", "09:30", "11:00", None, "WeLink, Excel", "现场照片、机房图纸", "工勘报告 Word", "每周", "整理照片和填表", "L2 AI 做人审", "示例行，可删"],
      ["2026-12-02", "余建宏", "FAE", "客户环境部署问题排查", "问题定位", "14:00", "15:30", None, "vllm-ascend, 日志", "客户报错截图", "排查结论", "不定期", "翻日志找根因", "L1 AI 辅助", "示例行，可删"]]
log, f0, l0 = sheet("每日作业记录", hdr, wid, ex, input_cols=())
for r in range(f0, l0 + 1):
    log[f"A{r}"].number_format = "yyyy-mm-dd"
    for col in "FG": log[f"{col}{r}"].number_format = "hh:mm"
    log[f"H{r}"] = f'=IF(OR(F{r}="",G{r}=""),"",ROUND(MOD(G{r}-F{r},1)*1440,0))'
    for col in "ABDFG": log[f"{col}{r}"].fill = fill(INPUT)
from datetime import date, time
for i, e in enumerate(ex):  # store example dates/times as real values
    rr = f0 + i; y, m, d = map(int, e[0].split("-")); log[f"A{rr}"] = date(y, m, d)
    for col, t in (("F", e[5]), ("G", e[6])): hh, mm = map(int, t.split(":")); log[f"{col}{rr}"] = time(hh, mm)
dv(log, "角色", "C", f0, l0); dv(log, "作业类别", "E", f0, l0); dv(log, "频率", "L", f0, l0); dv(log, "可AI化", "N", f0, l0)
LOG = f"每日作业记录!$H${f0}:$H${l0}"; LOG_NAME = f"每日作业记录!$B${f0}:$B${l0}"
LOG_TASK = f"每日作业记录!$D${f0}:$D${l0}"; LOG_CAT = f"每日作业记录!$E${f0}:$E${l0}"

# ---------- 作业汇总 (person x category) ----------
cats = DICT["作业类别"]
summ, f1, l1 = sheet("作业汇总", ["姓名"] + cats + ["合计(小时)", "记录天数"], [12] + [10] * len(cats) + [11, 10], [["余建宏"]], n=40)
for r in range(f1, l1 + 1):
    summ[f"A{r}"].fill = fill(INPUT)
    for ci, cat in enumerate(cats, 2):
        col = openpyxl.utils.get_column_letter(ci)
        summ[f"{col}{r}"] = f'=IF($A{r}="","",ROUND(SUMIFS({LOG},{LOG_NAME},$A{r},{LOG_CAT},{col}${f1 - 1})/60,1))'
    tc = openpyxl.utils.get_column_letter(len(cats) + 2); dc = openpyxl.utils.get_column_letter(len(cats) + 3)
    summ[f"{tc}{r}"] = f'=IF($A{r}="","",ROUND(SUMIFS({LOG},{LOG_NAME},$A{r})/60,1))'
    summ[f"{dc}{r}"] = (f'=IF($A{r}="","",SUMPRODUCT((每日作业记录!$B${f0}:$B${l0}=$A{r})*(每日作业记录!$A${f0}:$A${l0}<>"")'
                        f'/COUNTIFS(每日作业记录!$B${f0}:$B${l0},每日作业记录!$B${f0}:$B${l0}&"",每日作业记录!$A${f0}:$A${l0},每日作业记录!$A${f0}:$A${l0}&"")))')

# ---------- 场景评分 ----------
sc_hdr = ["作业名称（与记录表一致）", "角色", "记录总分钟", "记录次数", "每周小时/人", "涉及人数", "数据可获取 1-5", "逻辑清晰 1-5", "出错风险 1-5（高=危险）",
          "目标可AI化", "优先级分", "排名", "预计可释放 小时/周", "业务负责人", "状态"]
sc_w = [26, 14, 10, 9, 10, 9, 10, 10, 12, 15, 9, 7, 12, 12, 10]
sc, f2, l2 = sheet("场景评分", sc_hdr, sc_w, [], header_row=3, n=60)
sc["A1"] = "记录周数"; sc["A1"].font = F(10, True); sc["B1"] = 4; sc["B1"].fill = fill(INPUT); sc["B1"].font = F(10, True)
sc["C1"] = "← 每日作业记录覆盖了几周，用来把总分钟换算成每周小时"; sc["C1"].font = F(9, color="595959")
sc[f"A{f2}"] = "写工勘报告"; sc[f"B{f2}"] = "FAE"; sc[f"F{f2}"] = 3; sc[f"G{f2}"] = 4; sc[f"H{f2}"] = 3; sc[f"I{f2}"] = 2; sc[f"J{f2}"] = "L2 AI 做人审"; sc[f"N{f2}"] = "余建宏"; sc[f"O{f2}"] = "未开始"
for r in range(f2, l2 + 1):
    sc[f"C{r}"] = f'=IF(A{r}="","",SUMIFS({LOG},{LOG_TASK},A{r}))'
    sc[f"D{r}"] = f'=IF(A{r}="","",COUNTIFS({LOG_TASK},A{r}))'
    sc[f"E{r}"] = f'=IF(OR(A{r}="",F{r}="",F{r}=0),"",ROUND(C{r}/60/$B$1/F{r},1))'
    sc[f"K{r}"] = f'=IF(OR(E{r}="",G{r}="",H{r}="",I{r}=""),"",ROUND(E{r}*F{r}*(G{r}+H{r})/10*(6-I{r})/5,1))'
    sc[f"L{r}"] = f'=IF(K{r}="","",RANK(K{r},$K${f2}:$K${l2}))'
    sc[f"M{r}"] = f'=IF(OR(E{r}="",J{r}=""),"",ROUND(E{r}*F{r}*INDEX({ref("替代率")},MATCH(J{r},{ref("可AI化")},0)),1))'
    for col in "ABFGHIJN": sc[f"{col}{r}"].fill = fill(INPUT)
for col in "GHI":
    v = DataValidation(type="whole", operator="between", formula1="1", formula2="5", allow_blank=True); sc.add_data_validation(v); v.add(f"{col}{f2}:{col}{l2}")
dv(sc, "角色", "B", f2, l2); dv(sc, "可AI化", "J", f2, l2); dv(sc, "状态", "O", f2, l2); status_colors(sc, "O", f2, l2)

# ---------- Skill需求卡 ----------
sk, f3, l3 = sheet("Skill需求卡", ["Skill ID", "场景（来自场景评分）", "触发方式", "输入", "处理逻辑（按步骤写）", "输出", "数据源", "知识库", "结果写回哪里", "验收标准", "业务负责人", "验证人", "状态"],
                   [9, 22, 12, 22, 44, 22, 18, 16, 16, 26, 11, 11, 10],
                   [["SK-001", "写工勘报告", "手动", "现场照片、机房图纸、勘测表", "1. 按机房区域整理照片\n2. 对照勘测表逐项填写\n3. 标出不满足项和风险\n4. 按模板生成报告", "工勘报告 Word 初稿", "手工上传", "工勘规范（待确认）", "无，人工审核后发出", "10 份历史报告对比，关键项无遗漏", "余建宏", "待确认", "未开始"]], n=80)
dv(sk, "状态", "M", f3, l3); status_colors(sk, "M", f3, l3)

# ---------- Skill迭代日志 ----------
it, f4, l4 = sheet("Skill迭代日志", ["Skill ID", "版本", "日期", "发现的问题", "修改内容", "验证结果", "修改人"], [9, 7, 11, 36, 36, 24, 10], [], n=N)
for r in range(f4, l4 + 1): it[f"C{r}"].number_format = "yyyy-mm-dd"

# ---------- 数据源接入清单 ----------
ds, f5, l5 = sheet("数据源接入清单", ["系统 / 来源", "数据内容", "接入方式", "更新频率", "数据密级", "哪些 skill 用", "权限负责人", "申请状态", "备注"],
                   [18, 26, 18, 10, 14, 16, 12, 10, 30],
                   [["邮件 / WeLink", "日报、周报、客户来往", "手工导出上传", "每天", "内部公开", "", "", "待确认", "先手工，验证有用再申请直连"],
                    ["ISDP", "交付项目进展", "系统直连 API", "每天", "内部公开", "", "", "待确认", "名称和接口待确认"],
                    ["平台知识库（GTS / VEDA 等）", "产品文档、规范", "平台知识库", "每周", "内部公开", "", "", "待确认", "向南非确认他们用哪个"],
                    ["工勘资料", "照片、图纸、勘测表", "手工导出上传", "按项目", "秘密", "SK-001", "", "待确认", "客户数据先确认能否出局"],
                    ["录屏讲解", "作业操作步骤", "录屏讲解转 SOP", "一次性", "内部公开", "", "", "待确认", "需本人授权"]], n=60)
dv(ds, "接入方式", "C", f5, l5); dv(ds, "频率", "D", f5, l5); dv(ds, "数据密级", "E", f5, l5); dv(ds, "状态", "H", f5, l5); status_colors(ds, "H", f5, l5)

# ---------- 资源申请清单 ----------
rs, f6, l6 = sheet("资源申请清单", ["资源", "类型", "用途", "规模 / 数量", "申请人", "审批人", "申请日期", "需要日期", "状态", "剩余天数"],
                   [24, 14, 30, 14, 10, 12, 11, 11, 10, 9],
                   [["内网大模型 API Key（DeepSeek / 千问）", "模型 API Key", "agent 调用模型", "按 token 配额", "余建宏", "待确认", None, None, "未开始", None],
                    ["算力配额（AI PDU 或本地昇腾）", "算力配额", "批量处理和定时任务", "待确认", "余建宏", "待确认", None, None, "未开始", None],
                    ["agent 平台账号与空间", "系统账号 / 权限", "创建和发布 agent", "团队空间 1 个", "余建宏", "待确认", None, None, "未开始", None],
                    ["知识库空间", "知识库空间", "存放规范和 SOP", "待确认", "余建宏", "待确认", None, None, "未开始", None],
                    ["公共邮箱", "系统账号 / 权限", "接收系统定时导出的数据", "1 个", "余建宏", "待确认", None, None, "未开始", None]], n=60)
for r in range(f6, l6 + 1):
    for col in "GH": rs[f"{col}{r}"].number_format = "yyyy-mm-dd"
    rs[f"J{r}"] = f'=IF(OR(I{r}="已完成",NOT(ISNUMBER(H{r}))),"",H{r}-TODAY())'
dv(rs, "资源类型", "B", f6, l6); dv(rs, "状态", "I", f6, l6); status_colors(rs, "I", f6, l6)

# ---------- 人员与Agent ----------
ag, f7, l7 = sheet("人员与Agent", ["姓名", "工号", "角色", "个人 agent 名称", "共享 skill（逗号分隔）", "个人适配说明", "可用知识库", "数据权限", "录屏已授权", "近 4 周记录(小时)", "状态"],
                   [10, 11, 14, 18, 26, 26, 16, 18, 10, 12, 10],
                   [["余建宏", "01000354", "FAE", "FAE-余建宏", "SK-001", "报告用新加坡代表处模板", "工勘规范", "工勘资料", "否", None, "进行中"]], n=60)
for r in range(f7, l7 + 1):
    ag[f"J{r}"] = f'=IF(A{r}="","",ROUND(SUMIFS({LOG},{LOG_NAME},A{r})/60,1))'
dv(ag, "角色", "C", f7, l7); dv(ag, "是否", "I", f7, l7); dv(ag, "状态", "K", f7, l7); status_colors(ag, "K", f7, l7)

# ---------- 成效追踪 ----------
rt, f8, l8 = sheet("成效追踪", ["Skill ID", "场景", "使用前(分钟/次)", "使用后(分钟/次)", "每周次数", "节省(小时/周)", "抽检通过数", "抽检样本数", "通过率", "使用人数", "备注"],
                   [9, 22, 12, 12, 9, 11, 10, 10, 10, 9, 34], [], n=80)
for r in range(f8, l8 + 1):
    rt[f"F{r}"] = f'=IF(OR(C{r}="",D{r}="",E{r}=""),"",ROUND((C{r}-D{r})*E{r}/60,1))'
    rt[f"I{r}"] = f'=IF(OR(G{r}="",H{r}="",H{r}=0),"",IF(AND(G{r}=H{r},H{r}<300),"样本<300，不写100%",TEXT(G{r}/H{r},"0%")))'
total_r = l8 + 2
rt[f"E{total_r}"] = "合计"; rt[f"E{total_r}"].font = F(10, True)
rt[f"F{total_r}"] = f"=SUM(F{f8}:F{l8})"; rt[f"F{total_r}"].font = F(10, True)

# ---------- 录屏授权登记 ----------
ca, f9, l9 = sheet("录屏授权登记", ["姓名", "工号", "授权范围（哪些作业）", "方式", "授权日期", "到期日", "撤回日期", "信息安全审批编号", "状态"],
                   [10, 11, 34, 20, 11, 11, 11, 16, 10], [], n=60)
for r in range(f9, l9 + 1):
    for col in "EFG": ca[f"{col}{r}"].number_format = "yyyy-mm-dd"
dv(ca, "状态", "I", f9, l9); status_colors(ca, "I", f9, l9)

# order: 说明 first, 字典 last
wb.move_sheet("字典", offset=len(wb.sheetnames) - 1 - wb.sheetnames.index("字典"))
wb.active = 0
wb.save(sys.argv[1]); print("saved", sys.argv[1])
