"""Private local snapshot only. Do not publish the database or any review keys."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import django

os.environ["DJANGO_SETTINGS_MODULE"] = "core.public_demo.settings"
django.setup()

from django.conf import settings
from core.public_demo.plan import guard, manifest, require
from core.public_demo.validate import fingerprint


def freeze():
    guard()
    root = settings.ROOT
    report = json.loads((root/"run.json").read_text(encoding="utf8"))
    require(settings.MODE=="review" and manifest()["input_hash"]==report["input_hash"],"Not verified")
    require(list(fingerprint())==report["fingerprint"],"Unexpected data")
    target = root/"snapshot-no-photos"
    target.mkdir()
    with (target/"database.dump").open("xb") as fp:
        subprocess.run(["docker","exec","project-a-fixed-r1","pg_dump","-U","demo_build",
                        "--no-owner","--no-acl","-Fc","-d",settings.DB],stdout=fp,check=True)
    for name in ("run.json","defaults.json",report["input_hash"]+".dry.json"):
        shutil.copy2(root/name,target/name)
    require(not any((root/"media").iterdir()),"Use photo integration procedure")
    (target/"media").mkdir()
    src = Path(__file__).parent
    for folder, files in [(src, [p for p in src.iterdir() if p.suffix in {".js",".py",".cjs",".md",".json"}]),
                          (src.parent/"management"/"commands", list((src.parent/"management"/"commands").glob("*_public_demo.py")))]:
        dest = target/folder.relative_to(settings.BASE_DIR)
        dest.mkdir(parents=True)
        for p in files:
            shutil.copy2(p,dest/p.name)
    require(list(fingerprint())==report["fingerprint"],"Snapshot changed")
    with (target/"SHA256SUMS").open("x",encoding="utf8") as fp:
        for p in sorted(target.rglob("*")):
            if p.is_file() and p.name!="SHA256SUMS":
                print(hashlib.sha256(p.read_bytes()).hexdigest(),p.relative_to(target).as_posix(),file=fp)


if __name__=="__main__":
    freeze()
