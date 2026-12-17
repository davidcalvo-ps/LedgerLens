"""Wipe the database and seed the demo organizations and ledger again.

This is the public demo's nightly job (`infra/terraform/staging`,
`public_demo = true`): visitors share the published accounts and may change
anything their role allows, so every night the demo starts again from the
documented synthetic data.

Every check runs before anything is deleted:

- DEBUG must be on or `LEDGERLENS_PUBLIC_DEMO=true`;
- `--yes` must be given;
- the password must be acceptable (outside DEBUG at least 16 characters);
- the database may hold no organization other than the demo ones, so a
  deployment switched to public demo by mistake keeps its real data.

Exit status: 0 reset done, 1 refused or failed (Django's `CommandError`).
"""

import os

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from modules.accounts.demo import (
    DEMO_SEED_REFUSED,
    ORGANIZATIONS,
    PUBLIC_DEMO_MIN_PASSWORD,
    demo_seeding_allowed,
)
from modules.accounts.management.commands.seed_demo_orgs import PASSWORD_ENV
from modules.accounts.models import Organization


class Command(BaseCommand):
    help = "Delete every row and seed the demo organizations and ledger again."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--yes",
            action="store_true",
            help="Confirm that every row in the database may be deleted.",
        )
        parser.add_argument(
            "--password",
            help=f"Password for every demo user (default: ${PASSWORD_ENV}).",
        )

    def handle(self, *args, **options) -> None:
        if not demo_seeding_allowed():
            raise CommandError(DEMO_SEED_REFUSED)
        if not options["yes"]:
            raise CommandError("reset_demo deletes every row; pass --yes to confirm.")

        password = options["password"] or os.environ.get(PASSWORD_ENV, "")
        if not password:
            raise CommandError(f"Pass --password or set {PASSWORD_ENV}.")
        if not settings.DEBUG and len(password) < PUBLIC_DEMO_MIN_PASSWORD:
            raise CommandError(
                f"A public demo password needs at least {PUBLIC_DEMO_MIN_PASSWORD} characters."
            )
        try:
            validate_password(password)
        except ValidationError as error:
            raise CommandError(" ".join(error.messages)) from error

        demo_slugs = {demo.slug for demo in ORGANIZATIONS}
        foreign = Organization.objects.exclude(slug__in=demo_slugs).count()
        if foreign:
            raise CommandError(
                f"{foreign} non-demo organization(s) in this database; nothing was deleted."
            )

        # TRUNCATE on PostgreSQL: the append-only triggers (billing events,
        # forecast snapshots, scenario versions) guard UPDATE and DELETE only.
        # TRUNCATE refuses while deferred foreign-key checks are pending, which
        # happens when the command runs inside a caller's transaction.
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        call_command("flush", interactive=False, verbosity=0)
        self.stdout.write("Database emptied.")
        call_command("seed_demo_orgs", password=password, stdout=self.stdout)
        call_command("seed_demo_ledger", stdout=self.stdout)
        self.stdout.write(self.style.SUCCESS("Demo reset complete."))
