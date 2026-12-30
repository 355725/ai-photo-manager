# -*- coding: utf-8 -*-
"""AI 修图历史 + 布局不被挤压（2026-10-08 新增）。

需求原话：
1)「添加历史生成的图库，关闭软件，下次打开还能看到之前生成的，
   并能查到它是用哪一个提示词」→ 历史必须**落盘**，且带提示词名/全文/模型/时间；
2)「这个都挤成一块了，我看不到了」→ 上半（提示词库+编辑）与下半（结果）
   必须用 QSplitter，且上半有最小高度保证不被压扁。

铁律：**清空历史只删记录，绝不能删磁盘上的图片**（测试里专门盯这条）。
"""
import os

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from src.app.widgets.prompt_edit_page import PromptEditPage
from src.config.settings import SettingsManager


@pytest.fixture
def assets(tmp_path):
    src = tmp_path / "src.jpg"
    Image.new("RGB", (400, 300), (90, 90, 90)).save(src, quality=90)
    out = tmp_path / "AI显影_修图_src.jpg"
    Image.new("RGB", (400, 300), (40, 80, 140)).save(out, quality=90)
    return str(src), str(out)


def _page():
    return PromptEditPage(SettingsManager())


# ---------------- 落盘 ----------------

def test_done_persists_history_with_prompt(qapp, assets):
    src, out = assets
    pg = _page()
    try:
        pg.set_source([src])
        pg._list.setCurrentRow(0)                 # 选中预置第一条提示词
        prompt_name = pg._items[0]["name"]
        pg._on_done(src, out)
        recs = pg._settings.get_retouch_history()
        assert len(recs) == 1, "完成一张就该落一条历史"
        r = recs[0]
        assert r["out"] == out and r["src"] == src
        assert r["prompt_name"] == prompt_name, "必须记下用的是哪条提示词"
        assert r["prompt"], "提示词全文也要存，事后查得到"
        assert r["ts"] > 0
    finally:
        pg.stop_worker()


def test_history_reappears_after_restart(qapp, assets):
    """关掉软件再打开：新建一个页面实例就等于「重启」。"""
    src, out = assets
    pg = _page()
    try:
        pg.set_source([src])
        pg._list.setCurrentRow(0)
        pg._on_done(src, out)
        name = pg._items[0]["name"]
    finally:
        pg.stop_worker()

    pg2 = _page()                                   # 模拟重启
    try:
        assert pg2._result_list.count() >= 1, "历史结果应重新出现在列表里"
        item = pg2._result_list.item(0)
        assert name in item.text(), f"条目标题要写清提示词名：{item.text()}"
        tip = item.toolTip()
        assert name in tip and "指令全文" in tip and out in tip
        assert item.data(Qt.UserRole + 1) == out, "结果路径要能取回（双击对比用）"
    finally:
        pg2.stop_worker()


def test_missing_result_file_is_dropped(qapp, assets, tmp_path):
    """结果文件被手动删了 → 记录自动失效，不该留一条点不开的死条目。"""
    src, out = assets
    pg = _page()
    try:
        pg._on_done(src, out)
        os.remove(out)
        pg._load_history()
        assert pg._result_list.count() == 0, "文件没了就不该显示"
        assert pg._settings.get_retouch_history() == [], "失效记录也要清掉"
    finally:
        pg.stop_worker()


def test_clear_history_keeps_files_on_disk(qapp, assets, monkeypatch):
    """⚠️ 清空历史只清记录，**绝不删用户的图片文件**。"""
    src, out = assets
    pg = _page()
    try:
        pg._on_done(src, out)
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
        pg._on_clear_history()
        assert pg._result_list.count() == 0
        assert pg._settings.get_retouch_history() == []
        assert os.path.exists(out), "图片文件必须还在（这是用户的出片）"
    finally:
        pg.stop_worker()


def test_clear_history_cancel_keeps_everything(qapp, assets, monkeypatch):
    src, out = assets
    pg = _page()
    try:
        pg._on_done(src, out)
        before = pg._result_list.count()
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.No)
        pg._on_clear_history()
        assert pg._result_list.count() == before, "点了取消就不该清"
    finally:
        pg.stop_worker()


def test_history_capped_at_200(qapp, tmp_path):
    """历史不该无限膨胀把设置文件撑大。"""
    s = SettingsManager()
    many = [{"src": "a.jpg", "out": f"o{i}.jpg", "ts": i} for i in range(260)]
    s.set_retouch_history(many)
    assert len(s.get_retouch_history()) == 200


def test_broken_history_json_does_not_crash(qapp):
    s = SettingsManager()
    s._qs.setValue("retouch_history_json", "{不是合法 JSON")
    assert s.get_retouch_history() == [], "存档坏了要当没有，不能让 app 起不来"
    pg = _page()
    try:
        assert pg._result_list.count() == 0
    finally:
        pg.stop_worker()


# ---------------- 布局不再被挤扁 ----------------

def test_layout_uses_splitter_with_min_height(qapp):
    """他的原话「都挤成一块了，我看不到了」——上半必须有最小高度。"""
    pg = _page()
    try:
        assert hasattr(pg, "_split"), "上下应该用可拖拽分隔"
        upper = pg._split.widget(0)
        assert upper.minimumHeight() >= 200, "提示词库区不能被压到看不清"
        assert pg._result_list.minimumHeight() >= 80, "结果区也要留得住"
    finally:
        pg.stop_worker()


def test_thumbnail_strips_are_not_too_tall(qapp):
    """我加的缩略图条不能吃掉工作区高度。"""
    pg = _page()
    try:
        assert pg._thumbs.maximumHeight() <= 130
        assert pg._result_list.maximumHeight() <= 140
    finally:
        pg.stop_worker()