import re
from datetime import date
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from az_job_radar.models import Vacancy
from az_job_radar.parsing import parse_currency, parse_listing_date, parse_salary
from az_job_radar.robots import RobotsPolicy
from az_job_radar.scrapers.base import BaseScraper, select_text
from az_job_radar.scrapers.posting import fill_from_posting

BASE_URL = "https://www.hellojob.az"


def vacancy_id(url: str) -> str:
    """The number at the end of the address, or the whole name for the few ads without one."""
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    number = re.search(r"-(\d{6,})$", slug)
    return number.group(1) if number else slug


class HelloJobScraper(BaseScraper):
    source = "hellojob.az"
    start_urls = (f"{BASE_URL}/vakansiyalar",)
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

        for card in soup.select("a.vacancies__body[href]"):
            title = select_text(card, ".vacancies__title")
            if not title:
                continue

            salary_text = select_text(card, ".vacancies__price")
            salary_min, salary_max = parse_salary(salary_text)
            info = card.select(".vacancies__info__item")
            posted = info[-1].get_text(" ", strip=True) if info else None
            vacancies.append(
                Vacancy(
                    source=self.source,
                    external_id=vacancy_id(card["href"]),
                    title=title,
                    company=select_text(card, ".vacancies__company") or "",
                    url=urljoin(BASE_URL, card["href"]),
                    published_on=parse_listing_date(posted, today),
                    salary_min=salary_min,
                    salary_max=salary_max,
                    currency=parse_currency(salary_text),
                )
            )

        return vacancies

    def next_page_url(self, text: str, current_url: str) -> str | None:
        link = BeautifulSoup(text, "html.parser").select_one(".pagination a.next[href]")
        return urljoin(current_url, link["href"]) if link else None

    def detail_url(self, vacancy: Vacancy) -> str | None:
        return vacancy.url

    def parse_detail(self, text: str, vacancy: Vacancy) -> Vacancy:
        return fill_from_posting(text, vacancy)
