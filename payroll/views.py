import logging
from core.pagination import paginate_queryset
from decimal import Decimal
from django.utils import timezone
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.filters import SearchFilter, OrderingFilter
from django_filters.rest_framework import DjangoFilterBackend
from core.utils import apply_filters, get_user_branch_id, get_user_branch_ids, has_user_branch_access, get_role_filter_q

from .models import PayrollRun, PaySlip, LateEntryPolicy
from .serializers import (
    PayrollRunListSerializer, PayrollRunDetailSerializer, PaySlipSerializer,
    PayrollGenerateSerializer, LateEntryPolicySerializer, LateEntryPolicyInputSerializer,
    PaySlipAdjustSerializer,
)
from .utils import (
    compute_payslip_for_faculty, compute_payslip_for_user, EMPLOYEE_ROLES,
    update_bonus_note,
    get_pending_odometer_readings_for_payroll,
    regenerate_payroll_run,
)

logger = logging.getLogger(__name__)


PAYROLL_GENERATE_ROLES = ['accountant', 'super_admin']
PAYROLL_VIEW_ROLES = ['accountant', 'super_admin', 'branch_manager']
PAYROLL_APPROVE_ROLES = ['branch_manager', 'super_admin']
PAYROLL_DISBURSE_ROLES = ['super_admin', 'accountant']
LATE_POLICY_VIEW_ROLES = ['super_admin', 'branch_manager', 'accountant']
LATE_POLICY_EDIT_ROLES = ['super_admin', 'branch_manager']


def _safe_delete_payslips(qs):
    """
    Null-out any FK references on reimbursements / odometer readings before
    bulk-deleting a PaySlip queryset, to avoid IntegrityError from the
    'NO ACTION' FK constraint on reimbursements.payslip_id.
    """
    from reimbursements.models import Reimbursement
    Reimbursement.objects.filter(payslip__in=qs).update(payslip=None)
    try:
        from leads.models import OdometerReading
        OdometerReading.objects.filter(payslip__in=qs).update(payslip=None)
    except Exception:
        pass
    try:
        from incentives.models import IncentiveEntry
        IncentiveEntry.objects.filter(payslip__in=qs).update(payslip=None)
    except Exception:
        pass
    qs.delete()


def _user_role(user):
    from core.utils import get_user_role
    return get_user_role(user)


def notify(recipient_user_id, title, body, metadata=None, email_template=None, email_context=None, email_subject=None, action_required=None):
    from chat.notifications import send_system_notification
    if recipient_user_id:
        send_system_notification(
            user_id=str(recipient_user_id),
            title=title,
            body=body,
            metadata=metadata,
            email_template=email_template,
            email_context=email_context,
            email_subject=email_subject,
            action_required=action_required,
        )


def _send_payslip_emails_async(payslips_list):
    import threading
    import logging
    from core.sender import send_email
    from payroll.pdf_services import generate_payslip_pdf

    logger = logging.getLogger(__name__)

    def _send():
        from chat.notifications import is_super_admin_user
        for ps in payslips_list:
            recipient_user = ps.faculty.user if ps.faculty else ps.user
            if not recipient_user or not getattr(recipient_user, 'email', None):
                continue
            if is_super_admin_user(recipient_user):
                continue
                
            try:
                buffer, _ = generate_payslip_pdf(ps)
                attachments = []
                if buffer:
                    filename = f"Payslip_{ps.payroll_run.month}_{ps.payroll_run.year}.pdf"
                    attachments.append((filename, buffer.getvalue(), 'application/pdf'))
                
                ctx = {
                    'user_name': recipient_user.name,
                    'month': ps.payroll_run.month,
                    'year': ps.payroll_run.year,
                    'net_salary': ps.net_salary,
                    'sessions': ps.sessions_conducted
                }
                send_email(
                    to=recipient_user.email,
                    subject=f"Your payslip for {ps.payroll_run.month}/{ps.payroll_run.year} is ready",
                    text=f"Net salary: {ps.net_salary}. Sessions: {ps.sessions_conducted}.",
                    template='emails/payslip_generated.html',
                    template_context=ctx,
                    organization=getattr(recipient_user, 'organization', None),
                    attachments=attachments
                )

                try:
                    from chat.notifications import send_whatsapp_with_fallback
                    month_name = ps.payroll_run.get_month_display() if hasattr(ps.payroll_run, 'get_month_display') else str(ps.payroll_run.month)
                    incentive_amt = getattr(ps, 'incentive_amount', Decimal('0.00')) or Decimal('0.00')
                    incentive_line = f"\nAnnual Incentive Included: \u20b9{incentive_amt}" if incentive_amt > 0 else ""
                    wa_body = f"Hello {recipient_user.name},\nYour payslip for {month_name} {ps.payroll_run.year} is ready.\nNet salary: \u20b9{ps.net_salary}.{incentive_line}\nSessions: {ps.sessions_conducted}."
                    
                    if getattr(recipient_user, 'phone', None):
                        components = [{
                            "type": "body", 
                            "parameters": [
                                {"type": "text", "text": recipient_user.name},
                                {"type": "text", "text": month_name},
                                {"type": "text", "text": str(ps.payroll_run.year)},
                                {"type": "text", "text": str(ps.net_salary)},
                                {"type": "text", "text": str(ps.sessions_conducted)},
                            ]
                        }]
                        
                        # TODO: Payslip currently doesn't have a public URL saved in the DB.
                        # WhatsApp Meta API requires a public URL for template document headers.
                        pdf_url = None 
                        if pdf_url:
                            components.insert(0, {
                                "type": "header",
                                "parameters": [{
                                    "type": "document",
                                    "document": {
                                        "link": pdf_url,
                                        "filename": f"Payslip_{month_name}_{ps.payroll_run.year}.pdf"
                                    }
                                }]
                            })

                        send_whatsapp_with_fallback(
                            to=recipient_user.phone,
                            template_name="payslip_generated_",
                            language_code="en",
                            components=components,
                            fallback_body=wa_body,
                            user_id=str(recipient_user.id),
                        )
                        if incentive_amt > 0:
                            from incentives.services import send_incentive_payout_whatsapp
                            send_incentive_payout_whatsapp(ps)
                except Exception as wa_err:
                    logger.error(f"Failed to send payslip WhatsApp to {recipient_user.phone}: {wa_err}")

            except Exception as e:
                logger.error(f"Failed to send payslip email to {recipient_user.email}: {e}")
                
    t = threading.Thread(target=_send, daemon=True)
    t.start()

# ═══════════════════════════════════════════════════════════════════════════════
# 1. GET & POST  /api/v1/payroll/
# ═══════════════════════════════════════════════════════════════════════════════

