from fastapi import APIRouter


router = APIRouter()
@router.post("/senddata")
def sendata():
    return {"message": "Data sent successfully"}