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
from branch.models import Branch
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

        # 2. Social Media source -> requires_school auto-False, school_percentage > 0 rejected
        resp_bad = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Instagram Ads',
            'source_type': 'social_media',
            'requires_school': True,  # forced to False by server
            'total_incentive_amount': '1000.00',
            'school_percentage': '10.00',
            'counsellor_percentage': '50.00',
        })
        self.assertEqual(resp_bad.status_code, 400)

        resp_sm = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Instagram Ads',
            'source_type': 'social_media',
            'total_incentive_amount': '1000.00',
            'tele_caller_percentage': '30.00',
            'counsellor_percentage': '50.00',
            'front_desk_percentage': '20.00',
        })
        self.assertEqual(resp_sm.status_code, 201)
        self.assertFalse(resp_sm.data['data']['requires_school'])
        self.assertEqual(Decimal(resp_sm.data['data']['total_percentage']), Decimal('100.00'))

        # 3. Seminar / Workshop source -> static school_percentage + dynamic role_distributions with commission deduction
        resp_sem = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'DPS Career Seminar 2026',
            'source_type': 'seminar_workshop',
            'school': school_id,
            'total_incentive_amount': '10000.00',
            'commission_amount': '4000.00',
            'school_percentage': '20.00',
            'role_distributions': [
                {'role': 'tele_caller', 'percentage': '15.00'},
                {'role': 'counsellor', 'percentage': '25.00'},
                {'role': 'sales_executive', 'percentage': '20.00'},
                {'role': 'branch_manager', 'percentage': '10.00'},
                {'role': 'front_desk', 'percentage': '10.00'},
            ],
        }, format='json')
        self.assertEqual(resp_sem.status_code, 201)
        self.assertTrue(resp_sem.data['data']['requires_school'])
        self.assertEqual(Decimal(resp_sem.data['data']['commission_amount']), Decimal('4000.00'))
        self.assertEqual(Decimal(resp_sem.data['data']['distributable_incentive_amount']), Decimal('6000.00'))
        self.assertEqual(Decimal(resp_sem.data['data']['total_percentage']), Decimal('100.00'))
        self.assertEqual(len(resp_sem.data['data']['role_distributions']), 5)

        # 3a. Reject 'school' or 'student' inside role_distributions (school is static)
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

        # 3b. Reject commission_amount > total_incentive_amount
        resp_bad_comm = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Bad Commission Source',
            'source_type': 'google_ads',
            'total_incentive_amount': '5000.00',
            'commission_amount': '6000.00',
            'role_distributions': [{'role': 'counsellor', 'percentage': '100.00'}],
        }, format='json')
        self.assertEqual(resp_bad_comm.status_code, 400)

        # 3c. Reject static school_percentage + dynamic role_distributions > 100%
        resp_over_dyn = self.admin_client.post('/api/v1/incentives/sources/', {
            'name': 'Over 100 Dynamic',
            'source_type': 'seminar_workshop',
            'total_incentive_amount': '10000.00',
            'school_percentage': '30.00',
            'role_distributions': [
                {'role': 'counsellor', 'percentage': '50.00'},
                {'role': 'branch_manager', 'percentage': '30.00'},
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
            school_percentage=Decimal('20.00'),
            tele_caller_percentage=Decimal('20.00'),
            counsellor_percentage=Decimal('20.00'),
            sales_person_percentage=Decimal('30.00'),
            front_desk_percentage=Decimal('10.00'),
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

        # Sales Excel Upload -> creates leads with mapped source & school
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(['first_name', 'surname', 'phone_student', 'email', 'course', 'source_name', 'school_name'])
        ws.append(['Meera', 'Shah', '9876500002', 'meera@test.com', 'cseet', 'General School Seminar', 'St. Xavier High School'])
        ws.append(['Kabir', 'Joshi', '9876500003', 'kabir@test.com', 'cseet', 'General School Seminar', 'Custom Valley School'])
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
        self.assertEqual(lead1.school_id, school.id)
        self.assertEqual(lead1.sales_person_id, self.sales_person.id)

        lead2 = Lead.objects.get(phone_student='9876500003')
        self.assertIsNone(lead2.school)
        self.assertEqual(lead2.school_name_manual, 'Custom Valley School')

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
            school_percentage=Decimal('20.00'),        # Static School: 20% of 6000 = ₹1200
        )
        # Dynamic staff roles selected from User.ROLE_CHOICES (sum = 80% + 20% school = 100%)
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

        # Stage 3 & 4: Enroll student -> auto-triggers Incentive Calculation Engine
        student = StudentService.create_from_admission(
            admission=admission, user=self.student_user, acting_user=self.super_admin
        )
        # Backdate earned_date to Oct 2025 so July-2025 joiners complete 12-month cycle in July 2026
        IncentiveEntry.objects.filter(student=student).update(earned_date=date(2025, 10, 15))

        entries = {e.role_type: e for e in IncentiveEntry.objects.filter(student=student)}
        self.assertEqual(len(entries), 6)
        self.assertEqual(entries['school'].amount, Decimal('1200.00'))
        self.assertEqual(entries['school'].total_incentive_amount, Decimal('10000.00'))
        self.assertEqual(entries['school'].commission_amount, Decimal('4000.00'))
        self.assertEqual(entries['school'].distributable_amount, Decimal('6000.00'))
        self.assertEqual(entries['school'].school_id, school.id)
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

        # Stage 5: Super Admin approves Counsellor, Tele Caller, School; rejects Front Desk
        # Mock localdate to Jan 2026 so July 2026 cycle is still in the future (status='approved')
        with patch('django.utils.timezone.localdate', return_value=date(2026, 1, 15)):
            r_app = self.admin_client.post(f"/api/v1/incentives/entries/{entries['counsellor'].id}/approve/", {})
            self.assertEqual(r_app.status_code, 200)
            self.assertEqual(r_app.data['data']['status'], 'approved')
            self.assertEqual(r_app.data['data']['payout_month'], 7)
            self.assertEqual(r_app.data['data']['payout_year'], 2026)

            r_app_sch = self.admin_client.post(f"/api/v1/incentives/entries/{entries['school'].id}/approve/", {})
            self.assertEqual(r_app_sch.status_code, 200)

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

        # School Payout Ledger & Mark Paid
        ledger_resp = self.admin_client.get('/api/v1/incentives/school-payouts/')
        self.assertEqual(ledger_resp.status_code, 200)
        self.assertEqual(len(ledger_resp.data['data']['schools_summary']), 1)

        mark_paid_resp = self.admin_client.post(
            f"/api/v1/incentives/school-payouts/{entries['school'].id}/mark-paid/",
            {'payment_reference': 'NEFT-DPS-202607'},
        )
        self.assertEqual(mark_paid_resp.status_code, 200)
        self.assertEqual(mark_paid_resp.data['data']['status'], 'paid')
        self.assertEqual(mark_paid_resp.data['data']['payment_reference'], 'NEFT-DPS-202607')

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
            school_percentage=Decimal('20.00'),    # ₹1200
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

        entries = {e.role_type: e for e in IncentiveEntry.objects.filter(student=student)}
        self.assertEqual(set(entries.keys()), {'school', 'counsellor'})
        self.assertEqual(entries['school'].amount, Decimal('1200.00'))
        self.assertEqual(entries['counsellor'].amount, Decimal('1800.00'))
        self.assertEqual(entries['counsellor'].recipient_user_id, self.counsellor.id)
