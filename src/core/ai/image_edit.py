"""AI 提示词修图：把「一句话提示词」交给图像编辑模型，返回**新文件**。

三条红线（改这个模块前先读）：
- **绝不覆盖原图**：结果一律写成同目录 `AI显影_修图_<原名>.jpg`（重名自动 _2/_3）。
- **每次调用都会计费**：本模块**不做**任何自动/批量触发，调用方负责在界面上
  写明「N 张 = N 次调用」并二次确认。
- **照片会出网**：走第三方 HTTP 接口，RAW/NEF 无法直传 → 统一先转 JPEG。

返回：写好的新文件路径。抛异常表示失败（原因见异常消息）。
"""
import base64
import io
import json
import os
import urllib.error
import urllib.request

from openai import OpenAI

from src.core.image_io import encode_jpeg

OUT_PREFIX = "AI显影_修图_"
GLM_BASE = "https://open.bigmodel.cn/api/paas/v4"
SILICONFLOW_BASE = "https://api.siliconflow.com/v1"
# 百炼万相 2.1 图像编辑。注意它是**异步任务制**（先提交拿 task_id 再轮询），
# 且必须用「华北2（北京）」地域的 API Key，国际站 Key 不可用。
WANX_BASE = "https://dashscope.aliyuncs.com/api/v1"


def is_glm(model: str, base_url: str = "") -> bool:
    """智谱（GLM-Image / CogView）不是 OpenAI 的 multipart images.edit，
    而是 JSON 的 images/generations + image_url，必须走另一条分支。"""
    return ("bigmodel.cn" in (base_url or "")
            or (model or "").lower().startswith(("glm-image", "cogview")))


def is_siliconflow(model: str, base_url: str = "") -> bool:
    """硅基流动走 images/generations，参考图字段叫 `image`（OpenAI 是 multipart 文件）。"""
    return ("siliconflow" in (base_url or "")
            or (model or "").lower().startswith(("qwen/", "kwai-", "zai-org/")))


def is_wanx(model: str, base_url: str = "") -> bool:
    """百炼万相 2.1 图像编辑（`wanx2.1-imageedit`）：异步任务制，接口与 OpenAI
    完全不兼容（JSON + task_id 轮询），单独一条分支。"""
    base = (base_url or "").lower()
    return ("dashscope.aliyuncs" in base
            or "maas.aliyuncs" in base
            or (model or "").lower().startswith(("wanx", "wan2.1")))


# 火山方舟（豆包 Seedream）。两个和别的厂商都不一样的地方：
# 1. Ark **没有独立的 images/edits 端点**——文生图 / 参考图生图 / 指令编辑
#    全走 POST {base}/images/generations，靠 `model` 区分能力。
# 2. Seedream 4.0/4.5/5.0 已废弃 `seed`/`guidance_scale`，传了会被参数校验拒。
ARK_BASE = "https://ark.cn-beijing.volces.com/api/v3"


def is_ark(model: str, base_url: str = "") -> bool:
    """豆包（火山方舟 Ark）图像走 JSON 的 images/generations，参考图字段 `image`。"""
    base = (base_url or "").lower()
    return ("volcengineapi.com" in base
            or "volces.com" in base
            or (model or "").lower().startswith(("doubao-seed", "doubao-seededit", "ep-")))


def _ark_base(base_url: str) -> str:
    """base_url 可能填完整前缀，也可能只填 host。"""
    b = (base_url or "").strip().rstrip("/")
    if not b:
        return ARK_BASE
    if b.startswith("http"):
        return b
    return "https://" + b + "/api/v3"


def _ark_size(size: str):
    """豆包只认 1K/2K/4K（或具体像素）。认不准的格式一律不传，交给服务端默认，
    免得把 `1024x1024` 这种可能被拒的值发出去白白报错。"""
    s = (size or "").strip().upper()
    return s if s in ("1K", "2K", "4K") else None


def out_path_for(src: str) -> str:
    """结果文件名：同目录 `AI显影_修图_<原名>.jpg`；已存在则 _2/_3 递增。"""
    stem = os.path.splitext(os.path.basename(src))[0]
    folder = os.path.dirname(src)
    cand = os.path.join(folder, f"{OUT_PREFIX}{stem}.jpg")
    i = 2
    while os.path.exists(cand):
        cand = os.path.join(folder, f"{OUT_PREFIX}{stem}_{i}.jpg")
        i += 1
    return cand


def _client(api_key: str, base_url: str = "", timeout: int = 180) -> OpenAI:
    kwargs = {"api_key": api_key, "timeout": timeout, "max_retries": 1}
    if base_url:
        kwargs["base_url"] = base_url
    return OpenAI(**kwargs)


