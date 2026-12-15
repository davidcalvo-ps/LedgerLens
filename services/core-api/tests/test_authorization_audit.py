"""Authorization audit of every core-api endpoint.

The route inventory comes from Django's URL resolver, so an endpoint added
later is part of every check below without editing this file:

* `docs/security/authorization-matrix.md` lists every route and method with
  who may call it, and must equal the access each view actually declares.
* Policy rules: tenant data only under `/orgs/<org_id>/` through
  `OrganizationScopedView`, only the listed public endpoints open, every
  `org_roles` method has a handler and every handler is reachable by a role.
* Live probes: every route × method as a signed-out caller, a signed-in user
  with no membership, an outsider from another organization, each role, and
  staff; methods a view does not handle are refused for everyone.
* Cross-tenant objects: real objects of organization B, addressed under
  organization A's path by A's owner, are 404 and stay unchanged.
* The internal AI token is not a credential here: it only authenticates
  core-api to the AI API.
"""

import json
import re
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import get_resolver
from django.urls.resolvers import URLPattern, URLResolver
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.test import APIClient

from modules.accounts.models import Role
from modules.accounts.permissions import IsOrganizationMember, OrganizationScopedView
from modules.ai import client as ai_client
from modules.billing.models import Bill, Invoice
from modules.imports.storage import reset_object_store
from modules.ledger.models import BankAccount, Category, Transaction
from modules.observability.views import IsStaff
from tests.conftest import make_user

DOC = Path(__file__).resolve().parents[3] / "docs" / "security" / "authorization-matrix.md"
START, END = "<!-- routes:start -->", "<!-- routes:end -->"

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
ROLES = tuple(Role.values)  # owner, accountant, analyst

# The only endpoints a signed-out caller may use.
PUBLIC = {
    ("api/v1/health/live", "GET"),
    ("api/v1/health/ready", "GET"),
    ("api/v1/auth/csrf", "GET"),
    ("api/v1/auth/login", "POST"),
}

ACCESS = {AllowAny: "public", IsAuthenticated: "signed-in", IsStaff: "staff"}


# --- inventory ---------------------------------------------------------------


def walk(patterns, prefix=""):
    for p in patterns:
        if isinstance(p, URLResolver):
            yield from walk(p.url_patterns, prefix + str(p.pattern))
        elif isinstance(p, URLPattern):
            yield prefix + str(p.pattern), p.callback.view_class


def handled(view) -> list[str]:
    return [m for m in METHODS if hasattr(view, m.lower())]


def access_of(view) -> str:
    classes = view.permission_classes
    assert len(classes) == 1, f"{view.__name__}: one permission class expected, got {classes}"
    if classes[0] is IsOrganizationMember:
        return "member"
    return ACCESS[classes[0]]


def inventory() -> list[dict]:
    """One row per route and handled method, as the code declares it."""
    rows = []
    for route, view in walk(get_resolver().url_patterns):
        access = access_of(view)
        for method in handled(view):
            roles = set()
            if access == "member":
                roles = {str(r) for r in view.org_roles.get(method, ())}
            rows.append(
                {"route": route, "view": view, "method": method, "access": access, "roles": roles}
            )
    return rows


ROWS = inventory()


def doc_route(route: str) -> str:
    return "/" + re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", route)


def render(rows: list[dict]) -> list[str]:
    lines = [
        "| Route | Method | Access | Owner | Accountant | Analyst |",
        "|---|---|---|---|---|---|",
    ]
    for row in rows:
        if row["access"] == "member":
            cells = ["✅" if role in row["roles"] else "—" for role in ROLES]
        else:
            cells = ["·"] * len(ROLES)
        lines.append(
            f"| `{doc_route(row['route'])}` | {row['method']} | {row['access']} | "
            + " | ".join(cells)
            + " |"
        )
    return lines


def documented() -> list[str]:
    text = DOC.read_text(encoding="utf-8")
    body = text.split(START, 1)[1].split(END, 1)[0]
    return [line.strip() for line in body.strip().splitlines()]


# --- document and policy -----------------------------------------------------


def test_the_matrix_document_matches_the_code() -> None:
    assert documented() == render(ROWS)


def test_inventory_found_every_module() -> None:
    prefixes = {row["route"].split("/")[2] for row in ROWS}
    assert {"health", "auth", "orgs", "ops"} <= prefixes
    assert len(ROWS) >= 50


def test_only_the_listed_endpoints_are_public() -> None:
    public = {(row["route"], row["method"]) for row in ROWS if row["access"] == "public"}
    assert public == PUBLIC


def test_tenant_routes_are_organization_scoped() -> None:
    for row in ROWS:
        scoped = row["route"].startswith("api/v1/orgs/<uuid:org_id>")
        assert scoped == issubclass(row["view"], OrganizationScopedView), row["route"]
        assert scoped == (row["access"] == "member"), row["route"]


