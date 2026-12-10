from fastapi import APIRouter

from app.api.v1 import administration, auth, customer, emotion, image, livekit, memory_view, relationship, team_record, voice

router = APIRouter()
router.include_router(auth.router, prefix="/auth", tags=["auth"])
router.include_router(voice.router, prefix="/voice", tags=["voice"])
router.include_router(image.router, prefix="/images", tags=["images"])
# Before customers: /customers/relationship-graph must not match /customers/{customer_id}.
router.include_router(memory_view.router, tags=["memory-views"])
router.include_router(customer.router, prefix="/customers", tags=["customers"])
router.include_router(livekit.router, prefix="/livekit", tags=["livekit"])
router.include_router(emotion.router, prefix="/emotion", tags=["emotion"])
router.include_router(relationship.router, prefix="/relationship", tags=["relationship"])
router.include_router(team_record.router, prefix="/team/records", tags=["team-records"])
router.include_router(administration.platform_router, prefix="/admin", tags=["platform-admin"])
router.include_router(administration.company_router, prefix="/company-admin", tags=["company-admin"])
