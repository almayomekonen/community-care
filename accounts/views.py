from __future__ import annotations

import hashlib

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.core import signing
from django.db import IntegrityError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_POST

from pilot.models import FeatureFlag, Membership, PilotConfiguration
from pilot.services import PilotError, active_consent, audit, flag_enabled, grant_consent, withdraw_consent

from . import services
from .forms import (
    CaregiverProfileForm,
    DeleteAccountForm,
    EmailCodeForm,
    LoginForm,
    ParentProfileForm,
    SignupForm,
    VerificationDocumentForm,
)
from .models import VerificationStatus
from .permissions import role_required
from .ratelimit import client_ip, hit, is_blocked, ratelimit


def onboarding_steps(user) -> list[dict]:
    """The checklist on the home page. Each step links to the screen that completes it."""
    memberships = list(user.memberships.select_related("group"))
    has_group = any(m.status == Membership.Status.ACTIVE for m in memberships)
    pending_group = any(m.status == Membership.Status.PENDING for m in memberships)
    steps = [
        {"label": _("אימות כתובת הדוא״ל"), "done": user.email_verified, "url": "accounts:verify_email"},
        {"label": _("הסכמה להשתתפות בפיילוט"), "done": active_consent(user) is not None, "url": "accounts:consent"},
        {"label": _("הצטרפות לקהילה שאושרה לפיילוט"), "done": has_group, "url": "pilot:join",
         "note": _("הבקשה ממתינה לאישור צוות הפיילוט") if pending_group and not has_group else ""},
    ]
    if user.is_parent:
        profile = user.parent_profile
        steps.append({"label": _("בחירת אזור משוער"), "done": bool(profile.area_id), "url": "accounts:profile"})
    elif user.is_caregiver:
        profile = user.caregiver_profile
        status = profile.verification_status
        steps += [
            {"label": _("השלמת פרופיל ואזור שירות"), "done": bool(profile.area_id and profile.experience_summary), "url": "accounts:profile"},
            {"label": _("הגשה לבדיקת צוות הפיילוט"), "done": status not in (VerificationStatus.NOT_STARTED, VerificationStatus.NEEDS_REVIEW),
             "url": "accounts:verification"},
            {"label": _("אישור להופעה באיתור (על ידי צוות הפיילוט)"), "done": profile.is_approved, "url": "accounts:verification",
             "note": profile.get_verification_status_display()},
            {"label": _("הוספת חלונות זמינות"), "done": user.availability.exists(), "url": "care:availability"},
        ]
    return steps


def home(request):
    if not request.user.is_authenticated:
        return render(request, "landing.html")
    user = request.user
    if user.is_pilot_admin:
        return redirect("ops:dashboard")
    if user.is_coordinator:
        return redirect("pilot:coordinator")
    from care.models import CareRequest
    from care.services import expire_due

    expire_due()
    steps = onboarding_steps(user)
    done = sum(1 for s in steps if s["done"])
    next_step = next((s for s in steps if not s["done"]), None)
    S = CareRequest.Status
    if user.is_parent:
        active = CareRequest.objects.filter(parent=user, status__in=[S.DRAFT, S.SENT, S.ACCEPTED])
    else:
        active = CareRequest.objects.filter(caregiver=user, status__in=[S.SENT, S.ACCEPTED])
    return render(request, "home.html", {
        "steps": steps, "ready": next_step is None, "done_count": done, "progress": round(100 * done / len(steps)), "next_step": next_step,
        "active_requests": active.select_related("area", "caregiver", "parent").order_by("start")[:3],
        "next_windows": user.availability.filter(end__gt=timezone.now())[:2] if user.is_caregiver else [],
    })


@role_required("parent", "caregiver")
def account(request):
    """Account hub: links to profile, consent, groups and sign-out. No logic of its own."""
    return render(request, "accounts/account.html", {"memberships": request.user.memberships.select_related("group")})


