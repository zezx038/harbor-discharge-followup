"""PostgreSQL for synthetic records. Localhost is deliberate."""

import tomllib
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .deadlines import Policy


@dataclass(frozen=True)
class Practice:
    dates: Policy
    show_workday: bool
    mark_late: bool
    unreachable_after: int
    transfer_codes: tuple[str, ...]

    def snapshot(self):
        data = asdict(self.dates)
        data["source_checked"] = self.dates.source_checked.isoformat()
        data["holidays"] = sorted(d.isoformat() for d in self.dates.holidays)
        return dict(
            data,
            show_workday=self.show_workday,
            mark_late=self.mark_late,
            unreachable_after=self.unreachable_after,
            transfer_codes=self.transfer_codes,
        )


def practice(path="practice.toml"):
    settings = tomllib.loads(Path(path).read_text("utf8"))
    calendar = Policy(
        zone=settings["zone"],
        holidays=frozenset(map(date.fromisoformat, settings["holidays"])),
        due_days=settings["due_days"],
        target_days=settings["target_days"],
    )
    limit = settings["unreachable_after"]
    codes = settings["transfer_codes"]
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Invalid attempt limit")
    if not all(isinstance(settings[k], bool) for k in ("show_workday", "mark_late")):
        raise ValueError("Invalid display options")
    if not isinstance(codes, list) or not all(isinstance(c, str) and c for c in codes):
        raise ValueError("Invalid transfer list")
    return Practice(
        calendar, settings["show_workday"], settings["mark_late"], limit, tuple(codes)
    )


def connect():
    env = dict(
        line.split("=", 1)
        for line in Path(".env").read_text().splitlines()
        if line.startswith("APP_PASSWORD=")
    )
    return psycopg.connect(
        host="127.0.0.1",
        port=55432,
        dbname="worklist",
        user="worklist",
        password=env["APP_PASSWORD"],
        connect_timeout=4,
        row_factory=dict_row,
        options="-c timezone=UTC -c statement_timeout=10000 -c lock_timeout=5000",
    )


def install(c):
    c.execute(Path(__file__).with_name("schema.sql").read_text())


def audit(c, actor, event, episode=None, **fields):
    c.execute(
        "INSERT INTO history(actor,event,episode,details) VALUES(%s,%s,%s,%s)",
        (actor, event, episode, Jsonb(fields)),
    )
