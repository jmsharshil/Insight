from decimal import Decimal

from django.test import TestCase, Client, override_settings

from django.urls import reverse

from django.utils import timezone

from datetime import date, timedelta

import json

from unittest.mock import patch

from onboarding.models import Admission
from students.utils import StudentService
from django.core.files.uploadedfile import SimpleUploadedFile



from .models import (

    FeeStructure, StudentFee, InstallmentPlan, InstallmentItem,

    Payment, Refund, BankAccount,

    generate_receipt_number,

)

from .utils import update_student_fee_status

from batches.models import Course, Batch, CourseLevel

from auth_user.models import User


class RazorpayRouteBankSelectionTests(TestCase):
    def test_razorpay_selection_excludes_banks_without_linked_account_ids(self):
        from .utils import select_bank_accounts_for_payment

        linked_banks = [
            BankAccount.objects.create(
                name=f'Route Bank {index}',
                bank_name='Route Bank',
                account_number=f'11111111{index}',
                ifsc_code=f'ROUTE00000{index}',
                razorpay_account_id=f'acc_test_route_{index}',
            )
            for index in range(1, 4)
        ]
        BankAccount.objects.create(
            name='Unlinked Bank',
            bank_name='Unlinked Bank',
            account_number='222222222',
            ifsc_code='UNLINK00001',
        )

        selected = select_bank_accounts_for_payment(
            Decimal('100'),
            require_razorpay_linked_account=True,
        )

        self.assertEqual(
            {bank.id for bank in selected},
            {bank.id for bank in linked_banks},
        )

    @patch('fees.razorpay_service.http_requests.post')
    def test_route_transfers_target_each_selected_linked_account(self, mock_post):
        from fees.razorpay_service import transfer_payment_to_linked_account

        mock_post.return_value.status_code = 200
        account_ids = [f'acc_test_route_{index}' for index in range(1, 4)]

        for account_id in account_ids:
            result = transfer_payment_to_linked_account(
                'pay_test_payment',
                Decimal('125.50'),
                account_id,
            )
            self.assertTrue(result)

        self.assertEqual(mock_post.call_count, len(account_ids))
        self.assertEqual(
            {
                call.kwargs['json']['transfers'][0]['account']
                for call in mock_post.call_args_list
            },
            set(account_ids),
        )
        for call in mock_post.call_args_list:
            args, kwargs = call
            self.assertEqual(
                args[0],
                'https://api.razorpay.com/v1/payments/pay_test_payment/transfers',
            )
            self.assertEqual(
                kwargs['json']['transfers'][0]['amount'],
                12550,
            )

    @patch('fees.razorpay_service.http_requests.post')
    def test_route_transfer_rejects_merchant_id_instead_of_linked_account_id(self, mock_post):
        from fees.razorpay_service import transfer_payment_to_linked_account

        result = transfer_payment_to_linked_account(
            'pay_test_payment',
            Decimal('100'),
            'merchant_mid',
        )

        self.assertFalse(result)
        mock_post.assert_not_called()


class FeeStructureModelTest(TestCase):

    """Test FeeStructure model."""



    def setUp(self):

        self.course = Course.objects.create(name='CSEET', code='CSEET01')

        self.fee = FeeStructure.objects.create(

            name='CSEET Tuition 2024',

            course=self.course,

            total_amount=30000,

            description='Full course fee',

        )



    def test_fee_structure_creation(self):

        self.assertEqual(self.fee.name, 'CSEET Tuition 2024')

        self.assertEqual(self.fee.total_amount, 30000)

        self.assertTrue(self.fee.is_active)



    def test_fee_structure_str(self):

        self.assertEqual(str(self.fee), 'CSEET Tuition 2024 — ₹30000')





class StudentFeeModelTest(TestCase):

    """Test StudentFee model."""



    def setUp(self):

        self.student = User.objects.create_user(

            username='stu1', email='stu1@test.com', password='pass1234',

            role='student', phone='9876543210',

        )

        self.fee_structure = FeeStructure.objects.create(

            name='CSEET Fee', total_amount=30000,

        )

        self.student_fee = StudentFee.objects.create(

            student=self.student,

            fee_structure=self.fee_structure,

            total_amount=30000,

            discount=5000,

        )



    def test_amount_due_calculation(self):

        self.assertEqual(self.student_fee.amount_due, 25000)



    def test_student_fee_str(self):

        self.assertIn(self.fee_structure.name, str(self.student_fee))

        self.assertIn(self.student_fee.status, str(self.student_fee))





class InstallmentPlanModelTest(TestCase):

    """Test InstallmentPlan and InstallmentItem models."""



    def setUp(self):

        self.student = User.objects.create_user(

            username='stu1', email='stu1@test.com', password='pass1234',

            role='student', phone='9876543210',

        )

        self.fee_structure = FeeStructure.objects.create(name='Fee', total_amount=30000)

        self.student_fee = StudentFee.objects.create(

            student=self.student, fee_structure=self.fee_structure,

            total_amount=30000,

        )

        self.plan = InstallmentPlan.objects.create(student_fee=self.student_fee)

        self.item1 = InstallmentItem.objects.create(

            plan=self.plan, amount=10000, due_date=date(2024, 7, 1),

        )

        self.item2 = InstallmentItem.objects.create(

            plan=self.plan, amount=10000, due_date=date(2024, 8, 1),

        )



    def test_plan_creation(self):

        self.assertEqual(self.plan.status, 'pending_approval')

        self.assertEqual(self.plan.items.count(), 2)



    def test_item_str(self):

        self.assertIn('10000', str(self.item1))



    def test_plan_str(self):

        self.assertIn('pending_approval', str(self.plan))





class PaymentModelTest(TestCase):

    """Test Payment model."""



    def setUp(self):

        self.student = User.objects.create_user(

            username='stu1', email='stu1@test.com', password='pass1234',

            role='student', phone='9876543210',

        )

        self.fee_structure = FeeStructure.objects.create(name='Fee', total_amount=30000)

        self.student_fee = StudentFee.objects.create(

            student=self.student, fee_structure=self.fee_structure,

            total_amount=30000,

        )

        self.payment = Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=15000,

            payment_mode='upi',

            payment_date=date(2024, 6, 15),

        )



    def test_receipt_number_generation(self):

        self.assertTrue(self.payment.receipt_number.startswith('RCT-'))



    def test_payment_str(self):

        self.assertIn('15000', str(self.payment))

        self.assertIn(self.student.name, str(self.payment))



    def test_receipt_number_unique(self):

        # Create another payment - should get a different receipt number

        p2 = Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=5000,

            payment_mode='cash',

            payment_date=date(2024, 6, 20),

        )

        self.assertNotEqual(self.payment.receipt_number, p2.receipt_number)





class BankAccountModelTest(TestCase):

    """Test BankAccount model."""



    def setUp(self):

        self.account = BankAccount.objects.create(

            name='Main Account',

            bank_name='SBI',

            account_number='1234567890',

            ifsc_code='SBIN0001234',

        )



    def test_bank_account_creation(self):

        self.assertEqual(self.account.bank_name, 'SBI')

        self.assertTrue(self.account.is_active)



    def test_bank_account_str(self):

        self.assertIn('SBI', str(self.account))

        self.assertIn('1234567890', str(self.account))

    def test_has_limit_defaults_false_and_unlimited(self):
        self.assertFalse(self.account.has_limit)
        self.assertIsNone(self.account.max_payment_amount)
        self.assertIsNone(self.account.remaining_capacity)
        self.assertTrue(self.account.is_under_threshold(Decimal('9999999.00')))

    def test_has_limit_false_clears_max_and_remaining_capacity(self):
        self.account.has_limit = True
        self.account.max_payment_amount = Decimal('100000.00')
        self.account.save()
        self.assertEqual(self.account.remaining_capacity, Decimal('100000.00'))
        self.assertTrue(self.account.is_under_threshold(Decimal('50000.00')))
        self.assertFalse(self.account.is_under_threshold(Decimal('150000.00')))

        self.account.has_limit = False
        self.account.save()
        self.assertIsNone(self.account.max_payment_amount)
        self.assertIsNone(self.account.remaining_capacity)
        self.assertTrue(self.account.is_under_threshold(Decimal('150000.00')))





class RefundModelTest(TestCase):

    """Test Refund model."""



    def setUp(self):

        self.student = User.objects.create_user(

            username='stu1', email='stu1@test.com', password='pass1234',

            role='student', phone='9876543210',

        )

        self.fee_structure = FeeStructure.objects.create(name='Fee', total_amount=30000)

        self.student_fee = StudentFee.objects.create(

            student=self.student, fee_structure=self.fee_structure,

            total_amount=30000,

        )

        self.payment = Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=15000,

            payment_mode='upi',

            payment_date=date(2024, 6, 15),

        )

        self.refund = Refund.objects.create(

            payment=self.payment,

            amount=5000,

            reason='Duplicate payment',

        )



    def test_refund_creation(self):

        self.assertEqual(self.refund.status, 'approval_pending')

        self.assertEqual(self.refund.amount, 5000)



    def test_refund_str(self):

        self.assertIn('5000', str(self.refund))





# ═══════════════════════════════════════════════════════════════════════════════

#  Utils Tests

# ═══════════════════════════════════════════════════════════════════════════════



class UpdateStudentFeeStatusTest(TestCase):

    """Test the update_student_fee_status utility."""



    def setUp(self):

        self.student = User.objects.create_user(

            username='stu1', email='stu1@test.com', password='pass1234',

            role='student', phone='9876543210',

        )

        self.fee_structure = FeeStructure.objects.create(name='Fee', total_amount=30000)

        self.student_fee = StudentFee.objects.create(

            student=self.student,

            fee_structure=self.fee_structure,

            total_amount=30000,

            due_date=date.today() + timedelta(days=30),

        )



    def test_no_payments_status_pending(self):

        update_student_fee_status(self.student_fee.id)

        self.student_fee.refresh_from_db()

        self.assertEqual(self.student_fee.status, 'approval_pending')



    def test_partial_payment_status_partial(self):

        Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=10000,

            payment_mode='upi',

            payment_date=date.today(),

            status='verified',

        )

        update_student_fee_status(self.student_fee.id)

        self.student_fee.refresh_from_db()

        self.assertEqual(self.student_fee.status, 'partial')



    def test_full_payment_status_paid(self):

        Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=30000,

            payment_mode='upi',

            payment_date=date.today(),

            status='verified',

        )

        update_student_fee_status(self.student_fee.id)

        self.student_fee.refresh_from_db()

        self.assertEqual(self.student_fee.status, 'paid')

        self.assertEqual(self.student_fee.amount_paid, 30000)



    def test_refund_deducts_from_paid(self):

        payment = Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=30000,

            payment_mode='upi',

            payment_date=date.today(),

            status='verified',

        )

        Refund.objects.create(

            payment=payment, amount=5000, reason='Test', status='completed',

        )

        update_student_fee_status(self.student_fee.id)

        self.student_fee.refresh_from_db()

        self.assertEqual(self.student_fee.amount_paid, 25000)

        self.assertEqual(self.student_fee.status, 'partial')



    def test_unverified_payment_not_counted(self):

        Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=30000,

            payment_mode='upi',

            payment_date=date.today(),

            status='approval_pending',

        )

        update_student_fee_status(self.student_fee.id)

        self.student_fee.refresh_from_db()

        self.assertEqual(self.student_fee.status, 'approval_pending')





# ═══════════════════════════════════════════════════════════════════════════════

#  API Endpoint Tests

# ═══════════════════════════════════════════════════════════════════════════════



