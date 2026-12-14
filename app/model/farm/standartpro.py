from datetime import datetime

from sqlmodel import SQLModel, Field

class StandartPro(SQLModel, table=True):
    __tablename__ = "standardpro"
    No: int | None = Field(default=None)
    Day1 : int | None = Field(default=None, primary_key=True)
    Day2: int | None = Field(default=None, primary_key=True)
    Pro1: int | None = Field(default=None)
    Pro2: int | None = Field(default=None)
    minggu: int | None = Field(default=None)
