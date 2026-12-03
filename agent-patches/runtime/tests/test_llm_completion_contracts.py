"""The final response path must handle incomplete SDK payloads cleanly."""

import asyncio
from types import SimpleNamespace

import pytest

from app.llm.groq_provider import GroqLLMProvider
from app.llm.provider import EmptyReplyError


@pytest.mark.parametrize("response", [
    SimpleNamespace(choices=[]), SimpleNamespace(choices=None), SimpleNamespace(),
    SimpleNamespace(choices=[SimpleNamespace(message=None)]),
    SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content={}))]),
    SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None))]),
])
def test_final_response_has_controlled_error_for_missing_choices_or_content(response):
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: response)))
    provider = GroqLLMProvider(client=client)
    with pytest.raises(EmptyReplyError):
        asyncio.run(provider.generate([{"role": "user", "content": "你好"}]))