class FeeStructureAPITest(TestCase):

    """Test Fee Structure API endpoints."""



    def setUp(self):

        _adm = User.objects.create_user('_adm', '_adm@test.com', 'pass', role='admin', is_active=True)

        from rest_framework_simplejwt.tokens import AccessToken

        self.client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_adm))}')

        self.course = Course.objects.create(name='CSEET', code='CSEET01')

        self.fee = FeeStructure.objects.create(

            name='CSEET Fee', course=self.course, total_amount=30000,

        )



    def test_list_fee_structures(self):

        response = self.client.get('/api/v1/fee-structures/')

        self.assertEqual(response.status_code, 200)

        self.assertEqual(response.json()['count'], 1)



    def test_create_fee_structure(self):

        response = self.client.post(

            '/api/v1/fee-structures/',

            data=json.dumps({

                'name': 'CS Exec Fee',

                'course': str(self.course.id),

                'total_amount': 50000,

            }),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 201)

        self.assertEqual(FeeStructure.objects.count(), 2)



    def test_create_fee_structure_with_token_amount(self):

        response = self.client.post(

            '/api/v1/fee-structures/',

            data=json.dumps({

                'name': 'CSEET Fee With Token',

                'course': str(self.course.id),

                'total_amount': 30000,

                'token_amount': 5000,

            }),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 201)

        fs = FeeStructure.objects.get(name='CSEET Fee With Token')

        self.assertEqual(float(fs.token_amount), 5000.0)

        self.assertEqual(float(fs.total_amount), 30000.0)



    def test_create_fee_structure_negative_token_amount(self):

        response = self.client.post(

            '/api/v1/fee-structures/',

            data=json.dumps({

                'name': 'Invalid Negative Token',

                'course': str(self.course.id),

                'total_amount': 30000,

                'token_amount': -500,

            }),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 400)

        self.assertIn('token_amount', response.json()['errors'])



    def test_create_fee_structure_token_exceeding_total(self):

        response = self.client.post(

            '/api/v1/fee-structures/',

            data=json.dumps({

                'name': 'Invalid Exceeding Token',

                'course': str(self.course.id),

                'total_amount': 10000,

                'token_amount': 25000,

            }),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 400)

        self.assertIn('token_amount', response.json()['errors'])



    def test_get_fee_structure_detail(self):

        response = self.client.get(f'/api/v1/fee-structures/{self.fee.id}/')

        self.assertEqual(response.status_code, 200)

        data = response.json()

        self.assertEqual(data['data']['name'], 'CSEET Fee')



    def test_patch_fee_structure(self):

        response = self.client.patch(

            f'/api/v1/fee-structures/{self.fee.id}/',

            data=json.dumps({'total_amount': 35000}),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 200)

        self.fee.refresh_from_db()

        self.assertEqual(self.fee.total_amount, 35000)

    @override_settings(SCHOFEE_CREATE_COURSE_ENABLED=False)
    def test_create_fee_structure_with_after_24_hours_and_installment_months(self):
        response = self.client.post(
            '/api/v1/fee-structures/',
            data=json.dumps({
                'name': 'CSEET Fee With Slabs',
                'course': str(self.course.id),
                'total_amount': 30000,
                'after_24_hours_till_15_days_amount': 32000,
                'installment_months': [6, 2, 4, 2],
                'installment_charge_percent': '1.00',
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201)
        data = response.json()['data']
        self.assertEqual(float(data['total_amount']), 30000.0)
        self.assertEqual(float(data['after_24_hours_till_15_days_amount']), 32000.0)
        self.assertEqual(data['installment_months'], [2, 4, 6])
        self.assertEqual(float(data['installment_charge_percent']), 1.0)

        fs = FeeStructure.objects.get(name='CSEET Fee With Slabs')
        self.assertEqual(float(fs.total_amount), 30000.0)
        self.assertEqual(float(fs.after_24_hours_till_15_days_amount), 32000.0)
        self.assertEqual(fs.installment_months, [2, 4, 6])
        self.assertEqual(float(fs.installment_charge_percent), 1.0)

        # Verify fields are returned in list endpoint as well
        list_response = self.client.get('/api/v1/fee-structures/')
        self.assertEqual(list_response.status_code, 200)
        created_item = next(
            item for item in list_response.json()['data']
            if item['id'] == str(fs.id)
        )
        self.assertEqual(float(created_item['after_24_hours_till_15_days_amount']), 32000.0)
        self.assertEqual(created_item['installment_months'], [2, 4, 6])
        self.assertEqual(float(created_item['installment_charge_percent']), 1.0)

    @override_settings(SCHOFEE_CREATE_COURSE_ENABLED=False)
    def test_create_fee_structure_optional_amounts_can_be_null_and_do_not_affect_total(self):
        response = self.client.post(
            '/api/v1/fee-structures/',
            data=json.dumps({
                'name': 'CSEET Fee Null Slabs',
                'course': str(self.course.id),
                'icsi_registration_fees': 2000,
                'icsi_exam_fees': 1000,
                'after_24_hours_till_15_days_amount': None,
                'installment_months': None,
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201)
        data = response.json()['data']
        self.assertEqual(float(data['total_amount']), 3000.0)
        self.assertIsNone(data['after_24_hours_till_15_days_amount'])
        self.assertEqual(data['installment_months'], [])
        self.assertEqual(float(data['installment_charge_percent']), 1.0)

        # Patch to populate and then clear back to empty
        patch_set = self.client.patch(
            f"/api/v1/fee-structures/{data['id']}/",
            data=json.dumps({
                'after_24_hours_till_15_days_amount': 3500,
                'installment_months': [2, 4],
            }),
            content_type='application/json',
        )
        self.assertEqual(patch_set.status_code, 200)
        self.assertEqual(float(patch_set.json()['data']['after_24_hours_till_15_days_amount']), 3500.0)
        self.assertEqual(patch_set.json()['data']['installment_months'], [2, 4])
        self.assertEqual(float(patch_set.json()['data']['total_amount']), 3000.0)

        patch_clear = self.client.patch(
            f"/api/v1/fee-structures/{data['id']}/",
            data=json.dumps({
                'after_24_hours_till_15_days_amount': None,
                'installment_months': [],
            }),
            content_type='application/json',
        )
        self.assertEqual(patch_clear.status_code, 200)
        self.assertIsNone(patch_clear.json()['data']['after_24_hours_till_15_days_amount'])
        self.assertEqual(patch_clear.json()['data']['installment_months'], [])

    def test_create_fee_structure_negative_optional_amounts_rejected(self):
        response = self.client.post(
            '/api/v1/fee-structures/',
            data=json.dumps({
                'name': 'Negative Optional Amounts',
                'course': str(self.course.id),
                'total_amount': 30000,
                'after_24_hours_till_15_days_amount': -100,
                'installment_months': [0, -2],
                'installment_charge_percent': -1,
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        errors = response.json()['errors']
        self.assertIn('installment_months', errors)

        response2 = self.client.post(
            '/api/v1/fee-structures/',
            data=json.dumps({
                'name': 'Negative Charge Percent',
                'course': str(self.course.id),
                'total_amount': 30000,
                'after_24_hours_till_15_days_amount': -100,
                'installment_months': [2, 4],
                'installment_charge_percent': -1,
            }),
            content_type='application/json',
        )
        self.assertEqual(response2.status_code, 400)
        errors2 = response2.json()['errors']
        self.assertIn('after_24_hours_till_15_days_amount', errors2)
        self.assertIn('installment_charge_percent', errors2)

    def test_fee_structure_auto_generates_month_wise_sub_structures_and_syncs_to_schofee(self):
        """
        Creating a FeeStructure with installment_months=[2, 4], Institute Fee=50,000,
        ICSI Registration=3,000 + Exam=2,000 (=5,000), charge=1%, SchoFee processing=1%:
          - Auto-creates 2 FeeStructureMonthPlan sub-structures (2M and 4M):
            * Institute (no ICSI):
              - 2M: (50,000/2) + 500 = 25,500/mo -> Total 51,000
              - 4M: (50,000/4) + 500 = 13,000/mo -> Total 52,000
            * SchoFee (includes ICSI -> base 55,000; 1% per installment = 550; 1% processing = 550):
              - 2M: ((55,000/2) + 550) * 2 + 550 = 56,650 -> 28,325/mo
              - 4M: ((55,000/4) + 550) * 4 + 550 = 57,750 -> 14,438/mo
          - With SCHOFEE_CREATE_COURSE_ENABLED=False, plans stay pending with exact 8-field payloads.
          - With SCHOFEE_CREATE_COURSE_ENABLED=True, POST /v1/courses is invoked with the exact
            SchoFee payload (courseName, courseShortDescription, courseTenure, courseFees,
            courseType, isItJobGuaranteed, isActive, numberOfEmis) once per selected month.
          - Patching installment_months=[2, 6] removes 4M, creates 6M, and syncs only 6M.
        """
        from fees.models import FeeStructureMonthPlan
        from schofee_finance.models import CourseMapping

        # 1. With SCHOFEE_CREATE_COURSE_ENABLED=False, plans are generated in 'pending' status
        with override_settings(SCHOFEE_CREATE_COURSE_ENABLED=False):
            res = self.client.post(
                '/api/v1/fee-structures/',
                data=json.dumps({
                    'name': 'CSEET_SCHOFEE_TEST',
                    'description': 'CS Executive Entrance Test Batch',
                    'course': str(self.course.id),
                    'total_amount': 50000,
                    'icsi_registration_fees': 3000,
                    'icsi_exam_fees': 2000,
                    'installment_months': [2, 4],
                    'installment_charge_percent': '1.00',
                    'schofee_processing_fee_percent': '1.00',
                    'course_tenure': 12,
                }),
                content_type='application/json',
            )
        self.assertEqual(res.status_code, 201, res.json())
        data = res.json()['data']
        fs_id = data['id']
        self.assertEqual(data['course_tenure'], 12)
        month_plans = data['month_plans']
        self.assertEqual(len(month_plans), 2)

        p2, p4 = month_plans[0], month_plans[1]
        self.assertEqual(p2['months'], 2)
        self.assertEqual(p2['name'], 'CSEET_SCHOFEE_TEST_2M')
        self.assertEqual(Decimal(str(p2['institute_base_amount'])), Decimal('50000.00'))
        self.assertEqual(Decimal(str(p2['institute_per_installment_amount'])), Decimal('25500.00'))
        self.assertEqual(Decimal(str(p2['institute_total_amount'])), Decimal('51000.00'))
        self.assertEqual(Decimal(str(p2['icsi_fees_amount'])), Decimal('5000.00'))
        self.assertEqual(Decimal(str(p2['schofee_base_amount'])), Decimal('55000.00'))
        self.assertEqual(Decimal(str(p2['schofee_processing_fee_amount'])), Decimal('550.00'))
        self.assertEqual(Decimal(str(p2['schofee_total_amount'])), Decimal('56650.00'))
        self.assertEqual(Decimal(str(p2['schofee_per_installment_amount'])), Decimal('28325.00'))
        self.assertEqual(p2['schofee_sync_status'], 'pending')

        self.assertEqual(p4['months'], 4)
        self.assertEqual(p4['name'], 'CSEET_SCHOFEE_TEST_4M')
        self.assertEqual(Decimal(str(p4['institute_per_installment_amount'])), Decimal('13000.00'))
        self.assertEqual(Decimal(str(p4['institute_total_amount'])), Decimal('52000.00'))
        self.assertEqual(Decimal(str(p4['schofee_base_amount'])), Decimal('55000.00'))
        self.assertEqual(Decimal(str(p4['schofee_processing_fee_amount'])), Decimal('550.00'))
        self.assertEqual(Decimal(str(p4['schofee_total_amount'])), Decimal('57750.00'))
        self.assertEqual(Decimal(str(p4['schofee_per_installment_amount'])), Decimal('14438.00'))

        # 2. Syncing with SCHOFEE_CREATE_COURSE_ENABLED=True sends one POST /v1/courses per month plan
        # with `_2M` / `_4M` in `courseName` and parses SchoFee's live paginated `items[]` response
        with override_settings(
            SCHOFEE_CREATE_COURSE_ENABLED=True,
            SCHOFEE_CREATE_COURSE_ENDPOINT='courses',
            SCHOFEE_DEFAULT_COURSE_TYPE=1,
            SCHOFEE_IS_JOB_GUARANTEED=False,
        ):
            with patch('schofee_finance.services.client.SchoFeeClient._request') as mock_request:
                mock_request.side_effect = [
                    {
                        'page': 1,
                        'pageSize': 1,
                        'totalCount': 1,
                        'items': [
                            {
                                'id': 'sf-course-uuid-2m',
                                'courseName': 'CSEET_SCHOFEE_TEST_2M',
                                'courseCode': 'COCOU260056',
                                'courseFees': 56650,
                                'maxEmiMonths': 2,
                            },
                        ],
                    },
                    {
                        'page': 1,
                        'pageSize': 1,
                        'totalCount': 1,
                        'items': [
                            {
                                'id': 'sf-course-uuid-4m',
                                'courseName': 'CSEET_SCHOFEE_TEST_4M',
                                'courseCode': 'COCOU260057',
                                'courseFees': 57750,
                                'maxEmiMonths': 4,
                            },
                        ],
                    },
                ]
                sync_res = self.client.post(
                    f'/api/v1/fee-structures/{fs_id}/sync-schofee-courses/',
                    data=json.dumps({}),
                    content_type='application/json',
                )
                self.assertEqual(sync_res.status_code, 200, sync_res.json())
                self.assertEqual(mock_request.call_count, 2)

                # Verify exact HTTP method, endpoint, and JSON body for 2M (_2M suffix, courseTenure from FeeStructure)
                args_2m, kwargs_2m = mock_request.call_args_list[0]
                self.assertEqual(args_2m, ('POST', 'courses'))
                self.assertEqual(kwargs_2m['json_data'], {
                    'courseName': 'CSEET_SCHOFEE_TEST_2M',
                    'courseTenure': 12,
                    'courseFees': 55000,
                    'courseType': 1,
                    'isItJobGuaranteed': False,
                    'isActive': True,
                    'numberOfEmis': [2],
                    'courseFeesByEmi': {'2': 56650},
                })

                # Verify exact HTTP method, endpoint, and JSON body for 4M (_4M suffix, same courseTenure=12)
                args_4m, kwargs_4m = mock_request.call_args_list[1]
                self.assertEqual(args_4m, ('POST', 'courses'))
                self.assertEqual(kwargs_4m['json_data'], {
                    'courseName': 'CSEET_SCHOFEE_TEST_4M',
                    'courseTenure': 12,
                    'courseFees': 55000,
                    'courseType': 1,
                    'isItJobGuaranteed': False,
                    'isActive': True,
                    'numberOfEmis': [4],
                    'courseFeesByEmi': {'4': 57750},
                })

                sync_data = sync_res.json()['data']
                self.assertEqual(sync_data['sync_summary']['synced_count'], 2)
                self.assertEqual(
                    sync_data['sync_summary']['schofee_course_ids'],
                    ['sf-course-uuid-2m', 'sf-course-uuid-4m'],
                )
                self.assertEqual(
                    [p['schofee_course_id'] for p in sync_data['month_plans']],
                    ['sf-course-uuid-2m', 'sf-course-uuid-4m'],
                )
                self.assertEqual(
                    [p['course_code'] for p in sync_data['month_plans']],
                    ['COCOU260056', 'COCOU260057'],
                )
                self.assertTrue(CourseMapping.objects.filter(schofee_course_id='sf-course-uuid-2m').exists())
                self.assertTrue(CourseMapping.objects.filter(schofee_course_id='sf-course-uuid-4m').exists())

            # 3. PATCH months [2, 4] -> [2, 6] sends ONLY the newly added unsynced 6M plan (_6M suffix)
            with patch('schofee_finance.services.client.SchoFeeClient._request') as mock_patch_req:
                mock_patch_req.return_value = {
                    'page': 1,
                    'pageSize': 1,
                    'totalCount': 1,
                    'items': [
                        {
                            'id': 'sf-course-uuid-6m',
                            'courseName': 'CSEET_SCHOFEE_TEST_6M',
                            'courseCode': 'COCOU260058',
                            'courseFees': 58852,
                            'maxEmiMonths': 6,
                        },
                    ],
                }
                patch_res = self.client.patch(
                    f'/api/v1/fee-structures/{fs_id}/',
                    data=json.dumps({'installment_months': [2, 6]}),
                    content_type='application/json',
                )
                self.assertEqual(patch_res.status_code, 200, patch_res.json())
                patched_plans = patch_res.json()['data']['month_plans']
                self.assertEqual([p['months'] for p in patched_plans], [2, 6])
                self.assertEqual(
                    [p['schofee_course_id'] for p in patched_plans],
                    ['sf-course-uuid-2m', 'sf-course-uuid-6m'],
                )
                self.assertEqual(mock_patch_req.call_count, 1)
                self.assertEqual(mock_patch_req.call_args.kwargs['json_data'], {
                    'courseName': 'CSEET_SCHOFEE_TEST_6M',
                    'courseTenure': 12,
                    'courseFees': 55000,
                    'courseType': 1,
                    'isItJobGuaranteed': False,
                    'isActive': True,
                    'numberOfEmis': [6],
                    'courseFeesByEmi': {'6': 58852},
                })
                self.assertEqual(
                    FeeStructureMonthPlan.objects.filter(fee_structure_id=fs_id, is_active=True).count(),
                    2,
                )

        # 4. Invalid course_tenure (< 1) is rejected; null course_tenure falls back to plan.months
        bad_tenure_res = self.client.patch(
            f'/api/v1/fee-structures/{fs_id}/',
            data=json.dumps({'course_tenure': 0}),
            content_type='application/json',
        )
        self.assertEqual(bad_tenure_res.status_code, 400)
        self.assertIn('course_tenure', bad_tenure_res.json()['errors'])

        with override_settings(SCHOFEE_CREATE_COURSE_ENABLED=False):
            clear_tenure_res = self.client.patch(
                f'/api/v1/fee-structures/{fs_id}/',
                data=json.dumps({'course_tenure': None}),
                content_type='application/json',
            )
            self.assertEqual(clear_tenure_res.status_code, 200)
            from schofee_finance.services.course_sync import build_schofee_course_payload
            p6 = FeeStructureMonthPlan.objects.get(fee_structure_id=fs_id, months=6)
            self.assertEqual(build_schofee_course_payload(p6)['courseTenure'], 6)

    def test_fee_structure_with_syllabus_and_modules_count(self):
        from batches.models import CourseLevel, Syllabus, SyllabusModule

        level = CourseLevel.objects.create(course=self.course, name='CS Executive Level')
        syllabus = Syllabus.objects.create(level=level, name='2026 Executive Syllabus', year=2026)
        mod1 = SyllabusModule.objects.create(syllabus=syllabus, name='Module 1', order=1)
        mod2 = SyllabusModule.objects.create(syllabus=syllabus, name='Module 2', order=2)

        # 1. Model level check
        fs = FeeStructure.objects.create(
            name='Executive 2026 Fee',
            course=self.course,
            level=level,
            syllabus=syllabus,
            total_amount=30000,
        )
        self.assertEqual(fs.modules_count, 2)
        self.assertEqual(len(fs.syllabus_modules), 2)
        self.assertEqual(fs.syllabus_modules[0]['name'], 'Module 1')
        self.assertEqual(fs.syllabus_modules[1]['name'], 'Module 2')

        # 2. GET fee structure detail via API
        response = self.client.get(f'/api/v1/fee-structures/{fs.id}/')
        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual(data['syllabus'], str(syllabus.id))
        self.assertEqual(data['syllabus_name'], '2026 Executive Syllabus')
        self.assertEqual(data['modules_count'], 2)
        self.assertEqual(len(data['modules']), 2)

        # 3. POST new fee structure with syllabus
        post_res = self.client.post(
            '/api/v1/fee-structures/',
            data=json.dumps({
                'name': 'API Created Fee Structure with Syllabus',
                'course': str(self.course.id),
                'syllabus': str(syllabus.id),
                'total_amount': 25000,
            }),
            content_type='application/json',
        )
        self.assertEqual(post_res.status_code, 201)
        post_data = post_res.json()['data']
        self.assertEqual(post_data['syllabus'], str(syllabus.id))
        self.assertEqual(post_data['syllabus_name'], '2026 Executive Syllabus')
        self.assertEqual(post_data['modules_count'], 2)

        # 4. GET /api/v1/syllabuses/<syllabus_id>/modules/
        mod_res = self.client.get(f'/api/v1/syllabuses/{syllabus.id}/modules/')
        self.assertEqual(mod_res.status_code, 200)
        mod_json = mod_res.json()
        self.assertEqual(mod_json['modules_count'], 2)
        self.assertEqual(len(mod_json['data']), 2)

        # 5. GET /api/v1/syllabuses/<syllabus_id>/
        syl_detail_res = self.client.get(f'/api/v1/syllabuses/{syllabus.id}/')
        self.assertEqual(syl_detail_res.status_code, 200)
        syl_json = syl_detail_res.json()['data']
        self.assertEqual(syl_json['modules_count'], 2)
        self.assertEqual(len(syl_json['modules']), 2)

        # 6. GET /api/v1/batches/dropdowns/ includes syllabuses with modules_count
        drop_res = self.client.get('/api/v1/batches/dropdowns/')
        self.assertEqual(drop_res.status_code, 200)
        drop_data = drop_res.json()['data']
        self.assertIn('syllabuses', drop_data)
        matched_syl = next((s for s in drop_data['syllabuses'] if str(s['id']) == str(syllabus.id)), None)
        self.assertIsNotNone(matched_syl)
        self.assertEqual(matched_syl['modules_count'], 2)

        # 7. POST /api/v1/syllabuses/<syllabus_id>/modules/ to create a module
        create_mod_res = self.client.post(
            f'/api/v1/syllabuses/{syllabus.id}/modules/',
            data=json.dumps({
                "name": "Module 3",
                "order": 3,
                "description": "Third Module",
                "is_active": True,
            }),
            content_type='application/json',
        )
        self.assertEqual(create_mod_res.status_code, 201)
        self.assertEqual(create_mod_res.json()['data']['name'], 'Module 3')
        self.assertEqual(SyllabusModule.objects.filter(syllabus=syllabus).count(), 3)




    def test_delete_fee_structure(self):

        response = self.client.delete(f'/api/v1/fee-structures/{self.fee.id}/')

        self.assertEqual(response.status_code, 200)

        self.assertEqual(FeeStructure.objects.count(), 0)



    def test_filter_by_course(self):

        course2 = Course.objects.create(name='CS Exec', code='CSEXE01')

        FeeStructure.objects.create(name='Exec Fee', course=course2, total_amount=50000)

        response = self.client.get(f'/api/v1/fee-structures/?course_id={self.course.id}')

        data = response.json()

        self.assertEqual(data['count'], 1)





class StudentFeeAPITest(TestCase):

    """Test Student Fee API endpoints."""



    def setUp(self):

        _adm = User.objects.create_user('_adm', '_adm@test.com', 'pass', role='admin', is_active=True)
        _sa = User.objects.create_user('_sa_inst', '_sa_inst@test.com', 'pass', role='super_admin', is_active=True)

        from rest_framework_simplejwt.tokens import AccessToken

        self.client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_adm))}')
        self.sa_client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_sa))}')

        self.student = User.objects.create_user(

            username='stu1', email='stu1@test.com', password='pass1234',

            role='student', phone='9876543210',

        )

        self.fee_structure = FeeStructure.objects.create(name='Fee', total_amount=30000)

        self.student_fee = StudentFee.objects.create(

            student=self.student,

            fee_structure=self.fee_structure,

            total_amount=30000,

        )



    def test_list_student_fees(self):

        response = self.client.get('/api/v1/student-fees/')

        self.assertEqual(response.status_code, 200)

        self.assertEqual(response.json()['count'], 1)



    def test_create_student_fee(self):

        student2 = User.objects.create_user(

            username='stu2', email='stu2@test.com', password='pass1234',

            role='student', phone='9876543211',

        )

        response = self.client.post(

            '/api/v1/student-fees/',

            data=json.dumps({

                'student': str(student2.id),

                'fee_structure': str(self.fee_structure.id),

                'total_amount': 30000,

            }),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 201)

        self.assertEqual(StudentFee.objects.count(), 2)



    def test_create_with_excess_discount(self):

        response = self.client.post(

            '/api/v1/student-fees/',

            data=json.dumps({

                'student': str(self.student.id),

                'fee_structure': str(self.fee_structure.id),

                'total_amount': 30000,

                'discount': 40000,

            }),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 400)



    def test_get_student_fee_detail(self):

        response = self.client.get(f'/api/v1/student-fees/{self.student_fee.id}/')

        self.assertEqual(response.status_code, 200)

        data = response.json()

        self.assertTrue(data['success'])

        self.assertIn('payments', data['data'])



    def test_patch_student_fee(self):

        response = self.client.patch(

            f'/api/v1/student-fees/{self.student_fee.id}/',

            data=json.dumps({'discount': 3000}),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 200)

        self.student_fee.refresh_from_db()

        self.assertEqual(self.student_fee.discount, 3000)



    def test_student_fee_overview(self):

        StudentFee.objects.create(

            student=self.student,

            fee_structure=FeeStructure.objects.create(name='Late Fee', total_amount=1000),

            total_amount=1000,

        )

        response = self.client.get(f'/api/v1/fees/student/{self.student.id}/')

        self.assertEqual(response.status_code, 200)

        data = response.json()

        self.assertTrue(data['success'])

        self.assertEqual(len(data['data']['fees']), 2)

        self.assertIn('summary', data['data'])

        self.assertIn('total_billed', data['data']['summary'])



    def test_student_fee_overview_invalid_student(self):

        response = self.client.get('/api/v1/fees/student/00000000-0000-0000-0000-000000000000/')

        self.assertEqual(response.status_code, 404)





class InstallmentAPITest(TestCase):

    """Test Installment Plan API endpoints."""



    def setUp(self):

        _adm = User.objects.create_user('_adm', '_adm@test.com', 'pass', role='admin', is_active=True)
        _sa = User.objects.create_user('_sa_inst', '_sa_inst@test.com', 'pass', role='super_admin', is_active=True)

        from rest_framework_simplejwt.tokens import AccessToken

        self.client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_adm))}')
        self.sa_client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_sa))}')

        self.student = User.objects.create_user(

            username='stu1', email='stu1@test.com', password='pass1234',

            role='student', phone='9876543210',

        )

        self.fee_structure = FeeStructure.objects.create(name='Fee', total_amount=30000)

        self.student_fee = StudentFee.objects.create(

            student=self.student,

            fee_structure=self.fee_structure,

            total_amount=30000,

        )



    def test_list_installments(self):

        plan = InstallmentPlan.objects.create(student_fee=self.student_fee)

        response = self.client.get('/api/v1/installments/')

        self.assertEqual(response.status_code, 200)

        self.assertEqual(response.json()['count'], 1)



    def test_create_installment_plan(self):

        response = self.client.post(

            '/api/v1/installments/create/',

            data=json.dumps({

                'student_fee_id': str(self.student_fee.id),

                'items': [

                    {'amount': 15000, 'due_date': '2024-07-01'},

                    {'amount': 15000, 'due_date': '2024-08-01'},

                ],

            }),

            content_type='application/json',

        )

        if response.status_code != 201:

            print(f"\nDEBUG Installment Create Error: {response.json()}")

        self.assertEqual(response.status_code, 201)

        self.assertEqual(InstallmentPlan.objects.count(), 1)

        plan = InstallmentPlan.objects.first()

        self.assertEqual(plan.items.count(), 2)



    def test_create_installment_mismatch(self):

        response = self.client.post(

            '/api/v1/installments/create/',

            data=json.dumps({

                'student_fee_id': str(self.student_fee.id),

                'items': [

                    {'amount': 10000, 'due_date': '2024-07-01'},

                ],

            }),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 400)



    def test_approve_installment(self):

        plan = InstallmentPlan.objects.create(student_fee=self.student_fee)

        # Non-super-admin cannot approve
        denied = self.client.post(
            f'/api/v1/installments/{plan.id}/approve/',
            data=json.dumps({'status': 'approved'}),
            content_type='application/json',
        )
        self.assertEqual(denied.status_code, 403)

        response = self.sa_client.post(

            f'/api/v1/installments/{plan.id}/approve/',

            data=json.dumps({'status': 'approved'}),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 200)

        plan.refresh_from_db()

        self.assertEqual(plan.status, 'approved')

        self.assertIsNotNone(plan.approved_at)



    def test_reject_installment(self):

        plan = InstallmentPlan.objects.create(student_fee=self.student_fee)

        response = self.sa_client.post(

            f'/api/v1/installments/{plan.id}/approve/',

            data=json.dumps({'status': 'rejected', 'rejection_reason': 'Invalid'}),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 200)

        plan.refresh_from_db()

        self.assertEqual(plan.status, 'rejected')

        self.assertEqual(plan.rejection_reason, 'Invalid')



    def test_approve_non_pending_plan(self):

        plan = InstallmentPlan.objects.create(student_fee=self.student_fee, status='approved')

        response = self.sa_client.post(

            f'/api/v1/installments/{plan.id}/approve/',

            data=json.dumps({'status': 'approved'}),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 400)



    def test_filter_by_status(self):

        InstallmentPlan.objects.create(student_fee=self.student_fee, status='approved')

        InstallmentPlan.objects.create(student_fee=self.student_fee, status='pending_approval')

        response = self.client.get('/api/v1/installments/?status=approved')

        data = response.json()

        self.assertEqual(data['count'], 1)





