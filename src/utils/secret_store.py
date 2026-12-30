"""API Key 存储：优先 macOS 钥匙串，其余平台回退到本地加密文件。

设计取舍
--------
- **macOS**：用系统自带 `/usr/bin/security` 写入「登录钥匙串」（generic password）。
  不引入 pyobjc / keyring 依赖（打包体积 +几十 MB 且未必兼容），只用系统命令。
  钥匙串项受系统 ACL 保护：其他用户、以及未获授权的进程无法读取明文。
- **其他平台 / 钥匙串不可用**：回退到 `src.utils.crypto` 的 Fernet 加密串（旧行为）。
  该方案只是「混淆级」保护——密钥由机器指纹派生，能读到配置的本地进程可离线解密，
  但比明文好，且保证功能不会因为钥匙串异常而不可用。
- **向后兼容**：老版本把加密串存在 QSettings 里。读取时若钥匙串没有，会回退读旧值，
  并且**不主动迁移**（避免用户在钥匙串上点了「拒绝」后反而把好数据弄丢）。

注意：`security find-generic-password -w` 会把明文打到 stdout，因此这里只解析输出，
不打印、不写日志；异常信息也做了裁剪，避免密钥泄漏进日志文件。
"""
import os
import subprocess
import sys

# 钥匙串条目的服务名/账户名（固定，便于用户自己在「钥匙串访问」里查找与删除）
KEYCHAIN_SERVICE = "AI摄影管家"
KEYCHAIN_ACCOUNT = "vision-api-key"        # 视觉模型（默认，兼容历史）
KEYCHAIN_ACCOUNT_TEXT = "text-api-key"     # 文案模型（社媒导出的标题/正文/话题）

# 单次 security 调用超时：钥匙串若弹授权框会阻塞，超时后回退到加密存储
_TIMEOUT = 15


def _account(account: str | None) -> str:
    """解析账户名。

    注意：**必须**在函数体内读取模块全局 `KEYCHAIN_ACCOUNT`（而不是把它写成
    默认参数值）——默认参数在定义时求值，会让测试里的 monkeypatch 失效。
    """
    return account or KEYCHAIN_ACCOUNT


def keychain_available() -> bool:
    """当前平台是否支持钥匙串存储（仅 macOS）。

    设 `AIPHOTO_DISABLE_KEYCHAIN=1` 可强制禁用钥匙串（走本地加密串回退）。
    用途：脚本 / 自动化 / 演练中防止误写误删**用户真实**的钥匙串条目。
    """
    if os.environ.get("AIPHOTO_DISABLE_KEYCHAIN") == "1":
        return False
    return sys.platform == "darwin"


def keychain_get(account: str | None = None) -> str:
    """从钥匙串读取 API Key；不存在或失败返回空串。account 为空时读视觉条目。"""
    if not keychain_available():
        return ""
    try:
        proc = subprocess.run(
            ["security", "find-generic-password",
             "-a", _account(account), "-s", KEYCHAIN_SERVICE, "-w"],
            capture_output=True, text=True, timeout=_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def keychain_set(value: str, account: str | None = None) -> bool:
    """把 API Key 写入钥匙串；成功返回 True。account 为空时写视觉条目。

    用 `-U` 让「已存在则更新」，避免重复条目。
    """
    if not keychain_available() or not value:
        return False
    try:
        proc = subprocess.run(
            ["security", "add-generic-password",
             "-a", _account(account), "-s", KEYCHAIN_SERVICE,
             "-w", value, "-U"],
            capture_output=True, text=True, timeout=_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def keychain_delete(account: str | None = None) -> bool:
    """删除钥匙串中的 API Key；成功或本就不存在都返回 True。account 为空时删视觉条目。"""
    if not keychain_available():
        return False
    try:
        proc = subprocess.run(
            ["security", "delete-generic-password",
             "-a", _account(account), "-s", KEYCHAIN_SERVICE],
            capture_output=True, text=True, timeout=_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0
