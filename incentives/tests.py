import io
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from auth_user.models import Organization, User
from batches.models import Course, CourseLevel
from branch.models import Branch
from fees.models import FeeStructure, Payment, StudentFee
from incentives.models import IncentiveEntry, IncentiveSource, School
from incentives.services import (
    approve_incentive_entry,
    calculate_incentives_for_student,
    compute_annual_cycle,
    release_due_incentives,
)
from leads.models import Lead, LeadAssignmentLog, LeadStage
from onboarding.models import Admission
from payroll.models import PaySlip, PayrollRun
from payroll.utils import compute_payslip_for_user
from students.utils import StudentService


class IncentiveModuleEndToEndTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name='Insight Institute')
        self.branch = Branch.objects.create(
            organization=self.org,
            name='Ahmedabad Main',
            city='Ahmedabad',
        )

        self.super_admin = User.objects.create_user(
            username='inc_super_admin',
            email='superadmin@insight.test',
            password='password123',
            role='super_admin',
            name='Super Admin',
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        self.tele_caller = User.objects.create_user(
            username='inc_telecaller',
            email='tele@insight.test',
            password='password123',
            role='tele_caller',
            name='Riya Tele',
            phone='9876543211',
            organization=self.org,
            branch=self.branch,
            joining_date=date(2025, 7, 15),
            salary=Decimal('20000.00'),
            is_active=True,
        )
        self.counsellor = User.objects.create_user(
            username='inc_counsellor',
            email='counsellor@insight.test',
            password='password123',
            role='counsellor',
            name='Amit Counsellor',
            phone='9876543212',
            organization=self.org,
            branch=self.branch,
            joining_date=date(2025, 7, 1),
            salary=Decimal('30000.00'),
            is_active=True,
        )
        self.sales_person = User.objects.create_user(
            username='inc_sales',
            email='sales@insight.test',
            password='password123',
            role='sales_executive',
            name='Karan Sales',
            phone='9876543213',
            organization=self.org,
            branch=self.branch,
            joining_date=date(2025, 4, 10),
            salary=Decimal('25000.00'),
            is_active=True,
        )
        self.front_desk = User.objects.create_user(
            username='inc_frontdesk',
            email='frontdesk@insight.test',
            password='password123',
            role='front_desk',
            name='Neha FrontDesk',
            phone='9876543214',
            organization=self.org,
            branch=self.branch,
            joining_date=date(2025, 7, 20),
            salary=Decimal('18000.00'),
            is_active=True,
        )
        self.student_user = User.objects.create_user(
            username='IIPS_INC_STD_001',
            email='student001@insight.test',
            password='password123',
            role='student',
            name='Dev Sharma',
            phone='9876543299',
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )

        self.admin_client = self._auth_client(self.super_admin)
        self.sales_client = self._auth_client(self.sales_person)
        self.counsellor_client = self._auth_client(self.counsellor)
        self.anon_client = APIClient()

        # Active CSEET FeeStructure (Institute Fee = ₹50,000, separate ICSI Fee = ₹5,000)
        cseet_level = CourseLevel.objects.filter(name__icontains='CSEET').first()
        if not cseet_level:
            course, _ = Course.objects.get_or_create(name='Company Secretary')
            cseet_level = CourseLevel.objects.create(course=course, name='CSEET')
        self.cseet_fs = FeeStructure.objects.create(
            name='CSEET Test Fee Structure',
            course=cseet_level.course,
            level=cseet_level,
            institute_fees_all_modules=Decimal('50000.00'),
            icsi_registration_fees=Decimal('5000.00'),
            token_amount=Decimal('5000.00'),
            is_active=True,
        )

    def _pay_full_institute_fee(self, student, amount=None):
        """
        Pay 100% of the student's Institute Fee (leaving ICSI fee unpaid) via a verified
        Payment, which fires update_student_fee_status -> calculate_incentives_for_student.
        """
        sf = StudentFee.objects.filter(student=student).first()
        if not sf:
            sf = StudentFee.objects.create(
                student=student,
                fee_structure=self.cseet_fs,
                total_amount=Decimal('50000.00'),
                icsi_total_amount=Decimal('5000.00'),
                icsi_status='pending',
                status='approval_pending',
            )
        pay_amt = amount if amount is not None else max(Decimal('0.00'), sf.total_amount - sf.discount - sf.amount_paid)
        if pay_amt > Decimal('0.00'):
            Payment.objects.create(
                student=student,
                admission=getattr(student, 'admission', None),
                student_fee=sf,
                amount=pay_amt,
                fee_type='institute',
                payment_mode='online',
                status='verified',
                payment_date=timezone.localdate(),
            )
        sf.refresh_from_db()
        return sf

    def _auth_client(self, user):
        client = APIClient()
        token = str(AccessToken.for_user(user))
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        return client

    # ── Stage 1: Source & School Configuration ──────────────────────────────

    def test_stage1_source_configuration_and_rules_validation(self):
        # 1. Create School (Super Admin only)
        resp_forbidden = self.sales_client.post('/api/v1/incentives/schools/', {'name': 'DPS'})
        self.assertEqual(resp_forbidden.status_code, 403)

        resp_school = self.admin_client.post('/api/v1/incentives/schools/', {
            'name': 'Delhi Public School',
            'city': 'Ahmedabad',
            'branch': str(self.branch.id),
        })
        self.assertEqual(resp_school.status_code, 201)
        school_id = resp_school.data['data']['id']

        # 2. Social Media source -> requires_school auto-False
        resp_sm = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Instagram Ads',
            'source_type': 'social_media',
            'requires_school': True,  # forced to False by server
            'total_incentive_amount': '1000.00',
            'tele_caller_percentage': '30.00',
            'counsellor_percentage': '50.00',
            'front_desk_percentage': '20.00',
        })
        self.assertEqual(resp_sm.status_code, 201)
        self.assertFalse(resp_sm.data['data']['requires_school'])
        self.assertNotIn('school_percentage', resp_sm.data['data'])
        self.assertEqual(Decimal(resp_sm.data['data']['total_percentage']), Decimal('100.00'))

        # 3. Seminar / Workshop source -> dynamic role_distributions with commission deduction (no school %)
        resp_sem = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'DPS Career Seminar 2026',
            'source_type': 'seminar_workshop',
            'school': school_id,
            'total_incentive_amount': '10000.00',
            'commission_amount': '4000.00',
            'role_distributions': [
                {'role': 'tele_caller', 'percentage': '20.00'},
                {'role': 'counsellor', 'percentage': '30.00'},
                {'role': 'sales_executive', 'percentage': '25.00'},
                {'role': 'branch_manager', 'percentage': '15.00'},
                {'role': 'front_desk', 'percentage': '10.00'},
            ],
        }, format='json')
        self.assertEqual(resp_sem.status_code, 201)
        self.assertTrue(resp_sem.data['data']['requires_school'])
        self.assertEqual(Decimal(resp_sem.data['data']['commission_amount']), Decimal('4000.00'))
        self.assertEqual(Decimal(resp_sem.data['data']['distributable_incentive_amount']), Decimal('6000.00'))
        self.assertEqual(Decimal(resp_sem.data['data']['total_percentage']), Decimal('100.00'))
        self.assertEqual(len(resp_sem.data['data']['role_distributions']), 5)

        # 3a. Reject 'school' or 'student' inside role_distributions
        resp_school_in_dyn = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'School Inside Roles Bad',
            'source_type': 'seminar_workshop',
            'total_incentive_amount': '5000.00',
            'role_distributions': [{'role': 'school', 'percentage': '20.00'}],
        }, format='json')
        self.assertEqual(resp_school_in_dyn.status_code, 400)

        resp_student_role = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Student Role Bad',
            'source_type': 'google_ads',
            'total_incentive_amount': '5000.00',
            'role_distributions': [{'role': 'student', 'percentage': '20.00'}],
        }, format='json')
        self.assertEqual(resp_student_role.status_code, 400)

        # 3b. Allow commission_amount > total_incentive_amount -> distributable = 0.00 (0% to staff roles)
        resp_high_comm = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'High Commission Source',
            'source_type': 'google_ads',
            'total_incentive_amount': '5000.00',
            'commission_amount': '6000.00',
            'role_distributions': [{'role': 'counsellor', 'percentage': '100.00'}],
        }, format='json')
        self.assertEqual(resp_high_comm.status_code, 201)
        self.assertEqual(Decimal(resp_high_comm.data['data']['distributable_incentive_amount']), Decimal('0.00'))
        self.assertEqual(resp_high_comm.data['data']['role_distributions'][0]['calculated_amount'], '0.00')

        # 3c. Reject dynamic role_distributions > 100%
        resp_over_dyn = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Over 100 Dynamic',
            'source_type': 'seminar_workshop',
            'total_incentive_amount': '10000.00',
            'role_distributions': [
                {'role': 'counsellor', 'percentage': '70.00'},
                {'role': 'branch_manager', 'percentage': '40.00'},
            ],
        }, format='json')
        self.assertEqual(resp_over_dyn.status_code, 400)

        # 4. Reject percentage total > 100%
        resp_over = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Over 100 Source',
            'source_type': 'google_ads',
            'total_incentive_amount': '1000.00',
            'tele_caller_percentage': '60.00',
            'counsellor_percentage': '50.00',
        })
        self.assertEqual(resp_over.status_code, 400)

    # ── Stage 2: Lead Capture (Public Form + Sales Excel Upload) ────────────

    @patch('chat.notifications.send_system_notification')
    @patch('leads.utils.LeadService.send_contact_form_brochure_whatsapp')
    @patch('leads.utils.LeadService.send_contact_form_video_whatsapp')
    def test_stage2_form_capture_and_excel_upload(self, mock_video, mock_brochure, mock_sys_notif):
        school = School.objects.create(
            organization=self.org, branch=self.branch, name='St. Xavier High School', city='Ahmedabad'
        )
        source_seminar = IncentiveSource.objects.create(
            organization=self.org,
            branch=self.branch,
            name='General School Seminar',
            source_type='seminar_workshop',
            requires_school=True,
            total_incentive_amount=Decimal('2000.00'),
            tele_caller_percentage=Decimal('25.00'),
            counsellor_percentage=Decimal('25.00'),
            sales_person_percentage=Decimal('35.00'),
            front_desk_percentage=Decimal('15.00'),
        )

        # Public dropdowns accessible without auth
        pub_src = self.anon_client.get('/api/v1/incentives/public/sources/')
        self.assertEqual(pub_src.status_code, 200)
        self.assertEqual(len(pub_src.data['data']), 1)
        self.assertTrue(pub_src.data['data'][0]['requires_school'])

        pub_sch = self.anon_client.get('/api/v1/incentives/public/schools/')
        self.assertEqual(pub_sch.status_code, 200)
        self.assertEqual(pub_sch.data['data'][0]['name'], 'St. Xavier High School')

        # Public contact form missing school when source requires school -> 400
        bad_lead = self.anon_client.post('/api/v1/leads/', {
            'form_type': 'contact',
            'first_name': 'Rohan',
            'phone_student': '9876500001',
            'course': 'cseet',
            'consent': True,
            'incentive_source': str(source_seminar.id),
        })
        self.assertEqual(bad_lead.status_code, 400)

        # Public contact form with manual school name (not in dropdown) -> 201
        ok_manual = self.anon_client.post('/api/v1/leads/', {
            'form_type': 'contact',
            'first_name': 'Rohan',
            'phone_student': '9876500001',
            'course': 'cseet',
            'consent': True,
            'incentive_source': str(source_seminar.id),
            'school_name_manual': 'New Horizon Academy',
        })
        self.assertEqual(ok_manual.status_code, 201)
        lead_manual = Lead.objects.get(id=ok_manual.data['data']['lead_id'])
        self.assertEqual(lead_manual.school_name_manual, 'New Horizon Academy')
        self.assertEqual(lead_manual.incentive_source_id, source_seminar.id)

        # Sales Excel Upload (fixed 13-column Seminar template) -> creates leads with mapped source & school
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Leads'
        ws.append([
            'SR NO', 'NAME', 'SCHOOL/INSTITUTE', 'DATE',
            'SEMINAR TAKEN BY', 'SEMINAR REF BY',
            'STD', 'GSEB/CBSE', 'MEDIUM', 'STUDENT NO.', 'PARENT NO', '10TH', '12TH',
        ])
        ws.append([
            1, 'Meera Shah', 'St. Xavier High School', '2026-12-20',
            'Karan Sales', 'Riya Tele', '12th', 'CBSE', 'English', '9876500002', '9876500092', 89, 93,
        ])
        ws.append([
            2, 'Kabir Joshi', 'Custom Valley School', '2026-12-20',
            '', '', '12th', 'GSEB', 'Gujarati', '9876500003', '9876500093', 78, 82,
        ])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)

        uploaded = SimpleUploadedFile(
            'leads.xlsx',
            buf.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        excel_resp = self.sales_client.post(
            '/api/v1/incentives/leads/excel-upload/',
            {'file': uploaded},
            format='multipart',
        )
        self.assertEqual(excel_resp.status_code, 201)
        self.assertEqual(excel_resp.data['data']['created_count'], 2)
        self.assertEqual(excel_resp.data['data']['error_count'], 0)

        lead1 = Lead.objects.get(phone_student='9876500002')
        self.assertEqual(lead1.first_name, 'Meera')
        self.assertEqual(lead1.surname, 'Shah')
        self.assertEqual(lead1.school_id, school.id)
        self.assertEqual(lead1.sales_person_id, self.sales_person.id)
        self.assertEqual(lead1.twelfth_board, 'cbse')
        self.assertEqual(lead1.twelfth_medium, 'english')
        self.assertEqual(lead1.twelfth_percentage, Decimal('93.00'))
        self.assertEqual(lead1.phone_father, '9876500092')
        self.assertEqual(lead1.role_attributions.get('seminar_taken_by'), str(self.sales_person.id))
        self.assertEqual(lead1.role_attributions.get('seminar_reference_by'), str(self.tele_caller.id))

        lead2 = Lead.objects.get(phone_student='9876500003')
        self.assertIsNone(lead2.school)
        self.assertEqual(lead2.school_name_manual, 'Custom Valley School')
        self.assertEqual(lead2.twelfth_board, 'gseb')
        self.assertEqual(lead2.twelfth_medium, 'gujarati')
        self.assertEqual(lead2.twelfth_percentage, Decimal('82.00'))

    # ── Stage 3, 4, 5 & 6: Enrollment -> Calculation -> Approval -> 13th Month Payroll & WhatsApp ──

    def test_13th_month_annual_cycle_math(self):
        # User joined July 15, 2025
        jd = date(2025, 7, 15)

        # Earned in Oct 2025 -> Cycle Jul 2025..Jun 2026 -> Payout Jul 2026 (13th month)
        c1 = compute_annual_cycle(jd, earned_date=date(2025, 10, 10))
        self.assertEqual(c1['cycle_start_date'], date(2025, 7, 1))
        self.assertEqual(c1['cycle_end_date'], date(2026, 6, 30))
        self.assertEqual((c1['payout_year'], c1['payout_month']), (2026, 7))

        # Earned in Feb 2026 -> Still in Jul 2025..Jun 2026 -> Payout Jul 2026
        c2 = compute_annual_cycle(jd, earned_date=date(2026, 2, 20))
        self.assertEqual((c2['payout_year'], c2['payout_month']), (2026, 7))

        # Earned in Jul 2026 -> Cycle Jul 2026..Jun 2027 -> Payout Jul 2027
        c3 = compute_annual_cycle(jd, earned_date=date(2026, 7, 5))
        self.assertEqual(c3['cycle_start_date'], date(2026, 7, 1))
        self.assertEqual(c3['cycle_end_date'], date(2027, 6, 30))
        self.assertEqual((c3['payout_year'], c3['payout_month']), (2027, 7))

    @patch('chat.notifications.send_system_notification')
    @patch('chat.notifications.send_whatsapp_text')
    @patch('chat.notifications.send_whatsapp_with_fallback')
    @patch('core.sender.send_email')
    @patch('onboarding.notifications.send_new_admission_completed_notification')
    def test_full_end_to_end_enrollment_approval_payroll_and_whatsapp(
        self, mock_adm_notif, mock_email, mock_wa_fb, mock_wa_text, mock_sys_notif
    ):
        school = School.objects.create(
            organization=self.org, branch=self.branch, name='DPS Bopal', city='Ahmedabad'
        )
        from incentives.models import IncentiveSourceRoleRule
        branch_mgr = User.objects.create_user(
            username='inc_branch_mgr',
            email='bm@insight.test',
            password='password123',
            role='branch_manager',
            name='Vikram BM',
            phone='9876543215',
            organization=self.org,
            branch=self.branch,
            joining_date=date(2025, 7, 10),
            salary=Decimal('50000.00'),
            is_active=True,
        )
        source = IncentiveSource.objects.create(
            organization=self.org,
            branch=self.branch,
            name='DPS Seminar',
            source_type='seminar_workshop',
            school=school,
            total_incentive_amount=Decimal('10000.00'),
            commission_amount=Decimal('4000.00'),      # Distributable = 10000 - 4000 = 6000
        )
        # Dynamic staff roles selected from User.ROLE_CHOICES (no school % in split roles)
        IncentiveSourceRoleRule.objects.create(source=source, role='tele_caller', percentage=Decimal('15.00'))      # ₹900
        IncentiveSourceRoleRule.objects.create(source=source, role='counsellor', percentage=Decimal('30.00'))       # ₹1800
        IncentiveSourceRoleRule.objects.create(source=source, role='sales_executive', percentage=Decimal('20.00'))  # ₹1200
        IncentiveSourceRoleRule.objects.create(source=source, role='branch_manager', percentage=Decimal('5.00'))    # ₹300
        IncentiveSourceRoleRule.objects.create(source=source, role='front_desk', percentage=Decimal('10.00'))       # ₹600

        # Create Lead with sales_person & history for tele_caller and front_desk
        lead = Lead.objects.create(
            branch=self.branch,
            form_type='contact',
            first_name='Dev',
            surname='Sharma',
            phone_student='9876543299',
            email='student001@insight.test',
            course='cseet',
            incentive_source=source,
            school=school,
            sales_person=self.sales_person,
            role_attributions={'branch_manager': str(branch_mgr.id)},
            assigned_to=self.tele_caller,
        )
        LeadAssignmentLog.objects.create(
            lead=lead, assigned_from=None, assigned_to=self.tele_caller, changed_by=self.front_desk
        )
        LeadStage.objects.create(lead=lead, stage='contacted', changed_by=self.tele_caller)

        admission = Admission.objects.create(
            lead=lead,
            branch=self.branch,
            first_name='Dev',
            surname='Sharma',
            father_name='Rajesh Sharma',
            mother_name='Sunita Sharma',
            dob=date(2007, 5, 10),
            gender='male',
            category='gen',
            email='student001@insight.test',
            phone_student='9876543299',
            phone_father='9876543288',
            street='SG Highway',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380054',
            course='cseet',
            group_module='full',
            batch_attempt='june',
            qualification='pass_12',
            location='Ahmedabad',
            assigned_counsellor=self.counsellor,
            incentive_source=source,
            school=school,
            sales_person=self.sales_person,
            role_attributions={'branch_manager': str(branch_mgr.id)},
            status='enrolled',
        )

        # Stage 3 & 4: Enroll student -> incentives trigger once full institute fee (without ICSI) is paid
        student = StudentService.create_from_admission(
            admission=admission, user=self.student_user, acting_user=self.super_admin
        )
        self._pay_full_institute_fee(student)
        # Backdate earned_date to Oct 2025 so July-2025 joiners complete 12-month cycle in July 2026
        IncentiveEntry.objects.filter(student=student).update(earned_date=date(2025, 10, 15))

        entries = {e.role_type: e for e in IncentiveEntry.objects.filter(student=student)}
        self.assertEqual(len(entries), 6)
        self.assertEqual(entries['school'].amount, Decimal('4000.00'))
        self.assertEqual(entries['school'].payout_to, 'school')
        self.assertEqual(entries['tele_caller'].total_incentive_amount, Decimal('10000.00'))
        self.assertEqual(entries['tele_caller'].commission_amount, Decimal('4000.00'))
        self.assertEqual(entries['tele_caller'].distributable_amount, Decimal('6000.00'))
        self.assertEqual(entries['tele_caller'].amount, Decimal('900.00'))
        self.assertEqual(entries['tele_caller'].recipient_user_id, self.tele_caller.id)
        self.assertEqual(entries['counsellor'].amount, Decimal('1800.00'))
        self.assertEqual(entries['counsellor'].recipient_user_id, self.counsellor.id)
        self.assertEqual(entries['sales_executive'].amount, Decimal('1200.00'))
        self.assertEqual(entries['sales_executive'].recipient_user_id, self.sales_person.id)
        self.assertEqual(entries['branch_manager'].amount, Decimal('300.00'))
        self.assertEqual(entries['branch_manager'].recipient_user_id, branch_mgr.id)
        self.assertEqual(entries['front_desk'].amount, Decimal('600.00'))
        self.assertEqual(entries['front_desk'].recipient_user_id, self.front_desk.id)
        for e in entries.values():
            self.assertEqual(e.status, 'pending_approval')

        # Idempotent re-run must not create duplicates
        dup = calculate_incentives_for_student(student)
        self.assertEqual(len(dup), 0)
        self.assertEqual(IncentiveEntry.objects.filter(student=student).count(), 6)

        # Stage 5: Super Admin approves Counsellor; rejects Front Desk
        # Mock localdate to Jan 2026 so July 2026 cycle is still in the future (status='approved')
        with patch('django.utils.timezone.localdate', return_value=date(2026, 1, 15)):
            r_app = self.admin_client.post(f"/api/v1/incentives/entries/{entries['counsellor'].id}/approve/", {})
            self.assertEqual(r_app.status_code, 200)
            self.assertEqual(r_app.data['data']['status'], 'approved')
            self.assertEqual(r_app.data['data']['payout_month'], 7)
            self.assertEqual(r_app.data['data']['payout_year'], 2026)

            r_rej = self.admin_client.post(
                f"/api/v1/incentives/entries/{entries['front_desk'].id}/reject/",
                {'rejection_reason': 'Duplicate walk-in'},
            )
            self.assertEqual(r_rej.status_code, 200)
            self.assertEqual(r_rej.data['data']['status'], 'rejected')

        # Stage 6a: June 2026 payroll (Month 12 — NOT yet 13th month!) -> ₹0 incentive
        pr_june = PayrollRun.objects.create(branch=self.branch, month=6, year=2026, generated_by=self.super_admin)
        ps_june = compute_payslip_for_user(self.counsellor, 6, 2026, pr_june)
        self.assertEqual(ps_june.incentive_amount, Decimal('0.00'))
        entries['counsellor'].refresh_from_db()
        self.assertEqual(entries['counsellor'].status, 'approved')

        # Stage 6b: July 2026 payroll (Month 13 — Joining Anniversary!) -> Auto-releases ₹1800 into PaySlip!
        pr_july = PayrollRun.objects.create(branch=self.branch, month=7, year=2026, generated_by=self.super_admin)
        ps_july = compute_payslip_for_user(self.counsellor, 7, 2026, pr_july)
        self.assertEqual(ps_july.incentive_amount, Decimal('1800.00'))
        self.assertGreaterEqual(ps_july.net_salary, Decimal('1800.00'))

        entries['counsellor'].refresh_from_db()
        self.assertEqual(entries['counsellor'].status, 'payable')
        self.assertEqual(entries['counsellor'].payslip_id, ps_july.id)
        self.assertFalse(entries['counsellor'].is_paid)

        # Approve & Disburse July 2026 payroll -> marks incentive paid & sends WhatsApp!
        pr_july.status = 'approved'
        pr_july.save(update_fields=['status'])

        # Run async email/whatsapp synchronously for deterministic assertion
        with patch('payroll.views._send_payslip_emails_async') as mock_async:
            disb_resp = self.admin_client.post(f'/api/v1/payroll/{pr_july.id}/disburse/')
            self.assertEqual(disb_resp.status_code, 200)
            self.assertTrue(mock_async.called)

        entries['counsellor'].refresh_from_db()
        self.assertEqual(entries['counsellor'].status, 'paid')
        self.assertTrue(entries['counsellor'].is_paid)
        self.assertIsNotNone(entries['counsellor'].paid_at)

        # Trigger WhatsApp payout notification explicitly and verify message content
        wa_resp = self.admin_client.post('/api/v1/incentives/notify-whatsapp/', {'payslip_id': str(ps_july.id)})
        self.assertEqual(wa_resp.status_code, 200)
        self.assertEqual(wa_resp.data['sent_count'], 1)
        self.assertTrue(mock_wa_text.called)
        wa_kwargs = mock_wa_text.call_args.kwargs
        self.assertEqual(wa_kwargs['to'], self.counsellor.phone)
        self.assertIn('July 2026', wa_kwargs['body'])
        self.assertIn('1800.00', wa_kwargs['body'])

        # My Incentives endpoint for Counsellor
        my_resp = self.counsellor_client.get('/api/v1/incentives/my-incentives/')
        self.assertEqual(my_resp.status_code, 200)
        self.assertEqual(my_resp.data['data']['joining_date'], '2025-07-01')
        self.assertEqual(my_resp.data['data']['summary']['paid']['amount'], '1800.00')

    @patch('chat.notifications.send_system_notification')
    @patch('onboarding.notifications.send_new_admission_completed_notification')
    def test_skips_unassigned_roles_and_only_creates_entries_for_assigned_roles(
        self, mock_adm_notif, mock_sys_notif
    ):
        """
        Seminar source configured with school, counsellor, front_desk, tele_caller.
        Lead is assigned ONLY to counsellor (+ school).
        Only school and counsellor IncentiveEntry records should be created —
        front_desk and tele_caller must be skipped completely.
        """
        from incentives.models import IncentiveSourceRoleRule

        school = School.objects.create(
            organization=self.org, branch=self.branch, name='Navrachana School', city='Ahmedabad'
        )
        source = IncentiveSource.objects.create(
            organization=self.org,
            branch=self.branch,
            name='Navrachana Seminar',
            source_type='seminar_workshop',
            school=school,
            total_incentive_amount=Decimal('10000.00'),
            commission_amount=Decimal('4000.00'),  # Distributable = 6000
        )
        IncentiveSourceRoleRule.objects.create(source=source, role='counsellor', percentage=Decimal('30.00'))   # ₹1800
        IncentiveSourceRoleRule.objects.create(source=source, role='front_desk', percentage=Decimal('20.00'))   # skipped
        IncentiveSourceRoleRule.objects.create(source=source, role='tele_caller', percentage=Decimal('30.00'))  # skipped

        lead = Lead.objects.create(
            branch=self.branch,
            form_type='contact',
            first_name='Ananya',
            surname='Mehta',
            phone_student='9876540099',
            email='ananya@insight.test',
            course='cseet',
            incentive_source=source,
            school=school,
            assigned_to=self.counsellor,
        )
        admission = Admission.objects.create(
            lead=lead,
            branch=self.branch,
            first_name='Ananya',
            surname='Mehta',
            father_name='Suresh Mehta',
            mother_name='Kiran Mehta',
            dob=date(2007, 8, 12),
            gender='female',
            category='gen',
            email='ananya@insight.test',
            phone_student='9876540099',
            phone_father='9876540088',
            street='CG Road',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380009',
            course='cseet',
            group_module='full',
            batch_attempt='june',
            qualification='pass_12',
            location='Ahmedabad',
            assigned_counsellor=self.counsellor,
            incentive_source=source,
            school=school,
            status='enrolled',
        )
        student_user2 = User.objects.create_user(
            username='IIPS_INC_STD_002',
            email='ananya@insight.test',
            password='password123',
            role='student',
            name='Ananya Mehta',
            phone='9876540099',
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )

        student = StudentService.create_from_admission(
            admission=admission, user=student_user2, acting_user=self.super_admin
        )
        self._pay_full_institute_fee(student)

        entries = {e.role_type: e for e in IncentiveEntry.objects.filter(student=student)}
        self.assertEqual(set(entries.keys()), {'school', 'counsellor'})
        self.assertEqual(entries['school'].amount, Decimal('4000.00'))
        self.assertEqual(entries['counsellor'].amount, Decimal('1800.00'))
        self.assertEqual(entries['counsellor'].recipient_user_id, self.counsellor.id)

    @patch('chat.notifications.send_system_notification')
    @patch('onboarding.notifications.send_new_admission_completed_notification')
    def test_yearly_incentive_breakdown_applies_to_all_sources(
        self, mock_adm_notif, mock_sys_notif
    ):
        """
        Super Admin creates a yearly IncentiveBreakdown (year, total_incentive_amount,
        role_distributions — no commission_amount). It automatically syncs total amount
        and role percentages to all existing sources (preserving each source's own
        commission_amount), auto-applies to newly created sources, and drives student
        incentive calculations for that year across every source.
        """
        # 1. Create two existing sources with different per-source commissions
        src_social = IncentiveSource.objects.create(
            organization=self.org,
            branch=self.branch,
            name='Instagram 2026',
            source_type='social_media',
            total_incentive_amount=Decimal('500.00'),
            commission_amount=Decimal('2000.00'),
        )
        src_seminar = IncentiveSource.objects.create(
            organization=self.org,
            branch=self.branch,
            name='DPS Seminar 2026',
            source_type='seminar_workshop',
            total_incentive_amount=Decimal('1000.00'),
            commission_amount=Decimal('4000.00'),
        )

        # Non-Super Admin cannot create breakdown
        forb = self.sales_client.post('/api/v1/incentives/breakdowns/', {
            'year': 2026,
            'total_incentive_amount': '10000.00',
            'role_distributions': [{'role': 'counsellor', 'percentage': '50.00'}],
        }, format='json')
        self.assertEqual(forb.status_code, 403)

        # Validation: role % total > 100 -> 400
        bad_pct = self.admin_client.post('/api/v1/incentives/breakdowns/', {
            'year': 2026,
            'total_incentive_amount': '10000.00',
            'role_distributions': [
                {'role': 'counsellor', 'percentage': '70.00'},
                {'role': 'tele_caller', 'percentage': '40.00'},
            ],
        }, format='json')
        self.assertEqual(bad_pct.status_code, 400)

        # 2. Super Admin creates 2026 breakdown -> applies to ALL existing sources
        resp = self.admin_client.post('/api/v1/incentives/breakdowns/', {
            'year': 2026,
            'total_incentive_amount': '10000.00',
            'role_distributions': [
                {'role': 'counsellor', 'percentage': '50.00'},
                {'role': 'tele_caller', 'percentage': '30.00'},
                {'role': 'front_desk', 'percentage': '20.00'},
            ],
            'description': 'FY 2026 standard incentive breakdown',
        }, format='json')
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['applied_sources_count'], 2)
        self.assertNotIn('commission_amount', resp.data['data'])
        breakdown_id = resp.data['data']['id']

        # Duplicate year -> 400
        dup_resp = self.admin_client.post('/api/v1/incentives/breakdowns/', {
            'year': 2026,
            'total_incentive_amount': '8000.00',
            'role_distributions': [{'role': 'counsellor', 'percentage': '50.00'}],
        }, format='json')
        self.assertEqual(dup_resp.status_code, 400)

        # Verify both existing sources were synced while preserving each source's own commission_amount
        src_social.refresh_from_db()
        src_seminar.refresh_from_db()
        self.assertEqual(src_social.total_incentive_amount, Decimal('10000.00'))
        self.assertEqual(src_social.commission_amount, Decimal('2000.00'))
        self.assertEqual(src_seminar.total_incentive_amount, Decimal('10000.00'))
        self.assertEqual(src_seminar.commission_amount, Decimal('4000.00'))
        for src in (src_social, src_seminar):
            self.assertEqual(src.get_role_percentages(), {
                'counsellor': Decimal('50.00'),
                'tele_caller': Decimal('30.00'),
                'front_desk': Decimal('20.00'),
            })

        # 3. Newly created source with ONLY commission_amount (no total/roles) auto-inherits 2026 breakdown
        #    and applies commission_amount against breakdown total (10000 - 4000 = 6000)
        with patch('django.utils.timezone.localdate', return_value=date(2026, 6, 1)):
            new_src_resp = self.admin_client.post('/api/v1/incentives/sources/', {
                'name': 'Google Ads 2026',
                'source_type': 'google_ads',
                'branch': str(self.branch.id),
                'commission_amount': '4000.00',
            }, format='json')
            # High commission > breakdown's total_incentive_amount (10000) is allowed -> distributable = 0.00
            high_src_comm = self.admin_client.post('/api/v1/incentives/sources/', {
                'name': 'High Commission Source 2026',
                'source_type': 'google_ads',
                'branch': str(self.branch.id),
                'commission_amount': '15000.00',
            }, format='json')
        self.assertEqual(high_src_comm.status_code, 201)
        self.assertEqual(Decimal(high_src_comm.data['data']['distributable_incentive_amount']), Decimal('0.00'))
        for r in high_src_comm.data['data']['role_distributions']:
            self.assertEqual(r['calculated_amount'], '0.00')
        self.assertEqual(new_src_resp.status_code, 201)
        self.assertEqual(Decimal(new_src_resp.data['data']['total_incentive_amount']), Decimal('10000.00'))
        self.assertEqual(Decimal(new_src_resp.data['data']['commission_amount']), Decimal('4000.00'))
        self.assertEqual(Decimal(new_src_resp.data['data']['distributable_incentive_amount']), Decimal('6000.00'))
        self.assertEqual(len(new_src_resp.data['data']['role_distributions']), 3)
        role_amts = {r['role']: r['calculated_amount'] for r in new_src_resp.data['data']['role_distributions']}
        self.assertEqual(role_amts['counsellor'], '3000.00')   # 50% of 6000
        self.assertEqual(role_amts['tele_caller'], '1800.00')  # 30% of 6000
        self.assertEqual(role_amts['front_desk'], '1200.00')   # 20% of 6000

        # 4. PATCH breakdown -> updates & re-applies to all 3 sources
        patch_resp = self.admin_client.patch(f'/api/v1/incentives/breakdowns/{breakdown_id}/', {
            'total_incentive_amount': '12000.00',
            'role_distributions': [
                {'role': 'counsellor', 'percentage': '40.00'},
                {'role': 'tele_caller', 'percentage': '20.00'},
            ],
        }, format='json')
        self.assertEqual(patch_resp.status_code, 200)
        self.assertEqual(patch_resp.data['applied_sources_count'], 4)

        # 5. Student enrolled in 2026 uses breakdown total (12000) minus src_social.commission_amount (2000) = 10000
        lead = Lead.objects.create(
            branch=self.branch,
            form_type='contact',
            first_name='Riya',
            surname='Desai',
            phone_student='9876541111',
            email='riya.desai@insight.test',
            course='cseet',
            incentive_source=src_social,
            tele_caller=self.tele_caller,
            counsellor=self.counsellor,
        )
        admission = Admission.objects.create(
            lead=lead,
            branch=self.branch,
            first_name='Riya',
            surname='Desai',
            father_name='Mahesh Desai',
            mother_name='Nisha Desai',
            dob=date(2007, 4, 15),
            gender='female',
            category='gen',
            email='riya.desai@insight.test',
            phone_student='9876541111',
            phone_father='9876542222',
            street='Navrangpura',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380009',
            course='cseet',
            group_module='full',
            batch_attempt='june',
            qualification='pass_12',
            location='Ahmedabad',
            assigned_counsellor=self.counsellor,
            incentive_source=src_social,
            tele_caller=self.tele_caller,
            counsellor=self.counsellor,
            status='enrolled',
        )
        student_user3 = User.objects.create_user(
            username='IIPS_INC_STD_003',
            email='riya.desai@insight.test',
            password='password123',
            role='student',
            name='Riya Desai',
            phone='9876541111',
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        student = StudentService.create_from_admission(
            admission=admission, user=student_user3, acting_user=self.super_admin
        )
        self._pay_full_institute_fee(student)
        entries = {e.role_type: e for e in IncentiveEntry.objects.filter(student=student)}
        self.assertEqual(set(entries.keys()), {'counsellor', 'tele_caller'})
        self.assertEqual(entries['counsellor'].amount, Decimal('4000.00'))   # 40% of (12000 - 2000)
        self.assertEqual(entries['tele_caller'].amount, Decimal('2000.00'))  # 20% of (12000 - 2000)
        self.assertEqual(str(entries['counsellor'].breakdown_id), breakdown_id)

    @patch('chat.notifications.send_system_notification')
    @patch('onboarding.notifications.send_new_admission_completed_notification')
    def test_tiered_school_commission_priority_bonus_and_agent_payout(
        self, mock_adm_notif, mock_sys_notif
    ):
        """
        End-to-end verification of:
          1. School creation with agent_name, agent_contact, payout_to ('school'/'agent'),
             tiered base commissions (1-5: 3000, 6-10: 4000, >10: 5000), and priority
             bonus % rules (1: 12th >= 90% -> +10%, 2: CBSE -> +15%, 3: English -> +5%).
          2. Linking multiple schools to a Seminar source -> public dropdown returns them
             when filtering by `?source_id=<SEMINAR_ID>`.
          3. Strict priority order (1 -> 2 -> 3, first match wins) across all 4 cases.
          4. Tier progression across enrolled student counts: #1..5 -> 3000, #6..10 -> 4000, #11 -> 5000.
          5. Agent commission payout entry created, routed to `/school-payouts/`, and settled via `mark-paid`.
        """
        # 1. Yearly breakdown: ₹10,000 pool, 50% Counsellor
        bd_resp = self.admin_client.post('/api/v1/incentives/breakdowns/', {
            'year': 2026,
            'total_incentive_amount': '10000.00',
            'role_distributions': [
                {'role': 'counsellor', 'percentage': '50.00'},
            ],
        }, format='json')
        self.assertEqual(bd_resp.status_code, 201)

        # Validation: payout_to='agent' without agent_name -> 400
        bad_sch = self.admin_client.post('/api/v1/incentives/schools/', {
            'name': 'Missing Agent School',
            'payout_to': 'agent',
        }, format='json')
        self.assertEqual(bad_sch.status_code, 400)

        # 2. Create 2 schools: School A (payout_to='agent') and School B (payout_to='school')
        sch_a_resp = self.admin_client.post('/api/v1/incentives/schools/', {
            'name': 'DPS East',
            'city': 'Ahmedabad',
            'branch': str(self.branch.id),
            'agent_name': 'Ramesh Agent',
            'agent_contact': '9898001122',
            'payout_to': 'agent',
            'commission_slab_1_to_5': '3000.00',
            'commission_slab_6_to_10': '4000.00',
            'commission_slab_above_10': '5000.00',
            'bonus_pct_twelfth_90_plus': '10.00',
            'bonus_pct_twelfth_80_to_90': '8.00',
            'bonus_pct_cbse': '15.00',
            'bonus_pct_english_medium': '5.00',
        }, format='json')
        self.assertEqual(sch_a_resp.status_code, 201)
        sch_a_id = sch_a_resp.data['data']['id']

        sch_b_resp = self.admin_client.post('/api/v1/incentives/schools/', {
            'name': 'Udgam School',
            'city': 'Ahmedabad',
            'branch': str(self.branch.id),
            'payout_to': 'school',
            'commission_slab_1_to_5': '2000.00',
        }, format='json')
        self.assertEqual(sch_b_resp.status_code, 201)
        sch_b_id = sch_b_resp.data['data']['id']

        # Unlinked school (should NOT appear when filtering by seminar source)
        School.objects.create(organization=self.org, branch=self.branch, name='Other Unlinked School')

        # 3. Create Seminar source linked to both DPS East and Udgam School
        sem_resp = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Annual Career Seminar 2026',
            'source_type': 'seminar_workshop',
            'branch': str(self.branch.id),
            'schools': [sch_a_id, sch_b_id],
        }, format='json')
        self.assertEqual(sem_resp.status_code, 201)
        sem_id = sem_resp.data['data']['id']
        self.assertEqual(len(sem_resp.data['data']['schools_details']), 2)

        # Public dropdown filtered by seminar source_id returns ONLY linked schools
        pub_schools = self.anon_client.get(f'/api/v1/incentives/public/schools/?source_id={sem_id}')
        self.assertEqual(pub_schools.status_code, 200)
        self.assertEqual({s['name'] for s in pub_schools.data['data']}, {'DPS East', 'Udgam School'})

        # Public sources endpoint also embeds linked schools for seminar
        pub_sources = self.anon_client.get('/api/v1/incentives/public/sources/')
        sem_pub = next(s for s in pub_sources.data['data'] if s['id'] == sem_id)
        self.assertEqual({s['name'] for s in sem_pub['schools']}, {'DPS East', 'Udgam School'})

        school_a = School.objects.get(id=sch_a_id)
        seminar_src = IncentiveSource.objects.get(id=sem_id)

        def _enroll(idx, twelfth_pct, board, medium):
            s_user = User.objects.create_user(
                username=f'IIPS_TIER_STD_{idx:03d}',
                email=f'tier{idx}@insight.test',
                password='password123',
                role='student',
                name=f'Student {idx}',
                phone=f'987650{idx:04d}',
                organization=self.org,
                branch=self.branch,
                is_active=True,
            )
            adm = Admission.objects.create(
                branch=self.branch,
                first_name=f'Student{idx}',
                surname='Test',
                father_name='Father',
                mother_name='Mother',
                dob=date(2007, 1, 1),
                gender='male',
                category='gen',
                email=f'tier{idx}@insight.test',
                phone_student=f'987650{idx:04d}',
                phone_father=f'987651{idx:04d}',
                street='Road',
                city='Ahmedabad',
                state='Gujarat',
                pincode='380001',
                course='cseet',
                group_module='full',
                batch_attempt='june',
                qualification='pass_12',
                location='Ahmedabad',
                twelfth_percentage=Decimal(str(twelfth_pct)) if twelfth_pct is not None else None,
                twelfth_board=board,
                twelfth_medium=medium,
                assigned_counsellor=self.counsellor,
                incentive_source=seminar_src,
                school=school_a,
                status='enrolled',
            )
            with patch('django.utils.timezone.now', return_value=timezone.make_aware(timezone.datetime(2026, 6, 15, 10, 0))):
                st = StudentService.create_from_admission(admission=adm, user=s_user, acting_user=self.super_admin)
                self._pay_full_institute_fee(st)
            return {e.role_type: e for e in IncentiveEntry.objects.filter(student=st)}

        # Student #1 (Tier 1: 3000) — 12th = 92% + CBSE + English -> Priority 1 wins (+10%) = 3300; Counsellor = 50% of (10000 - 3300) = 3350
        e1 = _enroll(1, 92, 'cbse', 'english')
        self.assertEqual(e1['agent'].commission_tier, '1_to_5')
        self.assertEqual(e1['agent'].commission_bonus_rule, 'twelfth_90_plus')
        self.assertEqual(e1['agent'].commission_bonus_percentage, Decimal('10.00'))
        self.assertEqual(e1['agent'].amount, Decimal('3300.00'))
        self.assertEqual(e1['agent'].payout_to, 'agent')
        self.assertEqual(e1['agent'].agent_name, 'Ramesh Agent')
        self.assertEqual(e1['counsellor'].amount, Decimal('3350.00'))

        # Student #2 (Tier 1: 3000) — 12th = 85% + CBSE + English -> Priority 2 (80-90%) wins (+8%) = 3240; Counsellor = 50% of 6760 = 3380
        e2 = _enroll(2, 85, 'cbse', 'english')
        self.assertEqual(e2['agent'].commission_bonus_rule, 'twelfth_80_to_90')
        self.assertEqual(e2['agent'].commission_bonus_percentage, Decimal('8.00'))
        self.assertEqual(e2['agent'].amount, Decimal('3240.00'))
        self.assertEqual(e2['counsellor'].amount, Decimal('3380.00'))

        # Student #3 (Tier 1: 3000) — 12th = 78% + CBSE + English -> Priority 3 (CBSE) wins (+15%) = 3450; Counsellor = 50% of 6550 = 3275
        e3 = _enroll(3, 78, 'cbse', 'english')
        self.assertEqual(e3['agent'].commission_bonus_rule, 'cbse')
        self.assertEqual(e3['agent'].commission_bonus_percentage, Decimal('15.00'))
        self.assertEqual(e3['agent'].amount, Decimal('3450.00'))
        self.assertEqual(e3['counsellor'].amount, Decimal('3275.00'))

        # Student #4 (Tier 1: 3000) — 12th = 78% + GSEB + English -> Priority 4 (English) wins (+5%) = 3150; Counsellor = 50% of 6850 = 3425
        e4 = _enroll(4, 78, 'gseb', 'english')
        self.assertEqual(e4['agent'].commission_bonus_rule, 'english_medium')
        self.assertEqual(e4['agent'].amount, Decimal('3150.00'))
        self.assertEqual(e4['counsellor'].amount, Decimal('3425.00'))

        # Student #5 (still Tier 1: 3000) — 12th = 70% + GSEB + Gujarati -> None (0%) = 3000; Counsellor = 50% of 7000 = 3500
        e5 = _enroll(5, 70, 'gseb', 'gujarati')
        self.assertEqual(e5['agent'].commission_tier, '1_to_5')
        self.assertEqual(e5['agent'].commission_bonus_rule, 'none')
        self.assertEqual(e5['agent'].amount, Decimal('3000.00'))
        self.assertEqual(e5['counsellor'].amount, Decimal('3500.00'))

        # Student #6 (Tier 2: 4000) + 12th = 75% + CBSE (+15%) = 4600; Counsellor = 50% of (10000 - 4600) = 2700
        e6 = _enroll(6, 75, 'cbse', 'english')
        self.assertEqual(e6['agent'].enrolled_student_count, 6)
        self.assertEqual(e6['agent'].commission_tier, '6_to_10')
        self.assertEqual(e6['agent'].commission_base_amount, Decimal('4000.00'))
        self.assertEqual(e6['agent'].commission_bonus_rule, 'cbse')
        self.assertEqual(e6['agent'].amount, Decimal('4600.00'))
        self.assertEqual(e6['counsellor'].amount, Decimal('2700.00'))

        # Students #7..10 (Tier 2: 4000)
        for i in range(7, 11):
            ei = _enroll(i, 70, 'gseb', 'gujarati')
            self.assertEqual(ei['agent'].commission_tier, '6_to_10')

        # Student #11 (Tier 3: 5000) + 12th >= 90% (+10%) = 5500; Counsellor = 50% of (10000 - 5500) = 2250
        e11 = _enroll(11, 95, 'cbse', 'english')
        self.assertEqual(e11['agent'].enrolled_student_count, 11)
        self.assertEqual(e11['agent'].commission_tier, 'above_10')
        self.assertEqual(e11['agent'].commission_base_amount, Decimal('5000.00'))
        self.assertEqual(e11['agent'].commission_bonus_rule, 'twelfth_90_plus')
        self.assertEqual(e11['agent'].amount, Decimal('5500.00'))
        self.assertEqual(e11['counsellor'].amount, Decimal('2250.00'))

        # Approve & settle Agent commission via School/Agent Payout Ledger
        app_agent = self.admin_client.post(f"/api/v1/incentives/entries/{e11['agent'].id}/approve/", {})
        self.assertEqual(app_agent.status_code, 200)

        ledger = self.admin_client.get('/api/v1/incentives/school-payouts/?payout_to=agent')
        self.assertEqual(ledger.status_code, 200)
        self.assertEqual(len(ledger.data['data']['schools_summary']), 1)
        self.assertEqual(ledger.data['data']['schools_summary'][0]['agent_name'], 'Ramesh Agent')

        paid_resp = self.admin_client.post(
            f"/api/v1/incentives/school-payouts/{e11['agent'].id}/mark-paid/",
            {'payment_reference': 'UPI-AGENT-2026'},
            format='json',
        )
        self.assertEqual(paid_resp.status_code, 200)
        self.assertEqual(paid_resp.data['data']['status'], 'paid')
        self.assertEqual(paid_resp.data['data']['payout_to'], 'agent')

        # 6. Commission >= Total Incentive Amount -> full commission paid to Agent/School, 0 distribution to Counsellor!
        from incentives.models import IncentiveBreakdown
        IncentiveBreakdown.objects.filter(year=2026).update(total_incentive_amount=Decimal('5000.00'))
        e12 = _enroll(12, 95, 'cbse', 'english')  # Tier 3 (5000) + 10% = 5500 > total (5000) -> distributable = 0
        self.assertEqual(set(e12.keys()), {'agent'})
        self.assertEqual(e12['agent'].amount, Decimal('5500.00'))
        self.assertEqual(e12['agent'].distributable_amount, Decimal('0.00'))
        self.assertNotIn('counsellor', e12)

    @patch('chat.notifications.send_system_notification')
    @patch('leads.utils.LeadService.send_contact_form_brochure_whatsapp')
    @patch('leads.utils.LeadService.send_contact_form_video_whatsapp')
    @patch('onboarding.notifications.send_new_admission_completed_notification')
    def test_real_lead_assign_reassign_convert_and_payout_calculation(
        self, mock_adm_notif, mock_video, mock_brochure, mock_sys_notif
    ):
        """
        Full real-world Lead lifecycle audit:
          1. Yearly breakdown (₹10,000): counsellor 40%, tele_caller 30%, front_desk 30%.
          2. School (payout_to='school', Tier 1 = ₹3,000, CBSE bonus = +15% -> ₹3,450).
          3. Public Lead created via POST /api/v1/leads/ with Seminar source & School.
          4. Front Desk assigns lead to Tele Caller (PATCH /leads/<id>/assign/).
          5. Super Admin reassigns lead to Counsellor A, then reassigns to Counsellor B (PATCH /leads/<id>/reassign/).
          6. Lead converted to Admission via LeadService.auto_create_admission_for_lead (with CBSE board on lead).
          7. Student enrolled -> verifies:
             - School gets ₹3,450 (Tier 1 ₹3,000 + 15% CBSE bonus from lead.twelfth_board).
             - Distributable = 10,000 - 3,450 = ₹6,550.
             - Counsellor B (NOT Counsellor A!) gets 40% of 6,550 = ₹2,620.
             - Tele Caller gets 30% of 6,550 = ₹1,965.
             - Front Desk (who assigned the lead) gets 30% of 6,550 = ₹1,965.
        """
        from leads.utils import LeadService

        counsellor_b = User.objects.create_user(
            username='inc_counsellor_b',
            email='counsellor_b@insight.test',
            password='password123',
            role='counsellor',
            name='Priya Counsellor B',
            phone='9876543288',
            organization=self.org,
            branch=self.branch,
            joining_date=date(2025, 7, 1),
            salary=Decimal('32000.00'),
            is_active=True,
        )
        front_desk_client = self._auth_client(self.front_desk)

        # 1. Yearly breakdown
        self.admin_client.post('/api/v1/incentives/breakdowns/', {
            'year': 2026,
            'total_incentive_amount': '10000.00',
            'role_distributions': [
                {'role': 'counsellor', 'percentage': '40.00'},
                {'role': 'tele_caller', 'percentage': '30.00'},
                {'role': 'front_desk', 'percentage': '30.00'},
            ],
        }, format='json')

        # 2. School & Seminar source
        school = School.objects.create(
            organization=self.org,
            branch=self.branch,
            name='Zydus School',
            payout_to='school',
            commission_slab_1_to_5=Decimal('3000.00'),
            commission_slab_6_to_10=Decimal('4000.00'),
            commission_slab_above_10=Decimal('5000.00'),
            bonus_pct_twelfth_90_plus=Decimal('10.00'),
            bonus_pct_cbse=Decimal('15.00'),
            bonus_pct_english_medium=Decimal('5.00'),
        )
        source_resp = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Zydus Seminar 2026',
            'source_type': 'seminar_workshop',
            'branch': str(self.branch.id),
            'schools': [str(school.id)],
        }, format='json')
        self.assertEqual(source_resp.status_code, 201)
        source_id = source_resp.data['data']['id']

        # 3. Public Lead created
        lead_resp = self.anon_client.post('/api/v1/leads/', {
            'form_type': 'contact',
            'branch': str(self.branch.id),
            'first_name': 'Kunal',
            'phone_student': '9876599901',
            'email': 'kunal@insight.test',
            'course': 'cseet',
            'consent': True,
            'incentive_source': source_id,
            'school': str(school.id),
        }, format='json')
        self.assertEqual(lead_resp.status_code, 201)
        lead_id = lead_resp.data['data']['lead_id']

        # Record CBSE 12th board & 82% on lead
        Lead.objects.filter(id=lead_id).update(twelfth_board='cbse', twelfth_percentage=Decimal('82.00'))

        # 4. Contact lead was auto-assigned to Tele Caller by leads.signals.auto_assign_lead;
        #    Front Desk transfers it to Counsellor A via POST /api/v1/leads/transfer-requests/
        lead_check = Lead.objects.get(id=lead_id)
        self.assertEqual(lead_check.assigned_to_id, self.tele_caller.id)
        self.assertEqual(lead_check.tele_caller_id, self.tele_caller.id)

        r_transfer = front_desk_client.post('/api/v1/leads/transfer-requests/', {
            'lead_id': lead_id,
            'assigned_to': str(self.counsellor.id),
            'reason': 'Transferring from Tele Caller to Counsellor A',
        }, format='json')
        self.assertIn(r_transfer.status_code, (200, 201))

        # 5. Super Admin reassigns from Counsellor A to Counsellor B
        r_re2 = self.admin_client.patch(f'/api/v1/leads/{lead_id}/reassign/', {
            'assigned_to': str(counsellor_b.id),
            'note': 'Reassign to Counsellor B',
        }, format='json')
        self.assertEqual(r_re2.status_code, 200)

        # 6. Auto-create Admission from Lead (as happens on stage='converted')
        lead = Lead.objects.get(id=lead_id)
        with patch('core.sender.send_email'), patch('chat.notifications.send_whatsapp_with_fallback'):
            admission = LeadService.auto_create_admission_for_lead(lead, changed_by=counsellor_b)
        self.assertIsNotNone(admission)
        self.assertEqual(admission.twelfth_board, 'cbse')
        self.assertEqual(admission.counsellor_id, counsellor_b.id)
        self.assertEqual(admission.tele_caller_id, self.tele_caller.id)

        # Fill required DOB & enroll Student
        admission.dob = date(2007, 6, 15)
        admission.status = 'enrolled'
        admission.save(update_fields=['dob', 'status'])

        s_user = User.objects.create_user(
            username='IIPS_LEAD_LIFE_001',
            email='kunal@insight.test',
            password='password123',
            role='student',
            name='Kunal',
            phone='9876599901',
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        with patch('django.utils.timezone.now', return_value=timezone.make_aware(timezone.datetime(2026, 8, 10, 10, 0))):
            student = StudentService.create_from_admission(admission=admission, user=s_user, acting_user=self.super_admin)
            self._pay_full_institute_fee(student)

        # 7. Verify exact payouts!
        entries = {e.role_type: e for e in IncentiveEntry.objects.filter(student=student)}
        self.assertEqual(set(entries.keys()), {'school', 'counsellor', 'tele_caller', 'front_desk'})
        self.assertEqual(entries['school'].commission_tier, '1_to_5')
        self.assertEqual(entries['school'].commission_bonus_rule, 'cbse')
        self.assertEqual(entries['school'].amount, Decimal('3450.00'))       # 3000 + 15% CBSE
        self.assertEqual(entries['counsellor'].recipient_user_id, counsellor_b.id)  # Counsellor B, NOT A!
        self.assertEqual(entries['counsellor'].amount, Decimal('2620.00'))   # 40% of (10000 - 3450 = 6550)
        self.assertEqual(entries['tele_caller'].recipient_user_id, self.tele_caller.id)
        self.assertEqual(entries['tele_caller'].amount, Decimal('1965.00'))  # 30% of 6550
        self.assertEqual(entries['front_desk'].recipient_user_id, self.front_desk.id)
        self.assertEqual(entries['front_desk'].amount, Decimal('1965.00'))   # 30% of 6550

    def test_school_bulk_excel_template_and_upload(self):
        """
        Verify fixed-format School Excel template download, strict format validation,
        bulk creation, duplicate rejection, update_existing=true, and auto-linking
        uploaded schools to a Seminar source.
        """
        # 1. Download fixed-format template (verify up to 3 contact persons columns)
        tpl_resp = self.admin_client.get('/api/v1/incentives/schools/excel-template/')
        self.assertEqual(tpl_resp.status_code, 200)
        wb_tpl = openpyxl.load_workbook(io.BytesIO(tpl_resp.content))
        self.assertIn('Schools', wb_tpl.sheetnames)
        self.assertIn('Instructions', wb_tpl.sheetnames)
        headers = [cell.value for cell in wb_tpl['Schools'][1]]
        self.assertEqual(headers[0], 'name')
        for slot in (1, 2, 3):
            self.assertIn(f'contact_person_{slot}', headers)
            self.assertIn(f'contact_phone_{slot}', headers)
            self.assertIn(f'contact_email_{slot}', headers)
        self.assertIn('google_map_link', headers)
        self.assertIn('payout_to', headers)
        self.assertIn('commission_slab_1_to_5', headers)
        self.assertIn('bonus_pct_twelfth_80_to_90', headers)
        self.assertIn('bonus_pct_cbse', headers)

        # 2. Reject non-Super Admin upload
        bad_role_file = SimpleUploadedFile('s.xlsx', tpl_resp.content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        forb = self.sales_client.post('/api/v1/incentives/schools/excel-upload/', {'file': bad_role_file}, format='multipart')
        self.assertEqual(forb.status_code, 403)

        # 3. Reject invalid/unknown column header (strict fixed format)
        wb_bad = openpyxl.Workbook()
        ws_bad = wb_bad.active
        ws_bad.append(['school_title_wrong', 'city'])
        ws_bad.append(['Bad School', 'Ahmedabad'])
        buf_bad = io.BytesIO()
        wb_bad.save(buf_bad)
        bad_file = SimpleUploadedFile('bad.xlsx', buf_bad.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        bad_resp = self.admin_client.post('/api/v1/incentives/schools/excel-upload/', {'file': bad_file}, format='multipart')
        self.assertEqual(bad_resp.status_code, 400)
        self.assertIn('expected_columns', bad_resp.data)

        # 4. Bulk upload valid schools (with 2 & 3 contact persons) + 2 invalid rows
        #    (payout_to=agent without agent_name; contact_phone_2 without contact_person_2)
        seminar = IncentiveSource.objects.create(
            organization=self.org, branch=self.branch,
            name='Bulk School Seminar', source_type='seminar_workshop',
        )
        wb_ok = openpyxl.Workbook()
        ws_ok = wb_ok.active
        ws_ok.title = 'Schools'
        ws_ok.append([
            'name', 'city',
            'contact_person_1', 'contact_phone_1', 'contact_email_1',
            'contact_person_2', 'contact_phone_2', 'contact_email_2',
            'contact_person_3', 'contact_phone_3', 'contact_email_3',
            'payout_to', 'agent_name', 'agent_contact',
            'commission_slab_1_to_5', 'commission_slab_6_to_10', 'commission_slab_above_10',
            'bonus_pct_twelfth_90_plus', 'bonus_pct_cbse', 'bonus_pct_english_medium',
        ])
        ws_ok.append([
            'St. Kabir School', 'Ahmedabad',
            'Principal Verma', '9876543200', 'principal@kabir.edu',
            'Coordinator Joshi', '9876543205', 'coord@kabir.edu',
            '', '', '',
            'school', '', '', 3000, 4000, 5000, 10, 15, 5,
        ])
        ws_ok.append([
            'Prakash High School', 'Ahmedabad',
            'Principal Shah', '9876500001', 'p1@prakash.edu',
            'VP Patel', '9876500002', 'p2@prakash.edu',
            'Admin Mehta', '9876500003', 'p3@prakash.edu',
            'agent', 'Suresh Agent', '9898112233', 2500, 3500, 4500, 10, 15, 5,
        ])
        ws_ok.append([
            'Invalid Agent School', 'Ahmedabad',
            '', '', '', '', '', '', '', '', '',
            'agent', '', '', 3000, 4000, 5000, 10, 15, 5,
        ])
        ws_ok.append([
            'Missing Contact Name School', 'Ahmedabad',
            'Principal A', '9876500010', '',
            '', '9876500011', 'orphan@school.edu',
            '', '', '',
            'school', '', '', 3000, 4000, 5000, 10, 15, 5,
        ])
        buf_ok = io.BytesIO()
        wb_ok.save(buf_ok)

        ok_file = SimpleUploadedFile('schools.xlsx', buf_ok.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        upload_resp = self.admin_client.post(
            '/api/v1/incentives/schools/excel-upload/',
            {'file': ok_file, 'branch': str(self.branch.id), 'source_id': str(seminar.id)},
            format='multipart',
        )
        self.assertEqual(upload_resp.status_code, 201)
        self.assertEqual(upload_resp.data['data']['created_count'], 2)
        self.assertEqual(upload_resp.data['data']['error_count'], 2)
        self.assertEqual(seminar.schools.count(), 2)

        prakash = School.objects.get(name='Prakash High School')
        self.assertEqual(prakash.payout_to, 'agent')
        self.assertEqual(prakash.agent_name, 'Suresh Agent')
        self.assertEqual(prakash.commission_slab_1_to_5, Decimal('2500.00'))
        self.assertEqual(prakash.bonus_pct_cbse, Decimal('15.00'))
        self.assertEqual(prakash.contact_persons.count(), 3)
        self.assertEqual(
            [cp.name for cp in prakash.contact_persons.all()],
            ['Principal Shah', 'VP Patel', 'Admin Mehta'],
        )
        self.assertEqual(prakash.contact_person, 'Principal Shah')

        # 5. Re-upload with update_existing=true updates existing schools cleanly
        #    while preserving omitted columns (slabs, bonuses, AND contact_persons)
        wb_upd = openpyxl.Workbook()
        ws_upd = wb_upd.active
        ws_upd.title = 'Schools'
        ws_upd.append(['name', 'city', 'commission_slab_1_to_5'])
        ws_upd.append(['St. Kabir School', 'Gandhinagar', 3500])
        buf_upd = io.BytesIO()
        wb_upd.save(buf_upd)
        upd_file = SimpleUploadedFile('upd.xlsx', buf_upd.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        upd_resp = self.admin_client.post(
            '/api/v1/incentives/schools/excel-upload/',
            {'file': upd_file, 'update_existing': 'true'},
            format='multipart',
        )
        self.assertEqual(upd_resp.status_code, 201)
        self.assertEqual(upd_resp.data['data']['updated_count'], 1)
        kabir = School.objects.get(name='St. Kabir School')
        self.assertEqual(kabir.city, 'Gandhinagar')
        self.assertEqual(kabir.commission_slab_1_to_5, Decimal('3500.00'))
        self.assertEqual(kabir.commission_slab_6_to_10, Decimal('4000.00'))
        self.assertEqual(kabir.bonus_pct_cbse, Decimal('15.00'))
        self.assertEqual(kabir.contact_persons.count(), 2)

        # 6. Duplicate upload without update_existing=true is rejected cleanly
        dup_file = SimpleUploadedFile('dup.xlsx', buf_upd.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        dup_resp = self.admin_client.post(
            '/api/v1/incentives/schools/excel-upload/',
            {'file': dup_file},
            format='multipart',
        )
        self.assertEqual(dup_resp.status_code, 400)
        self.assertEqual(dup_resp.data['data']['error_count'], 1)

        # 7. School Add/Edit API supports > 1 (unlimited) contact persons + search by any contact person
        multi_resp = self.admin_client.post('/api/v1/incentives/schools/', {
            'name': 'Navrachana International',
            'city': 'Vadodara',
            'google_map_link': 'https://maps.google.com/?q=Navrachana+Vadodara',
            'branch': str(self.branch.id),
            'contact_persons': [
                {'name': 'Dr. Anita Sharma', 'phone': '9811111111', 'email': 'anita@navrachana.edu'},
                {'contact_person': 'Mr. Vikram Dave', 'contact_phone': '9822222222', 'contact_email': 'vikram@navrachana.edu'},
                {'name': 'Ms. Pooja Nair', 'phone': '9833333333', 'email': 'pooja@navrachana.edu'},
                {'name': 'Mr. Rajesh Trivedi', 'phone': '9844444444', 'email': 'rajesh@navrachana.edu'},
            ],
        }, format='json')
        self.assertEqual(multi_resp.status_code, 201)
        self.assertEqual(multi_resp.data['data']['google_map_link'], 'https://maps.google.com/?q=Navrachana+Vadodara')
        school_id = multi_resp.data['data']['id']
        self.assertEqual(len(multi_resp.data['data']['contact_persons']), 4)
        self.assertEqual(multi_resp.data['data']['contact_person'], 'Dr. Anita Sharma')
        self.assertEqual(multi_resp.data['data']['contact_phone'], '9811111111')

        # Search by 3rd contact person name finds the school
        search_resp = self.admin_client.get('/api/v1/incentives/schools/?search=Pooja Nair')
        self.assertEqual(search_resp.status_code, 200)
        self.assertEqual(len(search_resp.data['data']), 1)
        self.assertEqual(search_resp.data['data'][0]['id'], school_id)

        # PATCH contact_persons updates the list and primary legacy contact fields
        patch_resp = self.admin_client.patch(f'/api/v1/incentives/schools/{school_id}/', {
            'contact_persons': [
                {'name': 'Ms. Pooja Nair', 'phone': '9833333333', 'email': 'pooja@navrachana.edu'},
                {'name': 'Mr. Rajesh Trivedi', 'phone': '9844444444', 'email': 'rajesh@navrachana.edu'},
            ],
        }, format='json')
        self.assertEqual(patch_resp.status_code, 200)
        self.assertEqual(len(patch_resp.data['data']['contact_persons']), 2)
        self.assertEqual(patch_resp.data['data']['contact_person'], 'Ms. Pooja Nair')

    def test_seminar_source_automatically_includes_all_schools_from_school_api(self):
        """
        Creating a Seminar source without specifying a restricted `schools` subset
        automatically includes ALL active schools created via the School API
        (both existing schools and any schools created afterwards).
        """
        # 1. Create 2 schools via School API
        s1 = self.admin_client.post('/api/v1/incentives/schools/', {
            'name': 'Zydus School',
            'city': 'Ahmedabad',
            'branch': str(self.branch.id),
        }, format='json')
        self.assertEqual(s1.status_code, 201)

        s2 = self.admin_client.post('/api/v1/incentives/schools/', {
            'name': 'Eklavya School',
            'city': 'Ahmedabad',
            'branch': str(self.branch.id),
        }, format='json')
        self.assertEqual(s2.status_code, 201)

        # 2. Create a Seminar source WITHOUT passing `schools`
        sem_resp = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Open Seminar All Schools',
            'source_type': 'seminar_workshop',
            'branch': str(self.branch.id),
        }, format='json')
        self.assertEqual(sem_resp.status_code, 201)
        sem_id = sem_resp.data['data']['id']

        # Both schools automatically arrive in `schools` and `schools_details`
        self.assertEqual(
            {s['name'] for s in sem_resp.data['data']['schools_details']},
            {'Zydus School', 'Eklavya School'},
        )
        self.assertEqual(len(sem_resp.data['data']['schools']), 2)

        # Also arrive in public sources & public schools dropdown
        pub_sources = self.anon_client.get('/api/v1/incentives/public/sources/')
        sem_pub = next(s for s in pub_sources.data['data'] if s['id'] == sem_id)
        self.assertEqual({s['name'] for s in sem_pub['schools']}, {'Zydus School', 'Eklavya School'})

        pub_schools = self.anon_client.get(f'/api/v1/incentives/public/schools/?source_id={sem_id}')
        self.assertEqual({s['name'] for s in pub_schools.data['data']}, {'Zydus School', 'Eklavya School'})

        # 3. Create a 3rd school LATER via School API -> automatically appears in Seminar source
        s3 = self.admin_client.post('/api/v1/incentives/schools/', {
            'name': 'Anand Niketan School',
            'city': 'Ahmedabad',
            'branch': str(self.branch.id),
        }, format='json')
        self.assertEqual(s3.status_code, 201)

        sem_detail = self.admin_client.get(f'/api/v1/incentives/sources/{sem_id}/')
        self.assertEqual(sem_detail.status_code, 200)
        self.assertEqual(
            {s['name'] for s in sem_detail.data['data']['schools_details']},
            {'Zydus School', 'Eklavya School', 'Anand Niketan School'},
        )
        pub_schools_after = self.anon_client.get(f'/api/v1/incentives/public/schools/?source_id={sem_id}')
        self.assertEqual(
            {s['name'] for s in pub_schools_after.data['data']},
            {'Zydus School', 'Eklavya School', 'Anand Niketan School'},
        )

        # 4. Non-school source (social_media) returns empty schools
        sm_resp = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Instagram Campaign',
            'source_type': 'social_media',
            'branch': str(self.branch.id),
        }, format='json')
        self.assertEqual(sm_resp.status_code, 201)
        self.assertEqual(sm_resp.data['data']['schools'], [])
        self.assertEqual(sm_resp.data['data']['schools_details'], [])

    def test_my_payroll_monthly_and_total_retention_and_incentive(self):
        """
        Verify GET /api/v1/payroll/my/ returns:
          - Dedicated retention fields (`retention_percentage`, `retention_deduction`, `retention_note`)
          - Per-month and total `retention_summary`
          - Per-month and total `incentive_summary` (even when not yet paid in monthly payslips)
          - Rejected incentives excluded
          - Month/year query filtering applies consistently to payslips, retention_summary, and incentive_summary
        """
        from students.models import Student

        self.counsellor.salary_retention_percentage = Decimal('10.00')
        self.counsellor.save(update_fields=['salary_retention_percentage'])

        pr_oct = PayrollRun.objects.create(branch=self.branch, month=10, year=2026, status='disbursed')
        pr_nov = PayrollRun.objects.create(branch=self.branch, month=11, year=2026, status='draft')

        PaySlip.objects.create(
            payroll_run=pr_oct, user=self.counsellor,
            basic_salary=Decimal('25000.00'), retention_deduction=Decimal('2500.00'),
            net_salary=Decimal('22500.00'), is_disbursed=True,
        )
        PaySlip.objects.create(
            payroll_run=pr_nov, user=self.counsellor,
            basic_salary=Decimal('30000.00'), retention_deduction=Decimal('3000.00'),
            net_salary=Decimal('27000.00'), is_disbursed=False,
        )

        src = IncentiveSource.objects.create(
            organization=self.org, branch=self.branch,
            name='Instagram Ads', source_type='social_media',
            total_incentive_amount=Decimal('10000.00'),
        )
        def _make_student(i):
            su = User.objects.create_user(
                username=f'IIPS_MYPAY_STD_{i:03d}', email=f'mypay_std_{i}@insight.test',
                password='password123', role='student', name=f'Test Student {i}',
                phone=f'98765400{i:02d}', organization=self.org, branch=self.branch, is_active=True,
            )
            adm = Admission.objects.create(
                branch=self.branch, first_name=f'Test{i}', surname='Student',
                father_name='Father', mother_name='Mother',
                dob=date(2007, 1, 1), gender='male', category='gen',
                email=f'mypay_std_{i}@insight.test', phone_student=f'98765400{i:02d}',
                phone_father=f'98765401{i:02d}', street='Road', city='Ahmedabad',
                state='Gujarat', pincode='380001', course='cseet',
                group_module='full', batch_attempt='june',
                qualification='pass_12', location='Ahmedabad', status='enrolled',
            )
            return Student.objects.create(
                user=su, admission=adm, branch=self.branch,
                admission_number=f'ADM-MYPAY-{i:03d}', first_name=f'Test{i}', surname='Student',
                dob=date(2007, 1, 1), gender='male', category='gen',
                email=f'mypay_std_{i}@insight.test', phone_student=f'98765400{i:02d}',
                phone_father=f'98765401{i:02d}', course='cseet',
            )

        # Oct 2026: 1 approved incentive (3000)
        IncentiveEntry.objects.create(
            organization=self.org, branch=self.branch, source=src, student=_make_student(1),
            role_type='counsellor', role_label='Counsellor', recipient_user=self.counsellor,
            percentage=Decimal('30.00'), amount=Decimal('3000.00'),
            status='approved', earned_date=date(2026, 10, 12), payout_month=5, payout_year=2027,
        )
        # Nov 2026: 1 pending (2000) + 1 approved (2500) + 1 rejected (1000 - must be excluded)
        IncentiveEntry.objects.create(
            organization=self.org, branch=self.branch, source=src, student=_make_student(2),
            role_type='counsellor', role_label='Counsellor', recipient_user=self.counsellor,
            percentage=Decimal('20.00'), amount=Decimal('2000.00'),
            status='pending_approval', earned_date=date(2026, 11, 5), payout_month=5, payout_year=2027,
        )
        IncentiveEntry.objects.create(
            organization=self.org, branch=self.branch, source=src, student=_make_student(3),
            role_type='counsellor', role_label='Counsellor', recipient_user=self.counsellor,
            percentage=Decimal('25.00'), amount=Decimal('2500.00'),
            status='approved', earned_date=date(2026, 11, 20), payout_month=5, payout_year=2027,
        )
        IncentiveEntry.objects.create(
            organization=self.org, branch=self.branch, source=src, student=_make_student(4),
            role_type='counsellor', role_label='Counsellor', recipient_user=self.counsellor,
            percentage=Decimal('10.00'), amount=Decimal('1000.00'),
            status='rejected', earned_date=date(2026, 11, 22), payout_month=5, payout_year=2027,
        )

        resp = self.counsellor_client.get('/api/v1/payroll/my/')
        self.assertEqual(resp.status_code, 200)
        data = resp.data

        # Retention summary (per-month + total)
        self.assertEqual(data['retention_summary']['total_retention_deducted'], '5500.00')
        self.assertEqual(data['retention_summary']['balance_retention_amount'], '5500.00')
        self.assertEqual(len(data['retention_summary']['monthly_breakdown']), 2)
        self.assertEqual(data['retention_summary']['monthly_breakdown'][0]['month_label'], 'Nov 2026')
        self.assertEqual(data['retention_summary']['monthly_breakdown'][0]['retention_amount'], '3000.00')
        self.assertEqual(data['retention_summary']['monthly_breakdown'][1]['month_label'], 'Oct 2026')
        self.assertEqual(data['retention_summary']['monthly_breakdown'][1]['retention_amount'], '2500.00')

        # Incentive summary (per-month + total, rejected excluded)
        self.assertEqual(data['incentive_summary']['total_incentive_amount'], '7500.00')
        self.assertEqual(data['incentive_summary']['pending_approval_amount'], '2000.00')
        self.assertEqual(data['incentive_summary']['approved_amount'], '5500.00')
        self.assertEqual(data['incentive_summary']['unpaid_amount'], '7500.00')
        self.assertEqual(data['incentive_summary']['total_entries'], 3)
        self.assertEqual(len(data['incentive_summary']['monthly_breakdown']), 2)
        self.assertEqual(data['incentive_summary']['monthly_breakdown'][0]['month_label'], 'Nov 2026')
        self.assertEqual(data['incentive_summary']['monthly_breakdown'][0]['incentive_amount'], '4500.00')
        self.assertEqual(data['incentive_summary']['monthly_breakdown'][1]['month_label'], 'Oct 2026')
        self.assertEqual(data['incentive_summary']['monthly_breakdown'][1]['incentive_amount'], '3000.00')

        # Dedicated retention fields & earned_incentive_amount on individual payslips
        nov_slip = data['payslips'][0]
        self.assertEqual(nov_slip['retention_percentage'], '10.00')
        self.assertEqual(nov_slip['retention_deduction'], '3000.00')
        self.assertEqual(nov_slip['retention_note'], 'Retention (10.00%): -3000.00')
        self.assertEqual(nov_slip['earned_incentive_amount'], '4500.00')

        # Filter by month=11&year=2026
        nov_resp = self.counsellor_client.get('/api/v1/payroll/my/?month=11&year=2026')
        self.assertEqual(nov_resp.status_code, 200)
        self.assertEqual(nov_resp.data['retention_summary']['total_retention_deducted'], '3000.00')
        self.assertEqual(nov_resp.data['incentive_summary']['total_incentive_amount'], '4500.00')

    @patch('chat.notifications.send_system_notification')
    @patch('onboarding.notifications.send_new_admission_completed_notification')
    def test_incentive_triggers_only_after_full_institute_fee_paid_without_icsi(
        self, mock_adm_notif, mock_sys_notif
    ):
        """
        Verify incentive payout entries are ONLY created once the student has paid
        100% of their Institute Fee (excluding ICSI fees):
          1. Token/partial institute payment -> NO incentive entries created.
          2. Paying full ICSI fee while institute fee is still partial -> STILL NO entries.
          3. Manual calculate API before full institute payment -> 400 Bad Request.
          4. Paying remaining institute fee (with ICSI fee unpaid) -> entries auto-created!
          5. Paying ICSI fee later -> idempotent, no duplicates created.
        """
        self.admin_client.post('/api/v1/incentives/breakdowns/', {
            'year': timezone.localdate().year,
            'total_incentive_amount': '10000.00',
            'role_distributions': [
                {'role': 'counsellor', 'percentage': '40.00'},
                {'role': 'tele_caller', 'percentage': '20.00'},
            ],
        }, format='json')

        src = IncentiveSource.objects.create(
            organization=self.org, branch=self.branch,
            name='Full Fee Gate Source', source_type='social_media',
        )
        # Re-sync breakdown onto newly created source
        from incentives.models import IncentiveBreakdown
        from incentives.services import apply_breakdown_to_source
        apply_breakdown_to_source(IncentiveBreakdown.objects.first(), src)

        s_user = User.objects.create_user(
            username='IIPS_FEE_GATE_001', email='feegate@insight.test',
            password='password123', role='student', name='Fee Gate Student',
            phone='9876548801', organization=self.org, branch=self.branch, is_active=True,
        )
        adm = Admission.objects.create(
            branch=self.branch, first_name='FeeGate', surname='Student',
            father_name='Father', mother_name='Mother',
            dob=date(2007, 3, 10), gender='male', category='gen',
            email='feegate@insight.test', phone_student='9876548801',
            phone_father='9876548802', street='Road', city='Ahmedabad',
            state='Gujarat', pincode='380001', course='cseet',
            group_module='full', batch_attempt='june',
            qualification='pass_12', location='Ahmedabad',
            fee_structure=self.cseet_fs,
            icsi_fees_payment='through_institute',
            assigned_counsellor=self.counsellor,
            tele_caller=self.tele_caller,
            incentive_source=src,
            status='enrolled',
        )
        student = StudentService.create_from_admission(
            admission=adm, user=s_user, acting_user=self.super_admin
        )
        sf = StudentFee.objects.get(student=student)
        self.assertEqual(sf.total_amount, Decimal('50000.00'))
        self.assertEqual(sf.icsi_total_amount, Decimal('5000.00'))
        self.assertEqual(sf.icsi_status, 'pending')

        # 0. Before any payment -> 0 incentive entries
        self.assertEqual(IncentiveEntry.objects.filter(student=student).count(), 0)

        # 1. Token / partial institute payment (₹5,000 of ₹50,000) -> STILL 0 entries
        Payment.objects.create(
            student=student, admission=adm, student_fee=sf,
            amount=Decimal('5000.00'), fee_type='institute',
            payment_mode='online', status='verified', payment_date=timezone.localdate(),
        )
        sf.refresh_from_db()
        self.assertEqual(sf.status, 'partial')
        self.assertEqual(IncentiveEntry.objects.filter(student=student).count(), 0)

        # 2. Manual calculate endpoint rejects before full institute payment
        manual_resp = self.admin_client.post(f'/api/v1/incentives/calculate/{student.id}/', {})
        self.assertEqual(manual_resp.status_code, 400)

        # 3. Remaining institute payment (₹45,000 -> total ₹50,000 paid; ICSI ₹5,000 STILL UNPAID!)
        Payment.objects.create(
            student=student, admission=adm, student_fee=sf,
            amount=Decimal('45000.00'), fee_type='institute',
            payment_mode='online', status='verified', payment_date=timezone.localdate(),
        )
        sf.refresh_from_db()
        self.assertEqual(sf.status, 'paid')
        self.assertEqual(sf.icsi_status, 'pending')
        self.assertEqual(sf.icsi_amount_paid, Decimal('0.00'))

        # Incentives MUST now be automatically created!
        entries = {e.role_type: e for e in IncentiveEntry.objects.filter(student=student)}
        self.assertEqual(set(entries.keys()), {'counsellor', 'tele_caller'})
        self.assertEqual(entries['counsellor'].amount, Decimal('4000.00'))
        self.assertEqual(entries['tele_caller'].amount, Decimal('2000.00'))

        # 4. Paying ICSI fee later (₹5,000) must NOT duplicate incentive entries
        Payment.objects.create(
            student=student, admission=adm, student_fee=sf,
            amount=Decimal('5000.00'), fee_type='icsi',
            payment_mode='cash', status='verified', payment_date=timezone.localdate(),
        )
        sf.refresh_from_db()
        self.assertEqual(sf.icsi_status, 'paid')
        self.assertEqual(IncentiveEntry.objects.filter(student=student).count(), 2)

    def test_user_wise_monthly_retention_and_incentive_with_student_breakdown(self):
        """
        Verify GET /api/v1/incentives/user-retention-incentives/ returns:
          - 403 for non-manager staff
          - Grouped-by-user list with monthly retention + incentive amounts side-by-side
          - Per-month `student_incentives[]` AND per-user `student_incentive_breakdown[]`
          - Accurate user totals and overall grand totals (`summary`)
          - Filters (`?month=`, `?year=`, `?role=`, `?user_id=`)
        """
        from students.models import Student

        # Non-manager forbidden
        forb = self.counsellor_client.get('/api/v1/incentives/user-retention-incentives/')
        self.assertEqual(forb.status_code, 403)

        self.counsellor.salary_retention_percentage = Decimal('10.00')
        self.counsellor.save(update_fields=['salary_retention_percentage'])
        self.tele_caller.salary_retention_percentage = Decimal('15.00')
        self.tele_caller.save(update_fields=['salary_retention_percentage'])

        pr_oct = PayrollRun.objects.create(branch=self.branch, month=10, year=2026, status='disbursed')
        pr_nov = PayrollRun.objects.create(branch=self.branch, month=11, year=2026, status='draft')

        PaySlip.objects.create(
            payroll_run=pr_oct, user=self.counsellor,
            basic_salary=Decimal('30000.00'), retention_deduction=Decimal('3000.00'),
            net_salary=Decimal('27000.00'), is_disbursed=True,
        )
        PaySlip.objects.create(
            payroll_run=pr_nov, user=self.counsellor,
            basic_salary=Decimal('30000.00'), retention_deduction=Decimal('3000.00'),
            net_salary=Decimal('27000.00'), is_disbursed=False,
        )
        PaySlip.objects.create(
            payroll_run=pr_nov, user=self.tele_caller,
            basic_salary=Decimal('20000.00'), retention_deduction=Decimal('3000.00'),
            net_salary=Decimal('17000.00'), is_disbursed=False,
        )

        src = IncentiveSource.objects.create(
            organization=self.org, branch=self.branch,
            name='Annual Seminar', source_type='seminar_workshop',
            total_incentive_amount=Decimal('10000.00'),
        )

        def _mk_student(idx, first, last):
            su = User.objects.create_user(
                username=f'IIPS_GRP_STD_{idx:03d}', email=f'grp{idx}@insight.test',
                password='password123', role='student', name=f'{first} {last}',
                phone=f'98765910{idx:02d}', organization=self.org, branch=self.branch, is_active=True,
            )
            adm = Admission.objects.create(
                branch=self.branch, first_name=first, surname=last,
                father_name='Father', mother_name='Mother',
                dob=date(2007, 1, 1), gender='male', category='gen',
                email=f'grp{idx}@insight.test', phone_student=f'98765910{idx:02d}',
                phone_father=f'98765911{idx:02d}', street='Road', city='Ahmedabad',
                state='Gujarat', pincode='380001', course='cseet',
                group_module='full', batch_attempt='june',
                qualification='pass_12', location='Ahmedabad', status='enrolled',
            )
            return Student.objects.create(
                user=su, admission=adm, branch=self.branch,
                admission_number=f'ADM-GRP-{idx:03d}', first_name=first, surname=last,
                dob=date(2007, 1, 1), gender='male', category='gen',
                email=f'grp{idx}@insight.test', phone_student=f'98765910{idx:02d}',
                phone_father=f'98765911{idx:02d}', course='cseet',
            )

        st1 = _mk_student(1, 'Aarav', 'Mehta')
        st2 = _mk_student(2, 'Diya', 'Patel')

        # Counsellor earned ₹4000 on Aarav (Oct) + ₹3000 on Diya (Nov)
        IncentiveEntry.objects.create(
            organization=self.org, branch=self.branch, source=src, student=st1,
            role_type='counsellor', role_label='Counsellor', recipient_user=self.counsellor,
            total_incentive_amount=Decimal('10000.00'), distributable_amount=Decimal('10000.00'),
            percentage=Decimal('40.00'), amount=Decimal('4000.00'),
            status='approved', earned_date=date(2026, 10, 15), payout_month=7, payout_year=2027,
        )
        IncentiveEntry.objects.create(
            organization=self.org, branch=self.branch, source=src, student=st2,
            role_type='counsellor', role_label='Counsellor', recipient_user=self.counsellor,
            total_incentive_amount=Decimal('10000.00'), distributable_amount=Decimal('10000.00'),
            percentage=Decimal('30.00'), amount=Decimal('3000.00'),
            status='pending_approval', earned_date=date(2026, 11, 10), payout_month=7, payout_year=2027,
        )
        # Tele Caller earned ₹1500 on Diya (Nov)
        IncentiveEntry.objects.create(
            organization=self.org, branch=self.branch, source=src, student=st2,
            role_type='tele_caller', role_label='Tele Caller', recipient_user=self.tele_caller,
            total_incentive_amount=Decimal('10000.00'), distributable_amount=Decimal('10000.00'),
            percentage=Decimal('15.00'), amount=Decimal('1500.00'),
            status='approved', earned_date=date(2026, 11, 10), payout_month=7, payout_year=2027,
        )

        # 1. List API: returns ALL active staff users with their totals (lightweight — no nested breakdowns)
        resp = self.admin_client.get('/api/v1/incentives/user-retention-incentives/')
        self.assertEqual(resp.status_code, 200)
        # All 5 active staff users from setUp (super_admin, tele_caller, counsellor, sales_person, front_desk)
        self.assertEqual(resp.data['count'], 5)

        # Grand summary
        self.assertEqual(resp.data['summary']['total_retention_deducted'], '9000.00')
        self.assertEqual(resp.data['summary']['total_incentive_amount'], '8500.00')
        self.assertEqual(resp.data['summary']['combined_pending_total'], '17500.00')

        by_uid = {row['user_id']: row for row in resp.data['data']}
        c_row = by_uid[str(self.counsellor.id)]
        t_row = by_uid[str(self.tele_caller.id)]
        f_row = by_uid[str(self.front_desk.id)]

        self.assertEqual(c_row['total_retention_deducted'], '6000.00')
        self.assertEqual(c_row['total_incentive_amount'], '7000.00')
        self.assertEqual(c_row['incentive_entries_count'], 2)
        self.assertNotIn('monthly_breakdown', c_row)
        self.assertNotIn('student_incentive_breakdown', c_row)

        self.assertEqual(t_row['total_retention_deducted'], '3000.00')
        self.assertEqual(t_row['total_incentive_amount'], '1500.00')

        # Active staff with 0 retention & 0 incentive still appears in the list with 0.00 totals
        self.assertEqual(f_row['total_retention_deducted'], '0.00')
        self.assertEqual(f_row['total_incentive_amount'], '0.00')

        # Filter list by role=tele_caller & month=11&year=2026
        f_resp = self.admin_client.get('/api/v1/incentives/user-retention-incentives/?role=tele_caller&month=11&year=2026')
        self.assertEqual(f_resp.status_code, 200)
        self.assertEqual(f_resp.data['count'], 1)
        self.assertEqual(f_resp.data['data'][0]['user_id'], str(self.tele_caller.id))
        self.assertEqual(f_resp.data['data'][0]['total_incentive_amount'], '1500.00')

        # 2. Detail API by user_id: returns monthly_breakdown + student_incentive_breakdown
        det_resp = self.admin_client.get(f'/api/v1/incentives/user-retention-incentives/{self.counsellor.id}/')
        self.assertEqual(det_resp.status_code, 200)
        c_det = det_resp.data['data']
        self.assertEqual(c_det['total_retention_deducted'], '6000.00')
        self.assertEqual(c_det['total_incentive_amount'], '7000.00')
        self.assertEqual(len(c_det['monthly_breakdown']), 2)
        self.assertEqual(c_det['monthly_breakdown'][0]['month_label'], 'Nov 2026')
        self.assertEqual(c_det['monthly_breakdown'][0]['retention_amount'], '3000.00')
        self.assertEqual(c_det['monthly_breakdown'][0]['incentive_amount'], '3000.00')
        self.assertEqual(len(c_det['monthly_breakdown'][0]['student_incentives']), 1)
        self.assertEqual(c_det['monthly_breakdown'][0]['student_incentives'][0]['student_name'], 'Diya Patel')
        self.assertEqual(c_det['monthly_breakdown'][1]['month_label'], 'Oct 2026')
        self.assertEqual(c_det['monthly_breakdown'][1]['student_incentives'][0]['student_name'], 'Aarav Mehta')
        self.assertEqual(
            [s['student_name'] for s in c_det['student_incentive_breakdown']],
            ['Diya Patel', 'Aarav Mehta'],
        )

        # Detail API filtered by month=11&year=2026
        det_nov = self.admin_client.get(f'/api/v1/incentives/user-retention-incentives/{self.counsellor.id}/?month=11&year=2026')
        self.assertEqual(det_nov.status_code, 200)
        self.assertEqual(len(det_nov.data['data']['monthly_breakdown']), 1)
        self.assertEqual(det_nov.data['data']['total_retention_deducted'], '3000.00')
        self.assertEqual(det_nov.data['data']['total_incentive_amount'], '3000.00')

        # Detail API for non-manager -> 403
        det_forb = self.counsellor_client.get(f'/api/v1/incentives/user-retention-incentives/{self.counsellor.id}/')
        self.assertEqual(det_forb.status_code, 403)

    @patch('chat.notifications.send_system_notification')
    @patch('onboarding.notifications.send_new_admission_completed_notification')
    def test_seminar_taken_by_and_reference_by_distribution_and_excel(
        self, mock_adm_notif, mock_sys_notif
    ):
        """
        Verify seminar_taken_by and seminar_reference_by on School (API + Excel by name)
        and in IncentiveBreakdown / IncentiveSource role_distributions.
        """
        # 1. Reject student user as seminar_taken_by
        bad_resp = self.admin_client.post('/api/v1/incentives/schools/', {
            'name': 'Bad User School',
            'seminar_taken_by': str(self.student_user.id),
        }, format='json')
        self.assertEqual(bad_resp.status_code, 400)

        # 2. Excel upload resolving seminar_taken_by & seminar_reference_by by person name
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Schools'
        ws.append([
            'name', 'city', 'seminar_taken_by', 'seminar_reference_by',
            'commission_slab_1_to_5',
        ])
        ws.append(['Nirvana High', 'Ahmedabad', 'Karan Sales', 'Riya Tele', 2000])
        ws.append(['Unknown Staff School', 'Ahmedabad', 'Nobody Exists', '', 2000])
        buf = io.BytesIO()
        wb.save(buf)
        xl_file = SimpleUploadedFile('sem_staff.xlsx', buf.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        up_resp = self.admin_client.post('/api/v1/incentives/schools/excel-upload/', {'file': xl_file}, format='multipart')
        self.assertEqual(up_resp.status_code, 201)
        self.assertEqual(up_resp.data['data']['created_count'], 1)
        self.assertEqual(up_resp.data['data']['error_count'], 1)

        nirvana = School.objects.get(name='Nirvana High')
        self.assertEqual(nirvana.seminar_taken_by_id, self.sales_person.id)
        self.assertEqual(nirvana.seminar_reference_by_id, self.tele_caller.id)

        # 3. Create Yearly Breakdown including seminar_taken_by (25%) & seminar_reference_by (15%)
        bd_resp = self.admin_client.post('/api/v1/incentives/breakdowns/', {
            'year': timezone.localdate().year,
            'total_incentive_amount': '10000.00',
            'role_distributions': [
                {'role': 'counsellor', 'percentage': '30.00'},
                {'role': 'seminar_taken_by', 'percentage': '25.00'},
                {'role': 'seminar_reference_by', 'percentage': '15.00'},
            ],
        }, format='json')
        self.assertEqual(bd_resp.status_code, 201)

        sem_src = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Nirvana Seminar',
            'source_type': 'seminar_workshop',
            'branch': str(self.branch.id),
        }, format='json')
        self.assertEqual(sem_src.status_code, 201)
        seminar_source = IncentiveSource.objects.get(id=sem_src.data['data']['id'])

        # 4. Enroll student from Nirvana High + pay full institute fee (₹10,000 - ₹2,000 = ₹8,000 distributable)
        su = User.objects.create_user(
            username='IIPS_SEM_REF_001', email='semref1@insight.test',
            password='password123', role='student', name='Sem Student',
            phone='9876549901', organization=self.org, branch=self.branch, is_active=True,
        )
        adm = Admission.objects.create(
            branch=self.branch, first_name='Sem', surname='Student',
            father_name='Father', mother_name='Mother',
            dob=date(2007, 1, 1), gender='male', category='gen',
            email='semref1@insight.test', phone_student='9876549901',
            phone_father='9876549902', street='Road', city='Ahmedabad',
            state='Gujarat', pincode='380001', course='cseet',
            group_module='full', batch_attempt='june',
            qualification='pass_12', location='Ahmedabad',
            assigned_counsellor=self.counsellor,
            incentive_source=seminar_source,
            school=nirvana,
            status='enrolled',
        )
        student = StudentService.create_from_admission(admission=adm, user=su, acting_user=self.super_admin)
        self._pay_full_institute_fee(student)

        entries = {e.role_type: e for e in IncentiveEntry.objects.filter(student=student)}
        self.assertEqual(set(entries.keys()), {'school', 'counsellor', 'seminar_taken_by', 'seminar_reference_by'})
        self.assertEqual(entries['school'].amount, Decimal('2000.00'))
        self.assertEqual(entries['counsellor'].recipient_user_id, self.counsellor.id)
        self.assertEqual(entries['counsellor'].amount, Decimal('2400.00'))            # 30% of 8000
        self.assertEqual(entries['seminar_taken_by'].recipient_user_id, self.sales_person.id)
        self.assertEqual(entries['seminar_taken_by'].role_label, 'Seminar Taken By')
        self.assertEqual(entries['seminar_taken_by'].amount, Decimal('2000.00'))      # 25% of 8000
        self.assertEqual(entries['seminar_reference_by'].recipient_user_id, self.tele_caller.id)
        self.assertEqual(entries['seminar_reference_by'].role_label, 'Seminar Reference By')
        self.assertEqual(entries['seminar_reference_by'].amount, Decimal('1200.00'))  # 15% of 8000

        # 5. Non-school source skips seminar_taken_by & seminar_reference_by cleanly
        sm_resp = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Instagram Non-School',
            'source_type': 'social_media',
            'branch': str(self.branch.id),
        }, format='json')
        sm_source = IncentiveSource.objects.get(id=sm_resp.data['data']['id'])
        su2 = User.objects.create_user(
            username='IIPS_SEM_REF_002', email='semref2@insight.test',
            password='password123', role='student', name='Social Student',
            phone='9876549911', organization=self.org, branch=self.branch, is_active=True,
        )
        adm2 = Admission.objects.create(
            branch=self.branch, first_name='Social', surname='Student',
            father_name='Father', mother_name='Mother',
            dob=date(2007, 1, 1), gender='male', category='gen',
            email='semref2@insight.test', phone_student='9876549911',
            phone_father='9876549912', street='Road', city='Ahmedabad',
            state='Gujarat', pincode='380001', course='cseet',
            group_module='full', batch_attempt='june',
            qualification='pass_12', location='Ahmedabad',
            assigned_counsellor=self.counsellor,
            incentive_source=sm_source,
            status='enrolled',
        )
        student2 = StudentService.create_from_admission(admission=adm2, user=su2, acting_user=self.super_admin)
        self._pay_full_institute_fee(student2)
        entries2 = {e.role_type: e for e in IncentiveEntry.objects.filter(student=student2)}
        self.assertEqual(set(entries2.keys()), {'counsellor'})
        self.assertEqual(entries2['counsellor'].amount, Decimal('3000.00'))           # 30% of 10000

    @patch('chat.notifications.send_system_notification')
    @patch('onboarding.notifications.send_new_admission_completed_notification')
    @patch('leads.utils.LeadService.send_contact_form_brochure_whatsapp')
    @patch('leads.utils.LeadService.send_contact_form_video_whatsapp')
    def test_fixed_lead_excel_upload_enroll_full_fee_and_school_matched_incentive(
        self, mock_video, mock_brochure, mock_adm_notif, mock_sys_notif
    ):
        """
        End-to-end verification of the fixed 13-column Seminar Lead Excel template:
          1. Download template -> verify exact 13 headers.
          2. Reject unknown/invalid columns (strict fixed format).
          3. Upload fixed Excel sheet with SCHOOL/INSTITUTE, SEMINAR TAKEN BY,
             SEMINAR REF BY, GSEB/CBSE, MEDIUM, 10TH, 12TH.
          4. Convert lead -> enroll student -> pay full Institute Fee (without ICSI).
          5. Verify School is matched, Priority 2 (80-90%) bonus is applied on tiered
             commission, and counsellor + seminar_taken_by + seminar_reference_by
             all receive exact incentive entries!
        """
        from leads.utils import LeadService

        # 1. Verify downloadable fixed 13-column template
        tpl = self.sales_client.get('/api/v1/incentives/leads/excel-template/')
        self.assertEqual(tpl.status_code, 200)
        wb_tpl = openpyxl.load_workbook(io.BytesIO(tpl.content))
        self.assertIn('Leads', wb_tpl.sheetnames)
        self.assertIn('Instructions', wb_tpl.sheetnames)
        tpl_headers = [c.value for c in wb_tpl['Leads'][1]]
        self.assertEqual(
            tpl_headers,
            [
                'SR NO', 'NAME', 'SCHOOL/INSTITUTE', 'DATE',
                'SEMINAR TAKEN BY', 'SEMINAR REF BY',
                'STD', 'GSEB/CBSE', 'MEDIUM', 'STUDENT NO.', 'PARENT NO', '10TH', '12TH',
            ],
        )

        # 2. Reject file with invalid column header
        wb_bad = openpyxl.Workbook()
        ws_bad = wb_bad.active
        ws_bad.append(['WRONG HEADER', 'STUDENT NO.'])
        ws_bad.append(['Test', '9876543210'])
        buf_bad = io.BytesIO()
        wb_bad.save(buf_bad)
        bad_file = SimpleUploadedFile('bad_leads.xlsx', buf_bad.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        bad_resp = self.sales_client.post('/api/v1/incentives/leads/excel-upload/', {'file': bad_file}, format='multipart')
        self.assertEqual(bad_resp.status_code, 400)
        self.assertIn('expected_columns', bad_resp.data)

        # 3. Configure Yearly Breakdown + Seminar Source + School
        self.admin_client.post('/api/v1/incentives/breakdowns/', {
            'year': timezone.localdate().year,
            'total_incentive_amount': '10000.00',
            'role_distributions': [
                {'role': 'counsellor', 'percentage': '40.00'},
                {'role': 'seminar_taken_by', 'percentage': '30.00'},
                {'role': 'seminar_reference_by', 'percentage': '20.00'},
            ],
        }, format='json')

        self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'School Career Seminar',
            'source_type': 'seminar_workshop',
            'branch': str(self.branch.id),
        }, format='json')

        # Upload Excel BEFORE School is added to prove late school matching also works!
        wb_ok = openpyxl.Workbook()
        ws_ok = wb_ok.active
        ws_ok.title = 'Leads'
        ws_ok.append([
            'SR\nNO', 'NAME', 'SCHOOL/INSTITUTE', 'DATE',
            'SEMINAR\nTAKEN BY', 'SEMINAR REF BY',
            'STD', 'GSEB/CBSE', 'MEDIUM', 'STUDENT NO.', 'PARENT NO', '10TH', '12TH',
        ])
        ws_ok.append([
            1, 'Vihaan Trivedi', 'Saint Pauls School', '2026-12-20',
            'Karan Sales', 'Riya Tele', '12th', 'CBSE', 'English',
            '9876511101', '9876511102', '86%', '85%',
        ])
        buf_ok = io.BytesIO()
        wb_ok.save(buf_ok)
        ok_file = SimpleUploadedFile('seminar_leads.xlsx', buf_ok.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        up = self.sales_client.post('/api/v1/incentives/leads/excel-upload/', {'file': ok_file}, format='multipart')
        self.assertEqual(up.status_code, 201)
        self.assertEqual(up.data['data']['created_count'], 1)

        lead = Lead.objects.get(phone_student='9876511101')
        lead.assigned_to = self.counsellor
        lead.counsellor = self.counsellor
        lead.save(update_fields=['assigned_to', 'counsellor'])

        # Now add 'Saint Pauls School' in School Master with tiered slab 3000 + Priority 2 (80-90%) = +10% -> 3300
        School.objects.create(
            organization=self.org, branch=self.branch,
            name='Saint Pauls School',
            payout_to='agent', agent_name='Mahesh Agent', agent_contact='9898776655',
            commission_slab_1_to_5=Decimal('3000.00'),
            bonus_pct_twelfth_90_plus=Decimal('20.00'),
            bonus_pct_twelfth_80_to_90=Decimal('10.00'),
            bonus_pct_cbse=Decimal('15.00'),
        )

        # 4. Convert Lead -> Admission -> Enroll Student -> Pay Full Institute Fee (without ICSI)
        with patch('core.sender.send_email'), patch('chat.notifications.send_whatsapp_with_fallback'):
            adm = LeadService.auto_create_admission_for_lead(lead, changed_by=self.counsellor)
        adm.dob = date(2007, 5, 1)
        adm.status = 'enrolled'
        adm.save(update_fields=['dob', 'status'])

        su = User.objects.create_user(
            username='IIPS_XL_E2E_001', email='vihaan@insight.test',
            password='password123', role='student', name='Vihaan Trivedi',
            phone='9876511101', organization=self.org, branch=self.branch, is_active=True,
        )
        student = StudentService.create_from_admission(admission=adm, user=su, acting_user=self.super_admin)

        # Before full institute fee payment -> 0 incentive entries
        self.assertEqual(IncentiveEntry.objects.filter(student=student).count(), 0)

        # Pay 100% Institute Fee (leaving ICSI unpaid) -> auto-matches School & distributes!
        self._pay_full_institute_fee(student)

        entries = {e.role_type: e for e in IncentiveEntry.objects.filter(student=student)}
        self.assertEqual(set(entries.keys()), {'agent', 'counsellor', 'seminar_taken_by', 'seminar_reference_by'})
        # Commission = 3000 + 10% (80-90% Priority 2 wins over CBSE!) = 3300 -> distributable = 6700
        self.assertEqual(entries['agent'].commission_bonus_rule, 'twelfth_80_to_90')
        self.assertEqual(entries['agent'].amount, Decimal('3300.00'))
        self.assertEqual(entries['agent'].agent_name, 'Mahesh Agent')
        self.assertEqual(entries['counsellor'].recipient_user_id, self.counsellor.id)
        self.assertEqual(entries['counsellor'].amount, Decimal('2680.00'))            # 40% of 6700
        self.assertEqual(entries['seminar_taken_by'].recipient_user_id, self.sales_person.id)
        self.assertEqual(entries['seminar_taken_by'].amount, Decimal('2010.00'))      # 30% of 6700
        self.assertEqual(entries['seminar_reference_by'].recipient_user_id, self.tele_caller.id)
        self.assertEqual(entries['seminar_reference_by'].amount, Decimal('1340.00'))  # 20% of 6700
