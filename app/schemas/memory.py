"""Validate the memory contract while preserving additional AI fields on storage round trips."""

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field
from app.schemas.voice import AIVoiceprint


class PersonMemory(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str = Field(min_length=1)
    appearances: list[tuple[str, str]]
    voiceprint: AIVoiceprint | None = None


class FactMemory(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str = Field(min_length=1)
    conversation_id: str
    type: Literal[
        "requirement",
        "price_reaction",
        "promise",
        "purchase_timing",
        "buying_signal",
        "decision",
    ]
    said_by: str | None
    content: str
    source_utterance_ids: list[str] = Field(min_length=1)


class ExtractionDelta(BaseModel):
    model: str
    people: list[PersonMemory]
    facts: list[FactMemory]


class GraphData(BaseModel):
    model_config = ConfigDict(extra="allow")
    nodes: list[dict[str, Any]]
    edges: list[dict[str, Any]]


class TimelineData(BaseModel):
    model_config = ConfigDict(extra="allow")
    entries: list[dict[str, Any]]
    upcoming: list[dict[str, Any]]


class MemoryJobResponse(BaseModel):
    id: str
    interaction_id: str
    status: str
    attempts: int
    error_code: str | None
    error_message: str | None
    retry_after_at: str | None
