import re
from datetime import date
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from az_job_radar.models import Vacancy
from az_job_radar.parsing import parse_listing_date
from az_job_radar.robots import RobotsPolicy
from az_job_radar.scrapers.base import BaseScraper, select_text, tag_text
from az_job_radar.scrapers.posting import fill_from_posting

BASE_URL = "https://busy.az"
LISTING_URL = f"{BASE_URL}/vacancies"
VACANCY_ID = re.compile(r"/vacancy/(\d+)")


class BusyScraper(BaseScraper):
    source = "busy.az"
    start_urls = (LISTING_URL,)
    max_pages = 5

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        robots: RobotsPolicy | None = None,
        today: date | None = None,
    ) -> None:
        super().__init__(client, robots)
        self.today = today

    def parse_listing(self, text: str) -> list[Vacancy]:
        soup = BeautifulSoup(text, "html.parser")
        today = self.today or date.today()
        vacancies = []

        for card in soup.select(".job-card-title"):
            link = card.select_one("h3 a[href]")
            match = VACANCY_ID.search(link["href"]) if link else None
            title = tag_text(link)
            if not match or not title:
                continue

            place = card.select_one(".icon-material-outline-location-on")
            posted = card.select_one(".icon-material-outline-access-time")
            vacancies.append(
                Vacancy(
                    source=self.source,
                    external_id=match.group(1),
                    title=title,
                    company=select_text(card, ".job-card-meta p") or "",
                    url=urljoin(BASE_URL, link["href"]),
                    location=(tag_text(place.parent) or None) if place else None,
                    published_on=parse_listing_date(tag_text(posted.parent), today)
                    if posted
                    else None,
                )
            )
        return vacancies

    def next_page_url(self, text: str, current_url: str) -> str | None:
        page = int(httpx.URL(current_url).params.get("page", 1)) + 1
        link = BeautifulSoup(text, "html.parser").select_one(f'a[href="/vacancies?page={page}"]')
        return f"{LISTING_URL}?page={page}" if link else None

    def detail_url(self, vacancy: Vacancy) -> str | None:
        return vacancy.url

    def parse_detail(self, text: str, vacancy: Vacancy) -> Vacancy:
        return fill_from_posting(text, vacancy)
