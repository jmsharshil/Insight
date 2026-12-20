import calendar
import csv
import io
import logging
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from auth_user.models import User
from core.pagination import paginate_queryset
from core.utils import get_user_branch_ids, get_user_role
from incentives.models import IncentiveEntry, IncentiveSource, School, SOURCE_TYPE_CHOICES
from incentives.serializers import (
    IncentiveApproveSerializer,
    IncentiveBulkReviewSerializer,
    IncentiveEntrySerializer,
    IncentiveEntryUpdateSerializer,
    IncentiveRejectSerializer,
    IncentiveSourceSerializer,
    PublicIncentiveSourceSerializer,
    PublicSchoolSerializer,
    SchoolPayoutMarkPaidSerializer,
    SchoolSerializer,
)
from incentives.services import (
    approve_incentive_entry,
    calculate_incentives_for_student,
    compute_annual_cycle,
    get_joining_date_for_user,
    reject_incentive_entry,
    release_due_incentives,
    send_incentive_payout_whatsapp,
)

logger = logging.getLogger(__name__)

ADMIN_ROLES = {'super_admin'}
MANAGER_VIEW_ROLES = {'super_admin', 'branch_manager', 'accountant', 'admin_senior_executive'}
EXCEL_UPLOAD_ROLES = {
    'super_admin', 'branch_manager', 'admin_senior_executive', 'admin_executive',
    'sales_senior_executive', 'sales_executive', 'associate_bdm', 'senior_bdm',
    'deputy_bdm', 'cmo', 'tele_caller', 'senior_tele_caller', 'front_desk', 'counsellor',
}


def _is_super_admin(user):
    if not user or not user.is_authenticated:
        return False
    return getattr(user, 'is_superuser', False) or get_user_role(user) == 'super_admin'


def _is_manager_viewer(user):
    if not user or not user.is_authenticated:
        return False
    if getattr(user, 'is_superuser', False):
        return True
    return get_user_role(user) in MANAGER_VIEW_ROLES


def _scope_by_org(qs, user):
    if getattr(user, 'organization_id', None) and not getattr(user, 'is_superuser', False):
        qs = qs.filter(Q(organization_id=user.organization_id) | Q(organization__isnull=True))
    return qs


# ═══════════════════════════════════════════════════════════════════════════════
# 1. PUBLIC DROPDOWNS (for Contact / Inquiry / Admission Forms)
# ═══════════════════════════════════════════════════════════════════════════════

class PublicIncentiveSourceListView(APIView):
    """GET /api/v1/incentives/public/sources/ — Active sources for public/authenticated forms."""
    permission_classes = [AllowAny]

    def get(self, request):
        qs = IncentiveSource.objects.filter(is_active=True).select_related('school')
        branch_id = request.query_params.get('branch_id')
        org_id = request.query_params.get('organization_id')
        if branch_id:
            qs = qs.filter(Q(branch_id=branch_id) | Q(branch__isnull=True))
        if org_id:
            qs = qs.filter(Q(organization_id=org_id) | Q(organization__isnull=True))
        return Response({
            'success': True,
            'data': PublicIncentiveSourceSerializer(qs, many=True).data,
            'source_types': [{'value': k, 'label': v} for k, v in SOURCE_TYPE_CHOICES],
        })


