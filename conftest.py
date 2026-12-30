"""pytest 根配置：sys.path + **强制隔离用户的真实数据**。

为什么要在 conftest 兜底（而不是靠每个测试自觉）
------------------------------------------------
曾经因为测试直接构造 `GalleryPage()` / `SettingsManager()`，把 `gallery_dir`、
`recent_gallery_dirs` 写进了**用户真实的 plist**，并在 `ai_scores.json` 里留下
206 条 pytest 临时路径（真实记录只有 37 条）。

后来还出过一次更隐蔽的：`monkeypatch` 的隔离在**测试结束时就撤销**，而后台
worker（ShootTimeLoader / GpsLoader）会在撤销**之后**才落盘 → 又写回了用户真实
目录（实测把 `shoot_times.json` 从 747 字节写到 863 字节、`gps_cache.json`
从 13066 写到 13368）。

所以隔离必须是：
1. **进程级常驻、不随测试撤销**（晚到的 worker 也只会写临时目录）；
2. **每个测试换一个空目录**（测试之间互不看见对方的落盘数据）；
3. 覆盖**所有**会把数据写进 `~/Library/Application Support/AI摄影管家` 的模块
   （不止当初那三个）：shoot_time / photo_marks / faces / virtual_albums /
   gallery_meta(GPS) / work_meta / tagger / keyword_tree / score_cache，
   外加 QSettings。漏一个就会污染用户数据，`tests/test_isolation.py` 守着这条。

钥匙串默认**禁用**（连读都不读）；唯一例外是 `tests/test_secret_store.py`，
它把自己的一次性条目名（`AI摄影管家-pytest` / `pytest-api-key`）patch 好，
不碰用户真实条目，因此放行。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# GUI 测试基建（2026-10-02 起）：此前 GUI 层**零测试**，展图关窗崩溃这种
# SIGABRT 只能靠一次性临时脚本发现、脚本用完即删 → 回归无保护。
# 统一用 offscreen 平台，测试文件不要再各自造 QApplication。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# 兜底目录：任何「找不到当前测试目录」的迟到写入都落在这里（/tmp 下），
# **绝不**回落到用户真实数据目录。
_FALLBACK_DIR = "/tmp/ai-photo-manager-test-data"
_CURRENT = {"dir": _FALLBACK_DIR}      # 每个测试在 isolate_user_data 里换成自己的目录


def _redirected(filename: str):
    """构造一个永远指向测试数据目录的 `_store_path` 替身。"""

    def _path() -> str:
        d = _CURRENT["dir"] or _FALLBACK_DIR
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
        return os.path.join(d, filename)

    return _path


def _patch_settings_qsettings(data_dir: str):
    """把 SettingsManager 的 QSettings 指到临时 ini（常驻、且只包装一次）。

    每个测试都会调用本函数，若不做「已包装」守卫，`__init__` 会被套 N 层
    （660 个测试就是 660 层），白白拖慢整个会话。
    """
    from PySide6.QtCore import QSettings

    from src.config import settings as settings_mod

    if getattr(settings_mod.SettingsManager, "_test_qsettings_patched", False):
        return
    settings_mod.SettingsManager._test_qsettings_patched = True

    real_init = settings_mod.SettingsManager.__init__

    def patched_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        self._qs = QSettings(os.path.join(_CURRENT["dir"] or data_dir,
                                          "qsettings.ini"), QSettings.IniFormat)

    settings_mod.SettingsManager.__init__ = patched_init


@pytest.fixture(scope="session")
def qapp():
    """整个测试会话共用一个 offscreen QApplication。"""
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolate_user_data(request, tmp_path):
    """所有测试一律使用临时存储；用户的 plist / 缓存 / 钥匙串不会被读写。"""
    # 0) 本测试的数据目录（每测试一个，互不影响；结束后迟到写入只会重建这个 /tmp 目录）
    _CURRENT["dir"] = str(tmp_path / "appdata")

    # 1) 钥匙串：默认禁用。test_secret_store 用一次性条目名自测，放行。
    os.environ["AIPHOTO_DISABLE_KEYCHAIN"] = "1"
    if request.module.__name__.endswith("test_secret_store"):
        os.environ.pop("AIPHOTO_DISABLE_KEYCHAIN", None)

    # 2) QSettings → 临时 ini（进程级常驻：测试结束后来得迟的写入也落在临时目录）
    try:
        _patch_settings_qsettings(_CURRENT["dir"])
    except Exception:
        pass

    # 3) 所有会写用户数据目录的缓存 → 临时 json（常驻，见模块 docstring 第 2 条）
    resets = []
    try:
        from src.core import (faces, gallery_meta, keyword_tree, photo_marks,
                              shoot_time, virtual_albums, work_meta)
        from src.core.ai import score_cache, tagger

        for mod, filename in (
            (shoot_time, "shoot_times.json"),
            (photo_marks, "photo_marks.json"),
            (virtual_albums, "virtual_albums.json"),
            (gallery_meta, "gps_cache.json"),
            (work_meta, "work_meta.json"),
            (keyword_tree, "keyword_tree.json"),
            (tagger, "ai_tags.json"),
            (score_cache, "ai_scores.json"),
        ):
            if hasattr(mod, "_store_path"):
                mod._store_path = _redirected(filename)
            if hasattr(mod, "reset_cache_for_tests"):
                resets.append(mod.reset_cache_for_tests)
            elif hasattr(mod, "_cache"):        # score_cache：只有 _cache，没有 reset 函数
                resets.append(lambda m=mod: setattr(m, "_cache", None))
        # faces 有三份缓存，逐一重定向
        for filename, attr in (("face_counts.json", "_store_path"),
                               ("faceprints.json", "_prints_path"),
                               ("named_people.json", "_names_path")):
            if hasattr(faces, attr):
                setattr(faces, attr, _redirected(filename))
        if hasattr(faces, "reset_cache_for_tests"):
            resets.append(faces.reset_cache_for_tests)
    except Exception:
        pass

    # 4) 每个测试都从空缓存开始（目录虽然是新的，模块级缓存可能是上个测试留下的）
    for reset in resets:
        try:
            reset()
        except Exception:
            pass

    yield

    # 5) 收尾再清一次：迟到 worker 不应看到上个测试的内存状态
    for reset in resets:
        try:
            reset()
        except Exception:
            pass
    _CURRENT["dir"] = _FALLBACK_DIR
