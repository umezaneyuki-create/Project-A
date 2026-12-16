import django
django.setup()
from unittest.mock import patch
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from .photo_target import photo_guard, guard, require


def denied(context):
    with context:
        try:
            photo_guard(True)
        except CommandError:
            return
        raise RuntimeError("Guard accepted wrong target")


if not settings.PHOTO_MODE:
    guard()
    try:
        guard(True)
    except CommandError:
        print("legacy read/write OK")
    else:
        raise RuntimeError("Legacy write")
else:
    photo_guard(True)
    for field, val in [("NAME","project_a_dev"),("NAME","project_a_public_demo_20261201_r1"),
                       ("HOST","localhost"),("PORT","15432"),("USER","demo_view")]:
        denied(patch.dict(connection.settings_dict,{field:val}))
    for field,val in [("PROJECT_A_PRIVATE_PHOTO_ROOT",settings.ROOT.parent/"media"),
                      ("SETTINGS_MODULE","config.settings"),("PHOTO_MODE",""),("MODE","review")]:
        denied(patch.object(settings,field,val))
    photo_guard(True)
    print(settings.DB, "allow + 9 denials OK")
    if not connection.introspection.table_names():
        call_command("migrate",interactive=False,verbosity=0,skip_checks=True)
    with connection.cursor() as cur:
        if settings.MODE=="build":
            cur.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO demo_photos_view")
