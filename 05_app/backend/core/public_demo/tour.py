"""Local portfolio entry. Only four fixed identities may start a tour."""
import secrets
from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.middleware.csrf import get_token, rotate_token
if settings.SETTINGS_MODULE == "core.public_demo.cloud":
    from .cloud_gate import guard
else:
    from .photo_target import guard
from .review import IDENTITIES

CARDS = {
    "record": ("フロアスタッフ","日中の記録や写真を確認し、水分摂取の入力を体験する。","list-clipboard"),
    "check": ("記録確認担当者","日中の記録を確認し、連絡帳の作成・確認・公開操作を体験する。","clipboard-check"),
    "family": ("利用者のご家族","ご家族の一日の様子を連絡帳や写真で確認し、施設へのメッセージ送信を体験する。","family"),
    "self": ("施設利用者ご本人","ご自身の施設での過ごし方を振り返り、連絡帳や施設からの連絡を確認する。","book"),
}


def valid(request):
    role = request.session.get("demo_role")
    key = request.session.get("tour")
    return role in CARDS and key and cache.get(key)==role


def home(role, day):
    return "/staff/today/" if role in ("record","check") else "/family/?date="+day


def start(request):
    if request.method=="GET":
        return render(request,"entry.html",{"cards":CARDS.items()})
    if request.method!="POST" or request.GET:
        return HttpResponseForbidden()
    data=request.POST
    role=data.get("role")
    if (set(data)-{"role","csrfmiddlewaretoken","leave","device"} or
            any(len(data.getlist(k))!=1 for k in data) or
            data.get("device","desktop") not in ("desktop","mobile") or
            not (role in IDENTITIES and role in CARDS and "leave" not in data
                 or role is None and data.get("leave")=="1")):
        return HttpResponseForbidden()
    guard()
    if valid(request):
        cache.delete(request.session["tour"])
    request.session.flush()
    rotate_token(request)
    if not role:
        return redirect("/")
    day="2027-01-07" if role=="self" else "2026-12-25"
    key=secrets.token_hex(24)
    cache.set(key,role,settings.SESSION_COOKIE_AGE)
    request.session.update(dict(demo_role=role,day=day,tour=key))
    return redirect(home(role,day) if data.get("device")=="mobile" else "/experience/")


def stage(request):
    role=request.session["demo_role"]
    response=render(request,"stage.html",dict(url=home(role,request.session["day"]),role=role))
    response["Cache-Control"]="no-store"
    response["Content-Security-Policy"]="default-src 'self'; frame-ancestors 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; base-uri 'none'; object-src 'none'"
    return response


def toolbar(request,day,controls):
    bar=render_to_string("bar.html",dict(label=CARDS[request.session["demo_role"]][0],
                                         day=day.isoformat(),csrf_token=get_token(request)))
    return bar+controls[controls.index("<dialog"):].replace("</aside>","")