class PublicSchoolListView(APIView):
    """GET /api/v1/incentives/public/schools/ — Active schools dropdown for forms."""
    permission_classes = [AllowAny]

    def get(self, request):
        qs = School.objects.filter(is_active=True)
        branch_id = request.query_params.get('branch_id')
        org_id = request.query_params.get('organization_id')
        search = (request.query_params.get('search') or '').strip()
        if branch_id:
            qs = qs.filter(Q(branch_id=branch_id) | Q(branch__isnull=True))
        if org_id:
            qs = qs.filter(Q(organization_id=org_id) | Q(organization__isnull=True))
        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(city__icontains=search))
        return Response({
            'success': True,
            'data': PublicSchoolSerializer(qs, many=True).data,
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 2. SCHOOL MASTER CRUD (Super Admin write, authenticated read)
# ═══════════════════════════════════════════════════════════════════════════════

class SchoolListCreateView(APIView):
    """GET, POST /api/v1/incentives/schools/"""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        qs = _scope_by_org(School.objects.select_related('branch', 'created_by'), request.user)
        is_active = request.query_params.get('is_active')
        if is_active is not None:
            qs = qs.filter(is_active=is_active.lower() in ('true', '1', 'yes'))
        branch_id = request.query_params.get('branch_id')
        if branch_id:
            qs = qs.filter(branch_id=branch_id)
        search = (request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(name__icontains=search)
                | Q(city__icontains=search)
                | Q(contact_person__icontains=search)
            )
        return paginate_queryset(qs, request, SchoolSerializer)

    def post(self, request):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can add schools.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        ser = SchoolSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)
        school = ser.save(
            organization=getattr(request.user, 'organization', None),
            created_by=request.user,
        )
        return Response(
            {'success': True, 'message': 'School created.', 'data': SchoolSerializer(school).data},
            status=status.HTTP_201_CREATED,
        )


class SchoolDetailView(APIView):
    """GET, PATCH, DELETE /api/v1/incentives/schools/<uuid:pk>/"""
    permission_classes = [IsAuthenticated]

    def _get_object(self, request, pk):
        qs = _scope_by_org(School.objects.select_related('branch', 'created_by'), request.user)
        return qs.filter(id=pk).first()

    def get(self, request, pk):
        school = self._get_object(request, pk)
        if not school:
            return Response({'success': False, 'message': 'School not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({'success': True, 'data': SchoolSerializer(school).data})

    def patch(self, request, pk):
        if not _is_super_admin(request.user):
            return Response({'success': False, 'message': 'Only Super Admin can update schools.'}, status=status.HTTP_403_FORBIDDEN)
        school = self._get_object(request, pk)
        if not school:
            return Response({'success': False, 'message': 'School not found.'}, status=status.HTTP_404_NOT_FOUND)
        ser = SchoolSerializer(school, data=request.data, partial=True)
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)
        ser.save()
        return Response({'success': True, 'message': 'School updated.', 'data': ser.data})

    def delete(self, request, pk):
        if not _is_super_admin(request.user):
            return Response({'success': False, 'message': 'Only Super Admin can delete schools.'}, status=status.HTTP_403_FORBIDDEN)
        school = self._get_object(request, pk)
        if not school:
            return Response({'success': False, 'message': 'School not found.'}, status=status.HTTP_404_NOT_FOUND)
        school.delete()
        return Response({'success': True, 'message': 'School deleted.'})


# ═══════════════════════════════════════════════════════════════════════════════
# 3. INCENTIVE SOURCE & RULES CRUD (Stage 1 — Super Admin)
# ═══════════════════════════════════════════════════════════════════════════════

class IncentiveSourceListCreateView(APIView):
    """GET, POST /api/v1/incentives/sources/"""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        qs = _scope_by_org(
            IncentiveSource.objects.select_related('school', 'branch', 'created_by').prefetch_related('role_rules'),
            request.user,
        )
        source_type = request.query_params.get('source_type')
        if source_type:
            qs = qs.filter(source_type=source_type)
        is_active = request.query_params.get('is_active')
        if is_active is not None:
            qs = qs.filter(is_active=is_active.lower() in ('true', '1', 'yes'))
        requires_school = request.query_params.get('requires_school')
        if requires_school is not None:
            qs = qs.filter(requires_school=requires_school.lower() in ('true', '1', 'yes'))
        branch_id = request.query_params.get('branch_id')
        if branch_id:
            qs = qs.filter(branch_id=branch_id)
        search = (request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(school__name__icontains=search))
        return paginate_queryset(qs, request, IncentiveSourceSerializer)

    def post(self, request):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can configure incentive sources and rules.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        ser = IncentiveSourceSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)
        source = ser.save(
            organization=getattr(request.user, 'organization', None),
            created_by=request.user,
        )
        return Response(
            {'success': True, 'message': 'Incentive source & rules saved.', 'data': IncentiveSourceSerializer(source).data},
            status=status.HTTP_201_CREATED,
        )


class IncentiveSourceDetailView(APIView):
    """GET, PATCH, DELETE /api/v1/incentives/sources/<uuid:pk>/"""
    permission_classes = [IsAuthenticated]

    def _get_object(self, request, pk):
        qs = _scope_by_org(
            IncentiveSource.objects.select_related('school', 'branch', 'created_by').prefetch_related('role_rules'),
            request.user,
        )
        return qs.filter(id=pk).first()

    def get(self, request, pk):
        source = self._get_object(request, pk)
        if not source:
            return Response({'success': False, 'message': 'Incentive source not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({'success': True, 'data': IncentiveSourceSerializer(source).data})

    def patch(self, request, pk):
        if not _is_super_admin(request.user):
            return Response({'success': False, 'message': 'Only Super Admin can update incentive sources.'}, status=status.HTTP_403_FORBIDDEN)
        source = self._get_object(request, pk)
        if not source:
            return Response({'success': False, 'message': 'Incentive source not found.'}, status=status.HTTP_404_NOT_FOUND)
        ser = IncentiveSourceSerializer(source, data=request.data, partial=True)
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)
        ser.save()
        return Response({'success': True, 'message': 'Incentive source updated.', 'data': ser.data})

    def delete(self, request, pk):
        if not _is_super_admin(request.user):
            return Response({'success': False, 'message': 'Only Super Admin can delete incentive sources.'}, status=status.HTTP_403_FORBIDDEN)
        source = self._get_object(request, pk)
        if not source:
            return Response({'success': False, 'message': 'Incentive source not found.'}, status=status.HTTP_404_NOT_FOUND)
        source.delete()
        return Response({'success': True, 'message': 'Incentive source deleted.'})


# ═══════════════════════════════════════════════════════════════════════════════
# 4. SALES EXCEL LEAD UPLOAD (Stage 2 — Excel Path)
# ═══════════════════════════════════════════════════════════════════════════════

class SalesLeadExcelTemplateView(APIView):
    """GET /api/v1/incentives/leads/excel-template/ — Downloadable Excel template."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Leads Upload'
        headers = [
            'first_name', 'surname', 'phone_student', 'email',
            'course', 'group_module', 'batch_attempt', 'location',
            'source_name', 'source_type', 'school_name', 'note',
        ]
        ws.append(headers)
        ws.append([
            'Aarav', 'Patel', '9876543210', 'aarav@example.com',
            'cseet', 'full', 'june', 'Ahmedabad',
            'DPS Seminar 2026', 'seminar_workshop', 'Delhi Public School', 'Met at career seminar',
        ])

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        response = HttpResponse(
            buf.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = 'attachment; filename="sales_leads_template.xlsx"'
        return response


class SalesLeadExcelUploadView(APIView):
    """
    POST /api/v1/incentives/leads/excel-upload/
    Upload .xlsx / .xls / .csv containing leads with Source & optional School mapping.
    Creates Lead records attributed to the uploading salesperson (or specified sales_person).
    """
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    @staticmethod
    def _parse_rows(file_obj):
        filename = (getattr(file_obj, 'name', '') or '').lower()
        rows = []
        if filename.endswith('.csv'):
            decoded = file_obj.read().decode('utf-8-sig', errors='replace')
            reader = csv.DictReader(io.StringIO(decoded))
            for idx, row in enumerate(reader, start=2):
                normalized = {
                    str(k).strip().lower().replace(' ', '_'): (str(v).strip() if v is not None else '')
                    for k, v in row.items() if k is not None
                }
                rows.append((idx, normalized))
        else:
            import openpyxl
            wb = openpyxl.load_workbook(file_obj, data_only=True)
            ws = wb.active
            iter_rows = list(ws.iter_rows(values_only=True))
            if not iter_rows:
                return []
            headers = [str(h).strip().lower().replace(' ', '_') if h is not None else '' for h in iter_rows[0]]
            for idx, raw_row in enumerate(iter_rows[1:], start=2):
                if all(cell is None or str(cell).strip() == '' for cell in raw_row):
                    continue
                row_dict = {}
                for col_i, header in enumerate(headers):
                    if not header:
                        continue
                    val = raw_row[col_i] if col_i < len(raw_row) else None
                    row_dict[header] = str(val).strip() if val is not None else ''
                rows.append((idx, row_dict))
        return rows

    @staticmethod
    def _resolve_source(row_dict, default_source, sources_by_name, sources_by_type):
        src_name = (row_dict.get('source_name') or row_dict.get('source') or '').strip().lower()
        src_type = (row_dict.get('source_type') or '').strip().lower().replace(' ', '_').replace('/', '_')
        if src_name and src_name in sources_by_name:
            return sources_by_name[src_name]
        # Map friendly labels like "Seminar / Workshop" or "Google Ads"
        alias_map = {
            'social_media': 'social_media',
            'google_ads': 'google_ads',
            'google': 'google_ads',
            'existing_student': 'existing_student',
            'existing': 'existing_student',
            'seminar_workshop': 'seminar_workshop',
            'seminar___workshop': 'seminar_workshop',
            'seminar': 'seminar_workshop',
            'workshop': 'seminar_workshop',
            'other': 'other',
        }
        mapped = alias_map.get(src_type) or alias_map.get(src_name.replace(' ', '_').replace('/', '_'))
        if mapped and mapped in sources_by_type:
            return sources_by_type[mapped]
        return default_source

    def post(self, request):
        role = get_user_role(request.user)
        if not getattr(request.user, 'is_superuser', False) and role not in EXCEL_UPLOAD_ROLES:
            return Response(
                {'success': False, 'message': 'Permission denied for Excel lead upload.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        file_obj = request.FILES.get('file') or request.FILES.get('excel')
        if not file_obj:
            return Response(
                {'success': False, 'message': 'Please upload an Excel (.xlsx) or CSV (.csv) file under key "file".'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        default_source = None
        default_source_id = request.data.get('incentive_source') or request.data.get('source_id')
        if default_source_id:
            default_source = IncentiveSource.objects.filter(id=default_source_id, is_active=True).first()
            if not default_source:
                return Response(
                    {'success': False, 'message': 'Default incentive_source not found or inactive.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        branch = getattr(request.user, 'branch', None)
        branch_id = request.data.get('branch') or request.data.get('branch_id')
        if branch_id:
            from branch.models import Branch
            branch = Branch.objects.filter(id=branch_id).first()

        sales_person = request.user
        sales_person_id = request.data.get('sales_person')
        if sales_person_id:
            sales_person = User.objects.filter(id=sales_person_id).first() or request.user

        # Preload active sources & schools for fast matching
        sources_qs = _scope_by_org(IncentiveSource.objects.filter(is_active=True).select_related('school'), request.user)
        sources_by_name = {s.name.strip().lower(): s for s in sources_qs}
        sources_by_type = {}
        for s in sources_qs:
            sources_by_type.setdefault(s.source_type, s)

        schools_qs = _scope_by_org(School.objects.filter(is_active=True), request.user)
        schools_by_name = {sc.name.strip().lower(): sc for sc in schools_qs}

        try:
            parsed_rows = self._parse_rows(file_obj)
        except Exception as exc:
            return Response(
                {'success': False, 'message': f'Failed to read file: {exc}'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not parsed_rows:
            return Response(
                {'success': False, 'message': 'The uploaded file contains no data rows.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        from leads.models import COURSE_TYPE_CHOICES, GROUP_MODULE_CHOICES, ATTEMPT_TYPE_CHOICES
        from leads.utils import LeadService

        valid_courses = {c[0] for c in COURSE_TYPE_CHOICES}
        valid_groups = {g[0] for g in GROUP_MODULE_CHOICES}
        valid_attempts = {a[0] for a in ATTEMPT_TYPE_CHOICES}

        created_leads = []
        errors = []

        for row_num, row in parsed_rows:
            first_name = (row.get('first_name') or row.get('name') or '').strip()
            phone = (row.get('phone_student') or row.get('phone') or row.get('mobile') or '').strip()
            if not first_name or not phone:
                errors.append({'row': row_num, 'error': 'first_name and phone_student are required.'})
                continue

            source = self._resolve_source(row, default_source, sources_by_name, sources_by_type)
            raw_school = (row.get('school_name') or row.get('school') or '').strip()
            school_obj = schools_by_name.get(raw_school.lower()) if raw_school else None
            school_manual = '' if school_obj else raw_school

            if source and source.requires_school and not school_obj and not school_manual:
                if source.school:
                    school_obj = source.school
                else:
                    errors.append({
                        'row': row_num,
                        'error': f"Source '{source.name}' requires a school_name.",
                    })
                    continue

            course_val = (row.get('course') or 'cseet').strip().lower()
            if course_val not in valid_courses:
                course_val = 'cseet'
            group_val = (row.get('group_module') or '').strip().lower()
            if group_val not in valid_groups:
                group_val = ''
            attempt_val = (row.get('batch_attempt') or '').strip().lower()
            if attempt_val not in valid_attempts:
                attempt_val = ''

            lead_data = {
                'form_type': 'contact',
                'branch': branch,
                'first_name': first_name,
                'surname': (row.get('surname') or row.get('last_name') or '').strip(),
                'phone_student': phone[:15],
                'email': (row.get('email') or '').strip() or None,
                'course': course_val,
                'group_module': group_val,
                'batch_attempt': attempt_val,
                'location': (row.get('location') or row.get('city') or '').strip(),
                'note': (row.get('note') or row.get('notes') or 'Imported via Sales Excel upload.').strip(),
                'consent': True,
                'incentive_source': source,
                'school': school_obj,
                'school_name_manual': school_manual,
                'sales_person': sales_person,
            }

            try:
                lead = LeadService.create_lead(validated_data=lead_data, user=request.user)
                created_leads.append({
                    'row': row_num,
                    'lead_id': lead.id,
                    'name': f"{lead.first_name} {lead.surname}".strip(),
                    'source': source.name if source else None,
                    'school': school_obj.name if school_obj else (school_manual or None),
                })
            except Exception as exc:
                errors.append({'row': row_num, 'error': str(exc)})

        return Response({
            'success': True,
            'message': f"Processed {len(parsed_rows)} row(s): {len(created_leads)} created, {len(errors)} failed.",
            'data': {
                'total_rows': len(parsed_rows),
                'created_count': len(created_leads),
                'error_count': len(errors),
                'created_leads': created_leads,
                'errors': errors,
            },
        }, status=status.HTTP_201_CREATED if created_leads else status.HTTP_400_BAD_REQUEST)


# ═══════════════════════════════════════════════════════════════════════════════
# 5. INCENTIVE ENTRIES, REVIEW & APPROVAL (Stages 4 & 5)
# ═══════════════════════════════════════════════════════════════════════════════

class IncentiveEntryListView(APIView):
    """GET /api/v1/incentives/entries/"""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        qs = IncentiveEntry.objects.select_related(
            'source', 'student', 'admission', 'lead',
            'recipient_user', 'school', 'branch', 'reviewed_by',
        )
        qs = _scope_by_org(qs, request.user)

        if not _is_manager_viewer(request.user):
            # Regular staff see only their own incentive entries
            qs = qs.filter(recipient_user=request.user)
        elif get_user_role(request.user) == 'branch_manager':
            branch_ids = get_user_branch_ids(request.user)
            if branch_ids:
                qs = qs.filter(branch_id__in=branch_ids)

        # Query filters
        for param, lookup in [
            ('status', 'status'),
            ('role_type', 'role_type'),
            ('source', 'source_id'),
            ('school', 'school_id'),
            ('recipient_user', 'recipient_user_id'),
            ('student', 'student_id'),
            ('branch', 'branch_id'),
            ('payout_year', 'payout_year'),
            ('payout_month', 'payout_month'),
        ]:
            val = request.query_params.get(param)
            if val:
                qs = qs.filter(**{lookup: val})

        is_paid = request.query_params.get('is_paid')
        if is_paid is not None:
            qs = qs.filter(is_paid=is_paid.lower() in ('true', '1', 'yes'))

        search = (request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(student__first_name__icontains=search)
                | Q(student__surname__icontains=search)
                | Q(student__admission_number__icontains=search)
                | Q(recipient_user__name__icontains=search)
                | Q(school__name__icontains=search)
                | Q(school_name_manual__icontains=search)
                | Q(source__name__icontains=search)
            )

        return paginate_queryset(qs, request, IncentiveEntrySerializer)


class IncentiveEntryDetailView(APIView):
    """GET, PATCH /api/v1/incentives/entries/<uuid:pk>/"""
    permission_classes = [IsAuthenticated]

    def _get_entry(self, request, pk):
        qs = _scope_by_org(
            IncentiveEntry.objects.select_related(
                'source', 'student', 'admission', 'lead',
                'recipient_user', 'school', 'branch', 'reviewed_by',
            ),
            request.user,
        )
        return qs.filter(id=pk).first()

    def get(self, request, pk):
        entry = self._get_entry(request, pk)
        if not entry:
            return Response({'success': False, 'message': 'Incentive entry not found.'}, status=status.HTTP_404_NOT_FOUND)
        if not _is_manager_viewer(request.user) and entry.recipient_user_id != request.user.id:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        return Response({'success': True, 'data': IncentiveEntrySerializer(entry).data})

    def patch(self, request, pk):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can edit incentive entries.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        entry = self._get_entry(request, pk)
        if not entry:
            return Response({'success': False, 'message': 'Incentive entry not found.'}, status=status.HTTP_404_NOT_FOUND)
        if entry.status != 'pending_approval':
            return Response(
                {'success': False, 'message': f"Cannot edit entry in status '{entry.status}'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        ser = IncentiveEntryUpdateSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        d = ser.validated_data
        if 'recipient_user' in d and entry.role_type != 'school':
            entry.recipient_user = d['recipient_user']
            jd = get_joining_date_for_user(entry.recipient_user)
            cycle = compute_annual_cycle(jd, earned_date=entry.earned_date)
            entry.cycle_start_date = cycle['cycle_start_date']
            entry.cycle_end_date = cycle['cycle_end_date']
            entry.payout_month = cycle['payout_month']
            entry.payout_year = cycle['payout_year']
        if 'school' in d and entry.role_type == 'school':
            entry.school = d['school']
        if 'school_name_manual' in d and entry.role_type == 'school':
            entry.school_name_manual = d['school_name_manual'].strip()
        if 'amount' in d:
            entry.amount = d['amount']
        if 'review_notes' in d:
            entry.review_notes = d['review_notes']

        entry.save()
        return Response({
            'success': True,
            'message': 'Incentive entry updated.',
            'data': IncentiveEntrySerializer(entry).data,
        })


class IncentiveEntryApproveView(APIView):
    """POST /api/v1/incentives/entries/<uuid:pk>/approve/ — Super Admin approves entry."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can approve incentives.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        entry = _scope_by_org(
            IncentiveEntry.objects.select_related('student', 'recipient_user', 'school', 'source'),
            request.user,
        ).filter(id=pk).first()
        if not entry:
            return Response({'success': False, 'message': 'Incentive entry not found.'}, status=status.HTTP_404_NOT_FOUND)

        ser = IncentiveApproveSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        d = ser.validated_data
        try:
            entry = approve_incentive_entry(
                entry=entry,
                reviewer=request.user,
                recipient_user=d.get('recipient_user'),
                school=d.get('school'),
                school_name_manual=d.get('school_name_manual'),
                amount=d.get('amount'),
                review_notes=d.get('review_notes', ''),
            )
        except ValueError as exc:
            return Response({'success': False, 'message': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'success': True,
            'message': f"Incentive approved (status: {entry.get_status_display()}).",
            'data': IncentiveEntrySerializer(entry).data,
        })


class IncentiveEntryRejectView(APIView):
    """POST /api/v1/incentives/entries/<uuid:pk>/reject/ — Super Admin rejects entry."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can reject incentives.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        entry = _scope_by_org(IncentiveEntry.objects.all(), request.user).filter(id=pk).first()
        if not entry:
            return Response({'success': False, 'message': 'Incentive entry not found.'}, status=status.HTTP_404_NOT_FOUND)

        ser = IncentiveRejectSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        try:
            entry = reject_incentive_entry(
                entry=entry,
                reviewer=request.user,
                rejection_reason=ser.validated_data.get('rejection_reason', ''),
            )
        except ValueError as exc:
            return Response({'success': False, 'message': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'success': True,
            'message': 'Incentive entry rejected.',
            'data': IncentiveEntrySerializer(entry).data,
        })


class IncentiveBulkReviewView(APIView):
    """POST /api/v1/incentives/entries/bulk-review/ — Super Admin bulk approve/reject."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can review incentives.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        ser = IncentiveBulkReviewSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        d = ser.validated_data
        qs = _scope_by_org(IncentiveEntry.objects.filter(status='pending_approval'), request.user)
        if d.get('entry_ids'):
            qs = qs.filter(id__in=d['entry_ids'])
        if d.get('student_id'):
            qs = qs.filter(student_id=d['student_id'])

        processed = []
        for entry in qs.select_related('student', 'recipient_user', 'school', 'source'):
            if d['action'] == 'approve':
                approve_incentive_entry(entry, request.user, review_notes=d.get('review_notes', ''))
            else:
                reject_incentive_entry(entry, request.user, rejection_reason=d.get('rejection_reason', ''))
            processed.append(entry)

        return Response({
            'success': True,
            'message': f"{len(processed)} incentive entry/entries {d['action']}d.",
            'count': len(processed),
            'data': IncentiveEntrySerializer(processed, many=True).data,
        })


class CalculateStudentIncentivesView(APIView):
    """POST /api/v1/incentives/calculate/<uuid:student_id>/ — Manually trigger calculation."""
    permission_classes = [IsAuthenticated]

    def post(self, request, student_id):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can manually trigger incentive calculations.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        from students.models import Student
        student = Student.objects.select_related('admission', 'admission__lead', 'branch').filter(id=student_id).first()
        if not student:
            return Response({'success': False, 'message': 'Student not found.'}, status=status.HTTP_404_NOT_FOUND)

        force = str(request.data.get('force', False)).lower() in ('true', '1', 'yes')
        entries = calculate_incentives_for_student(student, acting_user=request.user, force_recalculate=force)
        return Response({
            'success': True,
            'message': f"Generated {len(entries)} incentive entry/entries for {student.full_name}.",
            'count': len(entries),
            'data': IncentiveEntrySerializer(entries, many=True).data,
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 6. ANNUAL RELEASE, SCHOOL PAYOUT LEDGER, WHATSAPP & DASHBOARDS (Stage 6)
# ═══════════════════════════════════════════════════════════════════════════════

class ReleaseDueIncentivesView(APIView):
    """POST /api/v1/incentives/release-due/ — Release approved incentives whose 13th-month cycle completed."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can trigger annual incentive release.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        year = request.data.get('year')
        month = request.data.get('month')
        user_id = request.data.get('user_id')
        branch_id = request.data.get('branch_id')

        target_user = User.objects.filter(id=user_id).first() if user_id else None
        branch = None
        if branch_id:
            from branch.models import Branch
            branch = Branch.objects.filter(id=branch_id).first()

        org = getattr(request.user, 'organization', None) if not getattr(request.user, 'is_superuser', False) else None
        released = release_due_incentives(
            year=year,
            month=month,
            user=target_user,
            branch=branch,
            organization=org,
            send_notifications=True,
        )
        total_amount = sum((e.amount for e in released), Decimal('0.00'))
        return Response({
            'success': True,
            'message': f"Released {len(released)} incentive entry/entries totaling ₹{total_amount}.",
            'count': len(released),
            'total_amount': str(total_amount),
            'data': IncentiveEntrySerializer(released, many=True).data,
        })


class SchoolPayoutLedgerView(APIView):
    """GET /api/v1/incentives/school-payouts/ — School incentive ledger & summary."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _is_manager_viewer(request.user):
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        qs = _scope_by_org(
            IncentiveEntry.objects.filter(role_type='school').select_related('school', 'student', 'source', 'branch'),
            request.user,
        )
        school_id = request.query_params.get('school_id')
        if school_id:
            qs = qs.filter(school_id=school_id)
        status_filter = request.query_params.get('status')
        if status_filter:
            qs = qs.filter(status=status_filter)

        # Group totals by school name
        summary_map = {}
        for entry in qs:
            key = str(entry.school_id) if entry.school_id else f"manual:{entry.school_name_manual.lower()}"
            if key not in summary_map:
                summary_map[key] = {
                    'school_id': str(entry.school_id) if entry.school_id else None,
                    'school_name': entry.recipient_display_name,
                    'entries_count': 0,
                    'pending_approval_amount': Decimal('0.00'),
                    'approved_amount': Decimal('0.00'),
                    'payable_amount': Decimal('0.00'),
                    'paid_amount': Decimal('0.00'),
                    'total_eligible_amount': Decimal('0.00'),
                }
            bucket = summary_map[key]
            bucket['entries_count'] += 1
            if entry.status == 'pending_approval':
                bucket['pending_approval_amount'] += entry.amount
            elif entry.status == 'approved':
                bucket['approved_amount'] += entry.amount
                bucket['total_eligible_amount'] += entry.amount
            elif entry.status == 'payable':
                bucket['payable_amount'] += entry.amount
                bucket['total_eligible_amount'] += entry.amount
            elif entry.status == 'paid':
                bucket['paid_amount'] += entry.amount
                bucket['total_eligible_amount'] += entry.amount

        schools_summary = [
            {
                **v,
                'pending_approval_amount': str(v['pending_approval_amount']),
                'approved_amount': str(v['approved_amount']),
                'payable_amount': str(v['payable_amount']),
                'paid_amount': str(v['paid_amount']),
                'total_eligible_amount': str(v['total_eligible_amount']),
            }
            for v in summary_map.values()
        ]

        return Response({
            'success': True,
            'data': {
                'schools_summary': schools_summary,
                'entries': IncentiveEntrySerializer(qs, many=True).data,
            },
        })


class SchoolPayoutMarkPaidView(APIView):
    """POST /api/v1/incentives/school-payouts/<uuid:pk>/mark-paid/ — Settle a school incentive."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can settle school payouts.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        entry = _scope_by_org(
            IncentiveEntry.objects.filter(role_type='school'),
            request.user,
        ).filter(id=pk).first()
        if not entry:
            return Response({'success': False, 'message': 'School incentive entry not found.'}, status=status.HTTP_404_NOT_FOUND)
        if entry.status not in ('approved', 'payable'):
            return Response(
                {'success': False, 'message': f"Entry must be 'approved' or 'payable' before marking paid (current: {entry.status})."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        ser = SchoolPayoutMarkPaidSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        now = timezone.now()
        entry.status = 'paid'
        entry.is_paid = True
        entry.paid_at = now
        if not entry.released_at:
            entry.released_at = now
        entry.payment_reference = ser.validated_data.get('payment_reference', '')
        if ser.validated_data.get('review_notes'):
            entry.review_notes = ser.validated_data['review_notes']
        entry.save()

        return Response({
            'success': True,
            'message': 'School incentive marked as paid.',
            'data': IncentiveEntrySerializer(entry).data,
        })


class IncentiveWhatsAppNotifyView(APIView):
    """POST /api/v1/incentives/notify-whatsapp/ — Send WhatsApp salary + incentive notice on demand."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can dispatch incentive WhatsApp alerts.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        from payroll.models import PaySlip

        payslip_id = request.data.get('payslip_id')
        payroll_run_id = request.data.get('payroll_run_id')
        if not payslip_id and not payroll_run_id:
            return Response(
                {'success': False, 'message': 'Provide either payslip_id or payroll_run_id.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        qs = PaySlip.objects.select_related('payroll_run', 'user', 'faculty__user').prefetch_related('incentive_entries')
        if payslip_id:
            qs = qs.filter(id=payslip_id)
        if payroll_run_id:
            qs = qs.filter(payroll_run_id=payroll_run_id, incentive_amount__gt=0)

        sent_count = 0
        for ps in qs:
            if send_incentive_payout_whatsapp(ps):
                sent_count += 1

        return Response({
            'success': True,
            'message': f"Dispatched WhatsApp incentive notification for {sent_count} payslip(s).",
            'sent_count': sent_count,
        })


class IncentiveDashboardView(APIView):
    """GET /api/v1/incentives/dashboard/ — High-level incentive metrics for admins."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _is_manager_viewer(request.user):
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        qs = _scope_by_org(IncentiveEntry.objects.all(), request.user)
        if get_user_role(request.user) == 'branch_manager':
            branch_ids = get_user_branch_ids(request.user)
            if branch_ids:
                qs = qs.filter(branch_id__in=branch_ids)

        status_summary = {}
        for st_code, st_label in IncentiveEntry._meta.get_field('status').choices:
            agg = qs.filter(status=st_code).aggregate(count=Count('id'), total=Sum('amount'))
            status_summary[st_code] = {
                'label': st_label,
                'count': agg['count'] or 0,
                'total_amount': str((agg['total'] or Decimal('0.00')).quantize(Decimal('0.01'))),
            }

        role_breakdown = list(
            qs.exclude(status='rejected')
            .values('role_type')
            .annotate(count=Count('id'), total_amount=Sum('amount'))
            .order_by('role_type')
        )
        for item in role_breakdown:
            item['total_amount'] = str((item['total_amount'] or Decimal('0.00')).quantize(Decimal('0.01')))

        upcoming_payouts = list(
            qs.filter(status__in=('approved', 'payable'))
            .exclude(role_type='school')
            .values('payout_year', 'payout_month')
            .annotate(count=Count('id'), total_amount=Sum('amount'))
            .order_by('payout_year', 'payout_month')
        )
        for item in upcoming_payouts:
            item['total_amount'] = str((item['total_amount'] or Decimal('0.00')).quantize(Decimal('0.01')))
            if item['payout_month'] and item['payout_year']:
                item['label'] = f"{calendar.month_name[item['payout_month']]} {item['payout_year']}"

        return Response({
            'success': True,
            'data': {
                'status_summary': status_summary,
                'role_breakdown': role_breakdown,
                'upcoming_annual_payouts': upcoming_payouts,
                'active_sources_count': _scope_by_org(IncentiveSource.objects.filter(is_active=True), request.user).count(),
                'active_schools_count': _scope_by_org(School.objects.filter(is_active=True), request.user).count(),
            },
        })


class MyIncentivesView(APIView):
    """GET /api/v1/incentives/my-incentives/ — Logged-in employee's annual cycle & incentives."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        joining_date = get_joining_date_for_user(user)
        current_cycle = compute_annual_cycle(joining_date, earned_date=timezone.localdate())

        qs = IncentiveEntry.objects.filter(
            recipient_user=user,
        ).exclude(role_type='school').select_related('source', 'student', 'admission', 'payroll_run', 'payslip')

        status_filter = request.query_params.get('status')
        if status_filter:
            qs = qs.filter(status=status_filter)

        all_user_qs = IncentiveEntry.objects.filter(recipient_user=user).exclude(role_type='school')
        totals = {}
        for st_code in ('pending_approval', 'approved', 'payable', 'paid', 'rejected'):
            agg = all_user_qs.filter(status=st_code).aggregate(count=Count('id'), total=Sum('amount'))
            totals[st_code] = {
                'count': agg['count'] or 0,
                'amount': str((agg['total'] or Decimal('0.00')).quantize(Decimal('0.01'))),
            }

        payout_label = (
            f"{calendar.month_name[current_cycle['payout_month']]} {current_cycle['payout_year']}"
            if current_cycle.get('payout_month') and current_cycle.get('payout_year')
            else None
        )

        return Response({
            'success': True,
            'data': {
                'joining_date': str(joining_date) if joining_date else None,
                'current_cycle': {
                    'cycle_start_date': str(current_cycle['cycle_start_date']),
                    'cycle_end_date': str(current_cycle['cycle_end_date']),
                    'payout_month': current_cycle['payout_month'],
                    'payout_year': current_cycle['payout_year'],
                    'payout_label': payout_label,
                },
                'summary': totals,
                'entries': IncentiveEntrySerializer(qs, many=True).data,
            },
        })
