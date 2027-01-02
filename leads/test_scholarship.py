from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from auth_user.models import Organization, User
from branch.models import Branch
from fees.models import FeeStructure, StudentFee
from fees.services import create_student_fee
from leads.models import Lead, LeadScholarship
from leads.views import (
    LeadDetailView,
    LeadScholarshipApproveView,
    LeadScholarshipDetailView,
    LeadScholarshipListView,
    LeadScholarshipRejectView,
    LeadStatusUpdateView,
    ScholarshipCriteriaListView,
)
from onboarding.models import Admission
from onboarding.serializers import AdmissionDetailSerializer
from students.models import Student


class LeadScholarshipWorkflowTests(TestCase):
    def setUp(self):
        for target in (
            'core.sender.send_email',
            'chat.notifications.send_system_notification',
            'chat.notifications.send_whatsapp_with_fallback',
            'chat.notifications.mark_approval_notification_as_read',
        ):
            p = patch(target)
            p.start()
            self.addCleanup(p.stop)

        self.factory = APIRequestFactory()
        self.org = Organization.objects.create(name='Insight Test Org')
        self.branch = Branch.objects.create(
            name='Ahmedabad Main',
            city='Ahmedabad',
            organization=self.org,
        )
        self.counsellor = User.objects.create_user(
            username='counsellor1',
            email='counsellor1@example.com',
            name='Test Counsellor',
            password='password123',
            role='counsellor',
            organization=self.org,
        )
        self.super_admin = User.objects.create_user(
            username='superadmin1',
            email='superadmin1@example.com',
            name='Super Admin',
            password='password123',
            role='super_admin',
            organization=self.org,
        )
        self.fee_structure = FeeStructure.objects.create(
            name='CSEET_TEST_50K',
            total_amount=Decimal('50000.00'),
            institute_fees_all_modules=Decimal('50000.00'),
            token_amount=Decimal('5000.00'),
            icsi_registration_fees=Decimal('1500.00'),
            icsi_exam_fees=Decimal('500.00'),
            is_active=True,
        )
        self.lead = Lead.objects.create(
            branch=self.branch,
            form_type='contact',
            first_name='Aarav',
            surname='Shah',
            email='aarav@example.com',
            phone_student='9876543210',
            course='cseet',
            group_module='full',
            batch_attempt='june',
            consent=True,
            assigned_to=self.counsellor,
            counsellor=self.counsellor,
        )

    def _patch_lead_status(self, lead_id, payload, user=None):
        req = self.factory.patch(f'/api/v1/leads/{lead_id}/status/', payload, format='json')
        force_authenticate(req, user=user or self.counsellor)
        return LeadStatusUpdateView.as_view()(req, lead_id=lead_id)

    def test_criteria_list_endpoint_returns_all_five_criteria(self):
        req = self.factory.get('/api/v1/leads/scholarships/criteria/')
        force_authenticate(req, user=self.counsellor)
        res = ScholarshipCriteriaListView.as_view()(req)

        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.data['success'])
        self.assertEqual(res.data['max_selectable'], 2)
        values = [item['value'] for item in res.data['data']]
        self.assertEqual(
            values,
            [
                '90_and_above',
                '85_and_above',
                'twelfth_tutor_reference',
                'student_reference',
                'cash_discount',
            ],
        )
        req_map = {item['value']: item['requires_student_name'] for item in res.data['data']}
        self.assertTrue(req_map['student_reference'])
        self.assertFalse(req_map['90_and_above'])
        self.assertFalse(req_map['cash_discount'])

    @patch('core.utils.notify_users_by_role')
    @patch('leads.utils.LeadService.send_feedback_whatsapp_once')
    def test_convert_lead_with_two_scholarships_pending_then_super_admin_approves_and_deducts_fees(
        self, _mock_fb, mock_notify
    ):
        # 1. Counsellor converts lead with note + 2 scholarship criteria (using display label & canonical key)
        res = self._patch_lead_status(
            self.lead.id,
            {
                'stage': 'converted',
                'note': 'Meritorious student with cash discount',
                'scholarship_1_criteria': '90% & Above',
                'scholarship_1_amount': '5000',
                'scholarship_2_criteria': 'cash_discount',
                'scholarship_2_amount': '2000',
            },
        )
        self.assertEqual(res.status_code, 200, res.data)
        self.assertTrue(res.data['success'])
        sch_data = res.data['data']['scholarship']
        self.assertEqual(sch_data['status'], 'pending')
        self.assertEqual(sch_data['scholarship_1_criteria'], '90_and_above')
        self.assertEqual(sch_data['scholarship_1_amount'], '5000.00')
        self.assertEqual(sch_data['scholarship_2_criteria'], 'cash_discount')
        self.assertEqual(sch_data['scholarship_2_amount'], '2000.00')
        self.assertEqual(sch_data['total_scholarship_amount'], '7000.00')
        self.assertEqual(sch_data['applied_scholarship_amount'], '0.00')
        scholarship_notify_calls = [
            c for c in mock_notify.call_args_list
            if (c.kwargs.get('metadata') or {}).get('type') == 'scholarship_approval_pending'
        ]
        self.assertEqual(len(scholarship_notify_calls), 1)
        self.assertEqual(scholarship_notify_calls[0].kwargs.get('roles'), ['super_admin'])

        # Lead detail also exposes scholarship summary
        detail_req = self.factory.get(f'/api/v1/leads/{self.lead.id}/')
        force_authenticate(detail_req, user=self.counsellor)
        detail_res = LeadDetailView.as_view()(detail_req, lead_id=self.lead.id)
        self.assertEqual(detail_res.status_code, 200)
        self.assertEqual(detail_res.data['data']['scholarship']['total_scholarship_amount'], '7000.00')
        self.assertEqual(detail_res.data['data']['approved_scholarship_amount'], '0.00')

        # 2. Student completes admission form while scholarship is still pending
        admission = Admission.objects.get(lead=self.lead)
        admission.fee_structure = self.fee_structure
        admission.payment_type = 'full_payment'
        admission.icsi_fees_payment = 'pay_through_institute'
        admission.category = 'gen'
        admission.save()

        # Before Super Admin approval: scholarship is NOT deducted yet
        self.assertEqual(admission.original_total_fees, Decimal('50000.00'))
        self.assertEqual(admission.scholarship_amount, Decimal('0.00'))
        self.assertEqual(admission.total_fees, Decimal('50000.00'))
        self.assertEqual(admission.get_effective_payment_amount(), Decimal('50000.00'))
        pending_bd = admission.fee_breakdown
        self.assertEqual(pending_bd['institute_fees'], '50000.00')
        self.assertEqual(pending_bd['scholarship_status'], 'pending')
        self.assertFalse(pending_bd['scholarship_applied'])
        self.assertEqual(pending_bd['requested_scholarship_amount'], '7000.00')
        self.assertEqual(pending_bd['scholarship_amount'], '0.00')
        self.assertEqual(pending_bd['net_institute_fees'], '50000.00')
        self.assertEqual(pending_bd['icsi_fees_total'], '2000.00')

        # 3. Counsellor CANNOT approve their own scholarship request
        sch = LeadScholarship.objects.get(lead=self.lead)
        unauth_req = self.factory.post(f'/api/v1/leads/scholarships/{sch.id}/approve/', {}, format='json')
        force_authenticate(unauth_req, user=self.counsellor)
        unauth_res = LeadScholarshipApproveView.as_view()(unauth_req, pk=sch.id)
        self.assertEqual(unauth_res.status_code, 403)

        # 4. Super Admin lists pending scholarships and approves (adjusting amount 2 to 3000 -> total 8000)
        list_req = self.factory.get('/api/v1/leads/scholarships/?status=pending')
        force_authenticate(list_req, user=self.super_admin)
        list_res = LeadScholarshipListView.as_view()(list_req)
        self.assertEqual(list_res.status_code, 200)
        self.assertEqual(list_res.data['summary']['pending'], 1)

        with patch('leads.views.send_system_notification'):
            approve_req = self.factory.post(
                f'/api/v1/leads/scholarships/{sch.id}/approve/',
                {
                    'scholarship_2_amount': '3000',
                    'review_note': 'Approved with enhanced cash discount',
                },
                format='json',
            )
            force_authenticate(approve_req, user=self.super_admin)
            approve_res = LeadScholarshipApproveView.as_view()(approve_req, pk=sch.id)

        self.assertEqual(approve_res.status_code, 200, approve_res.data)
        self.assertEqual(approve_res.data['data']['status'], 'approved')
        self.assertEqual(approve_res.data['data']['total_scholarship_amount'], '8000.00')
        self.assertEqual(approve_res.data['data']['applied_scholarship_amount'], '8000.00')
        self.assertEqual(approve_res.data['data']['review_note'], 'Approved with enhanced cash discount')

        # 5. Admission fee breakdown & payable amount immediately reflect approved scholarship
        admission.refresh_from_db()
        self.assertEqual(admission.original_total_fees, Decimal('50000.00'))
        self.assertEqual(admission.scholarship_amount, Decimal('8000.00'))
        self.assertEqual(admission.total_fees, Decimal('42000.00'))
        self.assertEqual(admission.payment_amount, Decimal('42000.00'))
        self.assertEqual(admission.get_effective_payment_amount(), Decimal('42000.00'))
        self.assertEqual(admission.icsi_fees_total, Decimal('2000.00'))

        approved_bd = admission.fee_breakdown
        self.assertEqual(approved_bd['institute_fees'], '50000.00')
        self.assertTrue(approved_bd['scholarship_applied'])
        self.assertEqual(approved_bd['scholarship_amount'], '8000.00')
        self.assertEqual(approved_bd['net_institute_fees'], '42000.00')
        self.assertEqual(approved_bd['icsi_fees_total'], '2000.00')
        self.assertEqual(approved_bd['total_payable_fees'], '44000.00')
        self.assertEqual(len(approved_bd['scholarship_items']), 2)

        # Serialized admission detail contains fee_breakdown & scholarship
        adm_serialized = AdmissionDetailSerializer(admission).data
        self.assertEqual(adm_serialized['original_total_fees'], '50000.00')
        self.assertEqual(adm_serialized['scholarship_amount'], '8000.00')
        self.assertEqual(adm_serialized['total_fees'], '42000.00')
        self.assertEqual(adm_serialized['fee_breakdown']['scholarship_amount'], '8000.00')

        # Token payment keeps token_amount (5000) unchanged; remaining fees = 42000 - 5000 = 37000
        admission.payment_type = 'token'
        admission.save(update_fields=['payment_type'])
        self.assertEqual(admission.get_effective_payment_amount(), Decimal('5000.00'))
        self.assertEqual(admission.remaining_fees, Decimal('37000.00'))

        # 6. Enrolling creates StudentFee with gross total_amount=50000 and discount=8000
        student_user = User.objects.create_user(
            username='student_aarav',
            email='student_aarav@example.com',
            name='Aarav Shah',
            password='password123',
            role='student',
            organization=self.org,
        )
        student = Student.objects.create(
            user=student_user,
            admission=admission,
            branch=self.branch,
            first_name=admission.first_name,
            surname=admission.surname,
            dob=date(2005, 5, 1),
            email=admission.email,
            phone_student=admission.phone_student,
            course=admission.course,
        )
        sf = create_student_fee(student, acting_user=self.super_admin)
        self.assertEqual(sf.total_amount, Decimal('50000.00'))
        self.assertEqual(sf.discount, Decimal('8000.00'))
        self.assertEqual(sf.amount_due, Decimal('42000.00'))
        self.assertIn('90% & Above', sf.discount_reason)
        self.assertIn('Cash Discount', sf.discount_reason)
        self.assertEqual(sf.icsi_total_amount, Decimal('2000.00'))
        lumpsum_item = sf.installment_plans.first().items.first()
        self.assertEqual(lumpsum_item.amount, Decimal('42000.00'))

        # Cannot overwrite already-approved scholarship via status update
        overwrite_res = self._patch_lead_status(
            self.lead.id,
            {
                'stage': 'converted',
                'note': 'Attempt overwrite',
                'scholarship_1_criteria': 'student_reference',
                'scholarship_1_amount': '1000',
            },
        )
        self.assertEqual(overwrite_res.status_code, 400)

    @patch('leads.utils.LeadService.send_feedback_whatsapp_once')
    def test_validation_rules_for_criteria_and_stage(self, _mock_fb):
        # Duplicate criteria rejected
        res_dup = self._patch_lead_status(
            self.lead.id,
            {
                'stage': 'converted',
                'note': 'Duplicate test',
                'scholarship_1_criteria': 'cash_discount',
                'scholarship_1_amount': '1000',
                'scholarship_2_criteria': 'cash_discount',
                'scholarship_2_amount': '500',
            },
        )
        self.assertEqual(res_dup.status_code, 400)

        # Non-converted stage with scholarship rejected
        res_stage = self._patch_lead_status(
            self.lead.id,
            {
                'stage': 'interested',
                'note': 'Not converted yet',
                'scholarship_1_criteria': 'cash_discount',
                'scholarship_1_amount': '1000',
            },
        )
        self.assertEqual(res_stage.status_code, 400)

        # Both 90_and_above and 85_and_above ARE allowed together (any 2 distinct criteria)
        with patch('core.utils.notify_users_by_role'):
            res_both = self._patch_lead_status(
                self.lead.id,
                {
                    'stage': 'converted',
                    'note': 'Both percentage criteria allowed',
                    'scholarship_1_criteria': '90_and_above',
                    'scholarship_1_amount': '3000',
                    'scholarship_2_criteria': '85_and_above',
                    'scholarship_2_amount': '2000',
                },
            )
        self.assertEqual(res_both.status_code, 200, res_both.data)
        self.assertEqual(res_both.data['data']['scholarship']['total_scholarship_amount'], '5000.00')

    @patch('core.utils.notify_users_by_role')
    @patch('leads.utils.LeadService.send_feedback_whatsapp_once')
    def test_super_admin_reject_keeps_fees_unchanged_and_post_enrollment_approval_syncs_student_fee(
        self, _mock_fb, _mock_notify
    ):
        # Test rejection
        res = self._patch_lead_status(
            self.lead.id,
            {
                'stage': 'converted',
                'note': 'Tutor reference',
                'scholarship_1_criteria': '12th Tutor Reference',
                'scholarship_1_amount': '4000',
            },
        )
        self.assertEqual(res.status_code, 200)
        sch = LeadScholarship.objects.get(lead=self.lead)
        admission = Admission.objects.get(lead=self.lead)
        admission.fee_structure = self.fee_structure
        admission.payment_type = 'full_payment'
        admission.save()

        with patch('leads.views.send_system_notification'):
            rej_req = self.factory.post(
                f'/api/v1/leads/scholarships/{sch.id}/reject/',
                {'review_note': 'Tutor reference not verified'},
                format='json',
            )
            force_authenticate(rej_req, user=self.super_admin)
            rej_res = LeadScholarshipRejectView.as_view()(rej_req, pk=sch.id)

        self.assertEqual(rej_res.status_code, 200)
        self.assertEqual(rej_res.data['data']['status'], 'rejected')
        self.assertEqual(admission.scholarship_amount, Decimal('0.00'))
        self.assertEqual(admission.total_fees, Decimal('50000.00'))

        # Now enroll student first (StudentFee has discount=0), re-submit scholarship, and approve AFTER enrollment
        student_user = User.objects.create_user(
            username='student_aarav2',
            email='student_aarav2@example.com',
            name='Aarav Shah',
            password='password123',
            role='student',
            organization=self.org,
        )
        student = Student.objects.create(
            user=student_user,
            admission=admission,
            branch=self.branch,
            first_name=admission.first_name,
            surname=admission.surname,
            dob=date(2005, 5, 1),
            email=admission.email,
            phone_student=admission.phone_student,
            course=admission.course,
        )
        sf = create_student_fee(student, acting_user=self.super_admin)
        self.assertEqual(sf.discount, Decimal('0.00'))
        self.assertEqual(sf.amount_due, Decimal('50000.00'))

        # Re-submit pending scholarship on lead WITHOUT student_reference_name -> 400
        res_missing_name = self._patch_lead_status(
            self.lead.id,
            {
                'stage': 'converted',
                'note': 'Missing referring student name',
                'scholarship_1_criteria': "Student’s Reference",
                'scholarship_1_amount': '3500',
            },
        )
        self.assertEqual(res_missing_name.status_code, 400)
        self.assertIn('student_reference_name', res_missing_name.data['errors'])

        # Re-submit pending scholarship on lead WITH student_reference_name -> 200
        res2 = self._patch_lead_status(
            self.lead.id,
            {
                'stage': 'converted',
                'note': 'Verified student reference',
                'scholarship_1_criteria': "Student’s Reference",
                'scholarship_1_amount': '3500',
                'student_reference_name': 'Riya Patel',
            },
        )
        self.assertEqual(res2.status_code, 200, res2.data)
        self.assertEqual(res2.data['data']['scholarship']['student_reference_name'], 'Riya Patel')
        self.assertEqual(
            res2.data['data']['scholarship']['items'][0]['student_reference_name'],
            'Riya Patel',
        )
        sch.refresh_from_db()
        self.assertEqual(sch.status, 'pending')
        self.assertEqual(sch.student_reference_name, 'Riya Patel')

        with patch('leads.views.send_system_notification'):
            app_req = self.factory.post(
                f'/api/v1/leads/scholarships/{sch.id}/approve/',
                {},
                format='json',
            )
            force_authenticate(app_req, user=self.super_admin)
            app_res = LeadScholarshipApproveView.as_view()(app_req, pk=sch.id)

        self.assertEqual(app_res.status_code, 200)
        admission.refresh_from_db()
        self.assertEqual(admission.fee_breakdown['student_reference_name'], 'Riya Patel')
        self.assertEqual(
            admission.fee_breakdown['scholarship_items'][0]['student_reference_name'],
            'Riya Patel',
        )
        sf.refresh_from_db()
        self.assertEqual(sf.discount, Decimal('3500.00'))
        self.assertEqual(sf.amount_due, Decimal('46500.00'))
        self.assertIn("Student's Reference - Riya Patel", sf.discount_reason)
        lumpsum_item = sf.installment_plans.first().items.first()
        self.assertEqual(lumpsum_item.amount, Decimal('46500.00'))

    def test_detail_view_and_zero_scholarship_conversion(self):
        # Converting without any scholarship still works as before
        with patch('leads.utils.LeadService.send_feedback_whatsapp_once'):
            res = self._patch_lead_status(
                self.lead.id,
                {'stage': 'converted', 'note': 'Converted without scholarship'},
            )
        self.assertEqual(res.status_code, 200)
        self.assertNotIn('scholarship', res.data['data'])
        self.assertFalse(LeadScholarship.objects.filter(lead=self.lead).exists())

        # Non-existent scholarship detail returns 404
        req = self.factory.get('/api/v1/leads/scholarships/99999/')
        force_authenticate(req, user=self.super_admin)
        detail_res = LeadScholarshipDetailView.as_view()(req, pk=99999)
        self.assertEqual(detail_res.status_code, 404)

    @patch('core.utils.notify_users_by_role')
    @patch('leads.utils.LeadService.send_feedback_whatsapp_once')
    def test_admission_patch_accepts_fee_structure_id_or_name_and_applies_approved_scholarship(
        self, _mock_fb, _mock_notify
    ):
        from onboarding.views import AdmissionDetailView

        cseet_oct_27 = FeeStructure.objects.create(
            name='CSEET_OCT_27',
            attempt='oct',
            year=2027,
            total_amount=Decimal('25000.00'),
            institute_fees_all_modules=Decimal('25000.00'),
            token_amount=Decimal('5000.00'),
            is_active=True,
        )

        # Convert lead with 7000 scholarship and approve it
        res = self._patch_lead_status(
            self.lead.id,
            {
                'stage': 'converted',
                'note': 'vvw',
                'scholarship_1_criteria': '90_and_above',
                'scholarship_1_amount': '5000',
                'scholarship_2_criteria': 'twelfth_tutor_reference',
                'scholarship_2_amount': '2000',
            },
        )
        self.assertEqual(res.status_code, 200)
        sch = LeadScholarship.objects.get(lead=self.lead)
        with patch('leads.views.send_system_notification'):
            app_req = self.factory.post(f'/api/v1/leads/scholarships/{sch.id}/approve/', {}, format='json')
            force_authenticate(app_req, user=self.super_admin)
            app_res = LeadScholarshipApproveView.as_view()(app_req, pk=sch.id)
        self.assertEqual(app_res.status_code, 200)

        admission = Admission.objects.get(lead=self.lead)
        self.assertIsNone(admission.fee_structure_id)

        # 1. PATCH with fee_structure_id (before payment_type is selected)
        patch_req = self.factory.patch(
            f'/api/v1/admissions/{admission.admission_code}/',
            {'fee_structure_id': str(cseet_oct_27.id)},
            format='json',
        )
        force_authenticate(patch_req, user=self.counsellor)
        patch_res = AdmissionDetailView.as_view()(patch_req, admission_id=admission.admission_code)

        self.assertEqual(patch_res.status_code, 200, patch_res.data)
        data = patch_res.data['data']
        self.assertEqual(str(data['fee_structure']), str(cseet_oct_27.id))
        self.assertEqual(data['fee_structure_name'], 'CSEET_OCT_27')
        self.assertEqual(data['original_total_fees'], '25000.00')
        self.assertEqual(data['scholarship_amount'], '7000.00')
        self.assertEqual(data['total_fees'], '18000.00')
        self.assertEqual(data['payment_amount'], '18000.00')
        self.assertEqual(data['fee_breakdown']['fee_structure_name'], 'CSEET_OCT_27')
        self.assertEqual(data['fee_breakdown']['institute_fees'], '25000.00')
        self.assertEqual(data['fee_breakdown']['scholarship_amount'], '7000.00')
        self.assertEqual(data['fee_breakdown']['net_institute_fees'], '18000.00')

        # 2. PATCH with fee_structure name ('CSEET_OCT_27') also resolves cleanly
        admission.fee_structure = None
        admission.save(update_fields=['fee_structure'])
        patch_req2 = self.factory.patch(
            f'/api/v1/admissions/{admission.admission_code}/',
            {'fee_structure': 'CSEET_OCT_27'},
            format='json',
        )
        force_authenticate(patch_req2, user=self.counsellor)
        patch_res2 = AdmissionDetailView.as_view()(patch_req2, admission_id=admission.admission_code)
        self.assertEqual(patch_res2.status_code, 200, patch_res2.data)
        self.assertEqual(str(patch_res2.data['data']['fee_structure']), str(cseet_oct_27.id))
        self.assertEqual(patch_res2.data['data']['total_fees'], '18000.00')

    @patch('core.utils.notify_users_by_role')
    @patch('leads.utils.LeadService.send_feedback_whatsapp_once')
    def test_step1_does_not_lock_fee_structure_and_step2_attempt_year_assigns_and_shows_full_scholarship(
        self, _mock_fb, _mock_notify
    ):
        from batches.models import Course, CourseLevel
        from onboarding.views import AdmissionDetailView

        cs_course = Course.objects.create(name='CS')
        cseet_level = CourseLevel.objects.create(course=cs_course, name='CSEET')

        fs_27 = FeeStructure.objects.create(
            name='CSEET_JUNE_27',
            course=cs_course,
            level=cseet_level,
            attempt='june',
            year=2027,
            total_amount=Decimal('450.00'),
            institute_fees_all_modules=Decimal('450.00'),
            token_amount=Decimal('100.00'),
            is_active=True,
        )
        fs_28 = FeeStructure.objects.create(
            name='CSEET_JUNE_28',
            course=cs_course,
            level=cseet_level,
            attempt='june',
            year=2028,
            total_amount=Decimal('60000.00'),
            institute_fees_all_modules=Decimal('60000.00'),
            token_amount=Decimal('5000.00'),
            is_active=True,
        )

        # Convert lead with 5000 scholarship (3000 + 2000) and approve
        res = self._patch_lead_status(
            self.lead.id,
            {
                'stage': 'converted',
                'note': 'Scholarship 5000',
                'scholarship_1_criteria': '90_and_above',
                'scholarship_1_amount': '3000',
                'scholarship_2_criteria': 'twelfth_tutor_reference',
                'scholarship_2_amount': '2000',
            },
        )
        self.assertEqual(res.status_code, 200)
        sch = LeadScholarship.objects.get(lead=self.lead)
        with patch('leads.views.send_system_notification'):
            app_req = self.factory.post(f'/api/v1/leads/scholarships/{sch.id}/approve/', {}, format='json')
            force_authenticate(app_req, user=self.super_admin)
            self.assertEqual(LeadScholarshipApproveView.as_view()(app_req, pk=sch.id).status_code, 200)

        admission = Admission.objects.get(lead=self.lead)

        # Step 1 (Personal Info only — no attempt_year / payment_type yet):
        # Must NOT prematurely assign CSEET_JUNE_27, and scholarship_amount must be 5000.00
        step1_req = self.factory.patch(
            f'/api/v1/admissions/{admission.admission_code}/',
            {'first_name': 'Aarav', 'city': 'Ahmedabad'},
            format='json',
        )
        force_authenticate(step1_req, user=self.counsellor)
        step1_res = AdmissionDetailView.as_view()(step1_req, admission_id=admission.admission_code)
        self.assertEqual(step1_res.status_code, 200, step1_res.data)
        self.assertIsNone(step1_res.data['data']['fee_structure'])
        self.assertEqual(step1_res.data['data']['fee_breakdown']['scholarship_amount'], '5000.00')

        # Even if an old record had fs_27 (₹450), fee_breakdown.scholarship_amount stays 5000.00 (never 450.00)
        admission.fee_structure = fs_27
        admission.save(update_fields=['fee_structure'])
        self.assertEqual(admission.fee_breakdown['scholarship_amount'], '5000.00')
        self.assertEqual(admission.fee_breakdown['effective_scholarship_deduction'], '450.00')

        # Step 2 (Course Info — student selects attempt_year=2028, payment_type=full_payment):
        # Re-assigns to CSEET_JUNE_28 (₹60,000) and deducts full ₹5,000 -> ₹55,000
        step2_req = self.factory.patch(
            f'/api/v1/admissions/{admission.admission_code}/',
            {
                'batch_attempt': 'june',
                'attempt_year': 2028,
                'group_module': 'full',
                'payment_type': 'full_payment',
            },
            format='json',
        )
        force_authenticate(step2_req, user=self.counsellor)
        step2_res = AdmissionDetailView.as_view()(step2_req, admission_id=admission.admission_code)
        self.assertEqual(step2_res.status_code, 200, step2_res.data)
        d2 = step2_res.data['data']
        self.assertEqual(str(d2['fee_structure']), str(fs_28.id))
        self.assertEqual(d2['fee_structure_name'], 'CSEET_JUNE_28')
        self.assertEqual(d2['original_total_fees'], '60000.00')
        self.assertEqual(d2['scholarship_amount'], '5000.00')
        self.assertEqual(d2['total_fees'], '55000.00')
        self.assertEqual(d2['fee_breakdown']['institute_fees'], '60000.00')
        self.assertEqual(d2['fee_breakdown']['scholarship_amount'], '5000.00')
        self.assertEqual(d2['fee_breakdown']['net_institute_fees'], '55000.00')
