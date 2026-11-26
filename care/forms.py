from __future__ import annotations

from datetime import timedelta

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from integrations.http import ProviderError
from integrations.maps import GeoPoint, get_maps_provider, haversine_km, snap_to_grid
from pilot.models import Area, FeatureFlag, PilotGroup
from pilot.services import flag_enabled

from .models import AgeBand, AvailabilityWindow

DT_WIDGET = lambda: forms.DateTimeInput(attrs={"type": "datetime-local", "dir": "ltr"}, format="%Y-%m-%dT%H:%M")  # noqa: E731
DT_FORMATS = ["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"]
MAX_KM_FROM_PILOT_AREA = 5
RADIUS_CHOICES = [(1, _("1 ק״מ")), (2, _("2 ק״מ")), (3, _("3 ק״מ")), (5, _("5 ק״מ")), (10, _("10 ק״מ"))]


class AvailabilityForm(forms.ModelForm):
    start = forms.DateTimeField(label=_("התחלה"), widget=DT_WIDGET(), input_formats=DT_FORMATS)
    end = forms.DateTimeField(label=_("סיום"), widget=DT_WIDGET(), input_formats=DT_FORMATS)

    class Meta:
        model = AvailabilityWindow
        fields = ["start", "end"]

    def clean(self):
        data = super().clean()
        start, end = data.get("start"), data.get("end")
        if start and end:
            if end <= start:
                raise forms.ValidationError(_("שעת הסיום חייבת להיות אחרי שעת ההתחלה."))
            if end <= timezone.now():
                raise forms.ValidationError(_("החלון כבר הסתיים."))
            if end - start > timedelta(hours=16):
                raise forms.ValidationError(_("חלון זמינות יכול להימשך עד 16 שעות."))
        return data


class CareRequestForm(forms.Form):
    group = forms.ModelChoiceField(label=_("קהילה"), queryset=PilotGroup.objects.none())
    area = forms.ModelChoiceField(label=_("אזור משוער"), queryset=Area.objects.none(), help_text=_("שכונה בלבד - לא כתובת."))
    # Filled by the "use my location" button. Rounded to ~1 km in the browser, and again on the server.
    lat = forms.FloatField(required=False, min_value=-90, max_value=90, widget=forms.HiddenInput)
    lng = forms.FloatField(required=False, min_value=-180, max_value=180, widget=forms.HiddenInput)
    place = forms.CharField(
        label=_("או: חיפוש לפי רחוב / מקום"), max_length=120, required=False,
        help_text=_("נשתמש בחיפוש רק כדי לבחור את האזור המשוער הקרוב. הכתובת עצמה אינה נשמרת."),
    )
    radius_km = forms.TypedChoiceField(label=_("מרחק חיפוש"), choices=RADIUS_CHOICES, coerce=int, initial=3, widget=forms.RadioSelect)
    start = forms.DateTimeField(label=_("התחלה"), widget=DT_WIDGET(), input_formats=DT_FORMATS)
    end = forms.DateTimeField(label=_("סיום"), widget=DT_WIDGET(), input_formats=DT_FORMATS)
    children_count = forms.IntegerField(label=_("מספר ילדים"), min_value=1, max_value=6, initial=1)
    age_bands = forms.MultipleChoiceField(label=_("קבוצות גיל"), choices=AgeBand.choices, widget=forms.CheckboxSelectMultiple)
    requirements = forms.CharField(
        label=_("צרכים רלוונטיים (לא חובה)"), max_length=300, required=False, widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_("לדוגמה: ״ניסיון עם פעוטות״, ״דובר/ת רוסית״. בלי שמות, כתובות, שם המסגרת או מידע רפואי."),
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        from pilot.services import active_group_ids

        groups = PilotGroup.objects.filter(pk__in=active_group_ids(user))
        self.fields["group"].queryset = groups
        if groups.count() == 1:
            self.fields["group"].initial = groups.first()
            self.fields["group"].widget = forms.HiddenInput()
        self.fields["area"].queryset = Area.objects.filter(is_active=True)
        profile = getattr(user, "parent_profile", None)
        if profile and profile.area_id:
            self.fields["area"].initial = profile.area_id
        self.maps = get_maps_provider()
        self.fields["area"].required = False  # a shared location or a place search can stand in for it
        if not (self.maps.supports_geocoding and flag_enabled(FeatureFlag.Key.MAP)):
            del self.fields["place"]

    def _nearest_area(self, point):
        nearest = min(self.fields["area"].queryset, key=lambda a: haversine_km(point, GeoPoint(a.lat, a.lng)), default=None)
        if nearest is None or haversine_km(point, GeoPoint(nearest.lat, nearest.lng)) > MAX_KM_FROM_PILOT_AREA:
            return None
        return nearest

    def clean(self):
        data = super().clean()
        place = (data.get("place") or "").strip()
        lat, lng = data.get("lat"), data.get("lng")
        data["origin"] = None
        if (lat is None) != (lng is None):
            raise forms.ValidationError(_("המיקום שהתקבל חלקי. נסו שוב או בחרו אזור מהרשימה."))
        if lat is not None:
            origin = snap_to_grid(GeoPoint(lat, lng))  # the precise point is discarded here
            nearest = self._nearest_area(origin)
            if nearest is None:
                raise forms.ValidationError(_("המיקום שלך מחוץ לאזורי הפיילוט. בחרו אזור מהרשימה."))
            data["origin"], data["area"] = origin, nearest
        elif place:
            try:
                point = self.maps.geocode(place)
            except ProviderError:
                raise forms.ValidationError(_("חיפוש כתובת אינו זמין כרגע. בחרו אזור מהרשימה.")) from None
            if point is None:
                raise forms.ValidationError(_("לא מצאנו את המקום. בחרו אזור מהרשימה."))
            nearest = min(self.fields["area"].queryset, key=lambda a: haversine_km(point, GeoPoint(a.lat, a.lng)), default=None)
            if nearest is None or haversine_km(point, GeoPoint(nearest.lat, nearest.lng)) > 5:
                raise forms.ValidationError(_("המקום מחוץ לאזורי הפיילוט. בחרו אזור מהרשימה."))
            data["area"] = nearest
        elif "area" in self.fields and not data.get("area") and "area" not in self.errors:
            self.add_error("area", _("בחרו אזור או חפשו מקום."))
        return data
