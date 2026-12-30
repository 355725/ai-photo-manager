"""AI 指挥官：用自然语言指挥选片。

工作方式：把当前照片池的**结构化数据**（分数/清晰度/曝光/相似组/AI 类别/预检问题）
打包给文本模型，让它按用户指令输出 keep/reject 计划（JSON），本地解析校验后应用。
- 不发图片、不烧视觉额度：AI 看的是本地已算好的证据，一条指令一次文本调用。
- 保守执行：索引越界/非法输出一律丢弃；没把握的照片要求模型不动。
"""
import json
import re
from typing import Dict, List

from src.utils.logger import get_logger

logger = get_logger()


def summarize_items(items) -> List[Dict]:
    """把 CullItem 列表压成给模型看的紧凑摘要（不塞 base64、不塞全路径）。"""
    out = []
    for i, it in enumerate(items):
        rec = it.rec
        out.append({
            "i": i,
            "name": it.name,
            "decision": it.decision,          # pending/keep/reject
            "score": round(rec.total_score, 1),
            "category": (rec.ai or {}).get("category", ""),
            "blur": round(rec.blur, 1),        # 越大越清晰
            "exposure": (rec.exposure or {}).get("verdict", ""),
            "reasons": list(it.reasons[:3]),   # 模糊/重复/欠曝等预检结论
            "group": it.group,                 # 相似组号，-1=无重复
        })
    return out


def nl_cull_prompt(command: str, summary: List[Dict]) -> str:
    return (
        "你是照片选片指挥官。根据用户指令与照片池结构化数据，给出保留/淘汰计划。\n\n"
        f"用户指令：{command}\n\n"
        f"照片池（JSON）：\n{json.dumps(summary, ensure_ascii=False)}\n\n"
        '规则：\n'
        '1. 只输出一个 JSON 对象：{"keep": [i,...], "reject": [i,...], "comment": "一句话说明选片逻辑"}\n'
        "2. i 必须是照片池里存在的整数索引；同一个 i 不得同时出现在 keep 和 reject。\n"
        "3. 只在证据充分时行动（依据 score/blur/exposure/category/reasons/group）；没把握的照片不要动。\n"
        "4. 用户说「全部保留」也要把硬伤照片（reasons 含模糊/严重欠曝/严重过曝）排除，并在 comment 说明。\n"
        "5. comment 不超过 40 字，专业克制。除 JSON 外不要输出任何文字。"
    )


def parse_nl_response(text: str, n_items: int) -> Dict:
    """解析模型输出 → {"keep": [i], "reject": [i], "comment": str}。

    容错：允许 JSON 前后夹杂说明文字；越界/重复/两表冲突的索引直接丢弃。
    """
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("AI 没有返回 JSON 计划")
    data = json.loads(m.group(0))
    if not isinstance(data, dict):
        raise ValueError("AI 返回的 JSON 不是对象")

    def _clean(v):
        out = []
        if not isinstance(v, list):
            return out
        for i in v:
            if isinstance(i, bool):        # bool 是 int 子类，先排除
                continue
            if isinstance(i, int) and 0 <= i < n_items and i not in out:
                out.append(i)
        return out

    keep = _clean(data.get("keep"))
    reject = _clean(data.get("reject"))
    kset, rset = set(keep), set(reject)
    keep = [i for i in keep if i not in rset]
    reject = [i for i in reject if i not in kset]
    comment = str(data.get("comment", "")).strip()[:80]
    return {"keep": keep, "reject": reject, "comment": comment}


def apply_plan(session, plan: Dict):
    """把计划应用到会话，返回 (保留数, 淘汰数)。人工确认过 → auto=False。"""
    from src.core.culling.session import KEEP, REJECT

    nk = nr = 0
    for i in plan.get("keep", []):
        session.set_decision(i, KEEP)
        session.items[i].auto = False
        nk += 1
    for i in plan.get("reject", []):
        session.set_decision(i, REJECT)
        session.items[i].auto = False
        nr += 1
    return nk, nr
