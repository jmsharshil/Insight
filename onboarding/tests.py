"""
onboarding/tests.py — Integration tests for the Admission → Student → Fees pipeline.

Tests verify that enrolling an Admission automatically creates:
  1. A User account (role=student)
  2. A Student profile linked to the admission
  3. A StudentFee record linked to the student (via fees.services.create_student_fee)
"""
from decimal import Decimal
from django.test import TestCase
from django.utils import timezone
from unittest.mock import patch, MagicMock

from onboarding.models import Admission
from fees.models import FeeStructure, StudentFee, BankAccount, InstallmentPlan, InstallmentItem
from students.models import Student
from auth_user.models import User
from batches.models import Course, CourseLevel
from rest_framework.test import APIRequestFactory, force_authenticate


def _make_admission(fee_structure=None, **overrides):
    """Helper: create a minimal valid Admission with all required non-null fields."""
    defaults = {
        'first_name': 'Test',
        'surname': 'Student',
        'father_name': 'Test Father',
        'mother_name': 'Test Mother',
        'category': 'gen',
        'dob': '2000-01-01',
        'email': 'teststu@integration.com',
        'email_parent': 'parent@integration.com',
        'phone_student': '9876543210',
        'phone_father': '9876543211',
        'street': '123 Main St',
        'city': 'Ahmedabad',
        'state': 'Gujarat',
        'pincode': '380001',
        'course': 'cseet',
        'group_module': 'full',
        'batch_attempt': 'june',
        'location': 'Ahmedabad',
        'qualification': 'pass_12',
        'reference': 'google',
        'tenth_medium': 'cbse',
        'tenth_school': 'Test School',
        'tenth_percentage': '85.00',
        'tenth_percentile': '92.00',
        'twelfth_medium': 'cbse',
        'twelfth_school': 'Test School',
        'twelfth_percentage': '80.00',
        'twelfth_percentile': '88.00',
        # FileFields are optional-in-practice for DB save (blank strings work)
        'doc_signature': '',
        'doc_photo': '',
        'doc_dob_certificate': '',
        'doc_id_card': '',
        'status': 'approval_pending',
        'fee_structure': fee_structure,
    }
    defaults.update(overrides)
    return Admission.objects.create(**defaults)


class AdmissionPhoneUniquenessTests(TestCase):
    def test_distinct_numbers_with_matching_last_ten_digits_are_not_duplicates(self):
        from onboarding.serializers import validate_admission_phone_uniqueness

        validate_admission_phone_uniqueness(
            '+1 415 555 2671',
            '4155552671',
            '9876543210',
        )

    def test_admission_form_accepts_distinct_numbers_with_matching_last_ten_digits(self):
        from onboarding.serializers import AdmissionUpdateSerializer

        admission = _make_admission(
            phone_student='4155552671',
            phone_father='9876543210',
        )
        serializer = AdmissionUpdateSerializer(
            admission,
            data={'phone_father': '+1 415 555 2671'},
            partial=True,
        )

        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_indian_country_and_trunk_prefixes_are_normalized(self):
        from onboarding.serializers import validate_admission_phone_uniqueness
        from rest_framework.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            validate_admission_phone_uniqueness(
                '9876543210',
                '+91 98765 43210',
                '09876543211',
            )


class AdmissionBankAssignmentTest(TestCase):
    def test_existing_bank_assignment_is_preserved(self):
        first_bank = BankAccount.objects.create(
            name='Bank One',
            bank_name='SBI',
            account_number='11111111111',
            ifsc_code='SBIN0000001',
            branch_name='Main Branch',
        )
        second_bank = BankAccount.objects.create(
            name='Bank Two',
            bank_name='HDFC',
            account_number='22222222222',
            ifsc_code='HDFC0000002',
            branch_name='Other Branch',
        )
        admission = _make_admission(status='form_pending')

        admission.assign_payment_bank_account(first_bank)
        admission.refresh_from_db()
        self.assertEqual(admission.bank_account, first_bank)

        admission.assign_payment_bank_account(second_bank)
        admission.refresh_from_db()
        self.assertEqual(admission.bank_account, first_bank)
        self.assertEqual(admission.bank_account_id, first_bank.id)

    def test_current_year_installment_amount_is_used_for_bank_threshold(self):
        from onboarding.views import _get_bank_selection_amount

        admission = _make_admission(status='form_pending')
        user = User.objects.create_user(
            username='student_installment',
            email='student_installment@example.com',
            password='testpass123',
            role='student',
            name='Installment Student',
        )
        student = Student.objects.create(
            admission=admission,
            user=user,
            first_name='Installment',
            surname='Student',
            father_name='Father',
            mother_name='Mother',
            dob='2000-01-01',
            category='gen',
            email='student_installment@example.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='123 Main St',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cseet',
            group_module='full',
            batch_attempt='june',
            qualification='pass_12',
            location='Ahmedabad',
        )
        fee_structure = FeeStructure.objects.create(name='Installment Fee', total_amount=30000, is_active=True)
        student_fee = StudentFee.objects.create(
            student=student,
            fee_structure=fee_structure,
            total_amount=30000,
        )
        plan = InstallmentPlan.objects.create(student_fee=student_fee)
        InstallmentItem.objects.create(plan=plan, amount=15000, due_date=timezone.now().date().replace(year=timezone.now().year, month=4, day=1), is_paid=False)
        InstallmentItem.objects.create(plan=plan, amount=15000, due_date=timezone.now().date().replace(year=timezone.now().year + 1, month=4, day=1), is_paid=False)

        amount = _get_bank_selection_amount(admission)
        self.assertEqual(amount, 15000)


class AdmissionFeeStructureSelectionTest(TestCase):
    def setUp(self):
        self.course = Course.objects.create(name='CS Executive', code='CS-EXEC')
        self.level = CourseLevel.objects.create(course=self.course, name='CS Executive')

    def _create_fee_structure(self, *, attempt='june', year=2026, group_module='module_1', total_amount=30000, token_amount=5000):
        return FeeStructure.objects.create(
            name=f'Executive {attempt} {year} {group_module}',
            course=self.course,
            level=self.level,
            attempt=attempt,
            year=year,
            group_module=group_module,
            total_amount=total_amount,
            token_amount=token_amount,
            is_active=True,
        )

    def test_selects_fee_structure_matching_admission_module_attempt_and_year(self):
        from onboarding.views import _assign_fee_structure

        self._create_fee_structure(group_module='module_2')
        self._create_fee_structure(attempt='oct')
        self._create_fee_structure(year=2025)
        matching_structure = self._create_fee_structure()
        admission = _make_admission(
            course='cs_executive',
            group_module='module_1',
            batch_attempt='june',
            attempt_year=2026,
            status='form_pending',
        )

        _assign_fee_structure(admission)

        admission.refresh_from_db()
        self.assertEqual(admission.fee_structure, matching_structure)

    def test_existing_admission_fee_structure_is_not_replaced(self):
        from onboarding.views import _assign_fee_structure

        linked_structure = self._create_fee_structure(group_module='module_2')
        self._create_fee_structure(group_module='module_1')
        admission = _make_admission(
            fee_structure=linked_structure,
            course='cs_executive',
            group_module='module_1',
            batch_attempt='june',
            attempt_year=2026,
            status='form_pending',
        )

        _assign_fee_structure(admission)

        admission.refresh_from_db()
        self.assertEqual(admission.fee_structure, linked_structure)

    def test_combo_admission_uses_combo_fee_structure(self):
        from onboarding.views import _assign_fee_structure

        cseet_course = Course.objects.create(name='CSEET', code='CSEET-COMBO')
        cseet_level = CourseLevel.objects.create(course=cseet_course, name='CSEET')
        regular_structure = FeeStructure.objects.create(
            name='CSEET June 2026',
            course=cseet_course,
            level=cseet_level,
            attempt='june',
            year=2026,
            total_amount=10000,
            token_amount=2000,
            is_active=True,
        )
        combo_structure = FeeStructure.objects.create(
            name='CSEET + CS Executive Combo June 2026',
            course=cseet_course,
            level=cseet_level,
            attempt='june',
            year=2026,
            description='Combined CSEET and CS Executive offer',
            is_combo=True,
            total_amount=40000,
            token_amount=5000,
            is_active=True,
        )
        admission = _make_admission(
            course='cseet',
            batch_attempt='june',
            attempt_year=2026,
            combo_offer=True,
            status='form_pending',
        )

        _assign_fee_structure(admission)

        admission.refresh_from_db()
        self.assertEqual(admission.fee_structure, combo_structure)
        self.assertNotEqual(admission.fee_structure, regular_structure)

    def test_auto_generated_combo_fee_structure_name_contains_combo(self):
        cseet_course = Course.objects.create(name='CSEET', code='CSEET-COMBO-NAME')
        cseet_level = CourseLevel.objects.create(course=cseet_course, name='CSEET')

        combo_structure = FeeStructure.objects.create(
            course=cseet_course,
            level=cseet_level,
            attempt='june',
            year=2026,
            is_combo=True,
            total_amount=40000,
            token_amount=5000,
            is_active=True,
        )

        self.assertIn('COMBO', combo_structure.name)

    def test_admission_post_persists_submitted_fee_structure(self):
        from rest_framework.test import APIRequestFactory, force_authenticate
        from onboarding.views import AdmissionListView

        fee_structure = self._create_fee_structure()
        admission = _make_admission(status='form_pending')
        user = User.objects.create_user(
            username='fee_structure_post',
            email='fee_structure_post@example.com',
            password='testpass123',
            role='student',
            name='Fee Structure Post',
        )
        request = APIRequestFactory().post(
            '/api/admissions/',
            {'id': admission.id, 'fee_structure': str(fee_structure.id)},
            format='json',
        )
        force_authenticate(request, user=user)

        with patch('onboarding.views._setup_payment_bank_and_notify'):
            response = AdmissionListView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        admission.refresh_from_db()
        self.assertEqual(admission.fee_structure, fee_structure)

    def test_admission_detail_post_persists_submitted_fee_structure(self):
        from rest_framework.test import APIRequestFactory, force_authenticate
        from onboarding.views import AdmissionDetailView

        fee_structure = self._create_fee_structure()
        admission = _make_admission(status='form_pending')
        user = User.objects.create_user(
            username='fee_structure_detail_post',
            email='fee_structure_detail_post@example.com',
            password='testpass123',
            role='student',
            name='Fee Structure Detail Post',
        )
        request = APIRequestFactory().post(
            f'/api/admissions/{admission.id}/',
            {'fee_structure': str(fee_structure.id)},
            format='json',
        )
        force_authenticate(request, user=user)

        with patch('onboarding.views._setup_payment_bank_and_notify'):
            response = AdmissionDetailView.as_view()(request, admission_id=admission.id)

        self.assertEqual(response.status_code, 200)
        admission.refresh_from_db()
        self.assertEqual(admission.fee_structure, fee_structure)

    def test_razorpay_amount_token_payment(self):
        """When student selects 'token', Razorpay link uses fee_structure.token_amount."""
        from onboarding.views import _setup_payment_bank_and_notify

        fee_structure = FeeStructure.objects.create(
            name='Executive June 2027 Combined',
            course=self.course,
            level=self.level,
            attempt='june',
            year=2027,
            group_module='all',
            institute_fees_module_1=15000,
            institute_fees_module_2=18000,
            institute_fees_all_modules=30000,
            total_amount=30000,
            token_amount=5000,
            is_active=True,
        )
        admission = _make_admission(
            course='cs_executive',
            group_module='module_1',
            batch_attempt='june',
            attempt_year=2027,
            fee_structure=fee_structure,
            payment_type='token',
            payment_amount=Decimal('12000'),
            status='form_pending',
        )
        bank = BankAccount.objects.create(
            name='Test Bank',
            bank_name='Test Bank',
            account_number='123456789',
            ifsc_code='TEST0000001',
            razorpay_account_id='acc_test_token',
        )

        with (
            patch('fees.utils.select_bank_accounts_for_payment', return_value=[bank]),
            patch(
                'fees.razorpay_service.create_payment_link',
                return_value={'success': True, 'data': {'short_url': 'https://razorpay.test/link', 'id': 'plink_test'}},
            ) as create_payment_link,
            patch('core.sender.send_email'),
            patch('chat.notifications.send_whatsapp_with_fallback') as mock_whatsapp,
        ):
            _setup_payment_bank_and_notify(admission)

        self.assertEqual(create_payment_link.call_args.kwargs['amount'], 5000)
        admission.refresh_from_db()
        self.assertEqual(admission.payment_amount, Decimal('5000'))

    def test_token_setup_rejects_default_amount_without_fee_structure(self):
        from onboarding.views import AdmissionPaymentSetupView
        from rest_framework.test import APIRequestFactory

        admission = _make_admission(
            email='token_without_fee_structure@example.com',
            payment_type='token',
            payment_amount=Decimal('1000'),
            status='form_pending',
        )
        request = APIRequestFactory().post(
            f'/api/admissions/{admission.id}/setup/',
            {'payment_type': 'token', 'payment_amount': '1000'},
            format='json',
        )

        with (
            patch('onboarding.views._assign_fee_structure'),
            patch('onboarding.views._setup_payment_bank_and_notify') as setup_payment,
        ):
            response = AdmissionPaymentSetupView.as_view()(request, admission_id=admission.id)

        self.assertEqual(response.status_code, 400)
        setup_payment.assert_not_called()
        admission.refresh_from_db()
        self.assertIsNone(admission.payment_amount)

    def test_payment_setup_uses_fee_structure_passed_in_request(self):
        from onboarding.views import AdmissionPaymentSetupView
        from rest_framework.test import APIRequestFactory

        admission = _make_admission(
            email='setup_passed_fee_structure@example.com',
            course='cs_executive',
            group_module='all',
            batch_attempt=self.fee_structure.attempt,
            attempt_year=self.fee_structure.year,
            payment_type='token',
            payment_choice='cash',
            status='form_pending',
        )
        request = APIRequestFactory().post(
            f'/api/admissions/{admission.id}/setup/',
            {
                'payment_type': 'token',
                'payment_choice': 'cash',
                'fee_structure': str(self.fee_structure.id),
            },
            format='json',
        )

        with (
            patch('onboarding.views._setup_payment_bank_and_notify'),
            patch('onboarding.utils.sync_admission_payment'),
        ):
            response = AdmissionPaymentSetupView.as_view()(request, admission_id=admission.id)

        self.assertEqual(response.status_code, 200)
        admission.refresh_from_db()
        self.assertEqual(admission.fee_structure_id, self.fee_structure.id)


