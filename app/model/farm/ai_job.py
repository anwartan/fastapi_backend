from datetime import datetime

from sqlalchemy import Column, DateTime, Text
from sqlmodel import Field, SQLModel


class FarmAIJob(SQLModel, table=True):
    """Satu pertanyaan Farm AI yang dikerjakan di background."""
    __tablename__ = "farm_ai_job"
    ID: str = Field(primary_key=True, max_length=36)
    UserKey: str = Field(index=True, max_length=100)
    Status: str = Field(default="antre", max_length=20, index=True)  # antre|proses|selesai|gagal
    Question: str = Field(sa_column=Column(Text, nullable=False))
    ResultJson: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    Error: str | None = Field(default=None, max_length=500)
    CreatedAt: datetime = Field(default_factory=datetime.now, sa_column=Column(DateTime))
    UpdatedAt: datetime = Field(default_factory=datetime.now, sa_column=Column(DateTime))
