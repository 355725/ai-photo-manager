"""分析页精选表缩略图必须后台生成（回归：主线程循环 make_thumbnail 会卡死界面）。

背景：`_fill_t1` 原来在主线程逐行 `make_thumbnail()`；精选上百张（尤其 RAW）时
界面会卡住十几秒到几十秒。现在表格先出文字、缩略图由后台线程逐张回填。
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time

from PIL import Image
from PySide6.QtWidgets import QTableWidget

from src.app.widgets import analysis_page as ap


class _Rec:
    def __init__(self, path, name):
        self.path = path
        self.name = name
        self.total_score = 88.0
        self.ai = {"category": "风景", "review": "构图稳"}


def _has_pixmap(lbl):
    pm = lbl.pixmap()
    return pm is not None and not pm.isNull()


def _mk(path):
    Image.new("RGB", (64, 48), (20, 30, 40)).save(path)
    return path


def _table():
    """和页面里的精选表同构（7 列），否则 setItem/cellWidget 会被静默丢弃。"""
    return QTableWidget(0, 7)


def test_fill_t1_returns_immediately_and_fills_thumbs_later(qapp, monkeypatch, tmp_path):
    paths = [_mk(str(tmp_path / f"a{i}.jpg")) for i in range(4)]

    calls = []
    real = ap.make_thumbnail

    def slow(path, size=512):
        calls.append(path)
        time.sleep(0.05)
        return real(path, size=size)

    monkeypatch.setattr(ap, "make_thumbnail", slow)

    page = ap.AnalysisPage()
    table = _table()
    recs = [_Rec(p, os.path.basename(p)) for p in paths]
    try:
        t0 = time.time()
        page._fill_t1(table, recs)
        elapsed = time.time() - t0
        assert elapsed < 0.2, f"填表不应等缩略图（实际 {elapsed:.2f}s）"
        assert table.rowCount() == 4
        assert table.item(0, 2).text() == "a0.jpg", "文字列要立刻可读"
        assert page._thumb_worker is not None

        deadline = time.time() + 15
        while time.time() < deadline:
            qapp.processEvents()
            if all(_has_pixmap(table.cellWidget(r, 1)) for r in range(4)):
                break
            time.sleep(0.02)

        assert len(calls) == 4, "4 张都应生成缩略图"
        for r in range(4):
            assert _has_pixmap(table.cellWidget(r, 1)), f"第 {r} 行缩略图没贴上"
    finally:
        page.wait_worker(5000)      # 失败也要收尾，否则页面析构会销毁运行中的 QThread
        page.deleteLater()


def test_refill_invalidates_stale_thumb_results(qapp, tmp_path):
    """重新填表后，旧线程的迟到结果必须丢弃（token 校验），且旧线程要被收尾。"""
    p = _mk(str(tmp_path / "b.jpg"))
    page = ap.AnalysisPage()
    t1, t2 = _table(), _table()
    try:
        page._fill_t1(t1, [_Rec(p, "b.jpg")])
        stale_token = page._thumb_token
        page._fill_t1(t2, [_Rec(p, "b.jpg")])
        assert page._thumb_token == stale_token + 1

        page._on_thumb_ready(stale_token, 0, b"not-a-jpeg", t2)
        assert not _has_pixmap(t2.cellWidget(0, 1)), "过期 token 的结果不能贴图"
    finally:
        assert page.wait_worker(5000) is True
        page.deleteLater()