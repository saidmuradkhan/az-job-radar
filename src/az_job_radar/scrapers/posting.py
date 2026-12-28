"""Fill a vacancy from the schema.org JobPosting embedded in its page."""

from dataclasses import replace
from datetime import date
from decimal import Decimal, InvalidOperation

from bs4 import BeautifulSoup

from az_job_radar.models import Vacancy
from az_job_radar.scrapers.base import find_job_posting, html_to_text


def as_dict(value) -> dict:
    """schema.org allows one object or a list of them."""
    if isinstance(value, list):
        value = value[0] if value else None
    return value if isinstance(value, dict) else {}


def parse_iso_day(value) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def to_amount(value) -> Decimal | None:
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount > 0 else None


def salary_range(posting: dict) -> tuple[Decimal | None, Decimal | None]:
    value = as_dict(posting.get("baseSalary")).get("value")
    if not isinstance(value, dict):
        value = {"value": value}
    exact = to_amount(value.get("value"))
    low = to_amount(value.get("minValue")) or exact
    high = to_amount(value.get("maxValue")) or exact
    if low and high and low > high:
        low, high = high, low
    return low, high


def fill_from_posting(text: str, vacancy: Vacancy) -> Vacancy:
    posting = find_job_posting(BeautifulSoup(text, "html.parser"))
    if not posting:
        return vacancy

    address = as_dict(as_dict(posting.get("jobLocation")).get("address"))
    company = as_dict(posting.get("hiringOrganization")).get("name")
    salary_min, salary_max = vacancy.salary_min, vacancy.salary_max
    currency = vacancy.currency
    if salary_min is None and salary_max is None:
        salary_min, salary_max = salary_range(posting)
        currency = as_dict(posting.get("baseSalary")).get("currency") or currency

    return replace(
        vacancy,
        description=html_to_text(posting.get("description") or ""),
        company=vacancy.company or company or "",
        location=vacancy.location or address.get("addressLocality"),
        published_on=parse_iso_day(posting.get("datePosted")) or vacancy.published_on,
        salary_min=salary_min,
        salary_max=salary_max,
        currency=currency,
    )
