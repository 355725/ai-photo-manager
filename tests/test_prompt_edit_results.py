# -*- coding: utf-8 -*-
"""进度条 + 结果列表 + 点开对比（2026-10-08 新增）。

需求原话：「生成的图片在文件夹里，我还要去翻找、在对比，太麻烦了，
处理加一个进度条，完成自己可以点击预览对比」。

要点：
- 进度条随 `progressed(i, total)` 推进，range 0..total；
- 结果**每出一张就进列表**（不用等全部结束），item 上带原图+结果两个路径；
- 双击结果 → 并排对比窗能真加载两张图；
- 退出时结果缩略图线程也要收尾。
不联网、不花钱（直接调信号，不起真实 API 线程）。
"""
import os

import pytest
from PIL import Image
from PySide6.QtCore import Qt

from src.app.widgets.prompt_edit_page import _CompareDialog, PromptEditPage
from src.config.settings import SettingsManager


@pytest.fixture
def page(qapp):
    pg = PromptEditPage(SettingsManager())
    yield pg
    pg.stop_worker()


@pytest.fixture
def two(tmp_path):
    out = []
    for i in range(2):
        p = tmp_path / f"src{i}.jpg"
        Image.new("RGB", (400, 300), (100 + i * 40, 90, 70)).save(p, quality=90)
        out.append(str(p))
    return out


@pytest.fixture
def results(tmp_path):
    out = []
    for i in range(2):
        p = tmp_path / f"AI显影_修图_src{i}.jpg"
        Image.new("RGB", (400, 300), (30, 60, 120)).save(p, quality=90)
        out.append(str(p))
    return out


# ---------------- 进度条 ----------------

def test_progress_bar_advances(page, two):
    page.set_source(two)
    page._progress.setRange(0, 2)
    page._on_progress(1, 2)
    assert page._progress.value() == 1
    assert page._progress.maximum() == 2
    page._on_progress(2, 2)
    assert page._progress.value() == 2


def test_progress_bar_resets_on_new_run(page, two, results, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    page.set_source(two)
    page._on_done(two[0], results[0])
    page._progress.setValue(2)
    before = page._result_list.count()
    page._on_run()          # 未配 Key → 弹窗后提前返回（warning 已打桩，不会卡住）
    assert page._progress.value() == 0, "新一轮开始时进度要归零"
    assert page._result_list.count() == before, \
        "新一轮不该把历史结果冲掉（历史要留在列表里）"


# ---------------- 结果列表 ----------------

def test_done_adds_result_row_immediately(page, two, results):
    """每完成一张就该出现在列表里，而不是等全部跑完。"""
    page.set_source(two)
    page._on_done(two[0], results[0])
    assert page._result_list.count() == 1
    item = page._result_list.item(0)
    assert item.data(Qt.UserRole) == two[0], "要记住原图路径"
    assert item.data(Qt.UserRole + 1) == results[0], "要记住结果路径"


def test_result_row_tooltip_shows_both_paths(page, two, results):
    page.set_source(two)
    page._on_done(two[0], results[0])
    tip = page._result_list.item(0).toolTip()
    assert two[0] in tip and results[0] in tip


def test_open_result_dir_uses_result_folder(page, two, results, monkeypatch):
    """「在访达中打开」应指向**结果所在目录**，不是原图目录。"""
    page.set_source(two)
    page._on_done(two[0], results[0])
    seen = {}
    from PySide6.QtGui import QDesktopServices
    monkeypatch.setattr(QDesktopServices, "openUrl",
                        lambda url: seen.setdefault("url", url.toLocalFile()))
    page._open_result_dir()
    assert seen["url"] == os.path.dirname(results[0])


# ---------------- 对比窗 ----------------

def test_compare_dialog_loads_both_images(page, two, results):
    dlg = _CompareDialog(two[0], results[0], page)
    dlg._load()
    labels = [lb for _, lb in dlg._imgs]
    assert all(not lb.pixmap().isNull() for lb in labels), "原图与结果都要显示出"
    dlg.close()


def test_compare_dialog_tolerates_missing_result(page, two, tmp_path):
    """结果文件被手动删了也不能崩。"""
    dlg = _CompareDialog(two[0], str(tmp_path / "gone.jpg"), page)
    dlg._load()
    assert "无法载入" in dlg._imgs[1][1].text()
    dlg.close()


def test_finished_shows_no_file_browser_nag(page, two, results, monkeypatch):
    """全部成功后不该再弹「去文件夹里找」的框——结果已在页面上。"""
    from PySide6.QtWidgets import QMessageBox
    page.set_source(two)
    page._on_done(two[0], results[0])
    page._on_done(two[1], results[1])
    called = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: called.append("warn"))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: called.append("info"))
    page._on_finished(2, [])
    assert not called, f"不该弹框打扰用户，实际弹了 {called}"
    assert "双击" in page._status.text()

# ---------------- 布局别占地方（他的截图反馈） ----------------

def test_empty_page_hides_thumbs_and_progress(qapp):
    """他反馈「布局不舒服」：没照片时空缩略图条白占 112px、空进度条占 18px。
    这两个控件应该**没内容时不显示**。"""
    pg = PromptEditPage(SettingsManager())
    try:
        assert pg._thumbs.isHidden(), "没照片时缩略图条不该占地方"
        assert pg._progress.isHidden(), "没开始处理时进度条不该占地方"
    finally:
        pg.stop_worker()


def test_thumbs_appear_after_adding_photos(qapp, two):
    pg = PromptEditPage(SettingsManager())
    try:
        pg.set_source(two)
        assert not pg._thumbs.isHidden(), "选了照片就该显示缩略图条"
        pg._clear_paths()
        assert pg._thumbs.isHidden(), "清空后要收回去"
    finally:
        pg.stop_worker()


def test_prompt_editor_is_tall_enough(qapp):
    """预置文案 300~500 字，原来编辑框只露 3 行 → 给个最小高度。"""
    pg = PromptEditPage(SettingsManager())
    try:
        assert pg._prompt.minimumHeight() >= 180, "提示词框太矮，看不全文案"
    finally:
        pg.stop_worker()
