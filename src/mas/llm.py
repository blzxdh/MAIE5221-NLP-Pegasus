"""模型调用：统一创建 DeepSeek / HKGAI 模型。

负责人：A    类别：[直接用] camel.models.ModelFactory

注意：CAMEL 的 ChatAgent / Workforce 在不传 model 时默认使用 OpenAI
（ModelType.DEFAULT = gpt-4.1-mini），会违反课程规定。
所有地方都必须显式传入 create_model() 的返回值。
"""
from __future__ import annotations

import os

FORBIDDEN_PROVIDERS = {"openai", "anthropic"}


def create_model(provider: str | None = None, temperature: float = 0.2, *,
                 timeout: float | None = None, max_retries: int = 3):
    """返回 CAMEL 的 BaseModelBackend。

    provider: "deepseek"（默认）或 "hkgai"；也可用环境变量 MAS_LLM_PROVIDER 指定。
    """
    from camel.models import ModelFactory
    from camel.types import ModelPlatformType, ModelType

    provider = (provider or os.getenv("MAS_LLM_PROVIDER", "deepseek")).lower()
    if provider in FORBIDDEN_PROVIDERS:
        raise ValueError("课程规定只能使用 DeepSeek 或 HKGAI")

    cfg = {"temperature": temperature}
    if provider == "deepseek":
        model = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
        # DeepSeek thinking mode requires replaying reasoning_content across
        # tool turns. Use non-thinking mode for the existing CAMEL tool loop.
        if model in {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4-pro"}:
            cfg = {"max_tokens": 8192, "extra_body": {"thinking": {"type": "disabled"}}}
        return ModelFactory.create(
            model_platform=ModelPlatformType.DEEPSEEK,
            model_type=model,
            model_config_dict=cfg,
            api_key=os.getenv("DEEPSEEK_API_KEY"),
            timeout=timeout, max_retries=max_retries,
        )
    if provider == "hkgai":
        # HKGAI 按 OpenAI 兼容接口接入；base_url / model 名称按课程提供的信息填写
        return ModelFactory.create(
            model_platform=ModelPlatformType.OPENAI_COMPATIBLE_MODEL,
            model_type=os.environ["HKGAI_MODEL"],
            model_config_dict=cfg,
            api_key=os.getenv("HKGAI_API_KEY"),
            url=os.environ["HKGAI_BASE_URL"],
            timeout=timeout, max_retries=max_retries,
        )
    if provider == "stub":
        # 仅用于离线单元测试：CAMEL 自带的 StubModel，固定返回 "Lorem Ipsum"，不发网络请求
        return ModelFactory.create(ModelPlatformType.OPENAI, ModelType.STUB)
    raise ValueError(f"未知 provider：{provider}")
