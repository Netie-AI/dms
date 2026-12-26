#!/usr/bin/env python3
"""录屏 → AI 能读的"作业时间线" → SOP 初稿 → SKILL 初稿。不需要视频大模型。

思路：视频模型贵、难、不稳定。我们把录屏拆成三种文字，再交给普通文本模型：
  1. 讲解声音 → 逐字稿（本地语音识别 SenseVoice）
  2. 画面变化时截图（每 2 秒取一帧，去掉和上一张一样的；屏幕文字相同的再合并）
  3. 截图上的文字 → OCR（本地 RapidOCR：窗口标题、菜单、字段名、报错信息）
把三者按时间对齐成「时间线.md」：第几秒、屏幕上是什么、他在讲什么。文本模型读时间线就能写出步骤。
如果内网有视觉模型（设置 VLM_MODEL），会额外让它描述每张截图里的操作。

用法：python recording_to_sop.py 录屏.mp4
输出：<名字>_时间线.md、<名字>_截图/、<名字>_SOP初稿.md、<名字>_SKILL初稿.md、<名字>_逐字稿.txt
环境变量（可选）：LLM_BASE_URL LLM_API_KEY LLM_MODEL；VLM_MODEL（视觉模型名，同一个接口）
依赖：ffmpeg；pip install sherpa-onnx numpy rapidocr_onnxruntime；语音模型见 README
"""
import base64, json, os, re, subprocess, sys, urllib.request, wave
from pathlib import Path

MODEL_DIR = Path(os.environ.get("ASR_MODEL_DIR", Path(__file__).parent / "models"))
SV = MODEL_DIR / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
SAMPLE = 2  # 秒：每 2 秒取一帧，再去掉看起来一样的帧（屏幕变化常常只有几个字，场景检测抓不到）

def to_wav(video, wav):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-ac", "1", "-ar", "16000", str(wav)], check=True, capture_output=True)

def keyframes(video, folder, scene=0.02):
    """每 SAMPLE 秒取一帧（画面明显变化时也取），再用缩略图比较去掉和上一张几乎一样的帧。"""
    folder.mkdir(exist_ok=True)
    vf = f"select='isnan(prev_selected_t)+gt(scene,{scene})+gte(t-prev_selected_t,{SAMPLE})',showinfo,scale=1280:-2"
    r = subprocess.run(["ffmpeg", "-y", "-i", str(video), "-vf", vf, "-vsync", "vfr", str(folder / "f%04d.jpg")], capture_output=True, text=True)
    times = [float(t) for t in re.findall(r"pts_time:([\d.]+)", r.stderr)]
    files = sorted(folder.glob("f*.jpg")); kept, last = [], None
    try:
        from PIL import Image, ImageChops
    except ImportError:
        Image = None
    def changed(a, b):  # 明显变化的像素数（缩略图 320x180）；光标闪烁约 20 个，改一个字约 100 个以上
        return ImageChops.difference(a, b).point(lambda v: 255 if v > 40 else 0).histogram()[255]
    for t, f in zip(times, files):
        if kept and t - kept[-1][0] < 1: f.unlink(); continue
        if Image:
            thumb = Image.open(f).convert("L").resize((320, 180))
            if last is not None and changed(thumb, last) < 40: f.unlink(); continue
            last = thumb
        kept.append((t, f))
    return kept

def transcribe(wav):
    import numpy as np, sherpa_onnx
    rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(model=str(SV / "model.int8.onnx"), tokens=str(SV / "tokens.txt"), language="zh", use_itn=True, num_threads=2)
    w = wave.open(str(wav)); x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    cfg = sherpa_onnx.VadModelConfig(); cfg.silero_vad.model = str(MODEL_DIR / "silero_vad.onnx")
    cfg.silero_vad.min_silence_duration = 0.3; cfg.silero_vad.max_speech_duration = 20; cfg.sample_rate = 16000
    vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=120); segs = []
    def drain():
        while not vad.empty():
            s = vad.front; st = rec.create_stream(); st.accept_waveform(16000, s.samples); rec.decode_stream(st)
            segs.append((s.start / 16000, st.result.text)); vad.pop()
    for i in range(0, len(x), 512): vad.accept_waveform(x[i:i + 512]); drain()
    vad.flush(); drain(); return segs

def ocr(files):
    from rapidocr_onnxruntime import RapidOCR
    eng = RapidOCR(); out = {}
    for f in files:
        res, _ = eng(str(f))
        out[f] = [t for _, t, conf in (res or []) if float(conf) > 0.6]
    return out

