from typing import Annotated

from pydantic import BaseModel, StringConstraints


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
