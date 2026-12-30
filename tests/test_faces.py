# -*- coding: utf-8 -*-
"""人脸数（macOS Vision）与缓存：只报「测出来」的结果，测不出就报 UNKNOWN，不猜。"""
import json
import os

import pytest
from PIL import Image

from src.core import faces


@pytest.fixture
def store(tmp_path):
    f = tmp_path / "face_counts.json"
    faces._store_path = lambda: str(f)
    faces.reset_cache_for_tests()
    yield str(f)
    faces.reset_cache_for_tests()


def _plain_image(path, size=(160, 120), color=(120, 140, 160)):
    Image.new("RGB", size, color).save(path, quality=90)
    return path


def test_available_reports_bool(store):
    assert isinstance(faces.available(), bool)


def test_plain_image_has_no_faces(store, tmp_path):
    p = _plain_image(str(tmp_path / "plain.jpg"))
    n = faces.read_faces(p)
    assert n == 0, "纯色图不该检出人脸（检不出则应为 UNKNOWN=-1）"


def test_get_persists_single_result(store, tmp_path):
    """单张 get() 也要落盘：否则这次检测结果重开应用就没了。"""
    p = _plain_image(str(tmp_path / "a.jpg"))
    n = faces.get(p)
    assert n == 0
    assert faces.cached(p) == 0, "写入后应命中缓存"
    with open(store, "r", encoding="utf-8") as f:
        assert json.load(f)[p]["n"] == 0
    faces.reset_cache_for_tests()
    assert faces.cached(p) == 0, "重开（新进程）也能从磁盘读到"


def test_mtime_change_invalidates_cache(store, tmp_path):
    p = _plain_image(str(tmp_path / "b.jpg"))
    faces.get(p)
    assert faces.cached(p) == 0
    os.utime(p, (0, 0))          # 照片被编辑/替换 → mtime 变，旧值作废
    assert faces.cached(p) is None


def test_warm_reports_progress_and_stops(store, tmp_path):
    pics = [_plain_image(str(tmp_path / f"w{i}.jpg")) for i in range(3)]
    seen = []
    out = faces.warm(pics, progress_cb=lambda d, t: seen.append((d, t)))
    assert set(out) == set(pics)
    assert seen[-1] == (3, 3), "进度回调要报到最后一张"

    # should_stop 立刻为真 → 不检测、返回空
    assert faces.warm([_plain_image(str(tmp_path / "z.jpg"))],
                      should_stop=lambda: True) == {}


def test_unavailable_returns_unknown_and_writes_nothing(store, tmp_path, monkeypatch):
    """缺 Vision 时：单张报 UNKNOWN，批量直接空手而归（不把 UNKNOWN 写进缓存）。"""
    monkeypatch.setattr(faces, "_ready", False)
    p = _plain_image(str(tmp_path / "no_vision.jpg"))
    assert faces.read_faces(p) == faces.UNKNOWN
    assert faces.warm([p]) == {}
    assert faces.cached(p) is None, "依赖缺失不该污染缓存，装上后还要能重算"


def test_missing_file_is_unknown(store, tmp_path):
    assert faces.read_faces(str(tmp_path / "不存在.jpg")) == faces.UNKNOWN


def test_solo_and_group_helpers(store, tmp_path, monkeypatch):
    a = _plain_image(str(tmp_path / "solo.jpg"))
    b = _plain_image(str(tmp_path / "group.jpg"))
    monkeypatch.setattr(faces, "get", lambda p, mtime=None: 1 if p == a else 3)
    assert faces.solo(a) is True and faces.group_shot(a) is False
    assert faces.group_shot(b) is True and faces.solo(b) is False


# ---------------- 人脸区域清晰度（人像优先看脸的数据源）----------------

def _textured_image(path, size=(320, 240)):
    """竖条纹图：边缘强，Laplacian 方差明显 > 0，用来验证人脸区域清晰度。"""
    import numpy as np
    arr = np.zeros((size[1], size[0], 3), dtype=np.uint8)
    arr[:, ::2] = 255
    Image.fromarray(arr).save(path, quality=95)
    return path


def test_face_blur_none_without_boxes(store, tmp_path):
    p = _plain_image(str(tmp_path / "x.jpg"))
    assert faces._face_blur(p, []) is None
    assert faces._face_blur(p, None) is None


def test_measure_records_face_blur_and_caches_it(store, tmp_path, monkeypatch):
    p = _textured_image(str(tmp_path / "face.jpg"))
    monkeypatch.setattr(faces, "_detect",
                        lambda path: (2, [(0.2, 0.2, 0.4, 0.4), (0.6, 0.6, 0.1, 0.1)], None))
    m = faces._measure(p)
    assert m["n"] == 2 and m["blur"] is not None and m["blur"] > 0, "有脸就该算出人脸区域清晰度"
    assert m["box"] == [0.2, 0.2, 0.4, 0.4], "存最大那张脸的框（0.4×0.4 > 0.1×0.1）"

    faces.get(p)                      # 走一遍落盘路径
    assert faces.cached_blur(p) == pytest.approx(m["blur"])
    assert faces.cached_face_box(p) == [0.2, 0.2, 0.4, 0.4]


