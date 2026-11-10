from django.urls import path
from . import views

app_name = "ai_production"

urlpatterns = [
    path("", views.index, name="index"),
    path("learning-curve/", views.learning_curve_page, name="learning_curve"),
    path("learning-curve/api/options/", views.learning_curve_options, name="learning_curve_options"),
    path("learning-curve/api/report/", views.learning_curve_report, name="learning_curve_report"),
    path("learning-curve/api/export/", views.learning_curve_export, name="learning_curve_export"),
]
