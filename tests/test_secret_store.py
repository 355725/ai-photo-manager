"""API Key 存储测试：钥匙串优先 + 加密串回退 + 老配置兼容。

注意：这些用例**不会**触碰真实的 API Key 条目。macOS 上的钥匙串用例统一把
`KEYCHAIN_SERVICE` / `KEYCHAIN_ACCOUNT` monkeypatch 成一次性测试名，结束后删除。
非 macOS 平台自动跳过钥匙串部分，只验证回退路径。
"""
import sys

import pytest

from src.utils import secret_store
from src.utils.crypto import decrypt_string, encrypt_string


# ---------------- 纯函数层：加解密与命令封装 ----------------

def test_crypto_roundtrip():
    plain = "sk-test-abcdef123456"
    token = encrypt_string(plain)
    assert token != plain
    assert decrypt_string(token) == plain


def test_keychain_available_only_on_darwin():
    assert secret_store.keychain_available() == (sys.platform == "darwin")


def test_keychain_get_returns_empty_when_unavailable(monkeypatch):
    monkeypatch.setattr(secret_store, "keychain_available", lambda: False)
    assert secret_store.keychain_get() == ""
    assert secret_store.keychain_set("x") is False
    assert secret_store.keychain_delete() is False


def test_keychain_get_handles_missing_binary(monkeypatch):
    """security 命令不存在时不得抛异常，只能返回空串。"""
    monkeypatch.setattr(secret_store, "keychain_available", lambda: True)

    def boom(*a, **k):
        raise FileNotFoundError("security not found")

    monkeypatch.setattr(secret_store.subprocess, "run", boom)
    assert secret_store.keychain_get() == ""
    assert secret_store.keychain_set("x") is False
    assert secret_store.keychain_delete() is False


def test_keychain_get_handles_timeout(monkeypatch):
    """钥匙串弹授权框导致超时（用户不响应）时必须优雅降级。"""
    monkeypatch.setattr(secret_store, "keychain_available", lambda: True)

    def timeout(*a, **k):
        raise secret_store.subprocess.TimeoutExpired(cmd="security", timeout=15)

    monkeypatch.setattr(secret_store.subprocess, "run", timeout)
    assert secret_store.keychain_get() == ""
    assert secret_store.keychain_set("x") is False


def test_keychain_get_handles_nonzero_exit(monkeypatch):
    """条目不存在（returncode != 0）返回空串，不抛异常。"""
    monkeypatch.setattr(secret_store, "keychain_available", lambda: True)

    class R:
        returncode = 44
        stdout = ""
        stderr = "security: SecKeychainSearchCopyNext: The specified item could not be found"

    monkeypatch.setattr(secret_store.subprocess, "run", lambda *a, **k: R())
    assert secret_store.keychain_get() == ""


def test_keychain_get_strips_trailing_newline(monkeypatch):
    """security -w 输出带换行，必须 strip 后再返回，否则密钥带 \n 会请求失败。"""
    monkeypatch.setattr(secret_store, "keychain_available", lambda: True)

    class R:
        returncode = 0
        stdout = "sk-secret\n"
        stderr = ""

    monkeypatch.setattr(secret_store.subprocess, "run", lambda *a, **k: R())
    assert secret_store.keychain_get() == "sk-secret"


# ---------------- 真实钥匙串往返（仅 macOS） ----------------

needs_keychain = pytest.mark.skipif(
    not secret_store.keychain_available(), reason="仅 macOS 有钥匙串"
)


@needs_keychain
def test_keychain_roundtrip_real(monkeypatch):
    """真实钥匙串读写删往返，使用一次性条目名，不碰用户真实配置。"""
    monkeypatch.setattr(secret_store, "KEYCHAIN_SERVICE", "AI摄影管家-pytest")
    monkeypatch.setattr(secret_store, "KEYCHAIN_ACCOUNT", "pytest-api-key")

    secret_store.keychain_delete()          # 清掉可能的残留
    assert secret_store.keychain_get() == ""

    assert secret_store.keychain_set("sk-pytest-12345") is True
    assert secret_store.keychain_get() == "sk-pytest-12345"

    # -U 语义：重复写入是更新而非新增，读回的是新值
    assert secret_store.keychain_set("sk-pytest-67890") is True
    assert secret_store.keychain_get() == "sk-pytest-67890"

    assert secret_store.keychain_delete() is True
    assert secret_store.keychain_get() == ""