def _result_bytes(item) -> bytes:
    """兼容两种返回：b64_json（多数服务）/ url（少数服务）。"""
    b64 = getattr(item, "b64_json", None)
    if b64:
        return base64.b64decode(b64)
    url = getattr(item, "url", None)
    if not url:
        raise RuntimeError("接口未返回图片数据（既无 b64_json 也无 url）")
    with urllib.request.urlopen(url, timeout=120) as r:
        return r.read()


def _post_json(url: str, payload: dict, api_key: str, timeout: int = 180) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        # 裸抛 HTTPError 只会显示「HTTP Error 401」，看不出原因（Key 无效？欠费？模型下线？）
        # 这里把服务端 JSON 里的 message 挖出来，一眼能判断。
        detail = _server_message(e)
        raise _fail(e.code, detail)


def _server_message(e: "urllib.error.HTTPError") -> str:
    """从 HTTP 错误里挖服务端说明。

    两家错误体长得不一样：DashScope 是 `{"message":...,"code":...}`（顶层），
    OpenAI/Ark/硅基流动是 `{"error":{"message":...}}`（套一层）。
    只认其中一种的话，用户填错 Key 只会看到「请求被拒绝」，什么都判断不出来。
    """
    try:
        body = json.loads(e.read().decode("utf-8"))
        msg = body.get("message") if isinstance(body, dict) else None
        if not msg:
            err = body.get("error") if isinstance(body, dict) else None
            msg = err.get("message") if isinstance(err, dict) else None
        if isinstance(msg, str) and msg.strip():
            return msg.strip()
    except Exception:
        pass
    return str(getattr(e, "reason", "") or "")


def _fail(code, detail: str) -> RuntimeError:
    """拼最终给用户看的错误：保留服务端原文 + 一句中文「这是什么、你去哪做」。

    原文必须留着（排查要靠它），但光看英文没人知道该干什么。
    每条都是 2026-10-07 实际踩过的坑，不是编的。
    """
    msg = f"接口返回 {code}：{detail or '请求被拒绝'}"
    tip = _explain(detail)
    if tip:
        msg += f"\n→ {tip}"
    return RuntimeError(msg)


# 服务端英文报错 → (中文解释, 下一步动作)
_ERROR_GUIDE = (
    ("overdue", "账号余额不足 / 已欠费",
     "到火山方舟控制台充值：https://console.volcengine.com/ark"),
    ("not activated", "这个模型你还没开通",
     "火山方舟 →「开通管理」→ 搜模型名 → 点「开通」，等 30 秒"),
    ("modelnotopen", "这个模型你还没开通",
     "火山方舟 →「开通管理」→ 搜模型名 → 点「开通」，等 30 秒"),
    ("invalidendpointormodel", "模型名不存在，或这个 Key 没权限",
     "检查设置里的「图像编辑模型名」拼写；没开通的模型要先在控制台开通"),
    ("does not exist or you do not have access", "模型名不存在，或这个 Key 没权限",
     "检查设置里的「图像编辑模型名」拼写；没开通的模型要先在控制台开通"),
    ("invalid api key", "API Key 无效", "设置里重新填一次 Key"),
    ("api key format is incorrect", "API Key 格式不对（多半复制时带了空格/换行，或少字符）",
     "到控制台重新完整复制一次 Key，粘贴时注意首尾没有空格"),
    ("authenticationerror", "API Key 无效", "设置里重新填一次 Key"),
    ("datainspectionfailed", "内容安全审核没通过", "换一张图，或把提示词改得更中性"),
    ("rate limit", "触发限流了", "等 10 秒再试；一次少处理几张"),
    # 429 的原文各家写法不一样：Ark 写 "Too Many Requests"，有的只回 "429"。
    # 只认 "rate limit" 的话，撞限流时弹出来的还是纯英文，用户不知道该等还是该充值。
    ("too many requests", "触发限流了", "等 10 秒再试；一次少处理几张"),
    ("429", "触发限流了（同一时间请求太多）", "等 10 秒再试；一次少处理几张"),
    ("insufficient", "余额不足", "到火山方舟控制台充值"),
)


def _explain(detail: str) -> str:
    low = (detail or "").lower()
    for key, what, how in _ERROR_GUIDE:
        if key in low:
            return f"{what} → {how}"
    return ""