def test_org_roles_name_only_handled_methods() -> None:
    views = {row["view"] for row in ROWS if row["access"] == "member"}
    for view in views:
        declared = set(view.org_roles)
        allowed = set(handled(view)) | ({"HEAD"} if "GET" in handled(view) else set())
        assert declared <= allowed, f"{view.__name__} grants unhandled methods"
        if "GET" in declared:
            assert set(view.org_roles["GET"]) == set(view.org_roles.get("HEAD", ())), view


def test_every_handler_is_reachable_by_some_role() -> None:
    for row in ROWS:
        if row["access"] == "member":
            assert row["roles"], f"{row['method']} {row['route']} is granted to nobody"


def test_analysts_never_write_books() -> None:
    # Analysts may read everything they see and model scenarios; no other write.
    scenario_writes = ("scenario-preview", "/scenarios", "/versions")
    for row in ROWS:
        if row["method"] != "GET" and Role.ANALYST in row["roles"]:
            assert any(part in row["route"] for part in scenario_writes), row["route"]


# --- live probes ---------------------------------------------------------------


def path_for(route: str, org_id) -> str:
    def fill(match: re.Match) -> str:
        converter, name = match.group(1), match.group(2)
        if name == "org_id":
            return str(org_id)
        return "1" if converter == "int" else str(uuid.uuid4())

    return "/" + re.sub(r"<(\w+):(\w+)>", fill, route)


def call(client: APIClient, method: str, path: str, **extra):
    return client.generic(method, path, data="{}", content_type="application/json", **extra)


def signed_in(user) -> APIClient:
    client = APIClient()
    client.force_login(user)
    return client


PROTECTED = [r for r in ROWS if r["access"] != "public"]
MEMBER = [r for r in ROWS if r["access"] == "member"]


def row_id(row: dict) -> str:
    return f"{row['method']} {doc_route(row['route'])}"


@pytest.mark.django_db
@pytest.mark.parametrize("row", PROTECTED, ids=row_id)
def test_signed_out_callers_get_401(org_a, row) -> None:
    response = call(APIClient(), row["method"], path_for(row["route"], org_a.id))

    assert response.status_code == 401


@pytest.mark.django_db
@pytest.mark.parametrize("row", PROTECTED, ids=row_id)
def test_the_internal_ai_token_is_not_a_credential(settings, org_a, row) -> None:
    settings.AI_API_INTERNAL_TOKEN = "internal-ai-token-" + "x" * 32
    response = call(
        APIClient(),
        row["method"],
        path_for(row["route"], org_a.id),
        HTTP_AUTHORIZATION=f"Bearer {settings.AI_API_INTERNAL_TOKEN}",
        HTTP_X_LEDGERLENS_ORGANIZATION=str(org_a.id),
    )

    assert response.status_code == 401


@pytest.mark.django_db
@pytest.mark.parametrize("row", PROTECTED, ids=row_id)
def test_users_without_a_membership(people, org_a, row) -> None:
    stranger = make_user("stranger@nowhere.example")
    outsider = people["outsider"]  # owner of B

    for user in (stranger, outsider):
        response = call(signed_in(user), row["method"], path_for(row["route"], org_a.id))
        if row["access"] == "member":
            assert response.status_code == 404, user.email
            assert response.json() == {"detail": "Not found."}
        elif row["access"] == "staff":
            assert response.status_code == 403
        else:
            assert response.status_code not in (401, 403, 404)


@pytest.mark.django_db
@pytest.mark.parametrize("row", MEMBER, ids=row_id)
@pytest.mark.parametrize("role", ROLES)
def test_each_role_gets_exactly_its_grant(people, org_a, row, role) -> None:
    reset_object_store()
    response = call(signed_in(people[role]), row["method"], path_for(row["route"], org_a.id))

    if role in row["roles"]:
        assert response.status_code not in (401, 403), response.content
    else:
        assert response.status_code == 403
        assert response.json() == {
            "detail": "Your role in this organization does not allow this action."
        }


@pytest.mark.django_db
def test_staff_routes_need_staff(people) -> None:
    staff = make_user("ops@ledgerlens.example", is_staff=True)
    for row in (r for r in ROWS if r["access"] == "staff"):
        path = path_for(row["route"], uuid.uuid4())
        assert call(signed_in(staff), row["method"], path).status_code == 200
        for role in ROLES:
            assert call(signed_in(people[role]), row["method"], path).status_code == 403


ROUTES = sorted({(r["route"], r["view"]) for r in ROWS if (r["route"], r["method"]) not in PUBLIC})


@pytest.mark.django_db
@pytest.mark.parametrize(("route", "view"), ROUTES, ids=lambda v: str(v))
def test_unhandled_methods_are_refused_for_everyone(people, org_a, route, view) -> None:
    staff = make_user("ops@ledgerlens.example", is_staff=True)
    path = path_for(route, org_a.id)
    for method in sorted(set(METHODS) - set(handled(view))):
        for user in (people["owner"], staff):
            response = call(signed_in(user), method, path)
            assert response.status_code in (403, 404, 405), (method, user.email)


