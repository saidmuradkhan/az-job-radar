from datetime import date
from decimal import Decimal

from az_job_radar.scrapers.busy import LISTING_URL, BusyScraper

TODAY = date(2026, 12, 28)


def parse(read_fixture):
    return BusyScraper(today=TODAY).parse_listing(read_fixture("busy_listing.html"))


def test_maps_card_fields(read_fixture):
    vacancies = parse(read_fixture)
    assert len(vacancies) == 6

    first = vacancies[0]
    assert first.uid == "busy.az:215806"
    assert first.title == "Kredit mütəxəssisi təcrübə proqramı"
    assert (first.company, first.location) == ("GL ASC", "Bakı")
    assert first.url == "https://busy.az/vacancy/215806/kredit-mutexessisi-tecrube-proqrami"
    assert first.published_on == date(2026, 12, 26)


def test_skips_cards_without_a_vacancy_link():
    page = '<div class="job-card-title"><h3><a href="/company/x">X</a></h3></div>'
    assert BusyScraper().parse_listing(page) == []


def test_next_page_url(read_fixture):
    text = read_fixture("busy_listing.html")
    assert BusyScraper().next_page_url(text, LISTING_URL) == f"{LISTING_URL}?page=2"
    assert BusyScraper().next_page_url(text, f"{LISTING_URL}?page=2") is None


def test_detail_adds_text_and_salary(read_fixture):
    scraper = BusyScraper(today=TODAY)
    vacancy = parse(read_fixture)[0]
    assert scraper.detail_url(vacancy) == vacancy.url

    detailed = scraper.parse_detail(read_fixture("busy_detail.html"), vacancy)
    assert "görmə qabiliyyətinin" in detailed.description
    assert detailed.salary_min == detailed.salary_max == Decimal("1000")
