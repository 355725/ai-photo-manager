"""端到端流水线测试（用 Mock 模型，无需真实 API / 网络）。

验证：本地预处理 → AI 解析（mock）→ 加权评分 → TopN 精选导出 → HTML 报告，
整套 AnalysisController.run 串联正确。
"""
import os
import shutil
import sys
import tempfile

import numpy as np
import pytest
from PIL import Image

# 确保项目根在 sys.path（pytest 根 conftest 已加，这里双保险）
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from src.app.controllers import analysis_controller
from src.core.ai.response_parser import parse_analysis


class FakeModel:
    def __init__(self):
        self._usage = {"input_tokens": 0, "output_tokens": 0}

    def analyze(self, image_path, prompt):
        # 直接返回已解析结构，模拟一次成功的视觉模型调用
        self._usage["input_tokens"] += 120
        self._usage["output_tokens"] += 60
        raw = (
            '{"scores":{"composition":82,"lighting":78,"color":70,"sharpness":88,'
            '"subject":80,"emotion":75,"story":66,"publish_value":85},'
            '"review":"光线与构图都不错，可再压一点高光。",'
            '"lr_advice":{"style":"胶片清新","exposure":0.2,"highlights":-15,'
            '"shadows":10,"temperature":8,"hsl":"橙色稍提","explanation":"平衡肤色"},'
            '"category":"人像","publish":{"best_platform":"小红书","title":"午后",'
            '"description":"安静的午后","tags":["人像","日常"]},'
            '"portrait":{"expression":"自然","eyes":"有神","pose":"放松",'
            '"background":"干净","skin":"通透"}}'
        )
        return parse_analysis(raw)

    @property
    def usage(self) -> dict:
        return dict(self._usage)


def _make_image(path, size=(2000, 1300), color=(120, 120, 120), noise=False):
    if noise:
        arr = np.random.randint(0, 255, (size[1], size[0], 3), dtype=np.uint8)
        Image.fromarray(arr).save(path)
    else:
        Image.new("RGB", size, color).save(path)


@pytest.fixture
def workdir():
    d = tempfile.mkdtemp()
    try:
        photos = os.path.join(d, "photos")
        out = os.path.join(d, "out")
        os.makedirs(photos)
        _make_image(os.path.join(photos, "good.jpg"), noise=True)
        _make_image(os.path.join(photos, "small.jpg"), size=(100, 100))   # 应被分辨率淘汰
        _make_image(os.path.join(photos, "dark.jpg"), color=(4, 4, 4))     # 应被曝光淘汰
        yield photos, out
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_pipeline_end_to_end(workdir, monkeypatch):
    photos, out = workdir
    monkeypatch.setattr(analysis_controller, "build_model", lambda *a, **k: FakeModel())

    from src.app.controllers.analysis_controller import AnalysisController
    from src.utils.file_utils import list_images

    paths = list_images(photos)
    ctrl = AnalysisController()
    summary = {}
    ctrl.run(
        paths, "gpt-vision", "fake-key", out, top_n=10,
        on_done=lambda s: summary.update(s),
    )

    results = summary.get("results", [])
    tier1 = summary.get("tier1", [])
    tier2 = summary.get("tier2", [])
    tier3 = summary.get("tier3", [])
    rejected = summary.get("rejected", [])

    # 好图进入候选并拿到 AI 评分
    assert any(r.name == "good.jpg" and r.total_score > 0 for r in results)
    # 小图 / 暗图被本地预处理淘汰
    assert any(r.name == "small.jpg" for r in rejected)
    assert any(r.name == "dark.jpg" for r in rejected)
    # 精选 + 三档总计
    assert len(tier1) + len(tier2) + len(tier3) >= 1
    assert len(tier1) >= 1
    # 统计信息：耗时 / AI 评分数 / Token / 节省人工时间
    assert summary.get("duration_sec", 0) >= 0
    assert summary.get("ai_count", 0) >= 1
    tokens = summary.get("tokens") or {}
    assert tokens.get("total", 0) >= 180  # 每张 120+60
    assert summary.get("saved_sec", 0) > 0
    assert summary.get("saved_time", "") != ""
    # 归档导出与报告（归档全部 → 精选/普通/废片/去重 四文件夹）
    assert os.path.isdir(os.path.join(out, "精选"))
    assert os.path.isdir(os.path.join(out, "普通"))
    assert os.path.isdir(os.path.join(out, "废片"))
    assert os.path.isdir(os.path.join(out, "去重"))
    # 不再生成 xlsx 清单
    assert not os.path.exists(os.path.join(out, "精选", "精选清单.xlsx"))
    report = os.path.join(out, "摄影报告.html")
    assert os.path.exists(report)
    html = open(report, encoding="utf-8").read()
    assert "good.jpg" in html and "data:image/jpeg;base64" in html
    # 报告含统计信息
    assert "Token 消耗" in html
    assert "节省人工时间" in html


def test_all_ai_failures_raise_instead_of_exporting_zero_scores(workdir, monkeypatch):
    """当所有图片的 API 请求失败时，不能导出一份全 0 分的“完成”报告。"""
    photos, out = workdir

    class FailingModel:
        def analyze(self, image_path, prompt):
            raise RuntimeError("余额不足或无可用资源包")

    monkeypatch.setattr(analysis_controller, "build_model", lambda *a, **k: FailingModel())

    from src.app.controllers.analysis_controller import AnalysisController
    from src.utils.file_utils import list_images

    with pytest.raises(RuntimeError, match="AI 评分全部失败"):
        AnalysisController().run(list_images(photos), "glm-vision", "fake-key", out)

    assert not os.path.exists(os.path.join(out, "摄影报告.html"))
    assert not os.path.isdir(os.path.join(out, "精选"))


