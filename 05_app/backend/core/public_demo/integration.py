"""Offline photo edition, fixed scenario and audited system publication."""
from collections import Counter
from datetime import datetime, time
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import uuid

from PIL import Image, ImageCms
from django.apps import apps
from django.core.files.base import ContentFile
from django.db import connection, transaction
from django.utils import timezone

from core import models as m
from core.services.photos import _validate_image
from core.services.notebooks import family_published_notebook_detail
from .generate import generate, JST
from .plan import manifest, digest, require, settings
from .photo_target import photo_guard, ROOT
from .validate import fingerprint

# Left to right in the foreground. Staff and background figures excluded.
PEOPLE = [[],[1,3],[2,4],[1,3],[3,2],[1,3],[2,4],[]]


def read(name):
    return json.loads((ROOT/name).read_text(encoding="utf8"))


def assignments():
    images = read("incoming/image-manifest.json")
    counts = Counter()
    for row in read("candidates.json"):
        key = row["image"]
        i = int(key[-1])
        if i == 8 or (i==1 and row["day"]>"2026-12-25"):
            continue
        ids = PEOPLE[i-1]
        require(not ids or set(ids)==set(row["people"]),key)
        n = counts[key]
        counts[key]+=1
        tags = ids[:1] if n%4==1 else ids
        public = [] if n%4==2 else tags
        yield dict(**row, positions=ids, tags=tags, public=public, hashes=images[i-1])


def jpeg(info):
    path = ROOT/"incoming"/info["output"]
    require(path.resolve()==path and path.parent==ROOT/"incoming","input")
    data=path.read_bytes()
    require(sha256(data).hexdigest()==info["output_sha256"],"JPEG changed")
    # Assign sRGB to unprofiled samples without recompression.
    icc=ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    segment=b"ICC_PROFILE\0\x01\x01"+icc
    raw=data[:2]+b"\xff\xe2"+(len(segment)+2).to_bytes(2,"big")+segment+data[2:]
    require(_validate_image(ContentFile(raw))==".jpg","JPEG required")
    with Image.open(BytesIO(raw)) as img:
        require(img.info["icc_profile"]==icc and not img.getexif(),"profile")
    return raw


def hook(rows):
    for row in rows:
        row["relations"]={}
    def attach(note, actor):
        for row in rows:
            uid=note.facility_user_id
            if str(note.target_date)!=row["day"] or uid not in row["people"]:
                continue
            if "photo" not in row:
                ap=m.ActivityPlan.objects.get(pk=row["plan"],target_date=note.target_date)
                stamp=datetime.combine(note.target_date,ap.start_time,JST)
                data=jpeg(row["hashes"])
                name=f"photos/{stamp:%Y/%m}/{uuid.uuid4().hex}.jpg"
                path=settings.PROJECT_A_PRIVATE_PHOTO_ROOT/name
                require(path.resolve()==path,"unsafe storage")
                path.parent.mkdir(parents=True,exist_ok=True)
                with path.open("xb") as f:
                    f.write(data)
                photo=m.Photo.objects.create(recorder=actor,photo_category="一般写真",file_reference=name,
                                             captured_at=stamp,comment=ap.activity_master.activity_name)
                row.update(photo=photo.pk,path=name,sha256=sha256(data).hexdigest())
                for person in row["tags"]:
                    m.PhotoFacilityUserRelation.objects.create(photo=photo,facility_user_id=person)
            if uid in row["tags"]:
                rel=m.NotebookPhotoRelation.objects.create(notebook=note,photo_id=row["photo"],
                    publish_status="公開" if uid in row["public"] else "非公開")
                row["relations"][str(uid)]=[note.pk,rel.pk,rel.publish_status]
    return attach


def verify(rows):
    files=set()
    for row in rows:
        photo=m.Photo.objects.get(pk=row["photo"])
        path=Path(photo.file_reference.path)
        require(path==settings.PROJECT_A_PRIVATE_PHOTO_ROOT/row["path"]==path.resolve()
                and sha256(path.read_bytes()).hexdigest()==row["sha256"],"file")
        files.add(path)
        day=timezone.localdate(photo.captured_at)
        require(str(day)==row["day"] and set(row["people"])<=set(m.ActivityRecord.objects.filter(
            activity_plan_id=row["plan"],activity_plan__target_date=day,attendance="参加"
        ).values_list("facility_user_id",flat=True)), "participation")
        require(set(row["tags"])==set(m.PhotoFacilityUserRelation.objects.filter(photo=photo)
                .values_list("facility_user_id",flat=True)), "tags")
        for uid in row["tags"]:
            pk,rid,status=row["relations"][str(uid)]
            require(m.NotebookPhotoRelation.objects.filter(pk=rid,photo=photo,notebook_id=pk,
                    notebook__facility_user_id=uid,notebook__target_date=day,publish_status=status).exists(),"relation")
    require(files=={p for p in settings.PROJECT_A_PRIVATE_PHOTO_ROOT.rglob("*") if p.is_file()},"orphan")
    links=m.NotebookPhotoRelation.objects
    require(len(files)==len(rows)==m.Photo.objects.count() and links.count()==sum(len(r["tags"]) for r in rows)
        ==m.PhotoFacilityUserRelation.objects.count(),"counts")
    for note in m.Notebook.objects.all():
        payload=family_published_notebook_detail(note,facility_user_id=note.facility_user_id)["payload"]
        require({p["relation_id"] for p in payload["photos"]}==set(links.filter(
            notebook=note,publish_status="公開").values_list("pk",flat=True)),"snapshot")


def execute_photos(action):
    photo_guard(action!="validate")
    if action=="validate":
        report=read("run.json")
        verify(report["photos"])
        require(list(fingerprint())==report["fingerprint"],"hash")
        return "Photos and public payloads verified"
    dry=action=="plan"
    require(settings.MODE==("probe" if dry else "build"),"mode")
    rows=list(assignments())
    plan=manifest()
    key=digest([plan,rows,sha256(Path(__file__).read_bytes()).hexdigest()])
    if not dry:
        require(read("dry.json")["key"]==key,"dry run")
    out=ROOT/("dry.json" if dry else "run.json")
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_xact_lock(20261201)")
            require(cur.fetchone()[0],"busy")
        require(not out.exists() and not any(t.objects.exists() for t in apps.get_app_config("core").get_models()),"not empty")
        require(not any(settings.PROJECT_A_PRIVATE_PHOTO_ROOT.iterdir()),"media not empty")
        generate(plan,hook(rows))
        verify(rows)
        counts={t.__name__:t.objects.count() for t in apps.get_app_config("core").get_models()}
        base=read("../run.json")
        require(plan["days"]==base["days"] and all(counts[k]==v for k,v in base["counts"].items()
            if k not in ("Photo","PhotoFacilityUserRelation","NotebookPhotoRelation")),"baseline")
        report=dict(**plan,photos=rows,key=key,counts=counts,checked=str(timezone.now()),fingerprint=fingerprint())
        if dry:
            transaction.set_rollback(True)
    with out.open("x",encoding="utf8") as f:
        json.dump(report,f,ensure_ascii=False,indent=2)
    return str(counts)