class AdmissionToStudentFeeIntegrationTest(TestCase):
    """
    End-to-end test: Admission enrolled → Student created → StudentFee auto-created.
    Flow:
      onboarding/signals.py  → creates User + Student on Admission.status = 'enrolled'
      students/signals.py    → calls create_student_fee(student)
      fees/services.py       → creates StudentFee using admission.fee_structure
    """

    def setUp(self):
        from batches.models import Course
        self.course = Course.objects.create(name='CSEET', code='CSEET')
        self.fee_structure = FeeStructure.objects.create(
            name='CSEET Fee 2026',
            total_amount=30000,
            is_active=True,
        )
        self.admission = _make_admission(fee_structure=self.fee_structure)

    def enroll_admission(self):
        from onboarding.utils import AdmissionService
        from students.utils import StudentService
        from auth_user.models import User
        AdmissionService.update_status(self.admission, 'enrolled')
        student_user = User.objects.filter(email=self.admission.email, role='student').first()
        if student_user:
            StudentService.create_from_admission(self.admission, student_user, None)

    # ── Test 1: User + Student are created when admission is enrolled ──────────

    def test_enrollment_creates_user(self):
        self.enroll_admission()

        user = User.objects.filter(email='teststu@integration.com', role='student').first()
        self.assertIsNotNone(user, "Expected a User to be created on enrollment.")

    def test_enrollment_creates_student_profile(self):
        self.enroll_admission()

        student = Student.objects.filter(admission=self.admission).first()
        self.assertIsNotNone(student, "Expected a Student profile to be created on enrollment.")

    # ── Test 2: StudentFee is auto-created for the new Student ────────────────

    def test_enrollment_creates_student_fee(self):
        self.enroll_admission()

        student = Student.objects.filter(admission=self.admission).first()
        self.assertIsNotNone(student, "Student should exist before checking fee.")

        student_fee = StudentFee.objects.filter(student=student).first()
        self.assertIsNotNone(student_fee, "StudentFee was not auto-created on enrollment.")

    def test_student_fee_uses_admission_fee_structure(self):
        self.enroll_admission()

        student = Student.objects.filter(admission=self.admission).first()
        student_fee = StudentFee.objects.filter(student=student).first()

        self.assertIsNotNone(student_fee, "StudentFee should exist.")
        self.assertEqual(
            student_fee.fee_structure, self.fee_structure,
            "StudentFee should use the FeeStructure pinned on the Admission."
        )

    def test_student_fee_total_amount_matches(self):
        self.enroll_admission()

        student = Student.objects.filter(admission=self.admission).first()
        student_fee = StudentFee.objects.filter(student=student).first()

        self.assertIsNotNone(student_fee)
        self.assertEqual(
            student_fee.total_amount, self.fee_structure.total_amount,
            "StudentFee.total_amount should match FeeStructure.total_amount."
        )

    def test_student_fee_initial_status_is_approval_pending(self):
        self.enroll_admission()

        student = Student.objects.filter(admission=self.admission).first()
        student_fee = StudentFee.objects.filter(student=student).first()

        self.assertIsNotNone(student_fee)
        self.assertEqual(
            student_fee.status, 'approval_pending',
            "StudentFee.status should be 'approval_pending' upon creation."
        )

    # ── Test 3: No duplicate StudentFee if re-enrolled ────────────────────────

    def test_no_duplicate_student_fee_on_re_save(self):
        self.enroll_admission()

        student = Student.objects.filter(admission=self.admission).first()
        initial_count = StudentFee.objects.filter(student=student).count()

        # Re-saving the admission should NOT create another StudentFee
        self.admission.note = 'Updated note'
        self.admission.save()

        final_count = StudentFee.objects.filter(student=student).count()
        self.assertEqual(
            initial_count, final_count,
            "Re-saving an enrolled admission should not duplicate StudentFee records."
        )

    # ── Test 4: Non-enrolled statuses don't create Student/Fee ───────────────

    def test_non_enrolled_status_does_not_create_student(self):
        for status in ['form_pending', 'payment_pending', 'approval_pending', 'approved', 'rejected']:
            admission = _make_admission(
                email=f'test_{status}@integration.com',
                status=status,
                fee_structure=self.fee_structure,
            )
            student_count = Student.objects.filter(admission=admission).count()
            self.assertEqual(
                student_count, 0,
                f"Status '{status}' should not create a Student, but found {student_count}."
            )


class AdmissionGenderFieldTest(TestCase):
    def test_admission_gender_choices_and_serialization(self):
        from onboarding.serializers import AdmissionSerializer, AdmissionListSerializer, AdmissionDetailSerializer

        # Valid gender values
        for g_val in ['male', 'female', 'other']:
            admission = _make_admission(
                email=f'{g_val}@test.com',
                phone_student=f'987654321{len(g_val)}',
                gender=g_val
            )
            self.assertEqual(admission.gender, g_val)
            self.assertEqual(admission.get_gender_display(), g_val.capitalize())

            # Test AdmissionListSerializer
            list_data = AdmissionListSerializer(admission).data
            self.assertEqual(list_data['gender'], g_val)
            self.assertEqual(list_data['gender_display'], g_val.capitalize())

            # Test AdmissionDetailSerializer
            detail_data = AdmissionDetailSerializer(admission).data
            self.assertEqual(detail_data['gender'], g_val)
            self.assertEqual(detail_data['gender_display'], g_val.capitalize())

    def test_admission_gender_passed_to_student(self):
        from students.utils import StudentService
        from auth_user.models import User

        admission = _make_admission(
            email='gender_student@test.com',
            phone_student='9876500001',
            gender='female',
        )
        user = User.objects.create_user(
            username='gender_student',
            email='gender_student@test.com',
            phone='9876500001',
            name='Female Student',
            role='student',
        )
        student = StudentService.create_from_admission(admission, user)
        self.assertEqual(student.gender, 'female')


