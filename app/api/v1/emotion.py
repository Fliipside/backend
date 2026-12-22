from fastapi import APIRouter

from app.api.deps import AIClientDep
from app.schemas.emotion import EmotionRequest
from app.schemas.response import ApiResponse
from app.services.emotion import infer_emotion


router = APIRouter()


@router.post("/infer", response_model=ApiResponse[dict[str, object]])
async def infer(
    request: EmotionRequest,
    ai_client: AIClientDep,
    ) -> ApiResponse[dict[str, object]]:
    result = await infer_emotion(request, ai_client)
    return ApiResponse[dict[str, object]].ok(data=result)
