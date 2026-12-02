"""The old app's pages (the new app uses api_urls)."""
from django.urls import path

from . import views

app_name = 'meetings'

urlpatterns = [
    path('', views.meeting_list, name='list'),
    path('excel/', views.meeting_excel, name='excel'),
    path('new/', views.meeting_new, name='new'),
    path('<int:pk>/', views.meeting_detail, name='detail'),
    path('<int:pk>/edit/', views.meeting_edit, name='edit'),
    path('<int:pk>/finalise/', views.meeting_finalise, name='finalise'),
    path('<int:pk>/delete/', views.meeting_delete, name='delete'),
    path('<int:pk>/pdf/', views.meeting_pdf, name='pdf'),
    path('actions/', views.action_item_list, name='actions'),
    path('actions/<int:pk>/done/', views.action_item_done, name='action_done'),
    path('actions/<int:pk>/reopen/', views.action_item_reopen, name='action_reopen'),
]
