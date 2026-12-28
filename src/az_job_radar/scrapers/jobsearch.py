import json
import logging
import re
from datetime import date

import httpx
from bs4 import BeautifulSoup

from az_job_radar.models import Vacancy
from az_job_radar.parsing import parse_currency, parse_listing_date, parse_salary
from az_job_radar.robots import RobotsPolicy
from az_job_radar.scrapers.base import BaseScraper, find_job_posting, flight_data
from az_job_radar.scrapers.posting import fill_from_posting

BASE_URL = "https://jobsearch.az"
SITEMAP_URL = f"{BASE_URL}/sitemap.xml"
VACANCY_URL = BASE_URL + "/vacancies/{slug}"
SITEMAP_VACANCY = re.compile(r"<loc>(https://jobsearch\.az/vacancies/[^<]*-(\d+))</loc>")

logger = logging.getLogger(__name__)


def newest_items(text: str) -> list[dict]:
    """The page streams its first 50 ads as {"initialResponse": {"data": {"items": [...]}}}."""
    data = flight_data(text)
    key = '"initialResponse":'
    start = data.find(key)
    if start == -1:
        return []
    response, _ = json.JSONDecoder().raw_decode(data, start + len(key))
    return (response.get("data") or {}).get("items") or []


class JobSearchScraper(BaseScraper):
    source = "jobsearch.az"
    # The newest 50. Older ads load through the blocked /api/, so they come from the sitemap.
    start_urls = (f"{BASE_URL}/",)

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        robots: RobotsPolicy | None = None,
        today: date | None = None,
    ) -> None:
        super().__init__(client, robots)
        self.today = today

    def parse_listing(self, text: str) -> list[Vacancy]:
        today = self.today or date.today()
        vacancies = []
        for item in newest_items(text):
            title = (item.get("title") or "").strip()
            if not title or not item.get("id"):
                continue

            company = item.get("company") or {}
            salary_text = str(item.get("salary") or "")
            salary_min, salary_max = parse_salary(salary_text)
            # VIP ads always say "Bu gün", whatever their real date is.
            posted = None if item.get("is_vip") else item.get("start_date")
            vacancies.append(
                Vacancy(
                    source=self.source,
                    external_id=str(item["id"]),
                    title=title,
                    company="" if item.get("hide_company") else company.get("title") or "",
                    url=VACANCY_URL.format(slug=item.get("slug") or item["id"]),
                    published_on=parse_listing_date(posted, today),
                    salary_min=salary_min,
                    salary_max=salary_max,
                    currency=parse_currency(salary_text),
                )
            )
        return vacancies

    def detail_url(self, vacancy: Vacancy) -> str | None:
        return vacancy.url

    def parse_detail(self, text: str, vacancy: Vacancy) -> Vacancy:
        return fill_from_posting(text, vacancy)

    async def scrape(self, details: bool = False, skip: set[str] | None = None) -> list[Vacancy]:
        skip = skip or set()
        vacancies = await super().scrape(details=details, skip=skip)
        if not details:
            return vacancies

        opened = sum(vacancy.uid not in skip for vacancy in vacancies)
        known = skip | {vacancy.uid for vacancy in vacancies}
        older = await self.scrape_older(known, limit=max(self.max_details - opened, 0))
        return vacancies + older

    async def scrape_older(self, known: set[str], limit: int) -> list[Vacancy]:
        """Open ads from the sitemap that were never read, newest first."""
        vacancies = []
        try:
            sitemap = await self.fetch(SITEMAP_URL) or ""
        except httpx.HTTPError as error:
            logger.warning("%s: sitemap failed: %s", self.source, error)
            return []

        found = {int(number): url for url, number in SITEMAP_VACANCY.findall(sitemap)}
        unread = [n for n in sorted(found, reverse=True) if f"{self.source}:{n}" not in known]
        for number in unread[:limit]:
            try:
                text = await self.fetch(found[number])
            except httpx.HTTPError as error:
                logger.warning("%s: page %s failed: %s", self.source, found[number], error)
                continue
            posting = find_job_posting(BeautifulSoup(text or "", "html.parser"))
            title = (posting.get("title") or "").strip()
            if title:
                vacancy = Vacancy(self.source, str(number), title, "", found[number])
                vacancies.append(self.parse_detail(text, vacancy))
        return vacancies
