from django.urls import path

from . import plan_views, usa, views

urlpatterns = [
    path('', views.device_control_view, name='device_control'),
    path('api/states/', views.device_control_states, name='device_control_states'),
    path('api/action/', views.device_control_action, name='device_control_action'),
    # TVs tab, admins only: a TV's internet through the USA (the hub's network route, #82).
    path('api/usa/', usa.usa_status, name='device_control_usa'),
    path('api/usa/set/', usa.usa_set, name='device_control_usa_set'),
    path('api/scenes/', views.device_control_scenes, name='device_control_scenes'),
    path('api/scenes/activate/', views.device_control_scene_action, name='device_control_scene_action'),
    # Floor plan: guests (and the admin's preview of the draft).
    path('api/plan/', plan_views.guest_plan, name='device_control_plan'),
    path('api/plan/states/', plan_views.guest_states, name='device_control_plan_states'),
    path('api/plan/action/', plan_views.guest_action, name='device_control_plan_action'),
    path('api/plan/floor-off/', plan_views.guest_floor_off, name='device_control_plan_floor_off'),
    # Floor plan: Settings card, editor and admin API.
    path('settings/plan/', plan_views.plan_settings, name='device_control_plan_settings'),
    path('settings/plan/editor/', plan_views.plan_editor, name='device_control_plan_editor'),
    path('settings/plan/api/status/', plan_views.api_status, name='device_control_plan_status'),
    path('settings/plan/api/draft/', plan_views.api_draft, name='device_control_plan_draft'),
    path('settings/plan/api/publish/', plan_views.api_publish, name='device_control_plan_publish'),
    path('settings/plan/api/publish-check/', plan_views.api_publish_check,
         name='device_control_plan_publish_check'),
    path('settings/plan/api/restore/', plan_views.api_restore, name='device_control_plan_restore'),
    path('settings/plan/api/discard/', plan_views.api_discard, name='device_control_plan_discard'),
    path('settings/plan/api/remove/', plan_views.api_remove, name='device_control_plan_remove'),
    path('settings/plan/api/media/', plan_views.api_media_upload, name='device_control_plan_media_upload'),
    path('settings/plan/api/media/<uuid:media_id>/', plan_views.api_media, name='device_control_plan_media'),
    path('settings/plan/api/export/', plan_views.api_export, name='device_control_plan_export'),
    path('settings/plan/api/import/', plan_views.api_import, name='device_control_plan_import'),
    path('settings/plan/api/entities/', plan_views.api_entities, name='device_control_plan_entities'),
]