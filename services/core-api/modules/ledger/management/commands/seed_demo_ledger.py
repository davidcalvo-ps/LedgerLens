"""Load three months of fictitious transactions into the demo organizations.

Run `seed_demo_orgs` first. Safe to run repeatedly: accounts and categories are
matched by name, transactions by their content hash, and only rows that are not
posted yet get a journal entry. Refuses to run unless DEBUG is on or the
deployment is a public demo (`LEDGERLENS_PUBLIC_DEMO=true`).
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from modules.accounts.demo import DEMO_SEED_REFUSED, demo_seeding_allowed
from modules.accounts.models import Organization
from modules.ledger.demo import EXPECTED_BALANCES_MINOR, LEDGERS, DemoLedger
from modules.ledger.models import BankAccount, Category, Transaction
from modules.ledger.money import Money
from modules.ledger.services import bank_account_balance, check_ledger_invariants, post_transaction


class Command(BaseCommand):
    help = "Seed Sep–Nov 2026 demo transactions for the two demo organizations."

    def handle(self, *args, **options) -> None:
        if not demo_seeding_allowed():
            raise CommandError(DEMO_SEED_REFUSED)
        slugs = [ledger.org_slug for ledger in LEDGERS]
        orgs = {org.slug: org for org in Organization.objects.filter(slug__in=slugs)}
        missing = sorted(set(slugs) - set(orgs))
        if missing:
            raise CommandError(
                f"Demo organizations missing ({', '.join(missing)}); run seed_demo_orgs first."
            )

        mismatched = False
        for ledger in LEDGERS:
            org = orgs[ledger.org_slug]
            created, posted, accounts = seed_ledger(org, ledger)
            self.stdout.write(f"{org.name}: {created} new transactions, {posted} newly posted")
            problems = check_ledger_invariants(org)
            if problems:
                for problem in problems:
                    self.stderr.write(f"  {problem.code} {problem.ref}: {problem.message}")
                raise CommandError(f"{org.name}: ledger invariants violated")
            for demo in ledger.accounts:
                balance = bank_account_balance(accounts[demo.key])
                expected = Money(
                    EXPECTED_BALANCES_MINOR[(ledger.org_slug, demo.key)], balance.currency
                )
                note = "" if balance == expected else f" (expected {expected})"
                mismatched |= balance != expected
                self.stdout.write(f"  {demo.display_name}: {balance}{note}")

        if mismatched:
            # Not an error: someone may have added their own rows to a demo account.
            self.stdout.write(
                self.style.WARNING("Balances differ from the documented demo figures.")
            )
        else:
            self.stdout.write(self.style.SUCCESS("Demo ledger matches the documented balances."))


@transaction.atomic
def seed_ledger(org: Organization, ledger: DemoLedger) -> tuple[int, int, dict]:
    """Create the ledger's rows in `org`; returns (created, newly posted, accounts by key)."""
    accounts: dict[str, BankAccount] = {}
    for demo in ledger.accounts:
        account, _ = BankAccount.objects.get_or_create(
            organization=org,
            display_name=demo.display_name,
            defaults={"kind": demo.kind, "currency": ledger.currency, "last4": demo.last4},
        )
        if account.currency != ledger.currency:
            raise CommandError(f"{account} exists with a different currency than {ledger.currency}")
        accounts[demo.key] = account

    categories: dict[str, Category] = {}
    for demo in ledger.categories:
        category, _ = Category.objects.get_or_create(
            organization=org, name=demo.name, defaults={"kind": demo.kind}
        )
        if category.kind != demo.kind:
            raise CommandError(f"category {category.name!r} exists as {category.kind}")
        categories[demo.name] = category

    rows = ledger.hashed_transactions()
    existing = set(
        Transaction.objects.filter(
            organization=org, source_row_hash__in=[row_hash for row_hash, _ in rows]
        ).values_list("source_row_hash", flat=True)
    )
    new = [
        Transaction(
            organization=org,
            bank_account=accounts[row.account],
            posted_on=row.posted_on,
            description=row.description,
            amount_minor=row.amount_minor,
            currency=ledger.currency,
            category=categories[row.category] if row.category else None,
            source_row_hash=row_hash,
        )
        for row_hash, row in rows
        if row_hash not in existing
    ]
    Transaction.objects.bulk_create(new)

    to_post = Transaction.objects.filter(
        organization=org,
        source_row_hash__in=[row_hash for row_hash, _ in rows],
        journal_entry__isnull=True,
        category__isnull=False,
    ).order_by("posted_on", "source_row_hash")
    posted = 0
    for txn in to_post:
        post_transaction(txn)
        posted += 1
    return len(new), posted, accounts
