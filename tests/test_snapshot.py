import gzip
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from az_job_radar import cli, snapshot
from az_job_radar.app import create_app_from_env
from az_job_radar.db import get_engine, upsert_vacancies
from az_job_radar.models import Vacancy

URL = "https://example.com/az_job_radar.db.gz"


def vacancy(number: str) -> Vacancy:
    return Vacancy(
        source="boss.az",
        external_id=number,
        title=f"Python Developer {number}",
        company=f"Company {number}",
        url=f"https://boss.az/vacancies/{number}",
        description="Python, Django",
    )


@pytest.fixture
def packed(tmp_path):
    """A snapshot with one current, one month-old and one long gone ad."""
    engine = get_engine(f"sqlite:///{tmp_path / 'radar.db'}")
    now = datetime.now(UTC)
    with Session(engine) as session:
        for number, days in (("1", 0), ("2", 40), ("3", 90)):
            upsert_vacancies(session, [vacancy(number)], now - timedelta(days=days))
        session.commit()
    target = tmp_path / "radar.db.gz"
    assert snapshot.write_snapshot(engine, target) == target.stat().st_size
    return target


@pytest.fixture
def serve(monkeypatch):
    """Answer downloads with the given response instead of using the network."""

    def use(status: int = 200, content: bytes = b""):
        transport = httpx.MockTransport(lambda request: httpx.Response(status, content=content))

        def stream(method, url, **options):
            return httpx.Client(transport=transport, **options_for_client(options)).stream(
                method, url
            )

        def options_for_client(options):
            return {key: options[key] for key in ("follow_redirects", "timeout")}

        monkeypatch.setattr(snapshot.httpx, "stream", stream)

    return use


def test_snapshot_round_trip_drops_old_ads(packed, serve):
    serve(content=packed.read_bytes())

    everything = snapshot.read_snapshot(URL, datetime.now(UTC) - timedelta(days=365))
    recent = snapshot.read_snapshot(URL, datetime.now(UTC) - timedelta(days=30))

    assert {v.external_id for v in everything} == {"1", "2"}
    assert [v.external_id for v in recent] == ["1"]
    assert recent[0].description == "Python, Django"


def test_snapshot_needs_a_sqlite_file(tmp_path):
    engine = get_engine("postgresql://user:pass@localhost/db", migrate_schema=False)
    with pytest.raises(ValueError, match="SQLite"):
        snapshot.write_snapshot(engine, tmp_path / "out.gz")


def test_app_reads_the_snapshot(packed, serve, monkeypatch):
    serve(content=packed.read_bytes())
    monkeypatch.setenv("SNAPSHOT_URL", URL)
    monkeypatch.setenv("DATABASE_URL", "postgresql://down.example/db")  # must not be used

    client = TestClient(create_app_from_env())

    response = client.get("/vacancies")
    assert response.json()["count"] == 1
    assert "s-maxage=1800" in response.headers["cache-control"]
    assert client.get("/health").json()["source"] == "snapshot"
    assert "cache-control" not in client.get("/health").headers


@pytest.mark.parametrize(
    ("status", "content"),
    [(404, b""), (200, b"not gzip"), (200, gzip.compress(b"not a database at all" * 100))],
)
def test_broken_snapshot_returns_503(serve, monkeypatch, status, content):
    serve(status, content)
    monkeypatch.setenv("SNAPSHOT_URL", URL)

    response = TestClient(create_app_from_env()).get("/")

    assert response.status_code == 503
    assert "cache-control" not in response.headers


def test_snapshot_command(tmp_path, capsys):
    url = f"sqlite:///{tmp_path / 'radar.db'}"
    target = tmp_path / "out.db.gz"

    assert cli.main(["--database-url", url, "snapshot", str(target)]) == 0

    assert gzip.decompress(target.read_bytes()).startswith(b"SQLite format 3")
    assert "Wrote" in capsys.readouterr().out
