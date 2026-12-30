"""分组选优单元测试：连拍不霸榜、名额能补齐、结果按分数降序、内容词跨时间并组。"""
import os
import shutil
import tempfile

import pytest

from src.core.image_io import ImageMeta
from src.core.record import PhotoRecord
from src.core.selection.grouping import (
    FACE_SHARPNESS_WEIGHT, SCENE_KEYWORDS, content_key, detect_scene, group_records,
    objective_rank, select_grouped, shot_time,
)


def _rec(tmpdir, name, dt_taken, score):
    p = os.path.join(tmpdir, name)
    open(p, "wb").write(b"\xff\xd8\xff\xe0")  # 占位文件，分组只看 EXIF
    r = PhotoRecord(path=p)
    r.meta = ImageMeta(path=p, exif={"datetime_taken": dt_taken})
    r.total_score = score
    return r


@pytest.fixture
def tmp():
    d = tempfile.mkdtemp()
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_burst_group_does_not_monopolize(tmp):
    """同一秒连拍 5 张 + 另一时刻 2 张：连拍组最多出 2 张，不会霸榜。"""
    burst = [_rec(tmp, f"b{i}.jpg", "2026:01:01 10:00:00", 90 - i) for i in range(5)]
    other = [_rec(tmp, "o1.jpg", "2026:01:01 10:10:00", 70),
             _rec(tmp, "o2.jpg", "2026:01:01 10:10:01", 60)]
    picked = select_grouped(burst + other, top_n=5)
    assert sum(1 for r in picked if r.name.startswith("b")) == 2
    assert sum(1 for r in picked if r.name.startswith("o")) == 2


def test_keep_per_group_is_hard_cap(tmp):
    """keep_per_group 是硬上限：宁可少给，也不从同一组多拿。"""
    recs = [_rec(tmp, "a.jpg", "2026:01:01 10:00:00", 90),
            _rec(tmp, "b.jpg", "2026:01:01 10:00:01", 80),
            _rec(tmp, "c.jpg", "2026:01:01 10:00:01", 70)]
    picked = select_grouped(recs, top_n=3, keep_per_group=1)
    assert [r.total_score for r in picked] == [90]


def test_result_sorted_by_score(tmp):
    recs = [_rec(tmp, "a.jpg", "2026:01:01 10:00:00", 50),
            _rec(tmp, "b.jpg", "2026:01:01 11:00:00", 95),
            _rec(tmp, "c.jpg", "2026:01:01 12:00:00", 75)]
    picked = select_grouped(recs, top_n=3)
    assert [r.total_score for r in picked] == [95, 75, 50]


def test_sharpness_breaks_tie_within_group(tmp):
    """AI 分接近时，画面更清晰的那张胜出（客观指标做同级决胜）。"""
    soft = _rec(tmp, "soft.jpg", "2026:01:01 10:00:00", 82)
    soft.blur = 60.0
    sharp = _rec(tmp, "sharp.jpg", "2026:01:01 10:00:00", 80)
    sharp.blur = 260.0
    picked = select_grouped([soft, sharp], top_n=1, keep_per_group=1)
    assert picked[0].name == "sharp.jpg"


def test_big_score_gap_not_overturned_by_sharpness(tmp):
    """AI 分差距大时，清晰度不足以翻盘（审美优先，技术只做决胜）。"""
    soft = _rec(tmp, "soft.jpg", "2026:01:01 10:00:00", 90)
    soft.blur = 60.0
    sharp = _rec(tmp, "sharp.jpg", "2026:01:01 10:00:00", 60)
    sharp.blur = 300.0
    picked = select_grouped([soft, sharp], top_n=1, keep_per_group=1)
    assert picked[0].name == "soft.jpg"


def test_overexposure_penalized(tmp):
    """严重过曝在客观分里被降权，同分时让位给曝光正常的。"""
    bad = _rec(tmp, "over.jpg", "2026:01:01 10:00:00", 80)
    bad.blur = 200.0
    bad.exposure = {"verdict": "严重过曝"}
    good = _rec(tmp, "ok.jpg", "2026:01:01 10:00:00", 80)
    good.blur = 200.0
    good.exposure = {"verdict": "正常"}
    picked = select_grouped([bad, good], top_n=1, keep_per_group=1)
    assert picked[0].name == "ok.jpg"


def test_shot_time_falls_back_to_mtime(tmp):
    r = PhotoRecord(path=os.path.join(tmp, "x.jpg"))
    open(r.path, "wb").write(b"x")
    assert shot_time(r) > 0


def test_empty_and_zero(tmp):
    assert select_grouped([], top_n=5) == []
    assert select_grouped([_rec(tmp, "a.jpg", "2026:01:01 10:00:00", 90)], top_n=0) == []


# ---------------- 内容词表（groupByContent）----------------


