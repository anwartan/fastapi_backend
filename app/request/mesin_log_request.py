

from datetime import datetime


from pydantic import BaseModel, field_validator

class MesinLogRequest(BaseModel):
    id: int
    type: str
    tgl: datetime
    mili: float
    