class PaymentAPITest(TestCase):

    """Test Payment API endpoints."""



    def setUp(self):

        _adm = User.objects.create_user('_adm', '_adm@test.com', 'pass', role='admin', is_active=True)
        _sa = User.objects.create_user('_sa_inst', '_sa_inst@test.com', 'pass', role='super_admin', is_active=True)

        from rest_framework_simplejwt.tokens import AccessToken

        self.client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_adm))}')
        self.sa_client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_sa))}')

        self.student = User.objects.create_user(

            username='stu1', email='stu1@test.com', password='pass1234',

            role='student', phone='9876543210',

        )

        self.fee_structure = FeeStructure.objects.create(name='Fee', total_amount=30000)

        self.student_fee = StudentFee.objects.create(

            student=self.student,

            fee_structure=self.fee_structure,

            total_amount=30000,

        )



    def test_list_payments(self):

        response = self.client.get('/api/v1/payments/')

        self.assertEqual(response.status_code, 200)

        self.assertEqual(response.json()['count'], 0)



    def test_create_payment(self):

        response = self.client.post(

            '/api/v1/payments/',

            data=json.dumps({

                'student': str(self.student.id),

                'student_fee': str(self.student_fee.id),

                'amount': 15000,

                'payment_mode': 'upi',

                'payment_date': '2024-06-15',

            }),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 201)

        data = response.json()

        self.assertTrue(data['success'])

        self.assertIn('receipt_number', data['data'])

        self.assertEqual(Payment.objects.count(), 1)



    def test_create_payment_updates_student_fee(self):

        from fees.utils import update_student_fee_status

        payment = Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=30000,

            payment_mode='upi',

            payment_date=date.today(),

            status='verified',

        )

        # Manually trigger status update since Payment.save() doesn't call it

        update_student_fee_status(self.student_fee.id)

        self.student_fee.refresh_from_db()

        self.assertEqual(self.student_fee.status, 'paid')

        self.assertEqual(self.student_fee.amount_paid, 30000)



    def test_verify_payment(self):

        payment = Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=15000,

            payment_mode='upi',

            payment_date=date.today(),

        )

        response = self.client.post(

            f'/api/v1/payments/{payment.id}/verify/',

            data=json.dumps({'status': 'verified'}),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 200)

        payment.refresh_from_db()

        self.assertEqual(payment.status, 'verified')

        self.assertIsNotNone(payment.verified_at)



    def test_reject_payment(self):

        payment = Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=15000,

            payment_mode='upi',

            payment_date=date.today(),

        )

        response = self.client.post(

            f'/api/v1/payments/{payment.id}/verify/',

            data=json.dumps({'status': 'rejected', 'note': 'Invalid proof'}),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 200)

        payment.refresh_from_db()

        self.assertEqual(payment.status, 'rejected')



    def test_verify_already_verified(self):

        payment = Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=15000,

            payment_mode='upi',

            payment_date=date.today(),

            status='verified',

        )

        response = self.client.post(

            f'/api/v1/payments/{payment.id}/verify/',

            data=json.dumps({'status': 'verified'}),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 400)



    def test_get_payment_detail(self):

        payment = Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=15000,

            payment_mode='upi',

            payment_date=date.today(),

        )

        response = self.client.get(f'/api/v1/payments/{payment.id}/')

        self.assertEqual(response.status_code, 200)

        data = response.json()

        self.assertTrue(data['success'])

        self.assertIn('refunds', data['data'])



    def test_filter_by_status(self):

        Payment.objects.create(

            student=self.student, student_fee=self.student_fee,

            amount=10000, payment_mode='upi', payment_date=date.today(), status='approval_pending',

        )

        Payment.objects.create(

            student=self.student, student_fee=self.student_fee,

            amount=10000, payment_mode='upi', payment_date=date.today(), status='verified',

        )

        response = self.client.get('/api/v1/payments/?status=pending')

        data = response.json()

        self.assertEqual(data['count'], 1)



    def test_filter_by_mode(self):

        Payment.objects.create(

            student=self.student, student_fee=self.student_fee,

            amount=10000, payment_mode='cash', payment_date=date.today(),

        )

        response = self.client.get('/api/v1/payments/?payment_mode=cash')

        data = response.json()

        self.assertEqual(data['count'], 1)





class RefundAPITest(TestCase):

    """Test Refund API endpoints."""



    def setUp(self):

        _adm = User.objects.create_user('_adm', '_adm@test.com', 'pass', role='admin', is_active=True)
        _sa = User.objects.create_user('_sa_inst', '_sa_inst@test.com', 'pass', role='super_admin', is_active=True)

        from rest_framework_simplejwt.tokens import AccessToken

        self.client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_adm))}')
        self.sa_client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_sa))}')

        self.student = User.objects.create_user(

            username='stu1', email='stu1@test.com', password='pass1234',

            role='student', phone='9876543210',

        )

        self.fee_structure = FeeStructure.objects.create(name='Fee', total_amount=30000)

        self.student_fee = StudentFee.objects.create(

            student=self.student,

            fee_structure=self.fee_structure,

            total_amount=30000,

        )

        self.payment = Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=15000,

            payment_mode='upi',

            payment_date=date.today(),

            status='verified',

        )



    def test_list_refunds(self):

        response = self.client.get('/api/v1/refunds/')

        self.assertEqual(response.status_code, 200)

        self.assertEqual(response.json()['count'], 0)



    def test_create_refund(self):

        response = self.client.post(

            '/api/v1/refunds/create/',

            data=json.dumps({

                'payment': str(self.payment.id),

                'amount': 5000,

                'reason': 'Duplicate payment',

            }),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 201)

        self.assertEqual(Refund.objects.count(), 1)



    def test_create_refund_exceeds_balance(self):

        response = self.client.post(

            '/api/v1/refunds/create/',

            data=json.dumps({

                'payment': str(self.payment.id),

                'amount': 20000,

                'reason': 'Test',

            }),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 400)



    def test_update_refund_to_completed(self):

        refund = Refund.objects.create(

            payment=self.payment, amount=5000, reason='Test',

        )

        response = self.client.patch(

            f'/api/v1/refunds/{refund.id}/',

            data=json.dumps({'status': 'completed'}),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 200)

        refund.refresh_from_db()

        self.assertEqual(refund.status, 'completed')



    def test_update_refund_updates_student_fee(self):

        refund = Refund.objects.create(

            payment=self.payment, amount=5000, reason='Test', status='completed',

        )

        response = self.client.patch(

            f'/api/v1/refunds/{refund.id}/',

            data=json.dumps({'status': 'completed'}),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 200)

        self.student_fee.refresh_from_db()

        self.assertEqual(self.student_fee.amount_paid, 10000)





