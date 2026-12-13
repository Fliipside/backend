from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, FiniteFloat

from app.models.memory import MEMORY_VECTOR_DIMENSIONS


NonEmptyStr = Annotated[str, Field(min_length=1)]
UtteranceIds = Annotated[list[NonEmptyStr], Field(min_length=1)]


class MemoryUtterance(BaseModel):
    id: str
    start: FiniteFloat
    end: FiniteFloat
    speaker: str
    role: Literal["me", "customer", "unknown"]
    text: str


class ConversationRef(BaseModel):
    id: str
    kind: Literal["meeting", "call"]
    occurred_at: datetime
    title: str


class Conversation(ConversationRef):
    utterances: list[MemoryUtterance] = Field(min_length=1, max_length=5000)


class ExtractedPerson(BaseModel):
    id: NonEmptyStr
    name: str | None
    surname: str | None = None
    title: str | None
    role_in_deal: Literal["champion", "influencer", "decision_maker", "procurement", "unknown"]
    appearances: list[tuple[str, str]]
    inferred_in: list[str] = Field(default_factory=list)


class ExtractedFact(BaseModel):
    id: NonEmptyStr
    conversation_id: NonEmptyStr
    type: Literal["requirement", "price_reaction", "promise", "purchase_timing", "buying_signal", "decision"]
    said_by: str | None
    content: str
    source_utterance_ids: UtteranceIds
    owner: Literal["me", "customer"] | None = None
    due_text: str | None = None
    due_at: str | None = None
    status: Literal["open", "done"] | None = None
    resolved_in: str | None = None
    supersedes: str | None = None
    superseded_by: str | None = None


class ExtractionResult(BaseModel):
    model: NonEmptyStr
    people: list[ExtractedPerson]
    facts: list[ExtractedFact]


class EmbeddedChunk(BaseModel):
    text: NonEmptyStr
    embed_text: NonEmptyStr
    start: FiniteFloat
    end: FiniteFloat
    utterance_ids: UtteranceIds
    vector: list[FiniteFloat] = Field(
        min_length=MEMORY_VECTOR_DIMENSIONS, max_length=MEMORY_VECTOR_DIMENSIONS,
    )


class ChunksResult(BaseModel):
    model: NonEmptyStr
    chunks: list[EmbeddedChunk] = Field(min_length=1)