def test_quick_review_scores_low_resolution_photo_without_export(workdir, monkeypatch):
    """单张体检不能因批量筛选的低分辨率规则跳过 AI，也不能创建任何归档文件。"""
    photos, out = workdir
    monkeypatch.setattr(analysis_controller, "build_model", lambda *a, **k: FakeModel())

    from src.app.controllers.analysis_controller import AnalysisController

    small = os.path.join(photos, "small.jpg")
    summary = {}
    AnalysisController().run(
        [small], "glm-vision", "fake-key", out,
        options={"dedup_level": "关闭", "quick_review": True},
        on_done=lambda s: summary.update(s),
    )

    assert summary.get("quick_review") is True
    assert len(summary["results"]) == 1
    assert summary["results"][0].name == "small.jpg"
    assert summary["results"][0].total_score > 0
    assert summary["output_dir"] == ""
    assert not os.path.exists(os.path.join(out, "摄影报告.html"))
    assert not os.path.isdir(os.path.join(out, "精选"))


def test_quick_review_picks_one_best_from_multiple_photos(workdir, monkeypatch):
    """快速选片比较多图时只给出一个“最佳”，且不生成任何输出文件。"""
    photos, out = workdir
    monkeypatch.setattr(analysis_controller, "build_model", lambda *a, **k: FakeModel())

    from src.app.controllers.analysis_controller import AnalysisController
    from src.utils.file_utils import list_images

    summary = {}
    AnalysisController().run(
        list_images(photos), "glm-vision", "fake-key", out,
        options={"dedup_level": "关闭", "quick_review": True},
        on_done=lambda s: summary.update(s),
    )

    assert summary.get("quick_review") is True
    assert len(summary["results"]) == 3
    assert len(summary["tier1"]) == 1
    assert summary["tier1"][0].total_score > 0
    assert not os.path.exists(os.path.join(out, "摄影报告.html"))
    assert not os.path.isdir(os.path.join(out, "精选"))


def test_stop_skips_export_and_report(workdir, monkeypatch):
    """用户点「停止」后不得导出、不得出报告、不得按「完成」回调。

    回归背景：此前 stop 只跳出 AI 循环，随后仍归档半截结果并回调 on_done，
    界面显示「完成 ✅」，平均分还按全量分母计算 —— 用户被误导为分析成功。
    """
    photos, out = workdir

    from src.app.controllers.analysis_controller import AnalysisController
    from src.utils.file_utils import list_images

    ctrl = AnalysisController()

    class StoppingModel(FakeModel):
        """第一张分析完成后模拟用户点「停止」。"""

        def analyze(self, image_path, prompt):
            result = super().analyze(image_path, prompt)
            ctrl.stop()
            return result

    monkeypatch.setattr(analysis_controller, "build_model", lambda *a, **k: StoppingModel())

    paths = list_images(photos)
    done, cancelled = {}, {}

    ctrl.run(
        paths, "gpt-vision", "fake-key", out, top_n=10,
        on_done=lambda s: done.update(s),
        on_cancelled=lambda i: cancelled.update(i),
    )

    assert cancelled, "停止后必须回调 on_cancelled"
    assert cancelled.get("reason") == "用户停止"
    assert cancelled.get("analysed") == 1
    assert not done, "停止后不得再按「完成」回调"
    assert not os.path.exists(os.path.join(out, "摄影报告.html")), "停止后不得生成报告"
    assert not os.path.isdir(os.path.join(out, "精选")), "停止后不得导出精选"


def test_list_images_excludes_output_dir():
    """输出目录位于照片文件夹内部时必须被排除，否则下次分析会重复分析导出副本。

    语义变更（2026-09-15）：原先断言「不传 exclude_dirs 时会读进副本」，那是把当时
    的缺陷当成了规范；实测该缺陷会把上一轮归档重新摄入一遍（写回
    `去重/<输出目录名>/…`、并多花一次 API 钱）。现在归档目录**始终**被跳过
    （`looks_like_archive`：默认命名 `AI摄影管家_*` 或带标记文件），
    只排除「本次」输出目录已不够——换新输出目录后旧归档也该跳过。
    """
    import tempfile

    from src.utils.file_utils import list_images

    d = tempfile.mkdtemp()
    try:
        photos = os.path.join(d, "photos")
        out = os.path.join(photos, "AI摄影管家_20260101_000000")
        os.makedirs(os.path.join(out, "精选"))
        _make_image(os.path.join(photos, "origin.jpg"), noise=True)
        _make_image(os.path.join(out, "精选", "TOP1.jpg"), noise=True)

        # 归档目录即使没被显式排除，也必须自动跳过
        assert [os.path.basename(p) for p in list_images(photos)] == ["origin.jpg"]
        # 显式排除依然有效（且不重复排除）
        got = list_images(photos, exclude_dirs=[out])
        assert [os.path.basename(p) for p in got] == ["origin.jpg"]
    finally:
        shutil.rmtree(d, ignore_errors=True)