def chat(messages, model):
    base, key = os.environ.get("LLM_BASE_URL"), os.environ.get("LLM_API_KEY", "none")
    body = json.dumps({"model": model, "temperature": 0.2, "messages": messages}).encode()
    req = urllib.request.Request(base.rstrip("/") + "/chat/completions", body, {"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=300) as r: return json.load(r)["choices"][0]["message"]["content"]

def describe(f, model):
    img = base64.b64encode(f.read_bytes()).decode()
    return chat([{"role": "user", "content": [{"type": "text", "text": "这是工程师操作电脑的截图。用一句中文说明他正在哪个系统、做什么操作。看不清就说看不清。"},
                                              {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}}]}], model)

def mmss(t): t = int(t); return f"{t // 60:02d}:{t % 60:02d}"

SOP_PROMPT = """你是作业流程整理助手。下面是一段工程师边操作边讲解的录屏，已整理成时间线：
每个时间点有截图上的文字（OCR，可能有错）和他讲的话（语音识别，可能有错字）。
请写成 SOP，中文，格式：
# 作业名称
## 适用场景
## 输入（需要拿到什么）
## 步骤（编号；每步写：做什么、在哪个系统或页面、判断标准；注明对应时间点）
## 输出（交出什么）
## 容易出错的地方
## 可以交给 AI 的步骤（标 L1 AI 辅助 / L2 AI 做人审 / L3 AI 自动闭环）
## 待确认（看不清、听不清、时间线里没有的）
不要编造时间线里没有的内容。"""

SKILL_PROMPT = """把下面的 SOP 改写成 agent 用的 SKILL.md，按这个结构：
---
id: SK-待编号
name: <作业名称>
owner: 待确认
version: v1
level: <L1/L2/L3>
---
# <作业名称>
## 什么时候用
## 输入
## 步骤
## 输出
## 规则和判断标准
## 验收标准
## 不能做的事
只用 SOP 里有的内容，缺的写"待确认"。"""

def main(video):
    video = Path(video); stem = str(video.with_suffix("")); notes = []
    wav = Path(stem + "_audio.wav")
    try: to_wav(video, wav); speech = transcribe(wav)
    except Exception as e: speech = []; notes.append(f"没有得到讲解文字（视频可能没有声音，或语音模型未安装）：{str(e)[:120]}")
    wav.unlink(missing_ok=True)
    Path(stem + "_逐字稿.txt").write_text("\n".join(f"[{mmss(t)}] {s}" for t, s in speech), encoding="utf-8")
    frames = keyframes(video, Path(stem + "_截图"))
    try: texts = ocr([f for _, f in frames])
    except Exception as e: texts = {}; notes.append(f"OCR 没有运行：{e}")
    if texts:  # 屏幕文字和上一张完全一样的截图合并掉（光标闪烁、轻微滚动）
        kept = []
        for t, f in frames:
            if kept and texts.get(f) and texts.get(f) == texts.get(kept[-1][1]): f.unlink(); continue
            kept.append((t, f))
        frames = kept
    vlm = os.environ.get("VLM_MODEL") if os.environ.get("LLM_BASE_URL") else None
    lines = [f"# 作业时间线：{video.name}", f"截图 {len(frames)} 张，讲解 {len(speech)} 段。" + ("".join(f"\n> 注意：{n}" for n in notes))]
    for i, (t, f) in enumerate(frames):
        t_next = frames[i + 1][0] if i + 1 < len(frames) else 1e9
        said = " ".join(s for st, s in speech if t - 0.5 <= st < t_next)
        lines.append(f"\n## {mmss(t)}  ![]({Path(f).parent.name}/{f.name})")
        lines.append("**屏幕文字：** " + ("；".join(texts.get(f, [])[:25]) or "（无）"))
        if vlm:
            try: lines.append("**画面说明：** " + describe(f, vlm))
            except Exception as e: lines.append(f"**画面说明：** 视觉模型失败：{e}")
        lines.append("**讲解：** " + (said or "（这段没有讲话）"))
    timeline = "\n".join(lines); Path(stem + "_时间线.md").write_text(timeline, encoding="utf-8")
    model = os.environ.get("LLM_MODEL")
    sop = None
    if os.environ.get("LLM_BASE_URL") and model:
        try:
            sop = chat([{"role": "system", "content": SOP_PROMPT}, {"role": "user", "content": timeline}], model)
            skill = chat([{"role": "system", "content": SKILL_PROMPT}, {"role": "user", "content": sop}], model)
            status = "SOP 和 SKILL 已由模型生成，请业务负责人核对"
        except Exception as e:
            sop = None; notes.append(f"模型调用失败，SOP 和 SKILL 没有生成：{str(e)[:120]}")
    if sop is None:
        sop = "（没有设置模型 API。把「时间线.md」交给 agent 平台，用下面的要求生成 SOP。）\n\n" + SOP_PROMPT
        skill = "（先生成 SOP，再用下面的要求生成 SKILL。）\n\n" + SKILL_PROMPT
        status = "没有用模型生成（见注意），已生成时间线和提示词" if notes and "模型调用失败" in notes[-1] else "未设置模型 API，已生成时间线和提示词"
    if notes and "模型调用失败" in notes[-1]:
        Path(stem + "_时间线.md").write_text(timeline + f"\n\n> 注意：{notes[-1]}", encoding="utf-8")
    Path(stem + "_SOP初稿.md").write_text(sop, encoding="utf-8"); Path(stem + "_SKILL初稿.md").write_text(skill, encoding="utf-8")
    print(f"完成：截图 {len(frames)} 张，讲解 {len(speech)} 段。{status}。" + ("".join(" 注意：" + n for n in notes)))

if __name__ == "__main__":
    if len(sys.argv) < 2: sys.exit(__doc__)
    main(sys.argv[1])
