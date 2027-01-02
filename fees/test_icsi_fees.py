from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, Client
from rest_framework_simplejwt.tokens import AccessToken

from batches.models import Course, Batch
from fees.models import FeeStructure, StudentFee, Payment
from fees.services import create_student_fee
from onboarding.models import Admission
from students.models import Student

User = get_user_model()


class ICSIFeesCashFlowTest(TestCase):
    """
    End-to-end tests for separate ICSI fees (registration + exam) when a student
    chooses `pay_through_institute`, including:
      - CSEET 50,000 institute fee, 10,000 token -> 40,000 remaining + 9,000 ICSI pending
      - Remaining 40,000 paid -> institute fee paid, ICSI 9,000 still pending
      - Student submits ICSI cash proof -> Payment entry + payment_history created
      - 2-stage Cash Flow: approval_pending -> received (Front Desk / Accountant) -> approved (Super Admin)
      - Direct Super Admin approval, rejection without un-enrolling, pay_yourself exclusion, staff POST /payments/
    """

    def setUp(self):
        self.super_admin = User.objects.create_user(
            username='icsi_super_admin',
            email='icsi_super_admin@test.com',
            password='pass',
            role='super_admin',
            is_active=True,
        )
        self.front_desk = User.objects.create_user(
            username='icsi_front_desk',
            email='icsi_front_desk@test.com',
            password='pass',
            role='front_desk',
            is_active=True,
        )
        self.accountant = User.objects.create_user(
            username='icsi_accountant',
            email='icsi_accountant@test.com',
            password='pass',
            role='accountant',
            is_active=True,
        )
        self.student_user = User.objects.create_user(
            username='cseet_student',
            email='cseet_student@example.com',
            password='pass',
            role='student',
            is_active=True,
        )

        self.admin_client = Client(
            HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.super_admin))}'
        )
        self.front_desk_client = Client(
            HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.front_desk))}'
        )
        self.accountant_client = Client(
            HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.accountant))}'
        )
        self.student_client = Client(
            HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.student_user))}'
        )

        self.course = Course.objects.create(name='CSEET', code='CSEET')
        self.batch = Batch.objects.create(
            name='CSEET May 2026',
            course=self.course,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 5, 31),
        )
        self.fee_structure = FeeStructure.objects.create(
            name='CSEET_MAY_26',
            course=self.course,
            batch=self.batch,
            total_amount=Decimal('50000.00'),
            token_amount=Decimal('10000.00'),
            icsi_registration_fees=Decimal('7500.00'),
            icsi_exam_fees=Decimal('1500.00'),
        )

    def _create_enrolled_student(self, icsi_choice='pay_through_institute', email='cseet_student@example.com', user=None, category='gen'):
        user = user or self.student_user
        admission = Admission.objects.create(
            first_name='Aarav',
            surname='Mehta',
            email=email,
            phone_student='9876543210',
            category=category,
            course='cseet',
            batch_attempt='may',
            attempt_year=2026,
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='online',
            payment_amount=Decimal('10000.00'),
            razorpay_payment_id='pay_token_123',
            icsi_fees_payment=icsi_choice,
            status='enrolled',
        )
        student = Student.objects.create(
            admission=admission,
            user=user,
            batch=self.batch,
            first_name='Aarav',
            surname='Mehta',
            father_name='Suresh',
            mother_name='Kavita',
            dob=date(2005, 3, 15),
            category=category,
            email=email,
            phone_student='9876543210',
            phone_father='9876543211',
            street='101 MG Road',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cseet',
            batch_attempt='may',
            qualification='12th',
            location='Ahmedabad',
        )
        with patch('fees.services.send_payment_receipt'):
            student_fee = create_student_fee(student, acting_user=self.super_admin)
        return admission, student, student_fee

    @patch('fees.views.send_payment_receipt')
    @patch('core.utils.notify_users_by_role')
    def test_full_cseet_scenario_token_remaining_then_icsi_cash_flow(self, mock_notify, mock_receipt):
        admission, student, student_fee = self._create_enrolled_student('pay_through_institute')
        student_fee.refresh_from_db()

        # 1) After 10,000 token payment & enrollment:
        # Institute remaining = 40,000; ICSI = 9,000 pending
        self.assertEqual(student_fee.total_amount, Decimal('50000.00'))
        self.assertEqual(student_fee.amount_paid, Decimal('10000.00'))
        self.assertEqual(student_fee.amount_due, Decimal('40000.00'))
        self.assertEqual(student_fee.status, 'partial')
        self.assertEqual(student_fee.icsi_total_amount, Decimal('9000.00'))
        self.assertEqual(student_fee.icsi_amount_paid, Decimal('0.00'))
        self.assertEqual(student_fee.icsi_amount_due, Decimal('9000.00'))
        self.assertEqual(student_fee.icsi_status, 'pending')

        # Check grouped summary GET /api/v1/payments/
        list_res = self.admin_client.get('/api/v1/payments/')
        self.assertEqual(list_res.status_code, 200)
        summary = list_res.json()['data'][0]
        self.assertEqual(summary['total_fees'], '50000.00')
        self.assertEqual(summary['total_paid'], '10000.00')
        self.assertEqual(summary['remaining_fees'], '40000.00')
        self.assertEqual(summary['icsi_fees_payment'], 'pay_through_institute')
        self.assertEqual(summary['icsi_fees_total'], '9000.00')
        self.assertEqual(summary['icsi_fees_paid'], '0.00')
        self.assertEqual(summary['icsi_fees_remaining'], '9000.00')
        self.assertEqual(summary['total_remaining_fees'], '49000.00')
        self.assertEqual(summary['icsi_fees_status'], 'pending')

        # Check My Fees GET before paying remaining 40,000
        my_fees_res = self.student_client.get('/api/v1/fees/my-fees/')
        self.assertEqual(my_fees_res.status_code, 200)
        my_data = my_fees_res.json()['data']
        self.assertEqual(Decimal(str(my_data['summary']['total_due'])), Decimal('40000.00'))
        self.assertEqual(Decimal(str(my_data['summary']['icsi_fees_total'])), Decimal('9000.00'))
        self.assertEqual(Decimal(str(my_data['summary']['icsi_fees_remaining'])), Decimal('9000.00'))
        self.assertEqual(my_data['summary']['icsi_fees_status'], 'pending')
        self.assertFalse(my_data['is_institute_fees_paid'])
        self.assertFalse(my_data['is_icsi_fees_paid'])
        self.assertFalse(my_data['is_fully_paid'])
        self.assertIsNotNone(my_data['icsi_fee_options'])
        self.assertEqual(my_data['icsi_fee_options']['icsi_registration_fees'], 7500.0)
        self.assertEqual(my_data['icsi_fee_options']['icsi_exam_fees'], 1500.0)
        self.assertEqual(my_data['icsi_fee_options']['amount_due'], 9000.0)
        self.assertEqual(my_data['icsi_fee_options']['payment_choices'], [{'key': 'cash', 'label': 'Cash'}])

        # 2) Student pays remaining 40,000 institute fees -> institute fees paid, ICSI still pending
        rem_payment = Payment.objects.create(
            student=student,
            admission=admission,
            student_fee=student_fee,
            fee_type='institute',
            amount=Decimal('40000.00'),
            payment_mode='online',
            status='verified',
            payment_date=date(2026, 2, 1),
            note='Remaining fee payment via Razorpay',
        )
        student_fee.refresh_from_db()
        self.assertEqual(student_fee.amount_paid, Decimal('50000.00'))
        self.assertEqual(student_fee.amount_due, Decimal('0.00'))
        self.assertEqual(student_fee.status, 'paid')
        self.assertEqual(student_fee.icsi_amount_paid, Decimal('0.00'))
        self.assertEqual(student_fee.icsi_amount_due, Decimal('9000.00'))
        self.assertEqual(student_fee.icsi_status, 'pending')

        my_fees_after_inst = self.student_client.get('/api/v1/fees/my-fees/').json()['data']
        self.assertTrue(my_fees_after_inst['is_institute_fees_paid'])
        self.assertFalse(my_fees_after_inst['is_icsi_fees_paid'])
        self.assertFalse(my_fees_after_inst['is_fully_paid'])
        self.assertIsNone(my_fees_after_inst['remaining_fee_options'])
        self.assertEqual(my_fees_after_inst['icsi_fee_options']['amount_due'], 9000.0)

        # 3) Non-cash mode for ICSI fees is rejected
        bad_mode_res = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'icsi_fees',
            'payment_choice': 'online',
        })
        self.assertEqual(bad_mode_res.status_code, 400)

        # 4) Student uploads ICSI cash proof -> Payment entry created with status=approval_pending
        proof_file = SimpleUploadedFile('icsi_cash_receipt.jpg', b'fake-image-bytes', content_type='image/jpeg')
        icsi_submit_res = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'icsi_fees',
            'payment_choice': 'cash',
            'transaction_ref': 'ICSI-CASH-001',
            'note': 'Paid ICSI fees in cash at counter',
            'payment_proof': proof_file,
        })
        self.assertEqual(icsi_submit_res.status_code, 201)
        icsi_submit_body = icsi_submit_res.json()
        self.assertTrue(icsi_submit_body['success'])
        self.assertEqual(icsi_submit_body['fee_type'], 'icsi')
        self.assertEqual(icsi_submit_body['payment_type'], 'icsi_fees')
        self.assertEqual(icsi_submit_body['payment_choice'], 'cash')
        icsi_payment_id = icsi_submit_body['data']['payment_id']
        icsi_receipt_no = icsi_submit_body['data']['receipt_number']
        self.assertEqual(icsi_submit_body['data']['amount'], 9000.0)
        self.assertEqual(icsi_submit_body['data']['status'], 'approval_pending')
        self.assertIsNotNone(icsi_submit_body['data']['payment_proof_url'])

        # Duplicate submission while pending returns 409
        dup_res = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'icsi_fees',
            'payment_choice': 'cash',
        })
        self.assertEqual(dup_res.status_code, 409)

        # Verify ICSI payment appears in GET /api/v1/payments/<admission_id>/ AND payment_history
        detail_res = self.admin_client.get(f'/api/v1/payments/{admission.id}/')
        self.assertEqual(detail_res.status_code, 200)
        detail = detail_res.json()['data']
        self.assertEqual(detail['total_fees'], '50000.00')
        self.assertEqual(detail['total_paid'], '50000.00')
        self.assertEqual(detail['remaining_fees'], '0.00')
        self.assertEqual(detail['icsi_fees_total'], '9000.00')
        self.assertEqual(detail['icsi_fees_paid'], '0.00')
        self.assertEqual(detail['icsi_fees_remaining'], '9000.00')
        self.assertEqual(detail['total_remaining_fees'], '9000.00')
        self.assertEqual(detail['icsi_fees_status'], 'approval_pending')
        self.assertEqual(detail['payment_count'], 3)

        icsi_row = next((p for p in detail['payments'] if p['id'] == icsi_payment_id), None)
        self.assertIsNotNone(icsi_row)
        self.assertEqual(icsi_row['fee_type'], 'icsi')
        self.assertEqual(icsi_row['fee_type_display'], 'ICSI Fee')
        self.assertEqual(icsi_row['payment_type'], 'icsi_fees')
        self.assertEqual(icsi_row['payment_type_display'], 'ICSI Fees')
        self.assertEqual(icsi_row['payment_mode'], 'cash')
        self.assertEqual(icsi_row['status'], 'approval_pending')
        self.assertEqual(icsi_row['amount'], '9000.00')
        self.assertIsNotNone(icsi_row['payment_proof_url'])

        # Check My Fees payment_history includes the ICSI entry with amount 9000.0
        my_fees_pending = self.student_client.get('/api/v1/fees/my-fees/').json()
        icsi_hist = [h for h in my_fees_pending['payment_history'] if h.get('receipt_number') == icsi_receipt_no]
        self.assertEqual(len(icsi_hist), 1)
        self.assertEqual(icsi_hist[0]['fee_type'], 'icsi')
        self.assertEqual(icsi_hist[0]['payment_type'], 'icsi_fees')
        self.assertEqual(icsi_hist[0]['amount'], 9000.0)
        self.assertEqual(icsi_hist[0]['status'], 'approval_pending')

        # 5) 2-Stage Cash Approval Flow:
        # 5a) Front Desk CANNOT directly approve -> 403
        fd_approve = self.front_desk_client.post(
            f'/api/v1/payments/{icsi_payment_id}/verify/',
            {'status': 'approved', 'note': 'Trying to approve'},
            content_type='application/json',
        )
        self.assertEqual(fd_approve.status_code, 403)

        # 5b) Front Desk marks cash as 'received' -> 200 (ICSI paid still 0)
        fd_receive = self.front_desk_client.post(
            f'/api/v1/payments/{icsi_payment_id}/verify/',
            {'status': 'received', 'note': 'Collected 9000 ICSI cash at front desk'},
            content_type='application/json',
        )
        self.assertEqual(fd_receive.status_code, 200)
        self.assertEqual(fd_receive.json()['data']['status'], 'received')

        student_fee.refresh_from_db()
        self.assertEqual(student_fee.icsi_amount_paid, Decimal('0.00'))
        self.assertEqual(student_fee.icsi_status, 'pending')

        detail_rec = self.admin_client.get(f'/api/v1/payments/{admission.id}/').json()['data']
        self.assertEqual(detail_rec['icsi_fees_status'], 'received')
        self.assertEqual(detail_rec['icsi_fees_paid'], '0.00')
        self.assertEqual(detail_rec['icsi_fees_remaining'], '9000.00')

        # History updated in place to 'received'
        my_fees_rec = self.student_client.get('/api/v1/fees/my-fees/').json()
        icsi_hist_rec = [h for h in my_fees_rec['payment_history'] if h.get('receipt_number') == icsi_receipt_no]
        self.assertEqual(len(icsi_hist_rec), 1)
        self.assertEqual(icsi_hist_rec[0]['status'], 'received')
        self.assertEqual(icsi_hist_rec[0]['event'], 'payment_received')

        # 5c) Super Admin marks cash as 'approved' -> ICSI fees paid, institute fees still 50,000!
        sa_approve = self.admin_client.post(
            f'/api/v1/payments/{icsi_payment_id}/verify/',
            {'status': 'approved', 'note': 'ICSI cash handover verified'},
            content_type='application/json',
        )
        self.assertEqual(sa_approve.status_code, 200)
        self.assertEqual(sa_approve.json()['data']['status'], 'approved')
        mock_receipt.assert_called()

        student_fee.refresh_from_db()
        self.assertEqual(student_fee.amount_paid, Decimal('50000.00'))
        self.assertEqual(student_fee.amount_due, Decimal('0.00'))
        self.assertEqual(student_fee.status, 'paid')
        self.assertEqual(student_fee.icsi_amount_paid, Decimal('9000.00'))
        self.assertEqual(student_fee.icsi_amount_due, Decimal('0.00'))
        self.assertEqual(student_fee.icsi_status, 'paid')

        # Grouped detail shows both Institute (50,000/50,000) and ICSI (9,000/9,000) paid
        detail_done = self.admin_client.get(f'/api/v1/payments/{admission.id}/').json()['data']
        self.assertEqual(detail_done['total_fees'], '50000.00')
        self.assertEqual(detail_done['total_paid'], '50000.00')
        self.assertEqual(detail_done['remaining_fees'], '0.00')
        self.assertEqual(detail_done['icsi_fees_total'], '9000.00')
        self.assertEqual(detail_done['icsi_fees_paid'], '9000.00')
        self.assertEqual(detail_done['icsi_fees_remaining'], '0.00')
        self.assertEqual(detail_done['icsi_fees_status'], 'paid')

        # My Fees shows fully paid and history shows approved ICSI entry
        my_fees_done = self.student_client.get('/api/v1/fees/my-fees/').json()
        self.assertTrue(my_fees_done['data']['is_institute_fees_paid'])
        self.assertTrue(my_fees_done['data']['is_icsi_fees_paid'])
        self.assertTrue(my_fees_done['data']['is_fully_paid'])
        icsi_hist_done = [h for h in my_fees_done['payment_history'] if h.get('receipt_number') == icsi_receipt_no]
        self.assertEqual(len(icsi_hist_done), 1)
        self.assertEqual(icsi_hist_done[0]['status'], 'approved')
        self.assertEqual(icsi_hist_done[0]['event'], 'payment_approved')
        self.assertEqual(icsi_hist_done[0]['amount'], 9000.0)

    @patch('fees.views.send_payment_receipt')
    @patch('core.utils.notify_users_by_role')
    def test_icsi_paid_before_remaining_institute_fee_does_not_reduce_institute_due(self, mock_notify, mock_receipt):
        admission, student, student_fee = self._create_enrolled_student('pay_through_institute')

        # Student pays ICSI 9,000 in cash while institute 40,000 is still pending
        res = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'icsi_fees',
            'payment_choice': 'cash',
            'transaction_ref': 'ICSI-EARLY-01',
        })
        self.assertEqual(res.status_code, 201)
        icsi_payment_id = res.json()['data']['payment_id']

        # Super Admin approves directly from approval_pending
        approve_res = self.admin_client.post(
            f'/api/v1/payments/{icsi_payment_id}/verify/',
            {'status': 'approved', 'note': 'Direct super admin approval'},
            content_type='application/json',
        )
        self.assertEqual(approve_res.status_code, 200)

        student_fee.refresh_from_db()
        admission.refresh_from_db()
        # Institute fee MUST still have 40,000 remaining!
        self.assertEqual(student_fee.amount_paid, Decimal('10000.00'))
        self.assertEqual(student_fee.amount_due, Decimal('40000.00'))
        self.assertEqual(student_fee.status, 'partial')
        self.assertEqual(admission.remaining_fees, Decimal('40000.00'))
        # ICSI fee is paid
        self.assertEqual(student_fee.icsi_amount_paid, Decimal('9000.00'))
        self.assertEqual(student_fee.icsi_amount_due, Decimal('0.00'))
        self.assertEqual(student_fee.icsi_status, 'paid')

    @patch('core.utils.notify_users_by_role')
    @patch('core.sender.send_email')
    def test_icsi_cash_rejection_keeps_student_enrolled_and_allows_resubmission(self, mock_email, mock_notify):
        admission, student, student_fee = self._create_enrolled_student('pay_through_institute')

        res = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'icsi_fees',
            'payment_choice': 'cash',
            'transaction_ref': 'ICSI-BAD-01',
        })
        self.assertEqual(res.status_code, 201)
        icsi_payment_id = res.json()['data']['payment_id']

        # Accountant rejects while approval_pending
        rej_res = self.accountant_client.post(
            f'/api/v1/payments/{icsi_payment_id}/verify/',
            {'status': 'rejected', 'note': 'Blurry cash receipt'},
            content_type='application/json',
        )
        self.assertEqual(rej_res.status_code, 200)
        self.assertEqual(rej_res.json()['data']['status'], 'rejected')

        # Admission MUST remain enrolled!
        admission.refresh_from_db()
        self.assertEqual(admission.status, 'enrolled')
        student_fee.refresh_from_db()
        self.assertEqual(student_fee.icsi_amount_paid, Decimal('0.00'))
        self.assertEqual(student_fee.icsi_status, 'pending')

        # Student can re-submit ICSI cash proof cleanly
        resubmit_res = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'icsi_fees',
            'payment_choice': 'cash',
            'transaction_ref': 'ICSI-GOOD-02',
        })
        self.assertEqual(resubmit_res.status_code, 201)
        self.assertEqual(resubmit_res.json()['data']['status'], 'approval_pending')

    def test_pay_yourself_student_has_no_icsi_fee_due(self):
        admission, student, student_fee = self._create_enrolled_student('pay_yourself')
        student_fee.refresh_from_db()

        self.assertEqual(student_fee.icsi_total_amount, Decimal('0.00'))
        self.assertEqual(student_fee.icsi_status, 'not_applicable')

        my_fees = self.student_client.get('/api/v1/fees/my-fees/').json()['data']
        self.assertEqual(Decimal(str(my_fees['summary']['icsi_fees_total'])), Decimal('0.00'))
        self.assertEqual(my_fees['summary']['icsi_fees_status'], 'not_applicable')
        self.assertIsNone(my_fees['icsi_fee_options'])

        submit_res = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'icsi_fees',
            'payment_choice': 'cash',
        })
        self.assertEqual(submit_res.status_code, 400)

    @patch('core.utils.notify_users_by_role')
    def test_staff_manual_icsi_cash_payment_via_payments_endpoint(self, mock_notify):
        admission, student, student_fee = self._create_enrolled_student('pay_through_institute')

        # Non-cash rejected on POST /api/v1/payments/
        bad_res = self.admin_client.post('/api/v1/payments/', {
            'student': str(student.id),
            'admission': admission.id,
            'student_fee': str(student_fee.id),
            'fee_type': 'icsi',
            'amount': '9000.00',
            'payment_mode': 'online',
            'payment_date': '2026-02-10',
        })
        self.assertEqual(bad_res.status_code, 400)

        # Valid cash ICSI payment recorded by staff
        ok_res = self.admin_client.post('/api/v1/payments/', {
            'student': str(student.id),
            'admission': admission.id,
            'student_fee': str(student_fee.id),
            'fee_type': 'icsi',
            'amount': '9000.00',
            'payment_mode': 'cash',
            'transaction_ref': 'STAFF-ICSI-01',
            'payment_date': '2026-02-10',
            'note': 'ICSI cash received at desk',
        })
        self.assertEqual(ok_res.status_code, 201)
        data = ok_res.json()['data']
        self.assertEqual(data['fee_type'], 'icsi')
        self.assertEqual(data['payment_type'], 'icsi_fees')
        self.assertEqual(data['status'], 'approval_pending')

    @patch('fees.views.send_payment_receipt')
    @patch('core.utils.notify_users_by_role')
    def test_sc_st_category_gets_50_percent_icsi_fee_concession_end_to_end(self, mock_notify, mock_receipt):
        admission, student, student_fee = self._create_enrolled_student(
            icsi_choice='pay_through_institute',
            category='sc_st',
        )
        student_fee.refresh_from_db()

        # Institute fees remain 50,000 (10,000 paid, 40,000 remaining); ICSI fees are 50% = 4,500
        self.assertEqual(student_fee.total_amount, Decimal('50000.00'))
        self.assertEqual(student_fee.amount_due, Decimal('40000.00'))
        self.assertEqual(student_fee.icsi_total_amount, Decimal('4500.00'))
        self.assertEqual(student_fee.icsi_amount_paid, Decimal('0.00'))
        self.assertEqual(student_fee.icsi_amount_due, Decimal('4500.00'))
        self.assertEqual(student_fee.icsi_status, 'pending')

        # Admission detail API exposes 50% discounted ICSI fees
        adm_res = self.admin_client.get(f'/api/v1/admissions/{admission.id}/')
        self.assertEqual(adm_res.status_code, 200)
        adm_data = adm_res.json()['data']
        self.assertEqual(adm_data['category'], 'sc_st')
        self.assertEqual(adm_data['icsi_discount_percent'], 50)
        self.assertEqual(adm_data['icsi_registration_fees'], '3750.00')
        self.assertEqual(adm_data['icsi_exam_fees'], '750.00')
        self.assertEqual(adm_data['icsi_fees_total'], '4500.00')
        self.assertEqual(adm_data['icsi_fees_remaining'], '4500.00')
        self.assertEqual(adm_data['icsi_fees_status'], 'pending')

        # Admission payment setup API also returns 50% discounted ICSI fees
        setup_res = self.admin_client.post(
            f'/api/v1/admissions/{admission.id}/setup/',
            {'payment_choice': 'cash', 'payment_type': 'token', 'icsi_fees_payment': 'pay_through_institute'},
            content_type='application/json',
        )
        self.assertEqual(setup_res.status_code, 200)
        setup_data = setup_res.json()['data']
        self.assertEqual(setup_data['category'], 'sc_st')
        self.assertEqual(setup_data['icsi_discount_percent'], 50)
        self.assertEqual(Decimal(str(setup_data['icsi_registration_fees'])), Decimal('3750.00'))
        self.assertEqual(Decimal(str(setup_data['icsi_exam_fees'])), Decimal('750.00'))
        self.assertEqual(Decimal(str(setup_data['icsi_fees_total'])), Decimal('4500.00'))

        # Grouped payment detail API reflects 4,500 ICSI fee
        pay_detail = self.admin_client.get(f'/api/v1/payments/{admission.id}/').json()['data']
        self.assertEqual(pay_detail['total_fees'], '50000.00')
        self.assertEqual(pay_detail['remaining_fees'], '40000.00')
        self.assertEqual(pay_detail['icsi_fees_total'], '4500.00')
        self.assertEqual(pay_detail['icsi_fees_remaining'], '4500.00')
        self.assertEqual(pay_detail['total_remaining_fees'], '44500.00')
        self.assertEqual(pay_detail['icsi_fees_status'], 'pending')

        # My Fees API reflects 50% SC/ST concession (3,750 + 750 = 4,500)
        my_fees = self.student_client.get('/api/v1/fees/my-fees/').json()['data']
        self.assertEqual(Decimal(str(my_fees['summary']['icsi_fees_total'])), Decimal('4500.00'))
        self.assertEqual(my_fees['summary']['icsi_discount_percent'], 50.0)
        self.assertEqual(my_fees['icsi_fee_options']['total_amount'], 4500.0)
        self.assertEqual(my_fees['icsi_fee_options']['base_total_amount'], 9000.0)
        self.assertEqual(my_fees['icsi_fee_options']['icsi_registration_fees'], 3750.0)
        self.assertEqual(my_fees['icsi_fee_options']['icsi_exam_fees'], 750.0)
        self.assertEqual(my_fees['icsi_fee_options']['icsi_discount_percent'], 50.0)
        self.assertTrue(my_fees['icsi_fee_options']['is_sc_st_concession'])

        # Overpaying 9,000 for an SC/ST student is blocked
        over_res = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'icsi_fees',
            'payment_choice': 'cash',
            'amount': '9000.00',
        })
        self.assertEqual(over_res.status_code, 400)

        # Submitting without explicit amount defaults to 4,500 and enters 2-stage Cash flow
        submit_res = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'icsi_fees',
            'payment_choice': 'cash',
            'transaction_ref': 'ICSI-SCST-01',
        })
        self.assertEqual(submit_res.status_code, 201)
        self.assertEqual(submit_res.json()['data']['amount'], 4500.0)
        icsi_payment_id = submit_res.json()['data']['payment_id']

        # Front desk marks received -> Super Admin marks approved
        rec_res = self.front_desk_client.post(
            f'/api/v1/payments/{icsi_payment_id}/verify/',
            {'status': 'received'},
            content_type='application/json',
        )
        self.assertEqual(rec_res.status_code, 200)
        app_res = self.admin_client.post(
            f'/api/v1/payments/{icsi_payment_id}/verify/',
            {'status': 'approved'},
            content_type='application/json',
        )
        self.assertEqual(app_res.status_code, 200)

        student_fee.refresh_from_db()
        self.assertEqual(student_fee.icsi_amount_paid, Decimal('4500.00'))
        self.assertEqual(student_fee.icsi_amount_due, Decimal('0.00'))
        self.assertEqual(student_fee.icsi_status, 'paid')
        # Institute fee still 40,000 remaining
        self.assertEqual(student_fee.amount_due, Decimal('40000.00'))

    def test_obc_category_pays_full_100_percent_icsi_fees(self):
        admission, student, student_fee = self._create_enrolled_student(
            icsi_choice='pay_through_institute',
            category='obc',
        )
        student_fee.refresh_from_db()
        self.assertEqual(student_fee.icsi_total_amount, Decimal('9000.00'))
        self.assertEqual(admission.icsi_discount_percent, 0)
        self.assertEqual(admission.icsi_registration_fees, Decimal('7500.00'))
        self.assertEqual(admission.icsi_exam_fees, Decimal('1500.00'))