class PayrollListCreateView(APIView):
    # permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['year', 'month', 'status']
    search_fields = ['branch__name']
    ordering_fields = '__all__'

    def get(self, request):
        role = _user_role(request.user)
        if role not in PAYROLL_VIEW_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        # ── Default to current month/year if not provided ──
        now = timezone.now()
        year = request.GET.get('year', str(now.year))
        month = request.GET.get('month', str(now.month))
        req_branch_id = request.GET.get('branch_id')
        role_filter = request.GET.get('role')
        branch_ids = get_user_branch_ids(request.user)

        target_branch_ids = None
        if role != 'super_admin':
            if req_branch_id:
                if not branch_ids or str(req_branch_id) not in [str(b) for b in branch_ids]:
                    return Response({'success': False, 'message': 'Not your branch.'}, status=status.HTTP_403_FORBIDDEN)
                target_branch_ids = [req_branch_id]
            else:
                target_branch_ids = branch_ids
        else:
            if req_branch_id:
                target_branch_ids = [req_branch_id]

        # ── Auto-generate payroll on GET ──
        try:
            y_int = int(year)
            m_int = int(month)
            
            if y_int > now.year or (y_int == now.year and m_int > now.month):
                # Skip auto-generation for future dates
                raise ValueError("Pyslips for future dates can't be generated.")

            from faculty.models import FacultyProfile
            from django.contrib.auth import get_user_model
            User = get_user_model()

            # Determine which branches to auto-generate for
            if target_branch_ids:
                branch_ids = target_branch_ids
            else:
                # super_admin with no branch filter → auto-generate for all branches that have active employees
                fp_qs = FacultyProfile.objects.filter(is_active=True)
                staff_qs = User.objects.filter(role__in=EMPLOYEE_ROLES, is_active=True)
                if getattr(request.user, 'organization', None):
                    fp_qs = fp_qs.filter(branch__organization=request.user.organization)
                    staff_qs = staff_qs.filter(organization=request.user.organization)
                faculty_branch_ids = set(fp_qs.values_list('branch_id', flat=True).distinct())
                staff_branch_ids = set(staff_qs.exclude(branch_id__isnull=True).values_list('branch_id', flat=True).distinct())
                branch_ids = list(faculty_branch_ids | staff_branch_ids)

            for br_id in branch_ids:
                faculty_list = FacultyProfile.objects.filter(branch_id=br_id, is_active=True)
                # Non-faculty staff employees in this branch (exclude users who already have FacultyProfile)
                faculty_user_ids = set(FacultyProfile.objects.filter(branch_id=br_id, is_active=True).values_list('user_id', flat=True))
                staff_users = User.objects.filter(
                    branch_id=br_id, role__in=EMPLOYEE_ROLES, is_active=True
                ).exclude(id__in=faculty_user_ids)

                if role_filter:
                    if role_filter == 'faculty':
                        staff_users = staff_users.none()
                    else:
                        faculty_list = faculty_list.none()
                        staff_users = staff_users.filter(get_role_filter_q(role_filter))

                if not faculty_list.exists() and not staff_users.exists():
                    continue

                pr, created = PayrollRun.objects.get_or_create(
                    branch_id=br_id, month=m_int, year=y_int,
                    defaults={'generated_by': request.user}
                )

                if created:
                    # First time → generate all payslips
                    total = Decimal(0)
                    for fp in faculty_list:
                        ps = compute_payslip_for_faculty(fp, m_int, y_int, pr)
                        total += ps.net_salary
                    for u in staff_users:
                        ps = compute_payslip_for_user(u, m_int, y_int, pr)
                        total += ps.net_salary
                    pr.total_amount = total
                    pr.save(update_fields=['total_amount'])

                elif pr.status == 'draft':
                    # Already exists as draft → regenerate, but preserve manually adjusted payslips
                    if role_filter:
                        if role_filter == 'faculty':
                            _safe_delete_payslips(pr.payslips.filter(faculty__isnull=False, is_manually_adjusted=False))
                        else:
                            _safe_delete_payslips(pr.payslips.filter(get_role_filter_q(role_filter, prefix='user__'), is_manually_adjusted=False))
                    else:
                        _safe_delete_payslips(pr.payslips.filter(is_manually_adjusted=False))

                    adjusted_faculty_ids = set(pr.payslips.filter(is_manually_adjusted=True, faculty__isnull=False).values_list('faculty_id', flat=True))
                    adjusted_user_ids = set(pr.payslips.filter(is_manually_adjusted=True, user__isnull=False).values_list('user_id', flat=True))

                    for fp in faculty_list.exclude(id__in=adjusted_faculty_ids):
                        compute_payslip_for_faculty(fp, m_int, y_int, pr)
                    for u in staff_users.exclude(id__in=adjusted_user_ids):
                        compute_payslip_for_user(u, m_int, y_int, pr)

                    # Recalculate total from ALL payslips in the run (including adjusted)
                    total = sum(ps.net_salary for ps in pr.payslips.all())
                    pr.total_amount = total
                    pr.save(update_fields=['total_amount'])
                
                else:
                    # It's approved or disbursed. Generate for missing faculties/staff only.
                    existing_faculty_ids = set(pr.payslips.filter(faculty__isnull=False).values_list('faculty_id', flat=True))
                    existing_user_ids = set(pr.payslips.filter(user__isnull=False).values_list('user_id', flat=True))
                    missing_faculties = faculty_list.exclude(id__in=existing_faculty_ids)
                    missing_staff = staff_users.exclude(id__in=existing_user_ids)
                    if missing_faculties.exists() or missing_staff.exists():
                        added_total = Decimal(0)
                        for fp in missing_faculties:
                            ps = compute_payslip_for_faculty(fp, m_int, y_int, pr)
                            added_total += ps.net_salary
                        for u in missing_staff:
                            ps = compute_payslip_for_user(u, m_int, y_int, pr)
                            added_total += ps.net_salary
                        pr.total_amount += added_total
                        pr.status = 'pending_approval'
                        pr.save(update_fields=['total_amount', 'status'])

        except (ValueError, TypeError):
            pass

        # ── Return payroll list ──
        qs = PayrollRun.objects.select_related('branch').all()
        if getattr(request.user, 'organization', None):
            qs = qs.filter(branch__organization=request.user.organization)
        if target_branch_ids:
            qs = qs.filter(branch_id__in=target_branch_ids)

        for param, field in [('year', 'year'), ('month', 'month'), ('status', 'status')]:
            val = request.GET.get(param)
            if val:
                qs = qs.filter(**{field: val})

        qs = apply_filters(self, request, qs)

        return paginate_queryset(qs, request, PayrollRunListSerializer)

    def post(self, request):
        role = _user_role(request.user)
        if role not in PAYROLL_GENERATE_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        ser = PayrollGenerateSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'message': 'Validation failed.', 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        d = ser.validated_data
        
        now = timezone.now()
        if d['year'] > now.year or (d['year'] == now.year and d['month'] > now.month):
            return Response({'success': False, 'message': 'Cannot generate payroll for future months.'}, status=status.HTTP_400_BAD_REQUEST)

        from faculty.models import FacultyProfile
        from django.contrib.auth import get_user_model
        User = get_user_model()

        # Non-faculty staff for this branch
        faculty_user_ids = set(FacultyProfile.objects.filter(branch=d['branch_id'], is_active=True).values_list('user_id', flat=True))
        staff_users = User.objects.filter(
            branch=d['branch_id'], role__in=EMPLOYEE_ROLES, is_active=True
        ).exclude(id__in=faculty_user_ids)

        existing_run = PayrollRun.objects.filter(branch=d['branch_id'], month=d['month'], year=d['year']).first()
        if existing_run:
            regenerate_raw = request.data.get('regenerate', False)
            regenerate_requested = str(regenerate_raw).lower() in ('true', '1', 'yes')
            force_raw = request.data.get('force', False)
            force_requested = str(force_raw).lower() in ('true', '1', 'yes')
            user_id_filter = request.data.get('user_id')

            if regenerate_requested:
                try:
                    summary = regenerate_payroll_run(
                        existing_run,
                        user_id=user_id_filter,
                        force=force_requested,
                        sync_holidays=True,
                    )
                except ValueError as val_err:
                    return Response({'success': False, 'message': str(val_err)}, status=status.HTTP_400_BAD_REQUEST)
                return Response({
                    'success': True,
                    'message': 'Payroll regenerated successfully.',
                    'data': {
                        'payroll_run_id': summary['payroll_run_id'],
                        'status': summary['status'],
                        'total_amount': summary['total_amount'],
                        'employee_count': summary['employee_count'],
                        'regenerated_count': summary['regenerated_count'],
                        'generated_at': existing_run.generated_at,
                    },
                }, status=status.HTTP_200_OK)

            if existing_run.status == 'draft':
                # Regenerate payslips for draft — preserve manually adjusted ones
                _safe_delete_payslips(existing_run.payslips.filter(is_manually_adjusted=False))
                faculty_list = FacultyProfile.objects.filter(branch=d['branch_id'], is_active=True)

                adjusted_faculty_ids = set(existing_run.payslips.filter(is_manually_adjusted=True, faculty__isnull=False).values_list('faculty_id', flat=True))
                adjusted_user_ids = set(existing_run.payslips.filter(is_manually_adjusted=True, user__isnull=False).values_list('user_id', flat=True))

                total = Decimal(0)
                for fp in faculty_list.exclude(id__in=adjusted_faculty_ids):
                    ps = compute_payslip_for_faculty(fp, d['month'], d['year'], existing_run)
                    total += ps.net_salary
                for u in staff_users.exclude(id__in=adjusted_user_ids):
                    ps = compute_payslip_for_user(u, d['month'], d['year'], existing_run)
                    total += ps.net_salary
                total += sum(s.net_salary for s in existing_run.payslips.filter(is_manually_adjusted=True))
                existing_run.total_amount = total
                existing_run.save(update_fields=['total_amount'])
                message = 'Payroll regenerated.'
            else:
                # It's approved or disbursed. Just generate for missing employees.
                existing_faculty_ids = set(existing_run.payslips.filter(faculty__isnull=False).values_list('faculty_id', flat=True))
                existing_user_ids = set(existing_run.payslips.filter(user__isnull=False).values_list('user_id', flat=True))
                faculty_list = FacultyProfile.objects.filter(branch=d['branch_id'], is_active=True).exclude(id__in=existing_faculty_ids)
                missing_staff = staff_users.exclude(id__in=existing_user_ids)
                if not faculty_list.exists() and not missing_staff.exists():
                    return Response({'success': False, 'message': f'Payroll already {existing_run.status}. All active employees already have payslips.'}, status=status.HTTP_409_CONFLICT)
                
                added_total = Decimal(0)
                for fp in faculty_list:
                    ps = compute_payslip_for_faculty(fp, d['month'], d['year'], existing_run)
                    added_total += ps.net_salary
                for u in missing_staff:
                    ps = compute_payslip_for_user(u, d['month'], d['year'], existing_run)
                    added_total += ps.net_salary
                
                existing_run.total_amount += added_total
                existing_run.status = 'pending_approval'
                existing_run.save(update_fields=['total_amount', 'status'])
                message = f'Added missing payslips and changed status to pending_approval.'
            
            return Response({
                'success': True, 'message': message,
                'data': {
                    'payroll_run_id': str(existing_run.id), 'status': existing_run.status,
                    'total_amount': str(existing_run.total_amount),
                    'employee_count': existing_run.payslips.count(), 'generated_at': existing_run.generated_at,
                },
            }, status=status.HTTP_200_OK)

        payroll_run = PayrollRun.objects.create(
            branch=d['branch_id'], month=d['month'], year=d['year'],
            generated_by=request.user,
        )

        faculty_list = FacultyProfile.objects.filter(branch=d['branch_id'], is_active=True)
        total = Decimal(0)
        for fp in faculty_list:
            ps = compute_payslip_for_faculty(fp, d['month'], d['year'], payroll_run)
            total += ps.net_salary
        for u in staff_users:
            ps = compute_payslip_for_user(u, d['month'], d['year'], payroll_run)
            total += ps.net_salary

        payroll_run.total_amount = total
        payroll_run.save(update_fields=['total_amount'])

        return Response({
            'success': True, 'message': 'Payroll generated.',
            'data': {
                'payroll_run_id': str(payroll_run.id), 'status': payroll_run.status,
                'total_amount': str(payroll_run.total_amount),
                'employee_count': faculty_list.count() + staff_users.count(), 'generated_at': payroll_run.generated_at,
            },
        }, status=status.HTTP_201_CREATED)


