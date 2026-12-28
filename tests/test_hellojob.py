from datetime import date
from decimal import Decimal

from az_job_radar.scrapers.hellojob import HelloJobScraper

TODAY = date(2026, 12, 28)
LISTING = "https://www.hellojob.az/vakansiyalar"


def parse(read_fixture):
    return HelloJobScraper(today=TODAY).parse_listing(read_fixture("hellojob_listing.html"))


def test_maps_card_fields(read_fixture):
    vacancies = parse(read_fixture)
    assert len(vacancies) == 5

    second = vacancies[1]
    assert second.uid == "hellojob.az:17918753"
    assert (second.title, second.company) == ("Baş mühasib", "Emsan")
    assert second.url == "https://www.hellojob.az/vakansiya/bas-muhasib-17918753"
    assert second.published_on == TODAY
    assert (second.salary_min, second.salary_max) == (Decimal("2500"), Decimal("4000"))


def test_address_without_a_number_is_its_own_id(read_fixture):
    last = parse(read_fixture)[-1]
    assert last.external_id == last.url.rsplit("/", 1)[-1]


def test_skips_cards_without_a_title():
    page = '<a class="vacancies__body" href="/vakansiya/x-1234567"><p>x</p></a>'
    assert HelloJobScraper().parse_listing(page) == []


def test_next_page_url(read_fixture):
    scraper = HelloJobScraper()
    text = read_fixture("hellojob_listing.html")
    assert scraper.next_page_url(text, LISTING) == f"{LISTING}?page=2"
    assert scraper.next_page_url("<p>last</p>", LISTING) is None


def test_detail_adds_text_and_city(read_fixture):
    scraper = HelloJobScraper(today=TODAY)
    vacancy = parse(read_fixture)[0]
    assert scraper.detail_url(vacancy) == vacancy.url

    detailed = scraper.parse_detail(read_fixture("hellojob_detail.html"), vacancy)
    assert "İngilis dili biliyi" in detailed.description
    assert detailed.location == "Bakı"
    assert detailed.published_on == date(2026, 12, 25)
