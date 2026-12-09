"""The attendance screens as PDF files, on the company letterhead: Daily, Month Sheet, Person,
Shift Roster and Punch Log. Each *_report() builds what the matching screen shows (with the same
filters); render() draws a report. Landscape A4."""
import calendar
import io
from datetime import datetime
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from company.letterhead import letterhead
from meetings.pdf_shaping import ShapedParagraph, needs_shaping
from meetings.pdfs import logo_path

from . import services, shifts
from .api_serializers import hours_text
from .exports import FILL, LETTER, TOTALS
from .models import AttendanceDay, PunchLog, ShiftAssignment

PAGE = landscape(A4)
MARGIN = 10 * mm
HEADER_RULE_FROM_TOP = 27 * mm
WIDTH = PAGE[0] - 2 * MARGIN                 # 277 mm
PUNCH_LIMIT = 5000                           # a log longer than this is cut, and the PDF says so
SEP = '  ·  '                             # between the facts on a header line
FRAME_PADDING = 6                            # points the page frame pads inside the margins

CELL = ParagraphStyle('cell', fontName='Helvetica', fontSize=8, leading=10)
HEAD = ParagraphStyle('head', parent=CELL, fontName='Helvetica-Bold', textColor=colors.white)
TITLE = ParagraphStyle('title', parent=CELL, fontSize=13, leading=16, fontName='Helvetica-Bold')
NOTE = ParagraphStyle('note', parent=CELL, fontSize=8.5, leading=11, textColor=colors.HexColor('#444444'))
HEADING = ParagraphStyle('heading', parent=CELL, fontName='Helvetica-Bold', fontSize=10, spaceBefore=8, spaceAfter=3)


def _date(day):
    return day.strftime('%d/%m/%Y')


def _typed_date(value):
    """A date as it arrives from a filter ('2026-11-27'), written the way the screens write it."""
    try:
        return _date(datetime.strptime(str(value), '%Y-%m-%d'))
    except ValueError:
        return value


def _clock(value, day=None):
    """'08:00', with the date added when it is not the row's own day (a night shift's out)."""
    if not value:
        return ''
    if day is not None and value.date() != day:
        return value.strftime('%H:%M (%d/%m)')
    return value.strftime('%H:%M')


def _matches(worker, search):
    needle = (search or '').strip().lower()
    return not needle or needle in f'{worker.worker_name} {worker.emp_code or ""}'.lower()


def _join(*parts):
    """The facts of a header line, with a dot between the ones that are there."""
    return SEP.join(part for part in parts if part)


def _filters(**given):
    """'Search: ravi · Status: Absent' from the filters that are set."""
    return SEP.join(f'{label}: {value}' for label, value in given.items() if value)


# ---- the reports: what each screen shows ------------------------------------------------

def daily_report(day, status='', search=''):
    rows = services.roster(day)
    counts = {}
    for _, row in rows:
        key = row.status if row else 'not_marked'
        counts[key] = counts.get(key, 0) + 1
    labels = AttendanceDay.STATUSES + [('not_marked', 'Not marked')]
    body = []
    for worker, row in rows:
        key = row.status if row else 'not_marked'
        if not _matches(worker, search) or (status and key != status):
            continue
        body.append([worker.emp_code or '', worker.worker_name, row.get_status_display() if row else 'Not marked',
                     row.shift if row else '', _clock(row.in_time, day) if row else '',
                     _clock(row.break_start, day) if row else '', _clock(row.break_end, day) if row else '',
                     hours_text(row.break_minutes) if row else '', _clock(row.out_time, day) if row else '',
                     hours_text(row.worked_minutes) if row else '', hours_text(row.overtime_minutes) if row else '',
                     row.remarks if row else ''])
    return {
        'title': f'Daily Attendance - {day.strftime("%A")}, {_date(day)}', 'filename': f'attendance_daily_{day.isoformat()}.pdf',
        'lines': [SEP.join(f'{label}: {counts.get(key, 0)}' for key, label in labels),
                  _join(_filters(Status=dict(labels).get(status), Search=search), f'Showing {len(body)} of {len(rows)}')],
        'sections': [{'header': ['Code', 'Worker', 'Status', 'Shift', 'In', 'Break On', 'Break Off', 'Break Time', 'Out',
                                 'Hours', 'OT', 'Remarks'],
                      'widths': [14, 48, 23, 15, 20, 20, 20, 17, 22, 14, 12, 52], 'rows': body,
                      'empty': 'No workers match.'}],
    }


