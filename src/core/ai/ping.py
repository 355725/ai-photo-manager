"""模型连通性 ping：用轻量 GET /models 探测 API 可达性与延迟。

- 任何 HTTP 响应（含 401/404/403 等）都视为「服务器可达」；
- 只有连接级失败（超时 / DNS / 拒绝连接）才判「未连接」。
- 返回 (ok: bool, ms: int, detail: str)。纯标准库实现，无额外依赖。
"""
import os
import ssl
import time
import urllib.error
import urllib.request

from src.config.models_config import get_preset


def _build_ssl_context():
    """构造一个显式携带 CA 证书的 SSL 上下文。

    PyInstaller 冻结后的 app 内，Python 默认证书搜索路径（相对捆绑 Python 的
    cert.pem）往往不存在，仅依赖系统 /etc/ssl/cert.pem。若该系统路径缺失，
    urllib 的 HTTPS 请求会因证书校验失败而抛 SSLError，被上层吞掉后永远判
    「未连接」。这里优先使用随包捆绑的 certifi/cacert.pem，彻底消除该变量。
    """
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


_SSL_CTX = _build_ssl_context()


def ping_model(model_id: str, api_key: str, base_url_override: str = "",
               model_override: str = ""):
    """探测模型端点。model_override 仅用于错误提示，不影响 URL 构造。"""
    if not api_key:
        return False, 0, "未配置 API Key"

    preset = get_preset(model_id)
    provider = preset.get("provider", "openai")
    base_url = (base_url_override or preset.get("base_url", "")).strip().rstrip("/")
    if not base_url:
        return False, 0, "未配置 API 端点"

    url = f"{base_url}/models"
    # 注意：HTTP 头必须是 latin-1 编码，不能用中文 UA，否则 urllib 发送时抛
    # 'latin-1 codec can't encode' 导致 ping 永远判「未连接」。
    headers = {"User-Agent": "AI-Photo-Manager/1.0"}
    if provider == "anthropic":
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
    else:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, headers=headers, method="GET")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=8, context=_SSL_CTX) as resp:
            resp.read()
        return True, round((time.time() - t0) * 1000), ""
    except urllib.error.HTTPError as e:
        # 服务器已响应 → 网络与端点可达
        return True, round((time.time() - t0) * 1000), f"HTTP {e.code}"
    except Exception as e:
        return False, 0, str(e)


def self_check(model_id: str, api_key: str, base_url_override: str = "",
               model_override: str = ""):
    """端到端自检：连通性 + 余额/权限 + 模型可用性。

    仅 ping /models 只能确认「端点可达」，抓不到最常见的「429 余额不足」。
    所以这里额外做一次极小的真实视觉推理：能跑通 = 余额充足且模型可用；
    429 = 余额/资源包用尽；401 = Key 无效；1211 = 模型名不存在。

    返回 (ok: bool, ms: int, detail: str)。ok 仅表示「端点可达」，
    余额/权限问题用 detail 文本说明（不阻断，便于用户定位）。
    """
    if not api_key:
        return False, 0, "未配置 API Key"
    ok, ms, _ = ping_model(model_id, api_key, base_url_override, model_override)
    if not ok:
        return False, ms, "无法连接 API 端点（检查网络 / 端点 / Key）"

    try:
        from PIL import Image
        import tempfile
        from src.core.ai.factory import build_model
        from src.core.ai.prompt_templates import scoring_prompt

        tmp = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
        try:
            Image.new("RGB", (64, 64), (120, 120, 120)).save(tmp.name, "JPEG")
            model = build_model(model_id, api_key,
                                 model_override=model_override,
                                 base_url_override=base_url_override)
            model.analyze(tmp.name, scoring_prompt())
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass
        return True, ms, f"连接正常（{ms}ms），余额充足，模型可用"
    except Exception as e:
        msg = str(e)
        low = msg.lower()
        if "429" in msg or "余额" in msg or "resource" in low or "quota" in low:
            return True, ms, f"连通正常（{ms}ms），但余额不足 / 资源包已用尽"
        if "401" in msg or "unauthorized" in low or "invalid" in low or "鉴权" in msg or "api key" in low:
            return True, ms, f"连通正常（{ms}ms），但 API Key 无效或无权限"
        if "1211" in msg or "模型不存在" in msg or "model" in low and "exist" in low:
            return True, ms, f"连通正常（{ms}ms），但模型不存在：{model_override or model_id}"
        return True, ms, f"连通正常（{ms}ms），但推理失败：{msg[:160]}"
