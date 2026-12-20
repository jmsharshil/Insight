"""
Regression tests for cascading deletion of Users / FacultyProfiles / Branches
when related PayrollRuns, PaySlips, Attendance, Leave, LateEntry, QRScan,
SessionReport, or PublicHoliday records exist.

Ensures post_delete signals that resync payslips do not re-create orphaned
PaySlip rows during a parent cascade delete (which causes PostgreSQL / SQLite
deferred FK IntegrityError on COMMIT).
"""
from datetime import date, time
from decimal import Decimal
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase
from django.utils import timezone

from attendance.models import EmployeeAttendanceRecord
from auth_user.models import Organization, User
from batches.models import Batch, Course, Subject
from branch.models import Branch
from faculty.models import FacultyProfile, FacultyQRScanLog, SessionReport
from leave.models import LateEntryRecord, LeaveApplication, LeaveBalance, PublicHoliday
from payroll.models import PayrollRun, PaySlip
from payroll.utils import compute_payslip_for_faculty, compute_payslip_for_user


def _branch_save_no_qr(self, *args, **kwargs):
    from django.db.models import Model
    if not self.name:
        self.name = "Test Branch"
    Model.save(self, *args, **kwargs)


class UserDeletionPayrollCascadeTests(TransactionTestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Cascade Test Org")
        with patch.object(Branch, 'save', _branch_save_no_qr):
            self.branch = Branch.objects.create(
                name="Cascade Branch",
                organization=self.org,
                address="123 Main St",
                city="Mumbai",
                state="MH",
                pincode="400001",
                phone="9999999999",
                email="cascade@branch.com",
            )
        self.year = 2026
        self.month = 11
        self.payroll_run = PayrollRun.objects.create(
            branch=self.branch,
            month=self.month,
            year=self.year,
            status='draft',
        )

    def _create_staff_user(self, username="amar_vyas"):
        return User.objects.create_user(
            username=username,
            email=f"{username}@test.com",
            password="pw",
            role="admin_executive",
            employment_type="full_time",
            salary=Decimal("30000.00"),
            organization=self.org,
            branch=self.branch,
            name="Amar Vyas",
            is_active=True,
        )

    def test_queryset_delete_staff_user_with_payslip_and_attendance_succeeds(self):
        """
        Reproduces Django Admin 'Delete selected users' (QuerySet.delete())
        when the user has a draft PaySlip plus attendance/leave/late records.
        """
        user = self._create_staff_user("amar_staff")
        other_user = self._create_staff_user("other_staff")

        EmployeeAttendanceRecord.objects.create(
            user=user,
            branch=self.branch,
            date=date(self.year, self.month, 10),
            status='present',
        )
        LeaveBalance.objects.create(
            user=user,
            leave_type='casual',
            year=self.year,
            total_days=Decimal('10.0'),
            used_days=Decimal('1.0'),
        )
        LeaveApplication.objects.create(
            applied_by=user,
            branch=self.branch,
            leave_type='casual',
            from_date=date(self.year, self.month, 12),
            to_date=date(self.year, self.month, 12),
            total_days=Decimal('1.0'),
            balance_deducted_days=Decimal('1.0'),
            reason="Personal",
            status='approved',
        )
        LateEntryRecord.objects.create(
            user=user,
            branch=self.branch,
            date=date(self.year, self.month, 11),
            expected_time=time(9, 0),
            actual_time=time(9, 30),
            late_minutes=30,
        )

        compute_payslip_for_user(user, self.month, self.year, self.payroll_run)
        other_ps = compute_payslip_for_user(other_user, self.month, self.year, self.payroll_run)
        self.assertEqual(PaySlip.objects.filter(user=user).count(), 1)

        # Mimics Django Admin changelist delete_selected action
        User.objects.filter(id=user.id).delete()
        connection.check_constraints()

        self.assertFalse(User.objects.filter(id=user.id).exists())
        self.assertEqual(PaySlip.objects.filter(user_id=user.id).count(), 0)
        self.assertTrue(PaySlip.objects.filter(id=other_ps.id).exists())
        self.payroll_run.refresh_from_db()
        self.assertEqual(self.payroll_run.total_amount, other_ps.net_salary)

    def test_instance_delete_faculty_user_with_payslip_scans_and_sessions_succeeds(self):
        """
        Deleting a faculty User with PaySlip, EmployeeAttendanceRecord,
        FacultyQRScanLog, and SessionReport must not recreate an orphan PaySlip.
        """
        user = User.objects.create_user(
            username="amar_faculty",
            email="amar_faculty@test.com",
            password="pw",
            role="faculty",
            employment_type="full_time",
            salary=Decimal("40000.00"),
            organization=self.org,
            branch=self.branch,
            name="Amar Faculty",
            is_active=True,
        )
        fp = FacultyProfile.objects.create(
            user=user,
            branch=self.branch,
            qualification="M.Sc",
            specialization="Physics",
            employment_type="full_time",
            joining_date=date(2025, 1, 1),
            salary=Decimal("40000.00"),
        )
        course = Course.objects.create(
            organization=self.org,
            name="CS Executive",
            code="CSE-CASC",
        )
        batch = Batch.objects.create(
            organization=self.org,
            branch=self.branch,
            course=course,
            name="Morning Batch",
            batch_code="MB-CASC-01",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
        )
        subject = Subject.objects.create(
            organization=self.org,
            name="Physics",
            code="PHY-CASC",
        )

        EmployeeAttendanceRecord.objects.create(
            user=user,
            branch=self.branch,
            date=date(self.year, self.month, 10),
            status='present',
        )
        scan = FacultyQRScanLog.objects.create(
            faculty=fp,
            branch=self.branch,
            scan_type='check_in',
        )
        FacultyQRScanLog.objects.filter(id=scan.id).update(
            scanned_at=timezone.make_aware(timezone.datetime(self.year, self.month, 10, 9, 0))
        )
        SessionReport.objects.create(
            faculty=fp,
            branch=self.branch,
            batch=batch,
            subject=subject,
            session_date=date(self.year, self.month, 10),
            chapter_covered="Kinematics",
            start_time=time(10, 0),
            end_time=time(12, 0),
        )

        compute_payslip_for_faculty(fp, self.month, self.year, self.payroll_run)
        self.assertEqual(PaySlip.objects.filter(user=user).count(), 1)

        user.delete()
        connection.check_constraints()

        self.assertFalse(User.objects.filter(id=user.id).exists())
        self.assertEqual(PaySlip.objects.filter(user_id=user.id).count(), 0)

    def test_delete_faculty_profile_with_payslip_and_scans_succeeds(self):
        """
        Deleting a FacultyProfile directly must not recreate an orphan PaySlip
        when FacultyQRScanLog post_delete fires.
        """
        user = User.objects.create_user(
            username="fp_del_faculty",
            email="fp_del_faculty@test.com",
            password="pw",
            role="faculty",
            employment_type="full_time",
            salary=Decimal("35000.00"),
            organization=self.org,
            branch=self.branch,
            name="FP Delete Faculty",
            is_active=True,
        )
        fp = FacultyProfile.objects.create(
            user=user,
            branch=self.branch,
            qualification="M.Sc",
            specialization="Math",
            employment_type="full_time",
            joining_date=date(2025, 1, 1),
            salary=Decimal("35000.00"),
        )
        scan = FacultyQRScanLog.objects.create(
            faculty=fp,
            branch=self.branch,
            scan_type='check_in',
        )
        FacultyQRScanLog.objects.filter(id=scan.id).update(
            scanned_at=timezone.make_aware(timezone.datetime(self.year, self.month, 10, 9, 0))
        )
        compute_payslip_for_faculty(fp, self.month, self.year, self.payroll_run)
        self.assertEqual(PaySlip.objects.filter(faculty=fp).count(), 1)

        fp.delete()
        connection.check_constraints()

        self.assertFalse(FacultyProfile.objects.filter(id=fp.id).exists())
        self.assertEqual(PaySlip.objects.filter(faculty_id=fp.id).count(), 0)

    def test_admin_changelist_delete_selected_user_succeeds(self):
        """
        Exercises the exact Django Admin changelist POST delete_selected flow
        (/admin/auth_user/user/) for a user with PaySlip + attendance records.
        """
        superuser = User.objects.create_superuser(
            username="admin_tester",
            email="admin_tester@test.com",
            password="adminpassword",
            organization=self.org,
            branch=self.branch,
            name="Admin Tester",
        )
        target_user = self._create_staff_user("amar_vyas_admin")
        EmployeeAttendanceRecord.objects.create(
            user=target_user,
            branch=self.branch,
            date=date(self.year, self.month, 10),
            status='present',
        )
        compute_payslip_for_user(target_user, self.month, self.year, self.payroll_run)

        self.client.force_login(superuser)
        response = self.client.post(
            "/admin/auth_user/user/?q=amar+vyas",
            data={
                "action": "delete_selected",
                "_selected_action": [str(target_user.id)],
                "post": "yes",
            },
        )
        self.assertEqual(response.status_code, 302)
        connection.check_constraints()
        self.assertFalse(User.objects.filter(id=target_user.id).exists())
        self.assertEqual(PaySlip.objects.filter(user_id=target_user.id).count(), 0)

    def test_delete_branch_with_holiday_and_draft_payroll_run_succeeds(self):
        """
        Deleting a Branch that has both a PublicHoliday and a draft PayrollRun
        with PaySlips must not recreate orphaned PaySlips via PublicHoliday post_delete.
        """
        user = self._create_staff_user("branch_del_staff")
        PublicHoliday.objects.create(
            branch=self.branch,
            organization=self.org,
            date=date(self.year, self.month, 14),
            name="Test Holiday",
            year=self.year,
        )
        compute_payslip_for_user(user, self.month, self.year, self.payroll_run)
        self.assertEqual(PaySlip.objects.filter(payroll_run=self.payroll_run).count(), 1)

        self.branch.delete()
        connection.check_constraints()

        self.assertFalse(Branch.objects.filter(id=self.branch.id).exists())
        self.assertEqual(PaySlip.objects.filter(payroll_run_id=self.payroll_run.id).count(), 0)

    def test_direct_attendance_delete_still_syncs_draft_payslip(self):
        """
        Deleting an EmployeeAttendanceRecord directly (not via User/Branch cascade)
        must still trigger automatic payslip recomputation.
        """
        user = self._create_staff_user("direct_att_staff")
        att = EmployeeAttendanceRecord.objects.create(
            user=user,
            branch=self.branch,
            date=date(self.year, self.month, 10),
            status='absent',
        )
        ps_before = compute_payslip_for_user(user, self.month, self.year, self.payroll_run)
        old_ps_id = ps_before.id

        att.delete()

        ps_after = PaySlip.objects.get(payroll_run=self.payroll_run, user=user)
        # Recomputed payslip was created (new row) when attendance record was deleted directly
        self.assertNotEqual(ps_after.id, old_ps_id)

    def test_direct_leave_delete_still_refunds_balance_and_syncs_payslip(self):
        """
        Deleting a LeaveApplication directly (not via User cascade) must still
        refund LeaveBalance and recompute the draft payslip.
        """
        user = self._create_staff_user("direct_leave_staff")
        bal = LeaveBalance.objects.create(
            user=user,
            leave_type='casual',
            year=self.year,
            total_days=Decimal('10.0'),
            used_days=Decimal('2.0'),
        )
        leave_app = LeaveApplication.objects.create(
            applied_by=user,
            branch=self.branch,
            leave_type='casual',
            from_date=date(self.year, self.month, 12),
            to_date=date(self.year, self.month, 12),
            total_days=Decimal('1.0'),
            balance_deducted_days=Decimal('1.0'),
            reason="Personal",
            status='approved',
        )
        ps_before = compute_payslip_for_user(user, self.month, self.year, self.payroll_run)
        old_ps_id = ps_before.id

        leave_app.delete()

        bal.refresh_from_db()
        self.assertEqual(bal.used_days, Decimal('1.0'))
        ps_after = PaySlip.objects.get(payroll_run=self.payroll_run, user=user)
        self.assertNotEqual(ps_after.id, old_ps_id)
