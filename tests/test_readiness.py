from django.db import DatabaseError
from django.urls import reverse

from config.urls import InvestigationRun


def test_readiness_requires_a_queryable_investigation_table(db, client):
    response = client.get(reverse("ready"))
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}
    assert "no-store" in response["Cache-Control"]


def test_readiness_returns_unavailable_on_database_failure(client, monkeypatch):
    def fail():
        raise DatabaseError("private error detail")

    monkeypatch.setattr(InvestigationRun.objects, "exists", fail)
    response = client.get(reverse("ready"))
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
