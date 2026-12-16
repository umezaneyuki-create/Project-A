"""Offline intake only. Never create a row until sources and visible faces have been approved."""
from datetime import date
from hashlib import sha256
from pathlib import Path
from django.core.files import File
from PIL import Image
from core import models as m
from core.services.photos import _validate_image
from .plan import DATA, require, guard


def candidates():
    guard()
    users = {u.full_name.split()[0]:u for u in m.FacilityUser.objects.all()}
    for key, theme, names in DATA["images"]:
        ids = [users[n].pk for n in names.split("・")]
        activities = {"IMG03":["将棋"], "IMG04":["おやつ・談笑","おやつ交流会"],
                      "IMG05":["音楽レク","冬の音楽会","昔懐かしい歌の会","音楽レクリエーション"],
                      "IMG08":["節分レクリエーション"]}.get(key,[theme])
        plans = m.ActivityPlan.objects.filter(activity_master__activity_name__in=activities)
        for plan in plans.order_by("target_date"):
            present = set(m.ActivityRecord.objects.filter(activity_plan=plan,
                attendance="参加").values_list("facility_user_id",flat=True))
            if not set(ids)<=present:
                continue
            notes = dict(m.Notebook.objects.filter(target_date=plan.target_date,
                facility_user_id__in=ids).values_list("facility_user_id","pk"))
            if set(notes)==set(ids):
                yield dict(image=key,day=plan.target_date.isoformat(),plan=plan.pk,
                           people=ids,notebooks=notes)


def prepare(source, approved_hashes, assignments):
    """Return proposed No.24/25/27 values for the next offline build, never edit a published snapshot."""
    guard(write=True)
    root = Path(source)
    require(root.resolve()==root and root==Path(r"C:\Project A Data\public-demo\r1\incoming"),"Bad input")
    valid = {(x["image"],x["day"]): x for x in candidates()}
    rows, seen = [], set()
    for item in assignments:
        image, day, serial = item["image"],item["day"],item["serial"]
        match = valid[image,day]
        require(type(serial) is int and 1<=serial<=999,"Serial")
        path = root/(image+".jpg")
        require(path.resolve()==path and path.is_file(),"Missing image")
        with path.open("rb") as raw:
            require(_validate_image(File(raw)) in (".jpg",".jpeg"),"JPEG")
        with Image.open(path) as pic:
            require(pic.mode=="RGB" and not pic.getexif(),"Remove metadata and use RGB")
        checksum = sha256(path.read_bytes()).hexdigest()
        require(approved_hashes.get(image)==checksum and item["verified_people"]==match["people"],"Review faces")
        tags = set(item["tags"])
        public = set(item["publish"])
        require(public<=tags<=set(match["people"]),"Tag mismatch")
        name = f"{image}_{day.replace('-','')}_{serial:03}.jpg"
        require(name not in seen,"Duplicate file key")
        seen.add(name)
        rows.append(dict(input=str(path),name=name,sha256=checksum,activity=match["plan"],
                         date=day,tags=sorted(tags),relations=[
                             (match["notebooks"][person],"公開" if person in public else "非公開")
                             for person in sorted(tags)]))
    return rows
