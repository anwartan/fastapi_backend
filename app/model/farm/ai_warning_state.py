from sqlalchemy import Column, DateTime
from datetime import datetime
from sqlalchemy import UniqueConstraint
from sqlmodel import SQLModel, Field

class FarmAIWarningAck(SQLModel, table=True):
    """Konfirmasi warning per akun; akun lain tetap melihat warning tersebut."""
    __tablename__ = "farm_ai_warning_ack"
    __table_args__ = (UniqueConstraint("WarningID", "UserKey", name="uq_farm_warning_user"),)
    ID: int | None = Field(default=None, primary_key=True)
    WarningID: str = Field(index=True, max_length=160)
    UserKey: str = Field(index=True, max_length=100)
    AcknowledgedAt: datetime = Field(default_factory=datetime.now, sa_column=Column(DateTime))
