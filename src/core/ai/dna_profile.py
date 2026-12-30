"""影像人格档案（PHOTOGRAPHIC DNA）。

把评分缓存里的全部真实照片聚合成一份「摄影人格画像」，交给文本模型生成
一份科幻风格的档案（代号/评估结论/优势矩阵/盲区/训练建议/旁白），
渲染成深色单文件 HTML（内嵌八维雷达 SVG），浏览器直接打开。

- 数据全部来自本地 ai_scores.json（跨会话累积），**零视觉调用**；
- 文本模型只跑一次（DeepSeek），失败可重试，不影响照片数据。
"""
import json
import os
import re
from typing import Dict, List

from src.utils.logger import get_logger

logger = get_logger()

_DIM_CN = {
    "composition": "构图", "lighting": "光影", "color": "色彩", "sharpness": "锐度",
    "subject": "主体", "emotion": "情绪", "story": "叙事", "publish_value": "传播力",
}


def collect_profile(cache: Dict) -> Dict:
    """从评分缓存聚合画像数据。非照片（截图等）剔除，不污染画像。"""
    photos = []
    for path, entry in (cache or {}).items():
        d = (entry or {}).get("data") or {}
        if d.get("category") == "非照片":
            continue
        scores = d.get("scores") or {}
        if not scores:
            continue
        photos.append({
            "path": path,
            "name": os.path.basename(path),
            "total": float(d.get("total") or 0.0),
            "scores": {k: float(v or 0) for k, v in scores.items()},
            "category": d.get("category", "其他"),
            "review": str(d.get("review", ""))[:120],
        })
    if not photos:
        raise ValueError("评分缓存里还没有真实照片，先完成一次 AI 评分再生成档案")

    n = len(photos)
    dims = {k: round(sum(p["scores"].get(k, 0) for p in photos) / n, 1)
            for k in _DIM_CN}
    ranked = sorted(photos, key=lambda p: p["total"], reverse=True)
    cat_dist: Dict[str, int] = {}
    for p in photos:
        cat_dist[p["category"]] = cat_dist.get(p["category"], 0) + 1

    def _brief(p):
        return {"name": p["name"], "total": p["total"], "category": p["category"],
                "review": p["review"]}

    return {
        "n": n,
        "avg": round(sum(p["total"] for p in photos) / n, 1),
        "max": ranked[0]["total"],
        "dims": dims,
        "best_dim": max(dims, key=dims.get),
        "worst_dim": min(dims, key=dims.get),
        "cat_dist": cat_dist,
        "top3": [_brief(p) for p in ranked[:3]],
        "bottom1": _brief(ranked[-1]),
    }


def dna_prompt(profile: Dict) -> str:
    return (
        "你是 AI 显影系统的影像分析核心。根据下面这份摄影师的历史评分聚合数据，"
        "生成一份科幻风格的「影像人格档案」，像飞船 AI 给舰长做年度鉴定。\n\n"
        f"数据（JSON）：{json.dumps(profile, ensure_ascii=False)}\n\n"
        "要求只输出一个 JSON 对象：\n"
        '{"codename": "摄影师代号（2-4 个汉字，有科幻感，从其题材与风格推断，'
        "如「雾川」「夜航」）\",\n"
        ' "verdict": "一段 60 字以内的总评（第二人称，直接、专业、有画面感）",\n'
        ' "traits": [{"name": "特质名(4字内)", "desc": "30字内"}, ...共4条],\n'
        ' "strengths": ["30字内", ...共3条],\n'
        ' "blind_spots": ["30字内", ...共2条],\n'
        ' "training": ["可执行的具体练习建议，30字内", ...共3条],\n'
        ' "narrative": "80字内的科幻旁白，像 AI 低语，结尾不煽情"}\n'
        "所有结论必须能从数据推出（题材分布、维度强弱、最高最低分照片的点评），不许编造没依据的属性。"
        "除 JSON 外不要输出任何文字。"
    )


def parse_dna_response(text: str) -> Dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("AI 没有返回 JSON 档案")
    data = json.loads(m.group(0))
    for k in ("codename", "verdict", "narrative"):
        if not str(data.get(k, "")).strip():
            raise ValueError(f"档案缺少字段：{k}")
    return data


def _radar_svg(dims: Dict[str, float], size: int = 300) -> str:
    """八维雷达图（纯 SVG，0-100 归一）。"""
    keys = list(dims.keys())
    n = len(keys)
    cx = cy = size / 2
    r = size * 0.38
    import math

    def pt(ki, v):
        ang = -math.pi / 2 + 2 * math.pi * ki / n
        rr = r * max(0.0, min(100.0, v)) / 100.0
        return cx + rr * math.cos(ang), cy + rr * math.sin(ang)

    grid, spokes, labels = [], [], []
    for ring in (25, 50, 75, 100):
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, ring) for i in range(n)))
        grid.append(f'<polygon points="{pts}" fill="none" stroke="#3a332a" stroke-width="1"/>')
    for i, k in enumerate(keys):
        x, y = pt(i, 100)
        spokes.append(f'<line x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}" stroke="#3a332a" stroke-width="1"/>')
        lx, ly = pt(i, 122)
        labels.append(f'<text x="{lx:.1f}" y="{ly:.1f}" fill="#c8b99a" font-size="12" '
                      f'text-anchor="middle" dominant-baseline="middle">{_DIM_CN.get(k, k)} {dims[k]:.0f}</text>')
    pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, dims[k]) for i, k in enumerate(keys)))
    return (f'<svg viewBox="0 0 {size} {size}" width="{size}" height="{size}">'
            + "".join(grid) + "".join(spokes)
            + f'<polygon points="{pts}" fill="rgba(232,133,59,0.25)" stroke="#E8853B" stroke-width="2"/>'
            + "".join(labels) + "</svg>")