def _download(url: str, timeout: int = 120) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def _edit_via_glm(path, prompt, *, api_key, model, base_url="", size="") -> bytes:
    """智谱分支：POST {base}/images/generations，本地照片以 base64 data URL 传入。

    注意：智谱编辑入口的字段是 `image_url`（通常给公网 URL）；这里传 data URL，
    **能否被接受取决于服务端**——失败时会把服务端原文报错抛出来，便于判断。
    """
    endpoint = (base_url or GLM_BASE).rstrip("/") + "/images/generations"
    data_url = "data:image/jpeg;base64," + base64.b64encode(
        encode_jpeg(path, longest=2048)).decode("ascii")
    payload = {"model": model, "prompt": prompt, "image_url": data_url}
    if size:
        payload["size"] = size
    obj = _post_json(endpoint, payload, api_key)
    if isinstance(obj, dict) and obj.get("error"):
        err = obj["error"]
        raise RuntimeError(err.get("message") if isinstance(err, dict) else str(err))
    data = (obj or {}).get("data") or []
    url = data[0].get("url") if data and isinstance(data[0], dict) else None
    if not url:
        raise RuntimeError("接口未返回图片 URL")
    return _download(url)


def _decode_data_url(url: str) -> bytes:
    """urlopen 不能解 data: URL，硅基流动会直接返回 base64 data URL。"""
    if url.startswith("data:"):
        return base64.b64decode(url.split(",", 1)[1])
    return _download(url)


def _edit_via_siliconflow(path, prompt, *, api_key, model, base_url="", size="") -> bytes:
    """硅基流动分支：POST {base}/images/generations，参考图放 `image`（base64 data URL）。

    Qwen-Image-Edit 的定位就是「保留主体与构图、按指令改外观/风格」，
    比生成模型更贴合「调风格」这件事。
    """
    endpoint = (base_url or SILICONFLOW_BASE).rstrip("/") + "/images/generations"
    data_url = "data:image/jpeg;base64," + base64.b64encode(
        encode_jpeg(path, longest=2048)).decode("ascii")
    payload = {"model": model, "prompt": prompt, "image": data_url,
               "batch_size": 1, "num_inference_steps": 20, "guidance_scale": 7.5}
    obj = _post_json(endpoint, payload, api_key)
    if isinstance(obj, dict) and obj.get("error"):
        err = obj["error"]
        raise RuntimeError(err.get("message") if isinstance(err, dict) else str(err))
    first = ((obj or {}).get("images") or (obj or {}).get("data") or [{}])[0]
    if not isinstance(first, dict):
        raise RuntimeError("接口返回结构异常")
    if first.get("b64_json"):
        return base64.b64decode(first["b64_json"])
    url = first.get("url")
    if not url:
        raise RuntimeError("接口未返回图片")
    return _decode_data_url(url)


# 「说风格」走全局风格化（有 strength 能压住改动力度，更保原图）；
# 其余（去路人/换天空/加墨镜这类改内容）走指令编辑。
_STYLE_HINTS = ("风格", "画风", "色调", "调色", "胶片", "电影感", "复古", "日系",
                "清新", "青橙", "黑金", "质感", "氛围", "style", "styl", "tone")


def _wanx_function(prompt: str) -> str:
    low = (prompt or "").lower()
    return "stylization_all" if any(w in low for w in _STYLE_HINTS) else "description_edit"


def _wanx_base(base_url: str) -> str:
    """base_url 可能是完整前缀，也可能只给了 host（业务空间专属域名）。"""
    b = (base_url or "").strip().rstrip("/")
    if not b:
        return WANX_BASE
    if b.startswith("http"):
        return b
    return "https://" + b + "/api/v1"


def _get_json(url: str, api_key: str, timeout: int = 60) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = _server_message(e)
        raise _fail(e.code, detail)


