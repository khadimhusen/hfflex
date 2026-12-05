from django.contrib.auth import authenticate, login as django_login, logout as django_logout
from django.core.exceptions import ValidationError as DjangoValidationError
from django.contrib.auth.password_validation import validate_password
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny
from .models import Deal, DealStageHistory
from employee.models import Department
from django.utils import timezone

from django.db.models import (OuterRef, Subquery, F, Q, ExpressionWrapper, DateTimeField, BooleanField, Sum, Count,
                              DecimalField)
from django.db.models.functions import Coalesce, TruncMonth
from datetime import date

from .querysets import can_use_attendance, can_view_attendance, crm_users, is_hr


def _add_months(d, offset):
    """Shift a date by `offset` whole months, landing on the 1st of the
    resulting month (avoids a dependency on python-dateutil)."""
    total = d.month - 1 + offset
    year = d.year + total // 12
    month = total % 12 + 1
    return date(year, month, 1)


def _monthly_totals(deals, months):
    """Amount per month (by closing date) for `deals`, as the chart's rows:
    one entry for each month in `months`, zero where nothing closed."""
    rows = (
        deals
        .annotate(month=TruncMonth('closing_date'))
        .values('month')
        .annotate(total=Sum('amount'))
    )
    by_month = {row['month']: row['total'] or 0 for row in rows}
    return [{'month': m.strftime('%b'), 'total': by_month.get(m, 0)} for m in months]


