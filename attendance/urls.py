"""The old app's pages (the new app uses api_urls)."""
from django.urls import path

from . import views

app_name = 'attendance'

urlpatterns = [
    path('', views.daily, name='daily'),
    path('mark-absent/', views.mark_absent, name='mark_absent'),
    path('day/<int:worker_id>/<str:day>/', views.day_edit, name='day'),
    path('day/<int:worker_id>/<str:day>/mark/', views.quick_mark, name='mark'),
    path('day/<int:worker_id>/<str:day>/clear/', views.day_clear, name='day_clear'),
    path('person/', views.person, name='person'),
    path('person/shift/', views.person_shift, name='person_shift'),
    path('month/', views.month_view, name='month'),
    path('month/excel/', views.month_excel, name='month_excel'),
    path('shifts/', views.roster, name='shifts'),
    path('shifts/give/', views.shift_give, name='shift_give'),
    path('shifts/<int:pk>/remove/', views.shift_remove, name='shift_remove'),
    path('punches/', views.punch_list, name='punches'),
    path('punches/new/', views.punch_new, name='punch_new'),
    path('punches/import/', views.punch_import, name='punch_import'),
    path('punches/fetch/', views.punch_fetch, name='punch_fetch'),
    path('punches/unknown/', views.unknown_codes, name='unknown'),
    path('punches/relink/', views.relink, name='relink'),
    path('punches/assign-code/', views.assign_code, name='assign_code'),
    path('punches/<int:pk>/delete/', views.punch_delete, name='punch_delete'),
    path('punches/<int:pk>/restore/', views.punch_restore, name='punch_restore'),
    path('punches/<int:pk>/role/', views.punch_role, name='punch_role'),
]
