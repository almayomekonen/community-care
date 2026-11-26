from django.urls import path

from . import views

app_name = "pilot"
urlpatterns = [
    path("join/", views.join, name="join"),
    path("report/", views.report_concern, name="report_concern"),
    path("coordinator/", views.coordinator, name="coordinator"),
    path("coordinator/<int:group_id>/invite/", views.coordinator_invite, name="coordinator_invite"),
]
