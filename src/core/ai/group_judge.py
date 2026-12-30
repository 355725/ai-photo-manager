"""相似组 AI 裁决：视觉模型逐张描述 → 文本模型对比裁决。

流程（N+1 次调用）：
  1. 每张照片一次视觉调用：只描述「瞬间/构图/情绪」，不评好坏（避免视觉模型偏心）；
  2. 一次文本调用：拿着全部描述做对比，输出胜者与理由。
"""
import json
import re

VISION_PROMPT = (
    "看这张照片，只输出一段不超过 40 字的中文，包含三点：记录的瞬间、构图特点、情绪氛围。"
    "不要评价好坏，不要打分，不要输出其他内容。"
)


def compare_prompt(descs):
    """descs: [(idx, name, desc)] → 文本模型的对比裁决提示词。"""
    lines = "\n".join(f"- 索引 {i}（{name}）：{d}" for i, name, d in descs)
    return (
        "你是摄影比赛裁判。下面是同一场景多张照片的内容描述（索引不同，内容相近）。\n"
        f"{lines}\n\n"
        '只输出一个 JSON 对象：{"winner": 索引, "reason": "60 字内：它胜在哪里（瞬间/构图/情绪），'
        '以及其余各差在哪一点"}\n'
        "裁决依据只能来自描述本身。除 JSON 外不要输出任何文字。"
    )


def parse_judge_response(text: str, valid_idx):
    """解析裁决 JSON。valid_idx：合法索引集合。返回 (winner, reason)。"""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("AI 没有返回 JSON 裁决")
    data = json.loads(m.group(0))
    w = data.get("winner")
    if isinstance(w, bool) or not isinstance(w, int) or w not in valid_idx:
        raise ValueError("AI 给出的胜者索引无效")
    reason = str(data.get("reason", "")).strip()[:120]
    return w, reason
