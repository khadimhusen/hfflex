import re
from datetime import date as date_type, datetime, timedelta

from django.db.models import Q
from django.http import HttpResponse
from rest_framework import mixins, status as http, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from employee.models import Worker

from . import actions, pdfs, services, shifts
from .actions import MAX_ROWS
from .api_serializers import (
    AttendanceDaySerializer, DayWriteSerializer, PunchCreateSerializer, PunchLogSerializer, hours_text,
)
from .exports import excel_filename, generate_month_xlsx
from .filters import DayFilter, PunchFilter
from .models import AttendanceDay, PunchLog, ShiftAssignment
from .permissions import IsAttendanceUser

XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def _date_param(request, name='date'):
    value = request.query_params.get(name) or request.data.get(name)
    try:
        return datetime.strptime(str(value), '%Y-%m-%d').date()
    except ValueError:
        raise ValidationError({name: 'Give the date as YYYY-MM-DD.'})


def _month_param(request):
    value = request.query_params.get('month') or ''
    match = re.fullmatch(r'(\d{4})-(\d{1,2})', value)
    if not match or not 1 <= int(match.group(2)) <= 12:
        raise ValidationError({'month': 'Give the month as YYYY-MM.'})
    return int(match.group(1)), int(match.group(2))


def _pdf(request, report):
    """A report from attendance.pdfs as a PDF download."""
    response = HttpResponse(pdfs.render(report, request.user), content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{report["filename"]}"'
    return response


def _worker_param(request, required=True):
    value = request.query_params.get('worker') or ''
    if not value and not required:
        return None
    try:
        return Worker.objects.get(pk=int(value))
    except (ValueError, Worker.DoesNotExist):
        raise ValidationError({'worker': 'Choose a worker.'})


def _convert(error):
    return ValidationError({error.field: str(error)})


class PunchLogViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                      mixins.DestroyModelMixin, viewsets.GenericViewSet):
    """The raw punches. Entered by hand, imported, or (later) synced from eTimeOffice."""
    permission_classes = [IsAttendanceUser]
    queryset = PunchLog.objects.select_related('worker', 'created_by')
    serializer_class = PunchLogSerializer
    filterset_class = PunchFilter

    def list(self, request, *args, **kwargs):
        page = self.paginate_queryset(self.filter_queryset(self.get_queryset()))
        items = list(page if page is not None else self.filter_queryset(self.get_queryset()))
        context = {**self.get_serializer_context(), 'roles': services.classify_punches(items)}
        data = self.get_serializer(items, many=True, context=context).data
        return self.get_paginated_response(data) if page is not None else Response(data)

    def create(self, request, *args, **kwargs):
        form = PunchCreateSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        try:
            punch = actions.add_manual_punch(values['worker'], values['punched_at'], values['note'], request.user)
        except services.AttendanceError as error:
            raise _convert(error)
        return Response(PunchLogSerializer(punch).data, status=http.HTTP_201_CREATED)

    def perform_destroy(self, instance):
        """"Deleting" a punch leaves it out of the calculation only. It stays in the log, greyed out, so it
        can be brought back, and a sync that fetches it again finds it there and does not add it back. The
        person's days are worked out again from that day onwards."""
        services.change_punch(instance, self.request.user, ignored=True)

    @action(detail=True, methods=['post'])
    def restore(self, request, pk=None):
        """Bring a deleted punch back into the calculation."""
        punch = self.get_object()
        services.change_punch(punch, request.user, ignored=False)
        return Response(PunchLogSerializer(punch, context=self._roles_context([punch])).data)

    @action(detail=True, methods=['post'], url_path='set-role')
    def set_role(self, request, pk=None):
        """Say what a punch counts as: {"role": "in" | "out" | "break_on" | "break_off" | "other"}, or ""
        to let the day decide. The person's days are worked out again from that day onwards."""
        punch = self.get_object()
        role = request.data.get('role')
        if not isinstance(role, str):
            raise ValidationError({'role': 'Choose In, Out, Break On, Break Off or Undefined.'})
        try:
            services.change_punch(punch, request.user, role=role)
        except services.AttendanceError as error:
            raise ValidationError({'role': str(error)})
        return Response(PunchLogSerializer(punch, context=self._roles_context([punch])).data)

    def _roles_context(self, punches):
        return {**self.get_serializer_context(), 'roles': services.classify_punches(punches)}

    @action(detail=False, methods=['post'])
    def bulk(self, request):
        """{"source": "etimeoffice", "rows": [{"emp_code": "37", "punched_at": "2026-11-20T08:01:00"}, ...]}"""
        rows = request.data.get('rows')
        if not isinstance(rows, list) or not rows:
            raise ValidationError({'rows': 'Send a list of punches.'})
        if len(rows) > MAX_ROWS:
            raise ValidationError({'rows': f'At most {MAX_ROWS} punches at a time.'})
        source = request.data.get('source') or 'file'
        if source not in dict(PunchLog.SOURCES):
            raise ValidationError({'source': 'Unknown source.'})
        return Response(services.record_punches(rows, source=source, user=request.user))

    @action(detail=False, methods=['post'], url_path='fetch-now')
    def fetch_now(self, request):
        """{"date_from": "YYYY-MM-DD", "date_to": "YYYY-MM-DD"}, both optional (see actions.fetch_now)."""
        first = _date_param(request, 'date_from') if request.data.get('date_from') else None
        last = _date_param(request, 'date_to') if request.data.get('date_to') else None
        try:
            return Response(actions.fetch_now(first, last))
        except services.AttendanceError as error:
            raise _convert(error)

    @action(detail=False, methods=['post'], url_path='import-csv')
    def import_csv(self, request):
        """A CSV upload in "file" (see actions.import_csv for the columns)."""
        try:
            return Response(actions.import_csv(request.FILES.get('file'), request.user))
        except services.AttendanceError as error:
            raise _convert(error)

    @action(detail=False, methods=['get'])
    def pdf(self, request):
        """The punch log as a PDF, with the same filters as the list."""
        queryset = self.filter_queryset(self.get_queryset())
        params = request.query_params
        filters = {'Search': params.get('search'), 'From': params.get('date_from'), 'To': params.get('date_to'),
                   'Source': dict(PunchLog.SOURCES).get(params.get('source')),
                   'Codes': 'only unknown codes' if params.get('unmatched') in ('true', '1') else None,
                   'Deleted punches': 'hidden' if params.get('ignored') in ('false', '0') else None}
        report = pdfs.punch_report(queryset, filters)
        span = '_'.join(value for value in (params.get('date_from'), params.get('date_to'))
                        if value and re.fullmatch(r'[0-9-]+', value))
        if span:
            report['filename'] = f'punch_log_{span}.pdf'
        return _pdf(request, report)

    @action(detail=False, methods=['get'])
    def unmatched(self, request):
        """Codes that punched but are nobody's yet."""
        return Response(services.unmatched_codes())

    @action(detail=False, methods=['post'], url_path='assign-code')
    def assign_code(self, request):
        """Give a worker a code that punched with nobody owning it: {"emp_code": "1118", "worker": 12,
        "replace": false}. Their punches are attached and their days built."""
        try:
            worker = Worker.objects.get(pk=int(request.data.get('worker', '')))
        except (ValueError, TypeError, Worker.DoesNotExist):
            raise ValidationError({'worker': 'Choose a worker.'})
        try:
            result = services.assign_code(request.data.get('emp_code'), worker, bool(request.data.get('replace')))
        except services.AttendanceError as error:
            raise ValidationError({'detail': str(error)})
        return Response({**result, 'worker': worker.pk, 'emp_code': worker.emp_code})

    @action(detail=False, methods=['post'])
    def relink(self, request):
        return Response(services.relink_punches())


class AttendanceDayViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                           mixins.UpdateModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet):
    """One row per worker per day. Creating or changing one is a person's decision (it stays);
    deleting one hands the day back to the punches."""
    permission_classes = [IsAttendanceUser]
    queryset = AttendanceDay.objects.select_related('worker', 'edited_by')
    serializer_class = AttendanceDaySerializer
    filterset_class = DayFilter
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']

    def _save(self, request, data):
        form = DayWriteSerializer(data=data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        strip = lambda v: v.replace(tzinfo=None, microsecond=0) if v else None
        try:
            return services.set_day(values['worker'], values['date'], values['status'], request.user,
                                    in_time=strip(values['in_time']), out_time=strip(values['out_time']),
                                    shift=values['shift'], remarks=values['remarks'])
        except services.AttendanceError as error:
            raise _convert(error)

    def create(self, request, *args, **kwargs):
        row = self._save(request, request.data)
        return Response(AttendanceDaySerializer(row).data, status=http.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        row = self.get_object()
        current = {'worker': row.worker_id, 'date': row.date, 'status': row.status, 'shift': row.shift,
                   'in_time': row.in_time, 'out_time': row.out_time, 'remarks': row.remarks}
        incoming = request.data.dict() if hasattr(request.data, 'dict') else dict(request.data)
        row = self._save(request, {**current, **incoming})
        return Response(AttendanceDaySerializer(row).data)

    def update(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def perform_destroy(self, instance):
        services.clear_manual(instance)

    @action(detail=False, methods=['get'])
    def roster(self, request):
        """Everyone who should be at work on a date, with their row (or none yet)."""
        day = _date_param(request)
        rows = services.roster(day)
        counts = {'not_marked': 0}
        entries = []
        for worker, row in rows:
            if row is None:
                counts['not_marked'] += 1
            else:
                counts[row.status] = counts.get(row.status, 0) + 1
            entries.append({'worker': worker.pk, 'worker_name': worker.worker_name, 'emp_code': worker.emp_code or '',
                            'day': AttendanceDaySerializer(row).data if row else None})
        return Response({'date': day.isoformat(), 'total': len(rows), 'counts': counts, 'rows': entries})

    @action(detail=False, methods=['post'], url_path='mark-absent')
    def mark_absent(self, request):
        day = _date_param(request)
        if day > date_type.today():
            raise ValidationError({'date': 'That day has not happened yet.'})
        return Response({'marked_absent': services.mark_absent(day, request.user)})

    @action(detail=False, methods=['post'])
    def rebuild(self, request):
        """Work the days out again from the punches (after a rule change or a late import)."""
        start, end = _date_param(request, 'date_from'), _date_param(request, 'date_to')
        if end < start or (end - start).days > 92:
            raise ValidationError({'date_to': 'Give a range of up to three months.'})
        return Response({'rows_changed': services.rebuild_range(start, end)})

    def _month_rows(self, request):
        year, month = _month_param(request)
        return year, month, services.month_sheet(year, month)

    @action(detail=False, methods=['get'])
    def month(self, request):
        """The month grid: a status for every worker and day, and each worker's totals."""
        year, month, sheet = self._month_rows(request)
        first, last = services.month_range(year, month)
        # every punch of each worker's days (the "?" of a day shows them all), keyed by day of the month
        logs_by_worker = {entry['worker'].pk: {d.day: ps for d, ps in
                                               services.punches_by_session_day(entry['worker'], first, last).items()}
                          for entry in sheet if entry['days']}
        return Response({
            'month': f'{year}-{month:02d}', 'days_in_month': last.day,
            'rows': [{
                'worker': entry['worker'].pk, 'worker_name': entry['worker'].worker_name,
                'emp_code': entry['worker'].emp_code or '',
                'days': {str(d): {'id': r.id, 'status': r.status, 'worked_minutes': r.worked_minutes,
                                  'is_manual': r.is_manual,
                                  'punches': [p.punched_at.isoformat() for p in logs_by_worker.get(entry['worker'].pk, {}).get(d, [])]}
                         for d, r in entry['days'].items()},
                'counts': entry['counts'], 'worked_text': hours_text(entry['worked_minutes']),
                'overtime_text': hours_text(entry['overtime_minutes']), 'paid_days': entry['paid_days'],
            } for entry in sheet],
        })

    @action(detail=False, methods=['get'])
    def people(self, request):
        """Who can be looked up person by person: everyone active, and anyone who has days on record
        (so a worker who has left can still be opened for a past month)."""
        workers = Worker.objects.filter(Q(is_active=True) | Q(attendance_days__isnull=False)).distinct()             .order_by('worker_name')
        return Response([{'id': w.pk, 'name': w.worker_name, 'emp_code': w.emp_code or '', 'is_active': w.is_active,
                          'default_shift': w.default_shift} for w in workers])

    @action(detail=False, methods=['get'], url_path='shift-types')
    def shift_types(self, request):
        """The shifts, for the screens' dropdowns and names: every one, with whether it is still in use."""
        catalogue = shifts.load()
        return Response([{'code': s.key, 'label': s.label, 'text': shifts.text(s), 'minutes': s.minutes,
                          'start': f'{s.start_hour:02d}:{s.start_minute:02d}', 'active': s.active}
                         for s in catalogue.shifts])

    @action(detail=False, methods=['get'], url_path='shifts-on')
    def shifts_on(self, request):
        """The shift of everyone employed on a day: ?date=YYYY-MM-DD, and why (see services.shifts_on)."""
        day = _date_param(request)
        rows = []
        for r in services.shifts_on(day):
            entry = r['entry']
            rows.append({'worker': r['worker'].pk, 'worker_name': r['worker'].worker_name,
                         'emp_code': r['worker'].emp_code or '', 'shift': r['shift'], 'source': r['source'],
                         'usual': r['usual'],
                         'entry': {'id': entry.pk, 'from_date': entry.from_date.isoformat(),
                                   'to_date': entry.to_date.isoformat()} if entry else None})
        return Response({'date': day.isoformat(), 'rows': rows})

    @action(detail=False, methods=['get'], url_path='shift-ranges')
    def shift_ranges(self, request):
        """The date ranges shifts were given for, newest first: optionally ?worker=<id>."""
        entries = ShiftAssignment.objects.select_related('worker')
        if request.query_params.get('worker'):
            entries = entries.filter(worker_id=request.query_params['worker'])
        return Response([{'id': e.pk, 'worker': e.worker_id, 'worker_name': e.worker.worker_name,
                          'emp_code': e.worker.emp_code or '', 'from_date': e.from_date.isoformat(),
                          'to_date': e.to_date.isoformat(), 'shift': e.shift} for e in entries[:500]])

    @staticmethod
    def _assign_workers(request):
        ids = request.data.get('workers')
        if not isinstance(ids, list) or not ids:
            raise ValidationError({'workers': 'Choose at least one worker.'})
        try:
            workers = list(Worker.objects.filter(pk__in=[int(i) for i in ids]))
        except (TypeError, ValueError):
            raise ValidationError({'workers': 'Choose workers from the list.'})
        if len(workers) != len({int(i) for i in ids}):
            raise ValidationError({'workers': 'One of those workers does not exist.'})
        return workers

    @action(detail=False, methods=['post'], url_path='shift-overlaps')
    def shift_overlaps(self, request):
        """Before giving a shift: which entries of those workers it would replace or cut back
        ({workers, from_date, to_date}), and what each would keep."""
        workers = self._assign_workers(request)
        try:
            found = services.shift_conflicts(workers, _date_param(request, 'from_date'), _date_param(request, 'to_date'))
        except services.AttendanceError as error:
            raise ValidationError({'detail': str(error)})
        return Response({'overlaps': [{
            'id': c['entry'].pk, 'worker': c['entry'].worker_id, 'worker_name': c['entry'].worker.worker_name,
            'emp_code': c['entry'].worker.emp_code or '', 'from_date': c['entry'].from_date.isoformat(),
            'to_date': c['entry'].to_date.isoformat(), 'shift': c['entry'].shift,
            'kept': [{'from_date': a.isoformat(), 'to_date': b.isoformat()} for a, b in c['kept']],
        } for c in found]})

    @action(detail=False, methods=['post'], url_path='assign-shift')
    def assign_shift(self, request):
        """Give workers a shift from one date to another: {workers: [ids], from_date, to_date, shift}."""
        workers = self._assign_workers(request)
        try:
            changed = services.assign_shift(workers, _date_param(request, 'from_date'), _date_param(request, 'to_date'),
                                            request.data.get('shift') or '', request.user)
        except services.AttendanceError as error:
            raise ValidationError({'detail': str(error)})
        return Response({'assigned': len(workers), 'rows_changed': changed})

    @action(detail=False, methods=['post'], url_path='remove-shift-range')
    def remove_shift_range(self, request):
        """Take one entry away: {id}. Its days fall back to the entry before them."""
        try:
            entry = ShiftAssignment.objects.select_related('worker').get(pk=int(request.data.get('id', '')))
        except (ValueError, TypeError, ShiftAssignment.DoesNotExist):
            raise ValidationError({'id': 'That entry does not exist.'})
        return Response({'rows_changed': services.remove_assignment(entry)})

    @action(detail=False, methods=['post'], url_path='set-shift')
    def set_shift(self, request):
        """Set the shift a worker normally works: {worker, shift} (see services.set_usual_shift)."""
        try:
            worker = Worker.objects.get(pk=int(request.data.get('worker', '')))
        except (ValueError, TypeError, Worker.DoesNotExist):
            raise ValidationError({'worker': 'Choose a worker.'})
        try:
            changed = services.set_usual_shift(worker, request.data.get('shift') or '')
        except services.AttendanceError as error:
            raise _convert(error)
        return Response({'worker': worker.pk, 'default_shift': worker.default_shift, 'rows_changed': changed})

    @action(detail=False, methods=['get'])
    def person(self, request):
        """One worker's month, every day of it, with the totals: ?worker=<id>&month=YYYY-MM."""
        try:
            worker = Worker.objects.get(pk=int(request.query_params.get('worker', '')))
        except (ValueError, Worker.DoesNotExist):
            raise ValidationError({'worker': 'Choose a worker.'})
        year, month = _month_param(request)
        data = services.person_month(worker, year, month)
        return Response({
            'worker': {'id': worker.pk, 'name': worker.worker_name, 'emp_code': worker.emp_code or '',
                       'is_active': worker.is_active, 'default_shift': worker.default_shift},
            'month': f'{year}-{month:02d}',
            'counts': data['counts'], 'not_marked': data['not_marked'], 'paid_days': data['paid_days'],
            'worked_text': hours_text(data['worked_minutes']), 'overtime_text': hours_text(data['overtime_minutes']),
            'days': [{'date': d['date'].isoformat(), 'weekday': d['date'].strftime('%a'), 'employed': d['employed'],
                      'holiday': d['holiday'], 'day': AttendanceDaySerializer(d['row']).data if d['row'] else None,
                      'punches': [{'id': p.pk, 'punched_at': p.punched_at.isoformat(), 'source': p.source,
                                   'device': p.device, 'note': p.note} for p in d['punches']]}
                     for d in data['days']],
        })

    @action(detail=False, methods=['get'], url_path='daily-pdf')
    def daily_pdf(self, request):
        """The daily sheet: ?date=YYYY-MM-DD&status=&q="""
        return _pdf(request, pdfs.daily_report(_date_param(request), request.query_params.get('status', ''),
                                               request.query_params.get('q', '')))

    @action(detail=False, methods=['get'], url_path='month-pdf')
    def month_pdf(self, request):
        """The month sheet grid: ?month=YYYY-MM&q="""
        year, month = _month_param(request)
        return _pdf(request, pdfs.month_report(year, month, request.query_params.get('q', '')))

    @action(detail=False, methods=['get'], url_path='person-pdf')
    def person_pdf(self, request):
        """One worker's month, days and punch log: ?worker=<id>&month=YYYY-MM&show=<status>"""
        year, month = _month_param(request)
        return _pdf(request, pdfs.person_report(_worker_param(request), year, month,
                                                request.query_params.get('show', '')))

    @action(detail=False, methods=['get'], url_path='shifts-pdf')
    def shifts_pdf(self, request):
        """The shift roster: ?date=YYYY-MM-DD&q= for who is on what that day, or ?tab=all&worker= for
        every range given."""
        if request.query_params.get('tab') == 'all':
            return _pdf(request, pdfs.assignments_report(_worker_param(request, required=False)))
        return _pdf(request, pdfs.roster_report(_date_param(request), request.query_params.get('q', '')))

    @action(detail=False, methods=['get'], url_path='month-excel')
    def month_excel(self, request):
        year, month, sheet = self._month_rows(request)
        response = HttpResponse(content_type=XLSX)
        response['Content-Disposition'] = f'attachment; filename="{excel_filename(year, month)}"'
        generate_month_xlsx(response, year, month, sheet)
        return response
