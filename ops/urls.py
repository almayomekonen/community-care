from django.urls import path

from . import views

app_name = "ops"
urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("kill-switch/", views.kill_switch, name="kill_switch"),
    path("flags/", views.flag_set, name="flag_set"),
    path("config/", views.config_update, name="config_update"),
    path("caregivers/", views.caregivers, name="caregivers"),
    path("caregivers/<int:pk>/", views.caregiver_detail, name="caregiver_detail"),
    path("documents/<int:pk>/", views.document_download, name="document_download"),
    path("documents/<int:pk>/delete/", views.document_delete, name="document_delete"),
    path("users/", views.users, name="users"),
    path("users/<int:pk>/suspend/", views.user_suspend, name="user_suspend"),
    path("groups/", views.groups, name="groups"),
    path("groups/<int:pk>/", views.group_detail, name="group_detail"),
    path("requests/", views.requests_overview, name="requests"),
    path("requests/<int:pk>/link/", views.request_manual_link, name="request_manual_link"),
    path("concerns/", views.concerns, name="concerns"),
    path("concerns/<int:pk>/", views.concern_detail, name="concern_detail"),
    path("audit/", views.audit_log, name="audit"),
    path("export/requests.csv", views.export_requests, name="export_requests"),
]
