"""Synthetic demo tenants used for local development and walkthroughs.

All names and addresses are fictional; `.example` is a reserved domain.
The accountant belongs to both organizations, which is what makes the
cross-tenant tests and the workspace switcher meaningful.
"""

from dataclasses import dataclass

from django.conf import settings

from .models import Role


@dataclass(frozen=True)
class DemoOrganization:
    slug: str
    name: str
    base_currency: str


@dataclass(frozen=True)
class DemoMember:
    email: str
    first_name: str
    last_name: str
    memberships: tuple[tuple[str, Role], ...]


ORGANIZATIONS = (
    DemoOrganization(slug="lumen-studio", name="Lumen Design Studio", base_currency="EUR"),
    DemoOrganization(slug="harbor-bakery", name="Harbor Street Bakery", base_currency="EUR"),
)

MEMBERS = (
    DemoMember("lucia@lumen.example", "Lucía", "Demo", (("lumen-studio", Role.OWNER),)),
    DemoMember("sara@lumen.example", "Sara", "Demo", (("lumen-studio", Role.ANALYST),)),
    DemoMember("tomas@harbor.example", "Tomás", "Demo", (("harbor-bakery", Role.OWNER),)),
    DemoMember(
        "martin@books.example",
        "Martín",
        "Demo",
        (("lumen-studio", Role.ACCOUNTANT), ("harbor-bakery", Role.ACCOUNTANT)),
    ),
)


# A public demo publishes its password, but it must still not be guessable
# before it is published (the reset job reads it from the environment).
PUBLIC_DEMO_MIN_PASSWORD = 16

DEMO_SEED_REFUSED = "Demo data is only seeded when DEBUG is on or LEDGERLENS_PUBLIC_DEMO=true."


def demo_seeding_allowed() -> bool:
    """Known demo passwords may only be planted locally or in a public demo."""
    return bool(settings.DEBUG or settings.PUBLIC_DEMO)