# ═══════════════════════════════════════════════════════════════════════════════
# 2. GET  /api/v1/payroll/{id}/
# ═══════════════════════════════════════════════════════════════════════════════

class PayrollDetailView(APIView):
    # permission_classes = [IsAuthenticated]

    def _get_payroll(self, request, payroll_id):
        role = _user_role(request.user)
        if role not in PAYROLL_VIEW_ROLES:
            return None, Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            qs = PayrollRun.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            return qs.get(id=payroll_id), None
        except PayrollRun.DoesNotExist:
            return None, Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

    def get(self, request, payroll_id):
        pr, err = self._get_payroll(request, payroll_id)
        if err:
            return err
            
        if pr.status == 'draft':
            try:
                from faculty.models import FacultyProfile
                from django.contrib.auth import get_user_model
                User = get_user_model()

                faculty_list = FacultyProfile.objects.filter(branch_id=pr.branch_id, is_active=True)
                faculty_user_ids = set(faculty_list.values_list('user_id', flat=True))
                staff_users = User.objects.filter(
                    branch_id=pr.branch_id, role__in=EMPLOYEE_ROLES, is_active=True
                ).exclude(id__in=faculty_user_ids)

                # Only delete payslips that have NOT been manually adjusted
                _safe_delete_payslips(pr.payslips.filter(is_manually_adjusted=False))

                # Skip regeneration for employees whose payslip was manually adjusted
                adjusted_faculty_ids = set(pr.payslips.filter(is_manually_adjusted=True, faculty__isnull=False).values_list('faculty_id', flat=True))
                adjusted_user_ids = set(pr.payslips.filter(is_manually_adjusted=True, user__isnull=False).values_list('user_id', flat=True))

                total = Decimal(0)
                for fp in faculty_list.exclude(id__in=adjusted_faculty_ids):
                    ps = compute_payslip_for_faculty(fp, pr.month, pr.year, pr)
                    total += ps.net_salary
                for u in staff_users.exclude(id__in=adjusted_user_ids):
                    ps = compute_payslip_for_user(u, pr.month, pr.year, pr)
                    total += ps.net_salary
                # Include adjusted payslips in total
                total += sum(s.net_salary for s in pr.payslips.filter(is_manually_adjusted=True))
                pr.total_amount = total
                pr.save(update_fields=['total_amount'])
            except Exception as e:
                logger.error(f"Error regenerating draft payroll in detail view: {e}")

        return Response({'success': True, 'data': PayrollRunDetailSerializer(pr).data})

    def patch(self, request, payroll_id):
        """PATCH /api/v1/payroll/{id}/ — update payroll notes or status."""
        pr, err = self._get_payroll(request, payroll_id)
        if err:
            return err
        role = _user_role(request.user)
        if role not in PAYROLL_GENERATE_ROLES + PAYROLL_APPROVE_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        if 'notes' in request.data:
            pr.notes = request.data['notes']
        if 'status' in request.data and role in PAYROLL_APPROVE_ROLES:
            allowed_transitions = {
                'draft': ['pending_approval'],
                'pending_approval': ['draft'],
            }
            new_status = request.data['status']
            if new_status in allowed_transitions.get(pr.status, []):
                pr.status = new_status
            else:
                return Response({'success': False, 'message': f'Cannot transition from {pr.status} to {new_status}.'}, status=status.HTTP_400_BAD_REQUEST)
        pr.save()
        return Response({'success': True, 'message': 'Payroll updated.', 'data': PayrollRunDetailSerializer(pr).data})

    def delete(self, request, payroll_id):
        """DELETE /api/v1/payroll/{id}/ — delete a draft payroll run."""
        pr, err = self._get_payroll(request, payroll_id)
        if err:
            return err
        role = _user_role(request.user)
        if role not in ['super_admin', 'accountant']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        if pr.status not in ('draft', 'pending_approval'):
            return Response({'success': False, 'message': 'Can only delete draft or pending payrolls.'}, status=status.HTTP_400_BAD_REQUEST)
        pr.payslips.all().delete()
        pr.delete()
        return Response({'success': True, 'message': 'Payroll deleted.'}, status=status.HTTP_200_OK)


