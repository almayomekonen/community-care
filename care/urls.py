from django.urls import path

from . import views

app_name = "care"
urlpatterns = [
    path("availability/", views.availability, name="availability"),
    path("availability/<int:pk>/delete/", views.availability_delete, name="availability_delete"),
    path("availability/unavailable/", views.toggle_unavailable, name="toggle_unavailable"),
    path("requests/", views.request_list, name="request_list"),
    path("requests/new/", views.request_new, name="request_new"),
    path("requests/<int:pk>/", views.request_detail, name="request_detail"),
    path("requests/<int:pk>/candidates.json", views.candidates_json, name="candidates_json"),
    path("requests/<int:pk>/action/", views.request_action, name="request_action"),
    path("requests/<int:pk>/caregiver/<int:caregiver_id>/", views.caregiver_profile, name="caregiver_profile"),
    path("requests/<int:pk>/video/", views.video_join, name="video_join"),
    path("requests/<int:pk>/location/invite/", views.location_invite, name="location_invite"),
    path("location/<str:public_id>/", views.location_share, name="location_share"),
    path("location/<str:public_id>/stop/", views.location_stop, name="location_stop"),
]
