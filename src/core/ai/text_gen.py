"""社媒文案生成：用已充值的 GLM/DeepSeek 文本模型，依据 AI 评分的「点评」生成 标题+正文+话题。

设计要点：
- 零额外视觉成本：直接用评分阶段已经产出的 review / category 当素材，不重新分析图片。
- 不走视觉模型的 parse_analysis，改用 model.chat() 纯文本接口，自行解析 JSON。
- 解析容错：缺字段时回退空串/空列表，绝不因模型偶发格式问题而崩溃。
"""
import json
import re
from typing import Any, Dict

from src.core.ai.openai_compatible import OpenAICompatibleModel
from src.utils.text_utils import clean_tags


_PROMPT = """你是一位擅长社媒运营的摄影师编辑。下面给你一张照片的 AI 点评与分类，
请据此为它写一段适合发「小红书 / 朋友圈 / 作品集」的社媒文案。

要求：
1. 只输出一个 JSON 对象，不要包含任何额外说明或 Markdown 代码块标记。
2. title：吸睛标题（中文，≤20 字，不要带 # 号）。
3. body：正文（中文，2-4 句，自然、口语化、不夸张、不硬凑 emoji）。
   **正文里不要写任何 # 标签**——标签只放在 hashtags 字段，否则正文和标签会重复。
4. hashtags：话题标签数组（4-8 个，每个不含 # 号，如 ["胶片风","旅行碎片"]）。

输入信息：
分类：{category}
AI 点评：{review}

请严格按上述结构输出。"""


def build_prompt(category: str, review: str) -> str:
    return _PROMPT.format(
        category=category or "其他",
        review=(review or "").strip() or "（无点评）",
    )


def _extract_json(raw: str) -> Dict[str, Any]:
    if not raw:
        return {}
    text = raw.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if m:
        text = m.group(1)
    if "{" in text and "}" in text:
        text = text[text.find("{"): text.rfind("}") + 1]
    try:
        data = json.loads(text)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


# 正文末尾「成串的 #标签」：模型经常把标签也写进正文，导致渲染时标签重复两次
_TAG_TAIL_RE = re.compile(r"(?:\s*#[^\s#]+)+\s*$")


def _strip_trailing_tags(body: str) -> str:
    """去掉正文末尾整块的 #标签。

    只吞「一直延伸到结尾」的标签串，所以 "决定性瞬间 #1 构图" 这类中间带 # 的
    正文不会被误伤（`#1` 后面还有非标签文字，无法匹配到行尾）。
    """
    cur = body
    for _ in range(3):                      # 少量迭代即可收敛，防病态输入死循环
        stripped = _TAG_TAIL_RE.sub("", cur).strip()
        if stripped == cur:
            break
        cur = stripped
    return cur


def generate_copy(category: str, review: str, model: OpenAICompatibleModel) -> Dict[str, Any]:
    """生成社媒文案。返回 {title, body, hashtags}。任何异常向上抛，由调用方处理。"""
    raw = model.chat(build_prompt(category, review))
    data = _extract_json(raw)
    title = data.get("title") if isinstance(data.get("title"), str) else ""
    body = data.get("body") if isinstance(data.get("body"), str) else ""
    # 模型可能返回字符串/带额外空格/重复/空标签，统一在此净化（存储侧保持干净）
    tags = clean_tags(data.get("hashtags"))[:8]
    return {"title": title.strip(), "body": _strip_trailing_tags(body.strip()),
            "hashtags": tags}
