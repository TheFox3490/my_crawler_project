"""
ChatOpenAI that keeps the model's reasoning and sends it back.

ChatOpenAI drops the non-standard reasoning fields of OpenAI-compatible providers in both directions, so in
an agent loop the model never sees what it reasoned on the previous step. Both models we use expect it:
  - DeepSeek V4.1 with tools keeps reasoning of all turns (encoding/README.md of the model, drop_thinking off)
  - gpt-oss keeps it inside a tool loop and drops it after a final answer (harmony format)
The provider's chat template decides what to drop, so we always send all of it.

Streaming also keeps the provider's billed cost (usage.cost of the last chunk) in
response_metadata["token_usage"]["cost"], where invoke() already has it.

Reading: `reasoning_content` or `reasoning` of the response goes to AIMessage.additional_kwargs["reasoning_content"]
(the key ChatDeepSeek and ChatOpenRouter use too), for invoke and for streaming.
Sending back: `reasoning_echo_field` names the assistant-message field it is sent in. Which one works depends on
the provider behind the router, and a wrong one is dropped silently; check with experiments/reasoning_echo_probe.py.
On routerai (2026-10-24) only `reasoning_content` works for DeepSeek V4.1 (BytePlus), any field for gpt-oss
(DeepInfra). None disables sending back.
"""
from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_openai import ChatOpenAI

REASONING_KEY = "reasoning_content"
RESPONSE_FIELDS = ("reasoning_content", "reasoning")


def _reasoning_of(message: dict) -> str | None:
    for field in RESPONSE_FIELDS:
        if isinstance(value := message.get(field), str) and value:
            return value
    return None


class ReasoningChatOpenAI(ChatOpenAI):
    reasoning_echo_field: str | None = "reasoning_content"

    def _create_chat_result(self, response, generation_info: dict | None = None) -> ChatResult:
        result = super()._create_chat_result(response, generation_info)
        response_dict = response if isinstance(response, dict) else response.model_dump()
        for generation, choice in zip(result.generations, response_dict.get("choices") or []):
            if reasoning := _reasoning_of(choice.get("message") or {}):
                generation.message.additional_kwargs[REASONING_KEY] = reasoning
        return result

    def _convert_chunk_to_generation_chunk(self, chunk: dict, default_chunk_class: type,
                                           base_generation_info: dict | None) -> ChatGenerationChunk | None:
        generation_chunk = super()._convert_chunk_to_generation_chunk(chunk, default_chunk_class, base_generation_info)
        choices = chunk.get("choices") or chunk.get("chunk", {}).get("choices") or []
        if generation_chunk and choices and (reasoning := _reasoning_of(choices[0].get("delta") or {})):
            # chunks are merged by concatenating additional_kwargs strings
            generation_chunk.message.additional_kwargs[REASONING_KEY] = reasoning
        # the billed cost comes once, with the usage of the last chunk; invoke() keeps it in
        # response_metadata["token_usage"], streaming dropped it (spend.py reads it from there)
        if generation_chunk and (cost := (chunk.get("usage") or {}).get("cost")) is not None:
            generation_chunk.message.response_metadata["token_usage"] = {"cost": cost}
        return generation_chunk

    def _get_request_payload(self, input_, *, stop: list[str] | None = None, **kwargs: Any) -> dict:
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        if not self.reasoning_echo_field or "messages" not in payload:
            return payload
        # payload["messages"] is built one-to-one from the input messages
        messages = self._convert_input(input_).to_messages()
        for message, message_dict in zip(messages, payload["messages"]):
            if isinstance(message, AIMessage) and (reasoning := message.additional_kwargs.get(REASONING_KEY)):
                message_dict[self.reasoning_echo_field] = reasoning
        return payload