class DealDashboardView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        owner_id = request.query_params.get('owner')
        now = timezone.now()

        latest_stage_entry = DealStageHistory.objects.filter(
            deal=OuterRef('pk'), to_stage=OuterRef('stage')
        ).order_by('-changed_at').values('changed_at')[:1]

        open_deals = Deal.objects.filter(stage__is_won=False, stage__is_lost=False)
        open_deals = open_deals.annotate(_stage_entry_from_history=Subquery(latest_stage_entry))
        open_deals = open_deals.annotate(stage_entered_at=Coalesce('_stage_entry_from_history', 'created_at'))
        open_deals = open_deals.annotate(
            stall_deadline=ExpressionWrapper(
                F('stage_entered_at') + F('stage__max_stall_time'), output_field=DateTimeField()
            )
        )
        open_deals = open_deals.annotate(
            is_stalled=ExpressionWrapper(
                Q(stage__max_stall_time__isnull=False) & Q(stall_deadline__lt=now),
                output_field=BooleanField(),
            )
        )

        won_deals = Deal.objects.filter(stage__is_won=True)
        lost_deals = Deal.objects.filter(stage__is_lost=True)

        if owner_id:
            open_deals = open_deals.filter(owner_id=owner_id)
            won_deals = won_deals.filter(owner_id=owner_id)
            lost_deals = lost_deals.filter(owner_id=owner_id)

        expected_revenue_expr = ExpressionWrapper(
            F('amount') * F('stage__probability') / 100.0,
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )

        stage_counts = (
            open_deals
            .values('pipeline_id', 'pipeline__name', 'stage_id', 'stage__dealstagename__name', 'stage__order',
                    'stage__probability')
            .annotate(
                count=Count('id'),
                stalled_count=Count('id', filter=Q(is_stalled=True)),
                expected_revenue=Sum(expected_revenue_expr, filter=~Q(amount=None)),
            )
            .order_by('pipeline__name', 'stage__order')
        )

        open_expected_revenue = open_deals.exclude(amount__isnull=True).aggregate(
            total=Sum(expected_revenue_expr)
        )['total'] or 0

        date_from = request.query_params.get('closing_date_after')
        date_to = request.query_params.get('closing_date_before')
        # One closing-date range for both outcomes (won and lost deals both
        # get their closing date when they are closed).
        if date_from:
            won_deals = won_deals.filter(closing_date__gte=date_from)
            lost_deals = lost_deals.filter(closing_date__gte=date_from)
        if date_to:
            won_deals = won_deals.filter(closing_date__lte=date_to)
            lost_deals = lost_deals.filter(closing_date__lte=date_to)

        won_agg = won_deals.aggregate(total=Sum('amount'), count=Count('id'))
        lost_agg = lost_deals.aggregate(total=Sum('amount'), count=Count('id'))

        # Every deal of the selected owner: total = open + won + lost (a stage is
        # never both won and lost). The base for the Won / Lost ratios on the
        # cards. Not cut by the closing-date range: open deals have no closing date.
        every_deal = Deal.objects.filter(owner_id=owner_id) if owner_id else Deal.objects.all()
        deal_breakdown = every_deal.aggregate(
            total=Count('id'),
            won=Count('id', filter=Q(stage__is_won=True)),
            lost=Count('id', filter=Q(stage__is_lost=True)),
            open=Count('id', filter=Q(stage__is_won=False, stage__is_lost=False)),
        )

        # Team-wide breakdown — always all owners, regardless of the `owner`
        # filter above (that filter narrows the stage cards, not this chart).
        all_open_deals = Deal.objects.filter(
            stage__is_won=False, stage__is_lost=False
        ).exclude(amount__isnull=True)
        open_amount_by_owner = (
            all_open_deals
            .values('owner_id', 'owner__first_name', 'owner__last_name', 'owner__username')
            .annotate(total=Sum(expected_revenue_expr))
            .order_by('-total')
        )

        # Last 12 months of Closed Won and Closed Lost amount, for the `owner` filter above.
        # The frontend defaults its filter to the logged-in user on first
        # load, so this normally already scopes to "me"; an explicit "All
        # Users" selection sends no owner param, which here means sum
        # across every owner rather than silently falling back to "me".
        today = timezone.now().date()
        current_month_start = today.replace(day=1)
        months = [
            _add_months(current_month_start, -offset) for offset in range(11, -1, -1)
        ]
        my_won_qs = Deal.objects.filter(stage__is_won=True, closing_date__gte=months[0])
        my_lost_qs = Deal.objects.filter(stage__is_lost=True, closing_date__gte=months[0])
        if owner_id:
            my_won_qs = my_won_qs.filter(owner_id=owner_id)
            my_lost_qs = my_lost_qs.filter(owner_id=owner_id)
        my_monthly_closed_won = _monthly_totals(my_won_qs, months)
        my_monthly_closed_lost = _monthly_totals(my_lost_qs, months)

        return Response({
            'stage_counts': [
                {
                    'pipeline_id': row['pipeline_id'],
                    'pipeline_name': row['pipeline__name'],
                    'stage_id': row['stage_id'],
                    'stage_name': row['stage__dealstagename__name'],
                    'probability': row['stage__probability'],
                    'count': row['count'],
                    'stalled_count': row['stalled_count'],
                    'expected_revenue': row['expected_revenue'] or 0,
                }
                for row in stage_counts
            ],
            'open_expected_revenue': open_expected_revenue,
            'closed_won': {
                'total': won_agg['total'] or 0,
                'count': won_agg['count'] or 0,
            },
            'closed_lost': {
                'total': lost_agg['total'] or 0,
                'count': lost_agg['count'] or 0,
            },
            'total_deals': deal_breakdown['total'],
            'deal_breakdown': {
                'open': deal_breakdown['open'],
                'won': deal_breakdown['won'],
                'lost': deal_breakdown['lost'],
            },
            'open_amount_by_owner': [
                {
                    'owner_id': row['owner_id'],
                    'owner_name': f"{row['owner__first_name']} {row['owner__last_name']}".strip()
                                  or row['owner__username'],
                    'total': row['total'] or 0,
                }
                for row in open_amount_by_owner
            ],
            'my_monthly_closed_won': my_monthly_closed_won,
            'my_monthly_closed_lost': my_monthly_closed_lost,
        })


from django.contrib.auth.models import User
from .models import DealStage, Lead

NOT_STAGE_CARDS = [
    ('Quote', 'Not Quoted'),
    ('Personal Visit', 'Not Visited'),
    ('Calling', 'Not Called'),
    ('Need Analysis', 'Not Analysed'),
    ('Advance', 'Not Advanced'),
    ('Design', 'Not Designed'),
    ('Courier', 'Not Courriered'),
    ('Waiting', 'Not Waited'),
]