def month_report(year, month, search=''):
    last = calendar.monthrange(year, month)[1]
    sheet = [entry for entry in services.month_sheet(year, month) if _matches(entry['worker'], search)]
    header = ['Code', 'Worker'] + [str(d) for d in range(1, last + 1)] + [LETTER[key] for key, _ in TOTALS] \
        + ['Hours', 'OT', 'Paid']
    body, paint = [], []
    for number, entry in enumerate(sheet, start=1):                       # row 0 is the header
        worker = entry['worker']
        line = [worker.emp_code or '', worker.worker_name]
        for d in range(1, last + 1):
            row = entry['days'].get(d)
            line.append(LETTER[row.status] if row else '')
            if row:
                paint.append(('BACKGROUND', (1 + d, number), (1 + d, number), colors.HexColor('#' + FILL[row.status])))
        line += [str(entry['counts'].get(key, '') or '') for key, _ in TOTALS]
        line += [hours_text(entry['worked_minutes']), hours_text(entry['overtime_minutes']), f'{entry["paid_days"]:g}']
        body.append(line)
    widths = [10, 36] + [4.9] * last + [5.2] * len(TOTALS) + [12, 11, 9]
    return {
        'title': f'Month Sheet - {calendar.month_name[month]} {year}', 'filename': f'attendance_month_{year}-{month:02d}.pdf',
        'lines': [SEP.join(f'{LETTER[key]} = {label}' for key, label in AttendanceDay.STATUSES),
                  _join('Paid = Present + Paid Leave + Weekly Off + Holiday, and half a day for each Half Day.',
                        _filters(Search=search))],
        'sections': [{'header': header, 'widths': widths, 'rows': body, 'plain': True, 'font': 5.8,
                      'centre_from': 2, 'paint': paint, 'empty': 'Nothing recorded for this month.'}],
    }


def person_report(worker, year, month, show=''):
    data = services.person_month(worker, year, month)
    today = datetime.now().date()
    labels = dict(AttendanceDay.STATUSES + [('not_marked', 'Not marked')])
    body, log = [], []
    for entry in data['days']:
        day, row = entry['date'], entry['row']
        if row:
            key = row.status
        elif not entry['employed']:
            key = 'not_employed'
        elif entry['holiday']:
            key = 'holiday'
        else:
            key = 'not_marked' if day <= today else 'future'
        log.extend(entry['punches'])
        if show and key != show:
            continue
        if row:
            line = [row.get_status_display(), row.shift, _clock(row.in_time, day), _clock(row.break_start, day),
                    _clock(row.break_end, day), hours_text(row.break_minutes), _clock(row.out_time, day),
                    hours_text(row.worked_minutes), hours_text(row.overtime_minutes)]
            remark = row.remarks
        else:
            line = ['Holiday' if key == 'holiday' else 'Not marked' if key == 'not_marked' else ''] + [''] * 8
            remark = f'Holiday: {entry["holiday"]}' if key == 'holiday' else 'Not employed' if key == 'not_employed' else ''
        body.append([day.strftime('%d/%m'), day.strftime('%a')] + line
                    + [str(len(entry['punches']) or ''), remark])
    counts = {**data['counts'], 'not_marked': data['not_marked']}
    roles = services.classify_punches(log)
    punches = [[_date(p.punched_at), p.punched_at.strftime('%a'), p.punched_at.strftime('%H:%M'),
                roles.get(p.pk, {}).get('role_display', ''), p.get_source_display(), p.device, p.note] for p in log]
    name = f'{worker.worker_name}' + (f' ({worker.emp_code})' if worker.emp_code else '')
    return {
        'title': f'{name} - {calendar.month_name[month]} {year}',
        'filename': f'attendance_{(worker.emp_code or str(worker.pk))}_{year}-{month:02d}.pdf',
        'lines': [SEP.join(f'{label}: {counts.get(key, 0)}' for key, label in labels.items()),
                  _join(f'Hours {hours_text(data["worked_minutes"]) or "0:00"}',
                        f'Overtime {hours_text(data["overtime_minutes"]) or "0:00"}', f'Paid days {data["paid_days"]:g}',
                        _filters(**{'Showing only': labels.get(show)}))],
        'sections': [
            {'header': ['Date', 'Day', 'Status', 'Shift', 'In', 'Break On', 'Break Off', 'Break Time', 'Out',
                        'Work Hours', 'OT', 'Punches', 'Remark'],
             'widths': [13, 10, 22, 15, 22, 20, 20, 17, 22, 17, 12, 14, 73], 'rows': body, 'empty': 'No days match.'},
            {'heading': 'Punch log', 'header': ['Date', 'Day', 'Time', 'Related', 'Source', 'Device', 'Note'],
             'widths': [24, 14, 16, 26, 40, 30, 127], 'rows': punches, 'empty': 'No punches recorded in this month.'},
        ],
    }


