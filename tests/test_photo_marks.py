"""照片标注单元测试：读写、越界收敛、持久化、reject 判定、只读 peek、收藏与旧数据迁移。"""
import json
import os

import pytest

from src.core import photo_marks


@pytest.fixture
def tmp_store(tmp_path):
    f = tmp_path / "photo_marks.json"
    photo_marks._store_path = lambda: str(f)
    photo_marks.reset_cache_for_tests()
    yield str(f)
    photo_marks.reset_cache_for_tests()


def test_set_and_get(tmp_store):
    p = "/tmp/photos/a.jpg"
    assert photo_marks.get(p) == {"stars": 0, "flag": "", "color": "", "fav": False, "exported": False}
    photo_marks.set_stars(p, 4)
    photo_marks.set_flag(p, "pick")
    photo_marks.set_color(p, "red")
    photo_marks.set_fav(p, True)
    assert photo_marks.get(p) == {"stars": 4, "flag": "pick", "color": "red", "fav": True, "exported": False}


def test_stars_clamped(tmp_store):
    p = "/tmp/photos/b.jpg"
    photo_marks.set_stars(p, 9)
    assert photo_marks.get(p)["stars"] == 5
    photo_marks.set_stars(p, -3)
    assert photo_marks.get(p)["stars"] == 0
    photo_marks.set_stars(p, "x")
    assert photo_marks.get(p)["stars"] == 0


def test_invalid_flag_ignored(tmp_store):
    p = "/tmp/photos/c.jpg"
    photo_marks.set_flag(p, "nonsense")
    assert photo_marks.get(p)["flag"] == ""


