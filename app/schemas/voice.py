from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.voice import VOICEPRINT_DIMENSIONS


class AIVoiceprint(BaseModel):
    """data of ai POST voice/enroll."""

    engine: str = Field(min_length=1, max_length=50)
    vector: list[float] = Field(
        min_length=VOICEPRINT_DIMENSIONS,
        max_length=VOICEPRINT_DIMENSIONS,
    )


class VoiceSpeaker(BaseModel):
    speaker: str
    role: str
    speech_seconds: float


class VoiceUtterance(BaseModel):
    start: float
    end: float
    speaker: str
    role: str
    text: str


class VoiceAnalysisResult(BaseModel):
    """data of ai POST voice/analyze, stored as the job result."""

    speakers: list[VoiceSpeaker]
    utterances: list[VoiceUtterance]


class VoiceEnrollResponse(BaseModel):
    engine: str
    dimensions: int
    update_at: datetime


class VoiceAnalysisCreateResponse(BaseModel):
    job_id: UUID
    interaction_id: UUID
    status: str
    create_at: datetime


class VoiceAnalysisResponse(BaseModel):
    job_id: UUID
    # The five fields below are null for jobs created before interactions existed.
    interaction_id: UUID | None
    customer_id: int | None
    kind: str | None
    title: str | None
    occurred_at: datetime | None
    status: str
    original_filename: str
    used_voiceprint: bool
    error_code: str | None
    error_message: str | None
    result: dict[str, Any] | None
    create_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class VoiceAnalysisSummary(BaseModel):
    """One row of the analysis history. Pass job_id to GET analyses/{job_id} for the result."""

    job_id: UUID
    # The six fields below are null for jobs created before interactions existed.
    interaction_id: UUID | None
    customer_id: int | None
    customer_name: str | None
    customer_company: str | None
    kind: str | None
    title: str | None
    occurred_at: datetime | None
    status: str
    original_filename: str
    error_code: str | None
    error_message: str | None
    create_at: datetime
    finished_at: datetime | None


class VoiceAnalysisListResponse(BaseModel):
    items: list[VoiceAnalysisSummary]
    page: int
    size: int
    total: int
    has_next: bool
