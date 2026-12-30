"""本地摄影成长复盘：聚合已完成批量报告的评分，不额外调用 AI。"""
from numbers import Number

from src.core.ai.response_parser import SCORE_KEYS

_LABELS = {
    "composition": "构图",
    "lighting": "光影",
    "color": "色彩",
    "sharpness": "清晰度",
    "subject": "主体突出度",
    "emotion": "情绪感染力",
    "story": "故事感",
    "publish_value": "发布价值",
}

_TIPS = {
    "composition": "拍摄前多停两秒，先检查边缘杂物与主体位置。",
    "lighting": "优先观察主光方向，尝试在侧光或黄金时段拍摄。",
    "color": "先统一白平衡，再控制画面里最抢眼的颜色。",
    "sharpness": "放大检查主体对焦；低光环境适当提高快门或使用连拍。",
    "subject": "靠近主体、简化背景，让画面只保留一个视觉重点。",
    "emotion": "等待人物表情、动作或环境情绪出现，再按快门。",
    "story": "补一张环境或细节图，让照片有可读的前后关系。",
    "publish_value": "先选择最有记忆点的一张作为封面，再围绕它组织发布内容。",
}


def score_snapshot(records):
    """把一次批量分析的评分压缩成可持久化的本地快照。"""
    totals = {key: 0.0 for key in SCORE_KEYS}
    count = 0
    for rec in records:
        scores = getattr(rec, "ai", {}).get("scores", {})
        if not isinstance(scores, dict):
            continue
        try:
            values = {key: float(scores[key]) for key in SCORE_KEYS}
        except (KeyError, TypeError, ValueError):
            continue
        for key, value in values.items():
            totals[key] += value
        count += 1
    if not count:
        return {"scored": 0, "score_averages": {}, "average_score": 0.0}
    averages = {key: round(value / count, 1) for key, value in totals.items()}
    return {
        "scored": count,
        "score_averages": averages,
        "average_score": round(sum(averages.values()) / len(averages), 1),
    }


def summarize_growth(entries, limit=10):
    """汇总最近批量报告的本地评分快照，返回优势与优先练习方向。"""
    totals = {key: 0.0 for key in SCORE_KEYS}
    weights = {key: 0 for key in SCORE_KEYS}
    reports = 0
    scored = 0

    for entry in list(entries)[:limit]:
        averages = entry.get("score_averages", {}) if isinstance(entry, dict) else {}
        if not isinstance(averages, dict):
            continue
        weight = entry.get("scored", 1)
        weight = int(weight) if isinstance(weight, Number) else 1
        weight = max(1, weight)
        valid = 0
        for key in SCORE_KEYS:
            value = averages.get(key)
            if not isinstance(value, Number):
                continue
            totals[key] += float(value) * weight
            weights[key] += weight
            valid += 1
        if valid:
            reports += 1
            scored += weight

    values = {
        key: round(totals[key] / weights[key], 1)
        for key in SCORE_KEYS if weights[key]
    }
    if not values:
        return {
            "reports": 0,
            "scored": 0,
            "overall": 0.0,
            "strengths": [],
            "focus": [],
        }

    ranking = sorted(values.items(), key=lambda item: item[1], reverse=True)
    strengths = [{"key": key, "label": _LABELS[key], "score": score}
                 for key, score in ranking[:2]]
    focus = [{"key": key, "label": _LABELS[key], "score": score,
              "tip": _TIPS[key]}
             for key, score in sorted(values.items(), key=lambda item: item[1])[:2]]
    return {
        "reports": reports,
        "scored": scored,
        "overall": round(sum(values.values()) / len(values), 1),
        "strengths": strengths,
        "focus": focus,
    }
