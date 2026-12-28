import json
from datetime import date
from decimal import Decimal

import pytest

from az_job_radar.models import Vacancy
from az_job_radar.scrapers.posting import fill_from_posting, parse_iso_day, salary_range

LISTED = Vacancy(source="busy.az", external_id="1", title="Tester", company="", url="u")


def page(**fields) -> str:
    posting = {"@type": "JobPosting", **fields}
    return f'<script type="application/ld+json">{json.dumps(posting)}</script>'


def test_fills_what_the_listing_does_not_have():
    filled = fill_from_posting(
        page(
            description="<p>Test yaz</p>",
            datePosted="2026-12-25T06:07:00.000Z",
            hiringOrganization={"name": "Acme"},
            jobLocation=[{"address": {"addressLocality": "Bakı"}}],
            baseSalary={"currency": "USD", "value": {"minValue": 500, "maxValue": 700}},
        ),
        LISTED,
    )
    assert (filled.description, filled.company, filled.location) == ("Test yaz", "Acme", "Bakı")
    assert filled.published_on == date(2026, 12, 25)
    assert (filled.salary_min, filled.salary_max) == (Decimal("500"), Decimal("700"))
    assert filled.currency == "USD"


def test_page_without_a_posting_changes_nothing():
    assert fill_from_posting("<p>x</p>", LISTED) is LISTED


@pytest.mark.parametrize(
    ("salary", "expected"),
    [
        (None, (None, None)),
        ({"value": 900}, (900, 900)),
        ({"value": {"value": 1000}}, (1000, 1000)),
        ({"value": {"minValue": 800}}, (800, None)),
        ({"value": {"minValue": 900, "maxValue": 700}}, (700, 900)),
        ({"value": {"value": 0}}, (None, None)),
        ({"value": {"value": "razılaşma"}}, (None, None)),
    ],
)
def test_salary_range(salary, expected):
    assert salary_range({"baseSalary": salary}) == expected


def test_bad_day_is_ignored():
    assert parse_iso_day("tomorrow") is None


def test_raw_line_breaks_in_the_json_are_accepted():
    text = (
        '<script type="application/ld+json">{"@type": "JobPosting", "description": "a\nb"}</script>'
    )
    assert fill_from_posting(text, LISTED).description == "a\nb"
