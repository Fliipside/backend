from datetime import date
from pydantic import BaseModel, Field


class RelationshipRequest(BaseModel):
    customer_id: int = Field(ge=1, le=2**31 - 1)
    as_of: date | None = None
