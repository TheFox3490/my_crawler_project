from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import BaseMessage, ToolMessage

from .agent import build_agent, configure_logging


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content

    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if text:
                    parts.append(str(text))
                else:
                    parts.append(json.dumps(item, ensure_ascii=False))
            else:
                parts.append(str(item))
        return "\n".join(parts)

    return str(content)


def _message_to_text(message: BaseMessage) -> str:
    return _content_to_text(message.content)


def _extract_latest_final_report(messages: list[BaseMessage]) -> str | None:
    for message in reversed(messages):
        if isinstance(message, ToolMessage) and getattr(message, "name", "") == "submit_final_answer":
            return _message_to_text(message)
    return None


def main() -> None:
    configure_logging()
    agent = build_agent()

    messages: list[dict[str, Any]] = []

    print("Incident agent started.")
    print("Type 'exit' to quit.\n")

    while True:
        user_input = input("You> ").strip()
        if not user_input:
            continue
        if user_input.lower() in {"exit", "quit"}:
            break

        messages.append({"role": "user", "content": user_input})
        result = agent.invoke({"messages": messages})

        returned_messages = result["messages"]
        messages = returned_messages

        final_report = _extract_latest_final_report(returned_messages)
        assistant_message = returned_messages[-1]
        assistant_text = _message_to_text(assistant_message).strip()

        if final_report:
            print("\n[Structured final report tool output]")
            print(final_report)

        print("\nAssistant>")
        print(assistant_text or "(empty assistant message)")
        print()


if __name__ == "__main__":
    main()