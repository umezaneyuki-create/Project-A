"""Run with the review role against the integration or restore DB."""
import json
import psycopg
import django
django.setup()
from django.test import Client
from django.apps import apps
from django.db import connection
from .photo_target import ROOT, photo_guard, require, settings
from .integration import read, verify
from .validate import fingerprint
from .plan import digest
from core import models as m


def login(role):
    client=Client(HTTP_HOST="127.0.0.1")
    require(client.post("/",dict(role=role,key=(ROOT.parent/"review.key").read_text())).status_code==302,role)
    return client


def compare():
    results={}
    with psycopg.connect(host="127.0.0.1",port=16432,user="demo_view",
            password=(ROOT.parent/"demo_view.key").read_text(),dbname="project_a_public_demo_20261201_r1",
            options="-c default_transaction_read_only=on") as old:
        old.execute("SET TIME ZONE 'UTC'")
        for t in apps.get_app_config("core").get_models():
            if t in (m.Photo,m.PhotoFacilityUserRelation,m.NotebookPhotoRelation,m.OperationHistory):
                continue
            cols=[f.column for f in t._meta.fields if f.name not in ("updated_at","created_at")
                  or t in (m.OtherRecord,m.WaterRecord,m.ActivityObservationRecord,m.ActivityRecord)]
            sql="SELECT "+",".join(cols)+" FROM "+t._meta.db_table+" ORDER BY id"
            with connection.cursor() as cur:
                cur.execute(sql)
                rows=cur.fetchall()
            before=old.execute(sql).fetchall()
            require(rows==before, t.__name__)
            results[t.__name__]=[len(rows),digest(rows)]
    return results


def main():
    photo_guard()
    report=read("run.json")
    before=fingerprint()
    require(list(before)==report["fingerprint"],"fingerprint")
    results=compare()
    verify(report["photos"])
    staff=login("record")
    require(login("check").get("/staff/photos/?date=all").status_code==200,"staff")
    clients={1:login("family"),4:login("self")}
    anon=Client(HTTP_HOST="127.0.0.1")
    stats={"allowed":0,"denied":0}
    for row in report["photos"]:
        url=f"/staff/photos/{row['photo']}/image/"
        require(staff.get(url).status_code==200,"staff image")
        require(anon.get(url).status_code in (302,403,404),"anonymous")
        for c in clients.values():
            require(c.get(url).status_code==403,"staff only")
        for user,(note,rid,status) in row["relations"].items():
            url=f"/family/notebook-photos/{rid}/image/?notebook_id={note}"
            require(anon.get(url).status_code in (302,403,404),"anon")
            for uid,c in clients.items():
                allowed=int(user)==uid and status=="公開"
                code=c.get(url).status_code
                require(code==200 if allowed else code in (403,404),(uid,url,code))
                stats["allowed" if allowed else "denied"]+=1
    for action in ("create","delete","remove_tag","update"):
        require(staff.post("/staff/photos/",{"action":action}).status_code==403,action)
    with connection.cursor() as cur:
        cur.execute("""select count(*) from pg_tables where schemaname='public' and
                has_table_privilege(current_user,quote_ident(schemaname)||'.'||quote_ident(tablename),
                                    'INSERT,UPDATE,DELETE,TRUNCATE')""")
        require(cur.fetchone()==(0,),"role")
    require(before==fingerprint(),"mutation")
    result=dict(db=settings.DB,matching=results,hashes=before,access=stats)
    (ROOT/"evidence"/(settings.DB+".json")).write_text(json.dumps(result,indent=2))
    print(settings.DB,len(results),stats,before)


if __name__=="__main__":
    main()
