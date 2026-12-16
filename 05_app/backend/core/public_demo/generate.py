"""Build a fictional snapshot. No login, delivery, or backdated audit events."""
from datetime import date, datetime, time
from decimal import Decimal
import random
import uuid
from zoneinfo import ZoneInfo

from core import models as m
from core.management.commands.initialize_facility import Command as Setup
from core.services.bath_records import _validate_payload
from .plan import DATA, SEED, START, WEEK, defaults, require

JST = ZoneInfo("Asia/Tokyo")
KANA = "サトウ カズコ,タナカ マサオ,スズキ ミチコ,タカハシ ユキオ,イトウ フミコ,ワタナベ キヨシ,コバヤシ クミコ,ナカムラ ヒロシ,カトウ シズエ,ヨシダ マサル,ヤマモト ケイコ,マツモト ヒロシ".split(",")
STAFF_KANA = ["サクライ マリ","モリタ ユミ","ヤマダ アキコ","イノウエ ナオコ","シミズ ケンタ","ハヤシ アヤカ"]


def put(model, at=None, **kw):
    obj = model(**kw)
    obj.clean_fields(exclude=[f.name for f in model._meta.fields if f.is_relation])
    obj.save(force_insert=True)
    if at:
        stamps = {k: at for k in ("created_at", "updated_at") if hasattr(obj, k)}
        if stamps:
            model.objects.filter(pk=obj.pk).update(**stamps)
    return obj


def account(role, number, name, **fields):
    return put(m.SystemUser, permission_role=role, login_identifier=f"PA-DEMO{number:08d}",
               full_name=name, account_status="有効", credential_status="通常認証可能",
               password="!fixed-local-only", **fields)


def foundation():
    setup = Setup()
    roles = setup._create_roles()
    setup._create_permissions(roles)
    family = setup._create_family_role()
    setup._create_family_permissions(family)
    m.PermissionRole.objects.filter(pk__in=[r.pk for r in roles.values()]).update(status="有効")
    staff = [account(roles[["施設管理者","記録確認担当"][i] if i < 2 else "一般職員"],
                     i, name, position=job, name_kana=STAFF_KANA[i], account_type="職員",
                     email=f"staff{i}@example.invalid")
             for i,(name,job,_) in enumerate(DATA["staff"])]
    users, accounts = [], {}
    for i,(name,age,care,visits,baths,hobby,rel) in enumerate(DATA["users"]):
        user = put(m.FacilityUser, full_name=name, name_kana=KANA[i], start_date=START,
                   date_of_birth=date(2026-int(age), i%11+1, i+2), care_level=care,
                   gender="男性" if i in (1,3,5,7,9,11) else "女性", remarks=hobby)
        users.append(user)
        if rel != "登録なし":
            accounts[i] = account(family, 100+i, name if rel=="本人" else name.split()[0]+" "+rel,
                                  facility_user=user, account_type="本人" if rel=="本人" else "家族",
                                  user_relationship=rel, email=f"home{i}@example.invalid")
        fields = {prefix+"_"+key: "○" if WEEK[n] in days else "－"
                  for prefix,days in [("attendance",visits),("bathing",baths)]
                  for n,key in enumerate("mon tue wed thu fri sat sun".split())}
        put(m.WeeklyPlanVersion, facility_user=user, effective_date=START, **fields)
    put(m.FacilityOperationVersion, effective_date=START, sunday="休業", holiday_policy="原則休業",
        **{key:"営業" for key in "monday tuesday wednesday thursday friday saturday".split()})
    source = defaults()
    for row in source["settings"]:
        row.pop("id")
        if row["setting_code"] == "WATER_CUP_STANDARD_ML":
            row["setting_value"] = "150"
        put(m.SystemSetting, **row)
    for year in (2026,2027):
        cal = put(m.HolidayYear, target_year=year, confirmation_status="確認済み",
                  last_confirmed_at=datetime(2026,12,1,9,tzinfo=JST), import_source="手動補完")
        for day,name in source["holidays"]:
            if day.startswith(str(year)):
                put(m.HolidayDetail, holiday_year=cal, target_date=day, holiday_name=name)
    for day in ("2026-12-30","2026-12-31","2027-01-02"):
        put(m.FacilityCalendar, target_date=day, day_type="休業日", name_reason="年末年始休業")
    slots = [put(m.BathSlot, setting_version_id=uuid.UUID(int=SEED), **s) for s in source["slots"]]
    return staff, users, accounts, slots


