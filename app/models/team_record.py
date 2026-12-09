from datetime import date
from uuid import UUID

from sqlalchemy import JSON, Date, ForeignKeyConstraint, Index, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TeamRecord(Base):
    __tablename__ = "team_records"
    __table_args__ = (
        ForeignKeyConstraint(
            ["customer_id", "owner_user_id"],
            ["customers.id", "customers.owner_user_id"],
            name="fk_team_records_customer_owner",
            ondelete="CASCADE",
        ),
        Index("ix_team_records_team_date", "team_id", "record_date"),
    )

    owner_user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    record_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(Uuid)
    customer_id: Mapped[int] = mapped_column(Integer)
    record_date: Mapped[date] = mapped_column(Date)
    content: Mapped[dict] = mapped_column(JSON)
