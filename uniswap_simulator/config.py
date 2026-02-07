import os
from pathlib import Path

from dotenv import load_dotenv


load_dotenv()


def get_database_url() -> str:
    url = os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg2://postgres:postgres@localhost:5432/uniswap_simulator",
    )
    return url


PROJECT_ROOT = Path(__file__).resolve().parent