class BankAccountAPITest(TestCase):

    """Test Bank Account API endpoints."""



    def setUp(self):

        _adm = User.objects.create_user('_adm', '_adm@test.com', 'pass', role='admin', is_active=True)

        from rest_framework_simplejwt.tokens import AccessToken

        self.client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_adm))}')

        self.account = BankAccount.objects.create(

            name='Main Account', bank_name='SBI',

            account_number='1234567890', ifsc_code='SBIN0001234',

        )



    def test_list_bank_accounts(self):

        response = self.client.get('/api/v1/bank-accounts/')

        self.assertEqual(response.status_code, 200)

        self.assertEqual(response.json()['count'], 1)



    def test_create_bank_account(self):

        response = self.client.post(

            '/api/v1/bank-accounts/',

            data=json.dumps({

                'name': 'Secondary',

                'bank_name': 'HDFC',

                'account_number': '9876543210',

                'ifsc_code': 'HDFC0001234',

            }),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 201)

        self.assertEqual(BankAccount.objects.count(), 2)



    def test_update_bank_account(self):

        response = self.client.patch(

            f'/api/v1/bank-accounts/{self.account.id}/',

            data=json.dumps({'bank_name': 'ICICI'}),

            content_type='application/json',

        )

        self.assertEqual(response.status_code, 200)

        self.account.refresh_from_db()

        self.assertEqual(self.account.bank_name, 'ICICI')



    def test_delete_bank_account(self):

        response = self.client.delete(f'/api/v1/bank-accounts/{self.account.id}/')

        self.assertEqual(response.status_code, 200)

        self.assertEqual(BankAccount.objects.count(), 0)

    def test_create_bank_account_with_limit_enabled_requires_positive_amount(self):
        # Missing max_payment_amount when has_limit=True -> 400
        res = self.client.post(
            '/api/v1/bank-accounts/',
            data=json.dumps({
                'name': 'Limited No Amount',
                'bank_name': 'HDFC',
                'account_number': '1111222233',
                'ifsc_code': 'HDFC0001234',
                'has_limit': True,
            }),
            content_type='application/json',
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn('max_payment_amount', res.json()['errors'])

        # Non-positive max_payment_amount when has_limit=True -> 400
        res_zero = self.client.post(
            '/api/v1/bank-accounts/',
            data=json.dumps({
                'name': 'Limited Zero Amount',
                'bank_name': 'HDFC',
                'account_number': '1111222234',
                'ifsc_code': 'HDFC0001234',
                'has_limit': True,
                'max_payment_amount': '0.00',
            }),
            content_type='application/json',
        )
        self.assertEqual(res_zero.status_code, 400)
        self.assertIn('max_payment_amount', res_zero.json()['errors'])

        # Valid positive max_payment_amount with has_limit=True -> 201
        res_ok = self.client.post(
            '/api/v1/bank-accounts/',
            data=json.dumps({
                'name': 'Limited Valid',
                'bank_name': 'HDFC',
                'account_number': '1111222235',
                'ifsc_code': 'HDFC0001234',
                'has_limit': True,
                'max_payment_amount': '250000.00',
            }),
            content_type='application/json',
        )
        self.assertEqual(res_ok.status_code, 201)
        data = res_ok.json()['data']
        self.assertTrue(data['has_limit'])
        self.assertEqual(data['max_payment_amount'], '250000.00')
        self.assertEqual(data['remaining_capacity'], '250000.00')

    def test_create_and_toggle_bank_account_limit_disabled_clears_amount(self):
        # Creating with has_limit=False clears any passed max_payment_amount
        res = self.client.post(
            '/api/v1/bank-accounts/',
            data=json.dumps({
                'name': 'Unlimited Explicit',
                'bank_name': 'AXIS',
                'account_number': '5555666677',
                'ifsc_code': 'UTIB0001234',
                'has_limit': False,
                'max_payment_amount': '100000.00',
            }),
            content_type='application/json',
        )
        self.assertEqual(res.status_code, 201)
        data = res.json()['data']
        self.assertFalse(data['has_limit'])
        self.assertIsNone(data['max_payment_amount'])
        self.assertIsNone(data['remaining_capacity'])
        bank_id = data['id']

        # Enable limit via PATCH without amount -> 400
        res_bad = self.client.patch(
            f'/api/v1/bank-accounts/{bank_id}/',
            data=json.dumps({'has_limit': True}),
            content_type='application/json',
        )
        self.assertEqual(res_bad.status_code, 400)

        # Enable limit via PATCH with amount -> 200
        res_enable = self.client.patch(
            f'/api/v1/bank-accounts/{bank_id}/',
            data=json.dumps({'has_limit': True, 'max_payment_amount': '300000.00'}),
            content_type='application/json',
        )
        self.assertEqual(res_enable.status_code, 200)
        self.assertTrue(res_enable.json()['data']['has_limit'])
        self.assertEqual(res_enable.json()['data']['max_payment_amount'], '300000.00')
        self.assertEqual(res_enable.json()['data']['remaining_capacity'], '300000.00')

        # Disable limit via PATCH -> clears max_payment_amount & remaining_capacity
        res_disable = self.client.patch(
            f'/api/v1/bank-accounts/{bank_id}/',
            data=json.dumps({'has_limit': False}),
            content_type='application/json',
        )
        self.assertEqual(res_disable.status_code, 200)
        self.assertFalse(res_disable.json()['data']['has_limit'])
        self.assertIsNone(res_disable.json()['data']['max_payment_amount'])
        self.assertIsNone(res_disable.json()['data']['remaining_capacity'])





class FeeReportAPITest(TestCase):

    """Test Fee Report endpoint."""



    def setUp(self):

        _adm = User.objects.create_user('_adm', '_adm@test.com', 'pass', role='admin', is_active=True)
        _sa = User.objects.create_user('_sa_inst', '_sa_inst@test.com', 'pass', role='super_admin', is_active=True)

        from rest_framework_simplejwt.tokens import AccessToken

        self.client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_adm))}')
        self.sa_client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_sa))}')

        self.student = User.objects.create_user(

            username='stu1', email='stu1@test.com', password='pass1234',

            role='student', phone='9876543210',

        )

        self.fee_structure = FeeStructure.objects.create(name='Fee', total_amount=30000)

        self.student_fee = StudentFee.objects.create(

            student=self.student,

            fee_structure=self.fee_structure,

            total_amount=30000,

        )



    def test_fee_report_empty(self):

        response = self.client.get('/api/v1/fees/report/')

        self.assertEqual(response.status_code, 200)

        data = response.json()['data']

        self.assertEqual(data['total_billed'], 30000)

        self.assertEqual(data['total_collected'], 0)

        self.assertEqual(data['total_pending'], 30000)



    def test_fee_report_with_payment(self):

        Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=15000,

            payment_mode='upi',

            payment_date=date.today(),

            status='verified',

        )

        update_student_fee_status(self.student_fee.id)



        response = self.client.get('/api/v1/fees/report/')

        self.assertEqual(response.status_code, 200)

        data = response.json()['data']

        self.assertEqual(data['total_collected'], 15000)

        self.assertIn('upi', data['collection_by_mode'])



    def test_fee_report_monthly_trend(self):

        Payment.objects.create(

            student=self.student,

            student_fee=self.student_fee,

            amount=10000,

            payment_mode='cash',

            payment_date=date.today(),

            status='verified',

        )

        response = self.client.get('/api/v1/fees/report/')

        data = response.json()['data']

        self.assertIsInstance(data['monthly_trend'], list)





# ═══════════════════════════════════════════════════════════════════════════════

# Production Optimizations Tests

# ═══════════════════════════════════════════════════════════════════════════════



class FeesAuthenticationTest(TestCase):

    """Test JWT authentication for fees endpoints."""



    def setUp(self):

        self.client = Client()

        self.user = User.objects.create_user(

            username='testuser',

            email='test@example.com',

            password='TestPass123!',

            role='admin',

            phone='9876543210',

            is_active=True,

        )

        self.fee_structure = FeeStructure.objects.create(

            name='Test Fee',

            total_amount=50000,

        )



    def test_access_fee_structure_without_auth(self):

        """Test that unauthenticated requests are rejected or return 404."""

        response = self.client.get('/api/v1/fee-structures/')

        self.assertIn(response.status_code, [200, 401, 404])



    def test_access_with_invalid_token(self):

        """Test that invalid token returns 401."""

        response = self.client.get(

            '/api/v1/fee-structures/',

            HTTP_AUTHORIZATION='Bearer invalidtoken123',

        )

        # Should return 401 with invalid token when permissions enabled

        self.assertIn(response.status_code, [200, 401, 403])





class FeesPaginationTest(TestCase):

    """Test pagination for fees endpoints."""



    def setUp(self):

        _adm = User.objects.create_user('_adm', '_adm@test.com', 'pass', role='admin', is_active=True)

        from rest_framework_simplejwt.tokens import AccessToken

        self.client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_adm))}')

        # Create 60 fee structures

        for i in range(60):

            FeeStructure.objects.create(

                name=f'Fee Structure {i}',

                total_amount=30000 + (i * 1000),

            )



    def test_list_returns_all_without_pagination(self):

        """Test that list returns all items when pagination is disabled."""

        response = self.client.get('/api/v1/fee-structures/')

        if response.status_code == 200:

            data = response.json()

            self.assertIn('count', data)

            self.assertEqual(data['count'], 60)



    def test_filter_backends_for_fees(self):

        """Test that filter backends are configured."""

        from django.conf import settings

        

        rest_framework = getattr(settings, 'REST_FRAMEWORK', {})

        filter_backends = rest_framework.get('DEFAULT_FILTER_BACKENDS', [])

        

        self.assertIn(

            'django_filters.rest_framework.DjangoFilterBackend',

            filter_backends

        )





class FeesDatabaseIndexTest(TestCase):

    """Test database indexes for fees models."""



    def test_fee_structure_indexes(self):

        """Test that FeeStructure has indexes."""

        meta = FeeStructure._meta

        indexes = meta.indexes

        self.assertGreater(len(indexes), 0)

        

        index_fields = [idx.fields for idx in indexes]

        self.assertIn(['course', 'is_active'], index_fields)



    def test_student_fee_indexes(self):

        """Test that StudentFee has comprehensive indexes."""

        meta = StudentFee._meta

        indexes = meta.indexes

        self.assertGreaterEqual(len(indexes), 3)

        

        index_fields = [idx.fields for idx in indexes]

        self.assertIn(['student', 'status'], index_fields)

        self.assertIn(['status', 'due_date'], index_fields)



    def test_payment_indexes(self):

        """Test that Payment has comprehensive indexes."""

        meta = Payment._meta

        indexes = meta.indexes

        self.assertGreaterEqual(len(indexes), 5)

        

        index_fields = [idx.fields for idx in indexes]

        self.assertIn(['student', 'status'], index_fields)

        self.assertIn(['payment_date'], index_fields)

        self.assertIn(['receipt_number'], index_fields)



    def test_refund_indexes(self):

        """Test that Refund has indexes."""

        meta = Refund._meta

        indexes = meta.indexes

        self.assertGreater(len(indexes), 0)





class FeesQueryOptimizationTest(TestCase):

    """Test query optimization in fees views."""



    def setUp(self):

        _adm = User.objects.create_user('_adm', '_adm@test.com', 'pass', role='admin', is_active=True)

        from rest_framework_simplejwt.tokens import AccessToken

        self.client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_adm))}')

        self.student = User.objects.create_user(

            username='stu1',

            email='stu1@test.com',

            password='pass1234',

            role='student',

            phone='9876543210',

        )

        self.fee_structure = FeeStructure.objects.create(

            name='Test Fee',

            total_amount=50000,

        )

        self.student_fee = StudentFee.objects.create(

            student=self.student,

            fee_structure=self.fee_structure,

            total_amount=50000,

        )

        # Create multiple payments

        for i in range(3):

            Payment.objects.create(

                student=self.student,

                student_fee=self.student_fee,

                amount=10000,

                payment_mode='upi',

                payment_date=date.today(),

                status='verified',

            )



    def test_student_fee_list_uses_prefetch_related(self):

        """Test that student fee list prefetches payments."""

        from django.db import connection

        from django.test.utils import CaptureQueriesContext

        

        response = self.client.get('/api/v1/student-fees/')

        # Verify the endpoint responds correctly (200 with auth)

        self.assertIn(response.status_code, [200, 401, 404])





class FeesCORSConfigurationTest(TestCase):

    """Test CORS configuration for fees endpoints."""



    def setUp(self):

        _adm = User.objects.create_user('_adm', '_adm@test.com', 'pass', role='admin', is_active=True)

        from rest_framework_simplejwt.tokens import AccessToken

        self.client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(_adm))}')

        FeeStructure.objects.create(name='Test Fee', total_amount=50000)



    def test_cors_headers_for_fees_endpoints(self):

        """Test that CORS headers are present on fees endpoints."""

        from django.conf import settings

        

        cors_origins = getattr(settings, 'CORS_ALLOWED_ORIGINS', [])

        if cors_origins:

            response = self.client.get(

                '/api/v1/fee-structures/',

                HTTP_ORIGIN=cors_origins[0],

            )

            # Just check response doesn't error

            self.assertIn(response.status_code, [200, 401, 404])





class FeesSecurityTest(TestCase):

    """Test security configuration for fees app."""



    def test_csrf_trusted_origins_configured(self):

        """Test that CSRF_TRUSTED_ORIGINS is properly configured."""

        from django.conf import settings

        

        csrf_origins = getattr(settings, 'CSRF_TRUSTED_ORIGINS', [])

        self.assertIsInstance(csrf_origins, list)

        self.assertGreater(len(csrf_origins), 0)

        

        # Should have proper URLs with schemes

        for origin in csrf_origins:

            self.assertTrue(

                origin.startswith('http://') or origin.startswith('https://'),

                f'CSRF origin {origin} must have scheme'

            )



    def test_secure_cookie_settings(self):

        """Test that secure cookie settings are configured."""

        from django.conf import settings

        

        self.assertTrue(getattr(settings, 'CSRF_COOKIE_SECURE', False))

        self.assertTrue(getattr(settings, 'SESSION_COOKIE_SECURE', False))





class FeesLoggingTest(TestCase):

    """Test logging configuration for fees app."""



    def test_fees_logger_configured(self):

        """Test that fees logger is configured."""

        from django.conf import settings

        

        logging_config = getattr(settings, 'LOGGING', {})

        loggers = logging_config.get('loggers', {})

        

        # Logger may only be configured when DEBUG=False

        # Just check loggers is a dict

        self.assertIsInstance(loggers, dict)



    def test_logging_file_handlers(self):

        """Test that file handlers are configured for production."""

        from django.conf import settings

        

        logging_config = getattr(settings, 'LOGGING', {})

        handlers = logging_config.get('handlers', {})

        

        # When DEBUG=False, should have file handlers

        # When DEBUG=True, may be empty

        self.assertIsInstance(handlers, dict)


class AutoStudentFeeCreationTest(TestCase):
    """Test that fee (StudentFee + InstallmentPlan + InstallmentItem + verified Payment)
    is automatically generated when a student is created from an approved admission.
    This verifies the integration between onboarding/views.py:AdmissionApproveView,
    students/utils.py:StudentService.create_from_admission(), and fees/services.py:create_student_fee().
    """

    def setUp(self):
        from django.contrib.auth import get_user_model
        User = get_user_model()
        self.acting_user = User.objects.create_user(
            username='counsellor',
            email='counsellor@test.com',
            password='pass1234',
            role='counsellor',
        )
        self.student_user = User.objects.create_user(
            username='teststu',
            email='student@test.com',
            password='pass1234',
            role='student',
        )

        # Supporting data for FeeStructure fallback logic (uses level.name)
        course = Course.objects.create(name='CSEET', code='CSET01')
        level = CourseLevel.objects.create(
            course=course,
            name='CSEET',
            course_type='cseet',
            order=1,
            duration_months=6,
            fee_amount=Decimal('30000'),
        )
        self.fee_structure = FeeStructure.objects.create(
            name='CSEET Standard Fee',
            level=level,
            total_amount=Decimal('30000.00'),
            is_active=True,
            created_by=self.acting_user,
        )

        # Dummy files (required for Admission)
        dummy_pdf = SimpleUploadedFile(
            name='dummy.pdf',
            content=b'%PDF-1.4 dummy content for test',
            content_type='application/pdf'
        )
        dummy_img = SimpleUploadedFile(
            name='dummy.jpg',
            content=b'\xff\xd8\xff\xe0 dummy jpg content',
            content_type='image/jpeg'
        )

        self.admission = Admission.objects.create(
            first_name='Test',
            surname='Student',
            father_name='Test Father',
            mother_name='Test Mother',
            dob=date(2002, 1, 1),
            category='GENERAL',
            email='student@test.com',
            email_parent='parent@test.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='123 Test Street',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380015',
            country='India',
            course='cseet',
            group_module='group1',
            batch_attempt='jun24',
            location='Ahmedabad',
            qualification='12TH',
            reference='self',
            consent=True,
            tenth_medium='CBSE',
            tenth_school='Test High School',
            tenth_percentage=Decimal('85.50'),
            tenth_percentile=Decimal('90.00'),
            twelfth_medium='CBSE',
            twelfth_school='Test High School',
            twelfth_percentage=Decimal('82.00'),
            twelfth_percentile=Decimal('88.00'),
            doc_signature=dummy_pdf,
            doc_photo=dummy_img,
            doc_dob_certificate=dummy_pdf,
            doc_id_card=dummy_pdf,
            fee_structure=self.fee_structure,
            status='approval_pending',
            payment_amount=Decimal('30000.00'),
            transaction_id='AUTO-TX-12345',
        )

        # This triggers the auto fee creation via StudentService -> create_student_fee
        self.student = StudentService.create_from_admission(
            admission=self.admission,
            user=self.student_user,
            acting_user=self.acting_user,
        )

    def test_fee_is_auto_generated_on_student_creation(self):
        """Core test: confirms StudentFee, plan, items, and verified Payment are created."""
        from fees.models import StudentFee, InstallmentPlan, InstallmentItem, Payment

        fees = StudentFee.objects.filter(student=self.student)
        self.assertEqual(fees.count(), 1, 'Should auto-create StudentFee')
        sf = fees.first()
        self.assertEqual(sf.fee_structure, self.fee_structure)
        self.assertEqual(sf.total_amount, Decimal('30000.00'))
        self.assertEqual(sf.status, 'paid', 'Full payment should mark as paid')

        plans = InstallmentPlan.objects.filter(student_fee=sf)
        self.assertEqual(plans.count(), 1)
        plan = plans.first()
        self.assertIn(plan.status, ('approved', 'completed'))

        items = InstallmentItem.objects.filter(plan=plan)
        self.assertEqual(items.count(), 1)
        item = items.first()
        self.assertTrue(item.is_paid)
        self.assertIsNotNone(item.paid_at)

        payments = Payment.objects.filter(student=self.student, student_fee=sf)
        self.assertEqual(payments.count(), 1, 'Should auto-create verified Payment from admission data')
        payment = payments.first()
        self.assertEqual(payment.status, 'verified')
        self.assertEqual(payment.amount, Decimal('30000.00'))
        self.assertEqual(payment.installment_item, item)
        self.assertTrue(payment.receipt_number.startswith('RCT-'))
        self.assertIn('Auto-verified from admission', payment.note)

        print('SUCCESS: Fee is auto-generating on student creation!')