class PersonalDashboardView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user

        as_user_id = request.query_params.get('as_user')
        if as_user_id and (user.is_staff or user.is_superuser):
            impersonated = User.objects.filter(id=as_user_id).first()
            if impersonated:
                user = impersonated

        open_deals = Deal.objects.filter(
            owner=user,
            pipeline__name__iexact='DATA SEARCH',
            stage__is_won=False,
            stage__is_lost=False,
        ).select_related('pipeline', 'stage__dealstagename')

        open_deals_count = open_deals.count()
        leads_count = Lead.objects.filter(owner=user, is_converted=False).count()

        # only DATA SEARCH's own stage order matters now
        stage_order_lookup = {
            s.dealstagename.name: s.order
            for s in DealStage.objects.select_related('pipeline', 'dealstagename')
            .filter(pipeline__name__iexact='DATA SEARCH')
        }

        data_search_pipeline = DealStage.objects.filter(pipeline__name__iexact='DATA SEARCH').first()
        pipeline_id = data_search_pipeline.pipeline_id if data_search_pipeline else None

        not_stage_counts = []
        for stage_name, label in NOT_STAGE_CARDS:
            target_order = stage_order_lookup.get(stage_name)
            if target_order is None:
                count = 0
            else:
                count = sum(1 for deal in open_deals if deal.stage.order < target_order)
            not_stage_counts.append({
                'label': label,
                'count': count,
                'stage_name': stage_name,
                'pipeline_id': pipeline_id,
            })

        expected_revenue_expr = ExpressionWrapper(
            F('amount') * F('stage__probability') / 100.0,
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )
        open_amount_by_user = (
            Deal.objects.filter(
                pipeline__name__iexact='DATA SEARCH',
                stage__is_won=False,
                stage__is_lost=False,
            )
            .exclude(amount__isnull=True)
            .values('owner_id', 'owner__first_name', 'owner__last_name', 'owner__username')
            .annotate(total=Sum(expected_revenue_expr))
            .order_by('-total')
        )

        return Response({
            'open_deals_count': open_deals_count,
            'leads_count': leads_count,
            'not_stage_counts': not_stage_counts,
            'open_amount_by_user': [
                {
                    'owner_name': f"{row['owner__first_name']} {row['owner__last_name']}".strip()
                                  or row['owner__username'],
                    'total': row['total'] or 0,
                }
                for row in open_amount_by_user
            ],
        })


from django.contrib.auth.models import User
from .stall_utils import annotate_deal_stall_fields
from .models import Lead, Pipeline
from customer.querysets import customer_department_users
from itemmaster.querysets import itemmaster_department_users
from preorder.querysets import preorder_department_users
from purchase.querysets import purchase_department_users
from order.querysets import order_department_users
from production.querysets import report_department_users, dispatch_department_users, stock_department_users
from manpower.querysets import manpower_department_users
from bank.querysets import bank_department_users
from documents.querysets import documents_department_users
from planning.utils import get_planning_role


