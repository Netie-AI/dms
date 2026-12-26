#!/usr/bin/env python3
"""作业活动自动记录器（Windows）：只记录"前台窗口 + 程序名 + 时间"，不截屏、不录键盘。
只在本人授权后运行，数据只存在本机，由本人决定是否交出。

用法：
  python window_logger.py run                 # 开始记录，Ctrl+C 停止
  python window_logger.py run --no-title      # 只记程序名，不记窗口标题（更保密）
  python window_logger.py summary 活动记录.csv  # 按天、按程序汇总分钟数
暂停：在同目录建一个名为 PAUSE 的空文件；删掉即恢复。
只用 Python 标准库，不需要安装任何包。
"""
import csv, ctypes, os, sys, time
from collections import defaultdict
from datetime import datetime

INTERVAL = 5          # 秒，每 5 秒看一次前台窗口
IDLE_LIMIT = 300      # 秒，5 分钟没有键鼠操作记为"离开"
OUT = "活动记录.csv"

def foreground(no_title):
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    hwnd = u.GetForegroundWindow()
    title = ""
    if not no_title:
        n = u.GetWindowTextLengthW(hwnd); buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, buf, n + 1); title = buf.value
    pid = ctypes.c_ulong(); u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    exe = ""
    if h:
        size = ctypes.c_ulong(1024); buf = ctypes.create_unicode_buffer(1024)
        if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)): exe = os.path.basename(buf.value)
        k.CloseHandle(h)
    return exe, title

def idle_seconds():
    class LII(ctypes.Structure): _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    lii = LII(); lii.cbSize = ctypes.sizeof(LII)
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii))
    return (ctypes.windll.kernel32.GetTickCount() - lii.dwTime) / 1000.0

def run(no_title):
    if os.name != "nt": sys.exit("只支持 Windows。")
    new = not os.path.exists(OUT)
    f = open(OUT, "a", newline="", encoding="utf-8-sig"); w = csv.writer(f)
    if new: w.writerow(["开始", "结束", "秒数", "程序", "窗口标题"])
    cur, start = None, datetime.now()
    print(f"记录中，写入 {os.path.abspath(OUT)}。Ctrl+C 停止；建 PAUSE 文件可暂停。")
    try:
        while True:
            now = datetime.now()
            if os.path.exists("PAUSE"): state = ("[暂停]", "")
            elif idle_seconds() > IDLE_LIMIT: state = ("[离开]", "")
            else: state = foreground(no_title)
            if state != cur:
                if cur: w.writerow([start.strftime("%Y-%m-%d %H:%M:%S"), now.strftime("%Y-%m-%d %H:%M:%S"), int((now - start).total_seconds()), *cur]); f.flush()
                cur, start = state, now
            time.sleep(INTERVAL)
    except KeyboardInterrupt:
        now = datetime.now()
        if cur: w.writerow([start.strftime("%Y-%m-%d %H:%M:%S"), now.strftime("%Y-%m-%d %H:%M:%S"), int((now - start).total_seconds()), *cur])
        f.close(); print("已停止。")

def summary(path):
    tot = defaultdict(float)
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            if row["程序"] in ("[暂停]", "[离开]"): continue
            tot[(row["开始"][:10], row["程序"])] += int(row["秒数"]) / 60
    print("日期,程序,分钟")
    for (d, exe), m in sorted(tot.items(), key=lambda x: (x[0][0], -x[1])): print(f"{d},{exe},{m:.0f}")

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "summary": summary(sys.argv[2] if len(sys.argv) > 2 else OUT)
    elif len(sys.argv) > 1 and sys.argv[1] == "run": run("--no-title" in sys.argv)
    else: print(__doc__)