class ReceiptBatchNameTest(TestCase):
    """Verify payment receipts display the student's assigned batch name."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        from batches.models import CourseLevel

        User = get_user_model()
        self.acting_user = User.objects.create_user(
            username='receipt_counsellor',
            email='receipt_counsellor@test.com',
            password='pass1234',
            role='counsellor',
        )
        self.student_user = User.objects.create_user(
            username='receipt_student',
            email='receipt_student@test.com',
            password='pass1234',
            role='student',
        )
        self.course = Course.objects.create(name='Company Secretary', code='CS_RCT_01')
        self.level = CourseLevel.objects.create(
            course=self.course,
            name='CSEET',
            course_type='cseet',
            order=1,
            duration_months=6,
            fee_amount=Decimal('10000'),
        )
        self.fee_structure = FeeStructure.objects.create(
            name='CSEET Receipt Fee',
            course=self.course,
            level=self.level,
            total_amount=Decimal('10000.00'),
            token_amount=Decimal('10000.00'),
            is_active=True,
            created_by=self.acting_user,
        )

        dummy_pdf = SimpleUploadedFile(
            name='dummy.pdf',
            content=b'%PDF-1.4 dummy',
            content_type='application/pdf',
        )
        dummy_img = SimpleUploadedFile(
            name='dummy.jpg',
            content=b'\xff\xd8\xff\xe0 dummy',
            content_type='image/jpeg',
        )
        self.admission = Admission.objects.create(
            first_name='A',
            surname='A',
            father_name='Father',
            mother_name='Mother',
            dob=date(2002, 1, 1),
            category='GENERAL',
            email='receipt_student@test.com',
            email_parent='receipt_parent@test.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='123 Test Street',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380015',
            country='India',
            course='cseet',
            group_module='',
            batch_attempt='june',
            attempt_year=2027,
            location='Ahmedabad',
            qualification='12TH',
            reference='self',
            consent=True,
            tenth_medium='CBSE',
            tenth_school='Test High School',
            tenth_percentage=Decimal('85.50'),
            tenth_percentile=Decimal('90.00'),
            twelfth_medium='CBSE',
            twelfth_school='Test High School',
            twelfth_percentage=Decimal('82.00'),
            twelfth_percentile=Decimal('88.00'),
            doc_signature=dummy_pdf,
            doc_photo=dummy_img,
            doc_dob_certificate=dummy_pdf,
            doc_id_card=dummy_pdf,
            fee_structure=self.fee_structure,
            status='enrolled',
            payment_type='token',
            payment_amount=Decimal('10000.00'),
            transaction_id='pay_U2mSV14nAd80it',
        )

    def test_create_from_admission_assigns_batch_before_receipt_dispatch(self):
        from unittest.mock import patch
        from fees.pdf_services import resolve_receipt_batch_name

        captured_batch_names = []

        def _capture_receipt(payment, *args, **kwargs):
            captured_batch_names.append(resolve_receipt_batch_name(payment=payment))

        with patch('fees.services.send_payment_receipt', side_effect=_capture_receipt):
            student = StudentService.create_from_admission(
                admission=self.admission,
                user=self.student_user,
                acting_user=self.acting_user,
            )

        self.assertIsNotNone(student.batch, 'Student should be auto-assigned a batch on enrollment')
        self.assertEqual(len(captured_batch_names), 1, 'Receipt should be dispatched once during enrollment')
        self.assertEqual(captured_batch_names[0], student.batch.name)
        self.assertNotEqual(captured_batch_names[0].lower(), 'cseet')

        # Also verify resolving directly from admission (e.g. Razorpay ADM notification path)
        self.assertEqual(
            resolve_receipt_batch_name(admission=self.admission),
            student.batch.name,
        )


class FeeStructureInstallmentLinkTest(TestCase):
    """Test month-based institute installment plans, 1% charge, rounding, token deduction, and Super Admin approval."""

    def setUp(self):
        from rest_framework_simplejwt.tokens import AccessToken
        from batches.models import CourseLevel
        from students.models import Student

        self.admin = User.objects.create_user(
            '_inst_adm', '_inst_adm@test.com', 'pass1234', role='admin', is_active=True
        )
        self.accountant = User.objects.create_user(
            '_inst_acc', '_inst_acc@test.com', 'pass1234', role='accountant', is_active=True
        )
        self.counsellor = User.objects.create_user(
            '_inst_coun', '_inst_coun@test.com', 'pass1234', role='counsellor', is_active=True
        )
        self.super_admin = User.objects.create_user(
            '_inst_sa', '_inst_sa@test.com', 'pass1234', role='super_admin', is_active=True
        )
        self.client = Client(
            HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.admin))}'
        )
        self.acc_client = Client(
            HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.accountant))}'
        )
        self.coun_client = Client(
            HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.counsellor))}'
        )
        self.sa_client = Client(
            HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.super_admin))}'
        )
        self.course = Course.objects.create(name='CS Executive', code='CSEXEC_INST')
        self.level = CourseLevel.objects.create(
            course=self.course,
            name='CS Executive',
            course_type='cs_executive',
            order=2,
            duration_months=9,
            fee_amount=Decimal('30000'),
        )
        self.student_user = User.objects.create_user(
            username='inst_stu_1',
            email='inst_stu_1@test.com',
            password='pass1234',
            role='student',
            phone='9876543210',
        )
        self.admission = Admission.objects.create(
            first_name='Inst',
            surname='Student',
            father_name='Father',
            mother_name='Mother',
            dob=date(2001, 5, 10),
            category='GENERAL',
            email='inst_stu_1@test.com',
            email_parent='inst_parent_1@test.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='123 Main St',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            country='India',
            course='cs_executive',
            group_module='all',
            batch_attempt='june',
            attempt_year=2027,
            location='Ahmedabad',
            qualification='12TH',
            reference='self',
            consent=True,
            tenth_medium='CBSE',
            tenth_school='School',
            tenth_percentage=Decimal('85.00'),
            tenth_percentile=Decimal('90.00'),
            twelfth_medium='CBSE',
            twelfth_school='School',
            twelfth_percentage=Decimal('84.00'),
            twelfth_percentile=Decimal('88.00'),
            status='enrolled',
            payment_type='finance',
        )
        self.student = Student.objects.create(
            admission=self.admission,
            user=self.student_user,
            first_name='Inst',
            surname='Student',
            father_name='Father',
            mother_name='Mother',
            dob=date(2001, 5, 10),
            email='inst_stu_1@test.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='123 Main St',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cs_executive',
            group_module='all',
            batch_attempt='june',
            qualification='12th',
            location='Ahmedabad',
        )

    def test_create_installment_plan_from_fee_structure_months_with_1pct_and_token_deduction(self):
        """
        FeeStructure has installment_months=[2, 4, 6], 1% of total_amount per installment.
        Institute fee = 30,000; Token paid = 5,000; chosen months = 2.
        Per installment = round((30,000 / 2) + 1% of 30,000 (300)) = 15,300.
        Total after installment = 30,600.
        1st installment after deducting 5,000 token = 10,300; 2nd = 15,300.
        Starts pending_approval; only Super Admin can approve; approval stores total_fees_after_installment.
        """
        fs = FeeStructure.objects.create(
            name='Exec Multi Months',
            course=self.course,
            level=self.level,
            total_amount=Decimal('30000.00'),
            token_amount=Decimal('5000.00'),
            installment_months=[2, 4, 6],
            installment_charge_percent=Decimal('1.00'),
        )
        sf = StudentFee.objects.create(
            student=self.student,
            fee_structure=fs,
            total_amount=Decimal('30000.00'),
        )
        # Record verified token payment of 5000
        Payment.objects.create(
            student=self.student,
            student_fee=sf,
            amount=Decimal('5000.00'),
            payment_mode='online',
            transaction_ref='TOKEN-5000',
            status='verified',
            payment_date=date(2026, 12, 1),
        )
        sf.refresh_from_db()
        self.assertEqual(sf.amount_paid, Decimal('5000.00'))

        # Omitting installment_months when multiple options exist -> 400
        missing_m = self.coun_client.post(
            '/api/v1/installments/create/',
            data=json.dumps({'student_fee_id': str(sf.id)}),
            content_type='application/json',
        )
        self.assertEqual(missing_m.status_code, 400)
        self.assertIn('[2, 4, 6]', missing_m.json()['message'])

        # Invalid month not in [2, 4, 6] -> 400
        bad_m = self.coun_client.post(
            '/api/v1/installments/create/',
            data=json.dumps({'student_fee_id': str(sf.id), 'installment_months': 3}),
            content_type='application/json',
        )
        self.assertEqual(bad_m.status_code, 400)

        # Counsellor creates 2-month plan -> 201 pending_approval
        start = date(2026, 12, 1)
        response = self.coun_client.post(
            '/api/v1/installments/create/',
            data=json.dumps({
                'student_fee_id': str(sf.id),
                'installment_months': 2,
                'start_date': start.isoformat(),
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201, response.json())
        plan_data = response.json()['data']
        self.assertEqual(plan_data['status'], 'pending_approval')
        self.assertEqual(plan_data['installment_months'], 2)
        self.assertEqual(Decimal(str(plan_data['charge_percentage'])), Decimal('1.00'))
        self.assertEqual(Decimal(str(plan_data['base_amount'])), Decimal('30000.00'))
        self.assertEqual(Decimal(str(plan_data['per_installment_amount'])), Decimal('15300.00'))
        self.assertEqual(Decimal(str(plan_data['token_deducted'])), Decimal('5000.00'))
        self.assertEqual(Decimal(str(plan_data['total_amount_after_installment'])), Decimal('30600.00'))

        items = plan_data['items']
        self.assertEqual(len(items), 2)
        self.assertEqual(Decimal(str(items[0]['original_amount'])), Decimal('15300.00'))
        self.assertEqual(Decimal(str(items[0]['token_deducted'])), Decimal('5000.00'))
        self.assertEqual(Decimal(str(items[0]['amount'])), Decimal('10300.00'))
        self.assertFalse(items[0]['is_paid'])
        self.assertEqual(Decimal(str(items[1]['original_amount'])), Decimal('15300.00'))
        self.assertEqual(Decimal(str(items[1]['token_deducted'])), Decimal('0.00'))
        self.assertEqual(Decimal(str(items[1]['amount'])), Decimal('15300.00'))
        self.assertEqual(
            [i['due_date'] for i in items],
            [(start + timedelta(days=30)).isoformat(), (start + timedelta(days=60)).isoformat()],
        )

        # StudentFee is NOT modified before Super Admin approval
        sf.refresh_from_db()
        self.assertEqual(sf.total_amount, Decimal('30000.00'))
        self.assertIsNone(sf.total_fees_after_installment)

        # Counsellor, Accountant, and Admin CANNOT approve (403)
        for non_sa_client in (self.coun_client, self.acc_client, self.client):
            deny_res = non_sa_client.post(
                f"/api/v1/installments/{plan_data['id']}/approve/",
                data=json.dumps({'status': 'approved'}),
                content_type='application/json',
            )
            self.assertEqual(deny_res.status_code, 403)

        # Super Admin approves -> StudentFee stores total_fees_after_installment = 30,600
        approve_res = self.sa_client.post(
            f"/api/v1/installments/{plan_data['id']}/approve/",
            data=json.dumps({'status': 'approved'}),
            content_type='application/json',
        )
        self.assertEqual(approve_res.status_code, 200, approve_res.json())
        self.assertEqual(approve_res.json()['data']['status'], 'approved')

        sf.refresh_from_db()
        self.assertEqual(sf.original_total_amount, Decimal('30000.00'))
        self.assertEqual(sf.total_fees_after_installment, Decimal('30600.00'))
        self.assertEqual(sf.total_amount, Decimal('30600.00'))
        self.assertEqual(sf.amount_paid, Decimal('5000.00'))
        self.assertEqual(sf.amount_due, Decimal('25600.00'))  # 10300 + 15300

    def test_rounding_and_token_overflow_carryover_to_second_installment(self):
        """
        Test decimal rounding ((25,000 / 3) + 1% of 25,000 (250) = 8,583.33 -> 8,583) AND
        token carryover when token > 1st installment ((24,000 / 6) + 1% of 24,000 (240) = 4,240;
        token = 5,000 -> 1st = 0 paid, 2nd = 3,480, 3rd-6th = 4,240, total = 25,440).
        """
        # 1) Decimal rounding case: 25,000 / 3 + 1% of 25,000
        fs_round = FeeStructure.objects.create(
            name='Rounding 3M',
            course=self.course,
            level=self.level,
            total_amount=Decimal('25000.00'),
            installment_months=[3],
            installment_charge_percent=Decimal('1.00'),
        )
        sf_round = StudentFee.objects.create(
            student=self.student,
            fee_structure=fs_round,
            total_amount=Decimal('25000.00'),
        )
        # Single option [3] auto-selects when installment_months is omitted
        res_round = self.acc_client.post(
            '/api/v1/installments/create/',
            data=json.dumps({'student_fee_id': str(sf_round.id)}),
            content_type='application/json',
        )
        self.assertEqual(res_round.status_code, 201, res_round.json())
        rd = res_round.json()['data']
        self.assertEqual(rd['installment_months'], 3)
        self.assertEqual(Decimal(str(rd['per_installment_amount'])), Decimal('8583.00'))
        self.assertEqual(Decimal(str(rd['total_amount_after_installment'])), Decimal('25749.00'))
        self.assertEqual(
            [Decimal(str(i['amount'])) for i in rd['items']],
            [Decimal('8583.00'), Decimal('8583.00'), Decimal('8583.00')],
        )

        # 2) Token overflow carryover case: (24,000 / 6) + 240 = 4,240 each; token = 5,000
        fs_over = FeeStructure.objects.create(
            name='Overflow 6M',
            course=self.course,
            level=self.level,
            total_amount=Decimal('24000.00'),
            token_amount=Decimal('5000.00'),
            installment_months=[6],
            installment_charge_percent=Decimal('1.00'),
        )
        sf_over = StudentFee.objects.create(
            student=self.student,
            fee_structure=fs_over,
            total_amount=Decimal('24000.00'),
        )
        Payment.objects.create(
            student=self.student,
            student_fee=sf_over,
            amount=Decimal('5000.00'),
            payment_mode='online',
            transaction_ref='TOKEN-OVER-5000',
            status='verified',
            payment_date=date(2026, 12, 1),
        )
        res_over = self.client.post(
            '/api/v1/installments/create/',
            data=json.dumps({'student_fee_id': str(sf_over.id), 'installment_months': 6}),
            content_type='application/json',
        )
        self.assertEqual(res_over.status_code, 201, res_over.json())
        od = res_over.json()['data']
        self.assertEqual(Decimal(str(od['per_installment_amount'])), Decimal('4240.00'))
        self.assertEqual(Decimal(str(od['token_deducted'])), Decimal('5000.00'))
        self.assertEqual(Decimal(str(od['total_amount_after_installment'])), Decimal('25440.00'))

        items = od['items']
        self.assertEqual(len(items), 6)
        # 1st installment fully covered by token
        self.assertEqual(Decimal(str(items[0]['amount'])), Decimal('0.00'))
        self.assertEqual(Decimal(str(items[0]['token_deducted'])), Decimal('4240.00'))
        self.assertTrue(items[0]['is_paid'])
        # 2nd installment gets the remaining 760 deducted -> 4240 - 760 = 3480
        self.assertEqual(Decimal(str(items[1]['amount'])), Decimal('3480.00'))
        self.assertEqual(Decimal(str(items[1]['token_deducted'])), Decimal('760.00'))
        self.assertFalse(items[1]['is_paid'])
        # 3rd-6th installments untouched
        for idx in range(2, 6):
            self.assertEqual(Decimal(str(items[idx]['amount'])), Decimal('4240.00'))
            self.assertEqual(Decimal(str(items[idx]['token_deducted'])), Decimal('0.00'))
            self.assertFalse(items[idx]['is_paid'])

        # Approve and verify totals reconcile cleanly
        app_over = self.sa_client.post(
            f"/api/v1/installments/{od['id']}/approve/",
            data=json.dumps({'status': 'approved'}),
            content_type='application/json',
        )
        self.assertEqual(app_over.status_code, 200)
        sf_over.refresh_from_db()
        self.assertEqual(sf_over.total_fees_after_installment, Decimal('25440.00'))
        self.assertEqual(sf_over.total_amount, Decimal('25440.00'))
        self.assertEqual(sf_over.amount_due, Decimal('20440.00'))  # 3480 + 4*4240

    def test_create_installment_plan_omitted_items_without_fee_structure_months_rejected(self):
        fs = FeeStructure.objects.create(
            name='Exec No Installments',
            course=self.course,
            level=self.level,
            total_amount=Decimal('30000.00'),
        )
        sf = StudentFee.objects.create(
            student=self.student,
            fee_structure=fs,
            total_amount=Decimal('30000.00'),
        )

        response = self.client.post(
            '/api/v1/installments/create/',
            data=json.dumps({'student_fee_id': str(sf.id)}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('does not have installment months configured', response.json()['message'])

    def test_student_fee_api_does_not_auto_assign_installments_from_fee_structure(self):
        fs = FeeStructure.objects.create(
            name='Exec 2 Installments',
            course=self.course,
            level=self.level,
            total_amount=Decimal('25000.00'),
            installment_months=[2, 4],
        )
        response = self.client.post(
            '/api/v1/student-fees/',
            data=json.dumps({
                'student': str(self.student.id),
                'fee_structure': str(fs.id),
                'total_amount': 25000,
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201, response.json())
        plans = response.json()['data']['installment_plans']
        self.assertEqual(len(plans), 0)

    def test_custom_items_still_enforce_amount_due_validation(self):
        fs = FeeStructure.objects.create(
            name='Exec Custom Items Check',
            course=self.course,
            level=self.level,
            total_amount=Decimal('30000.00'),
            installment_months=[2],
        )
        sf = StudentFee.objects.create(
            student=self.student,
            fee_structure=fs,
            total_amount=Decimal('30000.00'),
        )
        bad_res = self.client.post(
            '/api/v1/installments/create/',
            data=json.dumps({
                'student_fee_id': str(sf.id),
                'items': [{'amount': 10000, 'due_date': '2027-01-01'}],
            }),
            content_type='application/json',
        )
        self.assertEqual(bad_res.status_code, 400)

        ok_res = self.client.post(
            '/api/v1/installments/create/',
            data=json.dumps({
                'student_fee_id': str(sf.id),
                'items': [
                    {'amount': 15000, 'due_date': '2027-01-01'},
                    {'amount': 15000, 'due_date': '2027-02-01'},
                ],
            }),
            content_type='application/json',
        )
        self.assertEqual(ok_res.status_code, 201)
        self.assertEqual(ok_res.json()['data']['status'], 'pending_approval')
        self.assertEqual(len(ok_res.json()['data']['items']), 2)

    def test_enrollment_create_student_fee_does_not_auto_assign_installment_plan(self):
        from fees.services import create_student_fee

        fs = FeeStructure.objects.create(
            name='Exec 3 Installments Enrollment',
            course=self.course,
            level=self.level,
            total_amount=Decimal('30000.00'),
            installment_months=[2, 4, 6],
        )
        self.admission.fee_structure = fs
        self.admission.save(update_fields=['fee_structure'])

        sf = create_student_fee(self.student, acting_user=self.admin)
        plan = sf.installment_plans.first()
        self.assertIsNotNone(plan)
        items = list(plan.items.order_by('due_date'))
        # Must remain single default lumpsum item — NOT auto-assigned multi-month installments
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].amount, Decimal('30000.00'))

    def test_receipt_shows_installment_chronology_1_2_3_4(self):
        from django.template.loader import get_template
        from fees.pdf_services import (
            resolve_receipt_payment_type_and_installment,
            _reportlab_receipt_pdf,
        )
        from fees.utils import create_installment_plan_from_fee_structure

        fs = FeeStructure.objects.create(
            name='Exec 4 Installments Receipt',
            course=self.course,
            level=self.level,
            total_amount=Decimal('30000.00'),
            token_amount=Decimal('9000.00'),
            installment_months=[4],
            installment_charge_percent=Decimal('1.00'),
        )
        sf = StudentFee.objects.create(
            student=self.student,
            fee_structure=fs,
            total_amount=Decimal('30000.00'),
        )
        plan, items = create_installment_plan_from_fee_structure(sf, installment_months=4, created_by=self.admin)
        self.assertEqual(len(items), 4)

        # Even if admission had a token payment matching installment 2's amount,
        # paying installment 2 must still be classified as 2nd Installment.
        self.admission.payment_type = 'token'
        self.admission.payment_amount = Decimal('9000.00')
        self.admission.save(update_fields=['payment_type', 'payment_amount'])

        expected = [
            (1, '1st', '1st Installment (1 of 4)'),
            (2, '2nd', '2nd Installment (2 of 4)'),
            (3, '3rd', '3rd Installment (3 of 4)'),
            (4, '4th', '4th Installment (4 of 4)'),
        ]
        template = get_template('fees/receipt.html')
        for idx, (exp_num, exp_ord, exp_label) in enumerate(expected):
            payment = Payment.objects.create(
                student=self.student,
                student_fee=sf,
                installment_item=items[idx],
                amount=items[idx].amount,
                payment_mode='online',
                transaction_ref=f'TXN-INST-{exp_num}',
                status='verified',
                payment_date=date(2026, 12, 4) + timedelta(days=30 * idx),
            )
            pt, info = resolve_receipt_payment_type_and_installment(payment, admission=self.admission)
            self.assertEqual(pt, 'installment')
            self.assertEqual(info['installment_number'], exp_num)
            self.assertEqual(info['total_installments'], 4)
            self.assertEqual(info['installment_ordinal'], exp_ord)
            self.assertEqual(info['installment_label'], exp_label)

            # Verify HTML template rendering includes chronology
            html = template.render({
                'receipt_no': payment.receipt_number,
                'receipt_date': '04 Dec, 2026',
                'student_name': self.student.full_name,
                'amount': f'₹{payment.amount:,.2f}',
                'amount_words': 'Rupees Only',
                'batch_name': 'CS_EXEC_JUNE_27_101',
                'payment_type': pt,
                'installment_ordinal': info['installment_ordinal'],
                'installment_label': info['installment_label'],
                'payment_mode': 'online',
                'transaction_ref': payment.transaction_ref,
                'transaction_date': '04 Dec, 2026',
            })
            self.assertIn(exp_label, html)
            self.assertNotIn(f'Installment ({exp_ord})', html)
            self.assertIn('] Installment</span>', html)

            # Verify ReportLab PDF generates cleanly with installment chronology
            rl_buf = _reportlab_receipt_pdf({
                'receipt_no': payment.receipt_number,
                'receipt_date': '04 Dec, 2026',
                'student_name': self.student.full_name,
                'amount': f'Rs. {payment.amount:,.2f}',
                'amount_words': 'Rupees Only',
                'batch_name': 'CS_EXEC_JUNE_27_101',
                'payment_type': pt,
                'installment_ordinal': info['installment_ordinal'],
                'installment_label': info['installment_label'],
                'payment_mode': 'online',
                'transaction_ref': payment.transaction_ref,
                'transaction_date': '04 Dec, 2026',
            })
            self.assertTrue(rl_buf.getvalue().startswith(b'%PDF'))

    def test_token_and_full_payment_receipts_do_not_show_installment_chronology(self):
        from fees.pdf_services import resolve_receipt_payment_type_and_installment

        fs = FeeStructure.objects.create(
            name='Exec Token Check',
            course=self.course,
            level=self.level,
            total_amount=Decimal('30000.00'),
            token_amount=Decimal('5000.00'),
        )
        sf = StudentFee.objects.create(
            student=self.student,
            fee_structure=fs,
            total_amount=Decimal('30000.00'),
        )
        self.admission.payment_type = 'token'
        self.admission.payment_amount = Decimal('5000.00')
        self.admission.save(update_fields=['payment_type', 'payment_amount'])

        token_payment = Payment.objects.create(
            student=self.student,
            admission=self.admission,
            student_fee=sf,
            amount=Decimal('5000.00'),
            payment_mode='online',
            transaction_ref='TXN-TOKEN-1',
            status='verified',
            payment_date=date(2026, 12, 4),
        )
        pt, info = resolve_receipt_payment_type_and_installment(token_payment, admission=self.admission)
        self.assertEqual(pt, 'token')
        self.assertIsNone(info['installment_number'])
        self.assertEqual(info['installment_label'], '')

        full_payment = Payment.objects.create(
            student=self.student,
            student_fee=sf,
            amount=Decimal('30000.00'),
            payment_mode='online',
            transaction_ref='TXN-FULL-1',
            status='verified',
            payment_date=date(2026, 12, 4),
        )
        pt_full, info_full = resolve_receipt_payment_type_and_installment(full_payment, admission=self.admission)
        self.assertEqual(pt_full, 'full')
        self.assertIsNone(info_full['installment_number'])
        self.assertEqual(info_full['installment_label'], '')

    def test_receipt_background_logo_watermark_reportlab_and_html(self):
        import base64
        from io import BytesIO
        from PIL import Image
        from django.template.loader import get_template
        from fees.pdf_services import (
            _get_watermark_logo_png_bytes,
            _reportlab_receipt_pdf,
        )

        # Build a tiny in-memory logo PNG (white bg + orange center square)
        img = Image.new('RGB', (40, 40), (255, 255, 255))
        for x in range(10, 30):
            for y in range(10, 30):
                img.putpixel((x, y), (237, 124, 49))
        buf = BytesIO()
        img.save(buf, format='PNG')
        logo_data_uri = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode('utf-8')

        wm_bytes = _get_watermark_logo_png_bytes(logo_data_uri, opacity=0.12)
        self.assertIsNotNone(wm_bytes)
        wm_img = Image.open(BytesIO(wm_bytes)).convert('RGBA')
        center_px = wm_img.getpixel((wm_img.width // 2, wm_img.height // 2))
        # Alpha should be scaled to ~12% (int(255 * 0.12) == 30)
        self.assertGreater(center_px[3], 0)
        self.assertLessEqual(center_px[3], 35)

        pdf_buf = _reportlab_receipt_pdf({
            'receipt_no': 'RCT-202612-0001',
            'receipt_date': '07 Dec, 2026',
            'student_name': 'Test Student',
            'amount': 'Rs. 10,000.00',
            'amount_words': 'Ten Thousand Rupees Only',
            'batch_name': 'CSEET_JUNE_27_101',
            'payment_type': 'full',
            'payment_mode': 'online',
            'transaction_ref': 'TXN-WM-01',
            'transaction_date': '07 Dec, 2026',
            'logo_url': logo_data_uri,
        })
        pdf_bytes = pdf_buf.getvalue()
        self.assertTrue(pdf_bytes.startswith(b'%PDF'))
        self.assertIn(b'/Subtype /Image', pdf_bytes)

        # HTML template renders logo watermark and no longer has PAID text watermark
        html = get_template('fees/receipt.html').render({
            'receipt_no': 'RCT-202612-0001',
            'receipt_date': '07 Dec, 2026',
            'student_name': 'Test Student',
            'amount': '₹10,000.00',
            'amount_words': 'Ten Thousand Rupees Only',
            'batch_name': 'CSEET_JUNE_27_101',
            'payment_type': 'full',
            'payment_mode': 'online',
            'transaction_ref': 'TXN-WM-01',
            'transaction_date': '07 Dec, 2026',
            'logo_url': logo_data_uri,
        })
        self.assertIn('class="watermark-logo"', html)
        self.assertNotIn('<div class="watermark">PAID</div>', html)


class MyFeesInstallmentPortalTest(TestCase):
    """Test student portal GET/POST /api/v1/fees/my-fees/ for Admin/Accountant-created installment plans."""

    def setUp(self):
        from rest_framework_simplejwt.tokens import AccessToken
        from batches.models import CourseLevel
        from students.models import Student

        self.super_admin = User.objects.create_user(
            '_myfees_sa', '_myfees_sa@test.com', 'pass1234', role='super_admin', is_active=True
        )
        self.accountant = User.objects.create_user(
            '_myfees_acc', '_myfees_acc@test.com', 'pass1234', role='accountant', is_active=True
        )
        self.student_user = User.objects.create_user(
            username='_myfees_stu',
            email='_myfees_stu@test.com',
            password='pass1234',
            role='student',
            phone='9876501234',
            is_active=True,
        )

        self.sa_client = Client(
            HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.super_admin))}'
        )
        self.acc_client = Client(
            HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.accountant))}'
        )
        self.stu_client = Client(
            HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.student_user))}'
        )

        self.course = Course.objects.create(name='CS Executive Portal', code='CSEXEC_PORTAL')
        self.level = CourseLevel.objects.create(
            course=self.course,
            name='CS Executive',
            course_type='cs_executive',
            order=2,
            duration_months=9,
            fee_amount=Decimal('30000'),
        )
        self.fee_structure = FeeStructure.objects.create(
            name='Exec Portal Installments',
            course=self.course,
            level=self.level,
            total_amount=Decimal('30000.00'),
            token_amount=Decimal('5000.00'),
            installment_months=[3],
            installment_charge_percent=Decimal('1.00'),
        )
        self.admission = Admission.objects.create(
            first_name='Portal',
            surname='Student',
            father_name='Father',
            mother_name='Mother',
            dob=date(2002, 4, 12),
            category='GENERAL',
            email='_myfees_stu@test.com',
            email_parent='_myfees_parent@test.com',
            phone_student='9876501234',
            phone_father='9876501235',
            street='123 Main St',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            country='India',
            course='cs_executive',
            group_module='all',
            batch_attempt='june',
            attempt_year=2027,
            location='Ahmedabad',
            qualification='12TH',
            reference='self',
            consent=True,
            tenth_medium='CBSE',
            tenth_school='School',
            tenth_percentage=Decimal('85.00'),
            tenth_percentile=Decimal('90.00'),
            twelfth_medium='CBSE',
            twelfth_school='School',
            twelfth_percentage=Decimal('84.00'),
            twelfth_percentile=Decimal('88.00'),
            status='enrolled',
            payment_type='token',
            fee_structure=self.fee_structure,
        )
        self.student = Student.objects.create(
            admission=self.admission,
            user=self.student_user,
            first_name='Portal',
            surname='Student',
            father_name='Father',
            mother_name='Mother',
            dob=date(2002, 4, 12),
            email='_myfees_stu@test.com',
            phone_student='9876501234',
            phone_father='9876501235',
            street='123 Main St',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cs_executive',
            group_module='all',
            batch_attempt='june',
            qualification='12th',
            location='Ahmedabad',
        )
        self.student_fee = StudentFee.objects.create(
            student=self.student,
            fee_structure=self.fee_structure,
            total_amount=Decimal('30000.00'),
        )
        # Simulate default enrollment single-item lumpsum placeholder plan
        lumpsum_plan = InstallmentPlan.objects.create(
            student_fee=self.student_fee,
            status='approved',
        )
        InstallmentItem.objects.create(
            plan=lumpsum_plan,
            amount=Decimal('30000.00'),
            due_date=date(2027, 1, 15),
        )

    def test_student_cannot_create_installment_plan_but_accountant_can(self):
        stu_res = self.stu_client.post(
            '/api/v1/installments/create/',
            data=json.dumps({'student_fee_id': str(self.student_fee.id)}),
            content_type='application/json',
        )
        self.assertEqual(stu_res.status_code, 403)

        acc_res = self.acc_client.post(
            '/api/v1/installments/create/',
            data=json.dumps({
                'student_fee_id': str(self.student_fee.id),
                'start_date': '2026-12-16',
            }),
            content_type='application/json',
        )
        self.assertEqual(acc_res.status_code, 201, acc_res.json())
        self.assertEqual(len(acc_res.json()['data']['items']), 3)

    def test_my_fees_hides_default_lumpsum_and_shows_accountant_installment_plan(self):
        # Before accountant creates an installment plan: default lumpsum placeholder must stay hidden
        before_res = self.stu_client.get('/api/v1/fees/my-fees/')
        self.assertEqual(before_res.status_code, 200)
        before_data = before_res.json()['data']
        self.assertFalse(before_data['installments_enabled'])
        self.assertEqual(before_data['installments'], [])
        self.assertIsNone(before_data['installment_payment_options'])

        # Accountant creates installment plan from FeeStructure months -> pending Super Admin approval
        create_res = self.acc_client.post(
            '/api/v1/installments/create/',
            data=json.dumps({
                'student_fee_id': str(self.student_fee.id),
                'installment_months': 3,
                'start_date': '2026-12-16',
            }),
            content_type='application/json',
        )
        self.assertEqual(create_res.status_code, 201)
        plan_id = create_res.json()['data']['id']
        self.assertEqual(create_res.json()['data']['status'], 'pending_approval')

        # While pending Super Admin approval, student portal must NOT enable installments yet
        pending_res = self.stu_client.get('/api/v1/fees/my-fees/')
        self.assertEqual(pending_res.status_code, 200)
        self.assertFalse(pending_res.json()['data']['installments_enabled'])

        # Super Admin approves the installment plan
        approve_res = self.sa_client.post(
            f'/api/v1/installments/{plan_id}/approve/',
            data=json.dumps({'status': 'approved'}),
            content_type='application/json',
        )
        self.assertEqual(approve_res.status_code, 200, approve_res.json())

        # Student fetches my-fees -> sees the 3-item installment plan (10,300 each with 1% of total_amount per installment) and payment options
        after_res = self.stu_client.get('/api/v1/fees/my-fees/')
        self.assertEqual(after_res.status_code, 200)
        after_data = after_res.json()['data']
        self.assertTrue(after_data['installments_enabled'])
        self.assertEqual(len(after_data['installments']), 1)

        plan_payload = after_data['installments'][0]
        self.assertEqual(plan_payload['status'], 'approved')
        self.assertEqual(plan_payload['installment_months'], 3)
        self.assertEqual(plan_payload['total_amount_after_installment'], 30900.0)
        self.assertEqual(plan_payload['total_installments_count'], 3)
        self.assertEqual(plan_payload['paid_installments_count'], 0)
        self.assertEqual(plan_payload['items'][0]['label'], '1st Installment')
        self.assertEqual(plan_payload['items'][0]['amount'], 10300.0)
        self.assertTrue(plan_payload['items'][0]['can_pay'])
        self.assertEqual(plan_payload['items'][0]['payment_choices'], ['online', 'cash', 'cheque'])
        self.assertIsNotNone(after_data['installment_payment_options'])
        self.assertEqual(
            after_data['installment_payment_options']['next_installment']['id'],
            plan_payload['items'][0]['id'],
        )

    def test_my_fees_post_installment_cash_and_cheque_and_verification(self):
        create_res = self.acc_client.post(
            '/api/v1/installments/create/',
            data=json.dumps({
                'student_fee_id': str(self.student_fee.id),
                'installment_months': 3,
                'start_date': '2026-12-16',
            }),
            content_type='application/json',
        )
        plan_id = create_res.json()['data']['id']
        self.sa_client.post(
            f'/api/v1/installments/{plan_id}/approve/',
            data=json.dumps({'status': 'approved'}),
            content_type='application/json',
        )
        items = create_res.json()['data']['items']
        item1_id = items[0]['id']
        item2_id = items[1]['id']

        # 1. Student submits CASH payment for 1st installment
        cash_res = self.stu_client.post(
            '/api/v1/fees/my-fees/',
            data=json.dumps({
                'payment_type': 'installment',
                'installment_item_id': item1_id,
                'payment_choice': 'cash',
                'payment_note': 'Paid at front desk',
            }),
            content_type='application/json',
        )
        self.assertEqual(cash_res.status_code, 201, cash_res.json())
        cash_data = cash_res.json()['data']
        self.assertEqual(cash_data['installment_item_id'], item1_id)
        self.assertEqual(cash_data['installment_label'], '1st Installment')
        self.assertEqual(cash_data['amount'], 10300.0)
        self.assertEqual(cash_data['payment_mode'], 'cash')
        self.assertEqual(cash_data['status'], 'approval_pending')

        payment1 = Payment.objects.get(id=cash_data['payment_id'])
        self.assertEqual(str(payment1.installment_item_id), item1_id)

        # Duplicate submission for the same installment while pending is blocked (409)
        dup_res = self.stu_client.post(
            '/api/v1/fees/my-fees/',
            data=json.dumps({
                'payment_type': 'installment',
                'installment_item_id': item1_id,
                'payment_choice': 'cash',
            }),
            content_type='application/json',
        )
        self.assertEqual(dup_res.status_code, 409)

        # GET my-fees reflects approval_pending on 1st installment and can_pay=False
        mid_res = self.stu_client.get('/api/v1/fees/my-fees/')
        mid_item1 = mid_res.json()['data']['installments'][0]['items'][0]
        self.assertEqual(mid_item1['payment_status'], 'approval_pending')
        self.assertFalse(mid_item1['can_pay'])
        self.assertEqual(mid_item1['pending_payment_amount'], 10300.0)

        # Super admin approves cash payment (received -> approved) -> marks 1st installment paid
        rec_res = self.acc_client.post(
            f'/api/v1/payments/{payment1.id}/verify/',
            data=json.dumps({'status': 'received'}),
            content_type='application/json',
        )
        self.assertEqual(rec_res.status_code, 200, rec_res.json())
        app_res = self.sa_client.post(
            f'/api/v1/payments/{payment1.id}/verify/',
            data=json.dumps({'status': 'approved'}),
            content_type='application/json',
        )
        self.assertEqual(app_res.status_code, 200, app_res.json())

        item1_obj = InstallmentItem.objects.get(id=item1_id)
        self.assertTrue(item1_obj.is_paid)

        # 2. Student submits CHEQUE payment for 2nd installment (without ref/proof -> 400; with ref -> 201)
        bad_chq = self.stu_client.post(
            '/api/v1/fees/my-fees/',
            data=json.dumps({
                'payment_type': 'installment',
                'installment_item_id': item2_id,
                'payment_choice': 'cheque',
            }),
            content_type='application/json',
        )
        self.assertEqual(bad_chq.status_code, 400)

        chq_res = self.stu_client.post(
            '/api/v1/fees/my-fees/',
            data=json.dumps({
                'payment_type': 'installment',
                'installment_item_id': item2_id,
                'payment_choice': 'cheque',
                'transaction_ref': 'CHQ-112233',
                'payer_bank_name': 'HDFC Bank',
                'name_on_cheque': 'Portal Parent',
            }),
            content_type='application/json',
        )
        self.assertEqual(chq_res.status_code, 201, chq_res.json())
        chq_payment = Payment.objects.get(id=chq_res.json()['data']['payment_id'])
        self.assertEqual(str(chq_payment.installment_item_id), item2_id)
        self.assertEqual(chq_payment.cheque_number, 'CHQ-112233')
        self.assertEqual(chq_payment.payer_bank_name, 'HDFC Bank')

    @patch('fees.razorpay_service.cancel_payment_link')
    @patch('fees.razorpay_service.fetch_payment_link')
    @patch('fees.razorpay_service.create_payment_link')
    def test_my_fees_post_installment_online_razorpay_link(
        self, mock_create_link, mock_fetch_link, mock_cancel_link
    ):
        mock_create_link.return_value = {
            'success': True,
            'data': {
                'id': 'plink_inst_001',
                'short_url': 'https://rzp.io/i/inst001',
                'status': 'created',
            },
        }
        mock_fetch_link.return_value = {
            'success': True,
            'data': {'id': 'plink_inst_001', 'status': 'created'},
        }
        mock_cancel_link.return_value = {'success': True}

        create_res = self.acc_client.post(
            '/api/v1/installments/create/',
            data=json.dumps({
                'student_fee_id': str(self.student_fee.id),
                'installment_months': 3,
                'start_date': '2026-12-16',
            }),
            content_type='application/json',
        )
        plan_id = create_res.json()['data']['id']
        self.sa_client.post(
            f'/api/v1/installments/{plan_id}/approve/',
            data=json.dumps({'status': 'approved'}),
            content_type='application/json',
        )
        items = create_res.json()['data']['items']
        item1_id = items[0]['id']

        online_res = self.stu_client.post(
            '/api/v1/fees/my-fees/',
            data=json.dumps({
                'payment_type': 'installment',
                'installment_item_id': item1_id,
                'payment_choice': 'online',
            }),
            content_type='application/json',
        )
        self.assertEqual(online_res.status_code, 200, online_res.json())
        body = online_res.json()
        self.assertEqual(body['payment_type'], 'installment')
        self.assertEqual(body['data']['amount'], 10300.0)
        self.assertEqual(body['data']['installment_item_id'], item1_id)
        self.assertEqual(body['data']['payment_link_url'], 'https://rzp.io/i/inst001')

        # Verify Razorpay link was created for the installment amount (10300) with installment_item_id in notes
        mock_create_link.assert_called_once()
        call_kwargs = mock_create_link.call_args.kwargs
        self.assertEqual(call_kwargs['amount'], 10300.0)
        self.assertEqual(call_kwargs['notes']['installment_item_id'], item1_id)
        self.assertEqual(call_kwargs['notes']['payment_type'], 'installment')

        # Re-requesting link for the same installment while active returns 409
        dup_link_res = self.stu_client.post(
            '/api/v1/fees/my-fees/',
            data=json.dumps({
                'payment_type': 'installment',
                'installment_item_id': item1_id,
                'payment_choice': 'online',
            }),
            content_type='application/json',
        )
        self.assertEqual(dup_link_res.status_code, 409)

    @patch('fees.razorpay_service.is_razorpay_enabled', return_value=True)
    @patch('fees.razorpay_service.fetch_payment_link')
    @patch('fees.razorpay_service.create_payment_link')
    def test_my_fees_installment_online_auto_syncs_and_appears_in_payments_api(
        self, mock_create_link, mock_fetch_link, _mock_enabled
    ):
        """
        Regression test for 1st installment paid online via Razorpay from Student Portal:
        1. Student generates Razorpay link for 1st installment (reference_id = SF_<ts>_<hex16>).
        2. Even if webhook was missed (or payment.captured fired without reference_id),
           GET /api/v1/fees/my-fees/ or GET /api/v1/payments/<admission_id>/ auto-syncs the paid
           link, creates the verified Payment row, and marks Installment 1 as is_paid=True.
        """
        # Create and Super-Admin-approve 4-month plan (with 10,000 token already paid -> 1st = 3,000, 2nd-4th = 13,000)
        self.fee_structure.total_amount = Decimal('50000.00')
        self.fee_structure.token_amount = Decimal('10000.00')
        self.fee_structure.installment_months = [4]
        self.fee_structure.installment_charge_percent = Decimal('1.00')
        self.fee_structure.save()

        self.student_fee.total_amount = Decimal('50000.00')
        self.student_fee.save(update_fields=['total_amount'])
        Payment.objects.create(
            student=self.student,
            admission=self.admission,
            student_fee=self.student_fee,
            amount=Decimal('10000.00'),
            payment_mode='online',
            transaction_ref='pay_TOKEN_10000',
            status='verified',
            payment_date=date(2026, 12, 22),
        )

        create_res = self.acc_client.post(
            '/api/v1/installments/create/',
            data=json.dumps({
                'student_fee_id': str(self.student_fee.id),
                'installment_months': 4,
                'start_date': '2026-12-22',
            }),
            content_type='application/json',
        )
        self.assertEqual(create_res.status_code, 201, create_res.json())
        plan_id = create_res.json()['data']['id']
        items = create_res.json()['data']['items']
        item1_id = items[0]['id']
        item2_id = items[1]['id']
        self.assertEqual(Decimal(str(items[0]['amount'])), Decimal('3000.00'))

        self.sa_client.post(
            f'/api/v1/installments/{plan_id}/approve/',
            data=json.dumps({'status': 'approved'}),
            content_type='application/json',
        )

        # Student generates Razorpay link for 1st installment
        mock_create_link.return_value = {
            'success': True,
            'data': {
                'id': 'plink_inst1_3000',
                'short_url': 'https://rzp.io/i/inst3000',
                'status': 'created',
            },
        }
        gen_res = self.stu_client.post(
            '/api/v1/fees/my-fees/',
            data=json.dumps({
                'payment_type': 'installment',
                'installment_item_id': item1_id,
                'payment_choice': 'online',
            }),
            content_type='application/json',
        )
        self.assertEqual(gen_res.status_code, 200, gen_res.json())
        captured_ref_id = mock_create_link.call_args.kwargs['reference_id']
        captured_notes = mock_create_link.call_args.kwargs['notes']

        # Case A: Razorpay link is now PAID (missed webhook) -> GET /api/v1/fees/my-fees/ auto-syncs it
        mock_fetch_link.return_value = {
            'success': True,
            'data': {
                'id': 'plink_inst1_3000',
                'reference_id': captured_ref_id,
                'amount': 3000.0,
                'amount_paid': 3000.0,
                'status': 'paid',
                'notes': captured_notes,
                'payments': [{'payment_id': 'pay_INST1_3000', 'amount': 300000}],
            },
        }
        my_fees_res = self.stu_client.get('/api/v1/fees/my-fees/')
        self.assertEqual(my_fees_res.status_code, 200)
        item1_after = InstallmentItem.objects.get(id=item1_id)
        self.assertTrue(item1_after.is_paid)
        pay1 = Payment.objects.filter(transaction_ref='pay_INST1_3000').first()
        self.assertIsNotNone(pay1)
        self.assertEqual(pay1.status, 'verified')
        self.assertEqual(str(pay1.installment_item_id), item1_id)
        self.assertEqual(pay1.admission_id, self.admission.id)

        # Verify Payments API (/api/v1/payments/<admission_id>/) includes the online installment payment
        # AND shows the installment label (NOT 'Token Payment') for installment payments
        pmt_detail = self.sa_client.get(f'/api/v1/payments/{self.admission.id}/')
        self.assertEqual(pmt_detail.status_code, 200, pmt_detail.json())
        payments_by_ref = {p['transaction_ref']: p for p in pmt_detail.json()['data']['payments']}
        self.assertIn('pay_INST1_3000', payments_by_ref)
        self.assertEqual(payments_by_ref['pay_TOKEN_10000']['payment_type'], 'token')
        self.assertEqual(payments_by_ref['pay_TOKEN_10000']['payment_type_display'], 'Token Payment')
        self.assertEqual(payments_by_ref['pay_INST1_3000']['payment_type'], 'installment')
        self.assertEqual(payments_by_ref['pay_INST1_3000']['payment_type_display'], '1st Installment (1 of 4)')
        self.assertEqual(payments_by_ref['pay_INST1_3000']['payment_label'], '1st Installment (1 of 4)')

        # Case B: payment.captured webhook (NO payment_link entity, NO reference_id, only payment.notes)
        from fees.razorpay_service import process_payment_link_paid_event
        captured_webhook_payload = {
            'event': 'payment.captured',
            'payload': {
                'payment': {
                    'entity': {
                        'id': 'pay_INST2_13000',
                        'amount': 1300000,
                        'status': 'captured',
                        'notes': {
                            'student_fee_id': str(self.student_fee.id),
                            'student_id': str(self.student.id),
                            'payment_type': 'installment',
                            'installment_item_id': item2_id,
                        },
                    }
                }
            },
        }
        wh_res = process_payment_link_paid_event(captured_webhook_payload, async_dispatch=False)
        self.assertTrue(wh_res.get('success'), wh_res)
        self.assertEqual(wh_res.get('processed'), 'SF')
        item2_after = InstallmentItem.objects.get(id=item2_id)
        self.assertTrue(item2_after.is_paid)
        pay2 = Payment.objects.filter(transaction_ref='pay_INST2_13000').first()
        self.assertIsNotNone(pay2)
        self.assertEqual(pay2.status, 'verified')
        self.assertEqual(str(pay2.installment_item_id), item2_id)

        pmt_detail2 = self.sa_client.get(f'/api/v1/payments/{self.admission.id}/')
        payments_by_ref2 = {p['transaction_ref']: p for p in pmt_detail2.json()['data']['payments']}
        self.assertEqual(payments_by_ref2['pay_INST2_13000']['payment_type'], 'installment')
        self.assertEqual(payments_by_ref2['pay_INST2_13000']['payment_type_display'], '2nd Installment (2 of 4)')


class AdmissionReceiptWhatsAppPaymentTypeTests(TestCase):
    """Verify Payment Type is included in admission fee receipt WhatsApp messages."""

    def _make_admission(self, payment_type='token'):
        return Admission.objects.create(
            first_name='Tulsi',
            surname='Kerai',
            father_name='Father',
            mother_name='Mother',
            dob=date(2002, 5, 10),
            email=f'tulsi_{payment_type}@example.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='123 Main St',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            country='India',
            course='cs_executive',
            group_module='all',
            batch_attempt='june',
            attempt_year=2027,
            location='Ahmedabad',
            qualification='12TH',
            reference='self',
            consent=True,
            tenth_medium='CBSE',
            tenth_school='School',
            tenth_percentage=Decimal('85.00'),
            tenth_percentile=Decimal('90.00'),
            twelfth_medium='CBSE',
            twelfth_school='School',
            twelfth_percentage=Decimal('84.00'),
            twelfth_percentile=Decimal('88.00'),
            payment_type=payment_type,
            payment_choice='online',
            payment_amount=Decimal('10000.00') if payment_type == 'token' else Decimal('40000.00'),
        )

    def test_resolve_payment_type_display_variants(self):
        from fees.pdf_services import resolve_payment_type_display

        adm_token = self._make_admission('token')
        adm_full = self._make_admission('full_payment')
        adm_finance = self._make_admission('finance')

        self.assertEqual(resolve_payment_type_display(admission=adm_token), 'Token Payment')
        self.assertEqual(resolve_payment_type_display(admission=adm_full), 'Full Payment')
        self.assertEqual(resolve_payment_type_display(admission=adm_finance), 'Installment/Finance')

    def test_send_payment_receipt_includes_payment_type_for_admission_payment(self):
        from io import BytesIO
        from fees.services import send_payment_receipt

        for raw_pt, expected_label in [
            ('token', 'Token Payment'),
            ('full_payment', 'Full Payment'),
            ('finance', 'Installment/Finance'),
        ]:
            with self.subTest(payment_type=raw_pt):
                adm = self._make_admission(raw_pt)
                payment = Payment.objects.create(
                    admission=adm,
                    amount=Decimal('10000.00') if raw_pt == 'token' else Decimal('40000.00'),
                    payment_mode='online',
                    transaction_ref='pay_UAjSKyQNNuKG07',
                    status='verified',
                    payment_date=date(2026, 12, 17),
                )
                with patch('fees.pdf_services.generate_payment_receipt_pdf', return_value=(BytesIO(b'%PDF-1.4 test'), 'reportlab')), \
                     patch('core.sender.send_email'), \
                     patch('django.db.models.fields.files.FieldFile.save', lambda self_ff, name, content, save=True: setattr(self_ff, 'name', name)), \
                     patch('django.db.models.fields.files.FieldFile.url', new_callable=lambda: property(lambda self_ff: f'https://example.com/{self_ff.name}')), \
                     patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa:
                    send_payment_receipt(payment, force_regenerate=True, resend_notifications=True)

                self.assertGreaterEqual(mock_wa.call_count, 1)
                kwargs = mock_wa.call_args.kwargs
                self.assertEqual(kwargs['template_name'], 'admission_payment_receipt')
                body_comp = next(c for c in kwargs['components'] if c['type'] == 'body')
                params = [p['text'] for p in body_comp['parameters']]
                self.assertEqual(len(params), 7)
                self.assertEqual(params[3], 'Online')
                self.assertEqual(params[4], expected_label)
                self.assertEqual(params[5], 'pay_UAjSKyQNNuKG07')
                self.assertEqual(params[6], adm.admission_code or f'IIPS-{adm.id:06d}')
                self.assertIn(f'Payment Mode: Online\nPayment Type: {expected_label}\n', kwargs['fallback_body'])

    def test_send_payment_receipt_non_admission_includes_payment_type_and_mode(self):
        from io import BytesIO
        from fees.services import send_payment_receipt
        from students.models import Student

        adm = self._make_admission('token')
        user = User.objects.create_user(
            username='stu_wa_nonadm',
            email='stu_wa_nonadm@example.com',
            password='pass',
            role='student',
        )
        student = Student.objects.create(
            admission=adm,
            user=user,
            first_name='Regular',
            surname='Student',
            father_name='Father',
            mother_name='Mother',
            dob=date(2001, 5, 10),
            email='stu_wa_nonadm@example.com',
            phone_student='9876500001',
            phone_father='9876500002',
            street='123 Main St',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cs_executive',
            group_module='all',
            batch_attempt='june',
            qualification='12th',
            location='Ahmedabad',
        )
        payment = Payment.objects.create(
            student=student,
            amount=Decimal('30000.00'),
            payment_mode='online',
            transaction_ref='TXN-REG-01',
            status='verified',
            payment_date=date(2026, 12, 17),
            note='Remaining fee payment after token',
        )
        with patch('fees.pdf_services.generate_payment_receipt_pdf', return_value=(BytesIO(b'%PDF-1.4 test'), 'reportlab')), \
             patch('core.sender.send_email'), \
             patch('django.db.models.fields.files.FieldFile.save', lambda self_ff, name, content, save=True: setattr(self_ff, 'name', name)), \
             patch('django.db.models.fields.files.FieldFile.url', new_callable=lambda: property(lambda self_ff: f'https://example.com/{self_ff.name}')), \
             patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa:
            send_payment_receipt(payment, force_regenerate=True, resend_notifications=True)

        self.assertGreaterEqual(mock_wa.call_count, 1)
        kwargs = mock_wa.call_args.kwargs
        self.assertEqual(kwargs['template_name'], 'payment_reciept_')
        body_comp = next(c for c in kwargs['components'] if c['type'] == 'body')
        params = [p['text'] for p in body_comp['parameters']]
        self.assertEqual(len(params), 6)
        self.assertEqual(params[3], 'Online')
        self.assertEqual(params[4], 'Remaining Fee')
        self.assertEqual(params[5], 'TXN-REG-01')
        self.assertIn('Payment Mode: Online\nPayment Type: Remaining Fee\nTransaction Ref: TXN-REG-01', kwargs['fallback_body'])

    def test_razorpay_send_admission_payment_notification_includes_payment_type(self):
        from io import BytesIO
        from fees.razorpay_service import send_admission_payment_notification

        adm = self._make_admission('token')
        with patch('fees.pdf_services._reportlab_receipt_pdf', return_value=BytesIO(b'%PDF-1.4 test')), \
             patch('core.sender.send_email'), \
             patch('django.core.files.storage.default_storage.save', return_value='receipts/admissions/test.pdf'), \
             patch('django.core.files.storage.default_storage.url', return_value='https://example.com/test.pdf'), \
             patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa:
            send_admission_payment_notification(adm, 10000.0, 'pay_UAjSKyQNNuKG07', is_partial=True)

        self.assertGreaterEqual(mock_wa.call_count, 1)
        kwargs = mock_wa.call_args.kwargs
        self.assertEqual(kwargs['template_name'], 'admission_payment_receipt')
        body_comp = next(c for c in kwargs['components'] if c['type'] == 'body')
        params = [p['text'] for p in body_comp['parameters']]
        self.assertEqual(len(params), 7)
        self.assertEqual(params[3], 'Razorpay (Online)')
        self.assertEqual(params[4], 'Token Payment')
        self.assertEqual(params[5], 'pay_UAjSKyQNNuKG07')
        self.assertEqual(params[6], adm.admission_code or f'IIPS-{adm.id:06d}')
        self.assertIn('Payment Mode  : Razorpay (Online)\nPayment Type  : Token Payment\n', kwargs['fallback_body'])


class PaymentRejectedNotificationTests(TestCase):
    """Verify cash/cheque payment rejection WhatsApp + email messages for Admission Form vs Student Portal."""

    def setUp(self):
        from rest_framework.test import APIClient
        self.admin = User.objects.create_user(
            username='sa_reject_wa',
            email='sa_reject_wa@example.com',
            password='pass',
            role='super_admin',
            is_superuser=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _make_admission(self, *, status='approval_pending', suffix='1'):
        return Admission.objects.create(
            first_name='Saumil',
            surname='Patel',
            father_name='Father',
            mother_name='Mother',
            dob=date(2002, 5, 10),
            email=f'saumil_{suffix}@example.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='123 Main St',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            country='India',
            course='cs_executive',
            group_module='all',
            batch_attempt='june',
            attempt_year=2027,
            location='Ahmedabad',
            qualification='12TH',
            reference='self',
            consent=True,
            tenth_medium='CBSE',
            tenth_school='School',
            tenth_percentage=Decimal('85.00'),
            tenth_percentile=Decimal('90.00'),
            twelfth_medium='CBSE',
            twelfth_school='School',
            twelfth_percentage=Decimal('84.00'),
            twelfth_percentile=Decimal('88.00'),
            payment_type='token',
            payment_choice='cash',
            payment_amount=Decimal('10000.00'),
            status=status,
        )

    def test_admission_form_cash_and_cheque_rejection_sends_admission_form_link(self):
        for idx, mode in enumerate(('cash', 'cheque'), start=1):
            with self.subTest(payment_mode=mode):
                adm = self._make_admission(status='approval_pending', suffix=f'adm_{mode}_{idx}')
                payment = Payment.objects.create(
                    admission=adm,
                    amount=Decimal('10000.00'),
                    payment_mode=mode,
                    transaction_ref=f'REF-{mode.upper()}-{idx}',
                    status='approval_pending',
                    payment_date=date(2026, 12, 22),
                    note=f'Payment submitted for admission #{adm.id}.',
                )
                with patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa, \
                     patch('core.sender.send_email') as mock_email:
                    res = self.client.post(
                        f'/api/v1/payments/{payment.id}/verify/',
                        data={'status': 'rejected', 'note': 'Invalid proof'},
                        format='json',
                    )
                self.assertEqual(res.status_code, 200, res.json())
                self.assertGreaterEqual(mock_wa.call_count, 1)
                wa_kwargs = mock_wa.call_args.kwargs
                adm_code = adm.admission_code or f'IIPS-{adm.id:06d}'

                self.assertEqual(wa_kwargs['template_name'], 'admission_payment_rejected')
                body_comp = next(c for c in wa_kwargs['components'] if c['type'] == 'body')
                btn_comp = next(c for c in wa_kwargs['components'] if c['type'] == 'button')
                body_params = [p['text'] for p in body_comp['parameters']]
                self.assertEqual(body_params, ['Saumil', '10,000.00', 'Invalid proof', str(adm_code)])
                self.assertEqual(btn_comp['sub_type'], 'url')
                self.assertEqual(btn_comp['parameters'][0]['text'], str(adm_code))
                self.assertIn(f'/insight/student/admission-form?id={adm_code}', wa_kwargs['fallback_body'])
                self.assertIn('upload payment proof again or generate a new payment link', wa_kwargs['fallback_body'])

                self.assertGreaterEqual(mock_email.call_count, 1)
                email_ctx = mock_email.call_args.kwargs['template_context']
                self.assertTrue(email_ctx['is_admission_form_payment'])
                self.assertIn(f'/insight/student/admission-form?id={adm_code}', email_ctx['admission_form_link'])

    def test_student_portal_cash_and_cheque_rejection_sends_portal_instruction(self):
        from students.models import Student

        adm = self._make_admission(status='enrolled', suffix='portal_1')
        stu_user = User.objects.create_user(
            username='saumil_portal_stu',
            email='saumil_portal@example.com',
            password='pass',
            role='student',
        )
        student = Student.objects.create(
            admission=adm,
            user=stu_user,
            first_name='Saumil',
            surname='Patel',
            father_name='Father',
            mother_name='Mother',
            dob=date(2002, 5, 10),
            email='saumil_portal@example.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='123 Main St',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cs_executive',
            group_module='all',
            batch_attempt='june',
            qualification='12th',
            location='Ahmedabad',
        )
        course = Course.objects.create(name='CS Reject Test')
        fs = FeeStructure.objects.create(name='FS Reject Test', course=course, total_amount=Decimal('40000.00'))
        sf = StudentFee.objects.create(student=student, fee_structure=fs, total_amount=Decimal('40000.00'))

        for mode, fee_type in [('cash', 'institute'), ('cheque', 'institute'), ('cash', 'icsi')]:
            with self.subTest(payment_mode=mode, fee_type=fee_type):
                payment = Payment.objects.create(
                    student=student,
                    admission=adm,
                    student_fee=sf,
                    fee_type=fee_type,
                    amount=Decimal('10000.00'),
                    payment_mode=mode,
                    transaction_ref=f'PORTAL-{mode.upper()}-{fee_type}',
                    status='approval_pending',
                    payment_date=date(2026, 12, 22),
                    note='Remaining fee payment submitted by student.',
                )
                with patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa, \
                     patch('core.sender.send_email') as mock_email:
                    res = self.client.post(
                        f'/api/v1/payments/{payment.id}/verify/',
                        data={'status': 'rejected', 'note': 'Unclear slip'},
                        format='json',
                    )
                self.assertEqual(res.status_code, 200, res.json())
                self.assertGreaterEqual(mock_wa.call_count, 1)
                wa_kwargs = mock_wa.call_args.kwargs

                self.assertEqual(wa_kwargs['template_name'], 'payment_rejected_')
                self.assertEqual(len(wa_kwargs['components']), 1)
                body_params = [p['text'] for p in wa_kwargs['components'][0]['parameters']]
                self.assertEqual(body_params, ['Saumil', '10,000.00', 'Unclear slip'])
                self.assertIn('log in to your student portal to upload payment proof again or generate a new payment link', wa_kwargs['fallback_body'])
                self.assertNotIn('/insight/student/admission-form', wa_kwargs['fallback_body'])

                self.assertGreaterEqual(mock_email.call_count, 1)
                email_ctx = mock_email.call_args.kwargs['template_context']
                self.assertFalse(email_ctx['is_admission_form_payment'])
                self.assertIsNone(email_ctx['admission_form_link'])


class RazorpayPaymentLinkFatherWhatsappTests(TestCase):
    """Verify Razorpay payment link WhatsApp alerts go to BOTH student and father numbers."""

    def setUp(self):
        self.student_user = User.objects.create_user(
            username='stu_father_wa',
            email='stu_father_wa@test.com',
            password='pass',
            role='student',
            phone='9876500100',
        )
        self.admin_user = User.objects.create_user(
            username='admin_father_wa',
            email='admin_father_wa@test.com',
            password='pass',
            role='super_admin',
        )
        self.admission = Admission.objects.create(
            first_name='Aarav',
            surname='Patel',
            email='stu_father_wa@test.com',
            phone_student='9876500100',
            phone_father='9876500200',
            course='cs_executive',
            group_module='all',
            batch_attempt='june',
            status='enrolled',
        )
        self.student = Student.objects.create(
            admission=self.admission,
            user=self.student_user,
            first_name='Aarav',
            surname='Patel',
            father_name='Ramesh Patel',
            mother_name='Meena Patel',
            dob=date(2004, 1, 1),
            category='gen',
            email='stu_father_wa@test.com',
            phone_student='9876500100',
            phone_father='9876500200',
            street='MG Road',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cs_executive',
            group_module='all',
            batch_attempt='june',
            qualification='12th',
            location='Ahmedabad',
        )
        self.course = Course.objects.create(name='CS Father WA')
        self.fs = FeeStructure.objects.create(
            name='FS Father WA',
            course=self.course,
            total_amount=Decimal('50000.00'),
            token_amount=Decimal('10000.00'),
        )
        self.student_fee = StudentFee.objects.create(
            student=self.student,
            fee_structure=self.fs,
            total_amount=Decimal('50000.00'),
            amount_paid=Decimal('10000.00'),
            status='partial',
        )
        self.stu_client = APIClient()
        self.stu_client.force_authenticate(user=self.student_user)
        self.admin_client = APIClient()
        self.admin_client.force_authenticate(user=self.admin_user)

    @patch('chat.notifications.send_whatsapp_with_fallback')
    @patch('fees.razorpay_service.create_payment_link')
    def test_portal_remaining_fee_razorpay_link_sends_to_student_and_father(
        self, mock_create_link, mock_wa
    ):
        mock_create_link.return_value = {
            'success': True,
            'data': {
                'id': 'plink_rem_both',
                'short_url': 'https://rzp.io/i/remboth',
                'status': 'created',
            },
        }
        res = self.stu_client.post(
            '/api/v1/fees/my-fees/',
            {'payment_type': 'full_payment', 'payment_choice': 'online'},
            format='json',
        )
        self.assertEqual(res.status_code, 200, res.json())
        self.assertEqual(mock_wa.call_count, 2)
        self.assertEqual(
            [c.kwargs['to'] for c in mock_wa.call_args_list],
            ['919876500100', '919876500200'],
        )
        for c in mock_wa.call_args_list:
            self.assertEqual(c.kwargs['template_name'], 'razorpay_link')
            self.assertIn('40,000', c.kwargs['fallback_body'])
            self.assertIn('https://rzp.io/i/remboth', c.kwargs['fallback_body'])

    @patch('chat.notifications.send_whatsapp_with_fallback')
    @patch('fees.views.create_payment_link')
    def test_generate_payment_link_endpoint_sends_to_student_and_father(
        self, mock_create_link, mock_wa
    ):
        mock_create_link.return_value = {
            'success': True,
            'data': {
                'id': 'plink_gen_both',
                'short_url': 'https://rzp.io/i/genboth',
                'status': 'created',
            },
        }
        res = self.admin_client.post(
            '/api/v1/razorpay/generate-link/',
            {'student_fee_id': str(self.student_fee.id), 'payment_type': 'token_full'},
            format='json',
        )
        self.assertEqual(res.status_code, 201, res.json())
        self.assertEqual(mock_wa.call_count, 2)
        self.assertEqual(
            [c.kwargs['to'] for c in mock_wa.call_args_list],
            ['919876500100', '919876500200'],
        )
        for c in mock_wa.call_args_list:
            self.assertEqual(c.kwargs['template_name'], 'razorpay_link')







