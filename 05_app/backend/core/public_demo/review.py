"""Local review entry. The normal authentication and write views never handle mutations."""
from datetime import date
from secrets import compare_digest
from django.conf import settings
from django.http import HttpResponse, HttpResponseForbidden
from django.middleware.csrf import get_token
from django.shortcuts import redirect
from django.urls import resolve, Resolver404
from django.utils.html import format_html
from core.models import SystemUser, Notebook
from core.services.staff_permissions import has_staff_permission
from core.services.notebooks import family_notebook_context
from .plan import INITIAL, START, END
if settings.SETTINGS_MODULE == "core.public_demo.cloud":
    from .cloud_gate import guard
else:
    from .photo_target import guard

STAFF = set("""staff-home today-facility-users a1-user-records water-record-list health-measurements
meal-menu-list meal-record-list insight-record-list activity-plan-calendar activity-plan-activity-options
activity-record-list activity-observation-list visit-schedule photo-list photo-image bath-plan-calendar
bath-plan-day bath-record-list bath-record-detail notebook-list notebook-detail notebook-photo-image
staff-message-list staff-message-new staff-message-user-detail""".split())
FAMILY = set("""family-home family-notebook-detail family-notebook-photo-image family-message-list
family-message-detail family-message-new""".split())
IDENTITIES = {"record":3,"check":1,"family":100,"self":103}


def enter(request):
    if settings.PUBLIC_TOUR:
        from .tour import start
        return start(request)
    if request.method=="POST":
        if request.POST.get("leave"):
            request.session.flush()
            return redirect("/")
        role = request.POST.get("role")
        base = settings.ROOT.parent if settings.PHOTO_MODE else settings.ROOT
        key = (base/"review.key").read_bytes()
        if role not in IDENTITIES or not compare_digest(request.POST.get("key","").encode(),key):
            return HttpResponseForbidden("レビューキーを確認してください。")
        request.session.flush()
        request.session["demo_role"] = role
        return redirect("/staff/today/" if role in ("record","check") else "/family/")
    return HttpResponse(format_html("""<!doctype html><html lang="ja"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ひだより｜固定デモ</title>
<body style="margin:8vh auto;padding:18px;max-width:420px;background:#faf7f1;color:#304c45">
<h1>ひだより</h1><h2>さくらデイサービス</h2><p>公開デモ・ローカルレビュー用<br>架空の記録です。入力内容は保存されません。</p>
<form method="post" autocomplete="off"><input type="hidden" name="csrfmiddlewaretoken" value="{}">
<label>レビューキー <input type="password" name="key" required></label><p>
<select name="role" style="padding:10px"><option value="record">職員・記録</option>
<option value="check">職員・記録確認</option><option value="family">佐藤さんのご家族</option>
<option value="self">高橋さんご本人</option></select> <button style="padding:10px">体験を始める</button></p></form></body></html>""",get_token(request)))


def banner(request, day, staff):
    tools = []
    sample = ""
    if staff:
        for fn,op,label in [("WATER_RECORD","create","水分を登録"),("NOTEBOOK_MANAGE","edit","連絡帳を編集"),
                            ("NOTEBOOK_MANAGE","create","AI文例"),("NOTEBOOK_MANAGE","confirm","確認"),
                            ("NOTEBOOK_MANAGE","publish","公開"),("MESSAGE_MANAGE","create","連絡を送信"),
                            ("ACTIVITY_PLAN","create","活動予定を登録"),("ACTIVITY_PLAN","edit","活動予定を編集"),
                            ("ACTIVITY_PLAN","delete","活動予定を削除")]:
            if has_staff_permission(request,fn,op):
                tools.append(label)
        if "AI文例" in tools and has_staff_permission(request,"NOTEBOOK_MANAGE","view"):
            sample = Notebook.objects.filter(target_date=day).order_by("pk").values_list("body",flat=True).first() or ""
    elif request.user.permission_role.function_permissions.filter(
            business_function="MESSAGE_MANAGE",create_permission="ALLOW").exists():
        tools.append("連絡を送信")
    return format_html("""
<style>
#fixed-demo button,#fixed-demo select,#fixed-demo input {{min-height:40px;box-sizing:border-box;border-radius:12px;
font:inherit;padding:5px 9px;border:1px solid #cbbfaa;background:white;color:#493e32;width:auto;vertical-align:middle}}
#fixed-demo button {{cursor:pointer;font-size:14px;font-weight:600}}
#fixed-demo #fixed-open,#fixed-demo #fixed-done {{background:#574b3d;color:white;border-color:#574b3d}}
#fixed-demo textarea {{box-sizing:border-box;padding:8px;border:1px solid #cbbfaa;border-radius:10px}}
#fixed-demo label {{display:inline-block;margin:4px 0}}
#fixed-demo dialog::backdrop {{background:#25201766}}
</style>
<aside id="fixed-demo" style="background:#fff5de;color:#463c2b;padding:8px;font:15px/1.6 sans-serif;text-align:center">
<b>公開デモ</b>　入力内容は保存されません。<br>
<label>体験日 <input style="font-size:16px" type="date" min="2026-12-01" max="2027-02-28" value="{}" id="fixed-day"></label>
<button type="button" id="fixed-open">操作体験</button>
<form style="display:inline" action="/" method="post"><input type="hidden" name="csrfmiddlewaretoken" value="{}">
<button name="leave" value="1">終了</button></form>
<dialog id="fixed-form" style="max-width:min(90vw,420px);border:1px solid #bea77c;border-radius:18px;background:#fffdf7;color:#304c45">
<strong>操作体験用のサンプル</strong><p>実際の登録・送信・AI通信は行いません。</p>
<select id="fixed-op" data-tools="{}" style="padding:8px"></select>
<p><textarea style="width:100%;font:16px/1.6 sans-serif" rows="6" id="fixed-text" data-sample="{}" aria-label="体験用の入力"></textarea></p>
<button id="fixed-close">閉じる</button> <button id="fixed-done">体験を完了</button></dialog>
<div role="status" id="fixed-status"></div></aside>
<script defer src="/demo-script/"></script>""",day.isoformat(),get_token(request),",".join(tools),sample)


