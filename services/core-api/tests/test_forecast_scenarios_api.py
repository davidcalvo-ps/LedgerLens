"""Scenario endpoints: preview, versioned saves, conflicts, roles and immutability."""

import threading
from datetime import timedelta

import pytest
from django.db import IntegrityError, connection, connections, transaction

import tests.test_forecast_api as forecast_api
from modules.forecast.models import AppendOnlyError, Scenario, ScenarioVersion
from tests.test_forecast_api import TODAY, base, bill, forecast, invoice

# Shared fixtures of the snapshot tests (an owner client and booked balances).
owner = forecast_api.owner
books = forecast_api.books

DELAY_RECEIVABLES = {"type": "delay", "target": "receivables", "days": 10}


@pytest.fixture
def snapshot(owner, org_a, books):
    # 5,000.00 opening; +1,000.00 invoice in 5 days; −2,500.00 bill in 3 days
    # and −3,200.00 bill in 6 days.
    invoice(owner, org_a, books["customer"], total="1000.00", due_in=5)
    bill(owner, org_a, books["vendor"], total="2500.00", due_in=3, reference="RENT")
    bill(owner, org_a, books["vendor"], total="3200.00", due_in=6, reference="PAYROLL")
    response = forecast(owner, org_a, horizon_days=14)
    assert response.status_code == 201
    return response.json()


def scenarios_url(org, snapshot) -> str:
    return f"{base(org)}/forecasts/{snapshot['id']}/scenarios"


def create(client, org, snapshot, name="Late customers", changes=None):
    return client.post(
        scenarios_url(org, snapshot),
        {"name": name, "changes": [DELAY_RECEIVABLES] if changes is None else changes},
        format="json",
    )


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def test_preview_compares_base_and_scenario_without_storing(owner, org_a, snapshot) -> None:
    response = owner.post(
        f"{base(org_a)}/forecasts/{snapshot['id']}/scenario-preview",
        {"changes": [DELAY_RECEIVABLES]},
        format="json",
    )
    assert response.status_code == 200, response.json()
    body = response.json()
    comparison = body["comparison"]
    # Base: 5,000 → 2,500 (day 3) → 3,500 (day 5) → 300 (day 6); never below 0.
    assert comparison["base"]["low_cash_date"] is None
    assert comparison["base"]["lowest_balance_minor"] == 30_000
    # Scenario: the invoice moves to day 15, past the 14-day horizon.
    assert comparison["scenario"]["low_cash_date"] == day(6)
    assert comparison["scenario"]["lowest_balance_minor"] == -70_000
    assert comparison["scenario"]["beyond_horizon"]["inflows_minor"] == 100_000
    assert comparison["lowest_difference"] == {"minor": -100_000, "amount": "-1000.00"}
    assert len(comparison["days"]) == 14
    assert comparison["largest_shortfall"]["date"] == day(5)
    assert not Scenario.objects.exists()


def test_one_off_amounts_are_decimal_strings_in_the_snapshot_currency(
    owner, org_a, snapshot
) -> None:
    url = f"{base(org_a)}/forecasts/{snapshot['id']}/scenario-preview"
    one_off = {"type": "one_off", "id": "tax", "kind": "payable", "date": day(2), "label": "VAT"}
    ok = owner.post(url, {"changes": [{**one_off, "amount": "5000.01"}]}, format="json")
    assert ok.status_code == 200, ok.json()
    assert ok.json()["changes"] == [{**one_off, "amount_minor": 500_001, "amount": "5000.01"}]
    assert ok.json()["comparison"]["scenario"]["low_cash_date"] == day(2)
    for bad in ({**one_off, "amount": 10}, {**one_off, "amount": "1.001"}, one_off):
        refused = owner.post(url, {"changes": [bad]}, format="json")
        assert refused.status_code == 422
        assert refused.json()["details"]["changes"][0]["code"] == "invalid_amount"
    smuggled = owner.post(
        url, {"changes": [{**one_off, "amount_minor": 1, "amount": "1.00"}]}, format="json"
    )
    assert smuggled.json()["details"]["changes"][0]["code"] == "unknown_field"


def test_invalid_changes_are_422_with_the_index(owner, org_a, snapshot) -> None:
    response = create(
        owner,
        org_a,
        snapshot,
        changes=[DELAY_RECEIVABLES, {"type": "delay_item", "ref": "invoice:nope", "days": 2}],
    )
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_changes"
    assert response.json()["details"]["changes"] == [
        {
            "index": 1,
            "code": "unknown_ref",
            "message": "ref must be an open item of the base forecast in its currency.",
        }
    ]
    assert not Scenario.objects.exists()


