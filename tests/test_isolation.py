# -*- coding: utf-8 -*-
"""测试隔离守卫：所有缓存都必须指向临时目录，**绝不**写用户真实数据。

背景（都真实发生过）：
1. 早期测试把 `gallery_dir` / `recent_gallery_dirs` 写进用户真实 plist，
   `ai_scores.json` 里留下 206 条 pytest 临时路径；
2. `monkeypatch` 的隔离在测试结束时就撤销，而后台 worker（ShootTimeLoader /
   GpsLoader）撤销**之后**才落盘 → 又写回用户目录（实测 `shoot_times.json`
   747→863 字节、`gps_cache.json` 13066→13368 字节）。

所以 conftest 的隔离是「进程级常驻 + 每测试换目录」。本文件守住这份清单：
将来谁新增一个往 `~/Library/Application Support/AI摄影管家` 写缓存的模块，
这里会立刻失败，提醒把它加进 conftest 的重定向列表。
"""
import os

import pytest

from src.config.settings import SettingsManager
from src.core import (faces, gallery_meta, keyword_tree, photo_marks, shoot_time,
                      virtual_albums, work_meta)
from src.core.ai import score_cache, tagger

REAL_DIR = os.path.expanduser("~/Library/Application Support/AI摄影管家")


def test_json_stores_are_redirected():
    """所有 JSON 缓存都不在用户真实数据目录下。"""
    paths = [m._store_path() for m in (shoot_time, photo_marks, virtual_albums,
                                       gallery_meta, work_meta, keyword_tree,
                                       tagger, score_cache)]
    paths += [faces._store_path(), faces._prints_path(), faces._names_path()]
    assert len(paths) == 11
    for p in paths:
        assert p, "存储路径不应为空"
        assert not os.path.abspath(p).startswith(REAL_DIR), f"未隔离到临时目录：{p}"


def test_qsettings_is_redirected(qapp):
    """QSettings 落在临时 ini，不打到用户的 com.aistudio plist。"""
    s = SettingsManager()
    name = s._qs.fileName()
    assert name.endswith("qsettings.ini"), f"QSettings 未重定向：{name}"
    assert not name.startswith(os.path.expanduser("~/Library/Preferences")), name


def test_each_test_gets_its_own_data_dir(tmp_path):
    """每个测试的数据目录是不同的（测试之间看不到彼此的落盘数据）。"""
    mine = shoot_time._store_path()
    assert mine.startswith(str(tmp_path)), mine
    assert shoot_time._store_path() == mine, "同一测试内应保持稳定"
