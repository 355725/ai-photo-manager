"""拍摄时间（EXIF）读取/缓存/排序 测试。

注意：缓存默认写在用户真实的应用数据目录，测试必须把 `_store_path` 重定向到
临时目录（并清空内存缓存），绝不碰用户数据。
"""
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image

from src.core import shoot_time


@pytest.fixture
def st(tmp_path, monkeypatch):
    """把缓存重定向到 tmp，并清空内存态。"""
    monkeypatch.setattr(shoot_time, "_store_path", lambda: str(tmp_path / "shoot_times.json"))
    shoot_time.reset_cache_for_tests()
    yield shoot_time
    shoot_time.reset_cache_for_tests()


def _jpeg(path, taken="2026:09:15 10:30:00"):
    im = Image.new("RGB", (120, 90), (90, 90, 90))
    if taken:
        exif = Image.Exif()
        exif.get_ifd(0x8769)[0x9003] = taken
        im.save(path, quality=85, exif=exif)
    else:
        im.save(path, quality=85)
    return str(path)


# --------------------------------------------------------------------------- #
# 读取
# --------------------------------------------------------------------------- #
def test_read_shoot_time_normalizes(st, tmp_path):
    p = _jpeg(tmp_path / "a.jpg")
    assert st.read_shoot_time(p) == "2026-09-15 10:30:00"


def test_read_shoot_time_without_exif_returns_empty(st, tmp_path):
    p = _jpeg(tmp_path / "plain.jpg", taken=None)
    assert st.read_shoot_time(p) == ""


def test_read_shoot_time_missing_file_is_safe(st):
    assert st.read_shoot_time("/definitely/not/here.jpg") == ""


def test_read_shoot_time_swallows_exceptions(st, monkeypatch):
    def boom(_p):
        raise RuntimeError("读挂了")

    monkeypatch.setattr(st, "extract_exif", boom)
    assert st.read_shoot_time("/whatever.jpg") == ""


# --------------------------------------------------------------------------- #
# 缓存
# --------------------------------------------------------------------------- #
def test_get_caches_and_persists(st, tmp_path, monkeypatch):
    calls = {"n": 0}

    def fake_extract(_p):
        calls["n"] += 1
        return {"datetime_taken": "2021:05:06 07:08:09"}

    monkeypatch.setattr(st, "extract_exif", fake_extract)
    p = str(tmp_path / "x.jpg")
    assert st.get(p) == "2021-05-06 07:08:09"
    assert calls["n"] == 1
    assert st.get(p) == "2021-05-06 07:08:09"
    assert calls["n"] == 1, "第二次应命中内存缓存，不再读盘"
    assert st.cached(p) == "2021-05-06 07:08:09"


def test_warm_writes_store_and_second_pass_reads_nothing(st, tmp_path, monkeypatch):
    calls = {"n": 0}

    def fake_extract(_p):
        calls["n"] += 1
        return {"datetime_taken": "2020:01:02 03:04:05"}

    monkeypatch.setattr(st, "extract_exif", fake_extract)
    paths = [str(tmp_path / f"p{i}.jpg") for i in range(3)]

    got = st.warm(paths)
    assert len(got) == 3 and calls["n"] == 3
    store = json.load(open(st._store_path(), encoding="utf-8"))
    assert len(store) == 3

    # 清掉内存缓存，模拟「下次打开应用」：应从磁盘缓存命中，零 EXIF 读取
    st.reset_cache_for_tests()
    calls["n"] = 0
    got2 = st.warm(paths)
    assert len(got2) == 3
    assert calls["n"] == 0, "第二次应完全走磁盘缓存"
    assert set(st.cached_many(paths)) == set(paths)


def test_mtime_change_invalidates_cache(st, tmp_path, monkeypatch):
    """照片被编辑/旋转后 mtime 变化 → 旧的拍摄时间必须作废并重读。"""
    vals = iter(["2019:01:01 00:00:00", "2024:12:31 23:59:59"])
    monkeypatch.setattr(st, "extract_exif", lambda _p: {"datetime_taken": next(vals)})
    p = str(tmp_path / "m.jpg")
    Image.new("RGB", (8, 8), (1, 1, 1)).save(p)

    os.utime(p, (1000, 1000))
    assert st.get(p) == "2019-01-01 00:00:00"
    assert st.get(p) == "2019-01-01 00:00:00"      # 命中缓存

    os.utime(p, (2000, 2000))                       # 文件变了 → mtime 变
    assert st.get(p) == "2024-12-31 23:59:59"       # 旧值作废，重新读取
    assert st.cached(p) == "2024-12-31 23:59:59"