def test_persisted_to_disk(tmp_store):
    p = "/tmp/photos/d.jpg"
    photo_marks.set_flag(p, "reject")
    with open(tmp_store, "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data[p]["flag"] == "reject"
    photo_marks.reset_cache_for_tests()
    assert photo_marks.is_rejected(p) is True


def test_is_rejected_only_for_reject_flag(tmp_store):
    ok = "/tmp/photos/ok.jpg"
    no = "/tmp/photos/no.jpg"
    photo_marks.set_flag(ok, "pick")
    photo_marks.set_flag(no, "reject")
    assert photo_marks.is_rejected(ok) is False
    assert photo_marks.is_rejected(no) is True


def test_peek_does_not_create_entry(tmp_store):
    """批量只读（网格画角标）绝不能给未标注照片落一条空记录，否则 json 被撑爆。"""
    p = "/tmp/photos/unmarked.jpg"
    assert photo_marks.peek(p) == {"stars": 0, "flag": "", "color": "", "fav": False, "exported": False}
    assert p not in photo_marks._load()      # 内存 store 不插入空条目
    assert not os.path.exists(tmp_store)     # 也不落盘（get 会写，peek 不会）


def test_peek_reads_existing(tmp_store):
    p = "/tmp/photos/marked.jpg"
    photo_marks.set_flag(p, "pick")
    photo_marks.set_color(p, "blue")
    assert photo_marks.peek(p) == {"stars": 0, "flag": "pick", "color": "blue", "fav": False, "exported": False}


def test_set_fav_roundtrip(tmp_store):
    """收藏开关往返 + 落盘 + 重读；取消收藏后 fav 回到 False。"""
    p = "/tmp/photos/fav.jpg"
    photo_marks.set_fav(p, True)
    assert photo_marks.peek(p)["fav"] is True
    with open(tmp_store, "r", encoding="utf-8") as f:
        assert json.load(f)[p]["fav"] is True
    photo_marks.reset_cache_for_tests()
    assert photo_marks.peek(p)["fav"] is True
    photo_marks.set_fav(p, False)
    assert photo_marks.peek(p)["fav"] is False


def test_peek_does_not_create_fav_entry(tmp_store):
    """收藏也是 peek 只读：未标注照片不会因为读 fav 而多出一条空记录。"""
    p = "/tmp/photos/no-fav.jpg"
    assert photo_marks.peek(p)["fav"] is False
    assert p not in photo_marks._load()
    assert not os.path.exists(tmp_store)


def test_fav_independent_from_flag(tmp_store):
    """收藏与 pick 旗标相互独立：改收藏不动旗标，反之亦然。"""
    p = "/tmp/photos/independent.jpg"
    photo_marks.set_flag(p, "pick")
    photo_marks.set_fav(p, True)
    assert photo_marks.peek(p)["flag"] == "pick"
    photo_marks.set_fav(p, False)
    assert photo_marks.peek(p)["flag"] == "pick"
    photo_marks.set_flag(p, "")
    assert photo_marks.peek(p)["flag"] == ""
    photo_marks.set_flag(p, "reject")
    photo_marks.set_fav(p, True)
    assert photo_marks.is_rejected(p) is True
    assert photo_marks.peek(p)["fav"] is True


# ---------------- 旧数据一次性迁移（SettingsManager → photo_marks）----------------

def _legacy_settings():
    """构造 SettingsManager，并把旧版 key 名取自生产常量（避免测试另抄一份）。"""
    from src.config.settings import SettingsManager
    return SettingsManager()


def test_migration_moves_legacy_annotations(tmp_store):
    s = _legacy_settings()
    a, b = "/tmp/photos/legacy-a.jpg", "/tmp/photos/legacy-b.jpg"
    s._qs.setValue(s._legacy_rating_tag, json.dumps({a: 4, b: 2}))
    s._qs.setValue(s._legacy_fav_tag, json.dumps({a: 1}))
    assert s.migrate_annotations_to_photo_marks() == 3
    assert photo_marks.peek(a)["stars"] == 4
    assert photo_marks.peek(a)["fav"] is True
    assert photo_marks.peek(b)["stars"] == 2
    assert photo_marks.peek(b)["fav"] is False


def test_migration_is_idempotent(tmp_store):
    """第二次调用不重复搬（标记已置位，返回 0，数据不变）。"""
    s = _legacy_settings()
    p = "/tmp/photos/idem.jpg"
    s._qs.setValue(s._legacy_rating_tag, json.dumps({p: 5}))
    assert s.migrate_annotations_to_photo_marks() == 1
    assert s.migrate_annotations_to_photo_marks() == 0
    assert photo_marks.peek(p)["stars"] == 5


def test_migration_skips_empty_and_invalid(tmp_store):
    """只搬有标注的条目：0 星 / 非法值 / 收藏为假都不产生空条目。"""
    s = _legacy_settings()
    s._qs.setValue(s._legacy_rating_tag, json.dumps({"/tmp/photos/z.jpg": 0,
                                                     "/tmp/photos/x.jpg": "bad"}))
    s._qs.setValue(s._legacy_fav_tag, json.dumps({"/tmp/photos/n.jpg": 0}))
    assert s.migrate_annotations_to_photo_marks() == 0
    assert photo_marks._load() == {}


def test_migration_does_not_overwrite_existing_marks(tmp_store):
    """只补空位：已有的字段不许被旧 QSettings 副本覆盖，空缺的字段才补。"""
    s = _legacy_settings()
    a = "/tmp/photos/keep-a.jpg"
    b = "/tmp/photos/keep-b.jpg"
    photo_marks.set_stars(a, 5)          # 新存储里用户自己打的 5 星
    photo_marks.set_fav(b, True)         # b 只有收藏、没有星级
    s._qs.setValue(s._legacy_rating_tag, json.dumps({a: 1, b: 3}))   # 旧副本不一致
    s._qs.setValue(s._legacy_fav_tag, json.dumps({b: 1}))

    moved = s.migrate_annotations_to_photo_marks()
    assert moved == 1, "只有 b 的星级是空的，该补的只有它"
    assert photo_marks.peek(a)["stars"] == 5, "a 已有 5 星，旧副本的 1 星不许覆盖"
    assert photo_marks.peek(b)["fav"] is True, "b 已有收藏，旧副本不许动它"
    assert photo_marks.peek(b)["stars"] == 3, "b 缺星级，旧副本补上"


def test_migration_fills_only_the_empty_field(tmp_store):
    """同一张照片：新存储缺的字段补上，已有的字段不动。"""
    s = _legacy_settings()
    p = "/tmp/photos/mixed.jpg"
    photo_marks.set_fav(p, True)         # 已有收藏、没有星级
    s._qs.setValue(s._legacy_rating_tag, json.dumps({p: 4}))

    assert s.migrate_annotations_to_photo_marks() == 1
    assert photo_marks.peek(p)["stars"] == 4 and photo_marks.peek(p)["fav"] is True


def test_migration_failure_does_not_block_startup(tmp_store, monkeypatch):
    """写盘失败时不置迁移标记（下次启动重试），也不抛异常让应用起不来。"""
    s = _legacy_settings()
    p = "/tmp/photos/broken.jpg"
    s._qs.setValue(s._legacy_rating_tag, json.dumps({p: 5}))

    def boom(*a, **k):
        raise OSError("磁盘已满")

    monkeypatch.setattr(photo_marks, "set_stars", boom)
    assert s.migrate_annotations_to_photo_marks() == 0, "失败不该假装成功"
    assert not s._qs.value(s._annotation_migrated_tag, False), \
        "失败不置标记，下次启动才会重试"
