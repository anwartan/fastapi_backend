from datetime import datetime

from sqlmodel import SQLModel, Field

class Standart(SQLModel, table=True):
    __tablename__ = "standard"
    No: int | None = Field(default=None)
    Day1 : int | None = Field(default=None, primary_key=True)
    Day2: int | None = Field(default=None, primary_key=True)
    Makan1: int | None = Field(default=None)
    Makan2: int | None = Field(default=None)
