from sqlalchemy import Column, DateTime
from datetime import datetime
from sqlalchemy import Column, Integer, Text
from sqlmodel import SQLModel, Field

class FarmAIManualScan(SQLModel, table=True):
    __tablename__ = "farm_ai_manual_scan"
    ID: int | None = Field(default=None, primary_key=True)
    ScannedAt: datetime = Field(default_factory=datetime.now, sa_column=Column(DateTime, index=True))
    UserKey: str = Field(index=True, max_length=100)
    WarningCount: int = Field(default=0, sa_column=Column(Integer, nullable=False, default=0))
    WarningsJson: str = Field(default="[]", sa_column=Column(Text, nullable=False))
    PeriodStart: str = Field(max_length=10)
    PeriodEnd: str = Field(max_length=10)