def test_content_keyword_merges_across_time(tmp):
    """同一主体（标签命中）但时间相差很远的照片并成一组，该组最多出 keep 张。"""
    recs = []
    for i, t in enumerate(["2026:01:01 10:00:00", "2026:01:01 12:00:00",
                           "2026:01:01 14:00:00"]):
        r = _rec(tmp, f"g{i}.jpg", t, 90 - i)
        r.ai = {"category": "人像", "publish": {"tags": ["合影"]}}
        recs.append(r)
    solo = _rec(tmp, "solo.jpg", "2026:01:01 16:00:00", 88)
    solo.ai = {"category": "人像", "publish": {"tags": ["特写"]}}
    picked = select_grouped(recs + [solo], top_n=4,
                            keywords=["合影", "特写"], keep_per_group=2)
    n_group = sum(1 for r in picked if r.name.startswith("g"))
    assert n_group == 2, "3 张『合影』跨时间并成一组，最多出 2 张，不霸榜"
    assert solo in picked and solo.name == "solo.jpg"


def test_content_dimension_off_by_default(tmp):
    """不传 keywords：同主体照片各自成组（内容维度默认关闭，行为同旧版）。"""
    a = _rec(tmp, "a.jpg", "2026:01:01 10:00:00", 90)
    a.ai = {"publish": {"tags": ["合影"]}}
    b = _rec(tmp, "b.jpg", "2026:01:01 14:00:00", 85)
    b.ai = {"publish": {"tags": ["合影"]}}
    assert len(group_records([a, b])) == 2          # 时间远、无 phash → 两组，不按内容并


def test_content_key_first_match_and_scope(tmp):
    r = _rec(tmp, "a.jpg", "2026:01:01 10:00:00", 80)
    r.ai = {"category": "风景", "publish": {"tags": ["海边日落"]}}
    assert content_key(r, ["日出", "海边"]) == "海边"   # 按词表顺序取第一个命中
    assert content_key(r, ["雪山"]) is None             # 未命中
    assert content_key(r, []) is None                   # 空词表
    assert content_key(r, None) is None                 # 关闭内容维度
    r2 = _rec(tmp, "b.jpg", "2026:01:01 10:00:00", 80)  # 无 ai 也不炸
    assert content_key(r2, ["合影"]) is None


def test_detect_scene_by_dominant_category(tmp):
    def R(cat, name):
        r = _rec(tmp, name, "2026:01:01 10:00:00", 80)
        r.ai = {"category": cat}
        return r
    assert detect_scene([R("人像", "p1"), R("人像", "p2"), R("风景", "s")]) == "人像"
    assert detect_scene([R("风景", "s"), R("美食", "f"), R("建筑", "a")]) == "旅行"
    assert detect_scene([R("其他", "o"), R("非照片", "n")]) == "通用"
    assert detect_scene([]) == "通用"


def test_scene_keywords_all_multichar(tmp):
    """词表一律 2 字以上：单字会在 tag 里误命中（海→上海/海报）。"""
    for scene, kws in SCENE_KEYWORDS.items():
        for kw in kws:
            assert len(kw) >= 2, f"{scene} 的词『{kw}』少于 2 字，有误命中风险"


# ---------------- 客观分：人脸清晰度为主（Excire 的人像做法）----------------

def _rec_blur(tmp, name, blur, score=80):
    r = _rec(tmp, name, "2026:01:01 10:00:00", score)
    r.blur = blur
    return r


def test_objective_rank_unchanged_without_face_data(tmp, monkeypatch):
    """没有人脸数据时行为与旧版一致：清晰度 = blur/3（上限 100），999 按中位 50。"""
    from src.core import faces
    monkeypatch.setattr(faces, "cached_blur", lambda path, mtime=None: None)
    assert objective_rank(_rec_blur(tmp, "a.jpg", 300)) == pytest.approx(100.0)
    assert objective_rank(_rec_blur(tmp, "b.jpg", 150)) == pytest.approx(50.0)
    assert objective_rank(_rec_blur(tmp, "c.jpg", 999)) == pytest.approx(50.0)


def test_objective_rank_prefers_sharp_face(tmp, monkeypatch):
    """整体一样清晰时，脸更清楚的那张客观分更高（人像该看脸）。"""
    from src.core import faces
    face = {os.path.join(tmp, "sharp.jpg"): 300.0, os.path.join(tmp, "soft.jpg"): 30.0}
    monkeypatch.setattr(faces, "cached_blur",
                        lambda path, mtime=None: face.get(os.path.abspath(path)))
    sharp = _rec_blur(tmp, "sharp.jpg", 300)
    soft = _rec_blur(tmp, "soft.jpg", 300)
    assert objective_rank(sharp) > objective_rank(soft)


def test_objective_rank_face_weight_applied(tmp, monkeypatch):
    """人脸为主 0.7 / 整体 0.3：脸糊但背景锐的帧会被压下来。"""
    from src.core import faces
    p = os.path.join(tmp, "face.jpg")
    monkeypatch.setattr(faces, "cached_blur", lambda path, mtime=None: 30.0)
    rec = _rec_blur(tmp, "face.jpg", 300)          # 整体 100 分，人脸 10 分
    expect = FACE_SHARPNESS_WEIGHT * 10.0 + (1 - FACE_SHARPNESS_WEIGHT) * 100.0
    assert objective_rank(rec) == pytest.approx(expect)


def test_objective_rank_exposure_penalty_still_applies(tmp, monkeypatch):
    from src.core import faces
    monkeypatch.setattr(faces, "cached_blur", lambda path, mtime=None: None)
    r = _rec_blur(tmp, "dark.jpg", 300)
    r.exposure = {"verdict": "严重欠曝"}
    assert objective_rank(r) == pytest.approx(65.0)   # 100 - 35