def test_cached_returns_none_on_miss(st, tmp_path):
    assert st.cached(str(tmp_path / "nope.jpg")) is None
    assert st.cached_many([str(tmp_path / "nope.jpg")]) == {}


def test_warm_respects_should_stop(st, tmp_path, monkeypatch):
    calls = {"n": 0}

    def fake_extract(_p):
        calls["n"] += 1
        return {"datetime_taken": "2020:01:02 03:04:05"}

    monkeypatch.setattr(st, "extract_exif", fake_extract)
    paths = [str(tmp_path / f"s{i}.jpg") for i in range(5)]
    got = st.warm(paths, should_stop=lambda: calls["n"] >= 2)
    assert calls["n"] == 2 and len(got) == 2


def test_warm_reports_progress(st, tmp_path, monkeypatch):
    monkeypatch.setattr(st, "extract_exif", lambda _p: {"datetime_taken": "2020:01:02 03:04:05"})
    seen = []
    paths = [str(tmp_path / f"q{i}.jpg") for i in range(3)]
    st.warm(paths, progress_cb=lambda d, t: seen.append((d, t)))
    assert seen == [(1, 3), (2, 3), (3, 3)]


# --------------------------------------------------------------------------- #
# 排序键
# --------------------------------------------------------------------------- #
def test_sort_key_puts_shoot_time_first_and_newest_first():
    a = ("2020-01-01 00:00:00", 99999.0)
    b = ("2025-01-01 00:00:00", 1.0)
    none_old = ("", 100.0)
    none_new = ("", 900.0)
    rows = sorted([a, b, none_old, none_new], key=lambda r: shoot_time.sort_key(*r), reverse=True)
    assert rows[0] == b            # 最新拍摄最前
    assert rows[1] == a
    assert rows[2] == none_new     # 无拍摄信息的按文件时间兜底排在后面
    assert rows[3] == none_old


def test_sort_key_handles_empty_and_none():
    assert shoot_time.sort_key("")[0] == 0
    assert shoot_time.sort_key(None)[0] == 0
    assert shoot_time.sort_key("2020-01-01 00:00:00")[0] == 1


# --------------------------------------------------------------------------- #
# 图库集成：按「拍摄时间」排序
# --------------------------------------------------------------------------- #
PySide6 = pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication  # noqa: E402

from src.app.widgets.gallery_page import SORT_SHOT, SORT_TIME, GalleryPage  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _page(qapp, monkeypatch, tmp_path):
    monkeypatch.setattr(shoot_time, "_store_path", lambda: str(tmp_path / "st.json"))
    shoot_time.reset_cache_for_tests()
    monkeypatch.setattr(GalleryPage, "_start_thumb_loader", lambda self, p, t: None)
    page = GalleryPage()
    return page


def test_gallery_sort_by_shoot_time_order(qapp, monkeypatch, tmp_path):
    page = _page(qapp, monkeypatch, tmp_path)
    p_old, p_new, p_none = (str(tmp_path / n) for n in ("old.jpg", "new.jpg", "none.jpg"))
    page._paths = [p_old, p_none, p_new]
    page._shoot = {p_old: "2019-01-01 00:00:00",
                   p_new: "2026-09-15 10:30:00",
                   p_none: ""}
    page._sort.setCurrentIndex(page._sort.findData(SORT_SHOT))
    visible = page._visible_paths()
    assert visible[0] == p_new, "最新拍摄的应排最前"
    assert visible[1] == p_old
    assert visible[2] == p_none, "无拍摄信息的排最后"
    page.deleteLater()


