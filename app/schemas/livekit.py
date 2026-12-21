from datetime import datetime
from enum import Enum
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

from app.models.meeting import MEETING_TITLE_MAX_LENGTH


# 방 이름은 URL과 로그에 그대로 쓰이므로 안전한 문자만 받는다.
RoomName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_-]+$",
    ),
]


class LiveKitTokenRequest(BaseModel):
    room_name: RoomName


class LiveKitTokenResponse(BaseModel):
    url: str
    token: str
    room_name: str
    identity: str
    expires_in: int


# 초대코드는 사람이 입력하므로 대소문자, 앞뒤 공백, 중간의 '-'·공백을 허용하고 정규화한다.
INVITE_CODE_LENGTH = 8


class MeetingCreateResponse(LiveKitTokenResponse):
    invite_code: str
    invite_expires_in: int


class MeetingJoinRequest(BaseModel):
    invite_code: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=32),
    ]
    # 비회원은 필수, 로그인한 회원은 생략하면 닉네임을 쓴다.
    name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=30),
    ] | None = None


class MeetingStatus(str, Enum):
    UPCOMING = "upcoming"
    PAST = "past"


class ScheduledMeetingCreateRequest(BaseModel):
    title: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=MEETING_TITLE_MAX_LENGTH),
    ]
    # customers.id is a 32-bit integer.
    customer_id: Annotated[int, Field(ge=1, le=2**31 - 1)] | None = None
    # 시간대가 없으면 어느 시각인지 알 수 없으므로 받지 않는다. 예: 2026-12-10T14:00:00+09:00
    scheduled_at: AwareDatetime


class MeetingSummary(BaseModel):
    meeting_id: UUID
    title: str
    customer_id: int | None
    customer_name: str | None
    customer_company: str | None
    scheduled_at: datetime
    started_at: datetime | None
    ended_at: datetime | None


class MeetingListResponse(BaseModel):
    items: list[MeetingSummary]
    page: int
    size: int
    total: int
    has_next: bool


class MeetingStartResponse(MeetingCreateResponse):
    meeting_id: UUID
    started_at: datetime
