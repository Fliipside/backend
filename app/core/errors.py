class AppError(Exception):
    """An error the API returns to the client; subclasses only declare their response."""

    status_code: int = 500
    code: str = "INTERNAL_SERVER_ERROR"
    message: str = "서버 내부 오류가 발생했습니다."
    headers: dict[str, str] | None = None

    def __init__(
        self,
        message: str | None = None,
        *,
        status_code: int | None = None,
        code: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        if message is not None:
            self.message = message
        if status_code is not None:
            self.status_code = status_code
        if code is not None:
            self.code = code
        if headers is not None:
            self.headers = headers
        super().__init__(self.message)


class FeatureNotReadyError(AppError):
    status_code = 501
    code = "FEATURE_NOT_READY"

    def __init__(self, feature: str) -> None:
        super().__init__(f"{feature} API workflow is not implemented yet")


class InvalidRequestError(AppError):
    """A request value is wrong and the reason is worth telling the client."""

    status_code = 400
    code = "INVALID_REQUEST"

    def __init__(self, message: str) -> None:
        super().__init__(message)


class ServiceNotConfiguredError(AppError):
    status_code = 503
    code = "SERVICE_UNAVAILABLE"

    def __init__(self, service: str) -> None:
        super().__init__(f"{service} is not configured")


# 인증·계정

class AuthenticationError(AppError):
    status_code = 401
    code = "UNAUTHORIZED"
    message = "인증이 필요합니다."
    headers = {"WWW-Authenticate": "Bearer"}


class InvalidCredentialsError(AppError):
    status_code = 401
    code = "INVALID_CREDENTIALS"
    message = "이메일 또는 비밀번호가 올바르지 않습니다."


class InactiveUserError(AppError):
    status_code = 403
    code = "INACTIVE_USER"
    message = "비활성화된 사용자입니다."


class AdminForbiddenError(AppError):
    status_code = 403
    code = "ADMIN_FORBIDDEN"
    message = "관리자 권한이 필요합니다."


class EmailAlreadyExistsError(AppError):
    status_code = 409
    code = "EMAIL_ALREADY_EXISTS"
    message = "이미 사용 중인 이메일입니다."


class AuthNotConfiguredError(AppError):
    status_code = 503
    code = "SERVICE_UNAVAILABLE"
    message = "Authentication is not configured"


class AccountNotFoundError(AppError):
    status_code = 404
    code = "ACCOUNT_NOT_FOUND"
    message = "일치하는 회원 정보가 없습니다."


class CompanyNotFoundError(AppError):
    status_code = 404
    code = "COMPANY_NOT_FOUND"
    message = "회사를 찾을 수 없습니다."


class FindIdLimitError(AppError):
    status_code = 429
    code = "FIND_ID_LIMIT_EXCEEDED"
    message = "아이디 찾기 시도 횟수를 초과했습니다. 잠시 후 다시 시도해 주세요."

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__(headers={"Retry-After": str(retry_after_seconds)})


# 이메일 인증

class EmailNotVerifiedError(AppError):
    status_code = 403
    code = "EMAIL_NOT_VERIFIED"
    message = "이메일 인증이 필요합니다."


class InvalidEmailCodeError(AppError):
    status_code = 400
    code = "INVALID_EMAIL_CODE"
    message = "인증번호가 올바르지 않거나 만료되었습니다."


class EmailCodeAttemptsExceededError(AppError):
    status_code = 429
    code = "EMAIL_CODE_ATTEMPTS_EXCEEDED"
    message = "인증번호 입력 횟수를 초과했습니다. 인증번호를 다시 요청해 주세요."


class EmailResendCooldownError(AppError):
    status_code = 429
    code = "EMAIL_RESEND_COOLDOWN"
    message = "잠시 후 다시 요청해 주세요."

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__(headers={"Retry-After": str(retry_after_seconds)})


class EmailRecipientLimitError(AppError):
    status_code = 429
    code = "EMAIL_RECIPIENT_LIMIT_EXCEEDED"
    message = "오늘 이 이메일로 보낼 수 있는 횟수를 초과했습니다."


class EmailDailyLimitError(AppError):
    status_code = 503
    code = "EMAIL_DAILY_LIMIT_EXCEEDED"
    message = "오늘 보낼 수 있는 이메일 수를 초과했습니다. 내일 다시 시도해 주세요."


# 파일·음성·이미지

class PayloadTooLargeError(AppError):
    status_code = 413
    code = "PAYLOAD_TOO_LARGE"

    def __init__(self, max_bytes: int) -> None:
        super().__init__(f"파일 크기는 {max_bytes} 바이트를 넘을 수 없습니다.")


class EmptyFileError(AppError):
    status_code = 400
    code = "EMPTY_FILE"
    message = "빈 파일은 업로드할 수 없습니다."


class InvalidAudioError(AppError):
    status_code = 400
    code = "INVALID_AUDIO"
    message = "음성 파일을 처리할 수 없습니다."


class VoiceAnalysisNotFoundError(AppError):
    status_code = 404
    code = "VOICE_ANALYSIS_NOT_FOUND"
    message = "음성 분석 작업을 찾을 수 없습니다."


class InvalidImageError(AppError):
    status_code = 415
    code = "INVALID_IMAGE"
    message = "JPG, PNG, WebP 사진만 올릴 수 있습니다."


class ImageNotFoundError(AppError):
    status_code = 404
    code = "IMAGE_NOT_FOUND"
    message = "이미지를 찾을 수 없습니다."


class StorageUnavailableError(AppError):
    status_code = 503
    code = "STORAGE_UNAVAILABLE"
    message = "파일 저장소에 연결할 수 없습니다."


class QueueUnavailableError(AppError):
    status_code = 503
    code = "QUEUE_UNAVAILABLE"
    message = "작업 큐에 연결할 수 없습니다."


# 고객·미팅

class CustomerNotFoundError(AppError):
    status_code = 404
    code = "CUSTOMER_NOT_FOUND"
    message = "고객을 찾을 수 없습니다."


class MeetingNotFoundError(AppError):
    status_code = 404
    code = "MEETING_NOT_FOUND"
    message = "초대코드가 올바르지 않거나 만료되었습니다."


class ScheduledMeetingNotFoundError(AppError):
    status_code = 404
    code = "SCHEDULED_MEETING_NOT_FOUND"
    message = "미팅을 찾을 수 없습니다."


class MeetingAlreadyEndedError(AppError):
    status_code = 409
    code = "MEETING_ALREADY_ENDED"
    message = "이미 종료된 미팅입니다."


# 외부 AI 서비스
# AppError와 분리한다: AIServiceUpstreamError의 status_code·code는 AI 서버가 돌려준 값이고 워커가 재시도 판단에 쓴다.
# 클라이언트 응답은 response_* 속성으로 정하고 main.py의 핸들러 하나가 처리한다.

class AIServiceError(Exception):
    """Base error for communication with the external AI service."""

    response_status: int = 502
    response_code: str = "AI_SERVICE_ERROR"
    response_message: str = "AI service returned an error"


class AIServiceConnectionError(AIServiceError):
    """Raised when the AI service cannot be reached."""

    response_status = 503
    response_code = "AI_SERVICE_UNAVAILABLE"
    response_message = "AI service is unavailable"


class AIServiceTimeoutError(AIServiceError):
    """Raised when the AI service does not respond in time."""

    response_status = 504
    response_code = "AI_SERVICE_TIMEOUT"
    response_message = "AI service request timed out"


class AIServiceUpstreamError(AIServiceError):
    def __init__(
        self,
        status_code: int,
        code: str | None = None,
        retry_after_seconds: float | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"AI service returned HTTP {status_code} ({code})")


class AIServiceBadResponseError(AIServiceError):
    """Raised when the AI service returns an invalid response."""

    response_code = "AI_SERVICE_BAD_RESPONSE"
    response_message = "AI service returned an invalid response"


# 클라이언트 내부 오류 (서비스가 AppError로 바꿔서 응답한다)

class ObjectStorageError(Exception):
    """Raised when the object storage request fails."""


class ObjectNotFoundError(ObjectStorageError):
    """Raised when the requested object does not exist."""


class EmailSendError(Exception):
    """Raised when the SMTP server cannot be reached or rejects the message."""
