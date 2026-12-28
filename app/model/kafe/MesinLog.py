from datetime import date, datetime
import string
from tokenize import String
from typing import Any
from sqlmodel import SQLModel,Field
from pydantic import BaseModel, ConfigDict, Json, field_validator
from sqlalchemy import Text
class MesinLog(SQLModel,table=True):
    __tablename__="mesinlog"
    ID:int = Field(default=None, primary_key=True)
    Tgl: datetime = Field(default_factory=datetime.now)
    Content: str = Field(sa_type=Text, default=None)