# --- cross-tenant objects ----------------------------------------------------


class _FakeAi:
    def __call__(self, payload: dict, organization_id: str) -> dict:
        return {
            "organization_id": payload["organization_id"],
            "model": "fake",
            "prompt_version": payload["prompt_version"],
            "suggestions": [
                {
                    "transaction_id": t["id"],
                    "category_id": payload["categories"][0]["id"],
                    "confidence": 0.9,
                    "rationale": "fake",
                    "low_confidence": False,
                }
                for t in payload["transactions"]
            ],
        }


@pytest.fixture
def objects_of_b(people, org_b) -> dict:
    """One real object of organization B for every object ID in the routes."""
    b = signed_in(people["outsider"])
    base = f"/api/v1/orgs/{org_b.id}"
    today = date.today()

    def created(response) -> dict:
        assert response.status_code == 201, response.content
        return response.json()

    customer = created(b.post(f"{base}/customers", {"name": "B customer"}, format="json"))
    vendor = created(b.post(f"{base}/vendors", {"name": "B vendor"}, format="json"))
    invoice = created(
        b.post(
            f"{base}/invoices",
            {
                "customer": customer["id"],
                "currency": "EUR",
                "issue_date": today.isoformat(),
                "due_date": (today + timedelta(days=10)).isoformat(),
                "lines": [{"description": "Work", "quantity": 1, "unit_price": "100.00"}],
            },
            format="json",
        )
    )
    bill = created(
        b.post(
            f"{base}/bills",
            {
                "vendor": vendor["id"],
                "reference": "B-1",
                "description": "Rent",
                "currency": "EUR",
                "bill_date": today.isoformat(),
                "due_date": (today + timedelta(days=10)).isoformat(),
                "total": "50.00",
            },
            format="json",
        )
    )
    snapshot = created(b.post(f"{base}/forecasts", {"horizon_days": 14}, format="json"))
    scenario = created(
        b.post(
            f"{base}/forecasts/{snapshot['id']}/scenarios",
            {"name": "B plan", "changes": [{"type": "delay", "target": "receivables", "days": 5}]},
            format="json",
        )
    )

    account = BankAccount.objects.create(organization=org_b, display_name="B", currency="EUR")
    reset_object_store()
    batch = created(
        b.post(
            f"{base}/imports",
            {
                "bank_account": str(account.id),
                "file": SimpleUploadedFile(
                    "b.csv", b"date,description,amount\n2026-11-02,Coffee,-3.50\n", "text/csv"
                ),
            },
            format="multipart",
        )
    )

    Category.objects.create(organization=org_b, name="Office", kind="expense")
    Transaction.objects.create(
        organization=org_b,
        bank_account=account,
        posted_on=date(2026, 11, 2),
        description="Coffee",
        amount_minor=-350,
        currency="EUR",
    )
    ai_client.use_transport(_FakeAi())
    try:
        run = b.post(f"{base}/categorization-runs", {}, format="json")
    finally:
        ai_client.use_transport(None)
    assert run.status_code in (200, 201), run.content
    suggestion_id = run.json()["suggestions"][0]["id"]

    return {
        "invoice_id": invoice["id"],
        "bill_id": bill["id"],
        "snapshot_id": snapshot["id"],
        "scenario_id": scenario["id"],
        "version": "1",
        "batch_id": batch["id"],
        "suggestion_id": suggestion_id,
    }


OBJECT_ROWS = [r for r in MEMBER if re.search(r"<\w+:(?!org_id)\w+>", r["route"])]


def b_state(org_b) -> list:
    return [
        sorted(Invoice.objects.filter(organization=org_b).values_list("status", "version")),
        sorted(Bill.objects.filter(organization=org_b).values_list("status", "version")),
        sorted(
            Transaction.objects.filter(organization=org_b).values_list(
                "category_id", "journal_entry_id"
            )
        ),
    ]


@pytest.mark.django_db
def test_objects_of_another_tenant_are_not_found(people, org_a, org_b, objects_of_b) -> None:
    owner_a = signed_in(people["owner"])
    before = b_state(org_b)
    assert OBJECT_ROWS

    for row in OBJECT_ROWS:
        params = set(re.findall(r"<\w+:(\w+)>", row["route"])) - {"org_id"}
        assert params <= set(objects_of_b), f"no B object for {params} in {row['route']}"
        path = "/" + re.sub(
            r"<\w+:(\w+)>",
            lambda m: str(org_a.id) if m.group(1) == "org_id" else str(objects_of_b[m.group(1)]),
            row["route"],
        )
        body = {"version": 1, "reason": "x", "decision": "approve", "plan_sha256": "0" * 64}
        response = owner_a.generic(
            row["method"],
            path,
            data=json.dumps(body),
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY="audit-key",
        )
        assert response.status_code == 404, (row_id(row), response.content)

    assert b_state(org_b) == before
