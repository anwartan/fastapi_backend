from datetime import datetime

from sqlmodel import SQLModel, Field

class standard_vaksin(SQLModel, table=True):
    __tablename__ = "standard_vaksin"
    Nomor: int | None = Field(default=None, primary_key=True)
    Vaksin : str | None = Field(default=None)
    ContactNo:int | None = Field(default=None)
    CantactName:str | None = Field(default=None)
    