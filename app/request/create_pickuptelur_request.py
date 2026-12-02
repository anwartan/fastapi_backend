
from pydantic import BaseModel
from app.request.pickuptelur_request import Pickuptelurrequest


class Createpickuptelurrequest(BaseModel):
    data: list[Pickuptelurrequest]
