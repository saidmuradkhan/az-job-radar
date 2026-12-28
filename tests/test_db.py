from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.orm import Session

from az_job_radar import db
from az_job_radar.db import (
    DEFAULT_DATABASE_URL,
    Base,
    VacancyRow,
    database_url,
    get_engine,
    mark_duplicates,
    upsert_vacancies,
)
from az_job_radar.models import Vacancy


@pytest.fixture
def engine():
    engine = get_engine("sqlite://")
    yield engine
    engine.dispose()


def test_tables_are_created(engine):
    assert set(inspect(engine).get_table_names()) == {"vacancies", "scrape_runs", "alembic_version"}


def test_database_url_defaults_to_sqlite(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert database_url() == DEFAULT_DATABASE_URL


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("postgres://u:p@host/db", "postgresql+psycopg://u:p@host/db"),
        (
            "postgresql://u:p@host/db?sslmode=require",
            "postgresql+psycopg://u:p@host/db?sslmode=require",
        ),
        ("sqlite:///other.db", "sqlite:///other.db"),
    ],
)
def test_database_url_uses_psycopg_for_postgres(monkeypatch, given, expected):
    monkeypatch.setenv("DATABASE_URL", given)
    assert database_url() == expected


def make_vacancy(external_id="1", **overrides) -> Vacancy:
    data = {
        "source": "boss.az",
        "external_id": external_id,
        "title": "Python Developer",
        "company": "Acme",
        "url": f"https://boss.az/vacancies/{external_id}",
        "published_on": date(2026, 10, 6),
        "salary_min": Decimal("1500"),
        "salary_max": Decimal("2000"),
        "tags": ("python",),
    }
    data.update(overrides)
    return Vacancy(**data)


MONDAY = datetime(2026, 10, 5, 9, 0, tzinfo=UTC)
TUESDAY = datetime(2026, 10, 6, 9, 0, tzinfo=UTC)


def test_upsert_inserts_new_vacancies(engine):
    with Session(engine) as session:
        new = upsert_vacancies(session, [make_vacancy("1"), make_vacancy("2")], MONDAY)
        session.commit()

        row = session.get(VacancyRow, "boss.az:1")

    assert new == 2
    assert row.title == "Python Developer"
    assert row.salary_min == Decimal("1500")
    assert row.tags == ["python"]
    assert row.first_seen_at == row.last_seen_at


def test_upsert_updates_known_vacancies_and_keeps_first_seen(engine):
    with Session(engine) as session:
        upsert_vacancies(session, [make_vacancy("1")], MONDAY)
        session.commit()

    with Session(engine) as session:
        new = upsert_vacancies(
            session, [make_vacancy("1", title="Senior Python Developer")], TUESDAY
        )
        session.commit()
        rows = session.scalars(select(VacancyRow)).all()

    assert new == 0
    assert len(rows) == 1
    assert rows[0].title == "Senior Python Developer"
    assert rows[0].first_seen_at.date() == MONDAY.date()
    assert rows[0].last_seen_at.date() == TUESDAY.date()


def test_upsert_handles_duplicates_in_one_batch(engine):
    with Session(engine) as session:
        new = upsert_vacancies(session, [make_vacancy("1"), make_vacancy("1")], MONDAY)
        session.commit()

        assert new == 1
        assert session.scalar(select(func.count()).select_from(VacancyRow)) == 1


def test_analysis_is_kept_when_a_known_vacancy_comes_back_without_description(engine):
    analysed = make_vacancy(
        "1", description="2 il təcrübə", category="it", experience_years=2, languages=("english",)
    )
    with Session(engine) as session:
        upsert_vacancies(session, [analysed], MONDAY)
        session.commit()

    with Session(engine) as session:
        upsert_vacancies(session, [make_vacancy("1", title="Python Dev", tags=())], TUESDAY)
        session.commit()
        row = session.get(VacancyRow, "boss.az:1")

    assert row.title == "Python Dev"
    assert row.description == "2 il təcrübə"
    assert row.experience_years == 2
    assert row.languages == ["english"]
    assert row.tags == ["python"]


def test_mark_duplicates_links_copies_from_other_sites(engine):
    boss = make_vacancy("1", company="PASHA Bank ASC")
    hellojob = make_vacancy("2", source="hellojob.az", company="Pasha Bank", description="Django")
    other = make_vacancy("3", title="Java Developer")

    with Session(engine) as session:
        upsert_vacancies(session, [boss, hellojob, other], MONDAY)
        found = mark_duplicates(session, since=MONDAY)
        session.commit()
        rows = {row.uid: row.duplicate_of for row in session.scalars(select(VacancyRow))}

    assert found == 1
    assert rows == {"boss.az:1": "hellojob.az:2", "hellojob.az:2": None, "boss.az:3": None}


def test_postgres_driver_is_installed():
    engine = create_engine("postgresql+psycopg://user:secret@localhost/radar")
    assert engine.dialect.driver == "psycopg"


def test_migrations_match_the_models(engine):
    with engine.connect() as connection:
        context = MigrationContext.configure(connection)
        assert compare_metadata(context, Base.metadata) == []


def test_migrations_adopt_tables_created_before_them(tmp_path):
    url = f"sqlite:///{tmp_path / 'old.db'}"
    old = create_engine(url)
    Base.metadata.create_all(old)
    old.dispose()

    engine = get_engine(url)

    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0002"
    engine.dispose()


def test_engine_can_skip_migrations(tmp_path):
    engine = get_engine(f"sqlite:///{tmp_path / 'radar.db'}", migrate_schema=False)
    assert inspect(engine).get_table_names() == []
    engine.dispose()


def test_postgres_connections_time_out(monkeypatch):
    calls = []
    monkeypatch.setattr(db, "create_engine", lambda url, **options: calls.append(options))
    get_engine("postgresql+psycopg://user:pw@db.example/radar", migrate_schema=False)
    assert calls[0]["connect_args"]["connect_timeout"] == db.CONNECT_TIMEOUT


def test_details_survive_a_listing_only_scrape(engine):
    detailed = make_vacancy(
        "1",
        description="Django",
        location="Bakı",
        published_on=date(2026, 10, 1),
        salary_min=Decimal("900"),
        salary_max=Decimal("900"),
    )
    listed = make_vacancy(
        "1", company="", published_on=date(2026, 10, 5), salary_min=None, salary_max=None
    )
    with Session(engine) as session:
        upsert_vacancies(session, [detailed], MONDAY)
        upsert_vacancies(session, [listed], MONDAY)
        session.commit()

        row = session.get(VacancyRow, detailed.uid)
        assert (row.company, row.location) == (detailed.company, "Bakı")
        assert row.published_on == date(2026, 10, 1)
        assert row.salary_min == row.salary_max == 900
