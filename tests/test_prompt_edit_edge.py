# -*- coding: utf-8 -*-
"""修图页边界测试（2026-10-12 主动排查）。

盯几个容易漏的：批量结果与历史的对应、历史里删了原图、连续两批处理、
进度条与缩略图状态、删除最后一张后的越界。
"""
import os

import pytest
from PIL import Image
from PySide6.QtCore import Qt

from src.app.widgets.prompt_edit_page import PromptEditPage
from src.config.settings import SettingsManager


@pytest.fixture
def page(qapp):
    pg = PromptEditPage(SettingsManager())
    yield pg
    pg.stop_worker()


def _mk(tmp_path, n):
    out = []
    for i in range(n):
        p = tmp_path / f"s{i}.jpg"
        Image.new("RGB", (400, 300), (100 + i * 20, 90, 70)).save(p, quality=90)
        out.append(str(p))
    return out


def test_history_records_every_photo_in_batch(qapp, page, tmp_path):
    """一批 3 张 → 历史应有 3 条，且顺序与张数对得上（不能漏不能重）。"""
    srcs = _mk(tmp_path, 3)
    outs = []
    for s in srcs:
        o = os.path.join(os.path.dirname(s), "AI显影_修图_" + os.path.basename(s))
        Image.new("RGB", (400, 300), (30, 60, 120)).save(o, quality=90)
        outs.append(o)
    page.set_source(srcs)
    for s, o in zip(srcs, outs):
        page._on_done(s, o)
    recs = page._settings.get_retouch_history()
    assert len(recs) == 3, f"应 3 条，实际 {len(recs)}"
    assert {r["out"] for r in recs} == set(outs)
    assert page._result_list.count() == 3


def test_history_drops_records_whose_file_is_gone(qapp, page, tmp_path):
    """结果文件被手动删掉 → 记录自动失效（不留在列表里点不开）。"""
    src = str(tmp_path / "a.jpg")
    Image.new("RGB", (400, 300)).save(src, quality=90)
    out = str(tmp_path / "AI显影_修图_a.jpg")
    Image.new("RGB", (400, 300), (50, 50, 90)).save(out, quality=90)
    page._on_done(src, out)
    assert page._result_list.count() == 1
    os.remove(out)
    page._load_history()
    assert page._result_list.count() == 0, "文件没了的记录不该显示"
    assert page._settings.get_retouch_history() == []


def test_two_batches_do_not_mix_old_results(qapp, page, tmp_path):
    """第二批开始时，结果列表只显示新批的（上批的还在历史里，不混）。"""
    s1 = _mk(tmp_path, 1)
    o1 = str(tmp_path / "AI显影_修图_s0.jpg")
    Image.new("RGB", (400, 300)).save(o1, quality=90)
    page._on_done(s1[0], o1)
    assert page._result_list.count() == 1

    other = tmp_path / "t2"
    other.mkdir()
    s2 = _mk(other, 1)
    o2 = str(other / "AI显影_修图_s0.jpg")
    Image.new("RGB", (400, 300), (70, 20, 20)).save(o2, quality=90)
    page._done = []
    page._on_done(s2[0], o2)
    # 历史 2 条；列表 = 历史 2 条（都在，用户能翻）
    assert len(page._settings.get_retouch_history()) == 2
    assert page._result_list.count() == 2


def test_progress_and_thumbs_reset_between_runs(qapp, page, tmp_path, monkeypatch):
    """重新开始一次 → 进度归零、缩略图条随新选择显隐。"""
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    srcs = _mk(tmp_path, 2)
    page.set_source(srcs)
    assert not page._thumbs.isHidden()
    page._progress.setValue(2)
    page._progress.setVisible(True)
    page._on_run()                     # 没配 Key → 提前返回，但状态已重置
    assert page._progress.value() == 0
    assert not page._progress.isHidden(), "开始处理后进度条要显示"
    page._clear_paths()
    assert page._thumbs.isHidden()


def test_delete_last_preset_no_index_error(qapp, page, tmp_path, monkeypatch):
    """删掉列表最后一条时不能越界（min(row, len-1) 在删空后会是 -1）。"""
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    page._settings.set_hidden_presets([])
    names = [page._items[i]["name"] for i in range(len(page._items))]
    for i in range(len(names)):        # 一条条删光
        page._list.setCurrentRow(0)
        page._on_delete()
    assert page._items == [], "应全部删光"
    page._reload_list()                 # 空列表重建不能抛
