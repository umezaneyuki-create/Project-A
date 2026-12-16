"""Offline acceptance only. Mount DEC-235 run.json read-only at /reference.json."""
import json
from pathlib import Path, PureWindowsPath
from contextlib import closing
from hashlib import sha256

import django
django.setup()
from django.conf import settings
from django.apps import apps
from django.db import connection, DatabaseError, transaction
from django.test import Client
from core.public_demo.cloud_gate import guard
from core.public_demo.plan import digest, require
from core.public_demo.validate import fingerprint
from core import models as m


def compare(report):
    counts = {t.__name__:t.objects.count() for t in apps.get_app_config("core").get_models()}
    require(counts == report["counts"], "counts")
    db, _ = fingerprint()
    root = settings.PROJECT_A_PRIVATE_PHOTO_ROOT
    media = {str(PureWindowsPath(f.relative_to(root))):sha256(f.read_bytes()).hexdigest()
             for f in root.rglob("*") if f.is_file()}
    require([db,digest(media)] == report["fingerprint"], "all fields/media")
    days = report["days"]
    visits = {(row["day"],uid+1) for row in days for uid in row["visits"]}
    notes = {(str(day),uid) for day,uid in m.Notebook.objects.filter(
        notebook_status="公開済み").values_list("target_date","facility_user_id")}
    require(len(days)==90 and sum(not row["closed"] for row in days)==70
            and len(notes)==396 and visits==notes, "visits")
    require(m.SystemUser.objects.filter(account_type="職員").count()==6 and
            m.NotebookPhotoRelation.objects.filter(publish_status="公開").count()==27,"accounts/links")
    print("matched",len(counts),db,len(media),digest(media))


def check():
    guard()
    require(settings.LOCAL and not settings.DEBUG and not settings.OPENAI_API_KEY
            and settings.EMAIL_BACKEND.endswith("dummy.EmailBackend"),"offline")
    report=json.loads(Path("/reference.json").read_text())
    compare(report)
    with connection.cursor() as cur:
        cur.execute("SELECT version(),pg_database_size(current_database()),version,cipher FROM pg_stat_ssl WHERE pid=pg_backend_pid()")
        print(cur.fetchone())
    for sql in ("UPDATE core_notebook SET body=body WHERE false",
                "CREATE TABLE public.hd_probe(id integer)", "SET ROLE hd_restore"):
        try:
            with transaction.atomic(),connection.cursor() as cur:
                cur.execute(sql)
                raise RuntimeError("unexpected privilege")
        except DatabaseError as e:
            require(e.__cause__.sqlstate in ("25006","42501"),"unexpected database error")
            print(sql.split()[0],e.__cause__.sqlstate)
    def client():
        return Client(HTTP_HOST=settings.HOST)
    def get(c,path):
        return c.get(path,secure=True)
    def login(role):
        c=client()
        require(c.post("/",{"role":role},secure=True).status_code==302,role)
        return c
    anon=client()
    for path in ("/admin/","/staff/login/","/family/login/","/staff/today/","/media/photos/"):
        require(get(anon,path).status_code in (302,403,404),path)
    require(anon.post("/",{"role":"invalid"},secure=True).status_code==403,"role")
    csrf=Client(HTTP_HOST=settings.HOST,enforce_csrf_checks=True)
    require(csrf.post("/",{"role":"record"},secure=True).status_code==403,"csrf")
    require(get(Client(HTTP_HOST="invalid.example"),"/").status_code==400,"host")
    c=login("record")
    users={1:login("family"),4:login("self")}
    for row in report["days"]:
        require(get(c,"/staff/today/?demo_day="+row["day"]).status_code==302 and
                c.session["day"]==row["day"],"day")
    require(users[1].session["day"]=="2026-12-25" and users[4].session["day"]=="2027-01-07","isolation")
    require(c.post("/staff/photos/",{},secure=True).status_code==403,"update")
    allowed=denied=0
    for row in report["photos"]:
        url=f"/staff/photos/{row['photo']}/image/"
        with closing(get(c,url)) as r:
            require(r.status_code==200,"staff")
        for other in [anon,*users.values()]:
            require(get(other,url).status_code in (302,403,404),"staff only")
        for uid,(note,rid,status) in row["relations"].items():
            url=f"/family/notebook-photos/{rid}/image/?notebook_id={note}"
            require(get(anon,url).status_code==302,"anon")
            for user,reader in users.items():
                with closing(get(reader,url)) as r:
                    if int(uid)==user and status=="公開":
                        require(r.status_code==200,"published")
                        allowed+=1
                    else:
                        require(r.status_code in (403,404),"private")
                        denied+=1
    print("image access",allowed,denied)
    from core.photo_storage import private_photo_storage
    for method,args in [(private_photo_storage.delete,("probe",)),(private_photo_storage.save,("probe",None))]:
        try:
            method(*args)
        except PermissionError:
            continue
        raise RuntimeError("photo write allowed")
    compare(report)
    print("PASS")


if __name__=="__main__":
    check()
