from datetime import date
from decimal import Decimal
from unittest.mock import patch
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from rest_framework_simplejwt.tokens import AccessToken

from batches.models import Course, Batch
from fees.models import FeeStructure, StudentFee, Payment, BankAccount
from onboarding.models import Admission
from students.models import Student

User = get_user_model()


class GroupedPaymentListAPITest(TestCase):
    """Tests for summary GET /api/v1/payments/ and detailed GET /api/v1/payments/<admission_id>/."""

    def setUp(self):
        self.admin = User.objects.create_user(
            username='pay_admin',
            email='pay_admin@test.com',
            password='pass',
            role='super_admin',
            is_active=True,
        )
        self.client = Client(
            HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.admin))}'
        )

        self.course = Course.objects.create(name='CS Executive', code='CSE')
        self.batch = Batch.objects.create(
            name='June 2026',
            course=self.course,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 6, 30),
        )
        self.fee_structure = FeeStructure.objects.create(
            name='CS_EXEC_JUN_26',
            course=self.course,
            batch=self.batch,
            total_amount=Decimal('60000.00'),
            token_amount=Decimal('20000.00'),
            institute_fees_all_modules=Decimal('60000.00'),
        )

        # Student 1 (enrolled)
        self.user1 = User.objects.create_user(
            username='rahul_s',
            email='rahul@example.com',
            password='pass',
            role='student',
            is_active=True,
        )
        self.admission1 = Admission.objects.create(
            first_name='Rahul',
            surname='Sharma',
            email='rahul@example.com',
            phone_student='9876543210',
            course='cs_executive',
            group_module='both',
            batch_attempt='june',
            attempt_year=2026,
            fee_structure=self.fee_structure,
            payment_type='token',
            status='enrolled',
        )
        self.student1 = Student.objects.create(
            admission=self.admission1,
            user=self.user1,
            batch=self.batch,
            first_name='Rahul',
            surname='Sharma',
            father_name='Rajesh',
            mother_name='Sunita',
            dob=date(2002, 5, 10),
            category='general',
            email='rahul@example.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='123 Main St',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cs_executive',
            group_module='both',
            batch_attempt='june',
            qualification='12th',
            location='Ahmedabad',
        )
        self.student_fee1 = StudentFee.objects.create(
            student=self.student1,
            fee_structure=self.fee_structure,
            total_amount=Decimal('60000.00'),
        )

        # Admission 2 (pre-enrollment, no Student profile yet)
        self.admission2 = Admission.objects.create(
            first_name='Priya',
            surname='Patel',
            email='priya@example.com',
            phone_student='9988776655',
            course='cs_executive',
            group_module='both',
            batch_attempt='june',
            attempt_year=2026,
            fee_structure=self.fee_structure,
            payment_type='token',
            status='payment_submitted',
        )

    def test_list_returns_summary_without_payments_array_and_detail_returns_payments(self):
        # Token payment recorded with admission only (simulating pre-enrollment token payment)
        p1 = Payment.objects.create(
            admission=self.admission1,
            student=None,
            student_fee=self.student_fee1,
            amount=Decimal('20000.00'),
            payment_mode='online',
            status='verified',
            payment_date=date(2026, 11, 15),
            note='Token payment via Razorpay',
        )
        # Remaining payment recorded with student only (simulating post-enrollment remaining payment)
        p2 = Payment.objects.create(
            admission=None,
            student=self.student1,
            student_fee=self.student_fee1,
            amount=Decimal('40000.00'),
            payment_mode='cash',
            status='approval_pending',
            payment_date=date(2026, 12, 1),
            note='Remaining fee payment',
        )

        # 1) List endpoint: grouped summary WITHOUT `payments` array
        response = self.client.get('/api/v1/payments/')
        self.assertEqual(response.status_code, 200)
        body = response.json()

        self.assertTrue(body['success'])
        self.assertEqual(body['count'], 1)
        self.assertEqual(len(body['data']), 1)

        item = body['data'][0]
        self.assertNotIn('payments', item)
        self.assertEqual(item['admission_id'], self.admission1.id)
        self.assertEqual(item['admission_code'], self.admission1.admission_code)
        self.assertEqual(item['student_id'], str(self.student1.id))
        self.assertEqual(item['admission_number'], self.student1.admission_number)
        self.assertEqual(item['student_name'], 'Rahul Sharma')
        self.assertEqual(item['student_email'], 'rahul@example.com')
        self.assertEqual(item['student_phone'], '9876543210')
        self.assertEqual(item['course_name'], 'CS Executive')
        self.assertEqual(item['batch_name'], 'June 2026')
        self.assertEqual(item['fee_structure_name'], 'CS_EXEC_JUN_26')
        self.assertEqual(item['total_fees'], '60000.00')
        self.assertEqual(item['total_paid'], '20000.00')
        self.assertEqual(item['remaining_fees'], '40000.00')
        self.assertEqual(item['payment_count'], 2)
        self.assertEqual(item['latest_payment_date'], '2026-12-01')

        # 2) Detailed endpoint by admission_id (/api/v1/payments/<admission_id>/)
        detail_res = self.client.get(f'/api/v1/payments/{self.admission1.id}/')
        self.assertEqual(detail_res.status_code, 200)
        detail_body = detail_res.json()
        self.assertTrue(detail_body['success'])
        detail = detail_body['data']
        self.assertEqual(detail['admission_id'], self.admission1.id)
        self.assertEqual(detail['total_fees'], '60000.00')
        self.assertEqual(detail['total_paid'], '20000.00')
        self.assertEqual(detail['remaining_fees'], '40000.00')
        self.assertEqual(detail['payment_count'], 2)
        self.assertEqual(len(detail['payments']), 2)
        self.assertEqual(detail['payments'][0]['id'], str(p1.id))
        self.assertEqual(detail['payments'][0]['amount'], '20000.00')
        self.assertEqual(detail['payments'][0]['payment_type'], 'token')
        self.assertEqual(detail['payments'][1]['id'], str(p2.id))
        self.assertEqual(detail['payments'][1]['amount'], '40000.00')
        self.assertEqual(detail['payments'][1]['payment_type'], 'full_payment')

        # 3) Existing single-payment UUID detail endpoint still works
        single_res = self.client.get(f'/api/v1/payments/{p1.id}/')
        self.assertEqual(single_res.status_code, 200)
        self.assertEqual(single_res.json()['data']['id'], str(p1.id))

        # 4) Once second payment is verified, total_paid becomes 60000.00 and remaining_fees 0.00
        p2.status = 'verified'
        p2.save()

        detail_after = self.client.get(f'/api/v1/payments/{self.admission1.id}/').json()['data']
        self.assertEqual(detail_after['total_fees'], '60000.00')
        self.assertEqual(detail_after['total_paid'], '60000.00')
        self.assertEqual(detail_after['remaining_fees'], '0.00')
        self.assertEqual(detail_after['payment_count'], 2)

    def test_pre_enrollment_admission_and_multiple_students_pagination(self):
        from datetime import timedelta
        from django.utils import timezone

        p_adm1 = Payment.objects.create(
            admission=self.admission1,
            student=self.student1,
            student_fee=self.student_fee1,
            amount=Decimal('20000.00'),
            payment_mode='online',
            status='verified',
            payment_date=date(2026, 11, 15),
            note='Token payment',
        )
        Payment.objects.filter(pk=p_adm1.pk).update(created_at=timezone.now() - timedelta(days=2))
        p_adm2 = Payment.objects.create(
            admission=self.admission2,
            student=None,
            student_fee=None,
            amount=Decimal('20000.00'),
            payment_mode='upi',
            status='verified',
            payment_date=date(2026, 12, 2),
            note='Token payment',
        )

        # Page size 1 paginates by student/admission group and omits `payments`
        response = self.client.get('/api/v1/payments/?page_size=1')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['count'], 2)
        self.assertEqual(len(body['data']), 1)
        self.assertIsNotNone(body['next'])

        first_group = body['data'][0]
        self.assertNotIn('payments', first_group)
        self.assertEqual(first_group['admission_id'], self.admission2.id)
        self.assertIsNone(first_group['student_id'])
        self.assertIsNone(first_group['admission_number'])
        self.assertEqual(first_group['student_name'], 'Priya Patel')
        self.assertEqual(first_group['total_fees'], '60000.00')
        self.assertEqual(first_group['total_paid'], '20000.00')
        self.assertEqual(first_group['remaining_fees'], '40000.00')

        # Detail endpoint for pre-enrollment admission returns nested payments
        detail_res = self.client.get(f'/api/v1/payments/{self.admission2.id}/')
        self.assertEqual(detail_res.status_code, 200)
        detail = detail_res.json()['data']
        self.assertEqual(detail['payment_count'], 1)
        self.assertEqual(detail['payments'][0]['id'], str(p_adm2.id))

        # Non-existent admission returns 404
        not_found = self.client.get('/api/v1/payments/999999/')
        self.assertEqual(not_found.status_code, 404)

    def test_filters_on_list_and_detail(self):
        Payment.objects.create(
            admission=self.admission1,
            student=None,
            student_fee=self.student_fee1,
            amount=Decimal('20000.00'),
            payment_mode='online',
            status='verified',
            payment_date=date(2026, 11, 15),
            note='Token payment',
        )
        Payment.objects.create(
            admission=None,
            student=self.student1,
            student_fee=self.student_fee1,
            amount=Decimal('40000.00'),
            payment_mode='cash',
            status='approval_pending',
            payment_date=date(2026, 12, 1),
            note='Remaining fee payment',
        )
        Payment.objects.create(
            admission=self.admission2,
            amount=Decimal('20000.00'),
            payment_mode='upi',
            status='verified',
            payment_date=date(2026, 12, 2),
            note='Token payment',
        )

        # List filter by status=approval_pending returns 1 summary group (without payments array)
        res_status = self.client.get('/api/v1/payments/?status=approval_pending')
        self.assertEqual(res_status.status_code, 200)
        status_body = res_status.json()
        self.assertEqual(status_body['count'], 1)
        self.assertNotIn('payments', status_body['data'][0])
        self.assertEqual(status_body['data'][0]['payment_count'], 1)
        self.assertEqual(status_body['data'][0]['total_paid'], '20000.00')
        self.assertEqual(status_body['data'][0]['remaining_fees'], '40000.00')

        # Detail filter by status=approval_pending returns only pending payment in `payments`,
        # while total_paid still accurately shows 20000.00 verified
        detail_status = self.client.get(
            f'/api/v1/payments/{self.admission1.id}/?status=approval_pending'
        )
        self.assertEqual(detail_status.status_code, 200)
        detail_data = detail_status.json()['data']
        self.assertEqual(detail_data['payment_count'], 1)
        self.assertEqual(detail_data['payments'][0]['amount'], '40000.00')
        self.assertEqual(detail_data['total_paid'], '20000.00')
        self.assertEqual(detail_data['remaining_fees'], '40000.00')


