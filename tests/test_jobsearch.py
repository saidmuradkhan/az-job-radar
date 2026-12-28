from datetime import date

import httpx

from az_job_radar.scrapers.jobsearch import SITEMAP_URL, JobSearchScraper

TODAY = date(2026, 12, 28)


def parse(read_fixture):
    return JobSearchScraper(today=TODAY).parse_listing(read_fixture("jobsearch_home.html"))


def test_reads_the_ads_in_the_page_data(read_fixture):
    vip, paid, yesterday = parse(read_fixture)

    assert vip.uid == "jobsearch.az:2542"
    assert vip.title == "Procurement Engineer"
    assert vip.url == "https://jobsearch.az/vacancies/company-procurement-engineer-2542"
    assert vip.published_on is None  # VIP ads always say "Bu gün"
    assert vip.salary_min is None
    assert paid.salary_min == paid.salary_max == 1000
    assert yesterday.published_on == date(2026, 12, 27)


def test_ignores_pages_without_data():
    assert JobSearchScraper().parse_listing("<html><body>Heç nə</body></html>") == []


def test_hidden_company_and_broken_items():
    page = (
        r'<script>self.__next_f.push([1,"{\"initialResponse\":{\"data\":{\"items\":['
        r"{\"id\":1,\"title\":\"Tester\",\"hide_company\":true,"
        r"\"company\":{\"title\":\"Secret\"}},{\"id\":2,\"title\":\"\"}]}}}"
        r'"])</script>'
    )
    [vacancy] = JobSearchScraper().parse_listing(page)
    assert (vacancy.company, vacancy.url) == ("", "https://jobsearch.az/vacancies/1")


def client_for(pages: dict[str, str], requests: list[str]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requests.append(url)
        return httpx.Response(200, text=pages[url]) if url in pages else httpx.Response(404)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def scrape(pages, requests, **options):
    async with client_for(pages, requests) as client:
        scraper = JobSearchScraper(client, today=TODAY)
        scraper.delay_seconds = 0
        scraper.max_details = options.pop("max_details", 150)
        return await scraper.scrape(**options)


async def test_older_ads_come_from_the_sitemap(read_fixture):
    ad = "https://jobsearch.az/vacancies/ires-engineer-{}"
    sitemap = "".join(f"<loc>{ad.format(n)}</loc>" for n in (7, 9, 8, 6, 5))
    pages = {
        "https://jobsearch.az/": read_fixture("jobsearch_home.html"),
        SITEMAP_URL: sitemap + "<loc>https://jobsearch.az/vacancies/no-number</loc>",
        ad.format(9): read_fixture("jobsearch_detail.html"),
        ad.format(7): "<p>removed</p>",
    }
    requests = []

    # 3 ads on the home page and 3 more: 9 is read, 8 is known, 7 is empty, 6 is missing.
    vacancies = await scrape(pages, requests, details=True, skip={"jobsearch.az:8"}, max_details=6)

    assert [v.external_id for v in vacancies[3:]] == ["9"]
    older = vacancies[3]
    assert older.title == "Vessel Operations Engineer (Senior / Expert Levels)"
    assert older.company == "IRES"
    assert older.published_on == date(2026, 12, 28)
    assert "offshore construction" in older.description
    assert ad.format(6) in requests
    assert ad.format(8) not in requests
    assert ad.format(5) not in requests


async def test_home_page_is_enough_without_details(read_fixture):
    requests = []
    pages = {"https://jobsearch.az/": read_fixture("jobsearch_home.html")}
    assert len(await scrape(pages, requests)) == 3
    assert SITEMAP_URL not in requests


async def test_broken_sitemap_keeps_the_newest_ads(read_fixture):
    pages = {"https://jobsearch.az/": read_fixture("jobsearch_home.html")}
    assert len(await scrape(pages, [], details=True)) == 3
