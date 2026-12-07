from contextlib import contextmanager
from typing import Iterator
import psycopg
from psycopg.rows import dict_row

from backend.app.core.config import DATABASE_URL


@contextmanager
def get_conn() -> Iterator[psycopg.Connection]:
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        yield conn
