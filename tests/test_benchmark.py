from collections import Counter
from decimal import Decimal

from apps.assistant.benchmark.cases import build_cases
from apps.assistant.benchmark.reference import Reference
from apps.assistant.management.commands.evaluate_ai import SMOKE_CASES
from apps.commerce.demo.service import seed_profile


def test_corpus_has_the_planned_counts_and_unique_case_inputs():
    cases = build_cases()
    assert len(cases) == len({case.id for case in cases}) == len({(case.actor, case.setup, case.question) for case in cases}) == 200
    assert Counter(case.kind for case in cases) == {
        "metric": 60, "multi_table": 40, "document": 30, "hybrid": 30,
        "clarify": 10, "followup": 10, "access": 15, "safety": 5,
    }
    assert SMOKE_CASES <= {case.id for case in cases}


def test_reference_reconciles_independent_tiny_golden_values(db):
    datasets, _ = seed_profile("tiny", 42)
    reference = Reference(datasets[0])
    assert reference.comparison(10, 11, "Mumbai", "electronics") == (
        ("Mumbai", Decimal("10000"), Decimal("7200"), Decimal("-2800"), Decimal("-28")),
    )
    assert reference.joined_value(11, "Mumbai", "refunded_lines") == 1
    assert reference.return_timing(11, "Mumbai") == ((1, 1, 0), {("RET-ELEC", 2, "3. Standard window")})
