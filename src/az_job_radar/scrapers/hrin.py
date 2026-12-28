import re
from datetime import datetime
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from az_job_radar.models import Vacancy
from az_job_radar.scrapers.base import BaseScraper, tag_text
from az_job_radar.scrapers.posting import fill_from_posting

BASE_URL = "https://hrin.az"
VACANCY_ID = re.compile(r"-(\d+)$")
DAY = re.compile(r"\d{2}\.\d{2}\.\d{4}")


class HrinScraper(BaseScraper):
    source = "hrin.az"
    # The home page shows the newest 40. The full list loads more through the blocked /api.
    start_urls = (f"{BASE_URL}/",)

    def parse_listing(self, text: str) -> list[Vacancy]:
        soup = BeautifulSoup(text, "html.parser")
        vacancies = []
        for card in soup.select('a[href^="/vakansiya/"]'):
            match = VACANCY_ID.search(card["href"])
            lines = [tag_text(line) for line in card.find_all("p")]
            if not match or not lines or not lines[0]:
                continue

            facts = [tag_text(span) for span in card.find_all("span")]
            day = next((fact for fact in facts if DAY.fullmatch(fact)), None)
            vacancies.append(
                Vacancy(
                    source=self.source,
                    external_id=match.group(1),
                    title=lines[0],
                    company=lines[1] if len(lines) > 1 else "",
                    url=urljoin(BASE_URL, card["href"]),
                    published_on=datetime.strptime(day, "%d.%m.%Y").date() if day else None,
                )
            )
        return vacancies

    def detail_url(self, vacancy: Vacancy) -> str | None:
        return vacancy.url

    def parse_detail(self, text: str, vacancy: Vacancy) -> Vacancy:
        return fill_from_posting(text, vacancy)
