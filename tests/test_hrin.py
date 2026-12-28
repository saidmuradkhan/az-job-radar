from datetime import date
from decimal import Decimal

from az_job_radar.scrapers.hrin import HrinScraper


def test_maps_card_fields(read_fixture):
    vacancies = HrinScraper().parse_listing(read_fixture("hrin_listing.html"))
    assert len(vacancies) == 5

    first = vacancies[0]
    assert first.uid == "hrin.az:45042"
    assert (first.title, first.company) == ("Baş mühasib", "Emsan")
    assert first.url == "https://hrin.az/vakansiya/bas-muhasib-45042"
    assert first.published_on == date(2026, 12, 28)


def test_skips_links_that_are_not_ads():
    page = '<a href="/vakansiya/x-1"><span>x</span></a><a href="/vakansiya/x"><p>x</p></a>'
    assert HrinScraper().parse_listing(page) == []


def test_detail_adds_text_city_and_salary(read_fixture):
    scraper = HrinScraper()
    vacancy = scraper.parse_listing(read_fixture("hrin_listing.html"))[0]
    assert scraper.detail_url(vacancy) == vacancy.url

    detailed = scraper.parse_detail(read_fixture("hrin_detail.html"), vacancy)
    assert "Nəqliyyat vasitəsini" in detailed.description
    assert detailed.location == "Bakı"
    assert (detailed.salary_min, detailed.salary_max) == (Decimal("500"), Decimal("700"))
