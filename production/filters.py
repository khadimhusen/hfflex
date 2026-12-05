import django_filters
from .models import ProdReport, Stockdetail, DispatchRegister, Inward, JobQc


class ProdReportFilter(django_filters.FilterSet):
    created__gt = django_filters.DateFilter(label="From", field_name='created', lookup_expr='gte',
                                            input_formats=('%d/%m/%Y',))
    created__lt = django_filters.DateFilter(label="To", field_name='created', lookup_expr='lte',
                                            input_formats=('%d/%m/%Y',))

    # prodprocess__process is JobProcess.process, itself a FK to Process —
    # the frontend's status tabs filter by the process *name* (e.g.
    # "Printing"), so this needs to traverse one level further to Process's
    # own 'process' CharField rather than auto-generating a PK-based
    # ModelChoiceFilter (which rejected every tab click with "Select a
    # valid choice").
    prodprocess__process = django_filters.CharFilter(field_name='prodprocess__process__process', lookup_expr='exact')

    class Meta:
        model = ProdReport
        # 'prodprocess' added on top of the old app's own field list — lets
        # the API list reports for one specific JobProcess (the "Reports"
        # link on the job's Processes tab), same additive pattern as
        # order.JobFilter's 'joborder'.
        fields = ['prodprocess', 'prodprocess__status', 'machine', "checked","approved"]


class StockFilter(django_filters.FilterSet):
    film__gte = django_filters.NumberFilter(field_name='size', label='From size', lookup_expr='gte')
    film__lte = django_filters.NumberFilter(field_name='size', label='To size', lookup_expr='lte')
    mic__gte = django_filters.NumberFilter(field_name='micron', label='From mic', lookup_expr='gte')
    mic__lte = django_filters.NumberFilter(field_name='micron', label='To mic', lookup_expr='lte')
    balance = django_filters.RangeFilter()
    available= django_filters.RangeFilter()
    created__gt = django_filters.DateFilter(label="From Date", field_name='created', lookup_expr='gt',
                                            input_formats=('%d/%m/%Y',))
    created__lt = django_filters.DateFilter(label="To Date", field_name='created', lookup_expr='lt',
                                            input_formats=('%d/%m/%Y',))
    ordering = django_filters.OrderingFilter(
        fields=(
            ('material', 'material'),
            ('item_grade', 'item_grade'),
            ('item_mat_type', 'item_mat_type'),
        ),
        field_labels={
            'material': 'material',
            'item_grade': 'item_grade',
            'item_mat_type': 'item_mat_type',
        }
    )

    class Meta:
        model = Stockdetail
        fields = ["id", 'materialname', 'item_mat_type', 'item_grade', 'qc_status', "balance","available"]


class DispatchFilter(django_filters.FilterSet):
    created__gt = django_filters.DateFilter(label="From", field_name='dispatchdate', lookup_expr='gte',
                                            input_formats=('%d/%m/%Y',))
    created__lt = django_filters.DateFilter(label="To", field_name='dispatchdate', lookup_expr='lte',
                                            input_formats=('%d/%m/%Y',))
    customername = django_filters.CharFilter(label='Customer', field_name='customer__name', lookup_expr='icontains')

    class Meta:
        model = DispatchRegister
        fields = ["id", "dispatch_material", "company"]


class StableOrderingFilter(django_filters.OrderingFilter):
    """OrderingFilter that ends every ordering with id, so rows that tie on the
    sorted column don't shuffle between pages."""

    def filter(self, qs, value):
        qs = super().filter(qs, value)
        if value:
            qs = qs.order_by(*qs.query.order_by, 'id')
        return qs


class JobQcListFilter(django_filters.FilterSet):
    """Mirrors manpower's qctestlist() JobQcFilter -- the standalone
    'Qc List' page's filters, on top of JobQcViewSet's existing
    ?prodreport= scoping used by the per-report QC-add flow."""
    time__gt = django_filters.DateFilter(label="From Date", field_name='created', lookup_expr='date__gte')
    time__lt = django_filters.DateFilter(label="To Date", field_name='created', lookup_expr='date__lte')
    # ?ordering=created_by_name (or -created_by_name); the names are the
    # list's column names. Ties fall back to id so paging stays stable.
    ordering = StableOrderingFilter(
        fields=(
            ('created', 'created'),
            ('createdby__first_name', 'created_by_name'),
            ('qctest__name', 'qctest_display'),
            ('result', 'result'),
            ('prodreport', 'prodreport_display'),
        ),
    )

    class Meta:
        model = JobQc
        fields = ['prodreport', 'createdby', 'prodreport__prodprocess__process']


class InwardFilter(django_filters.FilterSet):
    created__gt = django_filters.DateFilter(label="From", field_name='inwarddate', lookup_expr='gte',
                                            input_formats=('%d/%m/%Y',))
    created__lt = django_filters.DateFilter(label="To", field_name='inwarddate', lookup_expr='lte',
                                            input_formats=('%d/%m/%Y',))
    supplier = django_filters.CharFilter(label='Supplir',
                                         field_name='supplier__name',
                                         lookup_expr='icontains')

    class Meta:
        model = Inward
        fields = []