class CashPaymentApprovalFlowTest(TestCase):
    """Tests cash payment workflow: approval_pending -> received (Front Desk / Accountant) -> approved (Super Admin only)."""

    def setUp(self):
        self.super_admin = User.objects.create_user(
            username='sa_cash', email='sa_cash@test.com', password='pass', role='super_admin', is_active=True
        )
        self.front_desk = User.objects.create_user(
            username='fd_cash', email='fd_cash@test.com', password='pass', role='front_desk', is_active=True
        )
        self.accountant = User.objects.create_user(
            username='acc_cash', email='acc_cash@test.com', password='pass', role='accountant', is_active=True
        )
        self.counsellor = User.objects.create_user(
            username='cns_cash', email='cns_cash@test.com', password='pass', role='counsellor', is_active=True
        )

        self.sa_client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.super_admin))}')
        self.fd_client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.front_desk))}')
        self.acc_client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.accountant))}')
        self.cns_client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.counsellor))}')

        self.course = Course.objects.create(name='CS Executive', code='CSE2')
        self.batch = Batch.objects.create(
            name='June 2026', course=self.course, start_date=date(2026, 1, 1), end_date=date(2026, 6, 30)
        )
        self.fee_structure = FeeStructure.objects.create(
            name='CS_EXEC_CASH_TEST',
            course=self.course,
            batch=self.batch,
            total_amount=Decimal('60000.00'),
            token_amount=Decimal('20000.00'),
            institute_fees_all_modules=Decimal('60000.00'),
        )
        self.student_user = User.objects.create_user(
            username='cash_stu', email='cash_stu@example.com', password='pass', role='student', is_active=True
        )
        self.admission = Admission.objects.create(
            first_name='Aarav',
            surname='Mehta',
            email='cash_stu@example.com',
            phone_student='9876543210',
            course='cs_executive',
            group_module='both',
            batch_attempt='june',
            attempt_year=2026,
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='cash',
            status='enrolled',
        )
        self.student = Student.objects.create(
            admission=self.admission,
            user=self.student_user,
            batch=self.batch,
            first_name='Aarav',
            surname='Mehta',
            father_name='Kiran',
            mother_name='Neha',
            dob=date(2003, 1, 15),
            category='general',
            email='cash_stu@example.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='10 Park Rd',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cs_executive',
            group_module='both',
            batch_attempt='june',
            qualification='12th',
            location='Ahmedabad',
        )
        self.student_fee = StudentFee.objects.create(
            student=self.student,
            fee_structure=self.fee_structure,
            total_amount=Decimal('60000.00'),
        )

    @patch('fees.views.send_payment_receipt')
    @patch('core.utils.notify_users_by_role')
    @patch('onboarding.notifications.send_payment_verification_whatsapp')
    def test_front_desk_receives_then_super_admin_approves(self, mock_wa, mock_notify, mock_receipt):
        payment = Payment.objects.create(
            admission=self.admission,
            student=self.student,
            student_fee=self.student_fee,
            amount=Decimal('20000.00'),
            payment_mode='cash',
            status='approval_pending',
            payment_date=date(2026, 12, 1),
        )

        # Front Desk can access grouped list & detail APIs
        self.assertEqual(self.fd_client.get('/api/v1/payments/').status_code, 200)
        self.assertEqual(self.fd_client.get(f'/api/v1/payments/{self.admission.id}/').status_code, 200)

        # Front Desk CANNOT directly approve cash payment
        res_forbidden = self.fd_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={'status': 'approved'},
            content_type='application/json',
        )
        self.assertEqual(res_forbidden.status_code, 403)

        # Front Desk CAN mark cash payment as received
        res_recv = self.fd_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={'status': 'received', 'note': 'Cash collected at counter'},
            content_type='application/json',
        )
        self.assertEqual(res_recv.status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'received')

        # While only `received`, total_paid is still 0.00 until Super Admin approves
        detail_received = self.sa_client.get(f'/api/v1/payments/{self.admission.id}/').json()['data']
        self.assertEqual(detail_received['total_paid'], '0.00')
        self.assertEqual(detail_received['remaining_fees'], '60000.00')
        self.assertEqual(detail_received['payments'][0]['status'], 'received')

        # Front Desk cannot mark received again
        res_dup = self.fd_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={'status': 'received'},
            content_type='application/json',
        )
        self.assertEqual(res_dup.status_code, 400)

        # Accountant also cannot approve cash payment
        res_acc_approve = self.acc_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={'status': 'approved'},
            content_type='application/json',
        )
        self.assertEqual(res_acc_approve.status_code, 403)

        # Super Admin approves -> status becomes 'approved' and total_paid updates to 20000.00
        res_approve = self.sa_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={'status': 'approved', 'note': 'Verified cash handover'},
            content_type='application/json',
        )
        self.assertEqual(res_approve.status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'approved')
        mock_receipt.assert_called_once()

        detail_approved = self.sa_client.get(f'/api/v1/payments/{self.admission.id}/').json()['data']
        self.assertEqual(detail_approved['total_paid'], '20000.00')
        self.assertEqual(detail_approved['remaining_fees'], '40000.00')
        self.assertEqual(detail_approved['payments'][0]['status'], 'approved')

    @patch('fees.views.send_payment_receipt')
    @patch('core.utils.notify_users_by_role')
    @patch('onboarding.notifications.send_payment_verification_whatsapp')
    def test_super_admin_direct_approval_needs_no_second_step(self, mock_wa, mock_notify, mock_receipt):
        payment = Payment.objects.create(
            admission=self.admission,
            student=self.student,
            student_fee=self.student_fee,
            amount=Decimal('40000.00'),
            payment_mode='cash',
            status='approval_pending',
            payment_date=date(2026, 12, 2),
        )

        # Super Admin directly approves from approval_pending -> immediately 'approved'
        res = self.sa_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={'status': 'approved'},
            content_type='application/json',
        )
        self.assertEqual(res.status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'approved')

        detail = self.sa_client.get(f'/api/v1/payments/{self.admission.id}/').json()['data']
        self.assertEqual(detail['total_paid'], '40000.00')
        self.assertEqual(detail['remaining_fees'], '20000.00')

    @patch('core.utils.notify_users_by_role')
    @patch('onboarding.notifications.send_payment_verification_whatsapp')
    def test_accountant_marks_cash_received_and_front_desk_blocked_on_cheque(self, mock_wa, mock_notify):
        cash_payment = Payment.objects.create(
            admission=self.admission,
            student=self.student,
            student_fee=self.student_fee,
            amount=Decimal('20000.00'),
            payment_mode='cash',
            status='approval_pending',
            payment_date=date(2026, 12, 1),
        )
        res_acc = self.acc_client.post(
            f'/api/v1/payments/{cash_payment.id}/verify/',
            data={'status': 'received'},
            content_type='application/json',
        )
        self.assertEqual(res_acc.status_code, 200)
        cash_payment.refresh_from_db()
        self.assertEqual(cash_payment.status, 'received')

        # Front Desk cannot process non-cash (cheque) payments
        cheque_payment = Payment.objects.create(
            admission=self.admission,
            student=self.student,
            student_fee=self.student_fee,
            amount=Decimal('20000.00'),
            payment_mode='cheque',
            status='approval_pending',
            payment_date=date(2026, 12, 2),
        )
        res_fd_cheque = self.fd_client.post(
            f'/api/v1/payments/{cheque_payment.id}/verify/',
            data={'status': 'received'},
            content_type='application/json',
        )
        self.assertEqual(res_fd_cheque.status_code, 403)

        # Unauthorized role (counsellor) gets 403
        res_cns = self.cns_client.post(
            f'/api/v1/payments/{cash_payment.id}/verify/',
            data={'status': 'received'},
            content_type='application/json',
        )
        self.assertEqual(res_cns.status_code, 403)


