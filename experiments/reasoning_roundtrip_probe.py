"""
Probe: does a model's reasoning survive the LangChain ChatOpenAI round trip?

Runs a one-tool agent and captures every HTTP request/response between LangChain and the provider, then
reports three things:
  1. whether the provider returns reasoning at all, and in which field (raw OpenAI SDK call)
  2. whether LangChain keeps it on the AIMessage (it counts reasoning tokens either way)
  3. whether LangChain sends it back to the model on the next call, after the tool result

Usage (from the project root, uses .env):
    python experiments/reasoning_roundtrip_probe.py
    python experiments/reasoning_roundtrip_probe.py --model openai/gpt-oss-120b

Result on 2026-10-24 (langchain-openai 1.1.10, routerai -> BytePlus, deepseek/deepseek-v4.1-flash):
  1. provider returns reasoning in the OpenRouter-style field `reasoning` (2,609 reasoning tokens on step 1)
  2. LangChain drops it: AIMessage.additional_kwargs has only `refusal`; usage_metadata still counts it
  3. the assistant message sent back has only `content`, `role`, `tool_calls`: the model never sees its own
     previous reasoning. This is documented ChatOpenAI behaviour ("non-standard response fields ... are not
     extracted or preserved"; see langchain_openai/chat_models/base.py, _convert_dict_to_message and
     _convert_message_to_dict).
That is why the agent's `research_update` tool works as a reasoning anchor: tool-call arguments are part of
the standard protocol and stay in the history.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import httpx
from dotenv import load_dotenv

QUESTION = ("The checkout-api service had 3 outages this month: 40 min, 25 min and 95 min. Use the lookup_sla tool "
            "to get its monthly SLA target, then tell me if the SLA was met. Think carefully.")
REASONING_FIELDS = ("reasoning", "reasoning_content", "reasoning_details")


def probe_raw(model: str, base: str, key: str) -> None:
    """What the provider returns, with unknown fields kept by the OpenAI SDK in model_extra."""
    from openai import OpenAI

    tool_schema = {"type": "function", "function": {
        "name": "lookup_sla", "description": "Monthly SLA target for a service",
        "parameters": {"type": "object", "properties": {"service": {"type": "string"}}, "required": ["service"]}}}
    raw = OpenAI(base_url=base, api_key=key).chat.completions.create(
        model=model, temperature=0, messages=[{"role": "user", "content": QUESTION}], tools=[tool_schema])
    msg = raw.choices[0].message
    extra = msg.model_extra or {}
    print("=== 1. RAW PROVIDER RESPONSE (first assistant turn)")
    print("provider:", (raw.model_extra or {}).get("provider"), "| fields on message:",
          sorted(set(msg.model_dump().keys()) | set(extra)))
    for k in REASONING_FIELDS:
        if extra.get(k):
            text = json.dumps(extra[k], ensure_ascii=False)
            print(f"  {k}: {type(extra[k]).__name__}, {len(text)} chars -> {text[:220]}")
    details = raw.usage.completion_tokens_details if raw.usage else None
    print("  usage reasoning_tokens:", details.reasoning_tokens if details else None)


def make_chat_model(chat_class: str, model: str, base: str, key: str, http_client: httpx.Client):
    if chat_class == "openai":
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(model=model, base_url=base, api_key=key, temperature=0, http_client=http_client)
    if chat_class == "deepseek":
        from langchain_deepseek import ChatDeepSeek
        return ChatDeepSeek(model=model, api_base=base, api_key=key, temperature=0, http_client=http_client)
    if chat_class == "reasoning":
        sys.path.insert(0, os.getcwd())
        from agents.incident_agent.chat_model import ReasoningChatOpenAI
        return ReasoningChatOpenAI(model=model, base_url=base, api_key=key, temperature=0, http_client=http_client,
                                   reasoning_echo_field=os.getenv("OPENAI_REASONING_ECHO_FIELD", "reasoning_content"))
    if chat_class == "openrouter":
        # the openrouter SDK builds its own client; capture_http() patches httpx for it
        from langchain_openrouter import ChatOpenRouter
        return ChatOpenRouter(model=model, base_url=base, api_key=key, temperature=0)
    raise ValueError(chat_class)


def capture_http(sent: list[dict], received: list[dict]) -> httpx.Client:
    """Record every /chat/completions body: an httpx client with hooks, plus a patch of httpx.Client.send."""
    def record(request: httpx.Request, response: httpx.Response) -> None:
        if request.url.path.endswith("/chat/completions") and not getattr(request, "_recorded", False):
            request._recorded = True
            sent.append(json.loads(request.content))
            response.read()
            received.append(response.json())

    original = httpx.Client.send

    def send(self, request, *args, **kwargs):
        response = original(self, request, *args, **kwargs)
        record(request, response)
        return response

    httpx.Client.send = send
    return httpx.Client(event_hooks={"response": [lambda response: record(response.request, response)]})


def probe_langchain(model: str, base: str, key: str, chat_class: str = "openai") -> None:
    """The same through a LangChain agent, with every request/response body captured."""
    from langchain.agents import create_agent
    from langchain.tools import tool

    sent: list[dict] = []
    received: list[dict] = []
    http_client = capture_http(sent, received)

    @tool
    def lookup_sla(service: str) -> str:
        """Monthly SLA target for a service."""
        return json.dumps({"service": service, "monthly_availability_target": "99.9%", "month_minutes": 43200})

    llm = make_chat_model(chat_class, model, base, key, http_client)
    result = create_agent(model=llm, tools=[lookup_sla]).invoke({"messages": [{"role": "user", "content": QUESTION}]})

    print(f"\n=== 2. LANGCHAIN AGENT ({type(llm).__name__}): what came back and what LangChain kept")
    for i, resp in enumerate(received, 1):
        m = resp["choices"][0]["message"]
        fields = {k: len(json.dumps(m[k], ensure_ascii=False)) for k in REASONING_FIELDS if m.get(k)}
        rt = ((resp.get("usage") or {}).get("completion_tokens_details") or {}).get("reasoning_tokens")
        print(f"  call {i}: provider returned reasoning fields {fields or 'NONE'} | reasoning_tokens={rt} "
              f"| tool_calls={bool(m.get('tool_calls'))}")
    ai_msgs = [m for m in result["messages"] if m.type == "ai"]
    for i, m in enumerate(ai_msgs, 1):
        reasoning = ((m.usage_metadata or {}).get("output_token_details") or {}).get("reasoning")
        blocks = sorted({b.get("type") for b in m.content if isinstance(b, dict)}) if isinstance(m.content, list) else []
        print(f"  AIMessage {i}: additional_kwargs keys={sorted(m.additional_kwargs)} | content blocks={blocks} "
              f"| usage reasoning={reasoning}")

    print("\n=== 3. WHAT LANGCHAIN SENT BACK on the 2nd call (after the tool result)")
    if len(sent) >= 2:
        for m in sent[1]["messages"]:
            if m["role"] == "assistant":
                print(f"  assistant message keys: {sorted(m)} | has reasoning: {any(k in m for k in REASONING_FIELDS)}")
            else:
                print(f"  {m['role']}: {str(m.get('content'))[:80]!r}")
    if ai_msgs:
        print("\nfinal answer:", str(ai_msgs[-1].content)[:300].replace("\n", " "))


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=os.getenv("OPENAI_MODEL", "deepseek/deepseek-v4.1-flash"))
    parser.add_argument("--chat-class", choices=["openai", "reasoning", "deepseek", "openrouter"], default="openai",
                        help="ChatOpenAI, our ReasoningChatOpenAI (agents/incident_agent/chat_model.py), "
                             "ChatDeepSeek (langchain-deepseek) or ChatOpenRouter (langchain-openrouter)")
    parser.add_argument("--skip-raw", action="store_true", help="only the LangChain part")
    args = parser.parse_args()
    base, key = os.environ["OPENAI_BASE_URL"], os.environ["OPENAI_API_KEY"]
    if not args.skip_raw:
        probe_raw(args.model, base, key)
    probe_langchain(args.model, base, key, args.chat_class)


if __name__ == "__main__":
    main()