class AdmissionPaymentChoiceAndHistoryTests(TestCase):
    def setUp(self):
        self.course = Course.objects.create(name='CS Executive', code='CSE_PAY_TEST')
        self.level = CourseLevel.objects.create(course=self.course, name='CS Executive', order=1)
        self.bank = BankAccount.objects.create(
            name='Test Bank Acc',
            bank_name='Test Bank',
            account_number='999988887777',
            ifsc_code='TEST0009999',
            razorpay_account_id='acc_test_destination',
            is_active=True,
        )
        self.fee_structure = FeeStructure.objects.create(
            name='Executive Dec 2027 Test',
            course=self.course,
            level=self.level,
            attempt='dec',
            year=2027,
            group_module='all',
            institute_fees_module_1=20000,
            institute_fees_module_2=25000,
            institute_fees_all_modules=40000,
            total_amount=40000,
            token_amount=5000,
            is_active=True,
        )
        self.counsellor = User.objects.create(
            username='test_counsellor',
            role='counsellor',
            email='counsellor@test.com',
            is_active=True,
        )
        self.super_admin = User.objects.create(
            username='test_super_admin',
            role='super_admin',
            email='super_admin@test.com',
            is_active=True,
        )
        self.accountant = User.objects.create(
            username='test_accountant',
            role='accountant',
            email='accountant@test.com',
            is_active=True,
        )

    def test_payment_choice_online_generates_razorpay_link_and_history(self):
        from onboarding.views import _setup_payment_bank_and_notify

        admission = _make_admission(
            course='cs_executive',
            group_module='all',
            batch_attempt='dec',
            attempt_year=2027,
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='online',
            status='form_pending',
        )

        with (
            patch('fees.utils.select_bank_accounts_for_payment', return_value=[self.bank]),
            patch(
                'fees.razorpay_service.create_payment_link',
                return_value={'success': True, 'data': {'short_url': 'https://razorpay.test/plink_123', 'id': 'plink_123'}},
            ) as mock_create_link,
            patch('core.sender.send_email'),
            patch('chat.notifications.send_whatsapp_with_fallback') as mock_whatsapp,
        ):
            _setup_payment_bank_and_notify(admission)

        admission.refresh_from_db()
        self.assertTrue(mock_create_link.called)
        self.assertEqual(admission.razorpay_payment_link, 'https://razorpay.test/plink_123')
        self.assertEqual(admission.razorpay_payment_link_id, 'plink_123')
        self.assertEqual(admission.razorpay_payment_status, 'pending')
        self.assertFalse(admission.is_paid)
        self.assertFalse(admission.is_razorpay_paid)

        # Check payment_history
        history = admission.get_payment_history_list()
        self.assertTrue(len(history) >= 1)
        self.assertEqual(history[0]['event'], 'payment_link_created')
        self.assertEqual(history[0]['payment_choice'], 'online')
        self.assertEqual(history[0]['razorpay_payment_link'], 'https://razorpay.test/plink_123')
        self.assertEqual(mock_whatsapp.call_count, 2)
        sent_to = [c.kwargs['to'] for c in mock_whatsapp.call_args_list]
        self.assertEqual(sent_to, ['919876543210', '919876543211'])
        for c in mock_whatsapp.call_args_list:
            self.assertEqual(c.kwargs['template_name'], 'razorpay_link')

    def test_online_payment_setup_allows_bank_without_route_linked_account(self):
        from onboarding.views import _setup_payment_bank_and_notify

        unlinked_bank = BankAccount.objects.create(
            name='Unlinked Test Bank',
            bank_name='Test Bank',
            account_number='888877776666',
            ifsc_code='TEST0008888',
            is_active=True,
        )
        self.bank.is_active = False
        self.bank.save(update_fields=['is_active'])
        admission = _make_admission(
            email='missing_route_account@example.com',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='online',
            status='form_pending',
        )

        with (
            patch('fees.utils.select_bank_accounts_for_payment', return_value=[]),
            patch(
                'fees.razorpay_service.create_payment_link',
                return_value={
                    'success': True,
                    'data': {'short_url': 'https://razorpay.test/unlinked', 'id': 'plink_unlinked'},
                },
            ) as mock_create_link,
            patch('core.sender.send_email'),
            patch('chat.notifications.send_whatsapp_with_fallback'),
        ):
            _setup_payment_bank_and_notify(admission)

        mock_create_link.assert_called_once()
        admission.refresh_from_db()
        self.assertEqual(admission.razorpay_payment_link, 'https://razorpay.test/unlinked')
        self.assertEqual(admission.bank_account, unlinked_bank)

    def test_full_payment_link_uses_fee_structure_total_amount(self):
        from onboarding.views import _setup_payment_bank_and_notify

        self.fee_structure.total_amount = Decimal('45000')
        self.fee_structure.save(update_fields=['total_amount'])
        admission = _make_admission(
            email='full_total_amount@example.com',
            course='cs_executive',
            group_module='all',
            batch_attempt='dec',
            attempt_year=2027,
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='online',
            payment_amount=Decimal('40000'),
            status='form_pending',
        )

        with (
            patch('fees.utils.select_bank_accounts_for_payment', return_value=[self.bank]),
            patch(
                'fees.razorpay_service.create_payment_link',
                return_value={'success': True, 'data': {'short_url': 'https://razorpay.test/full', 'id': 'plink_full'}},
            ) as mock_create_link,
            patch('core.sender.send_email'),
            patch('chat.notifications.send_whatsapp_with_fallback'),
        ):
            _setup_payment_bank_and_notify(admission)

        self.assertEqual(mock_create_link.call_args.kwargs['amount'], Decimal('45000'))
        admission.refresh_from_db()
        self.assertEqual(admission.payment_amount, Decimal('45000'))

    def test_stale_token_link_is_cancelled_and_replaced_at_token_amount(self):
        from onboarding.views import _setup_payment_bank_and_notify

        admission = _make_admission(
            email='stale_token_link@example.com',
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='online',
            payment_amount=Decimal('1000'),
            status='form_pending',
            razorpay_payment_link='https://razorpay.test/old',
            razorpay_payment_link_id='plink_old_token',
            payment_history=[{
                'event': 'payment_link_created',
                'amount': 1000,
                'razorpay_payment_link_id': 'plink_old_token',
                'status': 'pending',
            }],
        )

        with (
            patch('fees.razorpay_service.cancel_payment_link', return_value={'success': True}) as cancel_link,
            patch('fees.utils.select_bank_accounts_for_payment', return_value=[self.bank]),
            patch(
                'fees.razorpay_service.create_payment_link',
                return_value={'success': True, 'data': {'short_url': 'https://razorpay.test/token', 'id': 'plink_new_token'}},
            ) as create_link,
            patch('core.sender.send_email'),
            patch('chat.notifications.send_whatsapp_with_fallback'),
        ):
            _setup_payment_bank_and_notify(admission)

        cancel_link.assert_called_once_with('plink_old_token')
        self.assertEqual(create_link.call_args.kwargs['amount'], Decimal('5000'))
        admission.refresh_from_db()
        self.assertEqual(admission.razorpay_payment_link_id, 'plink_new_token')

    def test_online_link_amount_alone_does_not_create_pending_payment(self):
        from fees.models import Payment
        from onboarding.utils import sync_admission_payment

        admission = _make_admission(
            email='unpaid_online_link@example.com',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='online',
            payment_amount=Decimal('40000'),
            status='payment_pending',
        )

        self.assertIsNone(sync_admission_payment(admission))
        self.assertFalse(Payment.objects.filter(admission=admission).exists())

    def test_payment_choice_cash_or_cheque_skips_razorpay_link(self):
        from onboarding.views import _setup_payment_bank_and_notify

        for choice in ['cash', 'cheque']:
            admission = _make_admission(
                email=f'{choice}_test@example.com',
                phone_student='9876543299',
                course='cs_executive',
                group_module='all',
                batch_attempt='dec',
                attempt_year=2027,
                fee_structure=self.fee_structure,
                payment_type='full_payment',
                payment_choice=choice,
                status='form_pending',
            )

            with (
                patch('fees.utils.select_bank_accounts_for_payment', return_value=[self.bank]),
                patch('fees.razorpay_service.create_payment_link') as mock_create_link,
                patch('core.sender.send_email'),
                patch('chat.notifications.send_whatsapp_with_fallback') as mock_whatsapp,
            ):
                _setup_payment_bank_and_notify(admission)

            admission.refresh_from_db()
            mock_create_link.assert_not_called()
            self.assertIsNone(admission.razorpay_payment_link)
            self.assertEqual(admission.razorpay_payment_status, 'not_created')
            mock_whatsapp.assert_not_called()

    def test_offline_payment_never_sends_existing_razorpay_link(self):
        from onboarding.views import _setup_payment_bank_and_notify

        admission = _make_admission(
            email='offline_existing_link@example.com',
            phone_student='9876543287',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='cash',
            status='payment_pending',
            razorpay_payment_link='https://rzp.io/testlink',
            razorpay_payment_link_id='plink_existing',
        )

        with (
            patch('fees.utils.select_bank_accounts_for_payment', return_value=[self.bank]),
            patch('fees.razorpay_service.create_payment_link') as mock_create_link,
            patch('core.sender.send_email'),
            patch('chat.notifications.send_whatsapp_with_fallback') as mock_whatsapp,
        ):
            _setup_payment_bank_and_notify(admission)

        mock_create_link.assert_not_called()
        mock_whatsapp.assert_not_called()

    def test_repeated_offline_payment_setup_keeps_one_history_entry(self):
        from onboarding.views import AdmissionPaymentSetupView
        from rest_framework.test import APIRequestFactory

        admission = _make_admission(
            email='cash_setup_history@example.com',
            phone_student='9876543288',
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='cash',
            payment_amount=Decimal('5000'),
            status='form_pending',
        )
        factory = APIRequestFactory()
        view = AdmissionPaymentSetupView.as_view()

        with (
            patch('onboarding.views._assign_fee_structure'),
            patch('fees.utils.select_bank_accounts_for_payment', return_value=[self.bank]),
            patch('fees.razorpay_service.create_payment_link') as mock_create_link,
            patch('core.sender.send_email'),
            patch('chat.notifications.send_whatsapp_with_fallback'),
            patch('onboarding.notifications.send_payment_verification_whatsapp'),
            patch('core.utils.notify_users_by_role'),
        ):
            for _ in range(2):
                request = factory.post(
                    f'/api/admissions/{admission.id}/payment-setup/',
                    {'payment_choice': 'cash', 'payment_amount': '5000'},
                    format='json',
                )
                response = view(request, admission_id=admission.id)
                self.assertEqual(response.status_code, 200)

        admission.refresh_from_db()
        payment_entries = [
            entry for entry in admission.payment_history
            if entry.get('event') in {
                'offline_payment_selected',
                'payment_submitted',
                'payment_verified',
                'payment_approved',
                'payment_rejected',
            }
        ]
        self.assertEqual(len(payment_entries), 1)
        self.assertEqual(payment_entries[0]['event'], 'payment_submitted')
        mock_create_link.assert_not_called()

        admission.update_current_payment_history_entry(
            'payment_verified',
            {'status': 'level_1_approved', 'level': 1},
        )
        admission.refresh_from_db()
        admission.update_current_payment_history_entry(
            'payment_approved',
            {'status': 'verified', 'level': 2},
        )
        admission.refresh_from_db()
        self.assertEqual(len(admission.payment_history), 1)
        self.assertEqual(admission.payment_history[0]['event'], 'payment_approved')
        self.assertEqual(admission.payment_history[0]['status'], 'verified')

        from onboarding.utils import sync_admission_payment
        with (
            patch('onboarding.notifications.send_payment_verification_whatsapp'),
            patch('core.utils.notify_users_by_role'),
        ):
            sync_admission_payment(admission, force=True, new_payment=True)

        admission.refresh_from_db()
        self.assertEqual(
            sum(entry.get('event') == 'payment_submitted' for entry in admission.payment_history),
            1,
        )
        self.assertEqual(len(admission.payment_history), 2)

    def test_payment_verification_dispatches_template_without_text_fallback(self):
        from onboarding.notifications import send_payment_verification_whatsapp

        admission = _make_admission(
            fee_structure=self.fee_structure,
            payment_choice='cash',
            status='approval_pending',
        )
        approver = MagicMock(
            phone='+919876543210',
            id='approver-id',
            username='accountant',
            name='Test Accountant',
        )

        with patch('chat.notifications.send_whatsapp_template') as mock_send_template:
            send_payment_verification_whatsapp(admission, approver_user=approver)

        self.assertEqual(mock_send_template.call_count, 1)
        self.assertEqual(mock_send_template.call_args.kwargs['template_name'], 'payment_approve_reject')
        self.assertEqual(mock_send_template.call_args.kwargs['language_code'], 'en')
        self.assertNotIn('fallback_body', mock_send_template.call_args.kwargs)
        buttons = [
            component
            for component in mock_send_template.call_args.kwargs['components']
            if component.get('type') == 'button'
        ]
        self.assertEqual(
            [button['parameters'][0]['payload'] for button in buttons],
            [
                f'adm_pay_approve:{admission.id}',
                f'adm_pay_reject:{admission.id}',
            ],
        )

    def test_razorpay_payment_paid_updates_flags_and_history(self):
        from fees.razorpay_service import process_payment_link_paid_event
        from fees.models import Payment

        admission = _make_admission(
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='online',
            status='payment_pending',
            razorpay_payment_link='https://razorpay.test/pay_test',
            razorpay_payment_link_id='plink_test_pay',
        )
        pending_payment = Payment.objects.create(
            admission=admission,
            amount=Decimal('40000'),
            payment_mode='online',
            transaction_ref='',
            status='approval_pending',
            payment_date=timezone.now().date(),
        )

        payload = {
            'event': 'payment_link.paid',
            'payload': {
                'payment_link': {
                    'entity': {
                        'reference_id': f'ADM_{admission.id}_123456',
                        'amount_paid': 4000000,
                        'id': 'plink_test_pay',
                    }
                },
                'payment': {
                    'entity': {
                        'id': 'pay_rzp_99999',
                    }
                }
            }
        }

        with patch('fees.razorpay_service.send_admission_payment_notification'):
            res = process_payment_link_paid_event(payload)

        self.assertTrue(res.get('success'))
        admission.refresh_from_db()
        self.assertEqual(admission.status, 'enrolled')
        self.assertTrue(admission.is_paid)
        self.assertTrue(admission.is_razorpay_paid)
        self.assertEqual(admission.razorpay_payment_status, 'paid')
        self.assertEqual(admission.razorpay_payment_id, 'pay_rzp_99999')
        self.assertEqual(float(admission.remaining_fees), 0.0)
        from fees.models import Payment
        payment = Payment.objects.get(admission=admission, transaction_ref='pay_rzp_99999')
        self.assertEqual(payment.status, 'verified')
        self.assertEqual(payment.id, pending_payment.id)
        self.assertEqual(Payment.objects.filter(admission=admission).count(), 1)

        # Verify payment history contains payment_received or payment_approved
        history = admission.get_payment_history_list()
        received_event = next((e for e in history if e.get('event') in ('payment_received', 'payment_approved')), None)
        self.assertIsNotNone(received_event)
        self.assertIn(received_event['status'], ('paid', 'verified'))
        self.assertEqual(received_event['transaction_id'], 'pay_rzp_99999')

    def test_razorpay_retries_recover_enrolled_admission_and_are_idempotent(self):
        from fees.razorpay_service import process_payment_link_paid_event
        from fees.models import Payment

        admission = _make_admission(
            email='razorpay_recovery@example.com',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='online',
            status='enrolled',
            bank_account=self.bank,
        )
        payload = {
            'event': 'payment_link.paid',
            'payload': {
                'payment_link': {
                    'entity': {
                        'reference_id': f'ADM_{admission.id}_retry',
                        'amount_paid': 4000000,
                        'id': 'plink_recovery',
                    }
                },
                'payment': {
                    'entity': {'id': 'pay_rzp_recovery', 'amount': 4000000}
                },
            },
        }

        with (
            patch('onboarding.utils.send_student_login_credentials'),
            patch('onboarding.utils.send_parent_login_credentials'),
            patch('fees.services.send_payment_receipt'),
            patch('fees.razorpay_service.send_admission_payment_notification'),
            patch('fees.razorpay_service.transfer_payment_to_linked_account') as mock_transfer,
        ):
            first_result = process_payment_link_paid_event(payload, async_dispatch=False)
            retry_result = process_payment_link_paid_event(payload, async_dispatch=False)

        self.assertTrue(first_result['success'])
        self.assertTrue(retry_result['success'])
        mock_transfer.assert_called_once_with(
            'pay_rzp_recovery',
            Decimal('40000'),
            'acc_test_destination',
        )
        admission.refresh_from_db()
        student = Student.objects.get(admission=admission)
        payment = Payment.objects.get(admission=admission, transaction_ref='pay_rzp_recovery')

        self.assertEqual(admission.status, 'enrolled')
        self.assertEqual(payment.student, student)
        self.assertEqual(payment.amount, Decimal('40000'))
        self.assertEqual(admission.payment_amount, Decimal('40000'))
        self.assertEqual(
            sum(
                entry.get('transaction_id') == 'pay_rzp_recovery'
                for entry in admission.payment_history
            ),
            1,
        )

    def test_razorpay_paid_event_creates_student_with_optional_admission_fields_missing(self):
        from fees.razorpay_service import process_payment_link_paid_event

        admission = _make_admission(
            email='razorpay_optional_fields@example.com',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='online',
            status='payment_pending',
            surname=None,
            father_name=None,
            mother_name=None,
            category=None,
            phone_father=None,
            street=None,
            city=None,
            state=None,
            pincode=None,
        )
        payload = {
            'event': 'payment_link.paid',
            'payload': {
                'payment_link': {
                    'entity': {
                        'reference_id': f'ADM_{admission.id}_optional_fields',
                        'amount_paid': 4000000,
                        'id': 'plink_optional_fields',
                    }
                },
                'payment': {
                    'entity': {'id': 'pay_rzp_optional_fields', 'amount': 4000000}
                },
            },
        }

        with (
            patch('onboarding.utils.send_student_login_credentials'),
            patch('onboarding.utils.send_parent_login_credentials'),
            patch('fees.services.send_payment_receipt'),
            patch('fees.razorpay_service.send_admission_payment_notification'),
            patch('fees.razorpay_service.transfer_payment_to_linked_account'),
        ):
            result = process_payment_link_paid_event(payload)

        self.assertTrue(result['success'], result.get('error'))
        student = Student.objects.get(admission=admission)
        self.assertEqual(student.dob, admission.dob)
        self.assertEqual(student.surname, '')
        self.assertEqual(student.father_name, '')
        self.assertEqual(student.category, '')
        self.assertEqual(student.phone_father, admission.phone_student)

    def test_razorpay_payment_stays_verified_if_student_setup_fails(self):
        from fees.models import Payment
        from fees.razorpay_service import process_payment_link_paid_event

        admission = _make_admission(
            email='razorpay_student_setup_failure@example.com',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='online',
            status='payment_pending',
        )
        payload = {
            'event': 'payment_link.paid',
            'payload': {
                'payment_link': {
                    'entity': {
                        'reference_id': f'ADM_{admission.id}_student_failure',
                        'amount_paid': 4000000,
                        'id': 'plink_student_failure',
                    }
                },
                'payment': {
                    'entity': {'id': 'pay_rzp_student_failure', 'amount': 4000000}
                },
            },
        }

        with (
            patch(
                'onboarding.utils.AdmissionService._create_user_accounts',
                side_effect=RuntimeError('test account failure'),
            ),
            patch('fees.services.send_payment_receipt'),
            patch('fees.razorpay_service.send_admission_payment_notification'),
            patch('fees.razorpay_service.transfer_payment_to_linked_account'),
        ):
            result = process_payment_link_paid_event(payload)

        self.assertFalse(result['success'])
        self.assertIn('account could not be created', result['error'])
        payment = Payment.objects.get(admission=admission, transaction_ref='pay_rzp_student_failure')
        self.assertEqual(payment.status, 'verified')
        self.assertFalse(Student.objects.filter(admission=admission).exists())

    def test_razorpay_partial_and_final_captures_keep_actual_payment_amounts(self):
        from fees.razorpay_service import process_payment_link_paid_event
        from fees.models import Payment

        admission = _make_admission(
            email='razorpay_partial@example.com',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='online',
            status='payment_pending',
            payment_history=[{
                'event': 'payment_link_created',
                'amount': 5000,
                'razorpay_payment_link_id': 'plink_partial',
                'status': 'pending',
            }],
        )

        def make_payload(event, payment_id, cumulative_amount):
            return {
                'event': event,
                'payload': {
                    'payment_link': {
                        'entity': {
                            'reference_id': f'ADM_{admission.id}_partial',
                            'amount_paid': cumulative_amount,
                            'id': 'plink_partial',
                        }
                    },
                    'payment': {
                        'entity': {'id': payment_id, 'amount': 250000}
                    },
                },
            }

        with (
            patch('onboarding.utils.send_student_login_credentials'),
            patch('onboarding.utils.send_parent_login_credentials'),
            patch('fees.services.send_payment_receipt'),
            patch('fees.razorpay_service.send_admission_payment_notification'),
            patch('fees.razorpay_service.transfer_payment_to_linked_account'),
        ):
            partial_result = process_payment_link_paid_event(
                make_payload('payment_link.partially_paid', 'pay_rzp_partial', 250000)
            )
            admission.refresh_from_db()
            self.assertEqual(admission.status, 'payment_pending')
            self.assertFalse(Student.objects.filter(admission=admission).exists())
            partial_entry = next(
                entry for entry in admission.payment_history
                if entry.get('transaction_id') == 'pay_rzp_partial'
            )
            self.assertEqual(partial_entry['amount'], 2500)
            self.assertEqual(admission.payment_history[0]['status'], 'partially_paid')

            paid_payload = make_payload('payment_link.paid', 'pay_rzp_final', 500000)
            paid_result = process_payment_link_paid_event(paid_payload)
            retry_result = process_payment_link_paid_event(paid_payload)

        self.assertTrue(partial_result['success'])
        self.assertTrue(paid_result['success'])
        self.assertTrue(retry_result['success'])
        admission.refresh_from_db()
        self.assertEqual(admission.status, 'enrolled')
        self.assertTrue(Student.objects.filter(admission=admission).exists())
        self.assertEqual(admission.payment_amount, Decimal('5000'))
        self.assertEqual(admission.payment_history[0]['status'], 'paid')
        final_entry = next(
            entry for entry in admission.payment_history
            if entry.get('transaction_id') == 'pay_rzp_final'
        )
        self.assertEqual(final_entry['amount'], 2500)
        self.assertEqual(final_entry['amount_paid'], 5000)
        self.assertEqual(
            list(
                Payment.objects.filter(admission=admission)
                .order_by('transaction_ref')
                .values_list('transaction_ref', 'amount')
            ),
            [
                ('pay_rzp_final', Decimal('2500')),
                ('pay_rzp_partial', Decimal('2500')),
            ],
        )
        self.assertEqual(
            sum(
                entry.get('transaction_id') == 'pay_rzp_final'
                for entry in admission.payment_history
            ),
            1,
        )

    def test_total_fees_and_remaining_fees_calculation(self):
        # 1. Full payment not yet paid
        admission = _make_admission(
            fee_structure=self.fee_structure,
            group_module='all',
            payment_type='full_payment',
            payment_choice='cash',
            status='form_pending',
        )
        self.assertEqual(float(admission.total_fees), 40000.0)
        self.assertEqual(float(admission.remaining_fees), 40000.0)

        # 2. Token payment with token_amount = 5000
        admission_token = _make_admission(
            email='token_test@example.com',
            phone_student='9876543200',
            fee_structure=self.fee_structure,
            group_module='all',
            payment_type='token',
            payment_choice='online',
            status='form_pending',
        )
        self.assertEqual(float(admission_token.total_fees), 40000.0)
        self.assertEqual(float(admission_token.remaining_fees), 35000.0)  # 40000 - 5000 token

        # 3. Module 1 and Module 2 specific total_fees and remaining_fees (for token and full_payment)
        for payment_type, exp_rem_m1, exp_rem_m2, exp_rem_both in (
            ('token', Decimal('15000'), Decimal('20000'), Decimal('35000')),
            ('full_payment', Decimal('20000'), Decimal('25000'), Decimal('40000')),
        ):
            adm_m1 = _make_admission(
                email=f'm1_{payment_type}@example.com',
                phone_student='9876543219',
                fee_structure=self.fee_structure,
                group_module='module_1',
                payment_type=payment_type,
                payment_choice='online',
                icsi_fees_payment='pay_yourself',
                status='form_pending',
            )
            self.assertEqual(adm_m1.total_fees, Decimal('20000'))
            self.assertEqual(adm_m1.remaining_fees, exp_rem_m1)

            adm_m2 = _make_admission(
                email=f'm2_{payment_type}@example.com',
                phone_student='9876543229',
                fee_structure=self.fee_structure,
                group_module='module_2',
                payment_type=payment_type,
                payment_choice='online',
                icsi_fees_payment='pay_yourself',
                status='form_pending',
            )
            self.assertEqual(adm_m2.total_fees, Decimal('25000'))
            self.assertEqual(adm_m2.remaining_fees, exp_rem_m2)

            adm_both = _make_admission(
                email=f'both_{payment_type}@example.com',
                phone_student='9876543239',
                fee_structure=self.fee_structure,
                group_module='both',
                payment_type=payment_type,
                payment_choice='online',
                icsi_fees_payment='pay_yourself',
                status='form_pending',
            )
            self.assertEqual(adm_both.total_fees, Decimal('40000'))
            self.assertEqual(adm_both.remaining_fees, exp_rem_both)

    def test_icsi_payment_choice_sets_razorpay_amount_and_fee_totals(self):
        from onboarding.views import _setup_payment_bank_and_notify

        fee_structure = FeeStructure.objects.create(
            name='ICSI Choice Test',
            course=self.course,
            level=self.level,
            group_module='all',
            institute_fees_all_modules=50000,
            total_amount=50000,
            icsi_registration_fees=5000,
            is_active=True,
        )
        admission = _make_admission(
            email='icsi_payment_choice@example.com',
            fee_structure=fee_structure,
            group_module='all',
            payment_type='full_payment',
            payment_choice='online',
            icsi_fees_payment='pay_yourself',
            status='form_pending',
        )

        with (
            patch('fees.utils.select_bank_accounts_for_payment', return_value=[self.bank]),
            patch(
                'fees.razorpay_service.create_payment_link',
                return_value={
                    'success': True,
                    'data': {'short_url': 'https://razorpay.test/icsi', 'id': 'plink_icsi'},
                },
            ) as mock_create_link,
            patch('core.sender.send_email'),
            patch('chat.notifications.send_whatsapp_with_fallback'),
        ):
            _setup_payment_bank_and_notify(admission)

        admission.refresh_from_db()
        self.assertEqual(admission.total_fees, Decimal('50000'))
        self.assertEqual(admission.payment_amount, Decimal('50000'))
        self.assertEqual(mock_create_link.call_args.kwargs['amount'], Decimal('50000'))

        student_user = User.objects.create_user(
            username='icsi_payment_student',
            email=admission.email,
            password='test-password',
            role='student',
        )
        from students.utils import StudentService
        with patch('fees.services.send_payment_receipt'):
            student = StudentService.create_from_admission(admission, student_user)
        student_fee = StudentFee.objects.get(student=student)
        self.assertEqual(student_fee.total_amount, Decimal('50000'))

        institute_paid_admission = _make_admission(
            email='icsi_through_institute@example.com',
            fee_structure=fee_structure,
            group_module='all',
            icsi_fees_payment='pay_through_institute',
        )
        self.assertEqual(institute_paid_admission.total_fees, Decimal('50000'))

        # CSEET full syllabus token payment ignores ICSI fees for both choices
        cseet_fs = FeeStructure.objects.create(
            name='CSEET_JUNE_27_TEST',
            course=self.course,
            level=self.level,
            attempt='june',
            year=2027,
            institute_fees_all_modules=50000,
            total_amount=50000,
            icsi_registration_fees=7500,
            icsi_exam_fees=1500,
            token_amount=10000,
            is_active=True,
        )
        for icsi_choice in ('pay_yourself', 'pay_through_institute'):
            cseet_adm = _make_admission(
                email=f'cseet_{icsi_choice}@example.com',
                phone_student='9876543240',
                course='cseet',
                batch_attempt='june',
                attempt_year=2027,
                fee_structure=cseet_fs,
                group_module='full',
                payment_type='token',
                payment_choice='online',
                icsi_fees_payment=icsi_choice,
                status='form_pending',
            )
            self.assertEqual(cseet_adm.total_fees, Decimal('50000'))
            self.assertEqual(cseet_adm.remaining_fees, Decimal('40000'))

    def test_payment_history_token_fee_details(self):
        admission = _make_admission(
            fee_structure=self.fee_structure,
            group_module='all',
            payment_type='token',
            payment_choice='online',
            status='form_pending',
        )
        history = admission.get_payment_history_list()
        # Even with synthesized or explicit history, fee info is present
        self.assertTrue(len(history) >= 0)
        # Add an entry and verify token details
        admission.add_payment_history_entry('test_entry', {'status': 'pending'})
        history = admission.get_payment_history_list()
        entry = history[0]
        self.assertEqual(entry['payment_type'], 'token')
        self.assertEqual(entry['payment_type_display'], 'Token Payment')
        self.assertEqual(entry['total_fees'], 40000.0)
        self.assertEqual(entry['token_amount'], 5000.0)
        self.assertEqual(entry['remaining_fees'], 35000.0)
        self.assertIn("15 days", entry['terms_note'])
        self.assertIsNotNone(entry['date'])

    def test_payment_history_without_fee_structure(self):
        admission = _make_admission(
            fee_structure=None,
            email='no_fee_structure@example.com',
            phone_student='9876543201',
            payment_type='token',
            status='form_pending',
        )
        admission.add_payment_history_entry('test_entry', {'status': 'pending'})

        history = admission.get_payment_history_list()

        self.assertEqual(history[0]['total_fees'], 0.0)
        self.assertEqual(history[0]['token_amount'], 0.0)
        self.assertEqual(history[0]['remaining_fees'], 0.0)

    def test_payment_history_offline_check_proof_and_dates(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from onboarding.views import AdmissionPaymentSubmitView
        from rest_framework.test import APIRequestFactory

        from io import BytesIO
        from PIL import Image

        img_io = BytesIO()
        img = Image.new('RGB', (50, 50), color='white')
        img.save(img_io, format='PNG')
        img_io.seek(0)

        screenshot = SimpleUploadedFile(
            'cheque_receipt.png',
            img_io.read(),
            content_type='image/png',
        )
        admission = _make_admission(
            email='cheque_proof@example.com',
            phone_student='9876543202',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='cheque',
            status='payment_pending',
        )

        factory = APIRequestFactory()
        request = factory.post(
            f'/api/admissions/{admission.id}/payment/',
            {
                'payment_screenshot': screenshot,
                'transaction_id': 'CHQ-998877',
                'payment_amount': '40000',
                'payment_note': 'Cheque deposited in SBI branch',
            },
            format='multipart',
        )

        response = AdmissionPaymentSubmitView.as_view()(request, admission_id=admission.id)
        self.assertEqual(response.status_code, 200)

        admission.refresh_from_db()
        history = admission.get_payment_history_list()
        self.assertTrue(len(history) >= 1)

        submitted_entry = next((e for e in history if e.get('event') == 'payment_submitted'), None)
        self.assertIsNotNone(submitted_entry)
        self.assertEqual(submitted_entry['payment_choice'], 'cheque')
        self.assertEqual(submitted_entry['transaction_id'], 'CHQ-998877')
        self.assertIsNotNone(submitted_entry['payment_screenshot'])
        self.assertIn('cheque_receipt', submitted_entry['payment_screenshot'])
        self.assertIsNotNone(submitted_entry['date'])
        self.assertEqual(submitted_entry['payment_type'], 'full_payment')
        self.assertEqual(submitted_entry['total_fees'], 40000.0)

    def test_cash_payment_approval_in_student_fees(self):
        """
        When student pays via cash:
        1. Payment arrives in Student Fees with status='approval_pending'.
        2. Admission.is_paid is False before approval.
        3. Approving via PaymentVerifyView marks payment as 'verified'.
        4. Admission.is_paid becomes True and 'payment_approved' is logged in payment_history.
        """
        from decimal import Decimal
        from students.utils import StudentService
        from fees.views import PaymentVerifyView
        from fees.models import Payment

        admission = _make_admission(
            email='cash_student@example.com',
            phone_student='9876543203',
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='cash',
            payment_amount=Decimal('5000'),
            status='payment_pending',
        )

        user = User.objects.create(
            email='cash_student@example.com',
            username='cash_student_usr',
            role='student',
        )

        student = StudentService.create_from_admission(admission, user, self.counsellor)
        self.assertIsNotNone(student)

        # 1. Payment arrives in Student Fees with status='approval_pending'
        payment = Payment.objects.filter(student=student).first()
        self.assertIsNotNone(payment, "Payment record should be created in Student Fees.")
        self.assertEqual(payment.status, 'approval_pending')
        self.assertEqual(payment.payment_mode, 'cash')
        self.assertEqual(payment.amount, Decimal('5000'))

        # 2. Admission is not paid yet
        admission.refresh_from_db()
        self.assertFalse(admission.is_paid)

        # 3. Accountant/Admin approves payment via PaymentVerifyView
        factory = APIRequestFactory()
        request = factory.post(
            f'/api/v1/payments/{payment.id}/verify/',
            {'status': 'verified'},
            format='json',
        )
        force_authenticate(request, user=self.super_admin)

        response = PaymentVerifyView.as_view()(request, pk=payment.id)
        self.assertEqual(response.status_code, 200)

        # 4. Payment is verified and admission payment is approved
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'verified')
        self.assertIsNotNone(payment.verified_at)

        admission.refresh_from_db()
        self.assertTrue(admission.is_paid)

        history = admission.get_payment_history_list()
        approved_entry = next((e for e in history if e.get('event') == 'payment_approved'), None)
        self.assertIsNotNone(approved_entry, "payment_approved event should be logged in history.")
        self.assertEqual(approved_entry['status'], 'verified')
        self.assertEqual(approved_entry['payment_choice'], 'cash')
        self.assertEqual(approved_entry['amount'], 5000.0)

    def test_cheque_payment_approval_in_student_fees(self):
        """
        When student pays via cheque:
        1. Payment arrives in Student Fees with status='approval_pending'.
        2. Approving via PaymentVerifyView marks payment verified and updates remaining fees.
        """
        from decimal import Decimal
        from students.utils import StudentService
        from fees.views import PaymentVerifyView
        from fees.models import Payment

        admission = _make_admission(
            email='cheque_student@example.com',
            phone_student='9876543204',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='cheque',
            payment_amount=Decimal('40000'),
            transaction_id='CHQ-123456',
            status='payment_pending',
        )

        user = User.objects.create(
            email='cheque_student@example.com',
            username='cheque_student_usr',
            role='student',
        )

        student = StudentService.create_from_admission(admission, user, self.counsellor)
        self.assertIsNotNone(student)

        payment = Payment.objects.filter(student=student).first()
        self.assertIsNotNone(payment)
        self.assertEqual(payment.status, 'approval_pending')
        self.assertEqual(payment.payment_mode, 'cheque')
        self.assertEqual(payment.amount, Decimal('40000'))

        # Admission is not paid yet
        admission.refresh_from_db()
        self.assertFalse(admission.is_paid)

        # Approve payment
        factory = APIRequestFactory()
        request = factory.post(
            f'/api/v1/payments/{payment.id}/verify/',
            {'status': 'verified'},
            format='json',
        )
        force_authenticate(request, user=self.super_admin)

        response = PaymentVerifyView.as_view()(request, pk=payment.id)
        self.assertEqual(response.status_code, 200)

        payment.refresh_from_db()
        self.assertEqual(payment.status, 'verified')

        admission.refresh_from_db()
        self.assertTrue(admission.is_paid)
        self.assertEqual(admission.remaining_fees, Decimal('0'))

        history = admission.get_payment_history_list()
        approved_entry = next((e for e in history if e.get('event') == 'payment_approved'), None)
        self.assertIsNotNone(approved_entry)
        self.assertEqual(approved_entry['payment_choice'], 'cheque')
        self.assertEqual(approved_entry['status'], 'verified')

    def test_two_level_payment_approval_workflow(self):
        """
        Tests the 2-level admission payment approval:
          Level 1: Accountant approves -> status becomes 'approved' (payment_verified)
          Level 2: Super Admin approves -> status becomes 'enrolled' (payment_approved)
        """
        from onboarding.views import AdmissionApproveView

        admission = _make_admission(
            email='twolevel@example.com',
            phone_student='9876543205',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='cheque',
            payment_amount=Decimal('40000'),
            transaction_id='CHQ-2LEVEL-1',
            status='approval_pending',
        )

        factory = APIRequestFactory()

        # Step 0: Unauthorized role (counsellor) should get 403 Forbidden
        req_counsellor = factory.post(f'/api/admissions/{admission.id}/approve/', {}, format='json')
        force_authenticate(req_counsellor, user=self.counsellor)
        res_counsellor = AdmissionApproveView.as_view()(req_counsellor, admission_id=admission.id)
        self.assertEqual(res_counsellor.status_code, 403)

        # Step 1: Super Admin attempting approval before Accountant gets 400 (requires Level 1 first)
        req_sa_early = factory.post(f'/api/admissions/{admission.id}/approve/', {}, format='json')
        force_authenticate(req_sa_early, user=self.super_admin)
        res_sa_early = AdmissionApproveView.as_view()(req_sa_early, admission_id=admission.id)
        self.assertEqual(res_sa_early.status_code, 400)
        self.assertIn('Level 1 approval by an Accountant is required', res_sa_early.data['message'])

        # Step 2: Accountant performs Level 1 approval -> status becomes 'approved'
        req_acct = factory.post(f'/api/admissions/{admission.id}/approve/', {'note': 'Cheque verified by Accountant'}, format='json')
        force_authenticate(req_acct, user=self.accountant)
        with patch('core.utils.notify_users_by_role'):
            res_acct = AdmissionApproveView.as_view()(req_acct, admission_id=admission.id)
        self.assertEqual(res_acct.status_code, 200)

        admission.refresh_from_db()
        self.assertEqual(admission.status, 'approved')
        history = admission.get_payment_history_list()
        l1_entry = next((e for e in history if e.get('event') == 'payment_verified'), None)
        self.assertIsNotNone(l1_entry)
        self.assertEqual(l1_entry['level'], 1)
        self.assertEqual(l1_entry['approver_role'], 'accountant')
        self.assertEqual(l1_entry['payment_choice'], 'cheque')

        # Step 3: Accountant cannot perform Level 2 approval -> 403 Forbidden
        req_acct_l2 = factory.post(f'/api/admissions/{admission.id}/approve/', {}, format='json')
        force_authenticate(req_acct_l2, user=self.accountant)
        res_acct_l2 = AdmissionApproveView.as_view()(req_acct_l2, admission_id=admission.id)
        self.assertEqual(res_acct_l2.status_code, 403)
        self.assertIn('Super Admin', res_acct_l2.data['message'])

        # Step 4: Super Admin performs Level 2 approval -> status becomes 'enrolled'
        req_sa_final = factory.post(f'/api/admissions/{admission.id}/approve/', {'note': 'Final admission approval'}, format='json')
        force_authenticate(req_sa_final, user=self.super_admin)
        with (
            patch('onboarding.services.AdmissionService.update_status') as mock_update_status,
            patch('students.utils.StudentService.create_from_admission') as mock_create_student,
        ):
            mock_student = MagicMock()
            mock_student.admission_number = 'ADM-2027-001'
            mock_create_student.return_value = mock_student

            # Mock student user account lookup
            with patch('auth_user.models.User.objects.filter') as mock_user_filter:
                mock_user_filter.return_value.first.return_value = MagicMock()
                res_sa_final = AdmissionApproveView.as_view()(req_sa_final, admission_id=admission.id)

        self.assertEqual(res_sa_final.status_code, 200)
        self.assertIn('Level 2 final approval completed by Super Admin', res_sa_final.data['message'])

    def test_payment_approve_reject_template_components(self):
        """
        Validates that build_payment_approve_reject_components produces:
          - Header: IMAGE with screenshot URL
          - Body: 10 parameters (Student Name, Admission ID, Course Type, Module, Attempt,
                                Payment Type, Payment Mode, Payment Amount, Transaction ID / Cheque No.,
                                Payment Submitted At)
          - 2 Quick Reply Buttons: Approve (adm_pay_approve:<id>), Reject (adm_pay_reject:<id>)
        """
        from onboarding.notifications import build_payment_approve_reject_components

        admission = _make_admission(
            first_name='Kavita',
            surname='Sharma',
            email='kavita@example.com',
            phone_student='9876543290',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='cheque',
            payment_amount=Decimal('40000'),
            transaction_id='CHQ-KAVITA-01',
            status='approval_pending',
        )

        components, fallback_body = build_payment_approve_reject_components(admission)

        # Header component verification
        header = next((c for c in components if c.get('type') == 'header'), None)
        self.assertIsNotNone(header, "Header component must be present")
        self.assertEqual(header['parameters'][0]['type'], 'image')
        self.assertIn('image', header['parameters'][0])

        # Body component verification (10 parameters)
        body = next((c for c in components if c.get('type') == 'body'), None)
        self.assertIsNotNone(body, "Body component must be present")
        params = body['parameters']
        self.assertEqual(len(params), 10, "Body must have exactly 10 parameters")

        self.assertIn('Kavita Sharma', params[0]['text'])       # {{1}} Student Name
        self.assertEqual(str(admission.id), params[1]['text'])  # {{2}} Admission ID
        self.assertTrue(len(params[2]['text']) > 0)             # {{3}} Course Type
        self.assertTrue(len(params[3]['text']) > 0)             # {{4}} Module
        self.assertTrue(len(params[4]['text']) > 0)             # {{5}} Attempt
        self.assertTrue(len(params[5]['text']) > 0)             # {{6}} Payment Type
        self.assertIn('Cheque', params[6]['text'])              # {{7}} Payment Mode (Cheque)
        self.assertIn('40,000', params[7]['text'])              # {{8}} Payment Amount
        self.assertIn('CHQ-KAVITA-01', params[8]['text'])       # {{9}} Transaction ID / Cheque No.
        self.assertTrue(len(params[9]['text']) > 0)             # {{10}} Submitted At

        # Buttons verification (Approve and Reject)
        buttons = [c for c in components if c.get('type') == 'button']
        self.assertEqual(len(buttons), 2, "Must have exactly 2 buttons")
        self.assertEqual(buttons[0]['sub_type'], 'quick_reply')
        self.assertEqual(buttons[0]['index'], '0')
        self.assertEqual(buttons[0]['parameters'][0]['payload'], f"adm_pay_approve:{admission.id}")

        self.assertEqual(buttons[1]['sub_type'], 'quick_reply')
        self.assertEqual(buttons[1]['index'], '1')
        self.assertEqual(buttons[1]['parameters'][0]['payload'], f"adm_pay_reject:{admission.id}")

        # Fallback body verification
        self.assertIn("FEE PAYMENT VERIFICATION", fallback_body)
        self.assertIn("Student Name: Kavita Sharma", fallback_body)
        self.assertIn(f"Admission ID: {admission.id}", fallback_body)
        self.assertIn("Payment Mode: Cheque", fallback_body)
        self.assertIn("APPROVE", fallback_body)
        self.assertIn("REJECT", fallback_body)

    def test_payment_approve_reject_whatsapp_webhook_flow(self):
        """
        Tests the complete 2-level approval webhook flow triggered via WhatsApp button replies:
          1. Accountant clicks Approve -> Level 1 approved
          2. Super Admin clicks Approve -> Level 2 approved & student enrolled
          3. Unauthorized user receives rejection message
        """
        from onboarding.notifications import handle_admission_payment_whatsapp_approval

        admission = _make_admission(
            first_name='Rohan',
            surname='Mehta',
            email='rohan@example.com',
            phone_student='9876543291',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='cheque',
            payment_amount=Decimal('40000'),
            transaction_id='CHQ-ROHAN-01',
            status='approval_pending',
        )

        # Set phone numbers on test users
        self.accountant.phone = '919888888881'
        self.accountant.save()
        self.super_admin.phone = '919888888882'
        self.super_admin.save()
        self.counsellor.phone = '919888888883'
        self.counsellor.save()

        # Step 0: Unauthorized role (counsellor) clicks Approve
        with patch('chat.notifications.send_whatsapp_text') as mock_send_wa:
            handled = handle_admission_payment_whatsapp_approval(
                sender_wa_id='919888888883',
                payload_str=f'adm_pay_approve:{admission.id}',
            )
            self.assertTrue(handled)
            mock_send_wa.assert_called_once()
            self.assertIn("Unauthorized", mock_send_wa.call_args[1]['body'])

        # Step 1: Accountant clicks Approve -> Level 1 approved
        with (
            patch('chat.notifications.send_whatsapp_text') as mock_send_wa,
            patch('onboarding.notifications.send_payment_verification_whatsapp') as mock_send_l2,
        ):
            handled = handle_admission_payment_whatsapp_approval(
                sender_wa_id='919888888881',
                payload_str=f'adm_pay_approve:{admission.id}',
            )
            self.assertTrue(handled)
            admission.refresh_from_db()
            self.assertEqual(admission.status, 'approved')
            mock_send_wa.assert_called_once()
            self.assertIn("Level 1 payment approval completed", mock_send_wa.call_args[1]['body'])
            mock_send_l2.assert_called_once_with(admission, level=2)

        # Create student user for profile generation
        User.objects.create(
            username='test_student_rohan',
            email='rohan@example.com',
            role='student',
            is_active=True,
        )

        # Step 2: Super Admin clicks Approve -> Level 2 approved & student enrolled
        with (
            patch('chat.notifications.send_whatsapp_text') as mock_send_wa,
            patch('students.utils.StudentService.create_from_admission') as mock_create_student,
        ):
            mock_student = MagicMock()
            mock_student.admission_number = 'ADM-2027-099'
            mock_create_student.return_value = mock_student

            handled = handle_admission_payment_whatsapp_approval(
                sender_wa_id='919888888882',
                payload_str=f'adm_pay_approve:{admission.id}',
            )
            self.assertTrue(handled)
            admission.refresh_from_db()
            self.assertEqual(admission.status, 'enrolled')
            mock_send_wa.assert_called_once()
            self.assertIn("enrolled", mock_send_wa.call_args[1]['body'])

    def test_payment_approve_reject_with_image_screenshot(self):
        """Validates that build_payment_approve_reject_components keeps valid image URLs in header."""
        from onboarding.notifications import build_payment_approve_reject_components

        admission = _make_admission(
            first_name='Sunita',
            surname='Patel',
            email='sunita@example.com',
            phone_student='9876543291',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='cheque',
            payment_amount=Decimal('40000'),
            transaction_id='CHQ-SUNITA-01',
            status='approval_pending',
        )
        admission.payment_screenshot = 'https://example.com/receipt.jpeg'

        components, fallback_body = build_payment_approve_reject_components(admission)
        header = next((c for c in components if c.get('type') == 'header'), None)
        self.assertIsNotNone(header)
        self.assertEqual(header['parameters'][0]['image']['link'], 'https://example.com/receipt.jpeg')
        self.assertIn('https://example.com/receipt.jpeg', fallback_body)

    def test_payment_approve_reject_with_pdf_screenshot_falls_back_to_placeholder_image(self):
        """Validates that build_payment_approve_reject_components falls back to placeholder image for PDF in header."""
        from onboarding.notifications import build_payment_approve_reject_components

        admission = _make_admission(
            first_name='Vikas',
            surname='Kumar',
            email='vikas@example.com',
            phone_student='9876543292',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='cheque',
            payment_amount=Decimal('40000'),
            transaction_id='CHQ-VIKAS-01',
            status='approval_pending',
        )
        admission.payment_screenshot = 'https://example.com/receipt.pdf'

        components, fallback_body = build_payment_approve_reject_components(admission)
        header = next((c for c in components if c.get('type') == 'header'), None)
        self.assertIsNotNone(header)
        self.assertIn('payment_receipt_placeholder.png', header['parameters'][0]['image']['link'])
        self.assertIn('https://example.com/receipt.pdf', fallback_body)

    def test_sync_admission_payment_triggers_whatsapp_when_screenshot_submitted_even_if_already_pending(self):
        """Validates that sync_admission_payment dispatches Level 1 notification when payment proof is submitted with force=True."""
        from onboarding.utils import sync_admission_payment

        admission = _make_admission(
            first_name='Rahul',
            surname='Verma',
            email='rahul@example.com',
            phone_student='9876543293',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='cheque',
            payment_amount=Decimal('40000'),
            transaction_id='CHQ-RAHUL-01',
            status='approval_pending',
        )
        admission.payment_screenshot = 'https://example.com/rahul_receipt.png'
        admission.save()

        with patch('onboarding.notifications.send_payment_verification_whatsapp') as mock_send_l1:
            sync_admission_payment(admission, force=True)
            mock_send_l1.assert_called_once_with(admission, level=1)

    def test_razorpay_link_payment_auto_approves_and_prevents_downgrade(self):
        """
        When an admission fee is paid via Razorpay link (via webhook or live sync),
        the payment is automatically verified, admission is enrolled, and subsequent
        setup/sync calls do not regenerate a pending link or downgrade status.
        """
        from onboarding.views import _setup_payment_bank_and_notify
        from onboarding.utils import sync_admission_payment
        from fees.razorpay_service import sync_admission_razorpay_status
        from fees.models import Payment

        admission = _make_admission(
            first_name='Aarav',
            surname='Shah',
            email='aarav_rp@example.com',
            phone_student='9876543294',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='online',
            payment_amount=Decimal('40000'),
            status='payment_pending',
            razorpay_payment_link='https://rzp.io/i/plink_aarav123',
            razorpay_payment_link_id='plink_aarav123',
            payment_history=[{
                'event': 'payment_link_created',
                'payment_choice': 'online',
                'amount': 40000.0,
                'razorpay_payment_link': 'https://rzp.io/i/plink_aarav123',
                'razorpay_payment_link_id': 'plink_aarav123',
                'status': 'payment_pending',
            }],
        )

        mock_rp_link_data = {
            'success': True,
            'data': {
                'id': 'plink_aarav123',
                'reference_id': f'ADM_{admission.id}_1732948274',
                'short_url': 'https://rzp.io/i/plink_aarav123',
                'amount': 40000.0,
                'amount_paid': 40000.0,
                'status': 'paid',
                'payments': [
                    {'payment_id': 'pay_AARAV999', 'amount': 4000000, 'status': 'captured'}
                ],
            },
        }

        with (
            patch('fees.razorpay_service.fetch_payment_link', return_value=mock_rp_link_data),
            patch('fees.razorpay_service.is_razorpay_enabled', return_value=True),
            patch('fees.razorpay_service._dispatch_adm_post_payment_tasks') as mock_async_dispatch,
            patch('onboarding.utils.send_student_login_credentials'),
            patch('onboarding.utils.send_parent_login_credentials'),
            patch('fees.services.send_payment_receipt'),
            patch('onboarding.notifications.send_new_admission_completed_notification'),
        ):
            synced = sync_admission_razorpay_status(admission, async_dispatch=True)
            self.assertTrue(synced)
            mock_async_dispatch.assert_called_once()

        admission.refresh_from_db()
        self.assertEqual(admission.status, 'enrolled')
        self.assertTrue(admission.is_razorpay_paid)
        self.assertTrue(admission.is_paid)
        self.assertEqual(admission.razorpay_payment_id, 'pay_AARAV999')
        self.assertIsNone(admission.razorpay_payment_link)

        payment = Payment.objects.filter(admission=admission).first()
        self.assertIsNotNone(payment)
        self.assertEqual(payment.status, 'verified')
        self.assertEqual(payment.amount, Decimal('40000'))

        history = admission.get_payment_history_list()
        approved_entries = [e for e in history if e.get('event') == 'payment_approved' and e.get('status') == 'verified']
        self.assertEqual(len(approved_entries), 1)

        # Subsequent setup or sync calls must not create a new link or downgrade status to approval_pending
        with patch('fees.razorpay_service.create_payment_link') as mock_create_link:
            _setup_payment_bank_and_notify(admission)
            mock_create_link.assert_not_called()

        sync_admission_payment(admission)
        admission.refresh_from_db()
        self.assertEqual(admission.status, 'enrolled')
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'verified')

    def test_incomplete_inquiry_admission_load_and_personal_info_save_does_not_create_razorpay_link(self):
        """
        Regression test: loading an incomplete admission created from an inquiry form
        and saving personal info (even with pre-filled course/batch_attempt/group_module
        or via POST) before choosing payment_type/payment_choice must NOT silently
        assign a fee_structure or generate a Razorpay link.
        """
        from onboarding.views import AdmissionDetailView, AdmissionPaymentSetupView, _setup_payment_bank_and_notify

        cseet_course = Course.objects.create(name='CSEET', code='CSEET-INQ')
        cseet_level = CourseLevel.objects.create(course=cseet_course, name='CSEET')
        inferred_fs = FeeStructure.objects.create(
            name='CSEET Default 60k',
            course=cseet_course,
            level=cseet_level,
            attempt='june',
            year=timezone.now().year,
            institute_fees_all_modules=60000,
            total_amount=60000,
            token_amount=15000,
            is_active=True,
        )

        # Mimic an Admission auto-created from an inquiry form
        admission = _make_admission(
            email='inquiry_incomplete@example.com',
            phone_student='9876543295',
            course='cseet',
            group_module='full',
            batch_attempt='june',
            fee_structure=None,
            payment_type=None,
            payment_choice=None,
            payment_amount=None,
            status='form_pending',
        )

        factory = APIRequestFactory()
        detail_view = AdmissionDetailView.as_view()
        setup_view = AdmissionPaymentSetupView.as_view()

        # 1. GET incomplete admission must NOT auto-assign fee_structure in DB
        get_res = detail_view(factory.get(f'/api/admissions/{admission.admission_code}/'), admission_id=admission.admission_code)
        self.assertEqual(get_res.status_code, 200)
        admission.refresh_from_db()
        self.assertIsNone(admission.fee_structure_id)
        self.assertEqual(admission.status, 'form_pending')

        # 2. Saving personal info via PATCH (including pre-filled inquiry fields) must NOT create a link
        with (
            patch('fees.utils.select_bank_accounts_for_payment', return_value=[self.bank]),
            patch('fees.razorpay_service.create_payment_link') as mock_create_link,
            patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa,
        ):
            patch_res = detail_view(
                factory.patch(
                    f'/api/admissions/{admission.admission_code}/',
                    {
                        'first_name': 'Tulsi',
                        'surname': 'Kerai',
                        'course': 'cseet',
                        'batch_attempt': 'june',
                        'group_module': 'full',
                    },
                    format='json',
                ),
                admission_id=admission.admission_code,
            )
            self.assertEqual(patch_res.status_code, 200)
            mock_create_link.assert_not_called()
            mock_wa.assert_not_called()

            # 3. Saving personal info via POST without payment_type/payment_choice also must NOT create a link
            post_res = detail_view(
                factory.post(
                    f'/api/admissions/{admission.admission_code}/',
                    {'first_name': 'Tulsi', 'surname': 'Kerai'},
                    format='json',
                ),
                admission_id=admission.admission_code,
            )
            self.assertEqual(post_res.status_code, 200)
            mock_create_link.assert_not_called()
            mock_wa.assert_not_called()

            # 4. Direct call to _setup_payment_bank_and_notify with payment_type=None is a no-op
            _setup_payment_bank_and_notify(admission)
            mock_create_link.assert_not_called()

        admission.refresh_from_db()
        self.assertIsNone(admission.fee_structure_id)
        self.assertIsNone(admission.razorpay_payment_link)
        self.assertEqual(admission.status, 'form_pending')

        # 5. Explicitly generating token payment link via /setup/ creates ONLY the ₹15,000 token link
        with (
            patch('fees.utils.select_bank_accounts_for_payment', return_value=[self.bank]),
            patch(
                'fees.razorpay_service.create_payment_link',
                return_value={'success': True, 'data': {'short_url': 'https://rzp.io/rzp/token15k', 'id': 'plink_token15k'}},
            ) as mock_create_link,
            patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa,
        ):
            setup_res = setup_view(
                factory.post(
                    f'/api/admissions/{admission.admission_code}/setup/',
                    {
                        'fee_structure': str(inferred_fs.id),
                        'payment_type': 'token',
                        'payment_choice': 'online',
                    },
                    format='json',
                ),
                admission_id=admission.admission_code,
            )
            self.assertEqual(setup_res.status_code, 200)
            mock_create_link.assert_called_once()
            self.assertEqual(mock_create_link.call_args.kwargs['amount'], Decimal('15000'))
            self.assertEqual(mock_wa.call_count, 2)
            sent_to = [c.kwargs['to'] for c in mock_wa.call_args_list]
            self.assertEqual(sent_to, ['919876543295', '919876543211'])

    def test_cancelled_full_payment_link_keeps_original_amount_in_history_after_token_switch(self):
        admission = _make_admission(
            email='cancelled_history_amt@example.com',
            phone_student='9876543296',
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='online',
            payment_amount=Decimal('5000'),
            status='payment_pending',
            razorpay_payment_link='https://rzp.io/rzp/new5k',
            razorpay_payment_link_id='plink_new5k',
            payment_history=[
                {
                    'event': 'payment_link_created',
                    'payment_choice': 'online',
                    'amount': 40000.0,
                    'razorpay_payment_link': 'https://rzp.io/rzp/old40k',
                    'razorpay_payment_link_id': 'plink_old40k',
                    'status': 'cancelled',
                },
                {
                    'event': 'payment_link_created',
                    'payment_choice': 'online',
                    'amount': 5000.0,
                    'razorpay_payment_link': 'https://rzp.io/rzp/new5k',
                    'razorpay_payment_link_id': 'plink_new5k',
                    'status': 'payment_pending',
                },
            ],
        )

        history = admission.get_payment_history_list()
        old_entry = next(e for e in history if e.get('razorpay_payment_link_id') == 'plink_old40k')
        new_entry = next(e for e in history if e.get('razorpay_payment_link_id') == 'plink_new5k')
        self.assertEqual(old_entry['amount'], 40000.0)
        self.assertEqual(new_entry['amount'], 5000.0)


