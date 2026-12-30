"""选片核心测试：本地扫描、自动预选、相似组和安全移动。

刻意不测 Qt 界面；这里验证会影响照片文件的纯业务逻辑。
"""
import os
import shutil

import numpy as np
from PIL import Image

from src.core.culling.session import CullItem, KEEP, PENDING, REJECT, CullSession
from src.core.culling.thumb_cache import ThumbCache
from src.core.record import PhotoRecord


def _photo(path, color=(120, 120, 120), noise=False):
    if noise:
        arr = np.random.default_rng(1).integers(
            0, 256, (320, 480, 3), dtype=np.uint8)
        Image.fromarray(arr).save(path)
    else:
        Image.new("RGB", (480, 320), color).save(path)


def _item(path, blur=100.0, reasons=()):
    return CullItem(rec=PhotoRecord(path=str(path), blur=blur), reasons=list(reasons))


def test_auto_decide_keeps_sharpest_two_in_each_group(tmp_path):
    session = CullSession(str(tmp_path))
    for name, blur in (("a.jpg", 10), ("b.jpg", 80), ("c.jpg", 130), ("d.jpg", 200)):
        session.items.append(
            CullItem(rec=PhotoRecord(path=str(tmp_path / name), blur=blur)))
    session.groups = [[0, 1, 2, 3]]
    session.auto_decide(keep_per_group=2)

    assert [it.decision for it in session.items] == [PENDING, PENDING, KEEP, KEEP]
    assert all(it.auto for it in session.items)


def test_auto_decide_rejects_hard_problems_but_not_mild_exposure(tmp_path):
    session = CullSession(str(tmp_path))
    session.items = [
        _item(tmp_path / "blur.jpg", reasons=("模糊",)),
        _item(tmp_path / "dark.jpg", reasons=("严重欠曝",)),
        _item(tmp_path / "copy.jpg", reasons=("完全重复",)),
        _item(tmp_path / "night.jpg", reasons=("欠曝",)),
    ]
    session.auto_decide()

    assert [it.decision for it in session.items] == [REJECT, REJECT, REJECT, PENDING]


def test_exact_duplicates_are_marked_after_scan(tmp_path):
    first = tmp_path / "first.jpg"
    second = tmp_path / "second.jpg"
    _photo(first, noise=True)
    shutil.copy2(first, second)

    session = CullSession(str(tmp_path))
    items = session.scan([str(first), str(second)])

    assert items[0].rec.md5 == items[1].rec.md5
    assert "完全重复" not in items[0].reasons
    assert "完全重复" in items[1].reasons
    assert items[1].rec.dup_of == str(first)


def test_build_groups_detects_identical_images(tmp_path):
    first = tmp_path / "first.jpg"
    second = tmp_path / "second.jpg"
    _photo(first, noise=True)
    shutil.copy2(first, second)

    session = CullSession(str(tmp_path))
    session.scan([str(first), str(second)])
    groups = session.build_groups("极严")

    assert groups == [[0, 1]]
    assert [it.group for it in session.items] == [0, 0]


def test_set_group_keep_count_marks_best_as_keep_and_rest_as_reject(tmp_path):
    session = CullSession(str(tmp_path))
    session.items = [
        _item(tmp_path / "a.jpg", blur=20),
        _item(tmp_path / "b.jpg", blur=50),
        _item(tmp_path / "c.jpg", blur=90),
        _item(tmp_path / "d.jpg", blur=10, reasons=("模糊",)),
    ]
    session.groups = [[0, 1, 2, 3]]
    for item in session.items:
        item.group = 0

    session.set_group_keep_count(0, 2)

    assert [it.decision for it in session.items] == [REJECT, KEEP, KEEP, REJECT]
    assert all(it.auto is False for it in session.items)


def test_clear_group_decisions_restores_pending_except_hard_rejects(tmp_path):
    session = CullSession(str(tmp_path))
    session.items = [
        _item(tmp_path / "a.jpg", blur=20),
        _item(tmp_path / "b.jpg", blur=50),
        _item(tmp_path / "c.jpg", blur=10, reasons=("模糊",)),
    ]
    session.groups = [[0, 1, 2]]
    for item in session.items:
        item.group = 0
    session.set_group_keep_count(0, 1)

    session.clear_group_decisions(0)

    assert [it.decision for it in session.items] == [PENDING, PENDING, REJECT]
    assert all(it.auto is False for it in session.items)