class ChequePaymentFlowTest(TestCase):
    """Tests cheque lifecycle: approval_pending -> collected -> deposited -> credited / bounced + BankAccount capacity."""

    def setUp(self):
        self.super_admin = User.objects.create_user(
            username='sa_chq', email='sa_chq@test.com', password='pass', role='super_admin', is_active=True
        )
        self.accountant = User.objects.create_user(
            username='acc_chq', email='acc_chq@test.com', password='pass', role='accountant', is_active=True
        )
        self.front_desk = User.objects.create_user(
            username='fd_chq', email='fd_chq@test.com', password='pass', role='front_desk', is_active=True
        )

        self.sa_client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.super_admin))}')
        self.acc_client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.accountant))}')
        self.fd_client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.front_desk))}')

        self.course = Course.objects.create(name='CS Executive', code='CSE3')
        self.batch = Batch.objects.create(
            name='June 2026', course=self.course, start_date=date(2026, 1, 1), end_date=date(2026, 6, 30)
        )
        self.fee_structure = FeeStructure.objects.create(
            name='CS_EXEC_CHQ_TEST',
            course=self.course,
            batch=self.batch,
            total_amount=Decimal('60000.00'),
            token_amount=Decimal('20000.00'),
            institute_fees_all_modules=Decimal('60000.00'),
        )
        self.bank_account = BankAccount.objects.create(
            name='Insight HDFC Main',
            bank_name='HDFC Bank',
            account_number='50200099988877',
            ifsc_code='HDFC0000567',
            branch_name='CG Road',
            is_active=True,
            has_limit=True,
            max_payment_amount=Decimal('500000.00'),
        )
        self.admission = Admission.objects.create(
            first_name='Meera',
            surname='Joshi',
            email='meera.joshi@example.com',
            phone_student='9876543210',
            course='cs_executive',
            group_module='both',
            batch_attempt='june',
            attempt_year=2026,
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='cheque',
            status='payment_submitted',
        )

    @patch('fees.views.send_payment_receipt')
    @patch('onboarding.utils.AdmissionService._create_user_accounts')
    def test_cheque_full_flow_collected_deposited_credited_and_bank_capacity(self, mock_create_users, mock_receipt):
        # Verify initial BankAccount capacity fields
        self.bank_account.refresh_from_db()
        self.assertEqual(self.bank_account.max_payment_amount, Decimal('500000.00'))
        self.assertEqual(self.bank_account.credited_amount, Decimal('0.00'))
        self.assertEqual(self.bank_account.remaining_capacity, Decimal('500000.00'))

        payment = Payment.objects.create(
            admission=self.admission,
            amount=Decimal('20000.00'),
            payment_mode='cheque',
            status='approval_pending',
            payment_date=date(2026, 12, 1),
        )

        # Cannot jump directly from approval_pending to deposited
        res_skip = self.acc_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={'status': 'deposited'},
            content_type='application/json',
        )
        self.assertEqual(res_skip.status_code, 400)

        # Front Desk CANNOT deposit, credit, bounce, or reject a cheque
        for blocked_status in ('deposited', 'credited', 'bounced', 'rejected'):
            res_fd_blocked = self.fd_client.post(
                f'/api/v1/payments/{payment.id}/verify/',
                data={'status': blocked_status},
                content_type='application/json',
            )
            self.assertEqual(res_fd_blocked.status_code, 403, f'Front Desk should be blocked on {blocked_status}')

        # Step 1: Front Desk CAN mark cheque as collected
        res_col = self.fd_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={'status': 'collected', 'note': 'Physical cheque collected at front desk'},
            content_type='application/json',
        )
        self.assertEqual(res_col.status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'collected')
        self.assertIsNotNone(payment.collected_at)

        # Front Desk still CANNOT deposit after collecting
        res_fd_dep = self.fd_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={'status': 'deposited'},
            content_type='application/json',
        )
        self.assertEqual(res_fd_dep.status_code, 403)

        # Step 2: Depositing without required fields returns 400 with field errors
        res_dep_invalid = self.acc_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={'status': 'deposited'},
            content_type='application/json',
        )
        self.assertEqual(res_dep_invalid.status_code, 400)
        dep_errors = res_dep_invalid.json()['errors']
        for field in ('payer_bank_name', 'cheque_number', 'name_on_cheque', 'cheque_date', 'deposited_amount', 'deposit_bank_account'):
            self.assertIn(field, dep_errors)

        # Step 2 (valid): Accountant deposits cheque with full details
        res_dep = self.acc_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={
                'status': 'deposited',
                'payer_bank_name': 'ICICI Bank',
                'cheque_number': 'CHQ-456789',
                'name_on_cheque': 'Meera Joshi',
                'cheque_date': '2026-12-01',
                'deposited_amount': '20000.00',
                'deposit_bank_account': str(self.bank_account.id),
                'deposit_date': '2026-12-02',
                'note': 'Deposited at HDFC CG Road branch',
            },
            content_type='application/json',
        )
        self.assertEqual(res_dep.status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'deposited')
        self.assertEqual(payment.payer_bank_name, 'ICICI Bank')
        self.assertEqual(payment.cheque_number, 'CHQ-456789')
        self.assertEqual(payment.transaction_ref, 'CHQ-456789')
        self.assertEqual(payment.name_on_cheque, 'Meera Joshi')
        self.assertEqual(payment.deposited_amount, Decimal('20000.00'))
        self.assertEqual(payment.deposit_bank_account_id, self.bank_account.id)
        self.assertIsNotNone(payment.deposited_at)

        # While deposited (not yet credited), BankAccount is NOT credited and Admission is NOT enrolled
        self.bank_account.refresh_from_db()
        self.admission.refresh_from_db()
        self.assertEqual(self.bank_account.credited_amount, Decimal('0.00'))
        self.assertEqual(self.bank_account.remaining_capacity, Decimal('500000.00'))
        self.assertNotEqual(self.admission.status, 'enrolled')

        # Step 3: Accountant marks cheque as credited
        res_cred = self.acc_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={'status': 'credited', 'note': 'Cleared in HDFC statement'},
            content_type='application/json',
        )
        self.assertEqual(res_cred.status_code, 200)
        cred_body = res_cred.json()
        payment.refresh_from_db()
        self.bank_account.refresh_from_db()
        self.admission.refresh_from_db()

        self.assertEqual(payment.status, 'credited')
        self.assertIsNotNone(payment.credited_at)

        # Bank account limit unchanged; credited_amount += 20000; remaining_capacity = 480000
        self.assertEqual(self.bank_account.max_payment_amount, Decimal('500000.00'))
        self.assertEqual(self.bank_account.credited_amount, Decimal('20000.00'))
        self.assertEqual(self.bank_account.remaining_capacity, Decimal('480000.00'))
        self.assertEqual(cred_body['bank_account']['max_payment_amount'], '500000.00')
        self.assertEqual(cred_body['bank_account']['credited_amount'], '20000.00')
        self.assertEqual(cred_body['bank_account']['remaining_capacity'], '480000.00')

        # Student admission is enrolled on credit
        self.assertEqual(self.admission.status, 'enrolled')
        mock_receipt.assert_called_once()

        # Bank accounts API exposes limit, credited_amount, remaining_capacity
        banks_res = self.acc_client.get('/api/v1/bank-accounts/')
        self.assertEqual(banks_res.status_code, 200)
        bank_row = next(b for b in banks_res.json()['data'] if b['id'] == str(self.bank_account.id))
        self.assertEqual(bank_row['max_payment_amount'], '500000.00')
        self.assertEqual(bank_row['credited_amount'], '20000.00')
        self.assertEqual(bank_row['remaining_capacity'], '480000.00')

        # Detailed payment API reflects credited payment & cheque details
        detail_res = self.acc_client.get(f'/api/v1/payments/{self.admission.id}/')
        self.assertEqual(detail_res.status_code, 200)
        detail = detail_res.json()['data']
        self.assertEqual(detail['total_paid'], '20000.00')
        self.assertEqual(detail['remaining_fees'], '40000.00')
        self.assertEqual(detail['payments'][0]['status'], 'credited')
        self.assertEqual(detail['payments'][0]['cheque_number'], 'CHQ-456789')
        self.assertEqual(detail['payments'][0]['payer_bank_name'], 'ICICI Bank')
        self.assertEqual(detail['payments'][0]['name_on_cheque'], 'Meera Joshi')

    @patch('core.sender.send_email')
    def test_cheque_bounced_by_super_admin_does_not_credit_bank_or_enroll(self, mock_email):
        payment = Payment.objects.create(
            admission=self.admission,
            amount=Decimal('20000.00'),
            payment_mode='cheque',
            status='approval_pending',
            payment_date=date(2026, 12, 1),
        )

        # Super Admin can perform all cheque steps too
        self.assertEqual(
            self.sa_client.post(
                f'/api/v1/payments/{payment.id}/verify/',
                data={'status': 'collected'},
                content_type='application/json',
            ).status_code,
            200,
        )
        self.assertEqual(
            self.sa_client.post(
                f'/api/v1/payments/{payment.id}/verify/',
                data={
                    'status': 'deposited',
                    'payer_bank_name': 'SBI',
                    'cheque_number': 'CHQ-999111',
                    'name_on_cheque': 'Meera Joshi',
                    'cheque_date': '2026-12-01',
                    'deposited_amount': '20000.00',
                    'deposit_bank_account': str(self.bank_account.id),
                },
                content_type='application/json',
            ).status_code,
            200,
        )

        # Mark as bounced
        res_bounce = self.sa_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={'status': 'bounced', 'bounce_reason': 'Insufficient funds'},
            content_type='application/json',
        )
        self.assertEqual(res_bounce.status_code, 200)
        payment.refresh_from_db()
        self.bank_account.refresh_from_db()
        self.admission.refresh_from_db()

        self.assertEqual(payment.status, 'bounced')
        self.assertEqual(payment.bounce_reason, 'Insufficient funds')
        self.assertIsNotNone(payment.bounced_at)
        self.assertEqual(self.bank_account.credited_amount, Decimal('0.00'))
        self.assertEqual(self.bank_account.remaining_capacity, Decimal('500000.00'))
        self.assertNotEqual(self.admission.status, 'enrolled')

    @patch('fees.views.send_payment_receipt')
    @patch('onboarding.utils.AdmissionService._create_user_accounts')
    @patch('core.utils.notify_users_by_role')
    @patch('onboarding.notifications.send_payment_verification_whatsapp')
    @patch('core.sender.send_email')
    def test_cheque_bounced_then_cash_retry_shows_both_entries_on_admission_and_payments_api(
        self, mock_email, mock_wa, mock_notify, mock_create_users, mock_receipt
    ):
        # 1. Initial cheque payment submission on admission
        cheque_proof = SimpleUploadedFile('cheque1.jpg', b'\xff\xd8\xff\xe0test-cheque', content_type='image/jpeg')
        self.admission.payment_screenshot = cheque_proof
        self.admission.transaction_id = 'CHQ-INIT-001'
        self.admission.save(update_fields=['payment_screenshot', 'transaction_id'])

        from onboarding.utils import sync_admission_payment
        cheque_payment = sync_admission_payment(self.admission, force=True)
        self.assertIsNotNone(cheque_payment)
        self.assertEqual(cheque_payment.payment_mode, 'cheque')
        self.assertEqual(cheque_payment.status, 'approval_pending')

        # 2. Cheque goes collected -> deposited -> bounced
        self.assertEqual(
            self.acc_client.post(
                f'/api/v1/payments/{cheque_payment.id}/verify/',
                data={'status': 'collected'},
                content_type='application/json',
            ).status_code,
            200,
        )
        self.assertEqual(
            self.acc_client.post(
                f'/api/v1/payments/{cheque_payment.id}/verify/',
                data={
                    'status': 'deposited',
                    'payer_bank_name': 'ICICI Bank',
                    'cheque_number': 'CHQ-777888',
                    'name_on_cheque': 'Meera Joshi',
                    'cheque_date': '2026-12-01',
                    'deposited_amount': '20000.00',
                    'deposit_bank_account': str(self.bank_account.id),
                },
                content_type='application/json',
            ).status_code,
            200,
        )
        self.assertEqual(
            self.acc_client.post(
                f'/api/v1/payments/{cheque_payment.id}/verify/',
                data={'status': 'bounced', 'bounce_reason': 'Signature mismatch'},
                content_type='application/json',
            ).status_code,
            200,
        )
        self.admission.refresh_from_db()
        self.assertEqual(self.admission.status, 'payment_pending')

        # 3. User retries payment with CASH: calls setup(payment_choice='cash') then uploads cash proof
        setup_res = self.sa_client.post(
            f'/api/v1/admissions/{self.admission.id}/setup/',
            data={'payment_choice': 'cash'},
            content_type='application/json',
        )
        self.assertEqual(setup_res.status_code, 200)

        cash_proof = SimpleUploadedFile('cash_receipt.jpg', b'\xff\xd8\xff\xe0test-cash', content_type='image/jpeg')
        submit_res = self.sa_client.post(
            f'/api/v1/admissions/{self.admission.id}/payment/',
            data={
                'payment_choice': 'cash',
                'payment_screenshot': cash_proof,
                'transaction_id': 'CASH-RETRY-001',
                'payment_note': 'Paid cash after cheque bounce',
            },
        )
        self.assertEqual(submit_res.status_code, 200)

        # 4. Admission detail API must show BOTH entries in payment_history:
        #    (1) bounced cheque and (2) new cash approval_pending
        adm_res = self.sa_client.get(f'/api/v1/admissions/{self.admission.id}/')
        self.assertEqual(adm_res.status_code, 200)
        history = adm_res.json()['data']['payment_history']
        self.assertEqual(len(history), 2, f'Expected 2 history entries, got: {history}')
        self.assertEqual(history[0]['event'], 'payment_bounced')
        self.assertEqual(history[0]['status'], 'bounced')
        self.assertEqual(history[0]['payment_choice'], 'cheque')
        self.assertEqual(history[1]['event'], 'payment_submitted')
        self.assertEqual(history[1]['status'], 'approval_pending')
        self.assertEqual(history[1]['payment_choice'], 'cash')
        self.assertIsNotNone(history[1]['payment_proof'])

        # 5. Payments detail API (/api/v1/payments/<admission_id>/) must ALSO show BOTH entries:
        #    (1) bounced cheque and (2) new cash approval_pending
        pay_res = self.sa_client.get(f'/api/v1/payments/{self.admission.id}/')
        self.assertEqual(pay_res.status_code, 200)
        pay_data = pay_res.json()['data']
        self.assertEqual(pay_data['payment_count'], 2)
        self.assertEqual(len(pay_data['payments']), 2)
        self.assertEqual(pay_data['payments'][0]['payment_mode'], 'cheque')
        self.assertEqual(pay_data['payments'][0]['status'], 'bounced')
        self.assertEqual(pay_data['payments'][1]['payment_mode'], 'cash')
        self.assertEqual(pay_data['payments'][1]['status'], 'approval_pending')
        self.assertIsNotNone(pay_data['payments'][1]['payment_proof_url'])

        # 6. Front Desk marks cash received, Super Admin marks cash approved — bounced entry stays preserved!
        cash_payment_id = pay_data['payments'][1]['id']
        self.assertEqual(
            self.fd_client.post(
                f'/api/v1/payments/{cash_payment_id}/verify/',
                data={'status': 'received'},
                content_type='application/json',
            ).status_code,
            200,
        )
        self.assertEqual(
            self.sa_client.post(
                f'/api/v1/payments/{cash_payment_id}/verify/',
                data={'status': 'approved'},
                content_type='application/json',
            ).status_code,
            200,
        )

        adm_after = self.sa_client.get(f'/api/v1/admissions/{self.admission.id}/').json()['data']
        history_after = adm_after['payment_history']
        self.assertEqual(len(history_after), 2)
        self.assertEqual(history_after[0]['status'], 'bounced')
        self.assertEqual(history_after[1]['status'], 'approved')
        self.assertEqual(history_after[1]['payment_choice'], 'cash')

        pay_after = self.sa_client.get(f'/api/v1/payments/{self.admission.id}/').json()['data']
        self.assertEqual(pay_after['payment_count'], 2)
        self.assertEqual(pay_after['total_paid'], '20000.00')
        self.assertEqual(pay_after['payments'][0]['status'], 'bounced')
        self.assertEqual(pay_after['payments'][1]['status'], 'approved')

    @patch('core.utils.notify_users_by_role')
    @patch('onboarding.notifications.send_payment_verification_whatsapp')
    @patch('core.sender.send_email')
    def test_cheque_bounced_then_cash_via_patch_and_documents_upload(self, mock_email, mock_wa, mock_notify):
        # Simulate pre-existing bounced cheque on admission
        bounced_cheque = Payment.objects.create(
            admission=self.admission,
            amount=Decimal('20000.00'),
            payment_mode='cheque',
            transaction_ref='CHQ-OLD-1',
            cheque_number='CHQ-OLD-1',
            payer_bank_name='SBI',
            name_on_cheque='Meera Joshi',
            status='bounced',
            bounce_reason='Insufficient funds',
            payment_date=date(2026, 12, 1),
        )
        self.admission.add_payment_history_entry('payment_bounced', {
            'payment_choice': 'cheque',
            'amount': 20000.0,
            'transaction_id': 'CHQ-OLD-1',
            'cheque_number': 'CHQ-OLD-1',
            'receipt_number': bounced_cheque.receipt_number,
            'status': 'bounced',
            'bounce_reason': 'Insufficient funds',
        })

        # User switches to cash via PATCH and uploads proof via /documents/
        patch_res = self.sa_client.patch(
            f'/api/v1/admissions/{self.admission.id}/',
            data={'payment_choice': 'cash'},
            content_type='application/json',
        )
        self.assertEqual(patch_res.status_code, 200)

        cash_proof = SimpleUploadedFile('cash_doc.jpg', b'\xff\xd8\xff\xe0cash-doc', content_type='image/jpeg')
        doc_res = self.sa_client.post(
            f'/api/v1/admissions/{self.admission.id}/documents/',
            data={'field_name': 'payment_screenshot', 'file': cash_proof},
        )
        self.assertEqual(doc_res.status_code, 200)

        # Both admission payment_history and /api/v1/payments/<admission_id>/ must have BOTH entries
        adm_data = self.sa_client.get(f'/api/v1/admissions/{self.admission.id}/').json()['data']
        history = adm_data['payment_history']
        self.assertEqual(len(history), 2, f'Expected 2 entries, got: {history}')
        self.assertEqual(history[0]['status'], 'bounced')
        self.assertEqual(history[0]['payment_choice'], 'cheque')
        self.assertEqual(history[1]['status'], 'approval_pending')
        self.assertEqual(history[1]['payment_choice'], 'cash')
        self.assertIsNotNone(history[1]['payment_proof'])

        pay_data = self.sa_client.get(f'/api/v1/payments/{self.admission.id}/').json()['data']
        self.assertEqual(pay_data['payment_count'], 2)
        self.assertEqual(pay_data['payments'][0]['status'], 'bounced')
        self.assertEqual(pay_data['payments'][0]['payment_mode'], 'cheque')
        self.assertEqual(pay_data['payments'][1]['status'], 'approval_pending')
        self.assertEqual(pay_data['payments'][1]['payment_mode'], 'cash')
        self.assertIsNotNone(pay_data['payments'][1]['payment_proof_url'])

    @patch('fees.services.send_payment_receipt')
    @patch('fees.razorpay_service.send_admission_payment_notification')
    @patch('fees.razorpay_service.transfer_payment_to_linked_account')
    @patch('fees.razorpay_service.create_payment_link')
    @patch('onboarding.utils.send_student_login_credentials')
    @patch('onboarding.utils.send_parent_login_credentials')
    @patch('chat.notifications.send_whatsapp_with_fallback')
    @patch('core.sender.send_email')
    def test_cheque_bounced_then_razorpay_online_token_keeps_45000_remaining_and_no_bounced_receipt(
        self,
        mock_email,
        mock_wa,
        mock_parent_cred,
        mock_student_cred,
        mock_create_link,
        mock_transfer,
        mock_adm_notif,
        mock_receipt,
    ):
        """
        Regression test for:
        Total fees = 60,000, token = 15,000.
        1. Student pays 15,000 token by cheque -> cheque bounces.
        2. Student returns to admission form, switches to online, pays 15,000 via Razorpay.
        Expected:
        - Bounced cheque stays status='bounced', has NO payment_document, and NEVER receives a receipt.
        - Razorpay payment is status='verified' (15,000) and ONLY it gets a receipt.
        - StudentFee.amount_paid == 15,000 and amount_due == 45,000 (NOT 30,000).
        - Admission.paid_amount == 15,000 and remaining_fees == 45,000 (NOT 30,000).
        - /api/v1/payments/<admission_id>/ reports total_paid=15000.00, remaining_fees=45000.00.
        """
        from fees.razorpay_service import process_payment_link_paid_event
        from onboarding.utils import sync_admission_payment

        self.fee_structure.total_amount = Decimal('60000.00')
        self.fee_structure.institute_fees_all_modules = Decimal('60000.00')
        self.fee_structure.token_amount = Decimal('15000.00')
        self.fee_structure.save()

        self.admission.dob = date(2005, 5, 15)
        self.admission.payment_type = 'token'
        self.admission.payment_choice = 'cheque'
        self.admission.payment_amount = Decimal('15000.00')
        self.admission.transaction_id = 'CHQ-TOKEN-001'
        self.admission.payment_screenshot = SimpleUploadedFile(
            'cheque_token.jpg', b'\xff\xd8\xff\xe0cheque-token', content_type='image/jpeg'
        )
        self.admission.save()

        # 1. Create pending cheque payment and bounce it (collected -> deposited -> bounced)
        cheque_payment = sync_admission_payment(self.admission, force=True)
        self.assertIsNotNone(cheque_payment)
        self.assertEqual(cheque_payment.amount, Decimal('15000.00'))
        self.assertEqual(cheque_payment.payment_mode, 'cheque')

        self.assertEqual(
            self.acc_client.post(
                f'/api/v1/payments/{cheque_payment.id}/verify/',
                data={'status': 'collected'},
                content_type='application/json',
            ).status_code,
            200,
        )
        self.assertEqual(
            self.acc_client.post(
                f'/api/v1/payments/{cheque_payment.id}/verify/',
                data={
                    'status': 'deposited',
                    'payer_bank_name': 'HDFC Bank',
                    'cheque_number': 'CHQ-15000',
                    'name_on_cheque': 'Meera Joshi',
                    'cheque_date': '2026-12-01',
                    'deposited_amount': '15000.00',
                    'deposit_bank_account': str(self.bank_account.id),
                },
                content_type='application/json',
            ).status_code,
            200,
        )
        bounce_res = self.acc_client.post(
            f'/api/v1/payments/{cheque_payment.id}/verify/',
            data={'status': 'bounced', 'bounce_reason': 'Insufficient funds'},
            content_type='application/json',
        )
        self.assertEqual(bounce_res.status_code, 200)
        # Cheque bounce email must use valid send_email kwargs (to=, text=)
        bounce_email_calls = [
            call for call in mock_email.call_args_list
            if 'Cheque Bounced' in str(call.kwargs.get('subject', ''))
        ]
        self.assertEqual(len(bounce_email_calls), 1)
        self.assertIn('to', bounce_email_calls[0].kwargs)
        self.assertIn('text', bounce_email_calls[0].kwargs)

        cheque_payment.refresh_from_db()
        self.admission.refresh_from_db()
        self.assertEqual(cheque_payment.status, 'bounced')
        self.assertEqual(self.admission.status, 'payment_pending')
        self.assertIsNone(self.admission.payment_choice)

        # 1b. Simulate user returning to admission form and saving/patching form BEFORE switching
        # to online (including if frontend submits stale payment_choice='cheque' with no proof).
        # Must NOT create a phantom 2nd approval_pending cheque payment!
        form_patch_res = self.sa_client.patch(
            f'/api/v1/admissions/{self.admission.id}/',
            data={'payment_choice': 'cheque', 'payment_type': 'token'},
            content_type='application/json',
        )
        self.assertEqual(form_patch_res.status_code, 200)
        self.assertEqual(
            Payment.objects.filter(admission=self.admission).count(),
            1,
            "Form PATCH after cheque bounce must NOT create a phantom second cheque Payment!",
        )

        # 2. User arrives again on admission form, selects online, and generates Razorpay link
        mock_create_link.return_value = {
            'success': True,
            'data': {
                'id': 'plink_retry_15k',
                'short_url': 'https://rzp.io/i/retry15k',
            },
        }
        setup_res = self.sa_client.post(
            f'/api/v1/admissions/{self.admission.id}/setup/',
            data={'payment_choice': 'online', 'payment_type': 'token'},
            content_type='application/json',
        )
        self.assertEqual(setup_res.status_code, 200)
        self.admission.refresh_from_db()
        self.assertEqual(self.admission.payment_choice, 'online')
        self.assertEqual(self.admission.razorpay_payment_link_id, 'plink_retry_15k')
        self.assertEqual(Payment.objects.filter(admission=self.admission).count(), 1)
        setup_history = setup_res.json()['data']['payment_history']
        self.assertEqual(len(setup_history), 2, f'Expected only bounced + online link, got: {setup_history}')
        self.assertEqual(setup_history[0]['status'], 'bounced')
        self.assertEqual(setup_history[1]['event'], 'payment_link_created')
        self.assertEqual(setup_history[1]['payment_choice'], 'online')

        # 3. User pays 15,000 via Razorpay webhook
        webhook_payload = {
            'event': 'payment_link.paid',
            'payload': {
                'payment_link': {
                    'entity': {
                        'id': 'plink_retry_15k',
                        'reference_id': f'ADM_{self.admission.id}_retry',
                        'amount_paid': 1500000,
                    }
                },
                'payment': {
                    'entity': {
                        'id': 'pay_rzp_retry_15k',
                        'amount': 1500000,
                    }
                },
            },
        }
        proc_res = process_payment_link_paid_event(webhook_payload, async_dispatch=False)
        self.assertTrue(proc_res['success'], proc_res)

        # 4. Assert bounced cheque was NEVER flipped to verified and NEVER received a receipt
        cheque_payment.refresh_from_db()
        self.assertEqual(cheque_payment.status, 'bounced')
        self.assertFalse(bool(cheque_payment.payment_document and cheque_payment.payment_document.name))

        online_payment = Payment.objects.get(admission=self.admission, transaction_ref='pay_rzp_retry_15k')
        self.assertEqual(online_payment.status, 'verified')
        self.assertEqual(online_payment.payment_mode, 'online')
        self.assertEqual(online_payment.amount, Decimal('15000.00'))

        # send_payment_receipt must NEVER have been called with the bounced cheque payment
        for call in mock_receipt.call_args_list:
            passed_payment = call.args[0] if call.args else call.kwargs.get('payment')
            self.assertNotEqual(
                passed_payment.id,
                cheque_payment.id,
                "send_payment_receipt was erroneously called for the bounced cheque!",
            )
            self.assertEqual(passed_payment.id, online_payment.id)
        self.assertGreaterEqual(mock_receipt.call_count, 1)

        # 5. Assert remaining fees == 45,000 (60,000 - 15,000), NOT 30,000!
        self.admission.refresh_from_db()
        self.assertEqual(self.admission.status, 'enrolled')
        self.assertEqual(self.admission.paid_amount, Decimal('15000.00'))
        self.assertEqual(self.admission.remaining_fees, Decimal('45000.00'))

        student = Student.objects.get(admission=self.admission)
        student_fee = StudentFee.objects.get(student=student)
        self.assertEqual(student_fee.total_amount, Decimal('60000.00'))
        self.assertEqual(student_fee.amount_paid, Decimal('15000.00'))
        self.assertEqual(student_fee.amount_due, Decimal('45000.00'))
        self.assertEqual(student_fee.status, 'partial')

        # 6. Assert API responses match 15,000 paid and 45,000 remaining
        pay_res = self.sa_client.get(f'/api/v1/payments/{self.admission.id}/')
        self.assertEqual(pay_res.status_code, 200)
        pay_data = pay_res.json()['data']
        self.assertEqual(pay_data['total_fees'], '60000.00')
        self.assertEqual(pay_data['total_paid'], '15000.00')
        self.assertEqual(pay_data['remaining_fees'], '45000.00')
        self.assertEqual(pay_data['payment_count'], 2)
        statuses_by_mode = {p['payment_mode']: p['status'] for p in pay_data['payments']}
        self.assertEqual(statuses_by_mode, {'cheque': 'bounced', 'online': 'verified'})

        adm_res = self.sa_client.get(f'/api/v1/admissions/{self.admission.id}/')
        self.assertEqual(adm_res.status_code, 200)
        adm_data = adm_res.json()['data']
        self.assertEqual(Decimal(str(adm_data['paid_amount'])), Decimal('15000.00'))
        self.assertEqual(Decimal(str(adm_data['remaining_fees'])), Decimal('45000.00'))

    @patch('fees.pdf_services.generate_payment_receipt_pdf')
    @patch('core.sender.send_email')
    def test_bounced_cheque_cannot_generate_or_regenerate_fee_receipt(self, mock_email, mock_pdf):
        from fees.services import send_payment_receipt

        bounced_cheque = Payment.objects.create(
            admission=self.admission,
            amount=Decimal('15000.00'),
            payment_mode='cheque',
            transaction_ref='CHQ-BOUNCE-RCPT',
            cheque_number='CHQ-BOUNCE-RCPT',
            status='bounced',
            bounce_reason='Insufficient funds',
            payment_date=date(2026, 12, 1),
        )

        # Direct call to send_payment_receipt must do nothing for bounced payments
        send_payment_receipt(bounced_cheque, force_regenerate=True, resend_notifications=True)
        self.assertFalse(mock_pdf.called)
        self.assertFalse(mock_email.called)

        # Regenerate receipt API endpoint must reject bounced payments with 400
        regen_res = self.sa_client.post(
            f'/api/v1/payments/{bounced_cheque.id}/regenerate-receipt/',
            content_type='application/json',
        )
        self.assertEqual(regen_res.status_code, 400)
        self.assertFalse(regen_res.json()['success'])
        self.assertFalse(mock_pdf.called)
        self.assertFalse(mock_email.called)



