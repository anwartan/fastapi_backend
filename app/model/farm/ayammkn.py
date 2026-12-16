import datetime

from sqlmodel import SQLModel, Field
from sqlalchemy import Column, Integer

class Ayammkn(SQLModel, table=True):
    __tablename__ = "ayammkn"

    Bulan : int | None = Field(default=None)
    Tgl: int = Field(primary_key=True,)
    ID: str | None = Field(default=None)
    Jmlh: str |None = Field(default=None)
    Jns1: int| None= Field(default=None)
    Jmlh1: str |None = Field(default=None)
