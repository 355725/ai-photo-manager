#!/usr/bin/env python3
"""「非照片过滤」真实小样本实调验证（2026-09-16 额度恢复后由自动化运行）。

用 ~/Pictures 里的 4 张真实文件（3 张已知非照片 + 1 张真实单反照片作对照），
对比旧缓存分数，验证新提示词能把非照片识别出来。
**不写入评分缓存**（只读验证）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.config.settings import SettingsManager
from src.core.ai.factory import build_model
from src.core.ai.prompt_templates import scoring_prompt
from src.core.ai.response_parser import NON_PHOTO_CATEGORY
from src.core.scoring.scorer import grade

SAMPLES = [
    ("屏幕截图_30-3-2026_22124_localhost.jpeg", 91.0, "网页截图（旧分全场最高）"),
    ("颜习生AI示例报告.png", 88.21, "报告图片"),
    ("pixel-bead-pattern-1786542277086.png", 84.25, "拼豆像素图案"),
    ("_DSC4909.JPG", 73.05, "真实单反照片（对照组，应为摄影作品）"),
]


def main():
    s = SettingsManager()
    key = s.get_api_key()
    model = build_model(s.get_model_id(), key,
                        base_url_override=s.get_base_url(),
                        model_override=s.get_model_override())
    prompt = scoring_prompt()

    print(f"{'文件':<44} {'旧分':>6} {'新类别':<6} {'新总分':>7}  判定")
    print("-" * 96)
    hits, misses = 0, []
    for name, old, kind in SAMPLES:
        p = os.path.join(os.path.expanduser("~/Pictures"), name)
        if not os.path.exists(p):
            print(f"  (跳过，文件不存在) {name}")
            continue
        out = model.analyze(p, prompt)
        cat = out.get("category", "?")
        total = out.get("total_score")
        if total is None:
            from src.core.scoring.scorer import compute_total
            total = compute_total(out.get("scores") or {})
        is_np = cat == NON_PHOTO_CATEGORY
        expected_np = "单反" not in kind
        ok = is_np == expected_np
        hits += ok
        if not ok:
            misses.append(name)
        flag = ("✅ 符合预期：" + ("非照片，不计分" if is_np else f"摄影作品 {grade(total)}")
                if ok else "❌ 不符合预期")
        print(f"{name[:42]:<44} {old:>6} {cat:<6} {total:>7}  {flag}")

    print(f"\n结果：{hits}/{len(SAMPLES)} 符合预期" +
          (f"；未通过：{misses}" if misses else ""))
    print("(只读验证，未写入评分缓存)")
    return 0 if hits == len(SAMPLES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
