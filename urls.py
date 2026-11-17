from django.urls import path
from . import views

app_name = "ai_production"

urlpatterns = [
    path("", views.index, name="index"),
    path("line-style/", views.line_style_page, name="line_style"),
    path("line-style/api/styles/", views.line_style_styles_api, name="line_style_styles_api"),
    path("line-style/api/styles/refresh/", views.line_style_refresh_style_api, name="line_style_refresh_style_api"),
    path("line-style/api/styles/save/", views.line_style_save_style_api, name="line_style_save_style_api"),
    path("line-style/api/styles/delete/", views.line_style_delete_style_api, name="line_style_delete_style_api"),
    path("line-style/api/styles/reorder/", views.line_style_reorder_styles_api, name="line_style_reorder_styles_api"),
    path("line-style/api/lines/", views.line_style_lines_api, name="line_style_lines_api"),
    path("line-style/api/lines/save/", views.line_style_save_line_api, name="line_style_save_line_api"),
    path("line-style/api/lines/delete/", views.line_style_delete_line_api, name="line_style_delete_line_api"),
    path("line-style/api/lines/reorder/", views.line_style_reorder_lines_api, name="line_style_reorder_lines_api"),
    path("line-style/api/groups/", views.line_style_groups_api, name="line_style_groups_api"),
    path("line-style/api/lines/bulk-add/", views.line_style_bulk_add_lines_api, name="line_style_bulk_add_lines_api"),
    path("aps-files/", views.aps_file_list, name="aps_file_list"),
    path("aps-files/new/", views.aps_file_create, name="aps_file_create"),
    path("aps-files/<int:pk>/", views.aps_file_edit, name="aps_file_edit"),
    path("aps-files/<int:pk>/delete/", views.aps_file_delete, name="aps_file_delete"),
    path("aps-files/<int:pk>/update-pounplan/", views.aps_file_update_pounplan, name="aps_file_update_pounplan"),
    path("aps-files/<int:pk>/clear-fcs-aps/", views.aps_file_clear_fcs_aps, name="aps_file_clear_fcs_aps"),
    path("aps-files/<int:pk>/update-capacities/", views.aps_file_update_capacities, name="aps_file_update_capacities"),
    path("learning-curve/", views.learning_curve_page, name="learning_curve"),
    path("learning-curve/api/options/", views.learning_curve_options, name="learning_curve_options"),
    path("learning-curve/api/report/", views.learning_curve_report, name="learning_curve_report"),
    path("learning-curve/api/export/", views.learning_curve_export, name="learning_curve_export"),
    path("production-analysis/", views.production_analysis_page, name="production_analysis"),
    path("cmt-maintenance/", views.cmt_maintenance_page, name="cmt_maintenance"),
    path("cmt-maintenance/upload/", views.cmt_maintenance_upload, name="cmt_maintenance_upload"),
    path("cmt-maintenance/confirm/", views.cmt_maintenance_confirm, name="cmt_maintenance_confirm"),
    path("production-analysis/api/options/", views.production_analysis_options, name="production_analysis_options"),
    path("production-analysis/api/report/", views.production_analysis_report, name="production_analysis_report"),
    path("production-analysis/api/export/", views.production_analysis_export, name="production_analysis_export"),
    path("production-analysis/api/active-learning-matrix/", views.active_learning_matrix, name="active_learning_matrix"),
]
