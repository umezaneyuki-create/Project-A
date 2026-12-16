from pathlib import Path

from django.conf import settings
from django.db import connection
from .plan import require, guard as original_guard

ROOT = Path(r"C:\Project A Data\public-demo\r1\photos-r1")
DB = "project_a_public_demo_photos_20261215_r1"
BUILD = "demo_photos_build"
VIEW = "demo_photos_view"


def target(flag, mode):
    allowed = {
        ("1","build"): (DB, BUILD, "media"),
        ("1","probe"): ("project_a_demo_photos_probe_20261215_r1", BUILD, "probe-media"),
        ("1","review"): (DB, VIEW, "media"),
        ("restore","review"): ("project_a_demo_photos_restore_20261215_r1", VIEW, "restore-media"),
    }
    require((flag,mode) in allowed, "Unknown photo target")
    db, role, folder = allowed[flag,mode]
    media = ROOT / folder
    require(media.resolve(strict=True)==media and media.is_dir(), "Redirected media")
    return ROOT, db, role, media


def guard(write=False):
    require(settings.SETTINGS_MODULE=="core.public_demo.settings", "Demo settings only")
    if settings.PHOTO_MODE=="":
        return original_guard(write)
    photo_guard(write)


def photo_guard(write=False):
    from core.photo_storage import private_photo_storage
    require(settings.SETTINGS_MODULE=="core.public_demo.settings", "Demo settings only")
    root, db, role, media = target(settings.PHOTO_MODE,settings.MODE)
    require(not write or role==BUILD, "Read only")
    s = connection.settings_dict
    require((settings.ROOT,settings.DB,settings.ROLE)==(root,db,role) and
            (s["HOST"],s["PORT"],s["NAME"],s["USER"])==("127.0.0.1","16432",db,role),
            "Unexpected photo connection")
    require(settings.PROJECT_A_PRIVATE_PHOTO_ROOT==media==Path(private_photo_storage.location),
            "Unexpected photo storage")
    with connection.cursor() as cur:
        info = connection.connection.info
        require((info.host, str(info.port))==("127.0.0.1","16432"),"Unexpected endpoint")
        cur.execute("SELECT current_database(),current_user,session_user,inet_server_port(),current_setting('transaction_read_only')")
        require(cur.fetchone()==(db,role,role,5432,"on" if role==VIEW else "off"),"Unexpected server")
