from datetime import datetime

from sqlmodel import SQLModel, Field

class KetAyamMkn(SQLModel, table=True):
    __tablename__ = "ketayammkn"
    ID_ayam: int | None = Field(default=None)
    Tgl : int | None = Field(default=None, primary_key=True)
    Jenis: int | None = Field(default=None, primary_key=True)
   
