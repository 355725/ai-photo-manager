"""OpenAI 兼容适配器（覆盖 GPT / Gemini / GLM / 任意 OpenAI 兼容端点）。

实现 VisionModel 契约：analyze(image_path, prompt) -> dict（已解析）。
"""
import base64
from typing import Any, Dict

from openai import OpenAI

from src.core.ai.response_parser import parse_analysis
from src.core.image_io import encode_jpeg


class OpenAICompatibleModel:
    def __init__(self, base_url: str, api_key: str, model: str, max_tokens: int = 2000):
        self.model = model
        self.max_tokens = max_tokens
        kwargs = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        # 关键：openai SDK 默认超时 600s 且默认重试 2 次，一旦网络/SSL 抖动，
        # 单张图的请求会卡 10+ 分钟，分析线程被阻塞 → 进度条假死（用户报「不动」）。
        # 改为快速失败：60s 超时 + 不重试，异常会被上层 try/except 吞掉（该图判 0 分继续），
        # 避免整条流水线被一张卡的图拖死。
        kwargs["timeout"] = 60
        kwargs["max_retries"] = 0
        self.client = OpenAI(**kwargs)
        self._usage = {"input_tokens": 0, "output_tokens": 0}

    @property
    def usage(self) -> Dict[str, int]:
        """累计 token 用量（跨多次调用累加），供报告统计。"""
        return dict(self._usage)

    def _data_url(self, path: str) -> str:
        # 统一解码为 JPEG（RAW/NEF 无法直接被视觉模型读取）
        b64 = base64.b64encode(encode_jpeg(path, longest=1280)).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"

    def analyze(self, image_path: str, prompt: str) -> Dict[str, Any]:
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": self._data_url(image_path)}},
                    {"type": "text", "text": prompt},
                ],
            }],
            max_tokens=self.max_tokens,
            temperature=0.4,
        )
        try:
            u = resp.usage
            if u is not None:
                self._usage["input_tokens"] += int(getattr(u, "prompt_tokens", 0) or 0)
                self._usage["output_tokens"] += int(getattr(u, "completion_tokens", 0) or 0)
        except Exception:
            pass
        return parse_analysis(resp.choices[0].message.content)

    def chat(self, text_prompt: str, max_tokens: int = None, temperature: float = 0.7) -> str:
        """纯文本对话（文案生成等，不看图）。返回模型原始文本。"""
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=[{"role": "user", "content": text_prompt}],
            max_tokens=max_tokens if max_tokens is not None else self.max_tokens,
            temperature=temperature,
        )
        return resp.choices[0].message.content or ""

    def respond_text(self, image_path: str, prompt: str, max_tokens: int = 400) -> str:
        """看图 + 文本提问，返回模型原始文本（用于非评分类视觉任务，如裁切框建议）。

        不走 parse_analysis（那是为了 8 维评分设计的），由调用方自行解析 JSON。
        """
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": self._data_url(image_path)}},
                    {"type": "text", "text": prompt},
                ],
            }],
            max_tokens=max_tokens,
            temperature=0.3,
        )
        return resp.choices[0].message.content or ""