def test_create_then_version_then_unchanged(owner, org_a, snapshot) -> None:
    created = create(owner, org_a, snapshot)
    assert created.status_code == 201, created.json()
    scenario = created.json()
    assert scenario["current_version"] == 1
    assert scenario["version"]["changes"] == [DELAY_RECEIVABLES]
    assert scenario["snapshot"]["id"] == snapshot["id"]
    url = f"{base(org_a)}/scenarios/{scenario['id']}/versions"

    edit = {"type": "delay", "target": "receivables", "days": 1}
    second = owner.post(url, {"base_version": 1, "changes": [edit]}, format="json")
    assert second.status_code == 201, second.json()
    assert second.json()["current_version"] == 2
    assert second.json()["unchanged"] is False
    assert second.json()["comparison"]["scenario"]["low_cash_date"] is None

    same = owner.post(url, {"base_version": 2, "changes": [edit]}, format="json")
    assert same.status_code == 200
    assert same.json()["unchanged"] is True
    assert same.json()["current_version"] == 2

    listing = owner.get(url).json()
    assert [v["version"] for v in listing["results"]] == [2, 1]
    first = owner.get(f"{url}/1").json()
    assert first["version"]["changes"] == [DELAY_RECEIVABLES]
    assert first["comparison"]["scenario"]["low_cash_date"] == day(6)
    detail = owner.get(f"{base(org_a)}/scenarios/{scenario['id']}").json()
    assert detail["version"]["version"] == 2
    assert owner.get(f"{url}/3").status_code == 404


def test_stale_version_is_refused_and_nothing_is_stored(owner, org_a, snapshot) -> None:
    scenario = create(owner, org_a, snapshot).json()
    url = f"{base(org_a)}/scenarios/{scenario['id']}/versions"
    first = {"type": "delay", "target": "payables", "days": 1}
    assert (
        owner.post(url, {"base_version": 1, "changes": [first]}, format="json").status_code == 201
    )
    stale = owner.post(
        url,
        {"base_version": 1, "changes": [{"type": "delay", "target": "payables", "days": 9}]},
        format="json",
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"
    assert stale.json()["details"] == {"current_version": 2}
    assert ScenarioVersion.objects.filter(scenario_id=scenario["id"]).count() == 2


def test_names_are_unique_per_snapshot_ignoring_case(owner, org_a, snapshot) -> None:
    assert create(owner, org_a, snapshot).status_code == 201
    taken = create(owner, org_a, snapshot, name="  LATE customers ")
    assert taken.status_code == 409
    assert taken.json()["code"] == "scenario_name_taken"
    assert create(owner, org_a, snapshot, name="").status_code == 400


def test_roles_and_tenancy(as_user, people, org_a, org_b, snapshot) -> None:
    analyst = as_user(people["analyst"])
    outsider = as_user(people["outsider"])
    # Scenarios never touch the books, so every member may try and save them.
    created = create(analyst, org_a, snapshot)
    assert created.status_code == 201
    scenario_id = created.json()["id"]
    assert analyst.get(scenarios_url(org_a, snapshot)).json()["count"] == 1
    for client, org in ((outsider, org_a), (outsider, org_b)):
        assert client.get(f"{base(org)}/scenarios/{scenario_id}").status_code == 404
        assert create(client, org, snapshot).status_code == 404
        assert (
            client.post(
                f"{base(org)}/scenarios/{scenario_id}/versions",
                {"base_version": 1, "changes": []},
                format="json",
            ).status_code
            == 404
        )
    for method in ("patch", "put", "delete"):
        response = getattr(analyst, method)(f"{base(org_a)}/scenarios/{scenario_id}")
        assert response.status_code in (403, 405)


def test_the_base_snapshot_is_never_changed(owner, org_a, snapshot) -> None:
    before = owner.get(f"{base(org_a)}/forecasts/{snapshot['id']}").json()
    create(owner, org_a, snapshot)
    after = owner.get(f"{base(org_a)}/forecasts/{snapshot['id']}").json()
    assert after == before


def test_versions_are_immutable(owner, org_a, snapshot) -> None:
    version = ScenarioVersion.objects.get(scenario_id=create(owner, org_a, snapshot).json()["id"])
    version.closing_minor = 1
    with pytest.raises(AppendOnlyError):
        version.save()
    with pytest.raises(AppendOnlyError):
        version.delete()
    if connection.vendor == "postgresql":
        for statement in (
            "UPDATE forecast_scenario_versions SET closing_minor = 1",
            "DELETE FROM forecast_scenario_versions",
        ):
            with pytest.raises(Exception, match="append-only"), transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(statement)
    fields = {
        f.name: getattr(version, f.name)
        for f in ScenarioVersion._meta.concrete_fields
        if f.name not in {"id", "created_at"}
    }
    with pytest.raises(IntegrityError), transaction.atomic():
        ScenarioVersion.objects.create(**{**fields, "closing_minor": 0})


@pytest.mark.django_db(transaction=True)
def test_concurrent_saves_from_one_base_version_keep_exactly_one(
    as_user,
    people,
    org_a,
    books,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("row locks need PostgreSQL")
    client = as_user(people["owner"])
    invoice(client, org_a, books["customer"], total="1000.00", due_in=5)
    snap = forecast(client, org_a, horizon_days=14).json()
    scenario = create(client, org_a, snap).json()
    url = f"{base(org_a)}/scenarios/{scenario['id']}/versions"
    barrier = threading.Barrier(8)
    statuses: list[int] = []

    def save(days: int) -> None:
        try:
            worker = as_user(people["owner"])
            barrier.wait()
            body = {
                "base_version": 1,
                "changes": [{"type": "delay", "target": "receivables", "days": days}],
            }
            statuses.append(worker.post(url, body, format="json").status_code)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=save, args=(days,)) for days in range(1, 9)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(statuses) == [201] + [409] * 7
    assert list(
        ScenarioVersion.objects.filter(scenario_id=scenario["id"])
        .order_by("version")
        .values_list("version", flat=True)
    ) == [1, 2]
    assert Scenario.objects.get(pk=scenario["id"]).current_version == 2
