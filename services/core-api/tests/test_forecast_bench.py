"""The forecast benchmark command and the grouped balance query it led to."""

from datetime import date, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from modules.forecast import bench, services
from modules.forecast.models import ForecastSnapshot
from modules.ledger.models import BankAccount, Transaction
from modules.ledger.services import bank_account_balance, check_ledger_invariants

AS_OF = date(2026, 12, 7)


@pytest.fixture
def debug(settings):
    settings.DEBUG = True


def test_seed_is_deterministic_balanced_and_reused(db):
    first = bench.seed(transactions=600, documents=40, as_of=AS_OF)
    assert first.created
    org = first.organization
    assert Transaction.objects.filter(organization=org).count() == 600
    # One row in a hundred is left unposted on purpose.
    assert Transaction.objects.filter(organization=org, journal_entry__isnull=True).count() == 6
    assert check_ledger_invariants(org) == []
    balances = {
        a.display_name: bank_account_balance(a).amount_minor for a in org.bank_accounts.all()
    }

    again = bench.seed(transactions=600, documents=40, as_of=AS_OF)
    assert not again.created
    assert again.organization == org
    assert (again.transactions, again.invoices, again.bills) == (600, 20, 20)
    assert balances == {
        a.display_name: bank_account_balance(a).amount_minor for a in org.bank_accounts.all()
    }


def test_posted_balances_match_the_ledger_helper(db):
    org = bench.seed(transactions=800, documents=0, as_of=AS_OF).organization
    for as_of in (AS_OF, AS_OF - timedelta(days=200), AS_OF - timedelta(days=5000)):
        grouped = services.posted_balances(org, as_of)
        for account in BankAccount.objects.filter(organization=org):
            expected = bank_account_balance(account, as_of=as_of).amount_minor
            assert grouped.get(account.id, 0) == expected


def test_posted_balances_ignore_other_organizations(db, org_a):
    bench.seed(transactions=300, documents=0, as_of=AS_OF)
    assert services.posted_balances(org_a, AS_OF) == {}


def test_measure_reports_runs_and_queries(db):
    org = bench.seed(transactions=300, documents=30, as_of=AS_OF).organization
    result = bench.measure(org, as_of=AS_OF, horizon_days=30, runs=2)
    assert len(result.runs_ms) == 2
    assert result.days == 30
    assert result.items > 0
    # Accounts, grouped balances, invoices, bills, unposted rows.
    assert result.query_count == 5


def test_command_prints_timings_and_stores_no_snapshot(db, debug):
    out = StringIO()
    call_command(
        "bench_forecast",
        "--transactions=300",
        "--documents=20",
        "--runs=2",
        "--horizon=14",
        "--as-of=2026-12-07",
        "--check",
        stdout=out,
    )
    text = out.getvalue()
    assert "seeded forecast-bench" in text
    assert "ledger invariants: ok" in text
    assert "median" in text
    assert ForecastSnapshot.objects.count() == 0


def test_command_refuses_without_debug(db, settings):
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG"):
        call_command("bench_forecast", "--transactions=10")


@pytest.mark.parametrize("args", [["--horizon=93"], ["--transactions=0"], ["--runs=0"]])
def test_command_refuses_bad_sizes(db, debug, args):
    with pytest.raises(CommandError):
        call_command("bench_forecast", *args)
