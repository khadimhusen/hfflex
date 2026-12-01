"""Screen time and marketing activity as an Excel file (real numbers, so it can be sorted and filtered)."""
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .reports import METRICS


def excel_filename(start, end):
    return f'screen_time_{start:%Y%m%d}_{end:%Y%m%d}.xlsx'


def _header(sheet, row, labels, widths):
    for column, label in enumerate(labels, start=1):
        cell = sheet.cell(row=row, column=column, value=label)
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='343A40')
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        sheet.column_dimensions[get_column_letter(column)].width = widths[column - 1]


def _title(sheet, text, start, end):
    sheet['A1'] = text
    sheet['A1'].font = Font(bold=True, size=14)
    sheet['A2'] = f'{start:%d/%m/%Y} to {end:%d/%m/%Y}.   Generated {datetime.now():%d/%m/%Y %H:%M}'
    sheet['A2'].font = Font(color='808080', size=9)


def _hours(seconds):
    return round(seconds / 3600, 2)


def generate_usage_xlsx(response, start, end, summary_rows, marketing_rows):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Screen time'
    _title(sheet, 'Screen time: active time on the site', start, end)
    _header(sheet, 4, ['Name', 'Username', 'Total hours', 'Active days', 'Avg hours per active day',
                       'First seen', 'Last seen', 'Most used module'], [26, 16, 12, 11, 14, 18, 18, 22])
    for number, row in enumerate(summary_rows, start=5):
        sheet.cell(row=number, column=1, value=row['name'])
        sheet.cell(row=number, column=2, value=row['username'])
        sheet.cell(row=number, column=3, value=_hours(row['total_seconds']))
        sheet.cell(row=number, column=4, value=row['active_days'])
        sheet.cell(row=number, column=5, value=_hours(row['average_seconds']))
        for column, key in ((6, 'first_seen'), (7, 'last_seen')):
            cell = sheet.cell(row=number, column=column, value=row[key])
            cell.number_format = 'dd/mm/yyyy hh:mm'
        sheet.cell(row=number, column=8, value=row['top_module'])
    sheet.freeze_panes = 'A5'

    marketing = workbook.create_sheet('Marketing activity')
    _title(marketing, 'Marketing: time on the site and work done in the CRM', start, end)
    labels = ['Name', 'Username', 'Total hours', 'Active days'] + [label for _, label in METRICS] + ['All actions']
    _header(marketing, 4, labels, [26, 16, 12, 11] + [13] * len(METRICS) + [12])
    for number, row in enumerate(marketing_rows, start=5):
        values = [row['name'], row['username'], _hours(row['total_seconds']), row['active_days']]
        values += [row[key] for key, _ in METRICS] + [row['total_actions']]
        for column, value in enumerate(values, start=1):
            marketing.cell(row=number, column=column, value=value)
    marketing.freeze_panes = 'A5'
    workbook.save(response)
