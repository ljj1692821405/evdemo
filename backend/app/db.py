# -*- coding: utf-8 -*-
"""数据库连接工具"""
from contextlib import contextmanager
from typing import Generator

import psycopg
from app.config import pg_settings


@contextmanager
def get_db_connection() -> Generator[psycopg.Connection, None, None]:
    """获取 PostgreSQL 连接的上下文管理器"""
    cfg = pg_settings()
    conninfo = (
        f"host={cfg.host} port={cfg.port} user={cfg.user} "
        f"password={cfg.pwd} dbname={cfg.db} connect_timeout=10"
    )
    conn = psycopg.connect(conninfo)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