class BankAccountRotationCycleTest(TestCase):
    """Tests 4-account ₹20L limit rotation, blocking full accounts, and automatic full-cycle reset."""

    def setUp(self):
        self.super_admin = User.objects.create_user(
            username='sa_rot', email='sa_rot@test.com', password='pass', role='super_admin', is_active=True
        )
        self.sa_client = Client(HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.super_admin))}')

        self.banks = [
            BankAccount.objects.create(
                name=f'Bank {i}',
                bank_name=f'Test Bank {i}',
                account_number=f'100000000{i}',
                ifsc_code=f'TEST000000{i}',
                is_active=True,
                has_limit=True,
                max_payment_amount=Decimal('2000000.00'),
            )
            for i in range(1, 5)
        ]
        # Extra unlimited account to verify it stays open and doesn't block limited-account reset
        self.unlimited_bank = BankAccount.objects.create(
            name='Unlimited Bank',
            bank_name='Unlimited Corp',
            account_number='9999999999',
            ifsc_code='UNLM0000001',
            is_active=True,
            has_limit=False,
        )

    def _deposit_and_credit(self, bank, amount, chq_no):
        payment = Payment.objects.create(
            amount=Decimal(str(amount)),
            payment_mode='cheque',
            status='collected',
            payment_date=date(2026, 12, 1),
        )
        dep_res = self.sa_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={
                'status': 'deposited',
                'payer_bank_name': 'ICICI',
                'cheque_number': chq_no,
                'name_on_cheque': 'Test Payer',
                'cheque_date': '2026-12-01',
                'deposited_amount': str(amount),
                'deposit_bank_account': str(bank.id),
            },
            content_type='application/json',
        )
        self.assertEqual(dep_res.status_code, 200, dep_res.json())
        cred_res = self.sa_client.post(
            f'/api/v1/payments/{payment.id}/verify/',
            data={'status': 'credited'},
            content_type='application/json',
        )
        self.assertEqual(cred_res.status_code, 200, cred_res.json())
        return cred_res.json()

    @patch('fees.views.send_payment_receipt')
    def test_four_bank_accounts_rotation_and_auto_reset(self, mock_receipt):
        # Initially all 4 limited + 1 unlimited = 5 open accounts
        res0 = self.sa_client.get('/api/v1/bank-accounts/?available_for_credit=true&has_limit=true')
        self.assertEqual(res0.status_code, 200)
        self.assertEqual(res0.json()['count'], 4)

        # 1) Bank 1 reaches ₹20,00,000 -> closed; 3 limited accounts remain open
        body1 = self._deposit_and_credit(self.banks[0], '2000000.00', 'CHQ-R1')
        self.assertFalse(body1['bank_cycle_reset'])
        self.banks[0].refresh_from_db()
        self.assertEqual(self.banks[0].credited_amount, Decimal('2000000.00'))
        self.assertEqual(self.banks[0].total_credited_amount, Decimal('2000000.00'))
        self.assertEqual(self.banks[0].remaining_capacity, Decimal('0.00'))
        self.assertTrue(self.banks[0].is_limit_reached)
        self.assertFalse(self.banks[0].is_available_for_credit)

        res1 = self.sa_client.get('/api/v1/bank-accounts/?available_for_credit=true&has_limit=true')
        self.assertEqual(res1.json()['count'], 3)
        res1_closed = self.sa_client.get('/api/v1/bank-accounts/?available_for_credit=false')
        self.assertEqual(res1_closed.json()['count'], 1)
        self.assertEqual(res1_closed.json()['data'][0]['id'], str(self.banks[0].id))

        # Depositing another cheque into full Bank 1 is rejected with 400
        blocked_payment = Payment.objects.create(
            amount=Decimal('50000.00'),
            payment_mode='cheque',
            status='collected',
            payment_date=date(2026, 12, 1),
        )
        res_blocked = self.sa_client.post(
            f'/api/v1/payments/{blocked_payment.id}/verify/',
            data={
                'status': 'deposited',
                'payer_bank_name': 'ICICI',
                'cheque_number': 'CHQ-BLOCKED',
                'name_on_cheque': 'Test Payer',
                'cheque_date': '2026-12-01',
                'deposited_amount': '50000.00',
                'deposit_bank_account': str(self.banks[0].id),
            },
            content_type='application/json',
        )
        self.assertEqual(res_blocked.status_code, 400)
        self.assertIn('deposit_bank_account', res_blocked.json()['errors'])

        # 2) Bank 2 reaches ₹20,00,000 -> 2 limited accounts remain open
        body2 = self._deposit_and_credit(self.banks[1], '2000000.00', 'CHQ-R2')
        self.assertFalse(body2['bank_cycle_reset'])
        self.assertEqual(
            self.sa_client.get('/api/v1/bank-accounts/?available_for_credit=true&has_limit=true').json()['count'],
            2,
        )

        # 3) Bank 3 reaches ₹20,00,000 -> 1 limited account remains open
        body3 = self._deposit_and_credit(self.banks[2], '2000000.00', 'CHQ-R3')
        self.assertFalse(body3['bank_cycle_reset'])
        self.assertEqual(
            self.sa_client.get('/api/v1/bank-accounts/?available_for_credit=true&has_limit=true').json()['count'],
            1,
        )

        # 4) Bank 4 gets ₹19,90,000 -> ₹10,000 remaining (> 0), still open
        body4a = self._deposit_and_credit(self.banks[3], '1990000.00', 'CHQ-R4A')
        self.assertFalse(body4a['bank_cycle_reset'])
        self.banks[3].refresh_from_db()
        self.assertEqual(self.banks[3].remaining_capacity, Decimal('10000.00'))
        self.assertTrue(self.banks[3].is_available_for_credit)

        # 5) Bank 4 gets ₹20,000 (crosses ₹10,000 remaining to hit 0) -> ALL 4 accounts reset!
        body4b = self._deposit_and_credit(self.banks[3], '20000.00', 'CHQ-R4B')
        self.assertTrue(body4b['bank_cycle_reset'])
        self.assertEqual(body4b['bank_account']['credited_amount'], '0.00')
        self.assertEqual(body4b['bank_account']['remaining_capacity'], '2000000.00')
        self.assertEqual(body4b['bank_account']['total_credited_amount'], '2010000.00')
        self.assertTrue(body4b['bank_account']['is_available_for_credit'])
        self.assertIsNotNone(body4b['bank_account']['last_reset_at'])

        # Verify all 4 limited accounts are reset and open again, with lifetime totals preserved
        expected_totals = [
            Decimal('2000000.00'),
            Decimal('2000000.00'),
            Decimal('2000000.00'),
            Decimal('2010000.00'),
        ]
        for bank, expected_total in zip(self.banks, expected_totals):
            bank.refresh_from_db()
            self.assertEqual(bank.credited_amount, Decimal('0.00'))
            self.assertEqual(bank.remaining_capacity, Decimal('2000000.00'))
            self.assertEqual(bank.total_credited_amount, expected_total)
            self.assertIsNotNone(bank.last_reset_at)
            self.assertTrue(bank.is_available_for_credit)
            self.assertFalse(bank.is_limit_reached)

        # Unlimited account stays open and unaffected
        self.unlimited_bank.refresh_from_db()
        self.assertTrue(self.unlimited_bank.is_available_for_credit)
        self.assertIsNone(self.unlimited_bank.last_reset_at)

        res_after = self.sa_client.get('/api/v1/bank-accounts/?available_for_credit=true&has_limit=true')
        self.assertEqual(res_after.json()['count'], 4)

    @patch('fees.views.send_payment_receipt')
    def test_credit_blocked_if_bank_became_full_after_deposit(self, mock_receipt):
        # Two cheques deposited into Bank 1 while it still has capacity
        p1 = Payment.objects.create(
            amount=Decimal('2000000.00'), payment_mode='cheque', status='collected', payment_date=date(2026, 12, 1)
        )
        p2 = Payment.objects.create(
            amount=Decimal('50000.00'), payment_mode='cheque', status='collected', payment_date=date(2026, 12, 1)
        )
        for p, chq in ((p1, 'CHQ-C1'), (p2, 'CHQ-C2')):
            res_dep = self.sa_client.post(
                f'/api/v1/payments/{p.id}/verify/',
                data={
                    'status': 'deposited',
                    'payer_bank_name': 'SBI',
                    'cheque_number': chq,
                    'name_on_cheque': 'Payer',
                    'cheque_date': '2026-12-01',
                    'deposited_amount': str(p.amount),
                    'deposit_bank_account': str(self.banks[0].id),
                },
                content_type='application/json',
            )
            self.assertEqual(res_dep.status_code, 200)

        # Credit p1 -> Bank 1 reaches limit (Banks 2,3,4 still open, so no reset)
        res_c1 = self.sa_client.post(
            f'/api/v1/payments/{p1.id}/verify/',
            data={'status': 'credited'},
            content_type='application/json',
        )
        self.assertEqual(res_c1.status_code, 200)

        # Credit p2 -> rejected because Bank 1 is now full
        res_c2 = self.sa_client.post(
            f'/api/v1/payments/{p2.id}/verify/',
            data={'status': 'credited'},
            content_type='application/json',
        )
        self.assertEqual(res_c2.status_code, 400)
        p2.refresh_from_db()
        self.assertEqual(p2.status, 'deposited')



