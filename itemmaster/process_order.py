"""The order processes are shown in, wherever a job's or an item's processes are listed."""
from django.db.models import Case, IntegerField, Value, When

PROCESS_ORDER = ['Printing', 'Lamination', 'Doctoring', 'Slitting', 'Pouching', 'REPACKING']


def process_rank(path='process__process'):
    """A sort key: the process's place in PROCESS_ORDER (anything not listed goes last)."""
    return Case(*[When(**{f'{path}__iexact': name}, then=Value(place)) for place, name in enumerate(PROCESS_ORDER)],
                default=Value(len(PROCESS_ORDER)), output_field=IntegerField())


def in_process_order(queryset, *first):
    """Job processes or item processes in process order, 2 ply before 3 ply.
    `first` are columns to group by before that (e.g. 'job_id' when listing many jobs)."""
    return queryset.order_by(*first, process_rank(), 'process_count', 'id')
