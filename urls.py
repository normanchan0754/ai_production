from django.urls import path
from . import views

app_name = "ai_production"

urlpatterns = [
    path("", views.index, name="index"),
    path("learning-curve/", views.learning_curve_page, name="learning_curve"),
    path("learning-curve/api/options/", views.learning_curve_options, name="learning_curve_options"),
    path("learning-curve/api/report/", views.learning_curve_report, name="learning_curve_report"),
    path("learning-curve/api/export/", views.learning_curve_export, name="learning_curve_export"),
    path("production-analysis/", views.production_analysis_page, name="production_analysis"),\n    path("cmt-maintenance/", views.cmt_maintenance_page, name="cmt_maintenance"),\n    path("cmt-maintenance/upload/", views.cmt_maintenance_upload, name="cmt_maintenance_upload"),\n    path("cmt-maintenance/confirm/", views.cmt_maintenance_confirm, name="cmt_maintenance_confirm"),
    path("production-analysis/api/options/", views.production_analysis_options, name="production_analysis_options"),
    path("production-analysis/api/report/", views.production_analysis_report, name="production_analysis_report"),
    path("production-analysis/api/export/", views.production_analysis_export, name="production_analysis_export"),
    path("production-analysis/api/active-learning-matrix/", views.active_learning_matrix, name="active_learning_matrix"),
]
