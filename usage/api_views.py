from datetime import date as date_type, datetime, timedelta

from django.contrib.auth.models import User
from django.http import HttpResponse
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import reports, services
from .exports import excel_filename, generate_usage_xlsx
from .permissions import IsDirector

XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def date_range(request):
    """?date_from=&date_to= (YYYY-MM-DD). Defaults to the last seven days, today included."""
    def parse(name, default):
        value = request.query_params.get(name)
        if not value:
            return default
        try:
            return datetime.strptime(value, '%Y-%m-%d').date()
        except ValueError:
            raise ValidationError({name: 'Give the date as YYYY-MM-DD.'})
    today = date_type.today()
    start = parse('date_from', today - timedelta(days=6))
    end = parse('date_to', today)
    if end < start:
        raise ValidationError({'date_to': 'The end date is before the start date.'})
    if (end - start).days >= reports.MAX_RANGE_DAYS:
        raise ValidationError({'date_to': 'Choose a range of up to a year.'})
    return start, end


class HeartbeatView(APIView):
    """The browser's "still here" ping: {"items": [{"page": "/leads", "module": "CRM", "seconds": 55}]}.
    Anyone logged in may send one; machine logins are simply not recorded."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        items = request.data.get('items')
        if not isinstance(items, list):
            raise ValidationError({'items': 'Send a list of {page, module, seconds}.'})
        return Response(services.record_beat(request.user, items))


class SummaryView(APIView):
    permission_classes = [IsAuthenticated, IsDirector]

    def get(self, request):
        start, end = date_range(request)
        return Response({'date_from': start, 'date_to': end, 'rows': reports.summary(start, end),
                         'online': reports.online()})


class UserDetailView(APIView):
    permission_classes = [IsAuthenticated, IsDirector]

    def get(self, request, user_id):
        start, end = date_range(request)
        try:
            user = reports.tracked_users().get(pk=user_id)
        except User.DoesNotExist:
            raise ValidationError({'user': 'No such person in screen time.'})
        return Response({'date_from': start, 'date_to': end, **reports.user_detail(user, start, end)})


class MarketingView(APIView):
    permission_classes = [IsAuthenticated, IsDirector]

    def get(self, request):
        start, end = date_range(request)
        return Response({'date_from': start, 'date_to': end, 'metrics': [
            {'key': key, 'label': label} for key, label in reports.METRICS],
            'rows': reports.marketing_activity(start, end)})


class ExcelView(APIView):
    permission_classes = [IsAuthenticated, IsDirector]

    def get(self, request):
        start, end = date_range(request)
        response = HttpResponse(content_type=XLSX)
        response['Content-Disposition'] = f'attachment; filename="{excel_filename(start, end)}"'
        generate_usage_xlsx(response, start, end, reports.summary(start, end), reports.marketing_activity(start, end))
        return response
