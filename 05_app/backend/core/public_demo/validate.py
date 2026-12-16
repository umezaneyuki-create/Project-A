"""Validate both the materialized rows and derived visits. No writes."""
from collections import Counter, defaultdict
from datetime import date
import hashlib

from django.apps import apps
from django.conf import settings
from django.utils import timezone
from core import models as m
from core.services.visit_schedule import derive_daily_visit
from core.services.notebooks import current_vitals, _unresolved_reviews
from .plan import DATA, WEEK, digest, require


def fingerprint():
    db = {}
    for t in apps.get_app_config("core").get_models():
        db[t.__name__] = digest(list(t.objects.order_by("pk").values()))
    root = settings.PROJECT_A_PRIVATE_PHOTO_ROOT
    media = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in root.rglob("*") if p.is_file()}
    return digest(db), digest(media)


def validate(plan):
    users = list(m.FacilityUser.objects.order_by("pk"))
    require([u.full_name for u in users] == [r[0] for r in DATA["users"]], "profiles")
    require(Counter(m.SystemUser.objects.values_list("account_type",flat=True)) ==
            {"職員":6,"家族":9,"本人":1}, "accounts")
    require(m.SystemSetting.objects.get(setting_code="WATER_CUP_STANDARD_ML").setting_value=="150", "cup")
    totals = Counter()
    daily = {}
    per = defaultdict(Counter)
    density = defaultdict(Counter)
    for row in plan["days"]:
        d = date.fromisoformat(row["day"])
        day = daily[str(d)] = Counter()
        plans = list(m.ActivityPlan.objects.filter(target_date=d).select_related("activity_master"))
        menus = list(m.MealMenu.objects.filter(target_date=d))
        require(len(plans)==len(menus)==(0 if row["closed"] else 2), d)
        if plans:
            require({p.activity_master.activity_name for p in plans}=={"朝の体操",row["topic"]},d)
        for i,u in enumerate(users):
            visit = derive_daily_visit(u,d)
            present = visit.status in ("基本利用","追加利用")
            require(present == (i in row["visits"]) and not visit.review_required, (d,i,visit.status))
            if not present:
                continue
            group = density["主要" if i<4 else "標準"]
            person = per[u.full_name]
            note = m.Notebook.objects.get(facility_user=u,target_date=d)
            require(note.notebook_status=="公開済み" and note.confirmed_at and note.confirmer_id and
                    not _unresolved_reviews(None,u.pk,d,enforce_view_permissions=False), (d,i,"publish"))
            from core.services.notebooks import family_published_notebook_detail
            family_published_notebook_detail(note, facility_user_id=u.pk)
            health = m.HealthRecord.objects.get(facility_user=u,target_date=d)
            readings = list(m.HealthMeasurementRecord.objects.filter(health_record=health))
            adopted, = [v for v in readings if v.adopted_history]
            for k,v in current_vitals(u.pk,d).items():
                source = "confirmed_blood_pressure" if k.endswith("pressure") else k
                require(v is not None and v==getattr(note,k)==getattr(adopted,k[10:]) and
                        getattr(health,source+"_source_id")==adopted.pk,(i,d,k))
            meals = list(m.MealRecord.objects.filter(facility_user=u,meal_menu__target_date=d).select_related("meal_menu"))
            require(len(meals)==2 and {x.meal_menu for x in meals}==set(menus),d)
            for meal in meals:
                if meal.meal_menu.meal_type=="おやつ":
                    require(meal.side_portion=="提供なし",d)
                else:
                    require(meal.meal_menu.menu_content in note.body and meal.main_portion in note.body,d)
            water = list(m.WaterRecord.objects.filter(facility_user=u,created_at__date=d))
            require(water and all(w.cup_ml==150 and w.cup_count==1 for w in water)
                    and f"{150*len(water)}mL" in note.body,d)
            bath = m.BathRecord.objects.filter(bath_plan__facility_user=u,bath_plan__target_date=d)
            need = visit.bathing_preference=="希望あり"
            require(bath.count()==int(need), (d,i,"bath"))
            acts = list(m.ActivityRecord.objects.filter(facility_user=u,activity_plan__target_date=d))
            require({a.activity_plan_id for a in acts}=={p.pk for p in plans} and len(acts)==2
                    and row["topic"] in note.body and
                    ("お休み" in note.body)==any(a.attendance=="不参加" for a in acts), d)
            obs = m.ActivityObservationRecord.objects.filter(activity_record__in=acts)
            require(not obs.exclude(activity_record__attendance="参加").exists(),d)
            other = m.OtherRecord.objects.filter(facility_user=u,created_at__date=d)
            replies = list(m.ContactMessage.objects.filter(notebook=note).select_related("sender"))
            for msg in replies:
                ans = m.ContactMessage.objects.select_related("sender").get(reply_to_message=msg)
                require(msg.sender.facility_user_id==u.pk==ans.facility_user_id==msg.facility_user_id
                        and ans.sender.account_type=="職員" and note.updated_at<msg.sent_at<ans.sent_at,d)
            counts = dict(HealthRecord=1,HealthMeasurementRecord=len(readings),MealRecord=2,
                          WaterRecord=len(water),BathPlan=int(need),BathRecord=int(need),
                          ActivityRecord=2,ActivityObservationRecord=obs.count(),OtherRecord=other.count(),
                          Notebook=1,ContactMessage=2*len(replies))
            for bucket in (day,person,group,totals):
                bucket.update(counts)
            group.update(dict(exchange=len(replies), personal=int(any(
                x in note.body for x in ("おやつには","お隣","教えて","うなずか")))))
    for name,count in totals.items():
        require(getattr(m,name).objects.count()==count, name)
    require(totals["Notebook"]==plan["visits"],"visits")
    return dict(daily=daily, residents=per, density=density,
                counts={t.__name__:t.objects.count() for t in apps.get_app_config("core").get_models()},
                fingerprint=fingerprint(), checked=timezone.now().isoformat())