# ---------------- SettingsManager 集成 ----------------

@pytest.fixture
def isolated_settings(monkeypatch, tmp_path):
    """构造一个只写临时目录的 SettingsManager，避免污染用户真实 QSettings。"""
    from PySide6.QtCore import QSettings

    from src.config.settings import SettingsManager

    monkeypatch.setattr(secret_store, "KEYCHAIN_SERVICE", "AI摄影管家-pytest")
    monkeypatch.setattr(secret_store, "KEYCHAIN_ACCOUNT", "pytest-api-key")
    if secret_store.keychain_available():
        secret_store.keychain_delete()

    mgr = SettingsManager()
    # 换到临时 QSettings 后端（IniFormat + 临时路径），隔离真实配置
    mgr._qs = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    mgr._qs.clear()
    yield mgr
    mgr._qs.clear()
    if secret_store.keychain_available():
        secret_store.keychain_delete()


def test_settings_prefers_keychain(isolated_settings):
    mgr = isolated_settings
    if not secret_store.keychain_available():
        pytest.skip("仅 macOS 验证钥匙串优先")
    mgr.set_api_key("sk-via-keychain")
    assert mgr.get_api_key() == "sk-via-keychain"
    assert mgr.get_api_key_storage() == "keychain"
    # 已进钥匙串 → 不应在 QSettings 里残留明文/密文
    assert not mgr._qs.value("api_key_enc")


def test_settings_falls_back_to_encrypted_when_keychain_unavailable(
        isolated_settings, monkeypatch):
    """钥匙串写入失败（非 macOS / 命令异常 / 用户拒绝）时回退到本地加密串。

    注意：settings 模块是 `from ... import keychain_set` 直接绑定名字的，
    因此必须 patch `src.config.settings` 上的引用，patch secret_store 无效。
    """
    from src.config import settings as settings_mod

    mgr = isolated_settings
    monkeypatch.setattr(settings_mod, "keychain_set", lambda v: False)
    monkeypatch.setattr(settings_mod, "keychain_get", lambda: "")

    mgr.set_api_key("sk-via-file")
    assert mgr.get_api_key() == "sk-via-file"
    assert mgr.get_api_key_storage() == "encrypted"
    # 落盘的是密文，不是明文
    stored = mgr._qs.value("api_key_enc")
    assert stored and "sk-via-file" not in stored


def test_settings_reads_legacy_encrypted_value(isolated_settings, monkeypatch):
    """老版本存在 QSettings 里的加密串必须仍能读出来（向后兼容）。"""
    from src.config import settings as settings_mod

    mgr = isolated_settings
    monkeypatch.setattr(settings_mod, "keychain_get", lambda: "")
    mgr._qs.setValue("api_key_enc", encrypt_string("sk-legacy-value"))

    assert mgr.get_api_key() == "sk-legacy-value"
    assert mgr.get_api_key_storage() == "encrypted"


def test_settings_clearing_key_removes_both_stores(isolated_settings, monkeypatch):
    """清空 API Key 时，钥匙串与本地加密串都要清掉，不能留下残留。"""
    from src.config import settings as settings_mod

    mgr = isolated_settings
    monkeypatch.setattr(settings_mod, "keychain_get", lambda: "sk-x")
    deleted = {"called": False}

    def fake_delete():
        deleted["called"] = True
        return True

    monkeypatch.setattr(settings_mod, "keychain_delete", fake_delete)
    mgr._qs.setValue("api_key_enc", "leftover")

    mgr.set_api_key("")
    assert deleted["called"] is True
    assert not mgr._qs.value("api_key_enc")


def test_settings_storage_reports_none_when_unset(isolated_settings, monkeypatch):
    from src.config import settings as settings_mod

    monkeypatch.setattr(settings_mod, "keychain_get", lambda: "")
    assert isolated_settings.get_api_key_storage() == "none"
    assert isolated_settings.get_api_key() == ""


# ---------------- 文案专用 API Key（视觉 / 文案可分厂商） ----------------

