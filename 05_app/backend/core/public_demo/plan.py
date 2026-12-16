"""Scenario keys are calendar day and zero-based resident index."""
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import random

from django.conf import settings
from django.core.management.base import CommandError
from django.db import connection

START = date(2026, 12, 1)
END = date(2027, 2, 28)
INITIAL = date(2027, 2, 26)
DATA = json.loads(Path(__file__).with_name("scenario.json").read_text(encoding="utf8"))
WEEK = "月火水木金土日"
SEED = 20261201


def require(ok, reason):
    if not ok:
        raise CommandError(str(reason))


def guard(write=False):
    require(settings.SETTINGS_MODULE == "core.public_demo.settings", "Dedicated settings required")
    probe = settings.MODE == "probe"
    db = "project_a_demo_probe_r1" if probe else "project_a_public_demo_20261201_r1"
    role = "demo_view" if settings.MODE == "review" else "demo_build"
    require(not write or role == "demo_build", "Read only")
    s = connection.settings_dict
    require((s["HOST"], s["PORT"], s["NAME"], s["USER"]) ==
            ("127.0.0.1", "16432", db, role), "Unexpected connection")
    media = settings.ROOT / ("probe-media" if probe else "media")
    require(settings.PROJECT_A_PRIVATE_PHOTO_ROOT.resolve() == media, "Unsafe media path")
    with connection.cursor() as cur:
        cur.execute("SELECT current_database(), current_user, inet_server_port(), current_setting('transaction_read_only')")
        require(cur.fetchone() == (db, role, 5432, "on" if role == "demo_view" else "off"), "Unexpected server")


def defaults():
    return json.loads((settings.ROOT / "defaults.json").read_text(encoding="utf8"))


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def schedule():
    holidays = dict(defaults()["holidays"])
    rng = random.Random(SEED)
    events = dict(DATA["events"])
    ordinary = ["折り紙・手工芸", "将棋", "音楽レク", "読書", "おやつ・談笑"]
    days = []
    for offset in range(90):
        day = START + timedelta(days=offset)
        key = str(day)
        weekday = WEEK[day.weekday()]
        closed = weekday == "日" or key in holidays or "2026-12-30" <= key <= "2027-01-03"
        base = [i for i, row in enumerate(DATA["users"]) if weekday in row[3] and not closed]
        absent = [i for i in base if key not in events and rng.random() < .065]
        extra = [3] if key == "2027-01-07" else []
        if not closed and not extra and rng.random() < .11:
            extra = [rng.choice(sorted(set(range(12))-set(base)))]
        visits = sorted(set(base+extra)-set(absent))
        topic = events.get(key, ordinary[offset % 5])
        if key not in events and {1,3} <= set(visits):
            topic = "将棋"
        days.append(dict(day=key, closed=closed, absent=absent, extra=extra, visits=visits,
                         topic=None if closed else topic))
    return days


def manifest():
    days = schedule()
    sources = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
               for p in Path(__file__).parent.glob("*.py") if p.stem in {"plan","generate","validate"}}
    return dict(seed=SEED, days=days, visits=sum(len(d["visits"]) for d in days),
                input_hash=digest([DATA, defaults(), days, sources]))