def test_gallery_file_time_sort_is_separate(qapp, monkeypatch, tmp_path):
    """「文件时间」必须仍是文件 mtime，与拍摄时间互不影响。"""
    page = _page(qapp, monkeypatch, tmp_path)
    a, b = str(tmp_path / "a.jpg"), str(tmp_path / "b.jpg")
    for p in (a, b):
        Image.new("RGB", (10, 10), (1, 2, 3)).save(p)
    os.utime(a, (100, 100))
    os.utime(b, (900, 900))
    page._paths = [a, b]
    page._sort.setCurrentIndex(page._sort.findData(SORT_TIME))
    assert page._visible_paths()[0] == b, "文件时间新→旧"
    page.deleteLater()


def test_gallery_shoot_sort_status_note(qapp, monkeypatch, tmp_path):
    page = _page(qapp, monkeypatch, tmp_path)
    p1, p2 = str(tmp_path / "1.jpg"), str(tmp_path / "2.jpg")
    page._paths = [p1, p2]
    page._shoot = {p1: "2020-01-01 00:00:00", p2: ""}
    page._sort.setCurrentIndex(page._sort.findData(SORT_SHOT))
    note = page._shoot_note()
    assert "按拍摄时间排序" in note and "1/2" in note
    page.deleteLater()


def test_gallery_shoot_note_only_when_sorted_by_shot(qapp, monkeypatch, tmp_path):
    page = _page(qapp, monkeypatch, tmp_path)
    page._paths = [str(tmp_path / "x.jpg")]
    page._sort.setCurrentIndex(page._sort.findData(SORT_TIME))
    assert page._shoot_note() == ""
    page.deleteLater()


def test_gallery_reads_exif_and_differs_from_file_time(qapp, monkeypatch, tmp_path):
    """决定性回归：拍摄时间顺序与文件 mtime 顺序**故意相反**。

    能排出拍摄时间顺序 → 证明真的读了 EXIF（而不是退回 mtime）；
    切到「文件时间」后顺序相反 → 证明两者互不混淆。
    """
    monkeypatch.setattr(shoot_time, "_store_path", lambda: str(tmp_path / "st.json"))
    shoot_time.reset_cache_for_tests()
    monkeypatch.setattr(GalleryPage, "_start_thumb_loader", lambda self, p, t: None)

    def mk(name, taken, mtime):
        p = tmp_path / name
        im = Image.new("RGB", (60, 40), (120, 90, 60))
        if taken:
            ex = Image.Exif()
            ex.get_ifd(0x8769)[0x9003] = taken
            im.save(p, quality=85, exif=ex)
        else:
            im.save(p, quality=85)
        os.utime(p, (mtime, mtime))          # 文件时间刻意与拍摄时间相反
        return str(p)

    a = mk("A.jpg", "2024:01:01 09:00:00", 1000.0)   # 拍摄最新 / 文件最旧
    b = mk("B.jpg", "2021:06:15 09:00:00", 4000.0)   # 拍摄较旧 / 文件最新
    n = mk("N.jpg", None, 2000.0)                    # 无拍摄信息

    from PySide6.QtCore import Qt
    from src.app.widgets.gallery_page import SORT_SHOT as _SHOT, SORT_TIME as _TIME

    page = GalleryPage()
    page._sort.setCurrentIndex(page._sort.findData(_SHOT))
    page._dir_edit.setText(str(tmp_path))
    page._open_folder()                     # 先在后台扫描目录
    # 扫描与 EXIF 读取现在都是异步的：要先等扫描完成，_apply_folder 才会启动 EXIF worker
    assert page._scan_worker is not None
    page._scan_worker.wait(30000)
    qapp.processEvents()
    worker = page._shoot_worker
    assert worker is not None, "按拍摄时间排序时应启动后台读取"
    worker.wait(30000)
    qapp.processEvents()

    def order():
        rows = sorted(page._row_of.values())    # 跳过日期分组头行
        return [os.path.basename(page._grid.item(i).data(Qt.UserRole)) for i in rows]

    assert order() == ["A.jpg", "B.jpg", "N.jpg"], order()
    page._sort.setCurrentIndex(page._sort.findData(_TIME))
    assert order() == ["B.jpg", "N.jpg", "A.jpg"], order()
    page.deleteLater()