@pytest.fixture
def fake_keychain(monkeypatch):
    """内存假钥匙串，替换 settings 模块里直接绑定的名字，绝不碰真实条目。

    注意：settings 是 `from ... import keychain_*` 直接绑定的，所以必须 patch
    `src.config.settings` 上的引用；patch secret_store 无效。
    """
    from src.config import settings as settings_mod

    vision = "vision-api-key"
    text = settings_mod.KEYCHAIN_ACCOUNT_TEXT
    store = {}

    def _key(account):
        return text if account == text else vision

    monkeypatch.setattr(settings_mod, "keychain_get",
                        lambda account=None: store.get(_key(account), ""))
    monkeypatch.setattr(settings_mod, "keychain_set",
                        lambda value, account=None: (store.__setitem__(_key(account), value) or True))
    monkeypatch.setattr(settings_mod, "keychain_delete",
                        lambda account=None: (store.pop(_key(account), None) is not None or True))
    return store


def test_text_key_inherits_vision_key(isolated_settings, fake_keychain):
    """未单独设置文案 Key 时沿用视觉 Key（老用户零改动）。"""
    mgr = isolated_settings
    mgr.set_api_key("sk-vision")
    assert mgr.get_text_api_key_own() == ""
    assert mgr.get_text_api_key() == "sk-vision"
    assert mgr.get_text_api_key_storage() == "shared"


def test_text_key_dedicated_does_not_disturb_vision(isolated_settings, fake_keychain):
    """填了文案专用 Key（如 DeepSeek）后，视觉 Key（如智谱）必须原封不动。"""
    mgr = isolated_settings
    mgr.set_api_key("sk-zhipu-vision")
    mgr.set_text_api_key("sk-deepseek-text")
    assert mgr.get_api_key() == "sk-zhipu-vision"
    assert mgr.get_text_api_key() == "sk-deepseek-text"
    assert mgr.get_text_api_key_own() == "sk-deepseek-text"
    assert mgr.get_text_api_key_storage() == "keychain"


def test_text_key_clearing_reverts_to_inherit(isolated_settings, fake_keychain):
    mgr = isolated_settings
    mgr.set_api_key("sk-vision")
    mgr.set_text_api_key("sk-text")
    mgr.set_text_api_key("")                    # 清空 → 回退沿用视觉
    assert mgr.get_text_api_key_own() == ""
    assert mgr.get_text_api_key() == "sk-vision"
    assert mgr.get_text_api_key_storage() == "shared"


def test_text_key_storage_none_when_nothing_set(isolated_settings, fake_keychain):
    mgr = isolated_settings
    assert mgr.get_text_api_key() == ""
    assert mgr.get_text_api_key_storage() == "none"


def test_text_key_falls_back_to_encrypted_file(isolated_settings, monkeypatch):
    """钥匙串不可用时，文案专用 Key 也要走本地加密串，且不落明文。"""
    from src.config import settings as settings_mod
    mgr = isolated_settings
    monkeypatch.setattr(settings_mod, "keychain_set", lambda v, account=None: False)
    monkeypatch.setattr(settings_mod, "keychain_get", lambda account=None: "")

    mgr.set_text_api_key("sk-text-file")
    assert mgr.get_text_api_key() == "sk-text-file"
    assert mgr.get_text_api_key_storage() == "encrypted"
    stored = mgr._qs.value("text_api_key_enc")
    assert stored and "sk-text-file" not in stored


# ---------------- 文案专用 API Key（视觉 / 文案可分厂商） ----------------

@pytest.fixture
def fake_keychain(monkeypatch):
    """内存假钥匙串，替换 settings 模块里直接绑定的名字，绝不碰真实条目。

    注意：settings 是 `from ... import keychain_*` 直接绑定的，所以必须 patch
    `src.config.settings` 上的引用；patch secret_store 无效。
    """
    from src.config import settings as settings_mod

    vision = "vision-api-key"
    text = settings_mod.KEYCHAIN_ACCOUNT_TEXT
    store = {}

    def _key(account):
        return text if account == text else vision

    monkeypatch.setattr(settings_mod, "keychain_get",
                        lambda account=None: store.get(_key(account), ""))
    monkeypatch.setattr(settings_mod, "keychain_set",
                        lambda value, account=None: (store.__setitem__(_key(account), value) or True))
    monkeypatch.setattr(settings_mod, "keychain_delete",
                        lambda account=None: (store.pop(_key(account), None) is not None or True))
    return store