def render_dna_html(profile: Dict, ai: Dict) -> str:
    """深色科幻档案页（单文件，无外部依赖）。"""
    codename = str(ai.get("codename", "无名者"))
    e = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def _list(items, cls):
        return "".join(f'<li class="{cls}">{e(x)}</li>' for x in items)

    traits = "".join(
        f'<div class="trait"><div class="tn">{e(t.get("name", ""))}</div>'
        f'<div class="td">{e(t.get("desc", ""))}</div></div>'
        for t in ai.get("traits", []))
    cats = " · ".join(f"{k}×{v}" for k, v in profile["cat_dist"].items())
    top3 = "".join(
        f'<div class="top"><b>{e(t["name"])}</b> — {t["total"]} 分 · {e(t["category"])}'
        f'<br><span class="rev">{e(t["review"])}</span></div>'
        for t in profile["top3"])
    html = f"""<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<title>AI显影 · 影像人格档案 · {e(codename)}</title><style>
body{{background:#14110e;color:#e8ddc8;font-family:-apple-system,"PingFang SC",sans-serif;
margin:0;padding:48px 24px;}}
.wrap{{max-width:860px;margin:0 auto;}}
.tag{{color:#E8853B;letter-spacing:6px;font-size:12px;}}
h1{{font-size:44px;margin:8px 0 4px;}}
.code{{color:#8a7d63;font-size:14px;}}
.panel{{background:#1c1813;border:1px solid #2e2820;border-radius:14px;padding:22px 26px;margin:18px 0;}}
.verdict{{font-size:17px;line-height:1.7;}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:14px;}}
.trait{{background:#241f18;border-radius:10px;padding:14px 16px;}}
.tn{{color:#E8853B;font-weight:600;margin-bottom:4px;}}
.td{{font-size:13px;color:#cfc4ab;line-height:1.6;}}
ul{{padding-left:18px;margin:8px 0;line-height:1.9;font-size:14px;color:#d8cdb4;}}
h2{{font-size:15px;color:#a89877;letter-spacing:3px;margin:26px 0 10px;}}
.top{{padding:10px 0;border-bottom:1px dashed #352e24;font-size:14px;}}
.rev{{color:#8a7d63;font-size:12px;}}
.narr{{font-style:italic;color:#b7a884;line-height:1.8;font-size:15px;}}
.stats{{display:flex;gap:26px;font-size:13px;color:#c8b99a;margin:10px 0;}}
.stats b{{color:#E8853B;font-size:22px;display:block;}}
footer{{color:#6b6152;font-size:12px;margin-top:30px;}}
</style></head><body><div class="wrap">
<div class="tag">AI显影 · PHOTOGRAPHIC DNA</div>
<h1>{e(codename)}</h1>
<div class="code">影像人格档案 · 样本 {profile["n"]} 张 · 生成于 {e(__import__("time").strftime("%Y-%m-%d %H:%M"))}</div>
<div class="stats"><div><b>{profile["avg"]}</b>平均分</div><div><b>{profile["max"]}</b>历史最高</div>
<div><b>{e(profile["cat_dist"] and max(profile["cat_dist"], key=profile["cat_dist"].get) or "-")}</b>主战线</div></div>
<div class="panel verdict">{e(ai.get("verdict", ""))}</div>
<h2>能力雷达</h2>
<div class="panel" style="text-align:center">{_radar_svg(profile["dims"])}</div>
<h2>人格特质</h2><div class="grid">{traits}</div>
<h2>优势矩阵</h2><div class="panel"><ul>{_list(ai.get("strengths", []), "")}</ul></div>
<h2>盲区警报</h2><div class="panel"><ul>{_list(ai.get("blind_spots", []), "")}</ul></div>
<h2>训练指令</h2><div class="panel"><ul>{_list(ai.get("training", []), "")}</ul></div>
<h2>代表作 TOP3</h2><div class="panel">{top3}</div>
<h2>AI 低语</h2><div class="panel narr">{e(ai.get("narrative", ""))}</div>
<footer>题材分布：{e(cats)} · 最弱维度：{e(_DIM_CN.get(profile["worst_dim"], profile["worst_dim"]))} ·
档案由 AI显影 生成本地数据 × 文本模型推演 · 仅供参考</footer>
</div></body></html>"""
    return html


def generate_dna(cache: Dict, text_model) -> str:
    """聚合 → 一次文本调用 → 渲染 HTML 字符串。失败抛异常由调用方处理。"""
    profile = collect_profile(cache)
    raw = text_model.chat(dna_prompt(profile), max_tokens=1600, temperature=0.8)
    ai = parse_dna_response(raw)
    return render_dna_html(profile, ai)