class InquiryToEnrollmentBranchPropagationTest(TestCase):
    """
    Regression test for inquiry -> assign counsellor -> convert -> update admission
    by ID -> enroll -> visible in Students API & Users API (both student and parent).
    """

    def setUp(self):
        from auth_user.models import Organization
        from branch.models import Branch

        self.org = Organization.objects.create(name='Test Institute Org')
        self.branch = Branch.objects.create(
            name='JMS TEST',
            city='Ahmedabad',
            organization=self.org,
            is_active=True,
        )
        self.super_admin = User.objects.create_user(
            username='branch_prop_admin',
            email='bp_admin@example.com',
            password='password123',
            name='Super Admin',
            role='super_admin',
            organization=self.org,
        )
        self.counsellor = User.objects.create_user(
            username='branch_prop_counsellor',
            email='bp_counsellor@example.com',
            password='password123',
            name='Sanjay Counsellor',
            role='counsellor',
            organization=self.org,
            branch=self.branch,
        )

    def test_inquiry_assign_convert_enroll_propagates_branch_and_appears_in_apis(self):
        from leads.utils import LeadService
        from leads.views import LeadAssignView, LeadStatusUpdateView
        from onboarding.views import AdmissionDetailView
        from onboarding.utils import AdmissionService
        from students.views import StudentListView, StudentDetailView
        from auth_user.views import UserListAPIView

        factory = APIRequestFactory()

        # 1. Public inquiry submission (no branch, no user) -> creates Lead (visited) + Admission
        with (
            patch('chat.notifications.send_whatsapp_with_fallback'),
            patch('chat.notifications.send_system_notification'),
            patch('core.utils.notify_users_by_role'),
        ):
            lead = LeadService.create_lead(
                {
                    'form_type': 'inquiry',
                    'first_name': 'TULSI',
                    'surname': 'KERAI',
                    'father_name': 'SFG',
                    'email': 'tulsi_bp@example.com',
                    'phone_student': '9876501111',
                    'phone_father': '9876502222',
                    'course': 'cseet',
                    'group_module': 'full',
                    'batch_attempt': 'june',
                },
                user=None,
            )

        self.assertEqual(lead.current_stage, 'visited')
        self.assertIsNone(lead.branch_id)
        admission = Admission.objects.get(lead=lead)
        self.assertIsNone(admission.branch_id)

        # 2. Assign lead to counsellor -> branch & counsellor propagate to Lead and Admission
        assign_req = factory.patch(
            f'/api/v1/leads/{lead.id}/assign/',
            {'assigned_to': str(self.counsellor.id)},
            format='json',
        )
        force_authenticate(assign_req, user=self.super_admin)
        with patch('chat.notifications.send_system_notification'):
            assign_res = LeadAssignView.as_view()(assign_req, lead_id=lead.id)
        self.assertEqual(assign_res.status_code, 200)

        lead.refresh_from_db()
        admission.refresh_from_db()
        self.assertEqual(lead.branch_id, self.branch.id)
        self.assertEqual(admission.branch_id, self.branch.id)
        self.assertEqual(admission.assigned_counsellor_id, self.counsellor.id)

        # 3. Change lead status to converted
        status_req = factory.patch(
            f'/api/v1/leads/{lead.id}/status/',
            {'stage': 'converted', 'note': 'Converted after counselling'},
            format='json',
        )
        force_authenticate(status_req, user=self.super_admin)
        status_res = LeadStatusUpdateView.as_view()(status_req, lead_id=lead.id)
        self.assertEqual(status_res.status_code, 200)

        # 4. Complete admission form via AdmissionDetailView (also verify fallback when branch is cleared)
        admission.branch = None
        admission.save(update_fields=['branch'])
        detail_req = factory.patch(
            f'/api/v1/admissions/{admission.admission_code}/',
            {
                'dob': '2005-05-10',
                'mother_name': 'Mother Name',
                'email_parent': 'sfg_parent@example.com',
                'street': '123 Main St',
                'city': 'Ahmedabad',
                'state': 'Gujarat',
                'pincode': '380001',
                'tenth_medium': 'english',
                'tenth_school': 'School',
                'tenth_percentage': '85.00',
                'tenth_percentile': '90.00',
                'twelfth_medium': 'english',
                'twelfth_school': 'School',
                'twelfth_percentage': '86.00',
                'twelfth_percentile': '91.00',
            },
            format='json',
        )
        detail_res = AdmissionDetailView.as_view()(detail_req, admission_id=admission.admission_code)
        self.assertEqual(detail_res.status_code, 200)
        admission.refresh_from_db()
        self.assertEqual(admission.branch_id, self.branch.id)

        # 5. Complete enrollment
        with (
            patch('onboarding.utils.send_student_login_credentials'),
            patch('onboarding.utils.send_parent_login_credentials'),
            patch('fees.services.send_payment_receipt'),
            patch('chat.notifications.mark_approval_notification_as_read'),
            patch('onboarding.notifications.send_new_admission_completed_notification'),
        ):
            student, _payment = AdmissionService.complete_enrollment(
                admission=admission,
                acting_user=self.super_admin,
                note='Enrolled in test',
            )

        self.assertIsNotNone(student)
        self.assertEqual(student.branch_id, self.branch.id)
        self.assertEqual(student.user.branch_id, self.branch.id)
        self.assertEqual(student.user.organization_id, self.org.id)

        parent_user = User.objects.get(email='sfg_parent@example.com', role='parents')
        self.assertEqual(parent_user.branch_id, self.branch.id)
        self.assertEqual(parent_user.organization_id, self.org.id)

        # 6. Verify Students API & Users API return both TULSI KERAI and SFG
        stu_list_req = factory.get('/api/v1/students/', {'search': 'TULSI'})
        force_authenticate(stu_list_req, user=self.super_admin)
        stu_list_res = StudentListView.as_view()(stu_list_req)
        self.assertEqual(stu_list_res.status_code, 200)
        stu_rows = stu_list_res.data.get('data') or stu_list_res.data.get('results') or []
        self.assertTrue(any(str(r.get('id')) == str(student.id) for r in stu_rows))

        stu_detail_req = factory.get(f'/api/v1/students/{student.id}/')
        force_authenticate(stu_detail_req, user=self.super_admin)
        stu_detail_res = StudentDetailView.as_view()(stu_detail_req, student_id=student.id)
        self.assertEqual(stu_detail_res.status_code, 200)

        users_req = factory.get('/api/auth/users/')
        force_authenticate(users_req, user=self.super_admin)
        users_res = UserListAPIView.as_view()(users_req)
        self.assertEqual(users_res.status_code, 200)
        returned_user_ids = {str(u.get('id')) for u in users_res.data.get('data', [])}
        self.assertIn(str(student.user.id), returned_user_ids)
        self.assertIn(str(parent_user.id), returned_user_ids)

    def test_selected_branch_on_inquiry_and_admission_forms_becomes_student_branch(self):
        from branch.models import Branch
        from branch.views import BranchListCreateAPIView
        from core.views import PublicDropdownsView
        from leads.models import Lead
        from leads.views import LeadListView, LeadAssignView
        from onboarding.views import AdmissionListView, AdmissionDetailView
        from onboarding.utils import AdmissionService

        branch_b = Branch.objects.create(
            name='Naranpura branch',
            city='Ahmedabad',
            organization=self.org,
            is_active=True,
        )
        Branch.objects.create(
            name='Inactive Branch',
            city='Surat',
            organization=self.org,
            is_active=False,
        )

        factory = APIRequestFactory()

        # 0. Public branch endpoints expose only active branches
        pub_branches_res = BranchListCreateAPIView.as_view()(factory.get('/api/v1/branches/'))
        self.assertEqual(pub_branches_res.status_code, 200)
        pub_branch_ids = {str(b['id']) for b in (pub_branches_res.data.get('data') or pub_branches_res.data.get('results') or [])}
        self.assertIn(str(self.branch.id), pub_branch_ids)
        self.assertIn(str(branch_b.id), pub_branch_ids)
        self.assertEqual(len(pub_branch_ids), 2)

        pub_dd_res = PublicDropdownsView.as_view()(factory.get('/api/v1/dropdowns/public/'))
        self.assertEqual(pub_dd_res.status_code, 200)
        dd_branch_ids = {str(b['id']) for b in pub_dd_res.data['data']['branches']}
        self.assertEqual(dd_branch_ids, {str(self.branch.id), str(branch_b.id)})

        # 1. Inquiry form explicitly selects branch_b (different from counsellor's self.branch)
        with (
            patch('chat.notifications.send_whatsapp_with_fallback'),
            patch('chat.notifications.send_system_notification'),
            patch('core.utils.notify_users_by_role'),
        ):
            inq_res = LeadListView.as_view()(
                factory.post(
                    '/api/v1/leads/',
                    {
                        'form_type': 'inquiry',
                        'branch': str(branch_b.id),
                        'first_name': 'RIYA',
                        'surname': 'PATEL',
                        'father_name': 'MAHESH PATEL',
                        'email': 'riya_branch@example.com',
                        'phone_student': '9876503333',
                        'phone_father': '9876504444',
                        'course': 'cseet',
                        'group_module': 'full',
                        'batch_attempt': 'june',
                        'street': '10 SG Highway',
                        'city': 'Ahmedabad',
                        'state': 'Gujarat',
                        'reference': 'google',
                        'consent': True,
                        'inquiry_date': '2026-06-01',
                        'tenth_school': 'Test School',
                        'tenth_percentage': '85.00',
                        'tenth_percentile': '90.00',
                    },
                    format='json',
                )
            )
        self.assertEqual(inq_res.status_code, 201, inq_res.data)
        self.assertEqual(inq_res.data['data']['branch_id'], str(branch_b.id))
        self.assertEqual(inq_res.data['data']['branch_name'], 'Naranpura branch')

        lead = Lead.objects.get(id=inq_res.data['data']['lead_id'])
        admission = Admission.objects.get(lead=lead)
        self.assertEqual(lead.branch_id, branch_b.id)
        self.assertEqual(admission.branch_id, branch_b.id)

        # 2. Assigning to a counsellor from self.branch must NOT overwrite selected branch_b
        assign_req = factory.patch(
            f'/api/v1/leads/{lead.id}/assign/',
            {'assigned_to': str(self.counsellor.id)},
            format='json',
        )
        force_authenticate(assign_req, user=self.super_admin)
        with patch('chat.notifications.send_system_notification'):
            assign_res = LeadAssignView.as_view()(assign_req, lead_id=lead.id)
        self.assertEqual(assign_res.status_code, 200)
        lead.refresh_from_db()
        admission.refresh_from_db()
        self.assertEqual(lead.branch_id, branch_b.id)
        self.assertEqual(admission.branch_id, branch_b.id)

        # 3. Admission form explicitly selects self.branch via branch_id -> overrides admission + lead branch
        adm_post_res = AdmissionListView.as_view()(
            factory.post(
                '/api/v1/admissions/',
                {
                    'admission_id': admission.admission_code,
                    'branch_id': str(self.branch.id),
                    'dob': '2005-05-10',
                    'mother_name': 'Mother Patel',
                    'email_parent': 'mahesh_parent@example.com',
                    'pincode': '380001',
                },
                format='json',
            )
        )
        self.assertEqual(adm_post_res.status_code, 201, adm_post_res.data)
        self.assertEqual(adm_post_res.data['data']['branch_id'], str(self.branch.id))
        admission.refresh_from_db()
        lead.refresh_from_db()
        self.assertEqual(admission.branch_id, self.branch.id)
        self.assertEqual(lead.branch_id, self.branch.id)

        # 4. Admission form PATCH by ID explicitly changes back to branch_b -> selected branch becomes student's branch
        detail_res = AdmissionDetailView.as_view()(
            factory.patch(
                f'/api/v1/admissions/{admission.admission_code}/',
                {'branch': str(branch_b.id)},
                format='json',
            ),
            admission_id=admission.admission_code,
        )
        self.assertEqual(detail_res.status_code, 200, detail_res.data)
        admission.refresh_from_db()
        self.assertEqual(admission.branch_id, branch_b.id)

        # 5. Enroll -> Student, Student User, and Parent User all get branch_b
        with (
            patch('onboarding.utils.send_student_login_credentials'),
            patch('onboarding.utils.send_parent_login_credentials'),
            patch('fees.services.send_payment_receipt'),
            patch('chat.notifications.mark_approval_notification_as_read'),
            patch('onboarding.notifications.send_new_admission_completed_notification'),
        ):
            student, _payment = AdmissionService.complete_enrollment(
                admission=admission,
                acting_user=self.super_admin,
                note='Enrolled with selected branch',
            )

        self.assertEqual(student.branch_id, branch_b.id)
        self.assertEqual(student.user.branch_id, branch_b.id)
        self.assertEqual(student.user.organization_id, self.org.id)
        parent_user = User.objects.get(email='mahesh_parent@example.com', role='parents')
        self.assertEqual(parent_user.branch_id, branch_b.id)
        self.assertEqual(parent_user.organization_id, self.org.id)


