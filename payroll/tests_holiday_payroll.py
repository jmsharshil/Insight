"""
Tests for retroactive PublicHoliday handling in Payroll and Payroll Regeneration.

Verifies:
1. Public holidays do not cause absence deductions for full-time staff or faculty
   (both compute_payslip_* and preview_payslip_for_faculty).
2. Adding a past holiday (e.g. Diwali in November of current year) converts
   'absent' attendance records to 'public_holiday' and automatically updates
   non-disbursed November payslips (draft / pending_approval / approved).
3. Existing payrolls for OTHER months, OTHER orgs/branches, and DISBURSED runs
   are NOT impacted automatically.
4. Explicit regeneration via POST /api/v1/payroll/<id>/regenerate/ and
   POST /api/v1/payroll/ (with regenerate=True) recalculates already-generated
   November payslips (including approved or force=True disbursed runs) while
   preserving manual adjustments, is_disbursed, and linked reimbursements.
"""
import calendar
from datetime import date, datetime, time
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from attendance.models import EmployeeAttendanceRecord
from auth_user.models import Organization, User
from batches.models import Batch, Course, Subject
from branch.models import Branch
from faculty.models import FacultyProfile, SessionReport
from leave.models import PublicHoliday
from payroll.models import PayrollRun, PaySlip
from payroll.utils import (
    compute_payslip_for_faculty,
    compute_payslip_for_user,
    preview_payslip_for_faculty,
)
from reimbursements.models import Reimbursement


def _branch_save_no_qr(self, *args, **kwargs):
    from django.db.models import Model
    if not self.name:
        self.name = "Test Branch"
    Model.save(self, *args, **kwargs)


