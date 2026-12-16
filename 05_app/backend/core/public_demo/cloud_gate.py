"""Cloud-only read guards. No build targets or keys."""
from pathlib import Path
import os

from django.conf import settings
from django.db import connection
from django.http import HttpResponse
from .plan import require


def guard(write=False):
    from core.photo_storage import private_photo_storage
    require(not write and settings.SETTINGS_MODULE == "core.public_demo.cloud"
            and settings.MODE == "review" and settings.PUBLIC_TOUR, "Read only")
    media = Path(private_photo_storage.location)
    require(media.resolve(strict=True) == media == Path("/var/data/hidayori/media")
            and not os.access(media, os.W_OK), "Unsafe storage")
    with connection.cursor() as cur:
        info = connection.connection.info
        require((info.host,str(info.port),connection.connection.pgconn.ssl_in_use) == (settings.PGHOST,settings.PORT,True), "TLS required")
        cur.execute("""SELECT current_database(),current_user,session_user,
            current_setting('transaction_read_only'),rolsuper OR rolcreaterole OR rolcreatedb
            OR rolreplication OR rolbypassrls OR has_database_privilege(current_database(),'CREATE,TEMP')
            OR has_schema_privilege('public','CREATE')
            OR EXISTS(SELECT FROM pg_auth_members WHERE member=r.oid)
            OR EXISTS(SELECT FROM pg_class WHERE relnamespace='public'::regnamespace
            AND relkind IN ('r','p') AND has_table_privilege(oid,'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES'))
            FROM pg_roles r WHERE rolname=current_user""")
        require(cur.fetchone()==("hidayori_r1","hd_reader","hd_reader","on",False),"Unsafe reader")


class HostCheck:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.get_host()
        if request.path == "/healthz" and request.method == "GET":
            guard()
            return HttpResponse("ok",content_type="text/plain")
        return self.get_response(request)
