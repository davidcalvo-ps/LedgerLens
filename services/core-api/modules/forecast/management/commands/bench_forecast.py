"""Time the cash forecast over a large synthetic ledger.

    python manage.py bench_forecast --transactions 100000 --documents 2000

Creates the `forecast-bench` organization the first time (fictitious data, a
fixed seed) and reuses it afterwards, then runs `collect_inputs` + `project`
several times. On PostgreSQL `--explain N` prints `EXPLAIN (ANALYZE, BUFFERS)`
for the N slowest statements of the last run. Nothing is stored apart from the
seed data — no snapshot is written. Refuses to run unless DEBUG is on.
"""

from datetime import date

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from modules.forecast import bench
from modules.ledger.services import check_ledger_invariants


class Command(BaseCommand):
    help = "Seed a synthetic ledger and time the cash forecast on it."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--transactions", type=int, default=100_000)
        parser.add_argument("--documents", type=int, default=2_000)
        parser.add_argument("--horizon", type=int, default=92)
        parser.add_argument("--runs", type=int, default=7)
        parser.add_argument("--explain", type=int, default=3, metavar="N")
        parser.add_argument("--as-of", type=date.fromisoformat, default=None)
        parser.add_argument(
            "--check", action="store_true", help="run check_ledger_invariants on the seeded data"
        )

    def handle(self, *args, **options) -> None:
        if not settings.DEBUG:
            raise CommandError("The benchmark seeds synthetic data; it only runs with DEBUG on.")
        if options["transactions"] < 1 or options["documents"] < 0 or options["runs"] < 1:
            raise CommandError("--transactions and --runs must be positive, --documents ≥ 0.")
        if not 1 <= options["horizon"] <= 92:
            raise CommandError("--horizon must be between 1 and 92 days.")
        as_of = options["as_of"] or timezone.localdate()

        summary = bench.seed(
            transactions=options["transactions"], documents=options["documents"], as_of=as_of
        )
        state = "seeded" if summary.created else "reused"
        self.stdout.write(
            f"{state} {bench.BENCH_SLUG} on {connection.vendor}: {summary.transactions} "
            f"transactions, {summary.invoices} invoices, {summary.bills} bills"
        )
        if not summary.created and summary.transactions != options["transactions"]:
            self.stdout.write(
                self.style.WARNING(
                    "The existing bench organization has a different size; use a fresh database "
                    "to benchmark another size."
                )
            )
        if options["check"]:
            problems = check_ledger_invariants(summary.organization)
            if problems:
                raise CommandError(f"ledger invariants violated: {problems[0].code}")
            self.stdout.write("ledger invariants: ok")

        result = bench.measure(
            summary.organization, as_of=as_of, horizon_days=options["horizon"], runs=options["runs"]
        )
        runs = ", ".join(f"{ms:.1f}" for ms in result.runs_ms)
        self.stdout.write(
            f"forecast as of {as_of}, {options['horizon']} days: {result.items} open items, "
            f"{result.days} days, {result.query_count} SQL statements"
        )
        self.stdout.write(f"runs (ms): {runs}")
        self.stdout.write(
            f"median {result.median_ms:.1f} ms, max {result.max_ms:.1f} ms, "
            f"engine only median {bench.statistics.median(result.project_ms):.2f} ms"
        )

        slowest = sorted(result.queries, key=lambda q: q["ms"], reverse=True)[: options["explain"]]
        for query in slowest:
            self.stdout.write(f"\n-- {query['ms']:.1f} ms\n{query['sql']}")
            for line in bench.explain(query["sql"]):
                self.stdout.write(f"   {line}")
