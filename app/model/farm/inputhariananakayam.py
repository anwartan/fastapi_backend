from dataclasses import field
from datetime import date, datetime

from sqlmodel import SQLModel, Field
from sqlalchemy import Column, Integer

class InpHarAnakAyam(SQLModel, table=True):
    __tablename__ = "inpharanakayam"

    ID: int = Field(default=None, primary_key=True, )
    Tgl: date | None = Field(default=None)
    Mati: int | None = Field(default=None)
    Jenis2: str | None = Field(default=None)
    Ket: str | None = Field(default=None)
    Makanan: float |None = Field(default=None)
    Jmlh2: int | None = Field(default=None)

    