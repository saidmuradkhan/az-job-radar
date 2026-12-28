"""The database as one compressed SQLite file.

The scheduled scrape publishes it as a GitHub release asset and the website reads it from there,
so the live site needs no database server (and has no database quota to run out of).
"""

import gzip
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from az_job_radar.db import ScrapeRun, VacancyRow, get_engine, load_recent
from az_job_radar.models import Vacancy

KEEP = timedelta(days=60)  # longer than the 45 days in which duplicates are looked for
DOWNLOAD_TIMEOUT = 20  # seconds


def write_snapshot(engine: Engine, target: Path) -> int:
    """Drop ads not seen for a while and write the compressed database. Returns its size."""
    if engine.dialect.name != "sqlite" or not engine.url.database:
        raise ValueError("A snapshot can only be made from a SQLite file")

    oldest = datetime.now(UTC) - KEEP
    with Session(engine) as session:
        session.execute(delete(VacancyRow).where(VacancyRow.last_seen_at < oldest))
        session.execute(delete(ScrapeRun).where(ScrapeRun.started_at < oldest))
        session.commit()
    engine.dispose()

    source = Path(engine.url.database)
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("VACUUM")
    with source.open("rb") as raw, gzip.open(target, "wb") as packed:
        shutil.copyfileobj(raw, packed)
    return target.stat().st_size


def read_snapshot(url: str, since: datetime) -> list[Vacancy]:
    """Download the published database and load the ads seen after `since`."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        packed = Path(folder) / "radar.db.gz"
        with (
            httpx.stream("GET", url, follow_redirects=True, timeout=DOWNLOAD_TIMEOUT) as response,
            packed.open("wb") as file,
        ):
            response.raise_for_status()
            for chunk in response.iter_bytes():
                file.write(chunk)

        path = Path(folder) / "radar.db"
        with gzip.open(packed, "rb") as compressed, path.open("wb") as raw:
            shutil.copyfileobj(compressed, raw)

        engine = get_engine(f"sqlite:///{path}", migrate_schema=False)
        try:
            return load_recent(engine, since)
        finally:
            engine.dispose()


def snapshot_url() -> str | None:
    return os.environ.get("SNAPSHOT_URL") or None
