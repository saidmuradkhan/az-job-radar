import os
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import JSON, DateTime, Engine, Numeric, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from az_job_radar.analysis import analyze
from az_job_radar.duplicates import find_duplicates
from az_job_radar.models import Vacancy

DEFAULT_DATABASE_URL = "sqlite:///az_job_radar.db"
MIGRATIONS = Path(__file__).parent / "migrations"
CONNECT_TIMEOUT = 10  # seconds


class Base(DeclarativeBase):
    pass


class VacancyRow(Base):
    __tablename__ = "vacancies"

    uid: Mapped[str] = mapped_column(String, primary_key=True)
    source: Mapped[str] = mapped_column(String, index=True)
    external_id: Mapped[str] = mapped_column(String)
    title: Mapped[str] = mapped_column(String)
    company: Mapped[str] = mapped_column(String)
    url: Mapped[str] = mapped_column(String)
    location: Mapped[str | None] = mapped_column(String)
    published_on: Mapped[date | None]
    salary_min: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    salary_max: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String)
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String, index=True, default="other")
    tags: Mapped[list[str]] = mapped_column(JSON)
    languages: Mapped[list[str]] = mapped_column(JSON, default=list)
    experience_years: Mapped[int | None]
    seniority: Mapped[str | None] = mapped_column(String)
    work_mode: Mapped[str | None] = mapped_column(String)
    employment_type: Mapped[str | None] = mapped_column(String)
    higher_education: Mapped[bool] = mapped_column(default=False)
    duplicate_of: Mapped[str | None] = mapped_column(String, index=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class ScrapeRun(Base):
    __tablename__ = "scrape_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String, default="running")
    found: Mapped[int] = mapped_column(default=0)
    new: Mapped[int] = mapped_column(default=0)
    duplicates: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(Text)


def database_url() -> str:
    url = os.environ.get("DATABASE_URL") or DEFAULT_DATABASE_URL
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url.removeprefix(prefix)
    return url


def get_engine(url: str | None = None, migrate_schema: bool = True) -> Engine:
    """Create the engine; with migrate_schema it connects at once to update the schema.

    The web app passes migrate_schema=False so that it starts even while the database
    is down (the scrape job runs the migrations instead).
    """
    url = url or database_url()
    options = {}
    if url.startswith("postgresql"):
        # Neon's connection pooler can't keep prepared statements between requests,
        # and serverless connections may be closed while idle.
        # Give up on a dead server instead of using up the function's time limit.
        options = {
            "connect_args": {"prepare_threshold": None, "connect_timeout": CONNECT_TIMEOUT},
            "pool_pre_ping": True,
        }
    engine = create_engine(url, **options)
    if migrate_schema:
        migrate(engine)
    return engine


def migrate(engine: Engine) -> None:
    """Bring the database schema up to date (the files are in migrations/versions)."""
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")


LISTING_FIELDS = (
    "source",
    "external_id",
    "title",
    "company",
    "url",
    "location",
    "published_on",
    "salary_min",
    "salary_max",
    "currency",
)
ANALYSIS_FIELDS = (
    "description",
    "category",
    "tags",
    "languages",
    "experience_years",
    "seniority",
    "work_mode",
    "employment_type",
    "higher_education",
)


def fill_row(row: VacancyRow, vacancy: Vacancy) -> None:
    fields = set(LISTING_FIELDS)
    if row.description and not vacancy.description:
        # Seen on a listing page only: keep what the detail page told us and the listing doesn't.
        fields -= {name for name in ("company", "location") if not getattr(vacancy, name)}
        if row.published_on:
            fields.discard("published_on")
        if vacancy.salary_min is None and vacancy.salary_max is None:
            fields -= {"salary_min", "salary_max", "currency"}
    for name in fields:
        setattr(row, name, getattr(vacancy, name))

    # Known vacancies are re-scraped without their detail page,
    # so don't replace a full analysis with a title-only one.
    if vacancy.description or not row.description:
        for name in ANALYSIS_FIELDS:
            value = getattr(vacancy, name)
            setattr(row, name, list(value) if isinstance(value, tuple) else value)


def upsert_vacancies(session: Session, vacancies: list[Vacancy], seen_at: datetime) -> int:
    """Insert new vacancies and refresh known ones. Returns how many were new."""
    uids = [vacancy.uid for vacancy in vacancies]
    existing = {
        row.uid: row for row in session.scalars(select(VacancyRow).where(VacancyRow.uid.in_(uids)))
    }

    new_count = 0
    for vacancy in vacancies:
        row = existing.get(vacancy.uid)
        if row is None:
            row = VacancyRow(uid=vacancy.uid, first_seen_at=seen_at)
            session.add(row)
            existing[vacancy.uid] = row
            new_count += 1
        fill_row(row, vacancy)
        row.last_seen_at = seen_at
    return new_count


def mark_duplicates(session: Session, since: datetime) -> int:
    """Link cross-site copies of the same job. Returns how many copies were found."""
    rows = session.scalars(select(VacancyRow).where(VacancyRow.last_seen_at >= since)).all()
    duplicates = find_duplicates(rows)
    for row in rows:
        row.duplicate_of = duplicates.get(row.uid)
    return len(duplicates)


def uids_with_description(engine: Engine) -> set[str]:
    """Vacancies whose detail page we already read, so the next scrape can skip them."""
    with Session(engine) as session:
        return set(session.scalars(select(VacancyRow.uid).where(VacancyRow.description != "")))


def row_to_vacancy(row: VacancyRow) -> Vacancy:
    values = {name: getattr(row, name) for name in (*LISTING_FIELDS, *ANALYSIS_FIELDS)}
    values["tags"] = tuple(row.tags or ())
    values["languages"] = tuple(row.languages or ())
    return Vacancy(**values)


def load_recent(engine: Engine, since: datetime) -> list[Vacancy]:
    """Vacancies that were still online at some point after `since`."""
    with Session(engine) as session:
        rows = session.scalars(select(VacancyRow).where(VacancyRow.last_seen_at >= since))
        return [row_to_vacancy(row) for row in rows]


def reanalyze(engine: Engine, since: datetime) -> int:
    """Run the current analysis rules again on stored ads, e.g. after adding new skills."""
    with Session(engine) as session:
        rows = session.scalars(select(VacancyRow)).all()
        for row in rows:
            analysis = analyze(row.title, row.description)
            for name, value in asdict(analysis).items():
                setattr(row, name, list(value) if isinstance(value, tuple) else value)
        mark_duplicates(session, since)
        session.commit()
        return len(rows)