class Review:
    def __init__(self,get_response):
        self.get_response = get_response

    def __call__(self,request):
        from .urls import selected
        if settings.MODE!="review" or (settings.SETTINGS_MODULE != "core.public_demo.cloud"
                and request.META.get("REMOTE_ADDR")!="127.0.0.1"):
            return HttpResponseForbidden()
        request.get_host()
        try:
            name = resolve(request.path_info).url_name
        except Resolver404:
            return HttpResponse("対象外",status=404)
        if name=="demo-static" and request.method=="GET":
            return self.get_response(request)
        if name!="demo-entry" and request.method!="GET":
            return HttpResponseForbidden("公開デモでは保存できません。")
        if name=="demo-entry":
            response = self.get_response(request)
        else:
            role = request.session.get("demo_role")
            if settings.PUBLIC_TOUR:
                from .tour import valid
                if not valid(request):
                    return redirect("/")
            if role not in IDENTITIES:
                return redirect("/")
            staff = role in ("record","check")
            if settings.PUBLIC_TOUR and name == "demo-stage":
                return self.get_response(request)
            if name not in (STAFF if staff else FAMILY) | {"demo-script"}:
                return HttpResponseForbidden("固定デモの対象外です。")
            guard()
            request.user = SystemUser.objects.select_related("permission_role").get(
                login_identifier=f"PA-DEMO{IDENTITIES[role]:08d}", account_status="有効",
                credential_status="通常認証可能",permission_role__status="有効")
            if (request.user.account_type=="職員")!=staff or (not staff and not family_notebook_context(request)):
                return HttpResponseForbidden()
            try:
                day = date.fromisoformat(request.GET.get("demo_day",request.session.get("day",str(INITIAL))))
                if not START<=day<=END:
                    raise ValueError
            except ValueError:
                return HttpResponse("期間外",status=400)
            if "demo_day" in request.GET:
                request.session["day"] = str(day)
                if not staff:
                    return redirect("/family/?date="+str(day))
                if name in {"activity-plan-calendar","notebook-list","meal-menu-list","bath-plan-calendar",
                            "today-facility-users","bath-record-list","activity-record-list"}:
                    return redirect(request.path_info)
                return redirect("/staff/today/")
            token = selected.set(day)
            try:
                response = self.get_response(request)
                if not response.streaming and response.status_code==200 and response["Content-Type"].startswith("text/html"):
                    html = response.content.decode()
                    start = html.find("<body")
                    if start>=0:
                        pos = html.index(">",start)+1
                        controls = str(banner(request,day,staff))
                        if settings.PUBLIC_TOUR:
                            from .tour import toolbar
                            controls = toolbar(request,day,controls)
                        response.content = html[:pos]+controls+html[pos:]
            finally:
                selected.reset(token)
        response["Cache-Control"]="private, no-store"
        response["Referrer-Policy"]="same-origin"
        response["Content-Security-Policy"]=("default-src 'self'; img-src 'self' data: blob:; "
            "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'")
        if (settings.PUBLIC_TOUR and name in STAFF | FAMILY and
                request.headers.get("Sec-Fetch-Dest") == "iframe" and
                request.headers.get("Sec-Fetch-Site") == "same-origin"):
            response["Content-Security-Policy"] = response["Content-Security-Policy"].replace(
                "frame-ancestors 'none'", "frame-ancestors 'self'")
        return response