def roster_report(day, search=''):
    """Who is on which shift on a date."""
    rows = [r for r in services.shifts_on(day) if _matches(r['worker'], search)]
    body = []
    for r in rows:
        entry = r['entry']
        if r['source'] == 'range':
            why = f'Assigned {_date(entry.from_date)} to {_date(entry.to_date)}'
        elif r['source'] == 'carried':
            why = f'Last assigned {_date(entry.from_date)} to {_date(entry.to_date)}'
        elif r['source'] == 'usual':
            why = 'Usual shift'
        else:
            why = 'Not set'
        body.append([r['worker'].emp_code or '', r['worker'].worker_name, r['shift'] or '-', why])
    counts = [(shift.key, sum(1 for r in rows if r['shift'] == shift.key)) for shift in shifts.load().shifts]
    counts.append(('No shift', sum(1 for r in rows if not r['shift'])))
    return {
        'title': f'Shift Roster - {day.strftime("%A")}, {_date(day)}', 'filename': f'shift_roster_{day.isoformat()}.pdf',
        'lines': [SEP.join(f'{label}: {count}' for label, count in counts if count), _filters(Search=search)],
        'sections': [{'header': ['Code', 'Worker', 'Shift', 'Why'], 'widths': [25, 100, 40, 112], 'rows': body,
                      'empty': 'No workers.'}],
    }


def assignments_report(worker=None):
    """Every shift that was given for a range of dates."""
    entries = ShiftAssignment.objects.select_related('worker')
    if worker:
        entries = entries.filter(worker=worker)
    names = shifts.names()
    body = [[e.worker.emp_code or '', e.worker.worker_name, _date(e.from_date), _date(e.to_date),
             names.get(e.shift, e.shift)] for e in entries]
    return {
        'title': 'Shift Assignments' + (f' - {worker.worker_name}' if worker else ''), 'filename': 'shift_assignments.pdf',
        'lines': [f'{len(body)} entr{"y" if len(body) == 1 else "ies"}, newest first.'],
        'sections': [{'header': ['Code', 'Worker', 'From', 'To', 'Shift'], 'widths': [25, 100, 35, 35, 82], 'rows': body,
                      'empty': 'No shifts given yet.'}],
    }


def punch_report(queryset, filters):
    """The punch log: queryset already filtered, filters = {label: value} to print."""
    total = queryset.count()
    punches = list(queryset.select_related('worker', 'created_by')[:PUNCH_LIMIT])
    roles = services.classify_punches(punches)
    body = []
    for p in punches:
        kind = roles.get(p.pk, {})
        note = ' - '.join(part for part in (p.device and f'machine {p.device}', p.note) if part)
        source = p.get_source_display()
        if p.created_by:
            source += f' ({p.created_by.get_full_name().strip() or p.created_by.username})'
        body.append([p.punched_at.strftime('%d/%m/%Y %H:%M'), p.emp_code,
                     p.worker.worker_name if p.worker else 'Unknown code', kind.get('shift', ''),
                     kind.get('role_display', ''), source, note])
    filters = {label: _typed_date(value) if label in ('From', 'To') and value else value
               for label, value in filters.items()}
    count = f'{total} punch{"" if total == 1 else "es"}, newest first.'
    if total > PUNCH_LIMIT:
        count = f'Only the newest {PUNCH_LIMIT} of {total} punches are printed: narrow the dates to get them all.'
    return {
        'title': 'Punch Log', 'filename': 'punch_log.pdf', 'lines': [count, _filters(**filters)],
        'sections': [{'header': ['Punched at', 'Code', 'Worker', 'Shift', 'Related', 'Source', 'Note'],
                      'widths': [33, 16, 62, 18, 25, 52, 71], 'rows': body, 'empty': 'No punches found.'}],
    }


# ---- drawing -----------------------------------------------------------------------------

def _cell(value, style):
    text = str(value if value is not None else '')
    if needs_shaping(text):
        return ShapedParagraph.from_text(text, style)
    return Paragraph(escape(text), style)


