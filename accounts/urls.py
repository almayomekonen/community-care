from django.urls import path

from . import views

app_name = "accounts"
urlpatterns = [
    path("signup/", views.signup, name="signup"),
    path("login/", views.PilotLoginView.as_view(), name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("verify-email/", views.verify_email, name="verify_email"),
    path("verify-email/resend/", views.resend_code, name="resend_code"),
    path("", views.account, name="account"),
    path("profile/", views.profile, name="profile"),
    path("consent/", views.consent, name="consent"),
    path("verification/", views.verification, name="verification"),
    path("delete/", views.delete_account, name="delete_account"),
]