def test_cached_blur_none_when_no_face_or_unknown(store, tmp_path, monkeypatch):
    p = _plain_image(str(tmp_path / "noface.jpg"))
    monkeypatch.setattr(faces, "_detect", lambda path: (0, [], None))
    faces.get(p)
    assert faces.cached_blur(p) is None, "没有人脸 → 无数据，调用方回退整体清晰度"

    q = _plain_image(str(tmp_path / "unknown.jpg"))
    monkeypatch.setattr(faces, "_detect", lambda path: (faces.UNKNOWN, [], None))
    faces.get(q)
    assert faces.cached_blur(q) is None, "判定不了也不该给清晰度"


def test_cached_blur_ignores_stale_mtime(store, tmp_path, monkeypatch):
    p = _textured_image(str(tmp_path / "stale.jpg"))
    monkeypatch.setattr(faces, "_detect",
                        lambda path: (1, [(0.1, 0.1, 0.5, 0.5)], None))
    faces.get(p)
    assert faces.cached_blur(p) is not None
    os.utime(p, (0, 0))
    assert faces.cached_blur(p) is None, "mtime 变了旧值作废"


# ---------------- 疑似闭眼（保守阈值，仅供人工复核）----------------

def test_eyes_closed_threshold_is_conservative():
    """阈值判定是纯函数：低于阈值才算闭眼，边界值不算，测不出（None）不判。"""
    assert faces.eyes_closed(0.10) is True
    assert faces.eyes_closed(0.149) is True
    assert faces.eyes_closed(faces.EYE_CLOSED_ASPECT) is False, "正好等于阈值不算闭眼"
    assert faces.eyes_closed(0.298) is False, "样本中位数附近必须判为睁眼"
    assert faces.eyes_closed(None) is False, "测不出眼睛 → 不确定，不判闭眼"


def test_cached_eye_roundtrip_and_missing(store, tmp_path, monkeypatch):
    p = _plain_image(str(tmp_path / "eye.jpg"))
    monkeypatch.setattr(faces, "_detect", lambda path: (1, [(0.1, 0.1, 0.4, 0.4)], 0.12))
    faces.get(p)
    assert faces.cached_eye(p) == pytest.approx(0.12)
    assert faces.eyes_closed(faces.cached_eye(p)) is True

    q = _plain_image(str(tmp_path / "noeye.jpg"))
    monkeypatch.setattr(faces, "_detect", lambda path: (0, [], None))
    faces.get(q)
    assert faces.cached_eye(q) is None, "没测到眼睛 → 无数据，不进闭眼筛选"


def test_detect_without_vision_returns_unknown_triple(store, tmp_path, monkeypatch):
    monkeypatch.setattr(faces, "_ready", False)
    n, boxes, eye = faces._detect(str(tmp_path / "x.jpg"))
    assert (n, boxes, eye) == (faces.UNKNOWN, [], None)


# ---------------- 人脸特征（同一人聚类）----------------

def test_cluster_people_groups_same_person(store, tmp_path):
    """同一人的特征（近）并成一组，不同人（远）各成一组。"""
    out = faces.cluster_people([("p1.jpg", [[1.0, 0.0]]),
                                ("p2.jpg", [[1.0, 0.05]]),
                                ("p3.jpg", [[0.0, 1.0]])])
    assert [g["count"] for g in out] == [2, 1], "按张数降序"
    assert sorted(out[0]["paths"]) == ["p1.jpg", "p2.jpg"]
    assert out[0]["cover"] in out[0]["paths"]


def test_cluster_people_group_photo_belongs_to_each_person(store):
    """合影同时属于其中的每个人（同一张出现在多个人的组里）。"""
    out = faces.cluster_people([("group.jpg", [[1.0, 0.0], [0.0, 1.0]])])
    assert len(out) == 2
    assert all(g["paths"] == ["group.jpg"] for g in out)


def test_cluster_people_threshold_boundary(store):
    """距离 <= 阈值才并组；刚好等于阈值算同一人，超一点就分开。"""
    base = [[0.0, 0.0]]
    same = faces.cluster_people([("a.jpg", base),
                                 ("b.jpg", [[0.0, faces.PERSON_DISTANCE]])])
    assert len(same) == 1
    diff = faces.cluster_people([("a.jpg", base),
                                 ("b.jpg", [[0.0, faces.PERSON_DISTANCE + 0.01]])])
    assert len(diff) == 2


def test_cluster_people_skips_empty(store):
    assert faces.cluster_people([("a.jpg", []), ("b.jpg", [None])]) == []