class AdmissionRazorpayLinkFatherWhatsappTests(TestCase):
    def setUp(self):
        self.bank = BankAccount.objects.create(
            name='Father Link Bank',
            bank_name='HDFC Bank',
            account_number='555544443333',
            ifsc_code='HDFC0005555',
            is_active=True,
        )
        self.fee_structure = FeeStructure.objects.create(
            name='CSEET Father WA Fee',
            total_amount=Decimal('25000.00'),
            token_amount=Decimal('5000.00'),
            is_active=True,
        )

    def test_admission_razorpay_link_sends_to_both_student_and_father_deduplicated(self):
        from onboarding.views import _setup_payment_bank_and_notify

        admission = _make_admission(
            email='both_wa@example.com',
            phone_student='9876543210',
            phone_father='9876543219',
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='online',
            status='form_pending',
        )

        with (
            patch('fees.utils.select_bank_accounts_for_payment', return_value=[self.bank]),
            patch(
                'fees.razorpay_service.create_payment_link',
                return_value={'success': True, 'data': {'short_url': 'https://rzp.io/i/both123', 'id': 'plink_both123'}},
            ),
            patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa,
        ):
            _setup_payment_bank_and_notify(admission)

        self.assertEqual(mock_wa.call_count, 2)
        self.assertEqual(
            [call.kwargs['to'] for call in mock_wa.call_args_list],
            ['919876543210', '919876543219'],
        )
        for call in mock_wa.call_args_list:
            self.assertEqual(call.kwargs['template_name'], 'razorpay_link')

    def test_admission_razorpay_link_deduplicates_when_student_and_father_same_phone(self):
        from onboarding.views import _setup_payment_bank_and_notify

        admission = _make_admission(
            email='same_wa@example.com',
            phone_student='+91 9876543210',
            phone_father='9876543210',
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='online',
            status='form_pending',
        )

        with (
            patch('fees.utils.select_bank_accounts_for_payment', return_value=[self.bank]),
            patch(
                'fees.razorpay_service.create_payment_link',
                return_value={'success': True, 'data': {'short_url': 'https://rzp.io/i/same123', 'id': 'plink_same123'}},
            ),
            patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa,
        ):
            _setup_payment_bank_and_notify(admission)

        self.assertEqual(mock_wa.call_count, 1)
        self.assertEqual(mock_wa.call_args.kwargs['to'], '919876543210')

    def test_admission_razorpay_link_still_sends_to_father_if_student_phone_missing(self):
        from onboarding.views import _setup_payment_bank_and_notify

        admission = _make_admission(
            email='father_only_wa@example.com',
            phone_student='',
            phone_father='9876543219',
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='online',
            status='form_pending',
        )

        with (
            patch('fees.utils.select_bank_accounts_for_payment', return_value=[self.bank]),
            patch(
                'fees.razorpay_service.create_payment_link',
                return_value={'success': True, 'data': {'short_url': 'https://rzp.io/i/fatheronly', 'id': 'plink_fonly'}},
            ),
            patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa,
        ):
            _setup_payment_bank_and_notify(admission)

        self.assertEqual(mock_wa.call_count, 1)
        self.assertEqual(mock_wa.call_args.kwargs['to'], '919876543219')
        self.assertEqual(mock_wa.call_args.kwargs['template_name'], 'razorpay_link')


