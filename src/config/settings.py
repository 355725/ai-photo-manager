"""设置管理：API Key 安全存储 + 模型/目录偏好 + 分析历史（基于 QSettings）。

API Key 的存储策略见 `src.utils.secret_store`：
- macOS 优先写入系统钥匙串（受 ACL 保护，其他进程/用户读不到明文）；
- 钥匙串不可用（非 macOS、或命令失败/超时/用户拒绝）时回退到本地 Fernet 加密串；
- 读取时先查钥匙串，再回退读旧版存在 QSettings 里的加密串，保证老配置不失效。
"""
import json
import os
import time

from PySide6.QtCore import QSettings

from src.core.preprocessing.deduplication import DEFAULT_DEDUP_LEVEL, LEGACY_LEVEL_ALIASES
from src.utils.crypto import decrypt_string, encrypt_string
from src.utils.secret_store import (
    KEYCHAIN_ACCOUNT_TEXT, keychain_delete, keychain_get, keychain_set,
)


class SettingsManager:
    def __init__(self):
        self._qs = QSettings("AIStudio", "AI摄影管家")
        self._key_tag = "api_key_enc"
        self._model_tag = "model_id"
        self._override_tag = "model_override"
        self._base_url_tag = "base_url"
        self._in_tag = "input_dir"
        self._out_tag = "output_dir"
        self._recent_tag = "recent_reports"
        self._dedup_tag = "dedup_level"
        self._notify_tag = "notify_on_finish"
        self._shutdown_tag = "auto_shutdown"
        self._archive_tag = "archive_all"
        self._structure_tag = "keep_structure"
        self._rename_tag = "auto_rename"
        self._ai_tag = "ai_enabled"
        self._keep_tag = "keep_per_group"
        self._gallery_tag = "gallery_dir"
        self._gallery_recent_tag = "recent_gallery_dirs"
        self._thumb_size_tag = "gallery_thumb_size"
        self._gallery_layout_tag = "gallery_layout"
        self._gallery_sort_tag = "gallery_sort"
        self._gallery_auto_open_tag = "gallery_auto_open"
        self._viewer_preload_tag = "viewer_preload"
        self._export_mode_tag = "export_default_mode"
        self._export_long_edge_tag = "export_long_edge"
        self._export_dir_tag = "export_last_dir"
        self._window_remember_tag = "window_remember"
        self._window_size_tag = "window_size"
        self._preview_long_tag = "viewer_preview_long"
        self._sidebar_collapsed_tag = "sidebar_collapsed"
        self._search_albums_tag = "search_albums"     # 智能相册（检索页条件组合）
        # ---- AI 提示词修图（图像编辑模型，独立于视觉识别模型）----
        self._img_edit_endpoint_tag = "image_edit_endpoint"
        self._img_edit_model_tag = "image_edit_model"
        self._prompt_lib_tag = "prompt_library_json"
        # 被用户删掉的预置提示词名（否则下次启动它又会冒出来）
        self._hidden_presets_tag = "hidden_presets_json"
        # 相册（自己的图库：记住常看的照片文件夹，重开自动加载，不必每次选目录）
        self._album_dirs_tag = "album_dirs_json"
        # 相册簿里每册的元数据：显示别名 / 置顶 / 手动封面（键=相册目录）
        self._album_meta_tag = "album_meta_json"
        # AI 修图历史（关掉软件后重开仍能看到之前生成的 + 当时用的提示词）
        self._retouch_hist_tag = "retouch_history_json"
        # ---- 文案（社媒导出）文本模型 ----
        self._text_model_tag = "text_model_id"
        self._text_override_tag = "text_model_override"
        self._text_base_url_tag = "text_base_url"
        self._text_key_tag = "text_api_key_enc"

    # ---- API Key（钥匙串优先，加密串回退）----
    def get_api_key(self) -> str:
        # 1) 系统钥匙串（macOS）
        v = keychain_get()
        if v:
            return v
        # 2) 旧版加密串（兼容已配置的用户）
        legacy = self._qs.value(self._key_tag)
        if not legacy:
            return ""
        try:
            return decrypt_string(legacy)
        except Exception:
            return ""

    def set_api_key(self, key: str):
        if not key:
            keychain_delete()
            self._qs.remove(self._key_tag)
            return
        if keychain_set(key):
            # 已进钥匙串 → 清掉可能残留的旧加密串，避免同一密钥存在两处
            self._qs.remove(self._key_tag)
            return
        # 钥匙串不可用：回退到本地加密串
        self._qs.setValue(self._key_tag, encrypt_string(key))

    def get_api_key_storage(self) -> str:
        """返回 API Key 的实际存放位置，供设置界面提示用户。

        取值：'keychain'（系统钥匙串）/ 'encrypted'（本地加密串）/ 'none'（未配置）。
        """
        if keychain_get():
            return "keychain"
        if self._qs.value(self._key_tag):
            return "encrypted"
        return "none"

    # ---- 视觉模型 ----
    def get_model_id(self) -> str:
        return self._qs.value(self._model_tag, "glm-vision")

    def set_model_id(self, mid: str):
        self._qs.setValue(self._model_tag, mid)

    # ---- 模型名覆盖（留空则用预设 default_model）----
    def get_model_override(self) -> str:
        return self._qs.value(self._override_tag, "") or ""

    def set_model_override(self, name: str):
        name = (name or "").strip()
        if name:
            self._qs.setValue(self._override_tag, name)
        else:
            self._qs.remove(self._override_tag)

    # ---- base_url 覆盖（自定义兼容模型用；留空则用预设）----
    def get_base_url(self) -> str:
        return self._qs.value(self._base_url_tag, "") or ""

    def set_base_url(self, url: str):
        url = (url or "").strip()
        if url:
            self._qs.setValue(self._base_url_tag, url)
        else:
            self._qs.remove(self._base_url_tag)

    # ---- 文案（社媒导出）文本模型 ----
    def get_text_model_id(self) -> str:
        return self._qs.value(self._text_model_tag, "glm-text")

    def set_text_model_id(self, mid: str):
        self._qs.setValue(self._text_model_tag, mid)

    def get_text_model_override(self) -> str:
        return self._qs.value(self._text_override_tag, "") or ""

    def set_text_model_override(self, name: str):
        name = (name or "").strip()
        if name:
            self._qs.setValue(self._text_override_tag, name)
        else:
            self._qs.remove(self._text_override_tag)

    def get_text_base_url(self) -> str:
        return self._qs.value(self._text_base_url_tag, "") or ""

    def set_text_base_url(self, url: str):
        url = (url or "").strip()
        if url:
            self._qs.setValue(self._text_base_url_tag, url)
        else:
            self._qs.remove(self._text_base_url_tag)

    # ---- 文案 API Key（可与视觉不同厂商；未单独设置则沿用视觉 Key）----
    def get_text_api_key_own(self) -> str:
        """只取「文案专用」Key；未单独设置时返回空串（不继承视觉 Key）。供界面回显用。"""
        v = keychain_get(KEYCHAIN_ACCOUNT_TEXT)
        if v:
            return v
        legacy = self._qs.value(self._text_key_tag)
        if not legacy:
            return ""
        try:
            return decrypt_string(legacy)
        except Exception:
            return ""

    def get_text_api_key(self) -> str:
        """文案实际要用的 Key：优先专用 Key，**没有就沿用视觉 Key**。

        这样老用户（视觉与文案同厂商，例如都是智谱 GLM）零改动即可继续用；
        而「GLM 跑视觉 + DeepSeek 跑文案」只需再填一个专用 Key。
        """
        return self.get_text_api_key_own() or self.get_api_key()

    def set_text_api_key(self, key: str):
        """设置文案专用 Key；传空串 = 清除专用 Key（回退为沿用视觉 Key）。"""
        key = (key or "").strip()
        if not key:
            keychain_delete(KEYCHAIN_ACCOUNT_TEXT)
            self._qs.remove(self._text_key_tag)
            return
        if keychain_set(key, KEYCHAIN_ACCOUNT_TEXT):
            self._qs.remove(self._text_key_tag)
            return
        self._qs.setValue(self._text_key_tag, encrypt_string(key))

    def get_text_api_key_storage(self) -> str:
        """文案 Key 的实际来源，供设置界面提示。

        'keychain' / 'encrypted'：有专用 Key；'shared'：沿用视觉 Key；'none'：都没有。
        """
        if keychain_get(KEYCHAIN_ACCOUNT_TEXT):
            return "keychain"
        if self._qs.value(self._text_key_tag):
            return "encrypted"
        if self.get_api_key():
            return "shared"
        return "none"

    # ---- 目录 ----
    def get_input_dir(self) -> str:
        return self._qs.value(self._in_tag, "")

    def set_input_dir(self, d: str):
        self._qs.setValue(self._in_tag, d)

    def get_output_dir(self) -> str:
        return self._qs.value(self._out_tag, "")

    def set_output_dir(self, d: str):
        self._qs.setValue(self._out_tag, d)

    # ---- 去重档位（旧档位名自动迁移为新语义档位）----
    def get_dedup_level(self) -> str:
        level = self._qs.value(self._dedup_tag, DEFAULT_DEDUP_LEVEL)
        return LEGACY_LEVEL_ALIASES.get(level, level)

    def set_dedup_level(self, level: str):
        self._qs.setValue(self._dedup_tag, level)

    # ---- 完成提醒 / 自动关机 ----
    def get_notify_on_finish(self) -> bool:
        return self._qs.value(self._notify_tag, True, type=bool)

    def set_notify_on_finish(self, on: bool):
        self._qs.setValue(self._notify_tag, bool(on))

    def get_auto_shutdown(self) -> bool:
        return self._qs.value(self._shutdown_tag, False, type=bool)

    def set_auto_shutdown(self, on: bool):
        self._qs.setValue(self._shutdown_tag, bool(on))

    # ---- 归档 / 保留结构 / 自动重命名 ----
    def get_archive_all(self) -> bool:
        return self._qs.value(self._archive_tag, True, type=bool)

    def set_archive_all(self, on: bool):
        self._qs.setValue(self._archive_tag, bool(on))

    def get_keep_structure(self) -> bool:
        return self._qs.value(self._structure_tag, False, type=bool)

    def set_keep_structure(self, on: bool):
        self._qs.setValue(self._structure_tag, bool(on))

    def get_auto_rename(self) -> bool:
        return self._qs.value(self._rename_tag, False, type=bool)

    def set_auto_rename(self, on: bool):
        self._qs.setValue(self._rename_tag, bool(on))

    # ---- 选片工作台 ----
    def get_ai_enabled(self) -> bool:
        """AI 视觉评分开关。默认关闭：选片全流程本地完成，不强制联网/付费。"""
        return self._qs.value(self._ai_tag, False, type=bool)

    def set_ai_enabled(self, on: bool):
        self._qs.setValue(self._ai_tag, bool(on))

    def get_keep_per_group(self) -> int:
        """每个相似组自动预保留的张数。"""
        return int(self._qs.value(self._keep_tag, 2, type=int))

    def set_keep_per_group(self, n: int):
        self._qs.setValue(self._keep_tag, int(n))

    # ---- 图库（相册浏览）----
    def get_gallery_dir(self) -> str:
        return self._qs.value(self._gallery_tag, "") or ""

    def set_gallery_dir(self, d: str):
        self._qs.setValue(self._gallery_tag, d)

    def get_recent_gallery_dirs(self) -> list:
        raw = self._qs.value(self._gallery_recent_tag, "") or ""
        if not raw:
            return []
        try:
            lst = json.loads(raw)
            return lst if isinstance(lst, list) else []
        except Exception:
            return []

    def add_recent_gallery_dir(self, d: str) -> list:
        lst = [x for x in self.get_recent_gallery_dirs() if x != d]
        lst.insert(0, d)
        del lst[5:]
        self._qs.setValue(self._gallery_recent_tag, json.dumps(lst, ensure_ascii=False))
        return lst

    # ---- 旧版「星级/收藏」一次性迁移到 photo_marks ----
    # 旧版把用户标注（星级、收藏）存在本类的 QSettings 里；统一标注层后
    # photo_marks 是唯一标注存储，下面两个 key 只在首次启动时被读一次、搬完即弃。
    _annotation_migrated_tag = "annotation_migrated_v1"
    _legacy_fav_tag = "gallery_favorites"
    _legacy_rating_tag = "gallery_ratings"

    def _legacy_json_dict(self, tag: str) -> dict:
        """旧版标注 key 的值（JSON 字典）；缺失/损坏一律当空。"""
        raw = self._qs.value(tag, "") or ""
        if not raw:
            return {}
        try:
            d = json.loads(raw)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def migrate_annotations_to_photo_marks(self) -> int:
        """把旧版 QSettings 里的星级/收藏搬进 photo_marks（一次性、幂等）。

        返回本次搬迁的条目数；已迁移过返回 0。

        两条安全约束（都是真实场景）：
        1. **只补空位、不覆盖**：旧代码里 `stars` 本来就在 photo_marks 存了一份，
           QSettings 是副本。若两处不一致（重构过渡期完全可能），覆盖会把用户在
           新存储里的判断改回旧副本 → 只在目标字段为空时才写。
        2. **失败不置标记**：写盘异常时记录日志并原样返回，不写 `annotation_migrated`
           标记，下次启动会重试；绝不能因为迁移失败让应用起不来（本方法在 main()
           里、MainWindow 之前调用）。
        """
        if self._qs.value(self._annotation_migrated_tag, False):
            return 0
        from src.core import photo_marks     # 局部导入：photo_marks 不依赖本模块
        from src.utils.logger import get_logger

        moved = 0
        try:
            for path, stars in self._legacy_json_dict(self._legacy_rating_tag).items():
                try:
                    n = int(stars)
                except (TypeError, ValueError):
                    continue
                if 1 <= n <= 5 and not photo_marks.peek(path).get("stars"):
                    photo_marks.set_stars(path, n)
                    moved += 1
            for path, on in self._legacy_json_dict(self._legacy_fav_tag).items():
                if on and not photo_marks.peek(path).get("fav"):
                    photo_marks.set_fav(path, True)
                    moved += 1
        except Exception as exc:
            get_logger().warning("旧标注迁移失败（下次启动重试）：%s", exc)
            return moved
        self._qs.setValue(self._annotation_migrated_tag, True)
        return moved

    # ---- 图库缩略图大小（滑杆，px，跨会话记忆）----
    def get_gallery_thumb_size(self) -> int:
        try:
            v = int(self._qs.value(self._thumb_size_tag, 150))
        except (TypeError, ValueError):
            return 150
        return min(420, max(100, v))

    def set_gallery_thumb_size(self, v: int) -> None:
        try:
            v = int(v)
        except (TypeError, ValueError):
            return
        self._qs.setValue(self._thumb_size_tag, min(420, max(100, v)))

    # ---- 图库浏览布局（网格/瀑布流/卡片，跨会话记忆）----
    def get_gallery_sort(self) -> str:
        v = str(self._qs.value(self._gallery_sort_tag, "shot") or "shot")
        return v if v in ("name", "shot", "time", "score", "fav", "stars") else "shot"

    def set_gallery_sort(self, v: str) -> None:
        if v in ("name", "shot", "time", "score", "fav", "stars"):
            self._qs.setValue(self._gallery_sort_tag, v)

    def get_gallery_auto_open(self) -> bool:
        return self._qs.value(self._gallery_auto_open_tag, True, type=bool)

    def set_gallery_auto_open(self, on: bool) -> None:
        self._qs.setValue(self._gallery_auto_open_tag, on)

    def get_viewer_preload(self) -> bool:
        return self._qs.value(self._viewer_preload_tag, True, type=bool)

    def set_viewer_preload(self, on: bool) -> None:
        self._qs.setValue(self._viewer_preload_tag, on)

    def get_export_mode(self) -> str:
        v = str(self._qs.value(self._export_mode_tag, "phone") or "phone")
        return v if v in ("phone", "original") else "phone"

    def set_export_mode(self, v: str) -> None:
        if v in ("phone", "original"):
            self._qs.setValue(self._export_mode_tag, v)

    def get_export_long_edge(self) -> int:
        try:
            return int(self._qs.value(self._export_long_edge_tag, 4000, type=int))
        except Exception:
            return 4000

    def set_export_long_edge(self, v: int) -> None:
        self._qs.setValue(self._export_long_edge_tag, int(v))

    def get_export_dir(self) -> str:
        return self._qs.value(self._export_dir_tag, "") or ""

    def set_export_dir(self, d: str) -> None:
        self._qs.setValue(self._export_dir_tag, d)

    def get_window_remember(self) -> bool:
        return self._qs.value(self._window_remember_tag, False, type=bool)

    def set_window_remember(self, on: bool) -> None:
        self._qs.setValue(self._window_remember_tag, on)

    def get_window_size(self) -> tuple:
        raw = str(self._qs.value(self._window_size_tag, "") or "")
        try:
            w, h = raw.split("x")
            return int(w), int(h)
        except Exception:
            return None

    def set_window_size(self, w: int, h: int) -> None:
        self._qs.setValue(self._window_size_tag, f"{int(w)}x{int(h)}")

    def get_preview_long(self) -> int:
        try:
            v = int(self._qs.value(self._preview_long_tag, 2600, type=int))
        except Exception:
            return 2600
        return v if v in (1800, 2600, 3600) else 2600

    def set_preview_long(self, v: int) -> None:
        if v in (1800, 2600, 3600):
            self._qs.setValue(self._preview_long_tag, v)

    def get_sidebar_collapsed(self) -> bool:
        return self._qs.value(self._sidebar_collapsed_tag, False, type=bool)

    def set_sidebar_collapsed(self, on: bool) -> None:
        self._qs.setValue(self._sidebar_collapsed_tag, on)

    def get_gallery_layout(self) -> str:
        v = str(self._qs.value(self._gallery_layout_tag, "grid") or "grid")
        return v if v in ("grid", "waterfall", "card") else "grid"

    def set_gallery_layout(self, v: str) -> None:
        if v in ("grid", "waterfall", "card"):
            self._qs.setValue(self._gallery_layout_tag, v)

    # ---- AI 提示词修图：图像编辑模型（端点/模型名；API Key 复用已配置的那个）----
    def get_image_edit_endpoint(self) -> str:
        return str(self._qs.value(self._img_edit_endpoint_tag, "") or "")

    def set_image_edit_endpoint(self, url: str) -> None:
        url = (url or "").strip()
        if url:
            self._qs.setValue(self._img_edit_endpoint_tag, url)
        else:
            self._qs.remove(self._img_edit_endpoint_tag)

    def get_image_edit_model(self) -> str:
        return str(self._qs.value(self._img_edit_model_tag, "") or "")

    def set_image_edit_model(self, name: str) -> None:
        name = (name or "").strip()
        if name:
            self._qs.setValue(self._img_edit_model_tag, name)
        else:
            self._qs.remove(self._img_edit_model_tag)

    # ---- 提示词库（JSON：[{name, prompt}]）----
    def get_prompt_library(self) -> str:
        return str(self._qs.value(self._prompt_lib_tag, "") or "")

    def set_prompt_library(self, json_text: str) -> None:
        self._qs.setValue(self._prompt_lib_tag, json_text or "")

    # ---- 已隐藏的预置提示词 ----
    def get_hidden_presets(self) -> list:
        raw = self._qs.value(self._hidden_presets_tag, "") or ""
        if not raw:
            return []
        try:
            import json
            items = json.loads(raw)
        except Exception:
            return []
        return [str(x) for x in items if isinstance(x, str) and x]

    def set_hidden_presets(self, names: list) -> None:
        import json
        seen, clean = set(), []
        for n in names or []:
            n = str(n).strip()
            if n and n not in seen:
                seen.add(n)
                clean.append(n)
        self._qs.setValue(self._hidden_presets_tag,
                          json.dumps(clean, ensure_ascii=False))

    # ---- 相册（自己的图库）----
    def get_album_dirs(self) -> list:
        raw = self._qs.value(self._album_dirs_tag, "") or ""
        if not raw:
            return []
        try:
            import json
            items = json.loads(raw)
        except Exception:
            return []
        return [str(x) for x in items if isinstance(x, str) and x]

    def set_album_dirs(self, dirs: list) -> None:
        import json
        seen, clean = set(), []
        for d in dirs or []:
            d = os.path.abspath(str(d).strip())
            if d and d not in seen:       # 去重，别把同一个文件夹加两次
                seen.add(d)
                clean.append(d)
        self._qs.setValue(self._album_dirs_tag, json.dumps(clean, ensure_ascii=False))
        # 顺带清掉已移出相册簿那几册的元数据（别名/置顶/封面），避免残留越积越多
        meta = self.get_album_meta()
        if meta:
            self._write_album_meta({k: v for k, v in meta.items() if k in seen})

    def move_album_dir(self, d: str, delta: int) -> list:
        """上移/下移一册（delta=-1 上移，+1 下移），返回新顺序。到头则不动。"""
        dirs = self.get_album_dirs()
        key = os.path.abspath(str(d).strip())
        if key not in dirs:
            return dirs
        i = dirs.index(key)
        j = max(0, min(len(dirs) - 1, i + delta))
        if i != j:
            dirs.insert(j, dirs.pop(i))
            self.set_album_dirs(dirs)
        return self.get_album_dirs()

    # ---- 相册簿：每册的显示名 / 置顶 / 手动封面 ----
    def get_album_meta(self) -> dict:
        """{相册目录: {alias, pinned, cover}}；缺省或坏数据一律当空。"""
        raw = self._qs.value(self._album_meta_tag, "") or ""
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        out = {}
        for k, v in data.items():
            if isinstance(k, str) and k and isinstance(v, dict):
                out[k] = {"alias": str(v.get("alias") or ""),
                          "pinned": bool(v.get("pinned")),
                          "cover": str(v.get("cover") or "")}
        return out

    def _write_album_meta(self, meta: dict) -> None:
        """只落非空项——全默认的册不占存储。"""
        clean = {k: v for k, v in (meta or {}).items()
                 if v.get("alias") or v.get("pinned") or v.get("cover")}
        self._qs.setValue(self._album_meta_tag, json.dumps(clean, ensure_ascii=False))

    def set_album_meta(self, d: str, alias=None, pinned=None, cover=None) -> dict:
        """改某一册的元数据。None = 该项不动；空串/False = 清除该项。返回全部元数据。"""
        key = os.path.abspath(str(d).strip())
        meta = self.get_album_meta()
        cur = meta.get(key) or {"alias": "", "pinned": False, "cover": ""}
        if alias is not None:
            cur["alias"] = str(alias).strip()
        if pinned is not None:
            cur["pinned"] = bool(pinned)
        if cover is not None:
            cur["cover"] = str(cover).strip()
        meta[key] = cur
        self._write_album_meta(meta)
        return self.get_album_meta()

    # ---- AI 修图历史（JSON：[{src,out,prompt_name,prompt,model,ts}]，最多 200 条）----
    def get_retouch_history(self) -> list:
        raw = self._qs.value(self._retouch_hist_tag, "") or ""
        if not raw:
            return []
        try:
            import json
            items = json.loads(raw)
        except Exception:
            return []              # 存档坏了就当没有，绝不让app 起不来
        if not isinstance(items, list):
            return []
        return [x for x in items if isinstance(x, dict) and x.get("out")]

    def set_retouch_history(self, items: list) -> None:
        import json
        clean = [{"src": str(x.get("src") or ""),
                  "out": str(x.get("out") or ""),
                  "prompt_name": str(x.get("prompt_name") or ""),
                  "prompt": str(x.get("prompt") or ""),
                  "model": str(x.get("model") or ""),
                  "ts": int(x.get("ts") or 0)}
                 for x in (items or []) if isinstance(x, dict) and x.get("out")]
        self._qs.setValue(self._retouch_hist_tag,
                          json.dumps(clean[:200], ensure_ascii=False))

    def clear_retouch_history(self) -> None:
        self._qs.remove(self._retouch_hist_tag)

    # ---- 分析历史（最近报告，JSON 持久化，最多 20 条）----
    def get_recent_reports(self) -> list:
        raw = self._qs.value(self._recent_tag, "") or ""
        if not raw:
            return []
        try:
            lst = json.loads(raw)
            return lst if isinstance(lst, list) else []
        except Exception:
            return []

    def add_recent_report(self, folder: str, report_path: str, total: int,
                          picked: int, dedup_count: int = 0, model_name: str = "",
                          score_averages=None, scored: int = 0,
                          average_score: float = 0.0) -> list:
        entry = {
            "time": time.strftime("%Y-%m-%d %H:%M"),
            "folder": folder,
            "report": report_path,
            "total": total,
            "picked": picked,
            "dedup": dedup_count,
            "model": model_name,
            "score_averages": score_averages or {},
            "scored": scored,
            "average_score": average_score,
        }
        lst = self.get_recent_reports()
        lst = [e for e in lst if e.get("report") != report_path]
        lst.insert(0, entry)
        del lst[20:]
        self._qs.setValue(self._recent_tag, json.dumps(lst, ensure_ascii=False))
        return lst

    def clear_recent_reports(self):
        self._qs.remove(self._recent_tag)

    def remove_recent_report(self, report_path: str):
        lst = self.get_recent_reports()
        lst = [e for e in lst if e.get("report") != report_path]
        self._qs.setValue(self._recent_tag, json.dumps(lst, ensure_ascii=False))

    # ---- 智能相册（检索页的条件组合，名字 → 条件 dict）----
    def _search_albums_raw(self) -> dict:
        raw = self._qs.value(self._search_albums_tag, "") or ""
        if not raw:
            return {}
        try:
            d = json.loads(raw)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def get_search_albums(self) -> list:
        return list(self._search_albums_raw().keys())

    def get_search_album(self, name: str) -> dict:
        return dict(self._search_albums_raw().get(name) or {})

    def set_search_album(self, name: str, cond: dict) -> None:
        data = self._search_albums_raw()
        data[name] = cond
        self._qs.setValue(self._search_albums_tag, json.dumps(data, ensure_ascii=False))

    def delete_search_album(self, name: str) -> None:
        data = self._search_albums_raw()
        if data.pop(name, None) is not None:
            self._qs.setValue(self._search_albums_tag, json.dumps(data, ensure_ascii=False))