class HolidayPayrollAndRegenerationTests(TestCase):

    def setUp(self):
        self.client = APIClient()
        self.year = timezone.localtime(timezone.now()).year
        # Use November (month=11) if already in or past November; otherwise use January
        # so the tested month is never a future month relative to today.
        now_local = timezone.localtime(timezone.now()).date()
        if now_local.month >= 11:
            self.target_month = 11
            self.other_month = 10
        else:
            self.target_month = max(1, now_local.month - 1) if now_local.month > 1 else 1
            self.other_month = max(1, self.target_month - 1) if self.target_month > 1 else 1

        self.org = Organization.objects.create(name="Diwali Org")
        self.other_org = Organization.objects.create(name="Other Org")

        with patch.object(Branch, 'save', _branch_save_no_qr):
            self.branch = Branch.objects.create(
                name="Main Branch",
                organization=self.org,
                address="123 Main St",
                city="Mumbai",
                state="MH",
                pincode="400001",
                phone="9999999999",
                email="main@branch.com",
            )
            self.other_branch = Branch.objects.create(
                name="Second Branch",
                organization=self.org,
                address="456 Side St",
                city="Mumbai",
                state="MH",
                pincode="400002",
                phone="8888888888",
                email="second@branch.com",
            )
            self.foreign_branch = Branch.objects.create(
                name="Foreign Branch",
                organization=self.other_org,
                address="789 Other St",
                city="Pune",
                state="MH",
                pincode="411001",
                phone="7777777777",
                email="foreign@branch.com",
            )

        self.super_admin = User.objects.create_user(
            username="super_admin_hol",
            email="super_admin_hol@test.com",
            password="pw",
            role="super_admin",
            organization=self.org,
            branch=self.branch,
            name="Super Admin",
        )

        self.staff = User.objects.create_user(
            username="staff_hol",
            email="staff_hol@test.com",
            password="pw",
            role="admin_executive",
            employment_type="full_time",
            salary=Decimal("30000.00"),
            organization=self.org,
            branch=self.branch,
            name="Staff One",
        )

        self.faculty_user = User.objects.create_user(
            username="faculty_hol",
            email="faculty_hol@test.com",
            password="pw",
            role="faculty",
            employment_type="full_time",
            salary=Decimal("30000.00"),
            organization=self.org,
            branch=self.branch,
            name="Faculty One",
        )
        self.faculty = FacultyProfile.objects.create(
            user=self.faculty_user,
            branch=self.branch,
            employment_type="full_time",
            salary=Decimal("30000.00"),
            joining_date=date(self.year, 1, 1),
        )

        self.foreign_staff = User.objects.create_user(
            username="foreign_staff_hol",
            email="foreign_staff_hol@test.com",
            password="pw",
            role="admin_executive",
            employment_type="full_time",
            salary=Decimal("30000.00"),
            organization=self.other_org,
            branch=self.foreign_branch,
            name="Foreign Staff",
        )

        self.subject = Subject.objects.create(name="Physics", code="PHY101")
        self.course = Course.objects.create(name="Science", code="SCI101")
        self.batch = Batch.objects.create(
            name="Batch 1",
            branch=self.branch,
            course=self.course,
            start_date=date(self.year, 1, 1),
            end_date=date(self.year, 12, 31),
        )

    def _weekdays_in_month(self, month):
        num_days = calendar.monthrange(self.year, month)[1]
        return [
            date(self.year, month, d)
            for d in range(1, num_days + 1)
            if calendar.weekday(self.year, month, d) < 6
        ]

    def _mark_staff_attendance(self, user, branch, att_date, status_val="present"):
        dt_in = timezone.make_aware(datetime.combine(att_date, time(9, 0))) if status_val == "present" else None
        dt_out = timezone.make_aware(datetime.combine(att_date, time(18, 0))) if status_val == "present" else None
        return EmployeeAttendanceRecord.objects.create(
            user=user,
            branch=branch,
            date=att_date,
            checked_in_at=dt_in,
            checked_out_at=dt_out,
            status=status_val,
        )

    def _mark_faculty_session(self, s_date):
        return SessionReport.objects.create(
            branch=self.branch,
            faculty=self.faculty,
            session_date=s_date,
            subject=self.subject,
            batch=self.batch,
            start_time=time(10, 0),
            end_time=time(11, 0),
            duration_minutes=60,
        )

    @patch('chat.notifications.send_system_notification')
    def test_retroactive_diwali_holiday_fixes_attendance_and_removes_payroll_deduction(self, _mock_notif):
        """
        End-to-end Diwali scenario:
        1. Staff & Faculty attend every weekday in November EXCEPT 2 Diwali days (marked absent).
        2. November payroll is generated (approved) -> both have 2-day absence deductions (₹2000).
        3. October payroll (disbursed) & another org's November payroll also exist.
        4. Admin publishes the 2 Diwali holidays via API.
        5. Attendance on those 2 days becomes 'public_holiday', November payslips auto-update to ₹0
           absence deduction, while October payroll and the other org's payroll remain untouched.
        """
        weekdays = self._weekdays_in_month(self.target_month)
        diwali_days = weekdays[5:7]  # 2 weekdays in target month
        worked_days = [d for d in weekdays if d not in diwali_days]

        for d in worked_days:
            self._mark_staff_attendance(self.staff, self.branch, d, "present")
            self._mark_faculty_session(d)
            self._mark_staff_attendance(self.foreign_staff, self.foreign_branch, d, "present")
        for d in diwali_days:
            self._mark_staff_attendance(self.staff, self.branch, d, "absent")
            self._mark_staff_attendance(self.faculty_user, self.branch, d, "absent")
            self._mark_staff_attendance(self.foreign_staff, self.foreign_branch, d, "absent")

        # Generate November payroll (already approved)
        nov_run = PayrollRun.objects.create(
            branch=self.branch,
            month=self.target_month,
            year=self.year,
            status="approved",
            generated_by=self.super_admin,
        )
        staff_ps_before = compute_payslip_for_user(self.staff, self.target_month, self.year, nov_run)
        fac_ps_before = compute_payslip_for_faculty(self.faculty, self.target_month, self.year, nov_run)

        self.assertEqual(staff_ps_before.absence_deductions, Decimal("2000.00"))
        self.assertEqual(staff_ps_before.net_salary, Decimal("28000.00"))
        self.assertEqual(fac_ps_before.absence_deductions, Decimal("2000.00"))

        # Existing October disbursed payroll (must NOT be impacted)
        oct_run = PayrollRun.objects.create(
            branch=self.branch,
            month=self.other_month,
            year=self.year,
            status="disbursed",
            generated_by=self.super_admin,
        )
        oct_ps = PaySlip.objects.create(
            payroll_run=oct_run,
            user=self.staff,
            basic_salary=Decimal("30000.00"),
            absence_deductions=Decimal("1000.00"),
            net_salary=Decimal("29000.00"),
            is_disbursed=True,
        )

        # Foreign organization's November payroll (must NOT be impacted by our org's holiday)
        foreign_run = PayrollRun.objects.create(
            branch=self.foreign_branch,
            month=self.target_month,
            year=self.year,
            status="draft",
            generated_by=self.super_admin,
        )
        foreign_ps_before = compute_payslip_for_user(
            self.foreign_staff, self.target_month, self.year, foreign_run
        )
        self.assertEqual(foreign_ps_before.absence_deductions, Decimal("2000.00"))

        # Publish Diwali holidays via PublicHoliday API
        self.client.force_authenticate(user=self.super_admin)
        url = reverse('public-holidays')
        for idx, h_date in enumerate(diwali_days, start=1):
            resp = self.client.post(
                url,
                {"date": h_date.isoformat(), "name": f"Diwali Day {idx}"},
                format="json",
            )
            self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)

        # 1. Attendance records on Diwali days are now 'public_holiday'
        for h_date in diwali_days:
            staff_rec = EmployeeAttendanceRecord.objects.get(user=self.staff, date=h_date)
            fac_rec = EmployeeAttendanceRecord.objects.get(user=self.faculty_user, date=h_date)
            self.assertEqual(staff_rec.status, "public_holiday")
            self.assertEqual(fac_rec.status, "public_holiday")

        # 2. November payslips auto-updated: 0 absence deductions!
        staff_ps_after = PaySlip.objects.get(payroll_run=nov_run, user=self.staff, faculty__isnull=True)
        fac_ps_after = PaySlip.objects.get(payroll_run=nov_run, faculty=self.faculty)

        self.assertEqual(staff_ps_after.absence_deductions, Decimal("0.00"))
        self.assertEqual(staff_ps_after.net_salary, Decimal("30000.00"))
        self.assertEqual(staff_ps_after.working_days, len(worked_days))
        self.assertNotIn("Absent", staff_ps_after.deduction_note)

        self.assertEqual(fac_ps_after.absence_deductions, Decimal("0.00"))
        self.assertEqual(fac_ps_after.working_days, len(worked_days))
        self.assertNotIn("Absent", fac_ps_after.deduction_note)

        # Faculty preview matches compute_payslip_for_faculty
        preview = preview_payslip_for_faculty(self.faculty, self.target_month, self.year)
        self.assertEqual(Decimal(preview['absence_deductions']), Decimal("0.00"))
        self.assertEqual(preview['working_days'], len(worked_days))

        # 3. Existing October disbursed payroll is completely untouched
        oct_ps.refresh_from_db()
        self.assertEqual(oct_ps.absence_deductions, Decimal("1000.00"))
        self.assertEqual(oct_ps.net_salary, Decimal("29000.00"))

        # 4. Foreign org's November payroll is completely untouched
        foreign_ps_after = PaySlip.objects.get(payroll_run=foreign_run, user=self.foreign_staff)
        self.assertEqual(foreign_ps_after.absence_deductions, Decimal("2000.00"))

    def test_disbursed_payroll_protected_on_holiday_add_and_regeneratable_with_force(self):
        """
        If November payroll is ALREADY disbursed:
        - Adding a Diwali holiday does NOT silently mutate the disbursed payslip.
        - POST /api/v1/payroll/<id>/regenerate/ without force=True returns 400.
        - POST /api/v1/payroll/<id>/regenerate/ with force=True regenerates it,
          removes the Diwali absence deduction, and preserves is_disbursed=True,
          manual adjustments, and paid linked reimbursements!
        """
        weekdays = self._weekdays_in_month(self.target_month)
        diwali_day = weekdays[4]
        worked_days = [d for d in weekdays if d != diwali_day]

        for d in worked_days:
            self._mark_staff_attendance(self.staff, self.branch, d, "present")
        self._mark_staff_attendance(self.staff, self.branch, diwali_day, "absent")

        nov_run = PayrollRun.objects.create(
            branch=self.branch,
            month=self.target_month,
            year=self.year,
            status="draft",
            generated_by=self.super_admin,
        )
        # Approved reimbursement linked to this run
        reimb = Reimbursement.objects.create(
            user=self.staff,
            branch=self.branch,
            title="Travel",
            amount=Decimal("500.00"),
            expense_date=worked_days[0],
            status="approved",
            is_paid=False,
        )

        ps = compute_payslip_for_user(self.staff, self.target_month, self.year, nov_run)
        # Manually add a bonus, then mark run as disbursed
        ps.bonus = Decimal("1000.00")
        ps.is_manually_adjusted = True
        ps.net_salary += Decimal("1000.00")
        ps.is_disbursed = True
        ps.save()
        reimb.is_paid = True
        reimb.save(update_fields=['is_paid'])

        nov_run.status = "disbursed"
        nov_run.save(update_fields=['status'])

        self.assertEqual(ps.absence_deductions, Decimal("1000.00"))
        self.assertEqual(ps.net_salary, Decimal("30500.00"))  # 30000 - 1000 + 500 + 1000

        # Add Diwali holiday -> disbursed run MUST NOT be modified automatically
        PublicHoliday.objects.create(
            organization=self.org,
            date=diwali_day,
            name="Diwali",
            year=self.year,
            created_by=self.super_admin,
        )
        ps.refresh_from_db()
        self.assertEqual(ps.absence_deductions, Decimal("1000.00"))
        self.assertEqual(ps.net_salary, Decimal("30500.00"))

        self.client.force_authenticate(user=self.super_admin)
        regen_url = reverse('payroll-regenerate', kwargs={'payroll_id': nov_run.id})

        # Without force=True -> blocked
        resp_blocked = self.client.post(regen_url, {}, format="json")
        self.assertEqual(resp_blocked.status_code, status.HTTP_400_BAD_REQUEST)

        # With force=True and single user_id -> regenerated cleanly!
        resp_ok = self.client.post(
            regen_url,
            {"force": True, "user_id": str(self.staff.id)},
            format="json",
        )
        self.assertEqual(resp_ok.status_code, status.HTTP_200_OK, resp_ok.data)

        ps_after = PaySlip.objects.get(payroll_run=nov_run, user=self.staff, faculty__isnull=True)
        self.assertEqual(ps_after.absence_deductions, Decimal("0.00"))
        self.assertEqual(ps_after.bonus, Decimal("1000.00"))
        self.assertTrue(ps_after.is_manually_adjusted)
        self.assertTrue(ps_after.is_disbursed)
        self.assertEqual(ps_after.reimbursements_amount, Decimal("500.00"))
        # 30000 basic + 500 reimbursement + 1000 manual bonus - 0 absence = 31500
        self.assertEqual(ps_after.net_salary, Decimal("31500.00"))

    def test_post_payroll_with_regenerate_flag_regenerates_approved_run(self):
        """
        POST /api/v1/payroll/ with regenerate=True regenerates an already-approved
        November payroll run, while calling without regenerate keeps the existing
        409 Conflict behavior unchanged.
        """
        weekdays = self._weekdays_in_month(self.target_month)
        diwali_day = weekdays[3]
        worked_days = [d for d in weekdays if d != diwali_day]

        for d in worked_days:
            self._mark_staff_attendance(self.staff, self.branch, d, "present")
            self._mark_faculty_session(d)

        nov_run = PayrollRun.objects.create(
            branch=self.branch,
            month=self.target_month,
            year=self.year,
            status="approved",
            generated_by=self.super_admin,
        )
        compute_payslip_for_user(self.staff, self.target_month, self.year, nov_run)
        compute_payslip_for_faculty(self.faculty, self.target_month, self.year, nov_run)

        self.client.force_authenticate(user=self.super_admin)
        list_create_url = reverse('payroll-list-create')

        # Existing behavior preserved: POST without regenerate returns 409 Conflict
        resp_conflict = self.client.post(
            list_create_url,
            {"branch_id": str(self.branch.id), "month": self.target_month, "year": self.year},
            format="json",
        )
        self.assertEqual(resp_conflict.status_code, status.HTTP_409_CONFLICT)

        # Create Diwali holiday bypassing signals to simulate a holiday that already existed
        PublicHoliday.objects.bulk_create([
            PublicHoliday(
                organization=self.org,
                date=diwali_day,
                name="Diwali",
                year=self.year,
                created_by=self.super_admin,
            )
        ])

        # POST with regenerate=True regenerates November payslips cleanly
        resp_regen = self.client.post(
            list_create_url,
            {
                "branch_id": str(self.branch.id),
                "month": self.target_month,
                "year": self.year,
                "regenerate": True,
            },
            format="json",
        )
        self.assertEqual(resp_regen.status_code, status.HTTP_200_OK, resp_regen.data)

        staff_ps = PaySlip.objects.get(payroll_run=nov_run, user=self.staff, faculty__isnull=True)
        fac_ps = PaySlip.objects.get(payroll_run=nov_run, faculty=self.faculty)
        self.assertEqual(staff_ps.absence_deductions, Decimal("0.00"))
        self.assertEqual(fac_ps.absence_deductions, Decimal("0.00"))

    @patch('chat.notifications.send_system_notification')
    def test_december_holiday_added_in_january_rollover_and_regenerated(self, _mock_notif):
        """
        Year rollover scenario:
        On Jan 2 of next year (e.g. 2027-01-02):
        1. Adding a missed December holiday (e.g. 2026-12-25) succeeds, fixes
           Dec 25 attendance from 'absent' -> 'public_holiday', and removes the
           absence deduction from the already-generated Dec 2026 payslip.
        2. Explicitly calling POST /api/v1/payroll/<dec_run_id>/regenerate/
           on Jan 2 also succeeds and keeps absence_deductions == 0.
        3. Adding a Nov 2026 holiday on Jan 2, 2027 is still blocked (400).
        4. Adding a Dec 2026 holiday on Feb 2, 2027 is still blocked (400).
        """
        dec_year = self.year - 1
        dec_weekdays = [
            date(dec_year, 12, d)
            for d in range(1, 32)
            if calendar.weekday(dec_year, 12, d) < 6
        ]
        christmas = date(dec_year, 12, 25)
        self.assertIn(christmas, dec_weekdays)
        worked_days = [d for d in dec_weekdays if d != christmas]

        for d in worked_days:
            self._mark_staff_attendance(self.staff, self.branch, d, "present")
        self._mark_staff_attendance(self.staff, self.branch, christmas, "absent")

        dec_run = PayrollRun.objects.create(
            branch=self.branch,
            month=12,
            year=dec_year,
            status="approved",
            generated_by=self.super_admin,
        )

        # Simulate today = Jan 2 of the next year (e.g. 2026-01-02 for Dec 2025)
        jan_2_next = timezone.make_aware(datetime(self.year, 1, 2, 10, 0, 0))
        with patch('django.utils.timezone.now', return_value=jan_2_next):
            ps_before = compute_payslip_for_user(self.staff, 12, dec_year, dec_run)
            self.assertEqual(ps_before.absence_deductions, Decimal("1000.00"))
            self.assertEqual(ps_before.net_salary, Decimal("29000.00"))

            self.client.force_authenticate(user=self.super_admin)
            holiday_url = reverse('public-holidays')

            # Adding Nov of prev year on Jan 2 -> still blocked (400)
            resp_nov = self.client.post(
                holiday_url,
                {"date": f"{dec_year}-11-10", "name": "Old Holiday"},
                format="json",
            )
            self.assertEqual(resp_nov.status_code, status.HTTP_400_BAD_REQUEST)

            # Adding Dec 25 of prev year on Jan 2 -> allowed (201)
            resp_dec = self.client.post(
                holiday_url,
                {"date": christmas.isoformat(), "name": "Christmas"},
                format="json",
            )
            self.assertEqual(resp_dec.status_code, status.HTTP_201_CREATED, resp_dec.data)

            # Attendance updated to public_holiday
            rec = EmployeeAttendanceRecord.objects.get(user=self.staff, date=christmas)
            self.assertEqual(rec.status, "public_holiday")

            # Already-generated Dec payslip auto-synced to ₹0 absence deduction
            ps_synced = PaySlip.objects.get(payroll_run=dec_run, user=self.staff, faculty__isnull=True)
            self.assertEqual(ps_synced.absence_deductions, Decimal("0.00"))
            self.assertEqual(ps_synced.net_salary, Decimal("30000.00"))

            # Explicit regenerate on Jan 2 also succeeds cleanly
            regen_url = reverse('payroll-regenerate', kwargs={'payroll_id': dec_run.id})
            resp_regen = self.client.post(regen_url, {"force": False}, format="json")
            self.assertEqual(resp_regen.status_code, status.HTTP_200_OK, resp_regen.data)
            ps_regen = PaySlip.objects.get(payroll_run=dec_run, user=self.staff, faculty__isnull=True)
            self.assertEqual(ps_regen.absence_deductions, Decimal("0.00"))
            self.assertEqual(ps_regen.net_salary, Decimal("30000.00"))

        # On Feb 2 of next year -> adding another prev-Dec holiday is blocked (400)
        feb_2_next = timezone.make_aware(datetime(self.year, 2, 2, 10, 0, 0))
        with patch('django.utils.timezone.now', return_value=feb_2_next):
            resp_feb = self.client.post(
                reverse('public-holidays'),
                {"date": f"{dec_year}-12-31", "name": "New Year Eve"},
                format="json",
            )
            self.assertEqual(resp_feb.status_code, status.HTTP_400_BAD_REQUEST)

    def test_saturday_without_weekly_schedule_counts_as_absent_in_payroll(self):
        """
        Regression test for Friday 27 Nov + Saturday 28 Nov:
        - When user has NO weekly_schedule configured, both Attendance and Payroll
          treat Mon-Sat as working days (Sunday only is off).
        - Missing Friday (27 Nov) AND Saturday (28 Nov) produces 2 absent days
          in payroll (both dates in deduction_note & per_day_deduction_log).
        - If a user DOES configure weekly_schedule with saturday is_off=True,
          Saturday remains an off day with zero deduction.
        """
        working_days = self._weekdays_in_month(11)
        fri_27 = date(self.year, 11, 27)
        sat_28 = date(self.year, 11, 28)
        self.assertIn(fri_27, working_days)
        self.assertIn(sat_28, working_days)

        for d in working_days:
            if d in (fri_27, sat_28):
                self._mark_staff_attendance(self.staff, self.branch, d, "absent")
            else:
                self._mark_staff_attendance(self.staff, self.branch, d, "present")

        nov_run = PayrollRun.objects.create(
            branch=self.branch,
            month=11,
            year=self.year,
            status="draft",
            generated_by=self.super_admin,
        )

        # User with NO weekly_schedule -> both 27 Nov (Fri) and 28 Nov (Sat) deducted
        ps = compute_payslip_for_user(self.staff, 11, self.year, nov_run)
        self.assertEqual(ps.absence_deductions, Decimal("2000.00"))
        self.assertIn(fri_27.strftime('%Y-%m-%d'), ps.deduction_note)
        self.assertIn(sat_28.strftime('%Y-%m-%d'), ps.deduction_note)

        # User WITH weekly_schedule marking Saturday off -> only 27 Nov (Fri) deducted
        self.staff.weekly_schedule = {
            "saturday": {"is_off": True, "saturday_rule": "off"},
            "sunday": {"is_off": True},
        }
        self.staff.save(update_fields=['weekly_schedule'])

        ps_sat_off = compute_payslip_for_user(self.staff, 11, self.year, nov_run)
        self.assertEqual(ps_sat_off.absence_deductions, Decimal("1000.00"))
        self.assertIn(fri_27.strftime('%Y-%m-%d'), ps_sat_off.deduction_note)
        self.assertNotIn(sat_28.strftime('%Y-%m-%d'), ps_sat_off.deduction_note)

    @patch('chat.notifications.send_whatsapp_text')
    @patch('chat.notifications.send_system_notification')
    def test_past_selfie_checkin_approval_without_checkout_counts_as_half_day_in_payroll(self, _m1, _m2):
        """
        Regression test for past selfie check-in approved later without checkout:
        1. Approving a past-date check_in (e.g. 27 Nov) creates status='half_day' (not 'checkout_pending').
        2. Any already-approved past-date record stuck in 'checkout_pending' (e.g. 28 Nov)
           is normalized to 'half_day' when regenerating payroll.
        3. Both 27 Nov and 28 Nov deduct 0.5 day each (total 1.0 day = ₹1000, not ₹2000)
           and appear as '(Half Day - Missing Checkout)' in deduction_note.
        """
        from django.core.files.uploadedfile import SimpleUploadedFile
        from leads.models import SalesActivityPhoto, SalesAttendanceApproval, SalesDailyActivity
        from leads.utils import apply_sales_attendance_approval

        working_days = self._weekdays_in_month(11)
        fri_27 = date(self.year, 11, 27)
        sat_28 = date(self.year, 11, 28)

        for d in working_days:
            if d in (fri_27, sat_28):
                self._mark_staff_attendance(self.staff, self.branch, d, "absent")
            else:
                self._mark_staff_attendance(self.staff, self.branch, d, "present")

        nov_run = PayrollRun.objects.create(
            branch=self.branch,
            month=11,
            year=self.year,
            status="draft",
            generated_by=self.super_admin,
        )

        # Before approval: both 27 Nov and 28 Nov are full-day absent (₹2000)
        ps_before = compute_payslip_for_user(self.staff, 11, self.year, nov_run)
        self.assertEqual(ps_before.absence_deductions, Decimal("2000.00"))

        # Case 1: Past selfie check-in on 27 Nov approved via apply_sales_attendance_approval
        captured_27 = timezone.make_aware(datetime.combine(fri_27, time(9, 30)))
        activity_27 = SalesDailyActivity.objects.create(
            user=self.staff,
            activity_date=fri_27,
            name="Field Visit 27 Nov",
        )
        photo_27 = SalesActivityPhoto.objects.create(
            activity=activity_27,
            photo_type="start_selfie",
            photo=SimpleUploadedFile("selfie27.jpg", b"img", content_type="image/jpeg"),
            latitude=Decimal("23.022500"),
            longitude=Decimal("72.571400"),
            captured_at=captured_27,
        )
        approval_27 = SalesAttendanceApproval.objects.create(
            user=self.staff,
            activity=activity_27,
            photo=photo_27,
            approval_type="check_in",
            date=fri_27,
            captured_at=captured_27,
            status="pending",
        )
        ok, _ = apply_sales_attendance_approval(approval_27, self.super_admin)
        self.assertTrue(ok)
        rec_27 = EmployeeAttendanceRecord.objects.get(user=self.staff, date=fri_27)
        self.assertEqual(rec_27.status, "half_day")

        # Case 2: Already-approved past selfie check-in on 28 Nov left stuck in 'checkout_pending'
        EmployeeAttendanceRecord.objects.filter(user=self.staff, date=sat_28).delete()
        EmployeeAttendanceRecord.objects.create(
            user=self.staff,
            branch=self.branch,
            date=sat_28,
            checked_in_at=timezone.make_aware(datetime.combine(sat_28, time(9, 45))),
            checked_out_at=None,
            status="checkout_pending",
            check_in_method="selfie",
        )

        # Regenerate November payroll -> both 27 Nov and 28 Nov are now half_day (0.5 + 0.5 = 1.0 day)
        self.client.force_authenticate(user=self.super_admin)
        regen_url = reverse('payroll-regenerate', kwargs={'payroll_id': nov_run.id})
        resp = self.client.post(regen_url, {"force": False}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)

        rec_28 = EmployeeAttendanceRecord.objects.get(user=self.staff, date=sat_28)
        self.assertEqual(rec_28.status, "half_day")

        ps_after = PaySlip.objects.get(payroll_run=nov_run, user=self.staff, faculty__isnull=True)
        self.assertEqual(ps_after.absence_deductions, Decimal("1000.00"))
        self.assertEqual(ps_after.net_salary, Decimal("29000.00"))
        self.assertIn(f"{fri_27.strftime('%Y-%m-%d')} (Half Day - Missing Checkout)", ps_after.deduction_note)
        self.assertIn(f"{sat_28.strftime('%Y-%m-%d')} (Half Day - Missing Checkout)", ps_after.deduction_note)