def me_payload(u):
    is_staff = u.is_staff or u.is_superuser
    is_crm = is_staff or crm_users().filter(id=u.id).exists()
    is_customer = is_staff or customer_department_users().filter(id=u.id).exists()
    # TEMPORARY: itemmaster/preorder/purchase/order/production-report/
    # dispatch/stock restricted to staff/superuser only during rollout —
    # regular users see only crm/dashboard/costing/quotation for now.
    # Restore department-based access on each line below by swapping in
    # its commented-out version once ready for wider access. Matches the
    # same restriction on each module's own DRF permission class.
    is_itemmaster = is_staff
    # is_itemmaster = is_staff or itemmaster_department_users().filter(id=u.id).exists()
    is_preorder = is_staff
    # is_preorder = is_staff or preorder_department_users().filter(id=u.id).exists()
    is_purchase = is_staff
    # is_purchase = is_staff or purchase_department_users().filter(id=u.id).exists()
    is_order = is_staff
    # is_order = is_staff or order_department_users().filter(id=u.id).exists()
    is_production_report = is_staff
    # is_production_report = is_staff or report_department_users().filter(id=u.id).exists()
    is_dispatch = is_staff
    # is_dispatch = is_staff or dispatch_department_users().filter(id=u.id).exists()
    is_stock = is_staff
    # is_stock = is_staff or stock_department_users().filter(id=u.id).exists()
    is_manpower = is_staff
    # is_manpower = is_staff or manpower_department_users().filter(id=u.id).exists()
    is_bank = is_staff
    # is_bank = is_staff or bank_department_users().filter(id=u.id).exists()
    is_returnable = is_staff
    # is_returnable = is_staff or returnable_department_users().filter(id=u.id).exists()
    # Documents itself has NO department gate on the backend (any logged-in
    # user can access it, scoped per-document) -- this flag is nav
    # visibility only, same rollout gate as everything else for now.
    is_documents = is_staff
    # is_documents = is_staff or documents_department_users().filter(id=u.id).exists()
    # Resolutions has no department gate either (nor on its own permission
    # class -- ResolutionPermission), same reasoning: the old app's
    # resolution_list/detail were never even login_required, matching a
    # public board-resolutions listing. Nav visibility only.
    is_resolutions = is_staff
    # Planning has its own real role system (manager/supervisor/operator/
    # viewer via get_planning_role) rather than the staff-only rollout gate
    # above -- that role check IS the old app's actual access control for
    # this module, not something to leave behind a temporary lock.
    is_planning = get_planning_role(u) is not None
    # Minutes of meeting: like Tasks, open to every logged-in user (what a user
    # sees inside it is limited to meetings they created or attended; staff see all).
    is_meetings = True
    # HR = staff, superusers and the 'hr' department (crm.querysets.is_hr).
    is_hr_user = is_hr(u)
    # Worker attendance: HR and the 'attendance' departments open it; view-only users cannot change
    # anything (matches attendance.permissions.IsAttendanceUser).
    is_attendance = can_view_attendance(u)
    # Screen time: only directors read the report. Every other login reports its active time
    # (track_usage), except a machine's own login.
    from usage.permissions import is_director
    from usage.services import is_tracked
    is_usage = is_director(u)
    track_usage = is_tracked(u)
    # The holiday list: everybody reads it; only HR change it (holidaylist.permissions).
    is_holidays = True
    # Recruitment: HR runs openings, candidates and interviews. Anyone put on an
    # interview panel gets "My Interviews" to read the resume and submit their scorecard.
    from recruitment.models import InterviewFeedback
    is_recruitment = is_hr_user
    is_interviews = is_hr_user or InterviewFeedback.objects.filter(interviewer=u).exists()
    # Ink store has no department gate of its own (the old views were
    # login_required only), so this is the same TEMPORARY staff-only
    # rollout gate as the modules above, matching IsInkStoreUser.
    is_ink = is_staff
    can_approve_quotation = Department.objects.filter(department_name='can_approve_quote', user=u).exists()
    can_approve_self_quotation = Department.objects.filter(
        department_name='can_approve_self_quotation', user=u
    ).exists()
    return {
        'id': u.id,
        'name': f'{u.first_name} {u.last_name}'.strip() or u.username,
        'is_staff': is_staff,
        'is_hr': is_hr_user,
        # Whether the attendance screens should offer their change buttons.
        'can_edit_attendance': can_use_attendance(u),
        'track_usage': track_usage,
        'is_crm_user': is_crm,  # kept for existing CRM-only checks
        # Not nested under 'modules' -- that's page/nav visibility, this is
        # a capability check the quotation detail page uses (alongside the
        # server-side check in QuotationViewSet.approve, which is the real
        # gate) to decide whether to show its Approve button at all.
        'can_approve_quotation': can_approve_quotation,
        'can_approve_self_quotation': can_approve_self_quotation,
        'modules': {
            'crm': is_crm,
            'customer': is_customer,
            'itemmaster': is_itemmaster,
            # Read-only item master list/detail -- IsItemmasterUserOrCrmReadOnly.
            'itemmasterView': is_itemmaster or is_crm,
            'preorder': is_preorder,
            'purchase': is_purchase,
            'order': is_order,
            # Read-only job lookup (top-bar Job Search) -- IsOrderUserOrCrmReadOnly.
            'jobView': is_order or is_crm,
            'productionReport': is_production_report,
            'dispatch': is_dispatch,
            'stock': is_stock,
            'planning': is_planning,
            'meetings': is_meetings,
            'attendance': is_attendance,
            'usage': is_usage,
            'holidays': is_holidays,
            'recruitment': is_recruitment,
            'interviews': is_interviews,
            'manpower': is_manpower,
            'bank': is_bank,
            'returnable': is_returnable,
            'documents': is_documents,
            'resolutions': is_resolutions,
            'ink': is_ink,
        },
    }


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(me_payload(request.user))


class LoginView(APIView):
    """Session-based login for the SPA, mirroring myproject.views.user_login
    but returning JSON instead of redirecting. No CSRF priming needed —
    DRF's SessionAuthentication only enforces CSRF once a session already
    has an authenticated user, so an anonymous login POST isn't checked;
    django_login() below rotates the token and the response carries a
    fresh csrftoken cookie for the authenticated requests that follow."""
    permission_classes = [AllowAny]

    def post(self, request):
        username = request.data.get('username', '')
        password = request.data.get('password', '')
        user = authenticate(request, username=username, password=password)
        if user is None:
            return Response({'detail': 'Invalid username or password.'}, status=400)

        django_login(request, user)
        return Response(me_payload(user))


