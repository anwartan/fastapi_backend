
from pydantic import BaseModel


class Pickuptelurrequest(BaseModel):
    kandang: str
    ikat: int
    papan: int
    butir: int
    tipe: str
    jenis_ayam: str
