import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
MODEL_DIR = INSTANCE_DIR / "models"


def _resolve_database_uri() -> str:
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if db_url:
        if db_url.startswith("postgres://"):
            return db_url.replace("postgres://", "postgresql://", 1)
        return db_url
    INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
    sqlite_path = INSTANCE_DIR / "aquapredict.db"
    return f"sqlite:///{sqlite_path.as_posix()}"


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "aquapredict-dev-secret-change-in-prod")
    SQLALCHEMY_DATABASE_URI = _resolve_database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
    }
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = 3600
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    MODEL_ARTIFACTS_DIR = str(MODEL_DIR)


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = True
