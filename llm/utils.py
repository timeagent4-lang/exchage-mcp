import os


def remove_blank_lines(value: str) -> str:
    """移除空行，同时保留非空行的原有内容。"""

    return "\n".join(
        line for line in str(value or "").splitlines() if line.strip()
    )


def _build_client():
    base_url = (os.getenv("ANTHROPIC_BASE_URL") or "").strip()
    if not base_url:
        raise ValueError("缺少 ANTHROPIC_BASE_URL")

    from anthropic import Anthropic

    return Anthropic(
        base_url=base_url,
        api_key=os.getenv("ANTHROPIC_API_KEY") or "EMPTY",
        timeout=float(os.getenv("ANTHROPIC_TIMEOUT", "120")),
        max_retries=0,
    )


def call_llm(user_content: str, system_content: str) -> str:
    """通过 Anthropic-compatible Messages API 调用内网模型。"""

    model = (os.getenv("ANTHROPIC_MODEL") or "").strip()
    if not model:
        raise ValueError("缺少 ANTHROPIC_MODEL")

    response = _build_client().messages.create(
        model=model,
        max_tokens=int(os.getenv("ANTHROPIC_MAX_TOKENS", "2048")),
        temperature=float(os.getenv("ANTHROPIC_TEMPERATURE", "0.3")),
        system=system_content,
        messages=[{"role": "user", "content": user_content}],
    )
    text_parts = [
        block.text
        for block in response.content
        if getattr(block, "type", None) == "text"
        and getattr(block, "text", None)
    ]
    if not text_parts:
        raise RuntimeError("模型未返回文本内容")
    return "\n".join(text_parts)
