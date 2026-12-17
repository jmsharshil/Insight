import calendar
import tempfile
from datetime import date, datetime, time
from decimal import Decimal
from unittest.mock import patch

from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from attendance.models import EmployeeAttendanceRecord
from auth_user.models import Organization, User
from batches.models import Batch, Course, Subject
from branch.models import Branch
from faculty.models import FacultyProfile, SessionReport
from leave.models import LateEntryRecord, LeaveApplication, LeaveBalance, PublicHoliday
from payroll.models import PayrollRun, PaySlip
from payroll.serializers import PaySlipSerializer
from payroll.utils import (
    compute_payslip_for_faculty,
    compute_payslip_for_user,
    preview_payslip_for_faculty,
)


def _branch_save_no_qr(self, *args, **kwargs):
    from django.db.models import Model
    if not self.name:
        self.name = 'Test Branch'
    Model.save(self, *args, **kwargs)


class SandwichLeaveAndPayrollTests(TestCase):
    """
    End-to-end tests for Sandwich Leave rules:
    - Paid & Sick leave sandwich: deducts 3 days (or 2+N) from LeaveBalance, ₹0 salary cut.
    - Unpaid / Casual leave sandwich: deducts 3 days (or 2+N) from BOTH salary AND LeaveBalance.
    - Mixed leave types (e.g. Paid on Sat + Casual on Mon): NOT considered sandwich leave.
    - Insufficient Paid/Sick balance for sandwich leave is blocked on apply.
    - Cross-month unpaid/casual sandwich splits cleanly without double-counting.
    - Auto-generated late-entry leaves do not trigger sandwich leave.
    - Retroactive PublicHoliday triggers sandwich sync (balance + payroll).
    - Rejecting a second pending leave clears pending sandwich flags cleanly.
    """

    def setUp(self):
        self.client = APIClient()
        self.media_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.media_dir.cleanup)
        local_storage = FileSystemStorage(location=self.media_dir.name)
        storage_override = override_settings(
            MEDIA_ROOT=self.media_dir.name,
            EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
            PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],
            STORAGES={
                'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
            },
        )
        storage_override.enable()
        self.addCleanup(storage_override.disable)

        doc_field = LeaveApplication._meta.get_field('supporting_document')
        orig_doc_storage = doc_field.storage
        doc_field.storage = local_storage
        self.addCleanup(setattr, doc_field, 'storage', orig_doc_storage)

        audit_blob_patcher = patch('auditlog.blob_service.upload_log_file', return_value=None)
        audit_blob_patcher.start()
        self.addCleanup(audit_blob_patcher.stop)

        self.org = Organization.objects.create(name='Sandwich Test Org')
        with patch.object(Branch, 'save', _branch_save_no_qr):
            self.branch = Branch.objects.create(
                name='Sandwich Branch',
                organization=self.org,
                address='123 Main St',
                city='Ahmedabad',
                state='Gujarat',
                pincode='380001',
                phone='9876543210',
                email='sandwich@branch.com',
            )

        self.super_admin = User.objects.create_user(
            username='sa_sandwich',
            email='sa_sandwich@test.com',
            password='pw',
            name='Super Admin',
            role='super_admin',
            organization=self.org,
            branch=self.branch,
        )
        self.staff = User.objects.create_user(
            username='staff_sandwich',
            email='staff_sandwich@test.com',
            password='pw',
            name='Staff Member',
            role='accountant',
            employment_type='full_time',
            salary=Decimal('30000.00'),  # daily_rate = 1000.00
            organization=self.org,
            branch=self.branch,
        )
        self.faculty_user = User.objects.create_user(
            username='fac_sandwich',
            email='fac_sandwich@test.com',
            password='pw',
            name='Faculty Member',
            role='faculty',
            employment_type='full_time',
            salary=Decimal('30000.00'),
            organization=self.org,
            branch=self.branch,
        )
        self.faculty = FacultyProfile.objects.create(
            user=self.faculty_user,
            branch=self.branch,
            employment_type='full_time',
            salary=Decimal('30000.00'),
            joining_date=date(2025, 1, 1),
        )
        self.subject = Subject.objects.create(name='Math', code='MAT101')
        self.course = Course.objects.create(name='Science', code='SCI101')
        self.batch = Batch.objects.create(
            name='Batch A',
            branch=self.branch,
            course=self.course,
            start_date=date(2025, 1, 1),
            end_date=date(2027, 12, 31),
        )

        # Give generous paid, sick, and casual leave balances
        for u in (self.staff, self.faculty_user):
            for lt in ('paid', 'sick', 'casual'):
                LeaveBalance.objects.create(
                    user=u,
                    leave_type=lt,
                    year=2026,
                    total_days=Decimal('12.0'),
                    used_days=Decimal('0.0'),
                )

    def _weekdays_in_month(self, year, month, exclude_dates=()):
        num_days = calendar.monthrange(year, month)[1]
        excl = set(exclude_dates)
        return [
            date(year, month, d)
            for d in range(1, num_days + 1)
            if calendar.weekday(year, month, d) < 6 and date(year, month, d) not in excl
        ]

    def _mark_staff_present_except(self, user, year, month, excluded_dates):
        for d in self._weekdays_in_month(year, month, exclude_dates=excluded_dates):
            EmployeeAttendanceRecord.objects.create(
                user=user,
                branch=self.branch,
                date=d,
                checked_in_at=timezone.make_aware(datetime.combine(d, time(9, 0))),
                checked_out_at=timezone.make_aware(datetime.combine(d, time(18, 0))),
                status='present',
            )

    def _mark_faculty_sessions_except(self, year, month, excluded_dates):
        for d in self._weekdays_in_month(year, month, exclude_dates=excluded_dates):
            SessionReport.objects.create(
                branch=self.branch,
                faculty=self.faculty,
                session_date=d,
                subject=self.subject,
                batch=self.batch,
                start_time=time(10, 0),
                end_time=time(11, 0),
                duration_minutes=60,
            )

    def _submit_leave(self, user, from_date, to_date, now_dt, leave_type='paid', supporting_document=None):
        self.client.force_authenticate(user=user)
        payload = {
            'leave_type': leave_type,
            'from_date': from_date,
            'to_date': to_date,
            'reason': 'Sandwich test leave',
        }
        if supporting_document:
            payload['supporting_document'] = supporting_document
        fmt = 'multipart' if supporting_document else 'json'
        with (
            patch('leave.views.timezone.now', return_value=now_dt),
            patch('leave.views.notify'),
            patch('leave.utils.get_initial_approver_roles', return_value=[]),
        ):
            return self.client.post('/api/v1/leave/', payload, format=fmt)

    def _approve_leave(self, leave_id):
        self.client.force_authenticate(user=self.super_admin)
        with (
            patch('leave.views.notify'),
            patch('chat.notifications.send_whatsapp_with_fallback'),
        ):
            return self.client.post(f'/api/v1/leave/{leave_id}/approve/', {}, format='json')

    def test_single_spanning_paid_leave_across_sunday_deducts_3_balance_and_zero_salary(self):
        """
        Paid Leave Sat Nov 14 -> Mon Nov 16 (Sun Nov 15 in between):
        - Flagged as Sandwich Leave (3.0 days)
        - Paid LeaveBalance deducts 3.0 days (used_days=3.0)
        - Salary deduction is ₹0.00 (no salary cut for Paid Leave)
        """
        now_dt = timezone.make_aware(datetime(2026, 11, 1, 10, 0))
        resp = self._submit_leave(self.staff, '2026-11-14', '2026-11-16', now_dt, leave_type='paid')
        self.assertEqual(resp.status_code, 201, resp.data)
        data = resp.data['data']
        self.assertTrue(data['is_sandwich'])
        self.assertEqual(Decimal(str(data['total_days'])), Decimal('3.0'))
        self.assertEqual(Decimal(str(data['sandwich_days'])), Decimal('1.0'))
        self.assertEqual(data['sandwich_dates'], ['2026-11-15'])
        self.assertEqual(data['effective_leave_type'], 'sandwich')

        self.assertEqual(self._approve_leave(data['id']).status_code, 200)

        bal = LeaveBalance.objects.get(user=self.staff, leave_type='paid', year=2026)
        self.assertEqual(bal.used_days, Decimal('3.0'))
        self.assertEqual(bal.remaining_days, Decimal('9.0'))

        self._mark_staff_present_except(self.staff, 2026, 11, [date(2026, 11, 14), date(2026, 11, 16)])
        run = PayrollRun.objects.create(
            branch=self.branch, month=11, year=2026, status='draft', generated_by=self.super_admin
        )
        ps = compute_payslip_for_user(self.staff, 11, 2026, run)
        self.assertEqual(ps.absence_deductions, Decimal('0.00'))
        self.assertEqual(ps.leave_deductions, Decimal('0.00'))
        self.assertEqual(ps.net_salary, Decimal('30000.00'))
        self.assertEqual(ps.leaves_taken, 3)

        serialized = PaySlipSerializer(ps).data
        self.assertEqual(len(serialized['leave_notes']), 1)
        self.assertTrue(serialized['leave_notes'][0]['is_sandwich'])
        self.assertFalse(serialized['leave_notes'][0]['is_unpaid'])

    def test_single_spanning_sick_leave_across_public_holiday_deducts_3_balance_and_zero_salary(self):
        """
        Thu Nov 12 is PublicHoliday.
        - Direct leave on Thu Nov 12 or Wed-Thu is still blocked (400).
        - Sick Leave Wed Nov 11 -> Fri Nov 13 is ALLOWED, marked Sandwich Leave,
          deducts 3.0 days from sick LeaveBalance, and ₹0.00 salary cut for faculty.
        """
        PublicHoliday.objects.create(
            organization=self.org,
            date=date(2026, 11, 12),
            name='Diwali',
            year=2026,
            created_by=self.super_admin,
        )
        now_dt = timezone.make_aware(datetime(2026, 11, 1, 10, 0))

        blocked_single = self._submit_leave(self.faculty_user, '2026-11-12', '2026-11-12', now_dt, leave_type='casual')
        self.assertEqual(blocked_single.status_code, 400)
        self.assertIn('public holidays', blocked_single.data['message'].lower())

        blocked_end = self._submit_leave(self.faculty_user, '2026-11-11', '2026-11-12', now_dt, leave_type='casual')
        self.assertEqual(blocked_end.status_code, 400)

        proof = SimpleUploadedFile('doctor.pdf', b'pdf', content_type='application/pdf')
        resp = self._submit_leave(
            self.faculty_user, '2026-11-11', '2026-11-13', now_dt,
            leave_type='sick', supporting_document=proof,
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        data = resp.data['data']
        self.assertTrue(data['is_sandwich'])
        self.assertEqual(Decimal(str(data['total_days'])), Decimal('3.0'))
        self.assertEqual(data['sandwich_dates'], ['2026-11-12'])

        self.assertEqual(self._approve_leave(data['id']).status_code, 200)

        sick_bal = LeaveBalance.objects.get(user=self.faculty_user, leave_type='sick', year=2026)
        self.assertEqual(sick_bal.used_days, Decimal('3.0'))

        self._mark_faculty_sessions_except(2026, 11, [date(2026, 11, 11), date(2026, 11, 12), date(2026, 11, 13)])
        run = PayrollRun.objects.create(
            branch=self.branch, month=11, year=2026, status='draft', generated_by=self.super_admin
        )
        ps = compute_payslip_for_faculty(self.faculty, 11, 2026, run)
        self.assertEqual(ps.absence_deductions, Decimal('0.00'))
        self.assertEqual(ps.leave_deductions, Decimal('0.00'))
        self.assertEqual(ps.net_salary, Decimal('30000.00'))
        self.assertEqual(ps.leaves_taken, 3)

        preview = preview_payslip_for_faculty(self.faculty, 11, 2026)
        self.assertEqual(Decimal(preview['leave_deductions']), Decimal('0.00'))
        self.assertEqual(Decimal(preview['net_salary']), Decimal('30000.00'))

    def test_two_separate_paid_leaves_bracketing_sunday_deducts_3_balance_and_zero_salary(self):
        """
        Sat Nov 14 Paid Leave (approved -> used=1.0) + Mon Nov 16 Paid Leave (approved):
        - Both marked is_sandwich=True
        - Paid LeaveBalance used_days becomes 3.0 (Sat + Sun + Mon)
        - Salary deduction is ₹0.00
        """
        now_dt = timezone.make_aware(datetime(2026, 11, 1, 10, 0))

        r1 = self._submit_leave(self.staff, '2026-11-14', '2026-11-14', now_dt, leave_type='paid')
        self.assertEqual(r1.status_code, 201, r1.data)
        self.assertFalse(r1.data['data']['is_sandwich'])
        leave1_id = r1.data['data']['id']
        self.assertEqual(self._approve_leave(leave1_id).status_code, 200)

        bal = LeaveBalance.objects.get(user=self.staff, leave_type='paid', year=2026)
        self.assertEqual(bal.used_days, Decimal('1.0'))

        # Submit Mon Paid Leave -> pending Mon immediately shows is_sandwich=True; balance unchanged yet
        r2 = self._submit_leave(self.staff, '2026-11-16', '2026-11-16', now_dt, leave_type='paid')
        self.assertEqual(r2.status_code, 201, r2.data)
        self.assertTrue(r2.data['data']['is_sandwich'])
        self.assertEqual(r2.data['data']['sandwich_dates'], ['2026-11-15'])
        leave2_id = r2.data['data']['id']

        l1 = LeaveApplication.objects.get(id=leave1_id)
        self.assertFalse(l1.is_sandwich)
        bal.refresh_from_db()
        self.assertEqual(bal.used_days, Decimal('1.0'))

        # Approve Mon -> BOTH become approved sandwich leaves & balance deducts 3.0 total!
        self.assertEqual(self._approve_leave(leave2_id).status_code, 200)
        l1.refresh_from_db()
        l2 = LeaveApplication.objects.get(id=leave2_id)
        self.assertTrue(l1.is_sandwich)
        self.assertTrue(l2.is_sandwich)
        self.assertEqual(l1.sandwich_days + l2.sandwich_days, Decimal('1.0'))

        bal.refresh_from_db()
        self.assertEqual(bal.used_days, Decimal('3.0'))

        self._mark_staff_present_except(self.staff, 2026, 11, [date(2026, 11, 14), date(2026, 11, 16)])
        run = PayrollRun.objects.create(
            branch=self.branch, month=11, year=2026, status='draft', generated_by=self.super_admin
        )
        ps = compute_payslip_for_user(self.staff, 11, 2026, run)
        self.assertEqual(ps.absence_deductions, Decimal('0.00'))
        self.assertEqual(ps.leave_deductions, Decimal('0.00'))
        self.assertEqual(ps.net_salary, Decimal('30000.00'))

    def test_two_separate_casual_unpaid_leaves_bracketing_sunday_deducts_3_salary_and_3_balance(self):
        """
        Sat Nov 14 Casual/Unpaid Leave + Mon Nov 16 Casual/Unpaid Leave (Sun Nov 15 in between):
        - Both marked is_sandwich=True
        - Casual LeaveBalance deducts 3.0 days (used_days=3.0)
        - Payroll deducts 3 days salary (₹3,000)
        - API filters ?leave_type=sandwich and ?is_sandwich=true return both leaves
        """
        now_dt = timezone.make_aware(datetime(2026, 11, 1, 10, 0))
        r1 = self._submit_leave(self.staff, '2026-11-14', '2026-11-14', now_dt, leave_type='casual')
        r2 = self._submit_leave(self.staff, '2026-11-16', '2026-11-16', now_dt, leave_type='casual')
        self.assertEqual(r1.status_code, 201, r1.data)
        self.assertEqual(r2.status_code, 201, r2.data)
        leave1_id = r1.data['data']['id']
        leave2_id = r2.data['data']['id']

        self.assertEqual(self._approve_leave(leave1_id).status_code, 200)
        self.assertEqual(self._approve_leave(leave2_id).status_code, 200)

        bal = LeaveBalance.objects.get(user=self.staff, leave_type='casual', year=2026)
        self.assertEqual(bal.used_days, Decimal('3.0'))

        self._mark_staff_present_except(self.staff, 2026, 11, [date(2026, 11, 14), date(2026, 11, 16)])
        run = PayrollRun.objects.create(
            branch=self.branch, month=11, year=2026, status='draft', generated_by=self.super_admin
        )
        ps = compute_payslip_for_user(self.staff, 11, 2026, run)
        self.assertEqual(ps.absence_deductions, Decimal('0.00'))
        self.assertEqual(ps.leave_deductions, Decimal('3000.00'))
        self.assertEqual(ps.net_salary, Decimal('27000.00'))
        self.assertEqual(ps.leaves_taken, 3)
        self.assertIn('Sandwich leave (3 days', ps.deduction_note)

        serialized = PaySlipSerializer(ps).data
        self.assertEqual(len(serialized['leave_notes']), 2)
        self.assertTrue(all(n['is_sandwich'] and n['is_unpaid'] for n in serialized['leave_notes']))

        # API filtering
        self.client.force_authenticate(user=self.super_admin)
        list_by_type = self.client.get('/api/v1/leave/?leave_type=sandwich')
        self.assertEqual(list_by_type.status_code, 200)
        self.assertEqual({item['id'] for item in list_by_type.data['data']}, {leave1_id, leave2_id})

        list_by_flag = self.client.get('/api/v1/leave/?is_sandwich=true')
        self.assertEqual(list_by_flag.status_code, 200)
        self.assertEqual({item['id'] for item in list_by_flag.data['data']}, {leave1_id, leave2_id})

    def test_mixed_leave_types_are_not_considered_sandwich_leave(self):
        """
        Sat Nov 14 Paid Leave + Mon Nov 16 Casual/Unpaid Leave (Sun Nov 15 in between):
        - Mixed leave types -> NOT a sandwich leave!
        - Neither leave has is_sandwich=True
        - Paid balance used=1.0, Casual balance used=1.0
        - Payroll deducts ONLY 1 day salary (₹1,000 for Mon Casual Leave; ₹0 for Sat Paid & Sun)
        """
        now_dt = timezone.make_aware(datetime(2026, 11, 1, 10, 0))
        r1 = self._submit_leave(self.staff, '2026-11-14', '2026-11-14', now_dt, leave_type='paid')
        r2 = self._submit_leave(self.staff, '2026-11-16', '2026-11-16', now_dt, leave_type='casual')
        self.assertEqual(r1.status_code, 201, r1.data)
        self.assertEqual(r2.status_code, 201, r2.data)
        self.assertFalse(r1.data['data']['is_sandwich'])
        self.assertFalse(r2.data['data']['is_sandwich'])

        self.assertEqual(self._approve_leave(r1.data['data']['id']).status_code, 200)
        self.assertEqual(self._approve_leave(r2.data['data']['id']).status_code, 200)

        l1 = LeaveApplication.objects.get(id=r1.data['data']['id'])
        l2 = LeaveApplication.objects.get(id=r2.data['data']['id'])
        self.assertFalse(l1.is_sandwich)
        self.assertFalse(l2.is_sandwich)

        paid_bal = LeaveBalance.objects.get(user=self.staff, leave_type='paid', year=2026)
        casual_bal = LeaveBalance.objects.get(user=self.staff, leave_type='casual', year=2026)
        self.assertEqual(paid_bal.used_days, Decimal('1.0'))
        self.assertEqual(casual_bal.used_days, Decimal('1.0'))

        self._mark_staff_present_except(self.staff, 2026, 11, [date(2026, 11, 14), date(2026, 11, 16)])
        run = PayrollRun.objects.create(
            branch=self.branch, month=11, year=2026, status='draft', generated_by=self.super_admin
        )
        ps = compute_payslip_for_user(self.staff, 11, 2026, run)
        self.assertEqual(ps.absence_deductions, Decimal('0.00'))
        self.assertEqual(ps.leave_deductions, Decimal('1000.00'))
        self.assertEqual(ps.net_salary, Decimal('29000.00'))
        self.assertNotIn('Sandwich', ps.deduction_note)

    def test_insufficient_paid_balance_blocks_sandwich_leave_application(self):
        """
        Employee has only 2.0 Paid Leaves left:
        - Single spanning Sat-Mon (needs 3.0) -> blocked (400).
        - Two separate leaves: Sat (1.0) approved -> remaining=1.0; then Mon (needs 2.0 incl Sun) -> blocked (400).
        """
        bal = LeaveBalance.objects.get(user=self.staff, leave_type='paid', year=2026)
        bal.total_days = Decimal('2.0')
        bal.used_days = Decimal('0.0')
        bal.save()

        now_dt = timezone.make_aware(datetime(2026, 11, 1, 10, 0))
        blocked_span = self._submit_leave(self.staff, '2026-11-14', '2026-11-16', now_dt, leave_type='paid')
        self.assertEqual(blocked_span.status_code, 400)
        self.assertIn('sandwich', blocked_span.data['message'].lower())

        # Approve Sat (uses 1.0 -> 1.0 remaining)
        r_sat = self._submit_leave(self.staff, '2026-11-14', '2026-11-14', now_dt, leave_type='paid')
        self.assertEqual(r_sat.status_code, 201)
        self.assertEqual(self._approve_leave(r_sat.data['data']['id']).status_code, 200)

        # Now apply for Mon -> needs 2.0 (Mon + Sun) > 1.0 remaining -> blocked!
        blocked_mon = self._submit_leave(self.staff, '2026-11-16', '2026-11-16', now_dt, leave_type='paid')
        self.assertEqual(blocked_mon.status_code, 400)
        self.assertIn('insufficient balance', blocked_mon.data['message'].lower())

    def test_consecutive_public_holiday_and_sunday_casual_deducts_4_days_salary_and_balance(self):
        """
        Nov 2026: Sat Nov 14 is PublicHoliday, Sun Nov 15 is Sunday.
        Casual Leave on Fri Nov 13 + Casual Leave on Mon Nov 16 -> 4 days balance + 4 days salary (₹4,000)!
        """
        PublicHoliday.objects.create(
            organization=self.org,
            date=date(2026, 11, 14),
            name='Festival Holiday',
            year=2026,
            created_by=self.super_admin,
        )
        now_dt = timezone.make_aware(datetime(2026, 11, 1, 10, 0))
        r1 = self._submit_leave(self.staff, '2026-11-13', '2026-11-13', now_dt, leave_type='casual')
        r2 = self._submit_leave(self.staff, '2026-11-16', '2026-11-16', now_dt, leave_type='casual')
        self.assertEqual(r1.status_code, 201, r1.data)
        self.assertEqual(r2.status_code, 201, r2.data)
        self.assertEqual(self._approve_leave(r1.data['data']['id']).status_code, 200)
        self.assertEqual(self._approve_leave(r2.data['data']['id']).status_code, 200)

        l2 = LeaveApplication.objects.get(id=r2.data['data']['id'])
        self.assertTrue(l2.is_sandwich)
        self.assertEqual(l2.sandwich_dates, ['2026-11-14', '2026-11-15'])
        self.assertEqual(l2.sandwich_days, Decimal('2.0'))

        casual_bal = LeaveBalance.objects.get(user=self.staff, leave_type='casual', year=2026)
        self.assertEqual(casual_bal.used_days, Decimal('4.0'))

        self._mark_staff_present_except(
            self.staff, 2026, 11, [date(2026, 11, 13), date(2026, 11, 14), date(2026, 11, 16)]
        )
        run = PayrollRun.objects.create(
            branch=self.branch, month=11, year=2026, status='draft', generated_by=self.super_admin
        )
        ps = compute_payslip_for_user(self.staff, 11, 2026, run)
        self.assertEqual(ps.absence_deductions, Decimal('0.00'))
        self.assertEqual(ps.leave_deductions, Decimal('4000.00'))
        self.assertEqual(ps.net_salary, Decimal('26000.00'))
        self.assertIn('Sandwich leave (4 days', ps.deduction_note)

    def test_cross_month_casual_sandwich_splits_cleanly_without_double_counting(self):
        """
        Jan/Feb 2026: Casual Leave Sat Jan 31 + Sun Feb 1 + Casual Leave Mon Feb 2.
        - Jan 2026 payslip deducts 1 day (Jan 31 = ₹1,000).
        - Feb 2026 payslip deducts 2 days (Feb 1 Sun + Feb 2 Mon = ₹2,000).
        - Casual LeaveBalance deducts 3.0 days total.
        """
        LeaveApplication.objects.create(
            applied_by=self.staff,
            branch=self.branch,
            leave_type='casual',
            from_date=date(2026, 1, 31),
            to_date=date(2026, 1, 31),
            total_days=Decimal('1.0'),
            reason='Sat casual leave',
            status='approved',
        )
        LeaveApplication.objects.create(
            applied_by=self.staff,
            branch=self.branch,
            leave_type='casual',
            from_date=date(2026, 2, 2),
            to_date=date(2026, 2, 2),
            total_days=Decimal('1.0'),
            reason='Mon casual leave',
            status='approved',
        )

        casual_bal = LeaveBalance.objects.get(user=self.staff, leave_type='casual', year=2026)
        self.assertEqual(casual_bal.used_days, Decimal('3.0'))

        self._mark_staff_present_except(self.staff, 2026, 1, [date(2026, 1, 31)])
        self._mark_staff_present_except(self.staff, 2026, 2, [date(2026, 2, 2)])

        jan_run = PayrollRun.objects.create(
            branch=self.branch, month=1, year=2026, status='draft', generated_by=self.super_admin
        )
        feb_run = PayrollRun.objects.create(
            branch=self.branch, month=2, year=2026, status='draft', generated_by=self.super_admin
        )
        ps_jan = compute_payslip_for_user(self.staff, 1, 2026, jan_run)
        ps_feb = compute_payslip_for_user(self.staff, 2, 2026, feb_run)

        self.assertEqual(ps_jan.leave_deductions, Decimal('1000.00'))
        self.assertEqual(ps_feb.leave_deductions, Decimal('2000.00'))
        self.assertEqual(ps_jan.leave_deductions + ps_feb.leave_deductions, Decimal('3000.00'))

    def test_non_sandwich_leaves_and_auto_generated_leaves_not_affected(self):
        """
        - Isolated Paid Leave on Sat Nov 14 -> 0 salary deduction, 1.0 paid balance.
        - Auto-generated late-entry leave on Sat Nov 21 + Casual Leave on Mon Nov 23 -> NOT a sandwich!
        """
        LeaveApplication.objects.create(
            applied_by=self.staff,
            branch=self.branch,
            leave_type='paid',
            from_date=date(2026, 11, 14),
            to_date=date(2026, 11, 14),
            total_days=Decimal('1.0'),
            reason='Single Sat paid leave',
            status='approved',
        )
        for late_day in (date(2026, 11, 19), date(2026, 11, 20), date(2026, 11, 21)):
            LateEntryRecord.objects.create(
                user=self.staff,
                branch=self.branch,
                date=late_day,
                expected_time=time(9, 0),
                actual_time=time(9, 30),
                late_minutes=30,
                is_penalized=True,
                penalty_type='half_day_deduction',
            )
        LeaveApplication.objects.create(
            applied_by=self.staff,
            branch=self.branch,
            leave_type='casual',
            from_date=date(2026, 11, 21),
            to_date=date(2026, 11, 21),
            is_half_day=True,
            total_days=Decimal('0.5'),
            reason='Auto-deducted: 3 late entries in 11/2026',
            is_auto_generated=True,
            status='approved',
        )
        mon_leave = LeaveApplication.objects.create(
            applied_by=self.staff,
            branch=self.branch,
            leave_type='casual',
            from_date=date(2026, 11, 23),
            to_date=date(2026, 11, 23),
            total_days=Decimal('1.0'),
            reason='Mon casual leave',
            status='approved',
        )
        mon_leave.refresh_from_db()
        self.assertFalse(mon_leave.is_sandwich)

        self._mark_staff_present_except(self.staff, 2026, 11, [date(2026, 11, 14), date(2026, 11, 23)])
        run = PayrollRun.objects.create(
            branch=self.branch, month=11, year=2026, status='draft', generated_by=self.super_admin
        )
        ps = compute_payslip_for_user(self.staff, 11, 2026, run)
        # 0.5 day auto late-entry (₹500) + 1.0 day Mon casual leave (₹1,000) = ₹1,500 (Sun NOT sandwiched!)
        self.assertEqual(ps.leave_deductions, Decimal('1500.00'))
        self.assertNotIn('Sandwich', ps.deduction_note)

    @patch('chat.notifications.send_system_notification')
    def test_retroactive_public_holiday_triggers_sandwich_sync_for_casual_and_paid(self, _mock_notif):
        """
        Wed Nov 11 & Fri Nov 13 approved Casual Leaves -> initially 2.0 balance, ₹2,000 leave deduction
        + ₹1,000 absence for Thu Nov 12.
        Admin later declares Thu Nov 12 as PublicHoliday:
        - Both leaves become is_sandwich=True
        - Casual balance updates from 2.0 -> 3.0
        - Payroll updates to ₹0 absence + ₹3,000 sandwich leave deduction.
        """
        l_wed = LeaveApplication.objects.create(
            applied_by=self.staff,
            branch=self.branch,
            leave_type='casual',
            from_date=date(2026, 11, 11),
            to_date=date(2026, 11, 11),
            total_days=Decimal('1.0'),
            reason='Wed casual leave',
            status='approved',
        )
        l_fri = LeaveApplication.objects.create(
            applied_by=self.staff,
            branch=self.branch,
            leave_type='casual',
            from_date=date(2026, 11, 13),
            to_date=date(2026, 11, 13),
            total_days=Decimal('1.0'),
            reason='Fri casual leave',
            status='approved',
        )
        casual_bal = LeaveBalance.objects.get(user=self.staff, leave_type='casual', year=2026)
        self.assertEqual(casual_bal.used_days, Decimal('2.0'))

        self._mark_staff_present_except(
            self.staff, 2026, 11, [date(2026, 11, 11), date(2026, 11, 12), date(2026, 11, 13)]
        )
        run = PayrollRun.objects.create(
            branch=self.branch, month=11, year=2026, status='draft', generated_by=self.super_admin
        )
        ps_before = compute_payslip_for_user(self.staff, 11, 2026, run)
        self.assertEqual(ps_before.absence_deductions, Decimal('1000.00'))
        self.assertEqual(ps_before.leave_deductions, Decimal('2000.00'))

        # Admin declares Thu Nov 12 as PublicHoliday
        PublicHoliday.objects.create(
            organization=self.org,
            date=date(2026, 11, 12),
            name='Retro Holiday',
            year=2026,
            created_by=self.super_admin,
        )

        l_wed.refresh_from_db()
        l_fri.refresh_from_db()
        self.assertTrue(l_wed.is_sandwich)
        self.assertTrue(l_fri.is_sandwich)
        self.assertEqual(l_wed.sandwich_dates, ['2026-11-12'])

        casual_bal.refresh_from_db()
        self.assertEqual(casual_bal.used_days, Decimal('3.0'))

        ps_after = PaySlip.objects.get(payroll_run=run, user=self.staff, faculty__isnull=True)
        self.assertEqual(ps_after.absence_deductions, Decimal('0.00'))
        self.assertEqual(ps_after.leave_deductions, Decimal('3000.00'))
        self.assertEqual(ps_after.net_salary, Decimal('27000.00'))

    def test_rejecting_second_leave_clears_pending_sandwich_flag(self):
        """
        Sat (pending casual) + Mon (pending casual) -> both show is_sandwich=True.
        Rejecting Mon reverts Sat back to is_sandwich=False.
        """
        now_dt = timezone.make_aware(datetime(2026, 11, 1, 10, 0))
        r1 = self._submit_leave(self.staff, '2026-11-14', '2026-11-14', now_dt, leave_type='casual')
        r2 = self._submit_leave(self.staff, '2026-11-16', '2026-11-16', now_dt, leave_type='casual')
        l1_id = r1.data['data']['id']
        l2_id = r2.data['data']['id']

        l1 = LeaveApplication.objects.get(id=l1_id)
        l2 = LeaveApplication.objects.get(id=l2_id)
        self.assertTrue(l1.is_sandwich)
        self.assertTrue(l2.is_sandwich)

        self.client.force_authenticate(user=self.super_admin)
        with (
            patch('leave.views.notify'),
            patch('chat.notifications.send_whatsapp_with_fallback'),
        ):
            rej = self.client.post(f'/api/v1/leave/{l2_id}/reject/', {'reason': 'Not allowed'}, format='json')
        self.assertEqual(rej.status_code, 200)

        l1.refresh_from_db()
        l2.refresh_from_db()
        self.assertFalse(l1.is_sandwich)
        self.assertEqual(l1.sandwich_days, Decimal('0.0'))
        self.assertEqual(l1.sandwich_dates, [])
        self.assertFalse(l2.is_sandwich)
