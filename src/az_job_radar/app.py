import asyncio
import logging
import os
import sqlite3
import time
import zlib
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BeforeValidator, NonNegativeInt
from sqlalchemy.exc import SQLAlchemyError

from az_job_radar.collect import collect
from az_job_radar.dashboard import UNAVAILABLE_HTML, render_dashboard
from az_job_radar.db import get_engine, load_recent
from az_job_radar.duplicates import find_duplicates
from az_job_radar.models import Vacancy
from az_job_radar.phrases import employer_count, phrase_counts
from az_job_radar.search import Filters, facets, search
from az_job_radar.snapshot import read_snapshot, snapshot_url
from az_job_radar.stats import salary_stats, technology_stats

Fetch = Callable[[], Awaitable[list[Vacancy]]]
RECENT = timedelta(days=30)
RETRY_AFTER_SECONDS = 60
CACHE_SECONDS = 30 * 60
# New ads arrive every 3 hours, so the CDN can answer most requests without starting the function,
# and may keep showing the last page for a day while it fetches a newer one.
CDN_CACHE = f"public, max-age=0, s-maxage={CACHE_SECONDS}, stale-while-revalidate=86400"

logger = logging.getLogger(__name__)


SNAPSHOT_ERRORS = (httpx.HTTPError, OSError, EOFError, zlib.error, sqlite3.Error, SQLAlchemyError)


class DataUnavailable(Exception):
    """The vacancies can't be read right now (for example, the database is down)."""


# HTML forms send "" for an empty number field; treat it as "no filter".
OptionalNumber = Annotated[
    NonNegativeInt | None, BeforeValidator(lambda value: value if value != "" else None)
]


@dataclass
class Catalog:
    """Vacancies with cross-site copies folded into the copy we show."""

    vacancies: list[Vacancy] = field(default_factory=list)
    copies: dict[str, list[Vacancy]] = field(default_factory=dict)
    phrase_background: Counter = field(default_factory=Counter)
    employers: int = 0

    @classmethod
    def build(cls, vacancies: list[Vacancy]) -> "Catalog":
        duplicates = find_duplicates(vacancies)
        copies: dict[str, list[Vacancy]] = defaultdict(list)
        for vacancy in vacancies:
            if vacancy.uid in duplicates:
                copies[duplicates[vacancy.uid]].append(vacancy)
        kept = [v for v in vacancies if v.uid not in duplicates]
        return cls(
            vacancies=kept,
            copies=dict(copies),
            phrase_background=phrase_counts(kept),
            employers=employer_count(kept),
        )

    def get(self, uid: str) -> Vacancy | None:
        return next((v for v in self.vacancies if v.uid == uid), None)

    def sources(self, vacancy: Vacancy) -> set[str]:
        return {vacancy.source, *(copy.source for copy in self.copies.get(vacancy.uid, []))}

    def facets(self, found: list[Vacancy]) -> dict[str, list[tuple[str, int]]]:
        # Compare with all ads only for a narrower group, otherwise everything looks ordinary.
        if len(found) * 2 > len(self.vacancies):
            return facets(found)
        return facets(found, background=self.phrase_background, background_size=self.employers)

    def search(self, filters: Filters) -> list[Vacancy]:
        found = search(self.vacancies, replace(filters, source=None))
        if filters.source:
            found = [v for v in found if filters.source in self.sources(v)]
        return found


class VacancyCache:
    def __init__(self, fetch: Fetch, ttl_seconds: float) -> None:
        self.fetch = fetch
        self.ttl_seconds = ttl_seconds
        self.catalog = Catalog()
        self.fetched_at: float | None = None
        self.failed_at: float | None = None
        self._lock = asyncio.Lock()

    async def get(self) -> Catalog:
        """The cached catalog, refreshed when it is older than the TTL.

        If the source is down, keep serving the last catalog we have and try again
        only after RETRY_AFTER_SECONDS, so an outage doesn't mean a retry per request.
        """
        async with self._lock:
            now = time.time()
            fresh = self.fetched_at is not None and now - self.fetched_at <= self.ttl_seconds
            waiting = self.failed_at is not None and now - self.failed_at < RETRY_AFTER_SECONDS
            if not fresh and not waiting:
                try:
                    self.catalog = Catalog.build(await self.fetch())
                except DataUnavailable as error:
                    self.failed_at = time.time()
                    logger.warning("Could not load vacancies: %s", error.__cause__ or error)
                else:
                    self.fetched_at = time.time()
                    self.failed_at = None
            if self.fetched_at is None:
                raise DataUnavailable("No vacancies have been loaded yet")
        return self.catalog


def as_number(value):
    return float(value) if value is not None else None


def vacancy_to_dict(vacancy: Vacancy, copies: list[Vacancy] | None = None) -> dict:
    return {
        "uid": vacancy.uid,
        "source": vacancy.source,
        "title": vacancy.title,
        "company": vacancy.company,
        "url": vacancy.url,
        "location": vacancy.location,
        "published_on": vacancy.published_on.isoformat() if vacancy.published_on else None,
        "salary_min": as_number(vacancy.salary_min),
        "salary_max": as_number(vacancy.salary_max),
        "currency": vacancy.currency,
        "category": vacancy.category,
        "tags": list(vacancy.tags),
        "languages": list(vacancy.languages),
        "experience_years": vacancy.experience_years,
        "seniority": vacancy.seniority,
        "work_mode": vacancy.work_mode,
        "employment_type": vacancy.employment_type,
        "higher_education": vacancy.higher_education,
        "also_on": [{"source": c.source, "url": c.url} for c in copies or []],
    }


