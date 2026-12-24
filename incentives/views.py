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
from incentives.models import (
    EXTERNAL_PAYOUT_ROLES,
    NON_STAFF_ROLES,
    IncentiveBreakdown,
    IncentiveEntry,
    IncentiveSource,
    School,
    SOURCE_TYPE_CHOICES,
)
from incentives.serializers import (
    IncentiveApproveSerializer,
    IncentiveBreakdownSerializer,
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
    apply_breakdown_to_sources,
    approve_incentive_entry,
    calculate_incentives_for_student,
    compute_annual_cycle,
    get_joining_date_for_user,
    is_student_institute_fee_fully_paid,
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
        qs = IncentiveSource.objects.filter(is_active=True).select_related('school').prefetch_related('schools')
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
    """
    GET /api/v1/incentives/public/schools/
    Active schools dropdown for Contact / Inquiry / Admission forms.
    Supports optional `?source_id=<SOURCE_UUID>` so selecting a Seminar source
    returns the schools configured for that seminar (falling back to all active
    schools for the branch/org if no specific schools are linked on that source).
    """
    permission_classes = [AllowAny]

    def get(self, request):
        qs = School.objects.filter(is_active=True)
        source_id = request.query_params.get('source_id')
        if source_id:
            src = IncentiveSource.objects.filter(id=source_id, is_active=True).select_related('school').prefetch_related('schools').first()
            if src:
                effective_ids = [s.id for s in src.get_effective_schools()]
                qs = qs.filter(id__in=effective_ids)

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
        qs = _scope_by_org(
            School.objects.select_related(
                'branch', 'created_by', 'seminar_taken_by', 'seminar_reference_by'
            ).prefetch_related('contact_persons'),
            request.user,
        )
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
                | Q(contact_persons__name__icontains=search)
                | Q(contact_persons__phone__icontains=search)
            ).distinct()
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
        qs = _scope_by_org(
            School.objects.select_related(
                'branch', 'created_by', 'seminar_taken_by', 'seminar_reference_by'
            ).prefetch_related('contact_persons'),
            request.user,
        )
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


# Fixed column schema for School Bulk Excel Upload & Template (supports up to 3 contact persons)
SCHOOL_EXCEL_COLUMNS = [
    'name',
    'city',
    'address',
    'google_map_link',
    'contact_person_1',
    'contact_phone_1',
    'contact_email_1',
    'contact_person_2',
    'contact_phone_2',
    'contact_email_2',
    'contact_person_3',
    'contact_phone_3',
    'contact_email_3',
    'payout_to',
    'agent_name',
    'agent_contact',
    'seminar_taken_by',
    'seminar_reference_by',
    'commission_slab_1_to_5',
    'commission_slab_6_to_10',
    'commission_slab_above_10',
    'bonus_pct_twelfth_90_plus',
    'bonus_pct_twelfth_80_to_90',
    'bonus_pct_cbse',
    'bonus_pct_english_medium',
    'is_active',
]

SCHOOL_EXCEL_CONTACT_COLUMNS = {
    'contact_person_1', 'contact_phone_1', 'contact_email_1',
    'contact_person_2', 'contact_phone_2', 'contact_email_2',
    'contact_person_3', 'contact_phone_3', 'contact_email_3',
}

SCHOOL_EXCEL_LEGACY_HEADER_ALIASES = {
    'contact_person': 'contact_person_1',
    'contact_phone': 'contact_phone_1',
    'contact_email': 'contact_email_1',
}

SCHOOL_EXCEL_REQUIRED_COLUMNS = ['name']