def _table(section):
    widths = [w * mm for w in section['widths']]
    size = section.get('font')
    cell = ParagraphStyle('c', parent=CELL, fontSize=size, leading=size * 1.2) if size else CELL
    head = ParagraphStyle('h', parent=cell, fontName='Helvetica-Bold', textColor=colors.white)
    if section.get('plain'):                       # the month grid: short values drawn directly, names wrapped
        header = list(section['header'])
        rows = [[line[0], _cell(line[1], cell)] + line[2:] for line in section['rows']]
        data = [header] + rows
    else:
        data = [[_cell(label, head) for label in section['header']]] \
            + [[_cell(value, cell) for value in line] for line in section['rows']]
    if not section['rows']:
        data.append([_cell(section.get('empty', ''), cell)] + [''] * (len(widths) - 1))
    style = [
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#343a40')),
        ('GRID', (0, 0), (-1, -1), 0.3, colors.HexColor('#bbbbbb')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 2), ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
        ('LEFTPADDING', (0, 0), (-1, -1), 2), ('RIGHTPADDING', (0, 0), (-1, -1), 2),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f7f8f9')]),
    ]
    if section.get('plain'):
        style += [('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'), ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                  ('FONTSIZE', (0, 0), (-1, -1), size), ('LEADING', (0, 0), (-1, -1), size * 1.2),
                  ('ALIGN', (section['centre_from'], 0), (-1, -1), 'CENTER'),
                  ('LEFTPADDING', (2, 0), (-1, -1), 0), ('RIGHTPADDING', (2, 0), (-1, -1), 0)]
    if not section['rows']:
        style.append(('SPAN', (0, 1), (-1, 1)))
    style += section.get('paint', [])
    table = Table(data, colWidths=widths, repeatRows=1)
    table.setStyle(TableStyle(style))
    return table


def render(report, user=None):
    """The report as PDF bytes: letterhead and title on every page, 'Page x of y' and who printed it."""
    company = letterhead()
    logo = logo_path(company)
    printed = f'Printed {datetime.now().strftime("%d/%m/%Y %H:%M")}'
    if user is not None:
        printed += f' by {user.get_full_name().strip() or user.username}'

    class PagedCanvas(Canvas):
        """Knows how many pages there are by the time it draws their footers."""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._pages = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            for number, state in enumerate(self._pages, start=1):
                self.__dict__.update(state)
                self.setFont('Helvetica', 7.5)
                self.setFillColor(colors.HexColor('#777777'))
                self.drawString(MARGIN, 7 * mm, printed)
                self.drawRightString(PAGE[0] - MARGIN, 7 * mm, f'Page {number} of {len(self._pages)}')
                super().showPage()
            super().save()

    def letter_head(canvas, document):
        canvas.saveState()
        top = PAGE[1] - 8 * mm
        left = MARGIN
        if logo:
            try:
                canvas.drawImage(logo, MARGIN, top - 15 * mm, width=13 * mm, height=15 * mm, mask='auto',
                                 preserveAspectRatio=True)
                left = MARGIN + 17 * mm
            except Exception:                       # an unreadable logo is skipped, not fatal
                pass
        canvas.setFont('Helvetica-Bold', 12)
        canvas.drawString(left, top - 4 * mm, company.title_name)
        canvas.setFont('Helvetica', 7.5)
        y = top - 8.5 * mm
        for line in (company.address_line1, company.address_line2):
            if line:
                canvas.drawString(left, y, line)
                y -= 3.6 * mm
        canvas.setStrokeColor(colors.HexColor('#999999'))
        canvas.setLineWidth(0.6)
        canvas.line(MARGIN, PAGE[1] - HEADER_RULE_FROM_TOP, PAGE[0] - MARGIN, PAGE[1] - HEADER_RULE_FROM_TOP)
        canvas.restoreState()

    buffer = io.BytesIO()
    document = SimpleDocTemplate(buffer, pagesize=PAGE, leftMargin=MARGIN - FRAME_PADDING, rightMargin=MARGIN - FRAME_PADDING,
                                 topMargin=HEADER_RULE_FROM_TOP + 4 * mm, bottomMargin=13 * mm,
                                 title=report['title'], author=company.name)
    story = [_cell(report['title'], TITLE), Spacer(1, 1.5 * mm)]
    story += [_cell(line.strip(), NOTE) for line in report['lines'] if line.strip()]
    story.append(Spacer(1, 2.5 * mm))
    for section in report['sections']:
        if section.get('heading'):
            story.append(Paragraph(section['heading'], HEADING))
        story.append(_table(section))
    document.build(story, onFirstPage=letter_head, onLaterPages=letter_head, canvasmaker=PagedCanvas)
    return buffer.getvalue()
