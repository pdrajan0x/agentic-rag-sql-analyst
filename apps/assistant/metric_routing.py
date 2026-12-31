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
_EXPLAIN = re.compile(r"\b(?:why|what drove|what caused|explain|break down)\b")
_FILTER_FOLLOWUP = re.compile(r"^(?:and\b|what about\b|how about\b|(?:now\s+)?(?:filter|restrict|limit|apply|use|show)\b)|\bonly\b")
_ALL_CATEGORIES = re.compile(r"\b(?:all categories|(?:remove|clear) (?:the )?category(?: filter)?)\b")
_ALL_CITIES = re.compile(r"\b(?:all cities|(?:remove|clear) (?:the )?city(?: filter)?)\b")
_FOLLOWUP_WORDS = frozenset((
    "a all and apply about by categories category cities city clear compare comparison current filter for from how in it just "
    "keep last limit month months now only periods please preserve preserving ranking recompute remove restrict results "
    "same show the these this to use versus vs what with"
).split())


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


def _name_pattern(name):
    terms = re.findall(r"\w+", name.casefold())
    return r"(?<!\w)" + r"[\s-]+".join(map(re.escape, terms)) + r"(?!\w)" if terms else r"(?!)"


def _match_name(question, name):
    return bool(re.search(_name_pattern(name), question))


def month_mentions(question):
    return sorted([
        (match.start(), int(match[1]), int(match[2])) for match in _ISO_MONTH.finditer(question)
    ] + [
        (match.start(), int(match[2]) if match[2] else None, _MONTHS[match[1]])
        for match in _MONTH_PATTERN.finditer(question)
        if match[1] != "may" or match[2] or not re.match(r"\s+i\b", question[match.end():])
    ])


def city_list_months(period, snapshot):
    """Accept only complete month filters so other city qualifiers are never dropped."""
    if not period:
        return ()
    parts = re.split(r"\s+and\s+|\s*,\s*(?=[a-z])", period.casefold())
    mentions = []
    for part in parts:
        # Normalize year-first names separately from ISO dates and month-first names.
        part = re.sub(r"^((?:19|20)\d{2})\s+([a-z]+)$", r"\2 \1", part.strip())
        if not (_MONTH_PATTERN.fullmatch(part) or _ISO_MONTH.fullmatch(part)):
            return None
        _, year, month = month_mentions(part)[0]
        mentions.append((year, month))
    if len(mentions) > 2:
        raise ClarificationNeeded("Choose one or two calendar months for the city list.")
    latest = snapshot.astimezone(REPORT_TIME_ZONE).date().replace(day=1)
    shared_year = next((year for year, _ in mentions if year), None)
    periods = {
        date(year or shared_year or latest.year - (month > latest.month), month, 1)
        for year, month in mentions
    }
    if max(periods) > latest:
        raise ClarificationNeeded("Choose months through the dataset snapshot.")
    return tuple(sorted(periods))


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


def _matching_filters(question, dataset):
    scoped_orders = Order.objects.filter(workspace_id=dataset.workspace_id, placed_at__lte=dataset.snapshot)
    cities = {
        city for city in scoped_orders.order_by().values_list("shipping_city", flat=True).distinct() if _match_name(question, city)
    }
    category_rows = (
        OrderItem.objects.filter(workspace_id=dataset.workspace_id, order__in=scoped_orders)
        .order_by().values_list("category_slug", "category_name").distinct()
    )
    categories, aliases = set(), set(cities)
    for slug, name in category_rows:
        if _match_name(question, slug) or _match_name(question, name):
            categories.add(slug)
            aliases.update((slug, name))
    return categories, cities, aliases


def _filters(question, dataset, *, filter_only=False):
    categories, cities, aliases = _matching_filters(question, dataset)
    if filter_only:
        remaining = _MONTH_PATTERN.sub(" ", _ISO_MONTH.sub(" ", question))
        for alias in sorted(aliases, key=len, reverse=True):
            remaining = re.sub(_name_pattern(alias), " ", remaining)
        if set(re.findall(r"\w+", remaining)) - _FOLLOWUP_WORDS:
            return None
    if len(cities) > 1 or len(categories) > 1:
        raise ClarificationNeeded("Choose one city and one category, or leave either filter open.")
    if not cities and re.search(r"\b(?:city of|city (?:named|called)|for (?:the )?city)\b", question):
        raise ClarificationNeeded("Which city in this workspace should I use?")
    if not categories and re.search(r"\bcategory (?:named|called|is)\b|\b(?:for|only) the .+ category\b", question):
        raise ClarificationNeeded("Which checkout category in this workspace should I use?")
    return next(iter(categories), None), next(iter(cities), None)


def wants_sales_explanation(question, previous):
    text = question.casefold()
    return bool(_EXPLAIN.search(text) and not _DIFFERENT_METRIC.search(text) and (_SALES.search(text) or (previous and _DROP.search(text))))


def resolve_sales_followup(question, dataset, previous, *, explain=False):
    text = question.casefold()
    reset_category = bool(_ALL_CATEGORIES.search(text))
    reset_city = bool(_ALL_CITIES.search(text))
    has_dates = bool(month_mentions(text) or _PARTIAL_PERIOD.search(text) or re.search(r"\b(?:last|this|current) month\b", text))
    is_filter = bool((_FILTER_FOLLOWUP.search(text) or (previous and len(text.split()) <= 4)) and not _DIFFERENT_METRIC.search(text))
    if not (explain or is_filter or reset_category or reset_city):
        return None
    scope = _filters(text, dataset, filter_only=not explain)
    if scope is None:
        return None
    category, city = scope
    if not (explain or category or city or reset_category or reset_city):
        return None
    if not previous and not explain:
        raise ClarificationNeeded("Start with a city net-sales comparison before applying follow-up filters.")
    prior, current = _months(text, dataset) if has_dates or not previous else (previous.prior_month, previous.current_month)
    if not reset_category and not category and previous:
        category = previous.category
    if not reset_city and not city and previous:
        city = previous.city
    return MetricRequest(prior, current, previous.rank if previous else "comparison", category, city)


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