class SchoolExcelTemplateView(APIView):
    """
    GET /api/v1/incentives/schools/excel-template/
    Download the fixed-format Excel template (.xlsx) for bulk uploading schools
    with up to 3 contact persons, agent details, payout destination, tiered
    commission slabs, and priority bonuses.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        import openpyxl
        from openpyxl.styles import Alignment, Font, PatternFill

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Schools'

        header_fill = PatternFill(start_color='1F4E78', end_color='1F4E78', fill_type='solid')
        header_font = Font(color='FFFFFF', bold=True)

        ws.append(SCHOOL_EXCEL_COLUMNS)
        for col_idx, col_name in enumerate(SCHOOL_EXCEL_COLUMNS, start=1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal='center', vertical='center')
            ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = max(len(col_name) + 4, 18)

        # Sample rows showing 2 & 3 contact persons and both 'school' and 'agent' payout configurations
        ws.append([
            'Delhi Public School', 'Ahmedabad', 'Bopal, Ahmedabad', 'https://maps.google.com/?q=DPS+Bopal+Ahmedabad',
            'Principal Verma', '9876543200', 'principal@dps.edu',
            'Coordinator Joshi', '9876543205', 'coordinator@dps.edu',
            '', '', '',
            'school', '', '',
            '', '',
            3000, 4000, 5000,
            10, 8, 15, 5,
            'true',
        ])
        ws.append([
            'Udgam School for Children', 'Ahmedabad', 'Thaltej, Ahmedabad', 'https://maps.google.com/?q=Udgam+School+Ahmedabad',
            'Coordinator Shah', '9876543201', 'info@udgam.edu',
            'Vice Principal Patel', '9876543202', 'vp@udgam.edu',
            'Admin Mehta', '9876543203', 'admin@udgam.edu',
            'agent', 'Ramesh Agent', '9898001122',
            '', '',
            3000, 4000, 5000,
            10, 8, 15, 5,
            'true',
        ])
        ws.freeze_panes = 'A2'

        # Sheet 2: Format Instructions
        ws_help = wb.create_sheet(title='Instructions')
        ws_help.append(['Column', 'Required', 'Allowed Values / Description'])
        for col_idx in range(1, 4):
            cell = ws_help.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
        instructions = [
            ('name', 'Yes', 'School name (must be unique per organization unless update_existing=true)'),
            ('city', 'No', 'City name'),
            ('address', 'No', 'Full street address'),
            ('google_map_link', 'No', 'Google Maps URL for the school location (e.g. https://maps.google.com/?q=...)'),
            ('contact_person_1', 'No', 'Contact Person 1 name (required if contact_phone_1 or contact_email_1 is given)'),
            ('contact_phone_1', 'No', 'Contact Person 1 phone (max 20 chars)'),
            ('contact_email_1', 'No', 'Contact Person 1 valid email address'),
            ('contact_person_2', 'No', 'Contact Person 2 name (required if contact_phone_2 or contact_email_2 is given)'),
            ('contact_phone_2', 'No', 'Contact Person 2 phone (max 20 chars)'),
            ('contact_email_2', 'No', 'Contact Person 2 valid email address'),
            ('contact_person_3', 'No', 'Contact Person 3 name (required if contact_phone_3 or contact_email_3 is given)'),
            ('contact_phone_3', 'No', 'Contact Person 3 phone (max 20 chars)'),
            ('contact_email_3', 'No', 'Contact Person 3 valid email address'),
            ('payout_to', 'No', "'school' or 'agent' (defaults to 'school')"),
            ('agent_name', 'Conditional', "Required when payout_to = 'agent'"),
            ('agent_contact', 'No', 'Agent phone number (max 20 chars)'),
            ('seminar_taken_by', 'No', 'Internal ERP user who took the seminar — enter full name, email, employee_id, or username'),
            ('seminar_reference_by', 'No', 'Internal ERP user who referred the seminar — enter full name, email, employee_id, or username'),
            ('commission_slab_1_to_5', 'No', 'Base commission amount for 1 to 5 enrolled students (>= 0, e.g. 3000)'),
            ('commission_slab_6_to_10', 'No', 'Base commission amount for 6 to 10 enrolled students (>= 0, e.g. 4000)'),
            ('commission_slab_above_10', 'No', 'Base commission amount for > 10 enrolled students (>= 0, e.g. 5000)'),
            ('bonus_pct_twelfth_90_plus', 'No', 'Priority 1: % increase in commission if 12th >= 90% (0 to 100, e.g. 10)'),
            ('bonus_pct_twelfth_80_to_90', 'No', 'Priority 2: % increase in commission if 12th is 80% to <90% (0 to 100, e.g. 8)'),
            ('bonus_pct_cbse', 'No', 'Priority 3: % increase in commission if CBSE board (0 to 100, e.g. 15)'),
            ('bonus_pct_english_medium', 'No', 'Priority 4: % increase in commission if English medium (0 to 100, e.g. 5)'),
            ('is_active', 'No', "'true' or 'false' (defaults to 'true')"),
        ]
        for row in instructions:
            ws_help.append(list(row))
        ws_help.column_dimensions['A'].width = 28
        ws_help.column_dimensions['B'].width = 14
        ws_help.column_dimensions['C'].width = 80

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        response = HttpResponse(
            buf.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = 'attachment; filename="schools_bulk_upload_template.xlsx"'
        return response


class SchoolExcelUploadView(APIView):
    """
    POST /api/v1/incentives/schools/excel-upload/
    Super Admin bulk uploads schools using the fixed Excel (.xlsx) or CSV (.csv) format
    (supports up to 3 contact persons per school).

    Multipart form-data parameters:
      - file (required): .xlsx or .csv file matching SCHOOL_EXCEL_COLUMNS
      - branch / branch_id (optional): Branch UUID to assign to uploaded schools
      - source_id (optional): Seminar IncentiveSource UUID to auto-link all uploaded schools
      - update_existing (optional, default false): If true, updates existing schools matched by name
    """
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    @staticmethod
    def _normalize_headers(raw_headers):
        normalized = [str(h).strip().lower().replace(' ', '_') for h in raw_headers if h is not None and str(h).strip()]
        existing = set(normalized)
        mapped = []
        for h in normalized:
            alias = SCHOOL_EXCEL_LEGACY_HEADER_ALIASES.get(h)
            if alias and alias not in existing:
                mapped.append(alias)
                existing.add(alias)
            else:
                mapped.append(h)
        return mapped

    @classmethod
    def _parse_file(cls, file_obj):
        filename = (getattr(file_obj, 'name', '') or '').lower()
        if filename.endswith('.csv'):
            decoded = file_obj.read().decode('utf-8-sig', errors='replace')
            reader = csv.DictReader(io.StringIO(decoded))
            raw_fieldnames = [h for h in (reader.fieldnames or []) if h is not None and str(h).strip()]
            headers = cls._normalize_headers(raw_fieldnames)
            key_map = dict(zip(raw_fieldnames, headers))
            rows = []
            for idx, row in enumerate(reader, start=2):
                normalized = {
                    key_map[k]: (str(v).strip() if v is not None else '')
                    for k, v in row.items() if k in key_map
                }
                if all(v == '' for v in normalized.values()):
                    continue
                rows.append((idx, normalized))
            return headers, rows

        import openpyxl
        wb = openpyxl.load_workbook(file_obj, data_only=True)
        ws = wb['Schools'] if 'Schools' in wb.sheetnames else wb.active
        iter_rows = list(ws.iter_rows(values_only=True))
        if not iter_rows:
            return [], []
        headers = cls._normalize_headers(iter_rows[0])
        rows = []
        for idx, raw_row in enumerate(iter_rows[1:], start=2):
            if all(cell is None or str(cell).strip() == '' for cell in raw_row):
                continue
            row_dict = {}
            for col_i, header in enumerate(headers):
                val = raw_row[col_i] if col_i < len(raw_row) else None
                row_dict[header] = str(val).strip() if val is not None else ''
            rows.append((idx, row_dict))
        return headers, rows

    @staticmethod
    def _parse_decimal(raw_val, field_name, min_val=Decimal('0.00'), max_val=None):
        if raw_val in (None, ''):
            return Decimal('0.00')
        try:
            val = Decimal(str(raw_val).replace(',', '').strip())
        except Exception:
            raise ValueError(f"Invalid numeric value for '{field_name}': '{raw_val}'.")
        if val < min_val:
            raise ValueError(f"'{field_name}' must be >= {min_val}.")
        if max_val is not None and val > max_val:
            raise ValueError(f"'{field_name}' must be <= {max_val}.")
        return val.quantize(Decimal('0.01'))

    def post(self, request):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can bulk upload schools.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        file_obj = request.FILES.get('file') or request.FILES.get('excel')
        if not file_obj:
            return Response(
                {
                    'success': False,
                    'message': 'Please upload an Excel (.xlsx) or CSV (.csv) file under key "file".',
                    'expected_columns': SCHOOL_EXCEL_COLUMNS,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            headers, parsed_rows = self._parse_file(file_obj)
        except Exception as exc:
            return Response(
                {
                    'success': False,
                    'message': f'Failed to read file: {exc}',
                    'expected_columns': SCHOOL_EXCEL_COLUMNS,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Strict fixed-format header validation
        missing_required = [c for c in SCHOOL_EXCEL_REQUIRED_COLUMNS if c not in headers]
        unknown_columns = [h for h in headers if h not in SCHOOL_EXCEL_COLUMNS]
        if missing_required or unknown_columns:
            err_parts = []
            if missing_required:
                err_parts.append(f"Missing required column(s): {', '.join(missing_required)}")
            if unknown_columns:
                err_parts.append(f"Invalid/unknown column(s): {', '.join(unknown_columns)}")
            return Response(
                {
                    'success': False,
                    'message': 'Uploaded file does not match the fixed school Excel format. ' + '; '.join(err_parts),
                    'expected_columns': SCHOOL_EXCEL_COLUMNS,
                    'received_columns': headers,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not parsed_rows:
            return Response(
                {'success': False, 'message': 'The uploaded file contains no data rows.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        branch = getattr(request.user, 'branch', None)
        branch_id = request.data.get('branch') or request.data.get('branch_id')
        if branch_id:
            from branch.models import Branch
            branch = Branch.objects.filter(id=branch_id).first()

        link_source = None
        source_id = request.data.get('source_id') or request.data.get('incentive_source')
        if source_id:
            link_source = _scope_by_org(IncentiveSource.objects.all(), request.user).filter(id=source_id).first()
            if not link_source:
                return Response(
                    {'success': False, 'message': 'Specified source_id not found.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        update_existing = str(request.data.get('update_existing', 'false')).lower() in ('true', '1', 'yes')
        org = getattr(request.user, 'organization', None)

        existing_by_name = {
            s.name.strip().lower(): s
            for s in _scope_by_org(School.objects.all(), request.user)
        }
        headers_set = set(headers)
        seen_in_file = set()

        # Preload active internal ERP users for matching seminar_taken_by & seminar_reference_by
        erp_users = list(
            _scope_by_org(
                User.objects.filter(is_active=True).exclude(role__in=NON_STAFF_ROLES),
                request.user,
            )
        )
        users_by_exact = {}
        users_by_name = {}
        for u in erp_users:
            users_by_exact[str(u.id).lower()] = u
            if getattr(u, 'employee_id', None):
                users_by_exact[str(u.employee_id).strip().lower()] = u
            if getattr(u, 'email', None):
                users_by_exact[str(u.email).strip().lower()] = u
            if getattr(u, 'username', None):
                users_by_exact[str(u.username).strip().lower()] = u
            if getattr(u, 'name', None):
                norm_name = ' '.join(str(u.name).strip().lower().split())
                if norm_name:
                    users_by_name.setdefault(norm_name, []).append(u)

        def _resolve_erp_user(raw_val, field_name):
            val = (raw_val or '').strip()
            if not val:
                return None
            key = val.lower()
            if key in users_by_exact:
                return users_by_exact[key]
            norm_name = ' '.join(key.split())
            matches = users_by_name.get(norm_name, [])
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise ValueError(
                    f"Multiple ERP users named '{val}' found for '{field_name}'. "
                    "Please enter their email or employee_id instead."
                )
            raise ValueError(f"Internal ERP user '{val}' not found for '{field_name}'.")

        created_schools = []
        updated_schools = []
        errors = []
        linked_school_objs = []

        for row_num, row in parsed_rows:
            name = (row.get('name') or '').strip()
            if not name:
                errors.append({'row': row_num, 'error': "Column 'name' is required."})
                continue

            name_key = name.lower()
            if name_key in seen_in_file:
                errors.append({'row': row_num, 'error': f"Duplicate school '{name}' inside the uploaded file."})
                continue
            seen_in_file.add(name_key)

            existing_school = existing_by_name.get(name_key)
            if existing_school and not update_existing:
                errors.append({
                    'row': row_num,
                    'error': f"School '{name}' already exists (pass update_existing=true to update).",
                })
                continue

            # Resolve payout_to & agent_name (preserving existing values on partial updates)
            if 'payout_to' in headers_set:
                payout_to = (row.get('payout_to') or 'school').strip().lower()
            elif existing_school:
                payout_to = existing_school.payout_to
            else:
                payout_to = 'school'

            if payout_to not in ('school', 'agent'):
                errors.append({'row': row_num, 'error': f"Invalid payout_to '{payout_to}'. Must be 'school' or 'agent'."})
                continue

            if 'agent_name' in headers_set:
                agent_name = (row.get('agent_name') or '').strip()
            elif existing_school:
                agent_name = existing_school.agent_name
            else:
                agent_name = ''

            if payout_to == 'agent' and not agent_name:
                errors.append({'row': row_num, 'error': "agent_name is required when payout_to is 'agent'."})
                continue

            try:
                slab_1_5 = self._parse_decimal(row.get('commission_slab_1_to_5'), 'commission_slab_1_to_5') if 'commission_slab_1_to_5' in headers_set else Decimal('0.00')
                slab_6_10 = self._parse_decimal(row.get('commission_slab_6_to_10'), 'commission_slab_6_to_10') if 'commission_slab_6_to_10' in headers_set else Decimal('0.00')
                slab_above_10 = self._parse_decimal(row.get('commission_slab_above_10'), 'commission_slab_above_10') if 'commission_slab_above_10' in headers_set else Decimal('0.00')
                bonus_90 = self._parse_decimal(row.get('bonus_pct_twelfth_90_plus'), 'bonus_pct_twelfth_90_plus', max_val=Decimal('100.00')) if 'bonus_pct_twelfth_90_plus' in headers_set else Decimal('0.00')
                bonus_80_90 = self._parse_decimal(row.get('bonus_pct_twelfth_80_to_90'), 'bonus_pct_twelfth_80_to_90', max_val=Decimal('100.00')) if 'bonus_pct_twelfth_80_to_90' in headers_set else Decimal('0.00')
                bonus_cbse = self._parse_decimal(row.get('bonus_pct_cbse'), 'bonus_pct_cbse', max_val=Decimal('100.00')) if 'bonus_pct_cbse' in headers_set else Decimal('0.00')
                bonus_eng = self._parse_decimal(row.get('bonus_pct_english_medium'), 'bonus_pct_english_medium', max_val=Decimal('100.00')) if 'bonus_pct_english_medium' in headers_set else Decimal('0.00')
                seminar_taken_by_user = _resolve_erp_user(row.get('seminar_taken_by'), 'seminar_taken_by') if 'seminar_taken_by' in headers_set else None
                seminar_reference_by_user = _resolve_erp_user(row.get('seminar_reference_by'), 'seminar_reference_by') if 'seminar_reference_by' in headers_set else None
            except ValueError as exc:
                errors.append({'row': row_num, 'error': str(exc)})
                continue

            raw_active = (row.get('is_active') or 'true').strip().lower()
            is_active = raw_active not in ('false', '0', 'no')

            # Parse up to 3 contact persons from Excel
            has_contact_columns = bool(headers_set & SCHOOL_EXCEL_CONTACT_COLUMNS)
            contact_persons = []
            contact_err = None
            for slot in (1, 2, 3):
                cp_name = (row.get(f'contact_person_{slot}') or '').strip()
                cp_phone = (row.get(f'contact_phone_{slot}') or '').strip()[:20]
                cp_email = (row.get(f'contact_email_{slot}') or '').strip()
                if cp_name or cp_phone or cp_email:
                    if not cp_name:
                        contact_err = (
                            f"contact_person_{slot} is required when "
                            f"contact_phone_{slot} or contact_email_{slot} is provided."
                        )
                        break
                    contact_persons.append({
                        'name': cp_name,
                        'phone': cp_phone,
                        'email': cp_email,
                    })
            if contact_err:
                errors.append({'row': row_num, 'error': contact_err})
                continue

            primary_cp = contact_persons[0] if contact_persons else {}

            full_payload = {
                'branch': branch.id if branch else None,
                'name': name,
                'city': (row.get('city') or '').strip(),
                'address': (row.get('address') or '').strip(),
                'google_map_link': (row.get('google_map_link') or '').strip()[:500],
                'contact_person': primary_cp.get('name', ''),
                'contact_phone': primary_cp.get('phone', ''),
                'contact_email': primary_cp.get('email', ''),
                'contact_persons': contact_persons,
                'payout_to': payout_to,
                'agent_name': agent_name,
                'agent_contact': (row.get('agent_contact') or '').strip()[:20],
                'seminar_taken_by': seminar_taken_by_user.id if seminar_taken_by_user else None,
                'seminar_reference_by': seminar_reference_by_user.id if seminar_reference_by_user else None,
                'commission_slab_1_to_5': slab_1_5,
                'commission_slab_6_to_10': slab_6_10,
                'commission_slab_above_10': slab_above_10,
                'bonus_pct_twelfth_90_plus': bonus_90,
                'bonus_pct_twelfth_80_to_90': bonus_80_90,
                'bonus_pct_cbse': bonus_cbse,
                'bonus_pct_english_medium': bonus_eng,
                'is_active': is_active,
            }

            if existing_school:
                # Only update columns actually present in the uploaded file (+ branch if explicitly passed)
                update_payload = {k: v for k, v in full_payload.items() if k in headers_set}
                if has_contact_columns:
                    update_payload['contact_persons'] = contact_persons
                if branch_id:
                    update_payload['branch'] = branch.id if branch else None
                ser = SchoolSerializer(existing_school, data=update_payload, partial=True)
                if not ser.is_valid():
                    errors.append({'row': row_num, 'error': ser.errors})
                    continue
                school_obj = ser.save()
                updated_schools.append(SchoolSerializer(school_obj).data)
                linked_school_objs.append(school_obj)
            else:
                ser = SchoolSerializer(data=full_payload)
                if not ser.is_valid():
                    errors.append({'row': row_num, 'error': ser.errors})
                    continue
                school_obj = ser.save(organization=org, created_by=request.user)
                existing_by_name[name_key] = school_obj
                created_schools.append(SchoolSerializer(school_obj).data)
                linked_school_objs.append(school_obj)

        # Auto-link uploaded schools to the specified Seminar source if requested
        if link_source and link_source.requires_school and linked_school_objs:
            link_source.schools.add(*linked_school_objs)

        ok_any = bool(created_schools or updated_schools)
        return Response(
            {
                'success': ok_any,
                'message': (
                    f"Processed {len(parsed_rows)} row(s): "
                    f"{len(created_schools)} created, {len(updated_schools)} updated, {len(errors)} failed."
                ),
                'data': {
                    'total_rows': len(parsed_rows),
                    'created_count': len(created_schools),
                    'updated_count': len(updated_schools),
                    'error_count': len(errors),
                    'linked_to_source': str(link_source.id) if (link_source and link_source.requires_school) else None,
                    'expected_columns': SCHOOL_EXCEL_COLUMNS,
                    'created_schools': created_schools,
                    'updated_schools': updated_schools,
                    'errors': errors,
                },
            },
            status=status.HTTP_201_CREATED if ok_any else status.HTTP_400_BAD_REQUEST,
        )


# ═══════════════════════════════════════════════════════════════════════════════
# 2.5 YEARLY INCENTIVE BREAKDOWN (Global — Applies to ALL Sources)
# ═══════════════════════════════════════════════════════════════════════════════

class IncentiveBreakdownListCreateView(APIView):
    """
    GET, POST /api/v1/incentives/breakdowns/
    Super Admin creates a yearly incentive breakdown (year, total_incentive_amount,
    and dynamic role_distributions) that automatically applies across ALL sources.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        qs = _scope_by_org(
            IncentiveBreakdown.objects.select_related('branch', 'created_by').prefetch_related('role_rules'),
            request.user,
        )
        year = request.query_params.get('year')
        if year:
            qs = qs.filter(year=year)
        is_active = request.query_params.get('is_active')
        if is_active is not None:
            qs = qs.filter(is_active=is_active.lower() in ('true', '1', 'yes'))
        branch_id = request.query_params.get('branch_id')
        if branch_id:
            qs = qs.filter(branch_id=branch_id)
        return paginate_queryset(qs, request, IncentiveBreakdownSerializer)

    def post(self, request):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can create incentive breakdowns.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        ser = IncentiveBreakdownSerializer(data=request.data, context={'request': request})
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        breakdown = ser.save(
            organization=getattr(request.user, 'organization', None),
            created_by=request.user,
        )
        applied_count = getattr(breakdown, '_applied_sources_count', 0)
        return Response(
            {
                'success': True,
                'message': f"Incentive breakdown for {breakdown.year} saved and applied to {applied_count} source(s).",
                'applied_sources_count': applied_count,
                'data': IncentiveBreakdownSerializer(breakdown, context={'request': request}).data,
            },
            status=status.HTTP_201_CREATED,
        )


