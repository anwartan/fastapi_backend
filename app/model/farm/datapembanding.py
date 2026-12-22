from datetime import datetime

from sqlmodel import SQLModel, Field
from sqlalchemy import Column, Integer

class Datapebanding(SQLModel, table=True):
    __tablename__ = "datapebanding"

    Week: int = Field(default=None, primary_key=True, )
    Day: int | None = Field(default=None)
    Egg: float | None = Field(default=None)
    Persen: float | None = Field(default=None)
    Week1: int | None = Field(default=None)