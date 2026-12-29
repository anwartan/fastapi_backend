import os
from dotenv import load_dotenv
from sqlmodel import create_engine, Session, SQLModel, text
from typing import Annotated
from fastapi import Depends

load_dotenv()
mysql_user = os.getenv("DATABASE_USER")
mysql_password = os.getenv("DATABASE_PASSWORD")
mysql_host = os.getenv("DATABASE_HOST")
mysql_port = os.getenv("DATABASE_PORT")
mysql_database_name = os.getenv("DATABASE_NAME")
mysql_database_name_kafe = os.getenv("DATABASE_NAME_KAFE")
mysql_database_name_kafe_login = os.getenv("DATABASE_NAME_KAFE_LOGIN")
mysql_url = f"mysql+pymysql://{mysql_user}:{mysql_password}@{mysql_host}:{mysql_port}/{mysql_database_name}"
mysql_url_kafe = f"mysql+pymysql://{mysql_user}:{mysql_password}@{mysql_host}:{mysql_port}/{mysql_database_name_kafe}"
mysql_url_kafe_login = f"mysql+pymysql://{mysql_user}:{mysql_password}@{mysql_host}:{mysql_port}/{mysql_database_name_kafe_login}"
# engine_db = create_engine(mysql_url , echo=True, pool_pre_ping=True, pool_recycle=3600,max_overflow=1000)
# engine_db_kafe = create_engine(mysql_url_kafe, echo=True, pool_pre_ping=True, pool_recycle=3600,max_overflow=1000)
# engine_db_kafe_login = create_engine(mysql_url_kafe_login, echo=True, pool_pre_ping=True, pool_recycle=3600,max_overflow=1000)


def _buat_engine(url: str, ukuran: int, cadangan: int):
    return create_engine(
        url,
        echo=os.getenv("SQL_ECHO", "false").lower() == "true",
        pool_pre_ping=True,   # cek koneksi sebelum dipakai
        pool_recycle=int(os.getenv("DB_POOL_RECYCLE", "280")),  # buang koneksi tua sebelum diputus server
        pool_use_lifo=True,
        # Batasi koneksi agar tidak melewati max_user_connections (error 1203).
        # Total maksimum per proses = jumlah (ukuran + cadangan) ketiga engine.
        pool_size=ukuran,
        max_overflow=cadangan,
        pool_timeout=30,  # antre menunggu koneksi kosong, bukan membuka yang baru
        connect_args={
            "connect_timeout": 10,
            "read_timeout": int(os.getenv("DB_READ_TIMEOUT", "30")),
            "write_timeout": int(os.getenv("DB_WRITE_TIMEOUT", "30")),
            # minta server tidak memutus koneksi yang diam sebentar
            "init_command": "SET SESSION wait_timeout=600",
        },
    )


def _angka(nama: str, bawaan: int) -> int:
    return int(os.getenv(nama, str(bawaan)))


engine_db = _buat_engine(mysql_url, _angka("DB_POOL_FARM", 3), _angka("DB_OVERFLOW_FARM", 2))
engine_db_kafe = _buat_engine(mysql_url_kafe, _angka("DB_POOL_KAFE", 2), _angka("DB_OVERFLOW_KAFE", 2))
engine_db_kafe_login = _buat_engine(mysql_url_kafe_login, _angka("DB_POOL_LOGIN", 1), _angka("DB_OVERFLOW_LOGIN", 2))
def get_session():
    session = Session(engine_db)
    try:
        yield session
    finally:
        session.close()

def get_session_kafe():
   
    session = Session(engine_db_kafe)
    try:
        yield session
    finally:
        session.close()
def get_session_kafe_login():
    session = Session(engine_db_kafe_login)
    try:
        yield session
    finally:
        session.close()


def test_database_connection():
    try:
        with Session(engine_db) as session:
            session.exec(text("SELECT 1"))
        with Session(engine_db_kafe) as session:
            session.exec(text("SELECT 1"))
        with Session(engine_db_kafe_login) as session:
            session.exec(text("SELECT 1"))
        print("Database connection successful!")
        
    except Exception as e:
        print(f"Database connection failed: {e}")


SessionDB1 = Annotated[Session, Depends(get_session)]
SessionDBKafe = Annotated[Session, Depends(get_session_kafe)]
SessionDBKafeLogin = Annotated[Session, Depends(get_session_kafe_login)]