# ═══════════════════════════════════════════════════════════════════════════════
# 3. GET  /api/v1/payroll/{id}/payslips/
# ═══════════════════════════════════════════════════════════════════════════════

class PayrollPayslipsView(APIView):
    # permission_classes = [IsAuthenticated]

    def get(self, request, payroll_id):
        role = _user_role(request.user)
        if role not in PAYROLL_VIEW_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
            
        from django.shortcuts import get_object_or_404
        pr = get_object_or_404(PayrollRun, id=payroll_id)
        if getattr(request.user, 'organization', None) and pr.branch.organization != request.user.organization:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        role_filter = request.GET.get('role')

        user_filter = request.GET.get("user_id") or request.GET.get("user")

        if pr.status == 'draft':
            try:
                from faculty.models import FacultyProfile
                from django.contrib.auth import get_user_model
                User = get_user_model()

                faculty_list = FacultyProfile.objects.filter(branch_id=pr.branch_id, is_active=True)
                faculty_user_ids = set(faculty_list.values_list('user_id', flat=True))
                staff_users = User.objects.filter(
                    branch_id=pr.branch_id, role__in=EMPLOYEE_ROLES, is_active=True
                ).exclude(id__in=faculty_user_ids)

                # Only delete payslips that have NOT been manually adjusted
                _safe_delete_payslips(pr.payslips.filter(is_manually_adjusted=False))

                # Skip regeneration for employees whose payslip was manually adjusted
                adjusted_faculty_ids = set(pr.payslips.filter(is_manually_adjusted=True, faculty__isnull=False).values_list('faculty_id', flat=True))
                adjusted_user_ids = set(pr.payslips.filter(is_manually_adjusted=True, user__isnull=False).values_list('user_id', flat=True))

                total = Decimal(0)
                for fp in faculty_list.exclude(id__in=adjusted_faculty_ids):
                    ps = compute_payslip_for_faculty(fp, pr.month, pr.year, pr)
                    total += ps.net_salary
                for u in staff_users.exclude(id__in=adjusted_user_ids):
                    ps = compute_payslip_for_user(u, pr.month, pr.year, pr)
                    total += ps.net_salary
                # Include adjusted payslips in total
                total += sum(s.net_salary for s in pr.payslips.filter(is_manually_adjusted=True))
                pr.total_amount = total
                pr.save(update_fields=['total_amount'])
            except Exception as e:
                logger.error(f"Error regenerating draft payroll in payslips view: {e}")
                
        slips = PaySlip.objects.filter(payroll_run_id=payroll_id).select_related('faculty__user').prefetch_related(
            'late_logs', 'reimbursements', 'odometer_readings__activity',
        )
        if getattr(request.user, 'organization', None):
            slips = slips.filter(payroll_run__branch__organization=request.user.organization)
            
        if role_filter:
            if role_filter == 'faculty':
                slips = slips.filter(faculty__isnull=False)
            else:
                slips = slips.filter(get_role_filter_q(role_filter, prefix='user__'))

        if user_filter:
            from django.db.models import Q
            try:
                from uuid import UUID
                UUID(str(user_filter))
            except (TypeError, ValueError):
                return Response(
                    {'success': False, 'message': 'Invalid user id.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            slips = slips.filter(
                Q(user_id=user_filter) | Q(faculty__user_id=user_filter)
            )
                
        serialized_data = PaySlipSerializer(slips, many=True).data
        
        # Calculate expected total salary across all profiles
        total_salary_sum = Decimal('0.00')
        for slip in serialized_data:
            sal = Decimal(slip.get('salary', '0.00'))
            if sal > 0:
                total_salary_sum += sal
            else:
                emp_type = slip.get('employment_type', '')
                if emp_type in ['part_time', 'visiting']:
                    hr = Decimal(slip.get('hourly_rate', '0.00'))
                    sh = Decimal(slip.get('session_hours', '0.00'))
                    total_salary_sum += (hr * sh)
                    
        return Response({
            'success': True, 
            'count': slips.count(), 
            'total_salary_sum': str(total_salary_sum),
            'data': serialized_data
        })


class PayslipDetailView(APIView):
    """GET /api/v1/payslips/{payslip_id}/"""

    def get(self, request, payslip_id):
        role = _user_role(request.user)
        slips = PaySlip.objects.select_related(
            'payroll_run', 'payroll_run__branch', 'faculty__user', 'user',
        ).prefetch_related(
            'late_logs', 'reimbursements', 'odometer_readings__activity',
        )

        if getattr(request.user, 'organization', None):
            slips = slips.filter(payroll_run__branch__organization=request.user.organization)

        try:
            payslip = slips.get(id=payslip_id)
        except PaySlip.DoesNotExist:
            return Response({'success': False, 'message': 'Payslip not found.'}, status=status.HTTP_404_NOT_FOUND)

        if role in PAYROLL_VIEW_ROLES:
            pass
        elif role == 'faculty':
            owns_faculty_payslip = payslip.faculty and payslip.faculty.user_id == request.user.id
            owns_user_payslip = payslip.user_id == request.user.id
            if not (owns_faculty_payslip or owns_user_payslip):
                return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        elif payslip.user_id != request.user.id:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        return Response({'success': True, 'data': PaySlipSerializer(payslip).data})


class PayslipAdjustView(APIView):
    """PATCH, DELETE /api/v1/payroll/{payroll_id}/payslips/{slip_id}/"""
    # permission_classes = [IsAuthenticated]

    def patch(self, request, payroll_id, slip_id):
        """Adjust payslip amounts (bonus, deductions, etc.)."""
        role = _user_role(request.user)
        if role not in ['accountant', 'super_admin']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            qs = PaySlip.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(payroll_run__branch__organization=request.user.organization)
            ps = qs.get(id=slip_id, payroll_run_id=payroll_id)
        except PaySlip.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if ps.is_disbursed:
            return Response({'success': False, 'message': 'Cannot adjust disbursed payslip.'}, status=status.HTTP_400_BAD_REQUEST)

        ser = PaySlipAdjustSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'message': 'Validation failed.', 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        d = ser.validated_data
        for field in ['other_deductions', 'deduction_note', 'leave_deductions']:
            if field in d:
                setattr(ps, field, d[field])
        if 'extra_shift_allowance' in d:
            ps.bonus = d['extra_shift_allowance']
            ps.deduction_note = update_bonus_note(ps.deduction_note, ps.bonus)
        elif 'bonus' in d:
            ps.bonus = d['bonus']
            ps.deduction_note = update_bonus_note(ps.deduction_note, ps.bonus)

        # Mark as manually adjusted so regeneration won't wipe these values
        ps.is_manually_adjusted = True

        # Recompute net salary
        reimb_amt = getattr(ps, 'reimbursements_amount', Decimal('0')) or Decimal('0')
        odometer_amt = getattr(ps, 'odometer_amount', Decimal('0')) or Decimal('0')
        incentive_amt = getattr(ps, 'incentive_amount', Decimal('0')) or Decimal('0')
        ps.net_salary = max(
            Decimal('0.00'),
            ps.basic_salary + ps.hour_based_amount + ps.bonus + reimb_amt + odometer_amt + incentive_amt
            - ps.late_penalty - ps.absence_deductions - ps.leave_deductions - ps.other_deductions
        )
        ps.save()

        # Update payroll run total
        pr = ps.payroll_run
        pr.total_amount = sum(s.net_salary for s in pr.payslips.all())
        pr.save(update_fields=['total_amount'])

        return Response({'success': True, 'message': 'Payslip adjusted.', 'data': PaySlipSerializer(ps).data})

    def delete(self, request, payroll_id, slip_id):
        """Remove a payslip from a payroll run."""
        role = _user_role(request.user)
        if role not in ['super_admin']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            qs = PaySlip.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(payroll_run__branch__organization=request.user.organization)
            ps = qs.get(id=slip_id, payroll_run_id=payroll_id)
        except PaySlip.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if ps.is_disbursed:
            return Response({'success': False, 'message': 'Cannot delete disbursed payslip.'}, status=status.HTTP_400_BAD_REQUEST)

        pr = ps.payroll_run
        ps.delete()

        # Update payroll run total
        pr.total_amount = sum(s.net_salary for s in pr.payslips.all())
        pr.save(update_fields=['total_amount'])

        return Response({'success': True, 'message': 'Payslip deleted.'}, status=status.HTTP_200_OK)


# ═══════════════════════════════════════════════════════════════════════════════
# 4. POST  /api/v1/payroll/{id}/approve/
# ═══════════════════════════════════════════════════════════════════════════════

class PayrollApproveView(APIView):
    # permission_classes = [IsAuthenticated]

    def post(self, request, payroll_id):
        role = _user_role(request.user)
        if role not in PAYROLL_APPROVE_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            qs = PayrollRun.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            pr = qs.get(id=payroll_id)
        except PayrollRun.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if pr.status not in ('draft', 'pending_approval'):
            return Response({'success': False, 'message': f'Cannot approve payroll in status: {pr.status}.'}, status=status.HTTP_400_BAD_REQUEST)

        pending_odometer = get_pending_odometer_readings_for_payroll(pr)
        if pending_odometer.exists():
            count = pending_odometer.count()
            return Response({
                'success': False,
                'message': (
                    f'Cannot approve payroll. {count} odometer reading(s) for '
                    f'{pr.month}/{pr.year} are still pending approval or rejection.'
                ),
            }, status=status.HTTP_400_BAD_REQUEST)

        pr.status = 'approved'
        pr.approved_by = request.user
        pr.approved_at = timezone.now()
        pr.save()

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='payroll',
                record_id=pr.id,
                is_final=True,
                exclude_user=pr.generated_by,
                action_status='approved',
            )
        except Exception as notif_e:
            logger.error(f"[Payroll Approve] mark_approval_notification_as_read error: {notif_e}")

        # Notify accountant
        if pr.generated_by:
            notify(
                str(pr.generated_by.id),
                title="Payroll Approved",
                body=f"Payroll for {pr.month}/{pr.year} has been approved.",
                metadata={"payroll_run_id": str(pr.id), "status": "approved"},
            )

        return Response({
            'success': True, 'message': 'Payroll approved.',
            'data': {
                'payroll_run_id': str(pr.id), 'status': pr.status,
                'approved_by': str(request.user.id), 'approved_at': pr.approved_at,
            },
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 5. POST  /api/v1/payroll/{id}/disburse/
# ═══════════════════════════════════════════════════════════════════════════════

class PayrollDisburseView(APIView):
    # permission_classes = [IsAuthenticated]

    def post(self, request, payroll_id):
        role = _user_role(request.user)
        if role not in PAYROLL_DISBURSE_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            qs = PayrollRun.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            pr = qs.get(id=payroll_id)
        except PayrollRun.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if pr.status != 'approved':
            return Response({'success': False, 'message': 'Payroll must be approved first.'}, status=status.HTTP_400_BAD_REQUEST)

        pending_odometer = get_pending_odometer_readings_for_payroll(pr)
        if pending_odometer.exists():
            count = pending_odometer.count()
            return Response({
                'success': False,
                'message': (
                    f'Cannot disburse payroll. {count} odometer reading(s) for '
                    f'{pr.month}/{pr.year} are still pending approval or rejection.'
                ),
            }, status=status.HTTP_400_BAD_REQUEST)

        payslips = pr.payslips.select_related('faculty__user', 'user')
        payslips.update(is_disbursed=True)
        pr.status = 'disbursed'
        pr.disbursed_at = timezone.now()
        pr.save()

        # Mark all linked reimbursements and odometer travel expenses as paid
        try:
            from reimbursements.models import Reimbursement
            Reimbursement.objects.filter(payroll_run=pr).update(is_paid=True)
        except Exception as e:
            logger.error(f"Failed to update reimbursements as paid for payroll run {pr.id}: {e}")

        try:
            from leads.models import OdometerReading
            OdometerReading.objects.filter(payroll_run=pr).update(is_paid=True)
        except Exception as e:
            logger.error(f"Failed to update odometer readings as paid for payroll run {pr.id}: {e}")

        # Mark all linked annual incentive entries as paid
        try:
            from incentives.models import IncentiveEntry
            IncentiveEntry.objects.filter(payroll_run=pr).update(
                is_paid=True,
                status='paid',
                paid_at=timezone.now(),
            )
        except Exception as e:
            logger.error(f"Failed to update incentive entries as paid for payroll run {pr.id}: {e}")

        # Send IN-APP notification to each employee with payslip data
        for ps in payslips:
            recipient_user = ps.faculty.user if ps.faculty else ps.user
            if not recipient_user:
                continue
            notify(
                recipient_user_id=str(recipient_user.id),
                title=f"Your payslip for {pr.month}/{pr.year} is ready",
                body=f"Net salary: {ps.net_salary}. Sessions: {ps.sessions_conducted}.",
                metadata={
                    "payslip_id": str(ps.id),
                    "payroll_run_id": str(pr.id),
                    "net_salary": str(ps.net_salary),
                    "month": pr.month,
                    "year": pr.year,
                }
            )

        # Send emails async with PDF attachments
        _send_payslip_emails_async(list(payslips))

        return Response({
            'success': True, 'message': 'Payroll disbursed.',
            'data': {
                'disbursed': True,
                'faculty_count': payslips.count(),
                'total_amount': str(pr.total_amount),
            },
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 5.5 POST  /api/v1/payroll/{id}/regenerate/
# ═══════════════════════════════════════════════════════════════════════════════

class PayrollRegenerateView(APIView):
    """
    POST /api/v1/payroll/{id}/regenerate/
    Regenerates payslips for an already-generated PayrollRun (e.g. after adding a
    retroactive public holiday for a past month such as November).

    Optional body parameters:
      - force (bool, default False): Required to regenerate a 'disbursed' run.
      - user_id (uuid, optional): Regenerate only a single employee's payslip.
    """

    def post(self, request, payroll_id):
        role = _user_role(request.user)
        if role not in PAYROLL_GENERATE_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            qs = PayrollRun.objects.select_related('branch').all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            pr = qs.get(id=payroll_id)
        except PayrollRun.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if role != 'super_admin' and not has_user_branch_access(request.user, pr.branch_id):
            return Response({'success': False, 'message': 'Not your branch.'}, status=status.HTTP_403_FORBIDDEN)

        force_raw = request.data.get('force', False)
        force = str(force_raw).lower() in ('true', '1', 'yes')
        user_id = request.data.get('user_id')

        if user_id:
            try:
                from uuid import UUID
                UUID(str(user_id))
            except (TypeError, ValueError):
                return Response({'success': False, 'message': 'Invalid user_id.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            summary = regenerate_payroll_run(
                pr,
                user_id=user_id,
                force=force,
                sync_holidays=True,
            )
        except ValueError as val_err:
            return Response({'success': False, 'message': str(val_err)}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'success': True,
            'message': 'Payroll regenerated successfully.',
            'data': summary,
        }, status=status.HTTP_200_OK)


# ═══════════════════════════════════════════════════════════════════════════════
# 6. GET  /api/v1/faculty/{id}/payslips/
# ═══════════════════════════════════════════════════════════════════════════════

class FacultyPayslipsView(APIView):
    # permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['payroll_run__year', 'payroll_run__month']
    search_fields = ['faculty__user__name']
    ordering_fields = '__all__'

    def get(self, request, faculty_id):
        role = _user_role(request.user)
        from faculty.models import FacultyProfile
        try:
            fp_qs = FacultyProfile.objects.all()
            if getattr(request.user, 'organization', None):
                fp_qs = fp_qs.filter(branch__organization=request.user.organization)
            fp = fp_qs.get(id=faculty_id)
        except FacultyProfile.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if role == 'faculty' and fp.user != request.user:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        if role not in ['faculty', 'accountant', 'branch_manager', 'super_admin']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        qs = PaySlip.objects.filter(faculty=fp).select_related('payroll_run').prefetch_related(
            'late_logs', 'reimbursements', 'odometer_readings__activity',
        )
        year = request.GET.get('year')
        month = request.GET.get('month')
        if year:
            qs = qs.filter(payroll_run__year=year)
        if month:
            qs = qs.filter(payroll_run__month=month)

        qs = apply_filters(self, request, qs)

        return Response({'success': True, 'count': qs.count(), 'data': PaySlipSerializer(qs, many=True).data})


class FacultySalaryPreviewView(APIView):
    """GET /api/v1/faculty/{id}/salary-preview/?month=X&year=Y"""
    # permission_classes = [IsAuthenticated]

    def get(self, request, faculty_id):
        role = _user_role(request.user)
        from faculty.models import FacultyProfile
        try:
            fp_qs = FacultyProfile.objects.all()
            if getattr(request.user, 'organization', None):
                fp_qs = fp_qs.filter(branch__organization=request.user.organization)
            fp = fp_qs.get(id=faculty_id)
        except FacultyProfile.DoesNotExist:
            return Response({'success': False, 'message': 'Faculty not found.'}, status=status.HTTP_404_NOT_FOUND)

        if role == 'faculty' and fp.user != request.user:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        if role not in ['faculty', 'accountant', 'branch_manager', 'super_admin']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        month_str = request.GET.get('month')
        year_str = request.GET.get('year')

        if not month_str or not year_str:
            from django.utils import timezone
            now = timezone.now()
            month = now.month
            year = now.year
        else:
            try:
                month = int(month_str)
                year = int(year_str)
            except ValueError:
                return Response({'success': False, 'message': 'Invalid month or year.'}, status=status.HTTP_400_BAD_REQUEST)

        from .utils import preview_payslip_for_faculty
        preview_data = preview_payslip_for_faculty(fp, month, year)
        
        return Response({
            'success': True,
            'message': 'Salary preview calculated successfully.',
            'data': {
                'faculty_id': faculty_id,
                'month': month,
                'year': year,
                'payslip_preview': preview_data
            }
        })



# ═══════════════════════════════════════════════════════════════════════════════
# 7. GET & POST  /api/v1/payroll/late-policy/
# ═══════════════════════════════════════════════════════════════════════════════

class LatePolicyView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        role = _user_role(request.user)
        if role not in LATE_POLICY_VIEW_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        branch_ids = get_user_branch_ids(request.user)
        qs = LateEntryPolicy.objects.select_related('branch').all()
        if role != 'super_admin':
            if branch_ids:
                qs = qs.filter(branch_id__in=branch_ids)
            elif role != 'branch_manager' and getattr(request.user, 'organization_id', None):
                qs = qs.filter(branch__organization_id=request.user.organization_id)
            else:
                qs = qs.none()
        return Response({'success': True, 'data': LateEntryPolicySerializer(qs, many=True).data})

    def post(self, request):
        role = _user_role(request.user)
        if role not in LATE_POLICY_EDIT_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        ser = LateEntryPolicyInputSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'message': 'Validation failed.', 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        branch_id = request.data.get('branch_id')
        if role != 'super_admin':
            branch_ids = get_user_branch_ids(request.user)
            if branch_id and (not branch_ids or str(branch_id) not in [str(b) for b in branch_ids]):
                return Response({'success': False, 'message': 'Not your branch.'}, status=status.HTTP_403_FORBIDDEN)
        bid = branch_id or get_user_branch_id(request.user)
        if not bid:
            return Response({'success': False, 'message': 'Branch required.'}, status=status.HTTP_400_BAD_REQUEST)

        policy, created = LateEntryPolicy.objects.update_or_create(
            branch_id=bid,
            defaults={**ser.validated_data, 'created_by': request.user},
        )
        return Response({
            'success': True,
            'message': 'Late policy created.' if created else 'Late policy updated.',
            'data': LateEntryPolicySerializer(policy).data,
        }, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class LatePolicyDetailView(APIView):
    """PATCH, DELETE /api/v1/payroll/late-policy/{policy_id}/"""
    # permission_classes = [IsAuthenticated]

    def patch(self, request, policy_id):
        role = _user_role(request.user)
        if role not in LATE_POLICY_EDIT_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            qs = LateEntryPolicy.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            policy = qs.get(id=policy_id)
        except LateEntryPolicy.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        for field in ['grace_period_minutes', 'deduction_per_minute', 'max_deduction_per_session',
                       'absence_deduction_per_day', 'late_entry_threshold', 'auto_halfday_deduction', 'is_active']:
            if field in request.data:
                setattr(policy, field, request.data[field])
        policy.save()
        return Response({'success': True, 'message': 'Policy updated.', 'data': LateEntryPolicySerializer(policy).data})

    def delete(self, request, policy_id):
        role = _user_role(request.user)
        if role not in LATE_POLICY_EDIT_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            qs = LateEntryPolicy.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            policy = qs.get(id=policy_id)
        except LateEntryPolicy.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        policy.delete()
        return Response({'success': True, 'message': 'Late policy deleted.'}, status=status.HTTP_200_OK)

# ═══════════════════════════════════════════════════════════════════════════════
# 8. GET & PATCH  /api/v1/payroll/extra-hours/
# ═══════════════════════════════════════════════════════════════════════════════

class ExtraHoursApprovalListView(APIView):
    # permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['payroll_month', 'payroll_year', 'status']
    search_fields = ['faculty__user__name', 'chapter__name']
    ordering_fields = '__all__'

    def get(self, request):
        role = _user_role(request.user)
        if role not in PAYROLL_VIEW_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        
        from .models import ExtraHoursApproval
        from .serializers import ExtraHoursApprovalSerializer
        
        qs = ExtraHoursApproval.objects.select_related('faculty__user', 'chapter__subject', 'approved_by').all()
        
        branch_ids = get_user_branch_ids(request.user)
        if role != 'super_admin' and branch_ids:
            qs = qs.filter(faculty__branch_id__in=branch_ids)
            
        qs = apply_filters(self, request, qs)
        return paginate_queryset(qs, request, ExtraHoursApprovalSerializer)

class ExtraHoursApprovalUpdateView(APIView):
    # permission_classes = [IsAuthenticated]

    def patch(self, request, approval_id):
        role = _user_role(request.user)
        if role not in ['super_admin']:
            return Response({'success': False, 'message': 'Permission denied. Super Admin only.'}, status=status.HTTP_403_FORBIDDEN)
            
        from .models import ExtraHoursApproval
        from .serializers import ExtraHoursApprovalSerializer, ExtraHoursApprovalUpdateSerializer
        
        try:
            approval = ExtraHoursApproval.objects.get(id=approval_id)
        except ExtraHoursApproval.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
            
        ser = ExtraHoursApprovalUpdateSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'message': 'Validation failed.', 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)
            
        status_val = ser.validated_data['status']
        non_approved_minutes = ser.validated_data.get('non_approved_extra_minutes', 0)
        reason = ser.validated_data.get('reason', '').strip()

        if non_approved_minutes > approval.extra_minutes:
            return Response({
                'success': False,
                'message': 'Non-approved extra minutes cannot exceed requested extra minutes.',
            }, status=status.HTTP_400_BAD_REQUEST)

        approved_minutes = approval.extra_minutes - non_approved_minutes
        if status_val == 'approved' and non_approved_minutes > 0 and not reason:
            return Response({
                'success': False,
                'message': 'A reason is required when partially approving extra hours.',
            }, status=status.HTTP_400_BAD_REQUEST)

        approval.status = status_val
        if status_val == 'approved':
            approval.approved_by = request.user
            approval.approved_extra_minutes = approved_minutes
        approval.non_approved_extra_minutes = (
            0 if status_val != 'approved' else non_approved_minutes
        )
        if reason:
            approval.approval_reason = reason
            
        approval.save()
        
        # We need to recalculate the payslip for that month if the payroll is still draft
        pr = PayrollRun.objects.filter(
            branch=approval.faculty.branch,
            month=approval.payroll_month,
            year=approval.payroll_year
        ).first()
        
        if pr and pr.status == 'draft':
            from .utils import compute_payslip_for_faculty
            ps = compute_payslip_for_faculty(approval.faculty, pr.month, pr.year, pr)
            # Recompute total
            pr.total_amount = sum(s.net_salary for s in pr.payslips.all())
            pr.save(update_fields=['total_amount'])
            
        return Response({
            'success': True,
            'message': f'Extra hours request {status_val}.',
            'data': ExtraHoursApprovalSerializer(approval).data
        })


# ═══════════════════════════════════════════════════════════════════════════════
# My Payroll — GET /api/v1/payroll/my/
# Returns all payroll runs that include a payslip for the logged-in employee.
# Each entry contains the full payroll run metadata + the user's payslip detail.
# Works for faculty (via FacultyProfile) AND non-faculty staff (via User).
# ═══════════════════════════════════════════════════════════════════════════════

class MyPayrollView(APIView):
    """
    Personal payroll history for the currently authenticated employee.

    GET /api/v1/payroll/my/
      → list of all payroll runs that include this employee's payslip,
        each with full payslip breakdown.

    GET /api/v1/payroll/my/?year=2026
      → filter by year

    GET /api/v1/payroll/my/?month=6&year=2026
      → filter by month + year
    """

    def get(self, request):
        import calendar
        from collections import defaultdict
        from .serializers import MyPaySlipSerializer
        from django.db.models import Q
        from incentives.models import IncentiveEntry

        user = request.user

        # Try to find faculty profile (may not exist for non-faculty staff)
        faculty = None
        try:
            from faculty.models import FacultyProfile
            faculty = FacultyProfile.objects.get(user=user)
        except Exception:
            pass

        # Build payslip queryset — faculty-based OR user-based
        if faculty:
            qs = PaySlip.objects.filter(
                Q(faculty=faculty) | Q(user=user)
            )
        else:
            qs = PaySlip.objects.filter(user=user)

        # Build incentive queryset for this employee (all non-rejected entries)
        inc_qs = IncentiveEntry.objects.filter(
            recipient_user=user,
        ).exclude(status='rejected').select_related('student', 'source').order_by('-earned_date', '-created_at')

        if not qs.exists() and not inc_qs.exists():
            return Response(
                {'success': False, 'message': 'No payslips found for this user.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        qs = qs.select_related(
            'payroll_run', 'payroll_run__branch', 'faculty', 'user',
        ).prefetch_related(
            'late_logs', 'reimbursements', 'odometer_readings__activity',
            'incentive_entries__student', 'incentive_entries__source',
        ).order_by('-payroll_run__year', '-payroll_run__month')

        # Optional filters
        year = request.GET.get('year')
        month = request.GET.get('month')
        run_status = request.GET.get('status')

        if year:
            qs = qs.filter(payroll_run__year=year)
            inc_qs = inc_qs.filter(earned_date__year=year)
        if month:
            qs = qs.filter(payroll_run__month=month)
            inc_qs = inc_qs.filter(earned_date__month=month)
        if run_status:
            qs = qs.filter(payroll_run__status=run_status)

        payslips = MyPaySlipSerializer(qs, many=True, context={'request': request}).data

        # ── Per-month & total Retention Summary ───────────────────────────────
        retention_monthly = []
        total_retention_deducted = Decimal('0.00')
        total_retention_refunded = Decimal('0.00')
        for p in payslips:
            ret_amt = Decimal(str(p.get('retention_deduction') or '0.00')).quantize(Decimal('0.01'))
            ref_amt = Decimal(str(p.get('retention_refund_amount') or '0.00')).quantize(Decimal('0.01'))
            total_retention_deducted += ret_amt
            total_retention_refunded += ref_amt
            m = p.get('payroll_month')
            y = p.get('payroll_year')
            m_label = f"{calendar.month_abbr[m]} {y}" if m and 1 <= int(m) <= 12 else f"{m}/{y}"
            retention_monthly.append({
                'month': m,
                'year': y,
                'month_label': m_label,
                'retention_percentage': p.get('retention_percentage', '0.00'),
                'retention_amount': f"{ret_amt:.2f}",
                'retention_refund_amount': f"{ref_amt:.2f}",
                'is_disbursed': bool(p.get('is_disbursed')),
            })
        balance_retention = max(Decimal('0.00'), total_retention_deducted - total_retention_refunded).quantize(Decimal('0.01'))

        # ── Per-month & total Incentive Summary (by earned_date month/year) ───
        inc_by_ym = defaultdict(list)
        total_inc_amount = Decimal('0.00')
        total_inc_pending = Decimal('0.00')
        total_inc_approved = Decimal('0.00')
        total_inc_payable = Decimal('0.00')
        total_inc_paid = Decimal('0.00')
        inc_entries_count = 0

        for entry in inc_qs:
            amt = Decimal(str(entry.amount or '0.00')).quantize(Decimal('0.01'))
            total_inc_amount += amt
            inc_entries_count += 1
            if entry.status == 'pending_approval':
                total_inc_pending += amt
            elif entry.status == 'approved':
                total_inc_approved += amt
            elif entry.status == 'payable':
                total_inc_payable += amt
            elif entry.status == 'paid':
                total_inc_paid += amt

            ym_key = (entry.earned_date.year, entry.earned_date.month) if entry.earned_date else (0, 0)
            inc_by_ym[ym_key].append(entry)

        incentive_monthly = []
        earned_inc_map = {}
        for (y, m) in sorted(inc_by_ym.keys(), reverse=True):
            bucket = inc_by_ym[(y, m)]
            m_total = Decimal('0.00')
            m_pending = Decimal('0.00')
            m_approved = Decimal('0.00')
            m_payable = Decimal('0.00')
            m_paid = Decimal('0.00')
            serialized_entries = []
            for entry in bucket:
                amt = Decimal(str(entry.amount or '0.00')).quantize(Decimal('0.01'))
                m_total += amt
                if entry.status == 'pending_approval':
                    m_pending += amt
                elif entry.status == 'approved':
                    m_approved += amt
                elif entry.status == 'payable':
                    m_payable += amt
                elif entry.status == 'paid':
                    m_paid += amt
                serialized_entries.append({
                    'id': str(entry.id),
                    'earned_date': str(entry.earned_date) if entry.earned_date else None,
                    'student_name': entry.student.full_name if entry.student else '',
                    'admission_number': entry.student.admission_number if entry.student else '',
                    'source_name': entry.source.name if entry.source else '',
                    'role_type': entry.role_type,
                    'role_display': entry.role_display,
                    'percentage': f"{Decimal(str(entry.percentage or 0)):.2f}",
                    'amount': f"{amt:.2f}",
                    'status': entry.status,
                    'payout_month': entry.payout_month,
                    'payout_year': entry.payout_year,
                    'is_paid': bool(entry.is_paid),
                })

            earned_inc_map[(y, m)] = f"{m_total:.2f}"
            m_label = f"{calendar.month_abbr[m]} {y}" if m and 1 <= int(m) <= 12 else f"{m}/{y}"
            incentive_monthly.append({
                'month': m,
                'year': y,
                'month_label': m_label,
                'incentive_amount': f"{m_total:.2f}",
                'pending_approval_amount': f"{m_pending:.2f}",
                'approved_amount': f"{m_approved:.2f}",
                'payable_amount': f"{m_payable:.2f}",
                'paid_amount': f"{m_paid:.2f}",
                'entries_count': len(bucket),
                'entries': serialized_entries,
            })

        total_inc_unpaid = max(Decimal('0.00'), total_inc_amount - total_inc_paid).quantize(Decimal('0.01'))

        # Attach monthly earned_incentive_amount onto each payslip row for convenience
        for p in payslips:
            p['earned_incentive_amount'] = earned_inc_map.get(
                (p.get('payroll_year'), p.get('payroll_month')), '0.00'
            )

        # Summary totals
        total_net = sum((Decimal(str(p['net_salary'])) for p in payslips), Decimal('0.00')).quantize(Decimal('0.01'))
        total_disbursed = sum(
            (Decimal(str(p['net_salary'])) for p in payslips if p.get('is_disbursed')), Decimal('0.00')
        ).quantize(Decimal('0.01'))

        employee_id = faculty.employee_id if faculty else (user.employee_id or '')

        return Response({
            'success': True,
            'employee': {
                'id': str(faculty.id) if faculty else str(user.id),
                'employee_id': employee_id,
                'name': user.name,
                'email': user.email,
                'role': user.role,
            },
            'summary': {
                'total_payslips': len(payslips),
                'total_net_earned': total_net,
                'total_disbursed': total_disbursed,
                'total_retention_deducted': f"{total_retention_deducted:.2f}",
                'total_retention_refunded': f"{total_retention_refunded:.2f}",
                'total_retention_balance': f"{balance_retention:.2f}",
                'total_incentive_earned': f"{total_inc_amount:.2f}",
                'total_incentive_pending_approval': f"{total_inc_pending:.2f}",
                'total_incentive_approved': f"{total_inc_approved:.2f}",
                'total_incentive_payable': f"{total_inc_payable:.2f}",
                'total_incentive_paid': f"{total_inc_paid:.2f}",
                'total_incentive_unpaid': f"{total_inc_unpaid:.2f}",
            },
            'retention_summary': {
                'total_retention_deducted': f"{total_retention_deducted:.2f}",
                'total_retention_refunded': f"{total_retention_refunded:.2f}",
                'balance_retention_amount': f"{balance_retention:.2f}",
                'monthly_breakdown': retention_monthly,
            },
            'incentive_summary': {
                'total_incentive_amount': f"{total_inc_amount:.2f}",
                'pending_approval_amount': f"{total_inc_pending:.2f}",
                'approved_amount': f"{total_inc_approved:.2f}",
                'payable_amount': f"{total_inc_payable:.2f}",
                'paid_amount': f"{total_inc_paid:.2f}",
                'unpaid_amount': f"{total_inc_unpaid:.2f}",
                'total_entries': inc_entries_count,
                'monthly_breakdown': incentive_monthly,
            },
            'payslips': payslips,
        })