def filters_from_query(
    q: str = "",
    category: str | None = None,
    tag: Annotated[list[str] | None, Query()] = None,
    language: Annotated[list[str] | None, Query()] = None,
    phrase: Annotated[list[str] | None, Query()] = None,
    seniority: str | None = None,
    work_mode: str | None = None,
    employment_type: str | None = None,
    max_experience: OptionalNumber = None,
    min_salary: OptionalNumber = None,
    salary_only: bool = False,
    no_degree: bool = False,
    city: str | None = None,
    source: str | None = None,
) -> Filters:
    return Filters(
        q=q,
        category=category or None,
        tags=tag or [],
        languages=language or [],
        phrases=phrase or [],
        seniority=seniority or None,
        work_mode=work_mode or None,
        employment_type=employment_type or None,
        max_experience=max_experience,
        min_salary=min_salary,
        salary_only=salary_only,
        no_degree=no_degree,
        city=city or None,
        source=source or None,
    )


def create_app(
    fetch: Fetch = collect,
    cache_ttl_seconds: float = CACHE_SECONDS,
    source: str = "live",
) -> FastAPI:
    app = FastAPI(title="az-job-radar", version="0.2.0")
    app.state.cache = VacancyCache(fetch, cache_ttl_seconds)

    @app.exception_handler(DataUnavailable)
    async def data_unavailable(request: Request, error: DataUnavailable):
        headers = {"Retry-After": str(RETRY_AFTER_SECONDS)}
        if request.url.path == "/":
            return HTMLResponse(UNAVAILABLE_HTML, status_code=503, headers=headers)
        return JSONResponse(
            {"detail": "Vacancy data is temporarily unavailable"},
            status_code=503,
            headers=headers,
        )

    @app.middleware("http")
    async def cache_on_cdn(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        has_data = path == "/" or path.startswith(("/vacancies", "/stats/"))
        if has_data and response.status_code == 200:
            response.headers["Cache-Control"] = CDN_CACHE
        return response

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "source": source}

    @app.get("/vacancies")
    async def list_vacancies(
        request: Request,
        filters: Annotated[Filters, Depends(filters_from_query)],
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> dict:
        catalog: Catalog = await request.app.state.cache.get()
        found = catalog.search(filters)
        start = (page - 1) * per_page
        return {
            "count": len(found),
            "page": page,
            "items": [
                vacancy_to_dict(v, catalog.copies.get(v.uid))
                for v in found[start : start + per_page]
            ],
            "facets": catalog.facets(found),
        }

    @app.get("/vacancies/{uid:path}")
    async def get_vacancy(request: Request, uid: str) -> dict:
        catalog: Catalog = await request.app.state.cache.get()
        vacancy = catalog.get(uid)
        if vacancy is None:
            raise HTTPException(status_code=404, detail="Vacancy not found")
        return vacancy_to_dict(vacancy, catalog.copies.get(uid)) | {
            "description": vacancy.description
        }

    @app.get("/stats/technologies")
    async def technologies(
        request: Request,
        filters: Annotated[Filters, Depends(filters_from_query)],
        group: str | None = None,
        top: Annotated[int, Query(ge=1, le=100)] = 20,
    ) -> dict:
        catalog: Catalog = await request.app.state.cache.get()
        return technology_stats(catalog.search(filters), group=group or None, top=top)

    @app.get("/stats/salaries")
    async def salaries(
        request: Request, filters: Annotated[Filters, Depends(filters_from_query)]
    ) -> dict:
        catalog: Catalog = await request.app.state.cache.get()
        return salary_stats(catalog.search(filters))

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def dashboard(
        request: Request,
        filters: Annotated[Filters, Depends(filters_from_query)],
        page: Annotated[int, Query(ge=1)] = 1,
    ) -> str:
        catalog: Catalog = await request.app.state.cache.get()
        return render_dashboard(catalog, filters, query=request.url.query, page=page)

    return app


def create_app_from_env() -> FastAPI:
    """Read the published snapshot, else the database, else scrape live.

    SNAPSHOT_URL wins over DATABASE_URL.
    """
    if url := snapshot_url():

        async def fetch_snapshot() -> list[Vacancy]:
            try:
                return await asyncio.to_thread(read_snapshot, url, datetime.now(UTC) - RECENT)
            except SNAPSHOT_ERRORS as error:
                raise DataUnavailable("The snapshot can't be read") from error

        return create_app(fetch=fetch_snapshot, source="snapshot")

    if not os.environ.get("DATABASE_URL"):
        return create_app()

    # Don't connect while the app starts: if the database is down, the app should
    # still start and answer 503 instead of crashing on every request.
    engine = get_engine(migrate_schema=False)

    async def fetch() -> list[Vacancy]:
        since = datetime.now(UTC) - RECENT
        try:
            return await asyncio.to_thread(load_recent, engine, since)
        except SQLAlchemyError as error:
            raise DataUnavailable("The database can't be read") from error

    app = create_app(fetch=fetch, source="database")
    app.state.engine = engine
    return app