class IncentiveBreakdownDetailView(APIView):
    """GET, PATCH, DELETE /api/v1/incentives/breakdowns/<uuid:pk>/"""
    permission_classes = [IsAuthenticated]

    def _get_object(self, request, pk):
        qs = _scope_by_org(
            IncentiveBreakdown.objects.select_related('branch', 'created_by').prefetch_related('role_rules'),
            request.user,
        )
        return qs.filter(id=pk).first()

    def get(self, request, pk):
        breakdown = self._get_object(request, pk)
        if not breakdown:
            return Response({'success': False, 'message': 'Incentive breakdown not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({'success': True, 'data': IncentiveBreakdownSerializer(breakdown, context={'request': request}).data})

    def patch(self, request, pk):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can update incentive breakdowns.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        breakdown = self._get_object(request, pk)
        if not breakdown:
            return Response({'success': False, 'message': 'Incentive breakdown not found.'}, status=status.HTTP_404_NOT_FOUND)
        ser = IncentiveBreakdownSerializer(breakdown, data=request.data, partial=True, context={'request': request})
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)
        breakdown = ser.save()
        applied_count = getattr(breakdown, '_applied_sources_count', 0)
        return Response({
            'success': True,
            'message': f"Incentive breakdown for {breakdown.year} updated and applied to {applied_count} source(s).",
            'applied_sources_count': applied_count,
            'data': IncentiveBreakdownSerializer(breakdown, context={'request': request}).data,
        })

    def delete(self, request, pk):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can delete incentive breakdowns.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        breakdown = self._get_object(request, pk)
        if not breakdown:
            return Response({'success': False, 'message': 'Incentive breakdown not found.'}, status=status.HTTP_404_NOT_FOUND)
        breakdown.delete()
        return Response({'success': True, 'message': 'Incentive breakdown deleted.'})


class IncentiveBreakdownApplyView(APIView):
    """POST /api/v1/incentives/breakdowns/<uuid:pk>/apply/ — Re-apply breakdown to all matching sources."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        if not _is_super_admin(request.user):
            return Response(
                {'success': False, 'message': 'Only Super Admin can apply incentive breakdowns.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        breakdown = _scope_by_org(
            IncentiveBreakdown.objects.prefetch_related('role_rules'),
            request.user,
        ).filter(id=pk).first()
        if not breakdown:
            return Response({'success': False, 'message': 'Incentive breakdown not found.'}, status=status.HTTP_404_NOT_FOUND)
        applied_count = apply_breakdown_to_sources(breakdown)
        return Response({
            'success': True,
            'message': f"Applied breakdown for {breakdown.year} to {applied_count} source(s).",
            'applied_sources_count': applied_count,
            'data': IncentiveBreakdownSerializer(breakdown, context={'request': request}).data,
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 3. INCENTIVE SOURCE & RULES CRUD (Stage 1 — Super Admin)
# ═══════════════════════════════════════════════════════════════════════════════

class IncentiveSourceListCreateView(APIView):
    """GET, POST /api/v1/incentives/sources/"""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        qs = _scope_by_org(
            IncentiveSource.objects.select_related('school', 'branch', 'created_by').prefetch_related('role_rules', 'schools'),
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
        ser = IncentiveSourceSerializer(data=request.data, context={'request': request})
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)
        source = ser.save(
            organization=getattr(request.user, 'organization', None),
            created_by=request.user,
        )
        return Response(
            {'success': True, 'message': 'Incentive source & rules saved.', 'data': IncentiveSourceSerializer(source, context={'request': request}).data},
            status=status.HTTP_201_CREATED,
        )


class IncentiveSourceDetailView(APIView):
    """GET, PATCH, DELETE /api/v1/incentives/sources/<uuid:pk>/"""
    permission_classes = [IsAuthenticated]

    def _get_object(self, request, pk):
        qs = _scope_by_org(
            IncentiveSource.objects.select_related('school', 'branch', 'created_by').prefetch_related('role_rules', 'schools'),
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
        ser = IncentiveSourceSerializer(source, data=request.data, partial=True, context={'request': request})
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

# Fixed 13-column schema for Bulk Lead Excel Upload & Template
LEAD_EXCEL_COLUMNS = [
    'SR NO',
    'NAME',
    'SCHOOL/INSTITUTE',
    'DATE',
    'SEMINAR TAKEN BY',
    'SEMINAR REF BY',
    'STD',
    'GSEB/CBSE',
    'MEDIUM',
    'STUDENT NO.',
    'PARENT NO',
    '10TH',
    '12TH',
]

# Maps normalized header text -> canonical internal key
LEAD_EXCEL_HEADER_MAP = {
    'sr_no': 'sr_no',
    'srno': 'sr_no',
    's_no': 'sr_no',
    'name': 'name',
    'student_name': 'name',
    'school/institute': 'school_institute',
    'school_institute': 'school_institute',
    'school___institute': 'school_institute',
    'school_name': 'school_institute',
    'school': 'school_institute',
    'date': 'date',
    'seminar_date': 'date',
    'seminar_taken_by': 'seminar_taken_by',
    'seminar_ref_by': 'seminar_ref_by',
    'seminar_reference_by': 'seminar_ref_by',
    'std': 'std',
    'standard': 'std',
    'gseb/cbse': 'board',
    'gseb_cbse': 'board',
    'gseb___cbse': 'board',
    'board': 'board',
    'medium': 'medium',
    'student_no': 'student_no',
    'student_number': 'student_no',
    'phone_student': 'student_no',
    'parent_no': 'parent_no',
    'parent_number': 'parent_no',
    'phone_father': 'parent_no',
    '10th': 'tenth',
    '10th_%': 'tenth',
    '10th_percentage': 'tenth',
    '12th': 'twelfth',
    '12th_%': 'twelfth',
    '12th_percentage': 'twelfth',
}

LEAD_EXCEL_REQUIRED_KEYS = ['name', 'student_no']


class SalesLeadExcelTemplateView(APIView):
    """
    GET /api/v1/incentives/leads/excel-template/
    Download the fixed 13-column Excel template (.xlsx) for bulk uploading Seminar/Sales leads.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        import openpyxl
        from openpyxl.styles import Alignment, Font, PatternFill

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Leads'

        header_fill = PatternFill(start_color='1F4E78', end_color='1F4E78', fill_type='solid')
        header_font = Font(color='FFFFFF', bold=True)

        ws.append(LEAD_EXCEL_COLUMNS)
        for col_idx, col_name in enumerate(LEAD_EXCEL_COLUMNS, start=1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
            ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = max(len(col_name) + 6, 15)

        ws.append([
            1, 'Aarav Patel', 'Delhi Public School', '2026-12-20',
            'Karan Sales', 'Riya Tele', '12th', 'CBSE', 'English',
            '9876543210', '9876543211', 88, 92,
        ])
        ws.append([
            2, 'Diya Shah', 'Udgam School for Children', '2026-12-20',
            'Karan Sales', '', '12th', 'GSEB', 'Gujarati',
            '9876543220', '9876543221', 82, 85,
        ])
        ws.freeze_panes = 'A2'

        ws_help = wb.create_sheet(title='Instructions')
        ws_help.append(['Column', 'Required', 'Allowed Values / Description'])
        for col_idx in range(1, 4):
            cell = ws_help.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
        instructions = [
            ('SR NO', 'No', 'Serial number (1, 2, 3, ...)'),
            ('NAME', 'Yes', 'Student full name (automatically split into first_name & surname)'),
            ('SCHOOL/INSTITUTE', 'No', 'School or institute name (matched automatically against School Master for commission & incentives)'),
            ('DATE', 'No', 'Seminar / lead date (YYYY-MM-DD or DD/MM/YYYY)'),
            ('SEMINAR TAKEN BY', 'No', 'Internal ERP user full name, email, or employee_id (falls back to School seminar_taken_by if blank)'),
            ('SEMINAR REF BY', 'No', 'Internal ERP user full name, email, or employee_id (falls back to School seminar_reference_by if blank)'),
            ('STD', 'No', 'Class/Standard (e.g. 12th, 12th Pass, Graduate)'),
            ('GSEB/CBSE', 'No', 'Board: CBSE, GSEB, or ICSE (used for CBSE priority commission bonus)'),
            ('MEDIUM', 'No', 'Medium: English, Gujarati, Hindi, or Other (used for English medium priority bonus)'),
            ('STUDENT NO.', 'Yes', 'Student mobile number (10–15 digits)'),
            ('PARENT NO', 'No', 'Parent mobile number (10–15 digits)'),
            ('10TH', 'No', '10th percentage (0 to 100, e.g. 88 or 88%)'),
            ('12TH', 'No', '12th percentage (0 to 100, e.g. 92 — used for >=90% and 80–90% priority bonuses)'),
        ]
        for row in instructions:
            ws_help.append(list(row))
        ws_help.column_dimensions['A'].width = 22
        ws_help.column_dimensions['B'].width = 12
        ws_help.column_dimensions['C'].width = 88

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
    Upload fixed 13-column Excel (.xlsx) or CSV (.csv) lead sheet:
      SR NO | NAME | SCHOOL/INSTITUTE | DATE | SEMINAR TAKEN BY | SEMINAR REF BY |
      STD | GSEB/CBSE | MEDIUM | STUDENT NO. | PARENT NO | 10TH | 12TH

    Matches SCHOOL/INSTITUTE against the School Master, resolves SEMINAR TAKEN BY /
    SEMINAR REF BY to internal ERP users, links the Seminar IncentiveSource, and
    stores academic details (10TH, 12TH, BOARD, MEDIUM) so when the student enrolls
    and pays full Institute Fee (excluding ICSI), school commission + priority bonus
    + role-wise incentives are distributed automatically.
    """
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    @staticmethod
    def _normalize_header(raw_header):
        text = str(raw_header or '').replace('\n', ' ').replace('\r', ' ').strip()
        text = text.rstrip('.').strip()
        text = ' '.join(text.lower().split())
        text = text.replace(' / ', '/').replace('/ ', '/').replace(' /', '/')
        text = text.replace(' ', '_').replace('.', '_')
        while '__' in text:
            text = text.replace('__', '_')
        return text.strip('_')

    @classmethod
    def _parse_file(cls, file_obj):
        filename = (getattr(file_obj, 'name', '') or '').lower()
        if filename.endswith('.csv'):
            decoded = file_obj.read().decode('utf-8-sig', errors='replace')
            reader = csv.DictReader(io.StringIO(decoded))
            raw_headers = [h for h in (reader.fieldnames or []) if h is not None and str(h).strip()]
            rows = []
            for idx, row in enumerate(reader, start=2):
                if all(v is None or str(v).strip() == '' for v in row.values()):
                    continue
                rows.append((idx, [row.get(h) for h in raw_headers]))
            return raw_headers, rows

        import openpyxl
        wb = openpyxl.load_workbook(file_obj, data_only=True)
        ws = wb['Leads'] if 'Leads' in wb.sheetnames else wb.active
        iter_rows = list(ws.iter_rows(values_only=True))
        if not iter_rows:
            return [], []
        raw_headers = []
        header_indices = []
        for col_i, h in enumerate(iter_rows[0]):
            if h is not None and str(h).strip():
                raw_headers.append(str(h).replace('\n', ' ').strip())
                header_indices.append(col_i)
        rows = []
        for idx, raw_row in enumerate(iter_rows[1:], start=2):
            vals = [raw_row[ci] if ci < len(raw_row) else None for ci in header_indices]
            if all(v is None or str(v).strip() == '' for v in vals):
                continue
            rows.append((idx, vals))
        return raw_headers, rows

    @staticmethod
    def _clean_phone(raw_val):
        if raw_val is None or raw_val == '':
            return ''
        if isinstance(raw_val, (int, float)):
            s = str(int(round(raw_val)))
        else:
            s = str(raw_val).strip()
            if s.endswith('.0') and s[:-2].isdigit():
                s = s[:-2]
        digits = ''.join(ch for ch in s if ch.isdigit())
        if len(digits) == 12 and digits.startswith('91'):
            digits = digits[2:]
        return digits[:15]

    @staticmethod
    def _parse_percentage(raw_val, field_label):
        if raw_val is None or str(raw_val).strip() == '':
            return None
        s = str(raw_val).strip().replace('%', '').strip()
        if not s or s.lower() in ('na', 'n/a', '-', 'nil', 'none'):
            return None
        try:
            val = Decimal(s)
        except Exception:
            raise ValueError(f"Invalid percentage for '{field_label}': '{raw_val}'.")
        if isinstance(raw_val, float) and Decimal('0') < val <= Decimal('1'):
            val = val * Decimal('100')
        if val < Decimal('0') or val > Decimal('100'):
            raise ValueError(f"'{field_label}' must be between 0 and 100 (got '{raw_val}').")
        return val.quantize(Decimal('0.01'))

    @staticmethod
    def _parse_date(raw_val):
        from datetime import date as dt_date, datetime as dt_datetime
        if raw_val is None or str(raw_val).strip() == '':
            return None
        if isinstance(raw_val, dt_datetime):
            return raw_val.date()
        if isinstance(raw_val, dt_date):
            return raw_val
        s = str(raw_val).strip()
        for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%m/%d/%Y', '%d.%m.%Y', '%d %b %Y', '%d %B %Y'):
            try:
                return dt_datetime.strptime(s, fmt).date()
            except ValueError:
                continue
        return None

    @staticmethod
    def _parse_board(raw_val):
        s = str(raw_val or '').strip().lower()
        if not s:
            return ''
        if 'cbse' in s:
            return 'cbse'
        if 'gseb' in s or 'ghseb' in s or 'gsheb' in s or 'gujarat' in s:
            return 'gseb'
        if 'icse' in s or 'isc' in s:
            return 'icse'
        return ''

    @staticmethod
    def _parse_medium(raw_val):
        s = str(raw_val or '').strip().lower()
        if not s:
            return ''
        if s in ('e', 'eng', 'english') or 'english' in s:
            return 'english'
        if s in ('g', 'guj', 'gujarati') or 'gujarati' in s:
            return 'gujarati'
        if s in ('h', 'hin', 'hindi') or 'hindi' in s:
            return 'hindi'
        return 'other'

    @staticmethod
    def _parse_qualification(raw_std, twelfth_pct):
        s = str(raw_std or '').strip().lower()
        if 'post' in s or 'mba' in s or 'mcom' in s or 'pg' in s:
            return 'post_graduate'
        if 'grad' in s or 'bcom' in s or 'bba' in s or 'bsc' in s or 'ba' in s or 'ty' in s or 'sy' in s or 'fy' in s:
            return 'graduate'
        if 'executive' in s:
            return 'cs_executive_pass'
        if 'cseet' in s:
            return 'cseet_pass'
        if 'pass' in s or twelfth_pct is not None:
            return 'pass_12'
        return 'appearing_12'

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
                {
                    'success': False,
                    'message': 'Please upload an Excel (.xlsx) or CSV (.csv) file under key "file".',
                    'expected_columns': LEAD_EXCEL_COLUMNS,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            raw_headers, raw_rows = self._parse_file(file_obj)
        except Exception as exc:
            return Response(
                {
                    'success': False,
                    'message': f'Failed to read file: {exc}',
                    'expected_columns': LEAD_EXCEL_COLUMNS,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Strict fixed-format header validation
        canonical_keys = []
        unknown_columns = []
        for rh in raw_headers:
            norm = self._normalize_header(rh)
            mapped = LEAD_EXCEL_HEADER_MAP.get(norm)
            if not mapped:
                unknown_columns.append(rh)
            else:
                canonical_keys.append(mapped)

        missing_required = [
            ('NAME' if k == 'name' else 'STUDENT NO.')
            for k in LEAD_EXCEL_REQUIRED_KEYS
            if k not in canonical_keys
        ]
        if missing_required or unknown_columns:
            err_parts = []
            if missing_required:
                err_parts.append(f"Missing required column(s): {', '.join(missing_required)}")
            if unknown_columns:
                err_parts.append(f"Invalid/unknown column(s): {', '.join(unknown_columns)}")
            return Response(
                {
                    'success': False,
                    'message': 'Uploaded file does not match the fixed Lead Excel template. ' + '; '.join(err_parts),
                    'expected_columns': LEAD_EXCEL_COLUMNS,
                    'received_columns': raw_headers,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not raw_rows:
            return Response(
                {'success': False, 'message': 'The uploaded file contains no data rows.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        branch = getattr(request.user, 'branch', None)
        branch_id = request.data.get('branch') or request.data.get('branch_id')
        if branch_id:
            from branch.models import Branch
            branch = Branch.objects.filter(id=branch_id).first()

        # Resolve Seminar source (explicit source_id, or default active seminar_workshop source)
        sources_qs = _scope_by_org(IncentiveSource.objects.filter(is_active=True).select_related('school'), request.user)
        default_source = None
        default_source_id = request.data.get('incentive_source') or request.data.get('source_id')
        if default_source_id:
            default_source = sources_qs.filter(id=default_source_id).first()
            if not default_source:
                return Response(
                    {'success': False, 'message': 'Default incentive_source not found or inactive.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        else:
            if branch:
                default_source = sources_qs.filter(source_type='seminar_workshop', branch=branch).first()
            if not default_source:
                default_source = sources_qs.filter(source_type='seminar_workshop').first()

        sales_person = request.user
        sales_person_id = request.data.get('sales_person')
        if sales_person_id:
            sales_person = User.objects.filter(id=sales_person_id).first() or request.user

        # Preload active schools (normalized name -> School)
        schools_qs = _scope_by_org(School.objects.filter(is_active=True), request.user)
        schools_by_name = {
            ' '.join((sc.name or '').strip().lower().split()): sc
            for sc in schools_qs
        }

        # Preload internal ERP users for SEMINAR TAKEN BY & SEMINAR REF BY matching
        erp_users = list(
            _scope_by_org(
                User.objects.filter(is_active=True).exclude(role__in=NON_STAFF_ROLES),
                request.user,
            )
        )
        users_by_exact = {}
        users_by_name = {}
        for u in erp_users:
            users_by_exact[str(u.id).lower()] = u
            if getattr(u, 'employee_id', None):
                users_by_exact[str(u.employee_id).strip().lower()] = u
            if getattr(u, 'email', None):
                users_by_exact[str(u.email).strip().lower()] = u
            if getattr(u, 'username', None):
                users_by_exact[str(u.username).strip().lower()] = u
            if getattr(u, 'name', None):
                norm_n = ' '.join(str(u.name).strip().lower().split())
                if norm_n:
                    users_by_name.setdefault(norm_n, []).append(u)

        def _resolve_erp_user(raw_val, col_label):
            val = str(raw_val or '').strip()
            if not val:
                return None
            key = val.lower()
            if key in users_by_exact:
                return users_by_exact[key]
            norm_n = ' '.join(key.split())
            matches = users_by_name.get(norm_n, [])
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise ValueError(
                    f"Multiple ERP users named '{val}' found for '{col_label}'. "
                    "Please enter their email or employee_id."
                )
            raise ValueError(f"Internal ERP user '{val}' not found for '{col_label}'.")

        from leads.utils import LeadService

        created_leads = []
        errors = []

        for row_num, vals in raw_rows:
            row = dict(zip(canonical_keys, vals))

            full_name = str(row.get('name') or '').strip()
            phone_student = self._clean_phone(row.get('student_no'))
            if not full_name or not phone_student:
                errors.append({'row': row_num, 'error': "Columns 'NAME' and 'STUDENT NO.' are required."})
                continue

            name_parts = full_name.split(None, 1)
            first_name = name_parts[0][:100]
            surname = name_parts[1][:100] if len(name_parts) > 1 else ''

            phone_father = self._clean_phone(row.get('parent_no'))
            raw_school = str(row.get('school_institute') or '').strip()
            norm_school = ' '.join(raw_school.lower().split())
            school_obj = schools_by_name.get(norm_school) if norm_school else None
            school_manual = '' if school_obj else raw_school

            source = default_source
            if source and source.requires_school and not school_obj and not school_manual:
                if source.school:
                    school_obj = source.school
                else:
                    errors.append({
                        'row': row_num,
                        'error': f"Source '{source.name}' requires 'SCHOOL/INSTITUTE'.",
                    })
                    continue

            try:
                tenth_pct = self._parse_percentage(row.get('tenth'), '10TH')
                twelfth_pct = self._parse_percentage(row.get('twelfth'), '12TH')
                taken_by_user = _resolve_erp_user(row.get('seminar_taken_by'), 'SEMINAR TAKEN BY')
                ref_by_user = _resolve_erp_user(row.get('seminar_ref_by'), 'SEMINAR REF BY')
            except ValueError as exc:
                errors.append({'row': row_num, 'error': str(exc)})
                continue

            # Fall back to School's configured seminar_taken_by / seminar_reference_by when blank in Excel
            if not taken_by_user and school_obj and school_obj.seminar_taken_by_id:
                taken_by_user = school_obj.seminar_taken_by
            if not ref_by_user and school_obj and school_obj.seminar_reference_by_id:
                ref_by_user = school_obj.seminar_reference_by

            role_attributions = {}
            if taken_by_user:
                role_attributions['seminar_taken_by'] = str(taken_by_user.id)
            if ref_by_user:
                role_attributions['seminar_reference_by'] = str(ref_by_user.id)

            board_val = self._parse_board(row.get('board'))
            medium_val = self._parse_medium(row.get('medium'))
            raw_std = str(row.get('std') or '').strip()
            qualification_val = self._parse_qualification(raw_std, twelfth_pct)
            seminar_date = self._parse_date(row.get('date'))

            note_parts = []
            if seminar_date:
                note_parts.append(f"Seminar Date: {seminar_date}")
            elif row.get('date'):
                note_parts.append(f"Seminar Date: {str(row.get('date')).strip()}")
            if raw_std:
                note_parts.append(f"STD: {raw_std}")
            note_parts.append('Imported via Seminar/Sales Excel upload.')

            school_display = school_obj.name if school_obj else school_manual

            lead_data = {
                'form_type': 'contact',
                'branch': branch,
                'first_name': first_name,
                'surname': surname,
                'phone_student': phone_student,
                'phone_father': phone_father,
                'course': 'cseet',
                'qualification': qualification_val,
                'reference': 'seminar' if (source and source.source_type == 'seminar_workshop') else '',
                'inquiry_date': seminar_date,
                'tenth_board': board_val,
                'twelfth_board': board_val,
                'tenth_medium': medium_val,
                'twelfth_medium': medium_val,
                'tenth_school': school_display[:200],
                'twelfth_school': school_display[:200],
                'tenth_percentage': tenth_pct,
                'twelfth_percentage': twelfth_pct,
                'note': ' | '.join(note_parts),
                'consent': True,
                'incentive_source': source,
                'school': school_obj,
                'school_name_manual': school_manual,
                'sales_person': sales_person,
                'role_attributions': role_attributions,
            }

            try:
                lead = LeadService.create_lead(validated_data=lead_data, user=request.user)
                created_leads.append({
                    'row': row_num,
                    'sr_no': str(row.get('sr_no') or '').strip(),
                    'lead_id': lead.id,
                    'name': f"{lead.first_name} {lead.surname}".strip(),
                    'phone_student': lead.phone_student,
                    'phone_father': lead.phone_father,
                    'school_matched': bool(school_obj),
                    'school_name': school_display,
                    'source_name': source.name if source else None,
                    'seminar_taken_by': taken_by_user.name if taken_by_user else None,
                    'seminar_reference_by': ref_by_user.name if ref_by_user else None,
                    'board': board_val,
                    'medium': medium_val,
                    'tenth_percentage': str(tenth_pct) if tenth_pct is not None else None,
                    'twelfth_percentage': str(twelfth_pct) if twelfth_pct is not None else None,
                })
            except Exception as exc:
                errors.append({'row': row_num, 'error': str(exc)})

        return Response({
            'success': len(created_leads) > 0,
            'message': f"Processed {len(raw_rows)} row(s): {len(created_leads)} created, {len(errors)} failed.",
            'data': {
                'total_rows': len(raw_rows),
                'created_count': len(created_leads),
                'error_count': len(errors),
                'expected_columns': LEAD_EXCEL_COLUMNS,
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
        if 'recipient_user' in d and entry.role_type not in EXTERNAL_PAYOUT_ROLES:
            entry.recipient_user = d['recipient_user']
            jd = get_joining_date_for_user(entry.recipient_user)
            cycle = compute_annual_cycle(jd, earned_date=entry.earned_date)
            entry.cycle_start_date = cycle['cycle_start_date']
            entry.cycle_end_date = cycle['cycle_end_date']
            entry.payout_month = cycle['payout_month']
            entry.payout_year = cycle['payout_year']
        if 'school' in d and entry.role_type in EXTERNAL_PAYOUT_ROLES:
            entry.school = d['school']
        if 'school_name_manual' in d and entry.role_type in EXTERNAL_PAYOUT_ROLES:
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

        if not is_student_institute_fee_fully_paid(student):
            return Response(
                {
                    'success': False,
                    'message': (
                        f"Full institute fee (excluding ICSI) is not yet paid for {student.full_name}. "
                        "Incentives are generated automatically once the full institute fee is paid."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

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
            IncentiveEntry.objects.filter(role_type__in=EXTERNAL_PAYOUT_ROLES).select_related('school', 'student', 'source', 'branch'),
            request.user,
        )
        school_id = request.query_params.get('school_id')
        if school_id:
            qs = qs.filter(school_id=school_id)
        payout_to = request.query_params.get('payout_to')
        if payout_to:
            qs = qs.filter(payout_to=payout_to)
        status_filter = request.query_params.get('status')
        if status_filter:
            qs = qs.filter(status=status_filter)

        # Group totals by (school, payout_to)
        summary_map = {}
        for entry in qs:
            dest = entry.payout_to or ('agent' if entry.role_type == 'agent' else 'school')
            key = f"{entry.school_id or entry.school_name_manual.lower()}:{dest}"
            if key not in summary_map:
                summary_map[key] = {
                    'school_id': str(entry.school_id) if entry.school_id else None,
                    'school_name': entry.school.name if entry.school else (entry.school_name_manual or 'Unknown School'),
                    'payout_to': dest,
                    'agent_name': entry.agent_name or (entry.school.agent_name if entry.school else ''),
                    'agent_contact': entry.agent_contact or (entry.school.agent_contact if entry.school else ''),
                    'recipient_display_name': entry.recipient_display_name,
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
            IncentiveEntry.objects.filter(role_type__in=EXTERNAL_PAYOUT_ROLES),
            request.user,
        ).filter(id=pk).first()
        if not entry:
            return Response({'success': False, 'message': 'School/Agent commission entry not found.'}, status=status.HTTP_404_NOT_FOUND)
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
            .exclude(role_type__in=EXTERNAL_PAYOUT_ROLES)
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
        ).exclude(role_type__in=EXTERNAL_PAYOUT_ROLES).select_related('source', 'student', 'admission', 'payroll_run', 'payslip')

        status_filter = request.query_params.get('status')
        if status_filter:
            qs = qs.filter(status=status_filter)

        all_user_qs = IncentiveEntry.objects.filter(recipient_user=user).exclude(role_type__in=EXTERNAL_PAYOUT_ROLES)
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


def _build_user_retention_incentive_data(
    request,
    *,
    target_user_id=None,
    include_breakdowns=False,
    include_all_active_users=False,
):
    """
    Shared builder for:
      - GET /api/v1/incentives/user-retention-incentives/ (list: all users + totals only)
      - GET /api/v1/incentives/user-retention-incentives/<user_id>/ (detail: monthly + student-wise breakdown)
    """
    from collections import defaultdict
    from payroll.models import PaySlip

    year = request.query_params.get('year')
    month = request.query_params.get('month')
    branch_id = request.query_params.get('branch_id')
    user_id_filter = str(target_user_id) if target_user_id else request.query_params.get('user_id')
    role_filter = (request.query_params.get('role') or '').strip().lower()
    search = (request.query_params.get('search') or '').strip().lower()

    is_bm = get_user_role(request.user) == 'branch_manager'
    bm_branch_ids = get_user_branch_ids(request.user) if is_bm else []

    users_meta = {}
    user_months = defaultdict(lambda: defaultdict(lambda: {
        'retention_amount': Decimal('0.00'),
        'retention_refund_amount': Decimal('0.00'),
        'is_disbursed': False,
        'incentive_amount': Decimal('0.00'),
        'incentive_pending_approval': Decimal('0.00'),
        'incentive_approved': Decimal('0.00'),
        'incentive_payable': Decimal('0.00'),
        'incentive_paid': Decimal('0.00'),
        'student_incentives': [],
    }))
    user_all_students = defaultdict(list)

    def _register_user(u, faculty_obj=None):
        uid = str(u.id)
        if uid in users_meta:
            if faculty_obj and getattr(faculty_obj, 'salary_retention_percentage', None) is not None:
                pct = Decimal(str(faculty_obj.salary_retention_percentage or 0)).quantize(Decimal('0.01'))
                users_meta[uid]['retention_percentage'] = f"{pct:.2f}"
            return uid
        ret_pct = Decimal(str(getattr(u, 'salary_retention_percentage', 0) or 0))
        if faculty_obj and getattr(faculty_obj, 'salary_retention_percentage', None) is not None:
            ret_pct = Decimal(str(faculty_obj.salary_retention_percentage or 0))
        joining_dt = get_joining_date_for_user(u)
        emp_id = (
            (faculty_obj.employee_id if faculty_obj and getattr(faculty_obj, 'employee_id', '') else '')
            or getattr(u, 'employee_id', '')
            or ''
        )
        users_meta[uid] = {
            'user_id': uid,
            'name': u.name or u.username,
            'employee_id': emp_id,
            'email': u.email or '',
            'role': u.role or '',
            'branch_id': str(u.branch_id) if getattr(u, 'branch_id', None) else None,
            'branch_name': u.branch.name if getattr(u, 'branch_id', None) and u.branch else '',
            'joining_date': str(joining_dt) if joining_dt else None,
            'retention_percentage': f"{ret_pct.quantize(Decimal('0.01')):.2f}",
        }
        return uid

    # Pre-seed active staff/faculty users (or the specific target user on detail endpoint)
    if target_user_id:
        u_qs = _scope_by_org(User.objects.select_related('branch').filter(id=target_user_id), request.user)
        if is_bm and bm_branch_ids:
            u_qs = u_qs.filter(branch_id__in=bm_branch_ids)
        target_user = u_qs.first()
        if not target_user:
            return None, None
        _register_user(target_user)
    elif include_all_active_users:
        u_qs = _scope_by_org(
            User.objects.filter(is_active=True).exclude(role__in=NON_STAFF_ROLES).select_related('branch'),
            request.user,
        )
        if is_bm and bm_branch_ids:
            u_qs = u_qs.filter(branch_id__in=bm_branch_ids)
        if branch_id:
            u_qs = u_qs.filter(branch_id=branch_id)
        if user_id_filter:
            u_qs = u_qs.filter(id=user_id_filter)
        for u in u_qs:
            _register_user(u)

    # ── 1. Fetch PaySlips for Retention ───────────────────────────────────────
    ps_qs = PaySlip.objects.select_related(
        'payroll_run', 'payroll_run__branch',
        'user', 'user__branch',
        'faculty', 'faculty__user', 'faculty__user__branch',
    )
    if getattr(request.user, 'organization_id', None) and not getattr(request.user, 'is_superuser', False):
        ps_qs = ps_qs.filter(payroll_run__branch__organization_id=request.user.organization_id)
    if is_bm and bm_branch_ids:
        ps_qs = ps_qs.filter(payroll_run__branch_id__in=bm_branch_ids)
    if branch_id:
        ps_qs = ps_qs.filter(payroll_run__branch_id=branch_id)
    if year:
        ps_qs = ps_qs.filter(payroll_run__year=year)
    if month:
        ps_qs = ps_qs.filter(payroll_run__month=month)
    if user_id_filter:
        ps_qs = ps_qs.filter(Q(user_id=user_id_filter) | Q(faculty__user_id=user_id_filter))

    # ── 2. Fetch Staff IncentiveEntries (non-rejected) ────────────────────────
    inc_qs = _scope_by_org(
        IncentiveEntry.objects.filter(
            recipient_user__isnull=False,
        ).exclude(
            role_type__in=EXTERNAL_PAYOUT_ROLES,
        ).exclude(
            status='rejected',
        ).select_related(
            'recipient_user', 'recipient_user__branch',
            'student', 'source', 'school', 'admission',
        ),
        request.user,
    ).order_by('-earned_date', '-created_at')

    if is_bm and bm_branch_ids:
        inc_qs = inc_qs.filter(branch_id__in=bm_branch_ids)
    if branch_id:
        inc_qs = inc_qs.filter(branch_id=branch_id)
    if year:
        inc_qs = inc_qs.filter(earned_date__year=year)
    if month:
        inc_qs = inc_qs.filter(earned_date__month=month)
    if user_id_filter:
        inc_qs = inc_qs.filter(recipient_user_id=user_id_filter)

    for ps in ps_qs:
        u = ps.user or (ps.faculty.user if ps.faculty_id and ps.faculty else None)
        if not u:
            continue
        uid = _register_user(u, faculty_obj=ps.faculty if ps.faculty_id else None)
        ym = (ps.payroll_run.year, ps.payroll_run.month)
        bucket = user_months[uid][ym]
        bucket['retention_amount'] += Decimal(str(ps.retention_deduction or 0)).quantize(Decimal('0.01'))
        bucket['retention_refund_amount'] += Decimal(str(ps.retention_refund_amount or 0)).quantize(Decimal('0.01'))
        bucket['is_disbursed'] = bucket['is_disbursed'] or bool(ps.is_disbursed)

    for entry in inc_qs:
        u = entry.recipient_user
        if not u:
            continue
        uid = _register_user(u)
        ym = (entry.earned_date.year, entry.earned_date.month) if entry.earned_date else (0, 0)
        bucket = user_months[uid][ym]
        amt = Decimal(str(entry.amount or 0)).quantize(Decimal('0.01'))

        bucket['incentive_amount'] += amt
        if entry.status == 'pending_approval':
            bucket['incentive_pending_approval'] += amt
        elif entry.status == 'approved':
            bucket['incentive_approved'] += amt
        elif entry.status == 'payable':
            bucket['incentive_payable'] += amt
        elif entry.status == 'paid':
            bucket['incentive_paid'] += amt

        student_row = {
            'entry_id': str(entry.id),
            'student_id': str(entry.student_id) if entry.student_id else None,
            'student_name': entry.student.full_name if entry.student else '',
            'admission_number': entry.student.admission_number if entry.student else '',
            'course': getattr(entry.student, 'course', '') if entry.student else '',
            'source_name': entry.source.name if entry.source else '',
            'school_name': (entry.school.name if entry.school else entry.school_name_manual) or '',
            'role_type': entry.role_type,
            'role_display': entry.role_display,
            'total_incentive_amount': f"{Decimal(str(entry.total_incentive_amount or 0)):.2f}",
            'commission_amount': f"{Decimal(str(entry.commission_amount or 0)):.2f}",
            'distributable_amount': f"{Decimal(str(entry.distributable_amount or 0)):.2f}",
            'percentage': f"{Decimal(str(entry.percentage or 0)):.2f}",
            'amount': f"{amt:.2f}",
            'status': entry.status,
            'earned_date': str(entry.earned_date) if entry.earned_date else None,
            'payout_month': entry.payout_month,
            'payout_year': entry.payout_year,
            'is_paid': bool(entry.is_paid),
        }
        bucket['student_incentives'].append(student_row)
        user_all_students[uid].append(student_row)

    grand_ret_deducted = Decimal('0.00')
    grand_ret_refunded = Decimal('0.00')
    grand_inc_total = Decimal('0.00')
    grand_inc_pending = Decimal('0.00')
    grand_inc_approved = Decimal('0.00')
    grand_inc_payable = Decimal('0.00')
    grand_inc_paid = Decimal('0.00')

    results = []
    for uid, meta in sorted(users_meta.items(), key=lambda kv: (kv[1]['name'] or '').lower()):
        if not target_user_id:
            if role_filter and (meta['role'] or '').lower() != role_filter:
                continue
            if search:
                haystack = f"{meta['name']} {meta['employee_id']} {meta['email']}".lower()
                if search not in haystack:
                    continue

        u_ret_ded = Decimal('0.00')
        u_ret_ref = Decimal('0.00')
        u_inc_tot = Decimal('0.00')
        u_inc_pend = Decimal('0.00')
        u_inc_app = Decimal('0.00')
        u_inc_pay = Decimal('0.00')
        u_inc_paid = Decimal('0.00')

        monthly_rows = []
        for (y, m) in sorted(user_months[uid].keys(), reverse=True):
            b = user_months[uid][(y, m)]
            u_ret_ded += b['retention_amount']
            u_ret_ref += b['retention_refund_amount']
            u_inc_tot += b['incentive_amount']
            u_inc_pend += b['incentive_pending_approval']
            u_inc_app += b['incentive_approved']
            u_inc_pay += b['incentive_payable']
            u_inc_paid += b['incentive_paid']

            if include_breakdowns:
                m_label = f"{calendar.month_abbr[m]} {y}" if m and 1 <= int(m) <= 12 else f"{m}/{y}"
                monthly_rows.append({
                    'month': m,
                    'year': y,
                    'month_label': m_label,
                    'retention_amount': f"{b['retention_amount']:.2f}",
                    'retention_refund_amount': f"{b['retention_refund_amount']:.2f}",
                    'is_disbursed': b['is_disbursed'],
                    'incentive_amount': f"{b['incentive_amount']:.2f}",
                    'incentive_pending_approval': f"{b['incentive_pending_approval']:.2f}",
                    'incentive_approved': f"{b['incentive_approved']:.2f}",
                    'incentive_payable': f"{b['incentive_payable']:.2f}",
                    'incentive_paid': f"{b['incentive_paid']:.2f}",
                    'incentive_entries_count': len(b['student_incentives']),
                    'student_incentives': b['student_incentives'],
                })

        u_ret_bal = max(Decimal('0.00'), u_ret_ded - u_ret_ref).quantize(Decimal('0.01'))
        u_inc_unpaid = max(Decimal('0.00'), u_inc_tot - u_inc_paid).quantize(Decimal('0.01'))
        u_combined = (u_ret_bal + u_inc_unpaid).quantize(Decimal('0.01'))

        grand_ret_deducted += u_ret_ded
        grand_ret_refunded += u_ret_ref
        grand_inc_total += u_inc_tot
        grand_inc_pending += u_inc_pend
        grand_inc_approved += u_inc_app
        grand_inc_payable += u_inc_pay
        grand_inc_paid += u_inc_paid

        row = {
            **meta,
            'total_retention_deducted': f"{u_ret_ded:.2f}",
            'total_retention_refunded': f"{u_ret_ref:.2f}",
            'balance_retention_amount': f"{u_ret_bal:.2f}",
            'total_incentive_amount': f"{u_inc_tot:.2f}",
            'incentive_pending_approval': f"{u_inc_pend:.2f}",
            'incentive_approved': f"{u_inc_app:.2f}",
            'incentive_payable': f"{u_inc_pay:.2f}",
            'incentive_paid': f"{u_inc_paid:.2f}",
            'incentive_unpaid': f"{u_inc_unpaid:.2f}",
            'combined_pending_total': f"{u_combined:.2f}",
            'incentive_entries_count': len(user_all_students[uid]),
        }
        if include_breakdowns:
            row['monthly_breakdown'] = monthly_rows
            row['student_incentive_breakdown'] = user_all_students[uid]
        results.append(row)

    grand_ret_balance = max(Decimal('0.00'), grand_ret_deducted - grand_ret_refunded).quantize(Decimal('0.01'))
    grand_inc_unpaid = max(Decimal('0.00'), grand_inc_total - grand_inc_paid).quantize(Decimal('0.01'))
    summary = {
        'total_users': len(results),
        'total_retention_deducted': f"{grand_ret_deducted:.2f}",
        'total_retention_refunded': f"{grand_ret_refunded:.2f}",
        'total_retention_balance': f"{grand_ret_balance:.2f}",
        'total_incentive_amount': f"{grand_inc_total:.2f}",
        'total_incentive_pending_approval': f"{grand_inc_pending:.2f}",
        'total_incentive_approved': f"{grand_inc_approved:.2f}",
        'total_incentive_payable': f"{grand_inc_payable:.2f}",
        'total_incentive_paid': f"{grand_inc_paid:.2f}",
        'total_incentive_unpaid': f"{grand_inc_unpaid:.2f}",
        'combined_pending_total': f"{(grand_ret_balance + grand_inc_unpaid):.2f}",
    }
    return results, summary


class UserRetentionIncentiveSummaryView(APIView):
    """
    GET /api/v1/incentives/user-retention-incentives/
    List ALL staff/faculty users with their total Retention and total Incentive amounts.
    (Use GET /api/v1/incentives/user-retention-incentives/<user_id>/ for a user's
    monthly breakdown and student-wise incentive breakdown.)

    Query params (all optional):
      - year, month, branch_id, role, search
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _is_manager_viewer(request.user):
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        results, summary = _build_user_retention_incentive_data(
            request,
            include_breakdowns=False,
            include_all_active_users=True,
        )
        return Response({
            'success': True,
            'count': len(results),
            'summary': summary,
            'data': results,
        })


class UserRetentionIncentiveDetailView(APIView):
    """
    GET /api/v1/incentives/user-retention-incentives/<uuid:user_id>/
    Detailed monthly retention & incentive breakdown AND student-wise incentive
    breakdown for a single user.

    Query params (all optional):
      - year, month, branch_id
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, user_id):
        if not _is_manager_viewer(request.user):
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        results, _ = _build_user_retention_incentive_data(
            request,
            target_user_id=user_id,
            include_breakdowns=True,
            include_all_active_users=False,
        )
        if not results:
            return Response({'success': False, 'message': 'User not found.'}, status=status.HTTP_404_NOT_FOUND)

        return Response({
            'success': True,
            'data': results[0],
        })
