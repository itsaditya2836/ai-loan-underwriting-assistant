"""Compatibility import for the retired Grok integration."""

from typing import Any

from app.llm.exceptions import RetiredProviderError


class GrokProvider:
    """Reject attempts to instantiate the retired adapter."""

    def __init__(self, **kwargs: Any) -> None:
        raise RetiredProviderError()