def test_text_key_inherits_vision_key(isolated_settings, fake_keychain):
    """未单独设置文案 Key 时沿用视觉 Key（老用户零改动）。"""
    mgr = isolated_settings
    mgr.set_api_key("sk-vision")
    assert mgr.get_text_api_key_own() == ""
    assert mgr.get_text_api_key() == "sk-vision"
    assert mgr.get_text_api_key_storage() == "shared"


def test_text_key_dedicated_does_not_disturb_vision(isolated_settings, fake_keychain):
    """填了文案专用 Key（如 DeepSeek）后，视觉 Key（如智谱）必须原封不动。"""
    mgr = isolated_settings
    mgr.set_api_key("sk-zhipu-vision")
    mgr.set_text_api_key("sk-deepseek-text")
    assert mgr.get_api_key() == "sk-zhipu-vision"
    assert mgr.get_text_api_key() == "sk-deepseek-text"
    assert mgr.get_text_api_key_own() == "sk-deepseek-text"
    assert mgr.get_text_api_key_storage() == "keychain"


def test_text_key_clearing_reverts_to_inherit(isolated_settings, fake_keychain):
    mgr = isolated_settings
    mgr.set_api_key("sk-vision")
    mgr.set_text_api_key("sk-text")
    mgr.set_text_api_key("")                    # 清空 → 回退沿用视觉
    assert mgr.get_text_api_key_own() == ""
    assert mgr.get_text_api_key() == "sk-vision"
    assert mgr.get_text_api_key_storage() == "shared"


def test_text_key_storage_none_when_nothing_set(isolated_settings, fake_keychain):
    mgr = isolated_settings
    assert mgr.get_text_api_key() == ""
    assert mgr.get_text_api_key_storage() == "none"


def test_text_key_falls_back_to_encrypted_file(isolated_settings, monkeypatch):
    """钥匙串不可用时，文案专用 Key 也要走本地加密串，且不落明文。"""
    from src.config import settings as settings_mod
    mgr = isolated_settings
    monkeypatch.setattr(settings_mod, "keychain_set", lambda v, account=None: False)
    monkeypatch.setattr(settings_mod, "keychain_get", lambda account=None: "")

    mgr.set_text_api_key("sk-text-file")
    assert mgr.get_text_api_key() == "sk-text-file"
    assert mgr.get_text_api_key_storage() == "encrypted"
    stored = mgr._qs.value("text_api_key_enc")
    assert stored and "sk-text-file" not in stored


def test_keychain_disabled_by_env(monkeypatch):
    """AIPHOTO_DISABLE_KEYCHAIN=1 时强制禁用钥匙串——防止脚本/演练误写误删真实条目。"""
    monkeypatch.setenv("AIPHOTO_DISABLE_KEYCHAIN", "1")
    assert secret_store.keychain_available() is False
    assert secret_store.keychain_get() == ""
    assert secret_store.keychain_set("x") is False
    assert secret_store.keychain_delete() is False


def test_keychain_env_guard_is_off_by_default(monkeypatch):
    monkeypatch.delenv("AIPHOTO_DISABLE_KEYCHAIN", raising=False)
    assert secret_store.keychain_available() == (sys.platform == "darwin")


def test_keychain_disabled_by_env(monkeypatch):
    """AIPHOTO_DISABLE_KEYCHAIN=1 时强制禁用钥匙串——防止脚本/演练误写误删真实条目。"""
    monkeypatch.setenv("AIPHOTO_DISABLE_KEYCHAIN", "1")
    assert secret_store.keychain_available() is False
    assert secret_store.keychain_get() == ""
    assert secret_store.keychain_set("x") is False
    assert secret_store.keychain_delete() is False


def test_keychain_env_guard_is_off_by_default(monkeypatch):
    monkeypatch.delenv("AIPHOTO_DISABLE_KEYCHAIN", raising=False)
    assert secret_store.keychain_available() == (sys.platform == "darwin")
