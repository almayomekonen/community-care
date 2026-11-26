from __future__ import annotations

from django import forms
from django.conf import settings
from django.contrib.auth import password_validation
from django.contrib.auth.forms import AuthenticationForm
from django.core.validators import RegexValidator
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from pilot.models import Area

from . import services
from .models import CaregiverProfile, ParentProfile, User, VerificationDocument

PHONE_HELP = _("לא חובה. משמש רק את צוות הפיילוט ליצירת קשר.")
# Letters (any language), spaces, hyphen and apostrophes only: a name can never carry markup.
NAME_VALIDATOR = RegexValidator(r"^[^\W\d_]+(?:[ '’׳״\"-][^\W\d_]+)*\.?$", _("השם יכול להכיל אותיות, רווח, מקף וגרש בלבד."))


def name_field(label):
    return forms.CharField(label=label, max_length=60, validators=[NAME_VALIDATOR])


class SignupForm(forms.Form):
    role = forms.ChoiceField(
        label=_("אני נרשם/ת בתור"),
        choices=[(User.Role.PARENT, _("הורה / אפוטרופוס")), (User.Role.CAREGIVER, _("מסייע/ת"))],
        widget=forms.RadioSelect,
    )
    first_name = name_field(_("שם פרטי"))
    last_name = name_field(_("שם משפחה"))
    email = forms.EmailField(label=_("דוא״ל"), widget=forms.EmailInput(attrs={"autocomplete": "email", "dir": "ltr"}))
    phone = forms.RegexField(label=_("טלפון"), regex=r"^[0-9+\-\s]{7,20}$", required=False, help_text=PHONE_HELP,
                             widget=forms.TextInput(attrs={"inputmode": "tel", "dir": "ltr", "autocomplete": "tel"}))
    password = forms.CharField(label=_("סיסמה"), widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
                               help_text=_("לפחות 10 תווים, לא רק ספרות."))

    def clean_email(self):
        return self.cleaned_data["email"].lower()

    def clean(self):
        data = super().clean()
        if data.get("password"):
            try:
                password_validation.validate_password(data["password"], User(email=data.get("email", ""), first_name=data.get("first_name", "")))
            except forms.ValidationError as exc:
                self.add_error("password", exc)
        return data


class LoginForm(AuthenticationForm):
    username = forms.EmailField(label=_("דוא״ל"), widget=forms.EmailInput(attrs={"autocomplete": "email", "dir": "ltr", "autofocus": True}))
    password = forms.CharField(label=_("סיסמה"), strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))

    def clean_username(self):
        return self.cleaned_data["username"].lower()

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if user.is_demo and not settings.DEBUG:  # demo accounts have a published password
            raise forms.ValidationError(self.error_messages["invalid_login"], code="invalid_login", params={"username": self.username_field.verbose_name})


class EmailCodeForm(forms.Form):
    code = forms.RegexField(label=_("קוד אימות בן 6 ספרות"), regex=r"^\d{6}$",
                            widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code", "dir": "ltr"}))


class _NameMixin(forms.ModelForm):
    first_name = name_field(_("שם פרטי"))
    last_name = name_field(_("שם משפחה"))
    phone = forms.RegexField(label=_("טלפון"), regex=r"^[0-9+\-\s]{7,20}$", required=False, help_text=PHONE_HELP,
                             widget=forms.TextInput(attrs={"inputmode": "tel", "dir": "ltr"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        user = self.instance.user
        for name in ("first_name", "last_name", "phone"):
            self.fields[name].initial = getattr(user, name)
        self.fields["area"].queryset = Area.objects.filter(is_active=True)
        self.fields["area"].required = True

    def save(self, commit=True):
        # Write ONLY the columns this form edits. A full-row save would also write back whatever
        # status the row had when this request started, undoing a decision made in the meantime.
        profile = super().save(commit=False)
        profile.save(update_fields=[*self._meta.fields, "updated_at"])
        user = profile.user
        for name in ("first_name", "last_name", "phone"):
            setattr(user, name, self.cleaned_data[name])
        user.save(update_fields=["first_name", "last_name", "phone"])
        return profile


class ParentProfileForm(_NameMixin):
    class Meta:
        model = ParentProfile
        fields = ["area"]
        help_texts = {"area": _("שכונה בלבד. איננו אוספים כתובת מדויקת.")}


class CaregiverProfileForm(_NameMixin):
    class Meta:
        model = CaregiverProfile
        fields = ["area", "service_radius_km", "experience_years", "experience_summary"]
        widgets = {"experience_summary": forms.Textarea(attrs={"rows": 4})}
        help_texts = {
            "area": _("שכונה בלבד. הורים יראו אזור משוער, לעולם לא כתובת."),
            "experience_summary": _("ניסיון עם ילדים, הכשרות רלוונטיות. אל תכללו מספרי תעודה או פרטים רגישים."),
        }

    def save(self, commit=True):
        """Every caregiver profile edit goes through the re-review rule; there is no other write path."""
        with transaction.atomic():
            # Lock the row first, so concurrent edits and administrator decisions happen one after another.
            stored = CaregiverProfile.objects.select_for_update().select_related("user", "area").get(pk=self.instance.pk)
            before = services.review_field_values(stored)
            profile = super().save(commit=True)
            self.review_fields_changed, self.approval_revoked = services.handle_caregiver_profile_edit(profile, before, profile.user)
        return profile

    def clean_service_radius_km(self):
        value = self.cleaned_data["service_radius_km"]
        if not 1 <= value <= 15:
            raise forms.ValidationError(_("בחרו מרחק בין 1 ל-15 ק״מ."))
        return value

    def clean_experience_years(self):
        value = self.cleaned_data["experience_years"]
        if value > 60:
            raise forms.ValidationError(_("ערך לא סביר."))
        return value


_MAGIC = {"pdf": (b"%PDF",), "png": (b"\x89PNG",), "jpg": (b"\xff\xd8\xff",), "jpeg": (b"\xff\xd8\xff",)}


class VerificationDocumentForm(forms.ModelForm):
    class Meta:
        model = VerificationDocument
        fields = ["kind", "file"]

    def clean_file(self):
        upload = self.cleaned_data["file"]
        extension = upload.name.rsplit(".", 1)[-1].lower() if "." in upload.name else ""
        if extension not in _MAGIC:
            raise forms.ValidationError(_("ניתן להעלות רק PDF, JPG או PNG."))
        if upload.size > settings.MAX_DOCUMENT_BYTES:
            raise forms.ValidationError(_("הקובץ גדול מדי (עד 5MB)."))
        head = upload.read(8)
        upload.seek(0)
        if not head.startswith(_MAGIC[extension]):
            raise forms.ValidationError(_("תוכן הקובץ אינו תואם לסוג שלו."))
        return upload


class DeleteAccountForm(forms.Form):
    password = forms.CharField(label=_("סיסמה לאישור"), widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))
