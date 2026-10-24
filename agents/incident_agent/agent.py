from __future__ import annotations

import logging
import os
import sqlite3
from functools import lru_cache
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.agents.middleware import ToolCallLimitMiddleware
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore

from .chat_model import ReasoningChatOpenAI
from .middleware import check_citations
from .prompts import build_system_prompt
from .schemas import IncidentAgentContext, IncidentAgentState
from .tools import read_incident, research_update, search_incidents

load_dotenv()

# tool calls per user turn; over the budget a call is not run, the model is told so and answers from what it has.
# The system prompt states the search budget, so the model plans for it.
SEARCH_BUDGET = int(os.getenv("AGENT_SEARCH_BUDGET", "8"))
READ_BUDGET = int(os.getenv("AGENT_READ_BUDGET", "12"))
# graph steps per turn: every model call also runs the middleware nodes (about 5 steps per tool round),
# so LangGraph's default of 25 ends a turn after ~5 rounds; the tool budgets above are the real limit
RECURSION_LIMIT = 100

LLM_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
LLM_BASE_URL = os.getenv("OPENAI_BASE_URL")
LLM_API_KEY = os.getenv("OPENAI_API_KEY")
# assistant-message field the model's reasoning is sent back in; "none" disables it (see chat_model.py)
LLM_REASONING_ECHO_FIELD = os.getenv("OPENAI_REASONING_ECHO_FIELD", "reasoning_content")
AGENT_DB_PATH = os.getenv("AGENT_DB_PATH", "data/agent.sqlite")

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


def _connect(**kwargs) -> sqlite3.Connection:
    """A connection to the agent's SQLite file (AGENT_DB_PATH): conversation checkpoints, artifacts, users."""
    path = Path(AGENT_DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Flask serves requests from several threads; SqliteSaver and SqliteStore lock around their connection
    conn = sqlite3.connect(path, check_same_thread=False, **kwargs)
    conn.execute("PRAGMA journal_mode=WAL")  # readers do not block the writer
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


@lru_cache(maxsize=1)
def get_checkpointer() -> SqliteSaver:
    saver = SqliteSaver(_connect())
    saver.setup()
    return saver


@lru_cache(maxsize=1)
def get_store() -> SqliteStore:
    # a connection of its own, in autocommit mode: SqliteStore issues BEGIN itself, and Python's implicit
    # transactions on a shared connection made it fail with "cannot start a transaction within a transaction"
    store = SqliteStore(_connect(isolation_level=None))
    store.setup()
    return store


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


def build_agent(*, research_updates: bool = False, reasoning_echo_field: str | None = None, temperature: float = 0.0,
                checkpointer: Any = None, store: Any = None, search_budget: int | None = None,
                read_budget: int | None = None):
    """
    reasoning_echo_field: None = OPENAI_REASONING_ECHO_FIELD, "none" = do not send reasoning back.
    search_budget / read_budget: tool calls per turn; default to AGENT_SEARCH_BUDGET / AGENT_READ_BUDGET.
    research_updates: the research_update checkpoint tool. Off by default: with the reranked search it no longer
    changed answer quality (decoy set, 2026-10-24) but cost ~40% more tokens; turn it on for visible progress notes.
    checkpointer / store: default to the SQLite ones (AGENT_DB_PATH); the eval passes in-memory ones.
    """
    model = build_model(reasoning_echo_field, temperature)
    checkpointer = checkpointer if checkpointer is not None else get_checkpointer()
    store = store if store is not None else get_store()
    search_budget = SEARCH_BUDGET if search_budget is None else search_budget
    read_budget = READ_BUDGET if read_budget is None else read_budget

    agent = create_agent(
        model=model,
        tools=[
            *([research_update] if research_updates else []),
            search_incidents,
            read_incident,
        ],
        system_prompt=build_system_prompt(research_updates, search_budget=search_budget),
        middleware=[
            ToolCallLimitMiddleware(tool_name="search_incidents", run_limit=search_budget),
            ToolCallLimitMiddleware(tool_name="read_incident", run_limit=read_budget),
            check_citations,
        ],
        state_schema=IncidentAgentState,
        context_schema=IncidentAgentContext,
        checkpointer=checkpointer,
        store=store,
    )

    logger.info(
        "agent_built | model=%s | temperature=%s | reasoning_echo=%s | research_updates=%s | budgets=search %d, read %d"
        " | checkpointer=%s | store=%s",
        LLM_MODEL,
        temperature,
        model.reasoning_echo_field,
        research_updates,
        search_budget,
        read_budget,
        type(checkpointer).__name__,
        type(store).__name__,
    )
    return agent.with_config({"recursion_limit": RECURSION_LIMIT})