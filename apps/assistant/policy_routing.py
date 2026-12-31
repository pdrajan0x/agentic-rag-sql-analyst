import re
from dataclasses import dataclass
from datetime import date

from apps.analytics.metrics import REPORT_TIME_ZONE
from apps.commerce.models import Category, Order, OrderItem

from .metric_routing import ClarificationNeeded, _match_name, month_mentions

_DOCUMENT = re.compile(r"\b(?:[a-z]+-\d{2}-\d{2}|ret-[a-z]+)\b", re.IGNORECASE)
_POLICY = re.compile(r"\b(?:polic(?:y|ies)|procedures?|guidelines?|return (?:period|window|rules?))\b")
_RETURN = re.compile(r"\b(?:returns?|returnable)\b")
_RETURN_DURATION = re.compile(r"\b(?:how long|how many (?:calendar )?days|deadline|time limit|returnable)\b")
_LATE = re.compile(r"\b(?:late|lateness|overdue|outside|past (?:the|their) (?:deadline|window))\b")
_COUNT = re.compile(r"\b(?:how many|count|number of|which (?:approved )?return requests)\b")
_COUNT_RETURNS = re.compile(r"\b(?:how many|count|number of) (?:approved )?returns?\b|\breturn requests?\b")
_PRIOR_CITIES = re.compile(r"\b(?:these|those|same|selected|previous) (?:cities|city)\b")
_PRIOR_CATEGORY = re.compile(r"\b(?:this|that|same|selected|previous) category\b")
_ISO_DATE = re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b")
_DAY_BEFORE_MONTH = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+$")
_DAY_AFTER_MONTH = re.compile(r"[a-z]+\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+((?:19|20)\d{2})\b)?")


@dataclass(frozen=True)
class PolicyQuestion:
    event_on: date
    document_id: str | None


@dataclass(frozen=True)
class ReturnQuestion:
    order_month: date
    cities: tuple[str, ...]
    category_slug: str | None


def _policy_date(question, default_date):
    message = "Which date should I use to look up the policy?"
    full_dates = _ISO_DATE.findall(question)
    months = month_mentions(question)
    if len(full_dates) + len(months) > 1:
        raise ClarificationNeeded(message)
    if full_dates:
        try:
            return date.fromisoformat(full_dates[0])
        except ValueError:
            raise ClarificationNeeded(message) from None
    if months:
        start, year, month = months[0]
        before = _DAY_BEFORE_MONTH.search(question[:start])
        after = _DAY_AFTER_MONTH.match(question, start) if not year and not before else None
        if after and after[2]:
            year = int(after[2])
        day = before or after
        try:
            return date(year or default_date.year, month, int(day[1]) if day else 1)
        except ValueError:
            raise ClarificationNeeded(message) from None
    if re.search(r"\b(?:19|20)\d{2}\b", question):
        raise ClarificationNeeded(message)
    return default_date


def _return_question(question, dataset, previous):
    months = month_mentions(question)
    if dataset is None:
        raise ClarificationNeeded("This workspace needs a data snapshot to compare approved returns.")
    inherit_cities = bool(_PRIOR_CITIES.search(question))
    inherit_category = bool(_PRIOR_CATEGORY.search(question))
    inherit = inherit_cities or inherit_category
    if inherit and not previous:
        raise ClarificationNeeded("Name the cities and category to use for this return comparison.")
    if len(months) > 1 or (not months and not inherit) or _ISO_DATE.search(question):
        raise ClarificationNeeded("Which order month should I use for the return comparison? Include the month and year.")
    snapshot = dataset.snapshot.astimezone(REPORT_TIME_ZONE).date()
    if months:
        start, year, month = months[0]
        if _DAY_BEFORE_MONTH.search(question[:start]) or _DAY_AFTER_MONTH.match(question, start):
            raise ClarificationNeeded("Use a calendar month for the order filter, such as November 2025.")
        year = year or snapshot.year - (month > snapshot.month)
        order_month = date(year, month, 1)
    else:
        order_month = previous.request.current_month
    if order_month > snapshot:
        raise ClarificationNeeded("Choose an order month through the dataset snapshot.")

    workspace_id = dataset.workspace_id
    orders = Order.objects.filter(workspace_id=workspace_id, placed_at__lte=dataset.snapshot)
    cities = tuple(sorted(
        city for city in orders.order_by().values_list("shipping_city", flat=True).distinct()
        if _match_name(question, city)
    ))
    current = Category.objects.filter(workspace_id=workspace_id).values_list("slug", "name")
    historical = OrderItem.objects.filter(workspace_id=workspace_id, order__in=orders).order_by().values_list(
        "category_slug", "category_name",
    ).distinct()
    categories = {slug for slug, name in current.union(historical) if _match_name(question, slug) or _match_name(question, name)}
    if len(categories) > 1 or (not categories and re.search(r"\bcategory (?:named|called|is)\b", question)):
        raise ClarificationNeeded("Choose one checkout category, or leave the category filter open.")
    if not cities and re.search(r"\b(?:city of|city (?:named|called)|for the city)\b", question):
        raise ClarificationNeeded("Which workspace cities should I use?")
    if inherit_cities and not cities and not re.search(r"\ball cities\b", question):
        cities = previous.cities
        if not cities:
            raise ClarificationNeeded("The previous comparison selected no cities. Name the cities or choose all cities.")
    category = next(iter(categories), None)
    if inherit and not category and not re.search(r"\ball categories\b", question):
        category = previous.request.category
    return ReturnQuestion(order_month, cities, category)


def resolve_policy(question, dataset, default_date, previous=None):
    text = question.casefold()
    returns = bool(_RETURN.search(text))
    duration = bool(_RETURN_DURATION.search(text))
    if returns and (
        (not duration and _COUNT.search(text) and (_COUNT_RETURNS.search(text) or _LATE.search(text)))
        or (_LATE.search(text) and re.search(r"\bapproved\b", text))
    ):
        return _return_question(text, dataset, previous)
    document_ids = {match[0].upper() for match in _DOCUMENT.finditer(question)}
    if len(document_ids) > 1:
        raise ClarificationNeeded("Which policy document should I look up?")
    if document_ids or _POLICY.search(text) or (returns and duration):
        return PolicyQuestion(_policy_date(text, default_date), next(iter(document_ids), None))
    return None
