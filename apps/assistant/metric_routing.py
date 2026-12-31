import re
from calendar import month_abbr, month_name
from dataclasses import dataclass
from datetime import date

from apps.analytics.metrics import REPORT_TIME_ZONE, preceding_month
from apps.commerce.models import Dataset, Order, OrderItem

RANKING_CHOICES = (
    ("highest_net_sales", "Highest net sales"),
    ("largest_growth", "Largest increase in net sales"),
    ("largest_decline", "Largest decline in net sales"),
)
_RANKS = dict(RANKING_CHOICES)
_MONTHS = {name.lower(): i for names in (month_name, month_abbr) for i, name in enumerate(names) if i}
_MONTHS["sept"] = 9
_MONTH_PATTERN = re.compile(r"\b(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\b(?:\s*,?\s*(20[0-9]{2}|19[0-9]{2}))?")
_ISO_MONTH = re.compile(r"\b(19[0-9]{2}|20[0-9]{2})-(0[1-9]|1[0-2])(?![-0-9])\b")
_PARTIAL_PERIOD = re.compile(r"\b(?:quarter|weekly|daily|week|year.to.date|ytd)\b|\b[0-9]{4}-[0-9]{2}-[0-9]{2}\b")
_CITY = re.compile(r"\b(?:city|cities)\b")
_SALES = re.compile(r"\b(?:sales|revenue)\b")
_DROP = re.compile(r"\b(?:declin\w*|drop\w*|decreas\w*|fall\w*|fell|negative|lost|loss\w*|down|shrank|shrink\w*)\b")
_GROWTH = re.compile(r"\b(?:increas\w*|grew|growth|rose|improv\w*|gain\w*)\b")
_BEST = re.compile(r"\b(?:best|worst|perform\w*)\b")
_DIFFERENT_METRIC = re.compile(r"\b(?:gross|profit\w*|margin\w*|units?|quantit\w*|count|average|volume)\b|how many")


class ClarificationNeeded(ValueError):
    def __init__(self, message, choices=()):
        super().__init__(message)
        self.choices = choices


@dataclass(frozen=True)
class MetricRequest:
    prior_month: date
    current_month: date
    rank: str
    category: str | None
    city: str | None


def _match_name(question, name):
    terms = re.findall(r"\w+", name.casefold())
    return bool(terms and re.search(r"(?<!\w)" + r"[\s-]+".join(map(re.escape, terms)) + r"(?!\w)", question))


def month_mentions(question):
    return sorted([
        (match.start(), int(match[1]), int(match[2])) for match in _ISO_MONTH.finditer(question)
    ] + [
        (match.start(), int(match[2]) if match[2] else None, _MONTHS[match[1]])
        for match in _MONTH_PATTERN.finditer(question)
        if match[1] != "may" or match[2] or not re.match(r"\s+i\b", question[match.end():])
    ])


def _months(question, dataset):
    snapshot_month = dataset.snapshot.astimezone(REPORT_TIME_ZONE).date().replace(day=1)
    if _PARTIAL_PERIOD.search(question):
        raise ClarificationNeeded("Which two calendar months should I compare?")
    mentions = month_mentions(question)
    if len(mentions) > 2:
        raise ClarificationNeeded("Which two calendar months should I compare?")
    if not mentions:
        if re.search(r"\b(?:19|20)[0-9]{2}\b", question):
            raise ClarificationNeeded("Which two calendar months should I compare?")
        current = snapshot_month if re.search(r"\b(?:this|current) month\b", question) else preceding_month(snapshot_month)
        return preceding_month(current), current

    anchor = next((date(year, month, 1) for _, year, month in mentions if year), None)
    periods = []
    for _, year, month in mentions:
        if year is None and anchor:
            year = min(range(anchor.year - 1, anchor.year + 2), key=lambda y: abs((y - anchor.year) * 12 + month - anchor.month))
        if year is None:
            year = snapshot_month.year - (month > snapshot_month.month)
        periods.append(date(year, month, 1))
    if len(periods) == 2 and periods[0] > periods[1] and re.search(r"\bfrom\b.+\bto\b", question):
        raise ClarificationNeeded("Which month should be the earlier comparison period?")
    current = max(periods)
    prior = min(periods) if len(periods) == 2 else preceding_month(current)
    if not prior < current <= snapshot_month:
        raise ClarificationNeeded("Choose two different calendar months through the dataset snapshot.")
    return prior, current


def _filters(question, dataset):
    scoped_orders = Order.objects.filter(workspace_id=dataset.workspace_id, placed_at__lte=dataset.snapshot)
    cities = {
        city for city in scoped_orders.order_by().values_list("shipping_city", flat=True).distinct() if _match_name(question, city)
    }
    categories = {
        slug for slug, name in OrderItem.objects.filter(workspace_id=dataset.workspace_id, order__in=scoped_orders)
        .order_by().values_list("category_slug", "category_name").distinct()
        if _match_name(question, slug) or _match_name(question, name)
    }
    if len(cities) > 1 or len(categories) > 1:
        raise ClarificationNeeded("Choose one city and one category, or leave either filter open.")
    if not cities and re.search(r"\b(?:city of|city (?:named|called)|for (?:the )?city)\b", question):
        raise ClarificationNeeded("Which city in this workspace should I use?")
    if not categories and re.search(r"\bcategory (?:named|called|is)\b|\b(?:for|only) the .+ category\b", question):
        raise ClarificationNeeded("Which checkout category in this workspace should I use?")
    return next(iter(categories), None), next(iter(cities), None)


def resolve_metric(question: str, ranking: str, dataset: Dataset) -> MetricRequest | None:
    question = question.casefold()
    city_question = bool(_CITY.search(question) or (re.search(r"\bwhere\b", question) and _DROP.search(question)))
    different_metric = bool(_DIFFERENT_METRIC.search(question))
    rank = "comparison"
    if ranking:
        if ranking not in _RANKS or not city_question or different_metric:
            raise ClarificationNeeded("Choose a net-sales ranking for a city question.", RANKING_CHOICES)
        rank = ranking
    elif _DROP.search(question):
        rank = "largest_decline"
    elif _GROWTH.search(question):
        rank = "largest_growth"
    elif re.search(r"\b(?:highest|most|top)\b", question) and not _BEST.search(question):
        rank = "highest_net_sales"
    elif city_question and _BEST.search(question) and not different_metric:
        raise ClarificationNeeded("How should I rank the cities?", RANKING_CHOICES)

    if not ranking and (different_metric or not _SALES.search(question) or not city_question):
        if different_metric and city_question and _BEST.search(question):
            raise ClarificationNeeded("Which reporting measure and time range should I use?")
        return None
    prior, current = _months(question, dataset)
    category, city = _filters(question, dataset)
    return MetricRequest(prior, current, rank, category, city)