def test_apply_moves_only_rejected_and_preserves_relative_path(tmp_path):
    root = tmp_path / "shoot"
    nested = root / "day-1"
    nested.mkdir(parents=True)
    keep = root / "keep.jpg"
    reject = nested / "reject.jpg"
    _photo(keep)
    _photo(reject)

    session = CullSession(str(root))
    session.items = [
        _item(keep),
        _item(reject),
    ]
    session.set_decision(1, REJECT)
    moved, failed = session.apply()

    assert moved == 1
    assert failed == []
    assert keep.exists()
    assert not reject.exists()
    assert (root / "已淘汰" / "day-1" / "reject.jpg").exists()


def test_drop_missing_reindexes_remaining_similarity_groups(tmp_path):
    root = tmp_path / "shoot"
    root.mkdir()
    paths = [root / f"{name}.jpg" for name in ("a", "b", "c")]
    for path in paths:
        _photo(path)

    session = CullSession(str(root))
    session.items = [_item(path) for path in paths]
    session.groups = [[0, 1, 2]]
    for item in session.items:
        item.group = 0
    session.set_decision(1, REJECT)
    moved, failed = session.apply()
    removed = session.drop_missing()

    assert moved == 1 and failed == [] and removed == 1
    assert [item.name for item in session.items] == ["a.jpg", "c.jpg"]
    assert session.groups == [[0, 1]]
    assert [item.group for item in session.items] == [0, 0]


def test_apply_never_overwrites_same_destination_name(tmp_path):
    root = tmp_path / "shoot"
    root.mkdir()
    source = root / "photo.jpg"
    _photo(source)
    old = root / "已淘汰" / "photo.jpg"
    old.parent.mkdir()
    old.write_bytes(b"old-original")

    session = CullSession(str(root))
    session.items = [_item(source)]
    session.set_decision(0, REJECT)
    moved, failed = session.apply()

    assert moved == 1 and failed == []
    assert old.read_bytes() == b"old-original"
    assert (root / "已淘汰" / "photo_1.jpg").exists()


def test_restore_last_move_puts_photo_back_to_original_path(tmp_path):
    root = tmp_path / "shoot"
    root.mkdir()
    source = root / "photo.jpg"
    _photo(source)

    session = CullSession(str(root))
    session.items = [_item(source)]
    session.set_decision(0, REJECT)
    moved, failed = session.apply()
    restored, restore_failed = session.restore_last_move()

    assert moved == 1 and failed == []
    assert restored == 1 and restore_failed == []
    assert source.exists()
    assert session.has_restore_point() is False


def test_restore_last_move_never_overwrites_existing_original_path(tmp_path):
    root = tmp_path / "shoot"
    root.mkdir()
    source = root / "photo.jpg"
    _photo(source)

    session = CullSession(str(root))
    session.items = [_item(source)]
    session.set_decision(0, REJECT)
    session.apply()

    _photo(source, color=(10, 20, 30))
    restored, failed = session.restore_last_move()

    assert restored == 1 and failed == []
    assert source.exists()
    assert (root / "photo_1.jpg").exists()


def test_manual_decision_overrides_auto(tmp_path):
    session = CullSession(str(tmp_path))
    session.items = [_item(tmp_path / "a.jpg", reasons=("模糊",))]
    session.auto_decide()
    assert session.items[0].decision == REJECT
    session.set_decision(0, KEEP)
    assert session.items[0].decision == KEEP
    assert session.items[0].auto is False


def test_thumb_cache_reuses_disk_entry_without_second_decode(tmp_path, monkeypatch):
    image = tmp_path / "photo.jpg"
    _photo(image, noise=True)
    cache_dir = tmp_path / "cache"
    cache = ThumbCache(size=100, root=cache_dir)
    first = cache.get(str(image))
    assert first

    other = ThumbCache(size=100, root=cache_dir)
    import src.core.culling.thumb_cache as thumbs
    monkeypatch.setattr(thumbs, "make_thumbnail", lambda *_args, **_kw: None)
    assert other.get(str(image)) == first