def portion(rng, limits):
    n = rng.randint(*map(int, limits.removesuffix("割").split("〜")))
    return "完食" if n == 10 else f"{n}割"


def generate(plan, photo_hook=None):
    staff, users, accounts, slots = foundation()
    manager, leader, nurse, writer, bath, helper = staff
    rng = random.Random(SEED)
    masters = {}
    lunches = ["鮭の塩焼きと小松菜のおひたし","鶏の照り焼きとひじき煮","煮込みハンバーグと温野菜",
               "五目ご飯とだし巻き卵","さばの味噌煮と大根の煮物","親子丼とすまし汁","豆腐のあんかけと豚汁"]
    for idx,row in enumerate(plan["days"]):
        if row["closed"]:
            continue
        d = date.fromisoformat(row["day"])

        def at(h, minute=0):
            return datetime.combine(d, time(h,minute), JST)

        def activity(title, start, end, actor):
            if title not in masters:
                category = {"朝の体操":"体操","将棋":"脳トレ","音楽レク":"音楽","折り紙・手工芸":"創作",
                            "おやつ・談笑":"交流","読書":"その他"}.get(title,"イベント")
                masters[title] = put(m.ActivityMaster, at(9), activity_name=title,
                                     activity_category=category, sort_order=len(masters)+1)
            return put(m.ActivityPlan, at(9), activity_master=masters[title], target_date=d,
                       start_time=start, end_time=end, place="交流室", assigned_staff=actor,
                       plan_description=title)

        topic = row["topic"]
        morning = activity("朝の体操",time(9,30),time(9,40),helper)
        afternoon = activity(topic,time(14),time(14,40),writer)
        menus = [put(m.MealMenu, at(9), target_date=d, meal_type=kind, menu_content=food)
                 for kind,food in [("昼食",rng.choice(lunches)),("おやつ",rng.choice(["蒸しパン","ようかん","プリン","どら焼き","りんごゼリー"]))]]
        for group in ("absent","extra"):
            for i in row[group]:
                extra = group == "extra"
                put(m.VisitPlanChange, at(8,45), facility_user=users[i], target_date=d,
                    change_category="追加利用" if extra else "当日欠席", applicant_type="本人",
                    bathing_preference="希望なし" if extra else None,
                    reason="活動への参加希望" if extra else "ご自宅の都合")
        available = iter([s for s in slots if s.slot_number in (2,3,4,5,8)])
        for i in row["visits"]:
            u = users[i]
            _,temp,pressure,pulse,oxygen,food,cups = DATA["values"][i]
            high,low = map(int,pressure.split("/"))
            repeat = rng.random() < .12
            common = dict(confirmation_status="確認済み", confirmed_at=at(15,55))
            health = put(m.HealthRecord, at(9,10), facility_user=u, target_date=d,
                         special_note="少し休んでから再測定" if repeat else "",
                         special_note_publish_status="非公開", confirmed_by=leader, **common)
            for attempt in range(1+int(repeat)):
                values = dict(temperature=Decimal(temp)+Decimal(rng.randint(-2,2))/10,
                              systolic_blood_pressure=high+rng.randint(-5,5),
                              diastolic_blood_pressure=low+rng.randint(-4,4),
                              pulse=int(pulse)+rng.randint(-4,4),
                              oxygen_saturation=int(oxygen)+rng.randint(-1,1))
                stamp = at(9,10+attempt*15)
                measure = put(m.HealthMeasurementRecord, stamp, health_record=health,
                              measured_at=stamp, measured_by=nurse, adopted_history=attempt==int(repeat), **values)
            vitals = {"confirmed_"+k:v for k,v in values.items()}
            m.HealthRecord.objects.filter(pk=health.pk).update(**vitals, updated_at=at(15,55),
                **{"confirmed_"+k+"_source":measure for k in ("temperature","blood_pressure","pulse","oxygen_saturation")})
            for j,menu in enumerate(menus):
                stamp = at(15,42) if j else at(12,30)
                meal = put(m.MealRecord, stamp, facility_user=u, meal_menu=menu, recorder=writer,
                           main_portion=portion(rng,food), side_portion="提供なし" if j else portion(rng,food),
                           note_publish_status="非公開", comment_publish_status="非公開",
                           confirmer=leader, recorded_at=stamp, **common)
                if not j:
                    lunch = meal.main_portion
            count = rng.randint(*map(int,cups.split("〜")))
            for h,minute in [(9,30),(12,20),(15,45),(11,45),(13,45),(13,50),(15,48)][:count]:
                put(m.WaterRecord, at(h,minute), facility_user=u, recorded_by=helper,
                    cup_count=1, cup_ml=150, drink_type="麦茶")
            if WEEK[d.weekday()] in DATA["users"][i][4] and i not in row["extra"]:
                slot = next(available)
                bp = put(m.BathPlan, at(9), facility_user=u, target_date=d, bath_slot=slot, assigned_staff=bath)
                skip = rng.random()<.06
                status,st,en,reason,skin,_ = _validate_payload(status="未実施" if skip else "実施",
                    started_at=slot.start_time, ended_at=slot.end_time, reason="ご本人の希望で見送り",
                    skin_status="異常なし", special_note="")
                stamp = datetime.combine(d,slot.end_time,JST)
                put(m.BathRecord, stamp, bath_plan=bp, recorded_by=bath, implementation_status=status,
                    started_at=st, ended_at=en, not_performed_reason=reason, skin_status=skin,
                    special_note_publish_status="非公開", confirmation_comment_publish_status="非公開",
                    confirmed_by=leader, recorded_at=stamp, **common)

            main = i<4
            attend = rng.random() > (.15 if i==1 else .045) or topic in dict(DATA["events"]).values()
            for ap,ts,yes in [(morning,at(10),True),(afternoon,at(14,45),attend)]:
                ar = put(m.ActivityRecord, ts, facility_user=u, activity_plan=ap, recorder=writer,
                         attendance="参加" if yes else "不参加", supplement="" if yes else "静養を希望")
            detail = rng.random() < (.90 if main else .45)
            hobby = rng.choice(DATA["users"][i][5].split("・"))
            line = rng.choice([f"{hobby}の話でお隣の方と笑い合われました。",
                               f"休憩中に、好きな{hobby}のことを教えてくださいました。",
                               f"{hobby}の話題に笑顔でうなずかれていました。"])
            observed = rng.random() < (.65 if main else .30)
            if observed:
                put(m.OtherRecord, at(15,25), record_category="その他", facility_user=u,
                    recorder=helper, content=line, publish_status="公開", confirmer=leader, **common)
            if attend and observed:
                put(m.ActivityObservationRecord, at(14,50), activity_record=ar, recorder=writer,
                    record_category="様子・反応", content=rng.choice(["周りの方と声を掛け合って参加。","ゆっくりご自分のペースで参加。","終了後に笑顔で拍手。"]),
                    publish_status="公開")
            verb = "参加されました" if attend else "お休みし、ゆっくり過ごされました"
            body = (f"朝は皆さんと体操をしました。午後の「{topic}」は{verb}。"
                    f"昼食は{menus[0].menu_content}で、主食は{lunch}でした。"
                    f"麦茶は合計{count*150}mL召し上がりました。")
            if detail:
                body += line if observed else f"おやつには{menus[1].menu_content}をご用意しました。"
            note = put(m.Notebook, at(16), facility_user=u, target_date=d, body=body,
                       notebook_status="確認済み", confirmer=leader, confirmed_at=at(16,10), **vitals)
            if photo_hook:
                photo_hook(note, helper)
            from core.services.notebooks import _publish_notebook_common
            _publish_notebook_common(request=None, notebook_id=note.pk, expected_updated_at=at(16).isoformat(),
                                     actor=None, actor_type=m.OperationHistory.ActorType.SYSTEM,
                                     staff_permission=False)
            m.Notebook.objects.filter(pk=note.pk).update(updated_at=at(16,20))
            if i in accounts and rng.random()<(.4 if main else .15):
                reply = "今日も楽しかったです。" if i==3 else rng.choice([
                    "様子が分かり安心しました。","家でも今日のお話を聞いてみます。","いつも見守ってくださりありがとうございます。"])
                msg = put(m.ContactMessage, facility_user=u, sender=accounts[i], notebook=note,
                          message_type="連絡帳返信", content=reply, response_status="対応済み", sent_at=at(16,30))
                put(m.ContactMessage, facility_user=u, sender=leader, reply_to_message=msg,
                    message_type="一般連絡", content="ご連絡ありがとうございます。次回もよろしくお願いいたします。",
                    confirmation_status="確認済み", confirmed_at=at(16,55), sent_at=at(16,45))
