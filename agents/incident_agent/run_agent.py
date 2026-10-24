from __future__ import annotations

import json
import logging
import os
from uuid import uuid4

from . import artifacts
from .agent import LLM_MODEL, build_agent, configure_logging, get_store
from .schemas import IncidentAgentContext

logger = logging.getLogger("incident_agent.runner")


def main() -> None:
    configure_logging()
    agent = build_agent()
    store = get_store()

    user_id = os.getenv("INCIDENT_AGENT_USER_ID", "local_user")
    thread_id = os.getenv("INCIDENT_AGENT_THREAD_ID") or uuid4().hex

    print("Incident agent started.")
    print(f"user_id={user_id}")
    print(f"thread_id={thread_id}  (set INCIDENT_AGENT_THREAD_ID to continue this conversation later)")
    print("Type 'exit' to quit.\n")

    while True:
        user_input = input("You> ").strip()
        if not user_input:
            continue
        if user_input.lower() in {"exit", "quit"}:
            break

        logger.info("turn_started | %s", json.dumps(
            {"user_id": user_id, "thread_id": thread_id, "user_input": user_input}, ensure_ascii=False))

        result = agent.invoke(
            {"messages": [{"role": "user", "content": user_input}]},
            {"configurable": {"thread_id": thread_id}},
            context=IncidentAgentContext(user_id=user_id, thread_id=thread_id),
        )
        artifact = artifacts.build_artifact(result["messages"], user_id=user_id, thread_id=thread_id, model=LLM_MODEL)
        if artifact:
            artifacts.save_artifact(store, artifact)

        logger.info("turn_completed | %s", json.dumps(
            {"user_id": user_id, "thread_id": thread_id, "artifact_id": artifact and artifact["artifact_id"]},
            ensure_ascii=False))

        print("\nAssistant>")
        print(artifact["answer"] if artifact else "(no answer)")
        if artifact and artifact["sources"]:
            print("\nSources:")
            for s in artifact["sources"]:
                print(f"  - {s.get('company')} {s.get('date') or ''}: {s.get('title')}  {s.get('url')}")
        print()


if __name__ == "__main__":
    main()