def manifest(request):
    """Web app manifest so the pilot can be added to a phone's home screen."""
    from django.templatetags.static import static

    data = {
        "name": f"{settings.PRODUCT_NAME} – פיילוט", "short_name": settings.PRODUCT_NAME, "lang": "he", "dir": "rtl", "start_url": "/", "scope": "/",
        "display": "standalone", "orientation": "portrait", "background_color": "#f6f2ea", "theme_color": "#f6f2ea",
        "description": "פיילוט קהילתי סגור למציאת השגחה בהתראה קצרה. שלב ניסיון: ללא העברת ילדים בפועל.",
        "icons": [
            {"src": static("icons/icon-192.png"), "sizes": "192x192", "type": "image/png"},
            {"src": static("icons/icon-512.png"), "sizes": "512x512", "type": "image/png"},
            {"src": static("icons/icon-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    return JsonResponse(data, content_type="application/manifest+json")


def service_worker(request):
    """Served from the site root so it can control every page. Caches static files only - never personal pages."""
    response = render(request, "sw.js", content_type="application/javascript")
    response["Cache-Control"] = "no-cache"
    response["Service-Worker-Allowed"] = "/"
    return response


def offline(request):
    return render(request, "offline.html")


def what_we_check(request):
    return render(request, "what_we_check.html", {"review_steps": settings.PILOT_REVIEW_STEPS.values(), "not_checked": settings.PILOT_NOT_CHECKED})


@ratelimit("signup", limit=10, window_seconds=3600)
@require_http_methods(["GET", "POST"])
def signup(request):
    if request.user.is_authenticated:
        return redirect("home")
    form = SignupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            user = services.create_account(
                email=data["email"], password=data["password"], first_name=data["first_name"],
                last_name=data["last_name"], role=data["role"], phone=data["phone"],
            )
        except IntegrityError:
            # Do not reveal whether the address is registered beyond a neutral hint.
            form.add_error("email", _("לא ניתן להשתמש בכתובת זו. אם כבר נרשמת, נסו להתחבר."))
        else:
            login(request, user)
            return redirect("accounts:verify_email")
    return render(request, "accounts/signup.html", {"form": form})


class PilotLoginView(LoginView):
    """Sign-in with failed-attempt throttling. Only FAILED attempts are counted.

    Three brakes:
    1. per (account, visitor address): a visitor gets few guesses at one account;
    2. per visitor address: slows one address trying many accounts;
    3. per account, all addresses together: a hard cap on guesses at one account even when the
       attacker keeps changing address. A browser that has signed in to that account before
       carries a signed "known device" cookie and is exempt from brake 3, so the real owner
       (in particular an administrator) is not locked out of their usual device by an attack.
    The emergency stop also has a command-line path that needs no sign-in at all.
    """

    template_name = "accounts/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True
    PAIR_LIMIT, ADDRESS_LIMIT, ACCOUNT_LIMIT, WINDOW, ACCOUNT_WINDOW = 8, 60, 20, 900, 3600
    DEVICE_COOKIE, DEVICE_SALT, DEVICE_AGE = "known_device", "known-device", 60 * 60 * 24 * 180

    def _keys(self):
        ip = client_ip(self.request)
        email = self.request.POST.get("username", "").strip().lower()[:254]
        return ip, email

    def _known_device(self, email: str) -> bool:
        try:
            accounts = signing.loads(self.request.COOKIES.get(self.DEVICE_COOKIE, ""), salt=self.DEVICE_SALT, max_age=self.DEVICE_AGE)
        except signing.BadSignature:
            return False
        return isinstance(accounts, list) and hashlib.sha256(email.encode()).hexdigest()[:16] in accounts

    def post(self, request, *args, **kwargs):
        ip, email = self._keys()
        blocked = is_blocked("login-pair", f"{email}|{ip}", self.PAIR_LIMIT, self.WINDOW) or is_blocked("login-ip", ip, self.ADDRESS_LIMIT, self.WINDOW)
        if not blocked and is_blocked("login-email", email, self.ACCOUNT_LIMIT, self.ACCOUNT_WINDOW):
            blocked = not self._known_device(email)
        if blocked:
            return HttpResponse(_("יותר מדי ניסיונות כניסה. נסו שוב מאוחר יותר."), status=429, content_type="text/plain; charset=utf-8")
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        ip, email = self._keys()
        hit("login-pair", f"{email}|{ip}", self.PAIR_LIMIT, self.WINDOW)
        hit("login-ip", ip, self.ADDRESS_LIMIT, self.WINDOW)
        hit("login-email", email, self.ACCOUNT_LIMIT, self.ACCOUNT_WINDOW)
        return super().form_invalid(form)

    def form_valid(self, form):
        response = super().form_valid(form)
        _ip, email = self._keys()
        try:
            accounts = signing.loads(self.request.COOKIES.get(self.DEVICE_COOKIE, ""), salt=self.DEVICE_SALT, max_age=self.DEVICE_AGE)
        except signing.BadSignature:
            accounts = []
        tag = hashlib.sha256(email.encode()).hexdigest()[:16]
        accounts = [tag] + [a for a in accounts if a != tag][:4] if isinstance(accounts, list) else [tag]
        response.set_cookie(self.DEVICE_COOKIE, signing.dumps(accounts, salt=self.DEVICE_SALT), max_age=self.DEVICE_AGE, httponly=True,
                            secure=not settings.DEBUG, samesite="Lax")
        return response


@require_POST
def logout_view(request):
    logout(request)
    return redirect("accounts:login")


@login_required
@ratelimit("verify_email", limit=10, window_seconds=900)
@require_http_methods(["GET", "POST"])
def verify_email(request):
    if request.user.email_verified:
        return redirect("home")
    form = EmailCodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if services.verify_email_code(request.user, form.cleaned_data["code"]):
            messages.success(request, _("כתובת הדוא״ל אומתה."))
            return redirect("home")
        form.add_error("code", _("הקוד שגוי או שפג תוקפו. אפשר לבקש קוד חדש."))
    return render(request, "accounts/verify_email.html", {"form": form})


@login_required
@ratelimit("resend_code", limit=3, window_seconds=900)
@require_POST
def resend_code(request):
    if not request.user.email_verified:
        services.send_email_code(request.user)
        messages.info(request, _("שלחנו קוד חדש."))
    return redirect("accounts:verify_email")


@role_required("parent", "caregiver")
@ratelimit("profile", limit=30, window_seconds=3600)
@require_http_methods(["GET", "POST"])
def profile(request):
    user = request.user
    form_class, instance = (ParentProfileForm, user.parent_profile) if user.is_parent else (CaregiverProfileForm, user.caregiver_profile)
    form = form_class(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        form.save()
        if getattr(form, "approval_revoked", False):
            messages.warning(request, _("הפרופיל נשמר. מכיוון ששינית פרטים שנבדקו, האישור הוסר והפרופיל חזר לבדיקת צוות הפיילוט. לא תופיע/י באיתור עד לאישור מחדש."))
        else:
            messages.success(request, _("הפרופיל נשמר."))
        return redirect("home")
    approved = user.is_caregiver and instance.is_approved
    return render(request, "accounts/profile.html", {"form": form, "review_fields": services.REVIEW_FIELDS.values() if approved else None})


@role_required("parent", "caregiver")
@require_http_methods(["GET", "POST"])
def consent(request):
    user = request.user
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "grant" and request.POST.get("agree") == "on":
            grant_consent(user)
            messages.success(request, _("ההסכמה נרשמה. תודה."))
            return redirect("home")
        if action == "withdraw":
            withdraw_consent(user)
            messages.info(request, _("ההסכמה בוטלה. בקשות פתוחות בוטלו ואינך מופיע/ה עוד באיתור."))
            return redirect("accounts:consent")
        messages.error(request, _("יש לסמן את תיבת ההסכמה."))
    return render(request, "accounts/consent.html", {
        "current": active_consent(user), "history": user.consents.all()[:10], "version": PilotConfiguration.load().consent_version,
    })


@role_required("caregiver")
@ratelimit("verification", limit=20, window_seconds=3600)
@require_http_methods(["GET", "POST"])
def verification(request):
    profile = request.user.caregiver_profile
    uploads_on = flag_enabled(FeatureFlag.Key.DOCUMENT_UPLOAD)
    doc_form = VerificationDocumentForm()
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "submit":
                services.submit_for_review(profile, request.user)
                messages.success(request, _("הפרטים הוגשו לבדיקת צוות הפיילוט."))
                return redirect("accounts:verification")
            if action == "upload":
                if not uploads_on:
                    raise PilotError(_("העלאת מסמכים אינה פעילה בפיילוט כרגע."))
                if profile.documents.count() >= 5:
                    raise PilotError(_("ניתן להעלות עד 5 מסמכים."))
                doc_form = VerificationDocumentForm(request.POST, request.FILES)
                if doc_form.is_valid():
                    document = doc_form.save(commit=False)
                    document.caregiver = profile
                    document.save()
                    audit(request.user, "verification.document_uploaded", document, kind=document.kind)
                    messages.success(request, _("המסמך הועלה ונשמר באחסון פרטי."))
                    return redirect("accounts:verification")
        except PilotError as exc:
            messages.error(request, str(exc))
    return render(request, "accounts/verification.html", {
        "profile": profile, "reviews": profile.reviews.all()[:10], "uploads_on": uploads_on, "doc_form": doc_form,
        "documents": profile.documents.all(),
        "can_submit": profile.verification_status in services.CAREGIVER_SUBMIT_FROM,
    })


@role_required("parent", "caregiver")
@ratelimit("delete_account", limit=5, window_seconds=3600)
@require_http_methods(["GET", "POST"])
def delete_account(request):
    form = DeleteAccountForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if request.user.check_password(form.cleaned_data["password"]):
            user = request.user
            logout(request)
            services.delete_account(user)
            return render(request, "accounts/deleted.html")
        form.add_error("password", _("סיסמה שגויה."))
    return render(request, "accounts/delete_account.html", {"form": form})
