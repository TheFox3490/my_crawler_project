from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.agents.middleware import ToolCallLimitMiddleware
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from .chat_model import ReasoningChatOpenAI
from .middleware import check_citations
from .prompts import build_system_prompt
from .schemas import IncidentAgentContext, IncidentAgentState
from .tools import read_incident, research_update, search_incidents

SEARCH_BUDGET = 8   # search_incidents calls per user turn; the prompt states the same number
READ_BUDGET = 12
# graph steps per turn: every model call also runs the middleware nodes (about 5 steps per tool round),
# so LangGraph's default of 25 ends a turn after ~5 rounds; the tool budgets above are the real limit
RECURSION_LIMIT = 100

load_dotenv()

LLM_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
LLM_BASE_URL = os.getenv("OPENAI_BASE_URL")
LLM_API_KEY = os.getenv("OPENAI_API_KEY")
# assistant-message field the model's reasoning is sent back in; "none" disables it (see chat_model.py)
LLM_REASONING_ECHO_FIELD = os.getenv("OPENAI_REASONING_ECHO_FIELD", "reasoning_content")

logger = logging.getLogger("incident_agent.agent")


def configure_logging(
    *,
    level: int = logging.INFO,
    log_dir: str = "logs",
    log_filename: str = "incident_agent.log",
) -> None:
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    log_path = Path(log_dir) / log_filename

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    if not root_logger.handlers:
        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )

        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)

        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(level)
        stream_handler.setFormatter(formatter)

        root_logger.addHandler(file_handler)
        root_logger.addHandler(stream_handler)


@lru_cache(maxsize=1)
def get_checkpointer() -> InMemorySaver:
    return InMemorySaver()


@lru_cache(maxsize=1)
def get_store() -> InMemoryStore:
    return InMemoryStore()


def build_model(reasoning_echo_field: str | None = None, temperature: float = 0.0):
    field = LLM_REASONING_ECHO_FIELD if reasoning_echo_field is None else reasoning_echo_field
    echo_field = None if field.lower() in ("", "none") else field
    return ReasoningChatOpenAI(
        model=LLM_MODEL,
        base_url=LLM_BASE_URL,
        api_key=LLM_API_KEY,
        temperature=temperature,
        reasoning_echo_field=echo_field,
    )


def build_agent(*, research_updates: bool = False, reasoning_echo_field: str | None = None, temperature: float = 0.0):
    """
    reasoning_echo_field: None = OPENAI_REASONING_ECHO_FIELD, "none" = do not send reasoning back.
    research_updates: the research_update checkpoint tool. Off by default: with the reranked search it no longer
    changed answer quality (decoy set, 2026-10-24) but cost ~40% more tokens; turn it on for visible progress notes.
    """
    model = build_model(reasoning_echo_field, temperature)

    agent = create_agent(
        model=model,
        tools=[
            *([research_update] if research_updates else []),
            search_incidents,
            read_incident,
        ],
        system_prompt=build_system_prompt(research_updates),
        middleware=[
            ToolCallLimitMiddleware(tool_name="search_incidents", run_limit=SEARCH_BUDGET),
            ToolCallLimitMiddleware(tool_name="read_incident", run_limit=READ_BUDGET),
            check_citations,
        ],
        state_schema=IncidentAgentState,
        context_schema=IncidentAgentContext,
        checkpointer=get_checkpointer(),
        store=get_store(),
    )

    logger.info(
        "agent_built | model=%s | temperature=%s | reasoning_echo=%s | research_updates=%s | checkpointer=%s | store=%s",
        LLM_MODEL,
        temperature,
        model.reasoning_echo_field,
        research_updates,
        type(get_checkpointer()).__name__,
        type(get_store()).__name__,
    )
    return agent.with_config({"recursion_limit": RECURSION_LIMIT})