class LogoutView(APIView):
    """CRM-specific logout, kept separate from myproject.views.user_logout
    since that shared view also serves other old-app pages."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        django_logout(request)
        return Response({'detail': 'Logged out.'})


class ChangePasswordView(APIView):
    """Self-service password change for the currently logged-in user --
    old_password confirms identity, new_password runs through the
    project's normal AUTH_PASSWORD_VALIDATORS. Ends the session on
    success (rather than update_session_auth_hash-ing it alive) so the
    user is dropped back to the login page and has to sign back in with
    the new password -- confirms it actually took, and matches the old
    app's change-password behaviour."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        old_password = request.data.get('old_password', '')
        new_password = request.data.get('new_password', '')

        if not request.user.check_password(old_password):
            return Response({'old_password': ['Current password is incorrect.']}, status=400)

        try:
            validate_password(new_password, user=request.user)
        except DjangoValidationError as exc:
            return Response({'new_password': list(exc.messages)}, status=400)

        user = request.user
        user.set_password(new_password)
        user.save(update_fields=['password'])
        django_logout(request)

        return Response({'detail': 'Password changed. Please log in again.'})


class MyDashboardView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        target_user = request.user
        view_as_id = request.query_params.get('view_as')
        if view_as_id and (request.user.is_staff or request.user.is_superuser):
            target_user = User.objects.filter(id=view_as_id).first() or request.user

        expected_revenue_expr = ExpressionWrapper(
            F('amount') * F('stage__probability') / 100.0,
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )

        open_deals = Deal.objects.filter(owner=target_user, stage__is_won=False, stage__is_lost=False)
        open_deals = annotate_deal_stall_fields(open_deals)

        my_open_deals_count = open_deals.count()
        my_leads_count = Lead.objects.filter(owner=target_user, is_converted=False).count()

        data_search_pipeline = Pipeline.objects.filter(name__iexact='DATA SEARCH').first()
        stalled_by_stage = []
        if data_search_pipeline:
            stalled_by_stage = list(
                open_deals.filter(pipeline=data_search_pipeline, is_stalled=True)
                .values('stage_id', 'stage__dealstagename__name', 'stage__order')
                .annotate(count=Count('id'))
                .order_by('stage__order')
            )

        funnel_stage_counts = (
            open_deals
            .values('pipeline_id', 'pipeline__name', 'stage_id', 'stage__dealstagename__name', 'stage__order',
                    'stage__probability')
            .annotate(
                count=Count('id'),
                expected_revenue=Sum(expected_revenue_expr, filter=~Q(amount=None)),
            )
            .order_by('pipeline__name', 'stage__order')
        )

        all_open_deals = Deal.objects.filter(stage__is_won=False, stage__is_lost=False).exclude(amount__isnull=True)
        open_amount_by_owner = (
            all_open_deals
            .values('owner_id', 'owner__first_name', 'owner__last_name', 'owner__username')
            .annotate(total=Sum(expected_revenue_expr))
            .order_by('-total')
        )

        return Response({
            'viewing_user': {
                'id': target_user.id,
                'name': f'{target_user.first_name} {target_user.last_name}'.strip() or target_user.username,
            },
            'my_open_deals': my_open_deals_count,
            'my_leads': my_leads_count,
            'stalled_by_stage': [
                {
                    'pipeline_id': data_search_pipeline.id if data_search_pipeline else None,
                    'stage_id': r['stage_id'],
                    'stage_name': r['stage__dealstagename__name'],
                    'count': r['count'],
                }
                for r in stalled_by_stage
            ],
            'funnel_stage_counts': [
                {
                    'pipeline_id': r['pipeline_id'], 'pipeline_name': r['pipeline__name'],
                    'stage_id': r['stage_id'], 'stage_name': r['stage__dealstagename__name'],
                    'probability': r['stage__probability'], 'count': r['count'],
                    'expected_revenue': r['expected_revenue'] or 0,
                }
                for r in funnel_stage_counts
            ],
            'open_amount_by_owner': [
                {
                    'owner_id': r['owner_id'],
                    'owner_name': f"{r['owner__first_name']} {r['owner__last_name']}".strip() or r['owner__username'],
                    'total': r['total'] or 0,
                }
                for r in open_amount_by_owner
            ],
        })
