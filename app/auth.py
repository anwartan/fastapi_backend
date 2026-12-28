from datetime import datetime, time, timedelta, timezone
from math import e
from multiprocessing import Value
import os
import re
import secrets
from typing import Optional
from fastapi import Depends, HTTPException, Security, status, BackgroundTasks
from jose import JWTError
import jwt
from passlib.context import CryptContext
from fastapi.security import APIKeyHeader, OAuth2PasswordBearer
from sqlalchemy import true
from app.model.farm.login import Login
from app.model.kafe.member import Member
from sqlmodel import select
from app.database import SessionDB1, SessionDBKafeLogin, get_session_kafe_login

SECRET_KEY = "your_secret_key_here"
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_DAYS = 1
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")



def verify_password(plain_password, hashed_password):
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password):
    return pwd_context.hash(password)
def create_access_token(data: dict, expires_delta: Optional[timedelta] = None):
    to_encode = data.copy()
    expired=datetime.now(timezone.utc)+(expires_delta or timedelta(days=ACCESS_TOKEN_EXPIRE_DAYS))
    to_encode.update({"exp": expired})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
def decode_access_token(token: str):
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload
    except JWTError:
        return None

def machine_auth(
    
) :
    ori_api_key = os.getenv("MESIN_API_KEY", "")
    request_api_key = request.get("api_key", "")
    if ori_api_key != request_api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API Key",
            headers={"WWW-Authenticate": "Bearer"},
        )   

# auto_error=False agar kita bisa mengatur pesan error 401 sendiri
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
async def verifikasi_api_key(api_key: str = Security(api_key_header)):

    ori_api_key = os.getenv("MESIN_API_KEY", "")


    if not api_key or not ori_api_key or not secrets.compare_digest(api_key.strip(), ori_api_key.strip()):

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API Key tidak valid atau tidak ditemukan",
        )

        
def get_current_user(
    session: SessionDBKafeLogin,
    token: str = Depends(oauth2_scheme),
)-> Member:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    payload = decode_access_token(token)
    if payload is None:
        raise credentials_exception

    username: str = payload.get("sub")
    if username is None:
        raise credentials_exception

    user_statement = select(Member).where(Member.Username == username)
    user = session.exec(user_statement).first()

    if user is None:
        raise credentials_exception

    # CEK STATUS AKUN
    if user.Active == 0:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account disabled",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return user



def get_current_user_farm(
    session: SessionDB1,
    token: str = Depends(oauth2_scheme),
)-> Member:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


        
    payload = decode_access_token(token)
    if payload is None:
        raise credentials_exception

    username: str = payload.get("sub")
    if username is None:
        raise credentials_exception

    user = select(Login).where(Login.Username == username)
    result = session.exec(user).first()
    if result is None:
        raise credentials_exception
    if result.Active == 0:
        raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Account disabled",
                    headers={"WWW-Authenticate": "Bearer"},
                )
    
    return {
        "User": result.User,
        "Username": result.Username,
        "Tingkat": result.Tingkat,
        "IDMember": result.IDMember,
        "Active": result.Active,
        "EmailVerified": result.EmailVerified,
        "Email": result.Email,
    }

