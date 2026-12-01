from django.urls import path

from .api_views import ExcelView, HeartbeatView, MarketingView, SummaryView, UserDetailView

urlpatterns = [
    path('heartbeat/', HeartbeatView.as_view()),
    path('summary/', SummaryView.as_view()),
    path('users/<int:user_id>/', UserDetailView.as_view()),
    path('marketing/', MarketingView.as_view()),
    path('excel/', ExcelView.as_view()),
]
