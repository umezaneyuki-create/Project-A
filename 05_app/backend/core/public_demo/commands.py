import json
from django.apps import apps
from django.conf import settings
from django.db import transaction, connection
from django.utils import timezone
from .plan import guard, manifest, require
from .generate import generate
from .validate import validate


def execute(action):
    if getattr(settings, "PHOTO_MODE", ""):
        from .integration import execute_photos
        return execute_photos(action)
    guard(action != "validate")
    plan = manifest()
    key = plan["input_hash"]
    root = settings.ROOT
    receipt = root / (key+".dry.json")
    ledger = root / "run.json"
    if action == "validate":
        report = validate(plan)
        saved = json.loads(ledger.read_text(encoding="utf8"))
        if key!=saved["input_hash"]:
            # The original release predates the optional photo hook.
            from hashlib import sha256
            from .plan import digest, DATA, defaults
            frozen=root/"snapshot-no-photos"/"core"/"public_demo"
            sources={name:sha256((frozen/name).read_bytes()).hexdigest()
                     for name in ("plan.py","generate.py","validate.py")}
            key=digest([DATA,defaults(),plan["days"],sources])
        require(key==saved["input_hash"] and list(report["fingerprint"])==saved["fingerprint"],"Snapshot mismatch")
        return str(report["counts"])
    dry = action=="plan"
    require(settings.MODE==("probe" if dry else "build"),"Wrong target")
    if not dry:
        require(json.loads(receipt.read_text(encoding="utf8"))["input_hash"]==key,"Dry run required")
        require(not ledger.exists(),"Already applied")
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_xact_lock(20261201)")
            require(cur.fetchone()[0],"Busy")
        require(not any(t.objects.exists() for t in apps.get_app_config("core").get_models()),"Not empty")
        require(not any(settings.PROJECT_A_PRIVATE_PHOTO_ROOT.glob("*")), "Media not empty")
        started = timezone.now()
        generate(plan)
        report = validate(plan)
        if dry:
            transaction.set_rollback(True)
    output = receipt if dry else ledger
    if not dry or not output.exists():
        with output.open("x",encoding="utf8") as fp:
            json.dump(dict(**plan, **report, started=started.isoformat(), dry=dry),fp,ensure_ascii=False,indent=2)
    return str(report["counts"])