def _edit_via_wanx(path, prompt, *, api_key, model, base_url="",
                   strength: float = 0.5, timeout: int = 300) -> bytes:
    """百炼万相 2.1 图像编辑分支。

    流程（官方异步接口）：POST .../image-synthesis（带 X-DashScope-Async: enable）
      → 拿 output.task_id → GET .../tasks/{task_id} 轮询
      → task_status=SUCCEEDED 取 results[].url（**结果 URL 24 小时过期，必须立刻下载**）。
    图像输入用 base64 data URL（官方也支持公网 URL / 本地路径，但本地路径要配 SDK）。
    """
    base = _wanx_base(base_url)
    func = _wanx_function(prompt)
    data_url = "data:image/jpeg;base64," + base64.b64encode(
        encode_jpeg(path, longest=2048)).decode("ascii")
    payload = {
        "model": model,
        "input": {"function": func, "prompt": prompt, "base_image_url": data_url},
        "parameters": {"n": 1},
    }
    if func == "stylization_all":
        # 0~1，越小越保留原图。默认 0.5 是官方值，保构图场景建议更低。
        payload["parameters"]["strength"] = max(0.0, min(1.0, float(strength or 0.5)))
    req = urllib.request.Request(
        base + "/services/aigc/image2image/image-synthesis",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json",
                 "X-DashScope-Async": "enable"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            submit = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = _server_message(e)
        raise _fail(e.code, detail)

    task_id = (submit.get("output") or {}).get("task_id")
    if not task_id:
        raise RuntimeError(f"任务下发未返回 task_id：{submit}")

    waited, interval = 0, 3
    while waited < timeout:
        obj = _get_json(base + "/tasks/" + str(task_id), api_key)
        out = obj.get("output") or {}
        status = out.get("task_status")
        if status == "SUCCEEDED":
            results = out.get("results") or []
            url = results[0].get("url") if results and isinstance(results[0], dict) else None
            if not url:
                raise RuntimeError("任务成功但未返回图片地址")
            return _download(url)
        if status in ("FAILED", "CANCELED", "CANCELLED"):
            raise RuntimeError(f"服务端任务{status}：{out.get('message') or out.get('code') or '无说明'}")
        import time
        time.sleep(interval)
        waited += interval
    raise RuntimeError(f"等待任务超时（{timeout}s 仍未出图）")


def _edit_via_ark(path, prompt, *, api_key, model, base_url="", size="",
                  timeout: int = 180) -> bytes:
    """豆包（火山方舟 Ark）分支：POST {base}/images/generations。

    三个容易踩的点，写死在这里：
    - 参考图字段叫 `image`，base64 data URL 的 **mime 必须小写**（`data:image/jpeg;`）。
    - 请求 `response_format=b64_json`：省掉「结果 URL 24 小时过期 + 再来一次下载」。
    - `watermark=False`：否则图上会盖「AI 生成」水印。
    """
    endpoint = _ark_base(base_url) + "/images/generations"
    data_url = "data:image/jpeg;base64," + base64.b64encode(
        encode_jpeg(path, longest=2048)).decode("ascii")
    payload = {"model": model, "prompt": prompt, "image": data_url,
               "response_format": "b64_json", "watermark": False}
    got = _ark_size(size)
    if got:
        payload["size"] = got
    obj = _post_json(endpoint, payload, api_key, timeout=timeout)
    if isinstance(obj, dict) and obj.get("error"):
        err = obj["error"]
        raise RuntimeError(err.get("message") if isinstance(err, dict) else str(err))
    items = (obj or {}).get("data") or []
    if not items:
        raise RuntimeError("接口未返回图片（data 为空）")
    first = items[0]
    if not isinstance(first, dict):
        raise RuntimeError("接口返回结构异常（data[0] 不是对象）")
    if first.get("b64_json"):
        return base64.b64decode(first["b64_json"])
    if first.get("url"):
        return _decode_data_url(first["url"])
    raise RuntimeError("接口返回结构异常（既无 b64_json 也无 url）")


def edit_image(path: str, prompt: str, *, api_key: str, model: str,
               base_url: str = "", size: str = "1024x1024",
               strength: float = 0.5, timeout: int = 300) -> str:
    """按提示词重绘一张照片，返回**新写入的文件**路径（原图不变）。"""
    if not api_key:
        raise RuntimeError("未配置 API Key")
    if not model:
        raise RuntimeError("未配置图像编辑模型名（设置里填）")
    if is_glm(model, base_url):
        data = _edit_via_glm(path, prompt, api_key=api_key, model=model,
                             base_url=base_url, size=size)
    elif is_siliconflow(model, base_url):
        data = _edit_via_siliconflow(path, prompt, api_key=api_key, model=model,
                                     base_url=base_url)
    elif is_wanx(model, base_url):
        data = _edit_via_wanx(path, prompt, api_key=api_key, model=model,
                              base_url=base_url, strength=strength, timeout=timeout)
    elif is_ark(model, base_url):
        data = _edit_via_ark(path, prompt, api_key=api_key, model=model,
                             base_url=base_url, size=size)
    else:
        buf = io.BytesIO(encode_jpeg(path, longest=2048))
        buf.name = "image.jpg"          # multipart 上传需要文件名
        resp = _client(api_key, base_url).images.edit(
            model=model, image=buf, prompt=prompt, size=size, n=1)
        if not getattr(resp, "data", None):
            raise RuntimeError("接口未返回结果")
        data = _result_bytes(resp.data[0])
    out = out_path_for(path)
    with open(out, "wb") as f:
        f.write(data)
    return out