def test_faceprints_cache_roundtrip(store, tmp_path, monkeypatch):
    p = _plain_image(str(tmp_path / "fp.jpg"))
    monkeypatch.setattr(faces, "read_faceprints", lambda path: [[0.1, 0.2, 0.3]])
    assert faces.cached_faceprints(p) is None, "还没算过 → 未命中"
    assert faces.warm_faceprints([p])[p] == [[0.1, 0.2, 0.3]]
    assert faces.cached_faceprints(p) == [[0.1, 0.2, 0.3]]
    faces.reset_cache_for_tests()
    assert faces.cached_faceprints(p) == [[0.1, 0.2, 0.3]], "重开也能从磁盘读到"

    monkeypatch.setattr(faces, "read_faceprints", lambda path: [])
    q = _plain_image(str(tmp_path / "noface.jpg"))
    faces.warm_faceprints([q])
    assert faces.cached_faceprints(q) == [], "确认无人脸 = 空列表（不是未命中）"


def test_cluster_people_merge_pass_removes_order_dependence(store):
    """贪心是单向的：后来的点进了「最近的」簇、把质心拉走，两簇可能停在阈值内。

    算例（阈值 0.35）：0.083 立簇 → 0.494 另立簇 → 0.299 离第二簇更近（0.195）
    就并进去，把第二簇质心拉到 0.3965 → 此时两簇质心距离 0.3135 ≤ 0.35，
    应被合并趟收回成一组（否则同一个人被拆成两组）。
    """
    pts = [0.083, 0.494, 0.299]
    out = faces.cluster_people([(f"p{i}.jpg", [[x]]) for i, x in enumerate(pts)],
                               threshold=0.35)
    assert len(out) == 1 and out[0]["count"] == 3, "合并趟没生效 → 同一人被拆成两组"


def test_merge_close_keeps_far_clusters_apart(store):
    """合并趟不能过头：质心距离超阈值就不该并。"""
    cl = [{"centroid": [0.0], "n": 1, "paths": ["a.jpg"]},
          {"centroid": [0.4], "n": 1, "paths": ["b.jpg"]}]
    assert len(faces._merge_close(cl, 0.35)) == 2
    cl2 = [{"centroid": [0.0], "n": 1, "paths": ["a.jpg"]},
           {"centroid": [0.3], "n": 1, "paths": ["b.jpg"]}]
    merged = faces._merge_close(cl2, 0.35)
    assert len(merged) == 1 and merged[0]["n"] == 2
    assert merged[0]["paths"] == ["a.jpg", "b.jpg"]


def test_cached_face_box_none_without_face(store, tmp_path, monkeypatch):
    """没有人脸 / 判定不了 → 没有人脸框（调用方回退中心裁剪）。"""
    p = _plain_image(str(tmp_path / "nobox.jpg"))
    monkeypatch.setattr(faces, "_detect", lambda path: (0, [], None))
    faces.get(p)
    assert faces.cached_face_box(p) is None

    q = _plain_image(str(tmp_path / "unknown.jpg"))
    monkeypatch.setattr(faces, "_detect", lambda path: (faces.UNKNOWN, [], None))
    faces.get(q)
    assert faces.cached_face_box(q) is None
    assert faces.cached_face_box(str(tmp_path / "never.jpg")) is None, "没缓存过也是 None"


# ---------------- 给人物起名（按质心认领）----------------

def test_person_name_roundtrip_and_match(store):
    c = [0.1, 0.2, 0.3]
    assert faces.match_person_name(c) == "", "还没起名 → 空"
    assert faces.set_person_name(c, "妈妈") is True
    assert faces.match_person_name([0.11, 0.2, 0.3]) == "妈妈", "质心接近就算同一个人"
    assert faces.named_people()[0]["name"] == "妈妈"

    faces.reset_cache_for_tests()
    assert faces.match_person_name(c) == "妈妈", "重开应用也要记得"


def test_person_name_not_matched_when_far(store):
    faces.set_person_name([0.0, 0.0], "老王")
    assert faces.match_person_name([1.0, 1.0]) == "", "离得太远不该认领成同一个人"


def test_person_name_overwrite_and_clear(store):
    c = [0.5, 0.5]
    faces.set_person_name(c, "甲")
    faces.set_person_name(c, "乙")            # 同名覆盖 / 改名
    assert faces.match_person_name(c) == "乙"
    assert len(faces.named_people()) == 1, "同一个质心不该留两个名字"
    assert faces.clear_person_name("乙") is True
    assert faces.match_person_name(c) == ""
    assert faces.clear_person_name("乙") is False, "已经没有了"


def test_person_name_empty_or_no_centroid_rejected(store):
    assert faces.set_person_name([0.1], "  ") is False
    assert faces.set_person_name([], "甲") is False
    assert faces.named_people() == []


def test_person_names_ignores_broken_json(store):
    """名字缓存文件损坏时不该炸，只跳过坏条目（其余照常读）。"""
    # 直接问模块要名字缓存路径——别再靠「和 face_counts 同目录」推（隔离后两者会分开）
    with open(faces._names_path(), "w", encoding="utf-8") as f:
        f.write(json.dumps([{"name": ""}, "字符串", {"centroid": [1.0]},
                            {"name": "好名字", "centroid": [0.2]}]))
    faces.reset_cache_for_tests()
    assert [e["name"] for e in faces.named_people()] == ["好名字"]
