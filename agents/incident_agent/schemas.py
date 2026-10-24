from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Optional

from langchain.agents import AgentState
from langchain.tools import ToolRuntime
from pydantic import BaseModel, ConfigDict, Field, field_serializer
from typing_extensions import NotRequired


@dataclass
class IncidentAgentContext:
    user_id: str
    thread_id: str


def _keep_last(_previous: Any, new: Any) -> Any:
    # Parallel tool calls in one step may each update these keys; the last write wins.
    return new


class IncidentAgentState(AgentState):
    # report keys are kept for threads saved before save_final_report was removed (flask_app reads them)
    current_report_id: NotRequired[Annotated[Optional[str], _keep_last]]
    recent_report_ids: NotRequired[Annotated[list[str], _keep_last]]
    last_report_title: NotRequired[Annotated[Optional[str], _keep_last]]
    last_search_query: NotRequired[Annotated[Optional[str], _keep_last]]
    last_shortlist: NotRequired[Annotated[list[dict[str, Any]], _keep_last]]


class RuntimeInjectedInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    runtime: ToolRuntime

    @field_serializer("runtime")
    def _serialize_runtime(self, value: ToolRuntime | None) -> Any:
        # Не даем Pydantic пытаться сериализовать runtime/context/store
        return None


class SearchIncidentsInput(RuntimeInjectedInput):
    query: str = Field(
        description=(
            "English description of what to find: symptoms, components, what happened, the likely cause. "
            "A descriptive sentence works better than a list of keywords."
        ),
    )
    company: Optional[str] = Field(
        default=None,
        description="Only incidents of this company (e.g. 'GitHub'). Use only when the user asks about a company.",
    )


class ReadIncidentInput(BaseModel):
    point_id: str = Field(description="point_id of a search result.")
    chunks: list[int] = Field(
        default_factory=list,
        max_length=4,
        description=(
            "Chunk numbers to read in full (at most 4 per call), from a search result's passage or from "
            "the document's section list. Leave empty to get the summary and the section list first."
        ),
    )


class ResearchUpdateInput(BaseModel):
    hypothesis: str = Field(description="The incident you currently think answers the question, or 'none yet'.")
    matches: str = Field(description="Details of the question that the retrieved text confirms.")
    gaps: str = Field(
        description="Details of the question that the text does NOT confirm or contradicts. 'none' if all match.",
    )
    next_step: str = Field(description="What you will do next and why.")
