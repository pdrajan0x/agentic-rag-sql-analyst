from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
GENERATOR_VERSION = 1
SNAPSHOT = datetime(2025, 12, 31, 23, 59, 59, tzinfo=IST)
CITIES = ("Mumbai", "Delhi", "Pune", "Bengaluru", "Chennai")
CATEGORIES = (("electronics", "Electronics"), ("home", "Home"), ("apparel", "Apparel"))


@dataclass(frozen=True)
class Profile:
    name: str
    business_row_target: int

    def scale(self, full_count):
        return full_count * self.business_row_target // 120_000

    def workspace_slug(self, seed, suffix):
        return f"seed-{self.name}-{seed}-{suffix}"


PROFILES = {
    "tiny": Profile("tiny", 0),
    "demo": Profile("demo", 25_000),
    "full": Profile("full", 120_000),
}


def local_date(month, day, hour=12):
    return datetime(2025, month, day, hour, tzinfo=IST)
