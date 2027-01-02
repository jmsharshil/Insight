from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, Client
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from batches.models import Course, Batch
from fees.models import FeeStructure, StudentFee, Payment, FeeTimingConfig
from fees.razorpay_service import process_payment_link_cancelled_event
from fees.services import create_student_fee
from fees.tasks import process_24h_fee_escalation_and_expired_links
from fees.utils import sync_student_fee_after_24_hours, REMAINING_FEE_WINDOW_DAYS, AFTER_24H_WINDOW_HOURS
from onboarding.models import Admission
from students.models import Student

User = get_user_model()


class After24HourFeeAndLinkExpiryTest(TestCase):
    """
    Tests for:
      - Case A: Token paid -> enrolled -> 1st Razorpay link expires in 24h -> WhatsApp sent ->
                remaining fee escalates to (after_24_hours_till_15_days_amount - token) = 43,000 ->
                2nd Razorpay link is 43,000 and expires in 15 days.
      - Case B: Admission form full payment (not enrolled) -> Razorpay link expires in 24h ->
                WhatsApp sent with admission form URL (?id=<code>) -> new link stays 50,000.
      - Case C: Cash/Cheque after token -> escalates to 43,000 after 24h; paused if proof
                submitted before 24h cutoff; escalates immediately if rejected/bounced.
      - Periodic scheduler task fallback sweep.
    """

    def setUp(self):
        self.super_admin = User.objects.create_user(
            username='exp_admin',
            email='exp_admin@test.com',
            password='pass',
            role='super_admin',
            is_active=True,
        )
        self.student_user = User.objects.create_user(
            username='exp_student',
            email='exp_student@example.com',
            password='pass',
            role='student',
            is_active=True,
        )
        self.admin_client = Client(
            HTTP_AUTHORIZATION=f'Bearer {str(AccessToken.for_user(self.super_admin))}'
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
            name='CSEET_AFTER24_TEST',
            course=self.course,
            batch=self.batch,
            total_amount=Decimal('50000.00'),
            token_amount=Decimal('10000.00'),
            after_24_hours_till_15_days_amount=Decimal('53000.00'),
        )

    def _create_enrolled_token_student(self):
        admission = Admission.objects.create(
            first_name='Riya',
            surname='Shah',
            email='exp_student@example.com',
            phone_student='9876543210',
            course='cseet',
            batch_attempt='may',
            attempt_year=2026,
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='online',
            payment_amount=Decimal('10000.00'),
            razorpay_payment_id='pay_token_001',
            status='enrolled',
        )
        student = Student.objects.create(
            admission=admission,
            user=self.student_user,
            batch=self.batch,
            first_name='Riya',
            surname='Shah',
            father_name='Kiran',
            mother_name='Neha',
            dob=date(2005, 5, 10),
            category='gen',
            email='exp_student@example.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='10 Park St',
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

    @patch('chat.notifications.send_whatsapp_with_fallback')
    @patch('fees.razorpay_service.create_payment_link')
    def test_case_a_token_enrolled_24h_link_expiry_escalates_to_43000_with_15_day_expiry(
        self, mock_create_link, mock_wa
    ):
        admission, student, student_fee = self._create_enrolled_token_student()

        # 1) Within 24 hours: remaining is 40,000; 1st Razorpay link expires in ~24 hours
        mock_create_link.return_value = {
            'success': True,
            'data': {'id': 'plink_rem_24h', 'short_url': 'https://rzp.io/i/rem24h'},
        }
        res1 = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'full_payment',
            'payment_choice': 'online',
        })
        self.assertEqual(res1.status_code, 200)
        d1 = res1.json()['data']
        self.assertEqual(d1['amount'], 40000.0)
        self.assertEqual(d1['expiry_label'], '24 hours')
        self.assertEqual(d1['fee_tier'], 'within_24h')

        # Verify expire_by passed to create_payment_link is ~24 hours from now
        call_kwargs_1 = mock_create_link.call_args.kwargs
        now_ts = int(timezone.now().timestamp())
        self.assertIn('expire_by', call_kwargs_1)
        delta_1 = call_kwargs_1['expire_by'] - now_ts
        self.assertTrue(23 * 3600 <= delta_1 <= 25 * 3600, f"Expected ~24h expiry, got {delta_1}s")

        # 2) Move token_paid_at to 25 hours ago and fire payment_link.expired webhook
        student_fee.token_paid_at = timezone.now() - timedelta(hours=25)
        student_fee.save(update_fields=['token_paid_at'])
        mock_wa.reset_mock()

        expired_webhook = {
            'event': 'payment_link.expired',
            'payload': {
                'payment_link': {
                    'entity': {
                        'id': 'plink_rem_24h',
                        'reference_id': f'SF_12345_{student_fee.id.hex[:16]}',
                        'amount': 4000000,
                        'status': 'expired',
                        'notes': {'student_fee_id': str(student_fee.id)},
                    }
                }
            },
        }
        wh_res = process_payment_link_cancelled_event(expired_webhook)
        self.assertTrue(wh_res['success'])
        self.assertEqual(wh_res['processed'], 'SF')
        self.assertEqual(wh_res['status'], 'expired')

        # Fee escalated to 53,000 -> remaining is now 43,000!
        student_fee.refresh_from_db()
        self.assertTrue(student_fee.after_24h_fee_applied)
        self.assertEqual(student_fee.original_total_amount, Decimal('50000.00'))
        self.assertEqual(student_fee.total_amount, Decimal('53000.00'))
        self.assertEqual(student_fee.amount_due, Decimal('43000.00'))

        # Both WhatsApp alerts sent once: fee increased (any mode) + expired link
        self.assertEqual(mock_wa.call_count, 2)
        wa_by_tpl = {c.kwargs.get('template_name'): c.kwargs for c in mock_wa.call_args_list}
        self.assertIn('student_fee_increased_after_24h', wa_by_tpl)
        self.assertIn('student_payment_link_expired', wa_by_tpl)

        inc_kwargs = wa_by_tpl['student_fee_increased_after_24h']
        self.assertEqual(inc_kwargs.get('language_code'), 'en')
        self.assertEqual(
            [p['text'] for p in inc_kwargs['components'][0]['parameters']],
            ['Riya Shah', '50,000', '53,000', '43,000'],
        )

        wa_kwargs = wa_by_tpl['student_payment_link_expired']
        self.assertEqual(wa_kwargs.get('language_code'), 'en')
        body_params = [p['text'] for p in wa_kwargs['components'][0]['parameters']]
        self.assertEqual(body_params, ['Riya Shah', '40,000', '43,000'])
        wa_body = wa_kwargs.get('fallback_body', '')
        self.assertIn('expired', wa_body.lower())
        self.assertIn('43,000', wa_body)

        # Duplicate webhook does NOT re-send either WhatsApp
        process_payment_link_cancelled_event(expired_webhook)
        self.assertEqual(mock_wa.call_count, 2)

        # 3) Student generates new link -> 43,000 with 15-day expiry
        mock_create_link.reset_mock()
        mock_create_link.return_value = {
            'success': True,
            'data': {'id': 'plink_rem_15d', 'short_url': 'https://rzp.io/i/rem15d'},
        }
        res2 = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'full_payment',
            'payment_choice': 'online',
        })
        self.assertEqual(res2.status_code, 200)
        d2 = res2.json()['data']
        self.assertEqual(d2['amount'], 43000.0)
        self.assertEqual(d2['expiry_label'], f'{REMAINING_FEE_WINDOW_DAYS} days')
        self.assertEqual(d2['fee_tier'], 'after_24h')

        call_kwargs_2 = mock_create_link.call_args.kwargs
        delta_2 = call_kwargs_2['expire_by'] - int(timezone.now().timestamp())
        self.assertTrue(
            (REMAINING_FEE_WINDOW_DAYS - 1) * 86400 <= delta_2 <= (REMAINING_FEE_WINDOW_DAYS + 1) * 86400,
            f"Expected ~{REMAINING_FEE_WINDOW_DAYS}d expiry, got {delta_2}s",
        )

        # Grouped payment detail API reflects 53,000 total and 43,000 remaining
        pay_detail = self.admin_client.get(f'/api/v1/payments/{admission.id}/').json()['data']
        self.assertEqual(pay_detail['total_fees'], '53000.00')
        self.assertEqual(pay_detail['total_paid'], '10000.00')
        self.assertEqual(pay_detail['remaining_fees'], '43000.00')

    @patch('chat.notifications.send_whatsapp_with_fallback')
    @patch('fees.razorpay_service.create_payment_link')
    def test_case_b_admission_full_payment_link_expires_sends_admission_url_and_regenerates_50000(
        self, mock_create_link, mock_wa
    ):
        admission = Admission.objects.create(
            first_name='Dev',
            surname='Patel',
            email='dev_full@example.com',
            phone_student='9988776655',
            course='cseet',
            batch_attempt='may',
            attempt_year=2026,
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='online',
            status='form_pending',
        )

        # 1) Generate 1st full-payment link on admission form (50,000, expires in 24h)
        mock_create_link.return_value = {
            'success': True,
            'data': {'id': 'plink_adm_1', 'short_url': 'https://rzp.io/i/adm1'},
        }
        setup1 = self.admin_client.post(
            f'/api/v1/admissions/{admission.id}/setup/',
            {'payment_type': 'full_payment', 'payment_choice': 'online'},
            content_type='application/json',
        )
        self.assertEqual(setup1.status_code, 200)
        self.assertEqual(Decimal(str(mock_create_link.call_args.kwargs['amount'])), Decimal('50000.00'))
        delta = mock_create_link.call_args.kwargs['expire_by'] - int(timezone.now().timestamp())
        self.assertTrue(23 * 3600 <= delta <= 25 * 3600)

        # 2) Link expires (no payment made, user NOT enrolled) -> WhatsApp includes admission URL with code
        mock_wa.reset_mock()
        wh_payload = {
            'event': 'payment_link.expired',
            'payload': {
                'payment_link': {
                    'entity': {
                        'id': 'plink_adm_1',
                        'reference_id': f'ADM_{admission.id}_12345',
                        'amount': 5000000,
                        'status': 'expired',
                    }
                }
            },
        }
        wh_res = process_payment_link_cancelled_event(wh_payload)
        self.assertTrue(wh_res['success'])
        self.assertEqual(wh_res['processed'], 'ADM')

        admission.refresh_from_db()
        self.assertIsNone(admission.razorpay_payment_link)
        self.assertIsNone(admission.razorpay_payment_link_id)
        self.assertNotEqual(admission.status, 'enrolled')
        self.assertEqual(admission.total_fees, Decimal('50000.00'))

        self.assertEqual(mock_wa.call_count, 1)
        wa_kwargs = mock_wa.call_args.kwargs
        self.assertEqual(wa_kwargs.get('template_name'), 'admission_payment_link_expired')
        self.assertEqual(wa_kwargs.get('language_code'), 'en')
        body_params = [p['text'] for p in wa_kwargs['components'][0]['parameters']]
        self.assertEqual(body_params, ['Dev Patel', '50,000', admission.admission_code])
        btn_params = [p['text'] for p in wa_kwargs['components'][1]['parameters']]
        self.assertEqual(btn_params, [admission.admission_code])
        wa_body = wa_kwargs.get('fallback_body', '')
        self.assertIn('expired', wa_body.lower())
        self.assertIn(f'/insight/student/admission-form?id={admission.admission_code}', wa_body)

        # 3) User re-opens admission link and generates new link -> STILL 50,000 (not 53,000!)
        mock_create_link.reset_mock()
        mock_create_link.return_value = {
            'success': True,
            'data': {'id': 'plink_adm_2', 'short_url': 'https://rzp.io/i/adm2'},
        }
        setup2 = self.admin_client.post(
            f'/api/v1/admissions/{admission.id}/setup/',
            {'payment_type': 'full_payment', 'payment_choice': 'online'},
            content_type='application/json',
        )
        self.assertEqual(setup2.status_code, 200)
        self.assertEqual(Decimal(str(mock_create_link.call_args.kwargs['amount'])), Decimal('50000.00'))

        # History preserves both expired first link and pending second link
        admission.refresh_from_db()
        link_entries = [h for h in admission.payment_history if h.get('event') == 'payment_link_created']
        self.assertEqual(len(link_entries), 2)
        self.assertEqual(link_entries[0]['status'], 'expired')
        self.assertEqual(link_entries[1]['status'], 'payment_pending')

    @patch('chat.notifications.send_whatsapp_with_fallback')
    @patch('core.utils.notify_users_by_role')
    @patch('core.sender.send_email')
    def test_case_c_cash_cheque_24h_escalation_and_in_time_pending_protection(self, mock_email, mock_notify, mock_wa):
        admission, student, student_fee = self._create_enrolled_token_student()

        # Submit cash proof of 40,000 BEFORE 24h deadline
        submit_res = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'full_payment',
            'payment_choice': 'cash',
            'transaction_ref': 'CASH-INTIME-01',
        })
        self.assertEqual(submit_res.status_code, 201)
        cash_payment_id = submit_res.json()['data']['payment_id']
        self.assertEqual(submit_res.json()['data']['amount'], 40000.0)

        # Backdate token_paid_at to 25h ago AND cash payment created_at to 15h ago (submitted within 24h window!)
        token_time = timezone.now() - timedelta(hours=25)
        student_fee.token_paid_at = token_time
        student_fee.save(update_fields=['token_paid_at'])
        Payment.objects.filter(pk=cash_payment_id).update(created_at=token_time + timedelta(hours=10))

        # While pending approval, fee MUST NOT escalate and NO fee-increase WhatsApp is sent
        escalated = sync_student_fee_after_24_hours(student_fee)
        self.assertFalse(escalated)
        self.assertEqual(mock_wa.call_count, 0)
        student_fee.refresh_from_db()
        self.assertEqual(student_fee.total_amount, Decimal('50000.00'))
        self.assertEqual(student_fee.amount_due, Decimal('40000.00'))

        # If that pending cash payment is rejected after 24h, fee immediately escalates to 53,000 (43,000 remaining)
        # AND student is notified via WhatsApp (even with Cash mode and no Razorpay link!)
        rej_res = self.admin_client.post(
            f'/api/v1/payments/{cash_payment_id}/verify/',
            {'status': 'rejected', 'note': 'Invalid cash receipt'},
            content_type='application/json',
        )
        self.assertEqual(rej_res.status_code, 200)
        student_fee.refresh_from_db()
        self.assertTrue(student_fee.after_24h_fee_applied)
        self.assertEqual(student_fee.total_amount, Decimal('53000.00'))
        self.assertEqual(student_fee.amount_due, Decimal('43000.00'))

        # Verify fee-increase WhatsApp sent once with student_fee_increased_after_24h template
        fee_inc_calls = [
            c for c in mock_wa.call_args_list
            if c.kwargs.get('template_name') == 'student_fee_increased_after_24h'
        ]
        self.assertEqual(len(fee_inc_calls), 1)
        inc_params = [p['text'] for p in fee_inc_calls[0].kwargs['components'][0]['parameters']]
        self.assertEqual(inc_params, ['Riya Shah', '50,000', '53,000', '43,000'])

        # Calling sync again is idempotent and does NOT re-send WhatsApp
        self.assertFalse(sync_student_fee_after_24_hours(student_fee))
        fee_inc_calls_after = [
            c for c in mock_wa.call_args_list
            if c.kwargs.get('template_name') == 'student_fee_increased_after_24h'
        ]
        self.assertEqual(len(fee_inc_calls_after), 1)

        # Next cash submission defaults to 43,000
        resubmit = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'full_payment',
            'payment_choice': 'cash',
            'transaction_ref': 'CASH-LATE-02',
        })
        self.assertEqual(resubmit.status_code, 201)
        self.assertEqual(resubmit.json()['data']['amount'], 43000.0)

    @patch('chat.notifications.send_whatsapp_with_fallback')
    @patch('fees.razorpay_service.is_razorpay_enabled', return_value=False)
    def test_periodic_task_escalates_unpaid_cash_students_and_notifies_expired_links(self, mock_rp_enabled, mock_wa):
        admission, student, student_fee = self._create_enrolled_token_student()

        # Simulate token paid 26 hours ago with no payment submitted + an expired payment_link in history
        student_fee.token_paid_at = timezone.now() - timedelta(hours=26)
        student_fee.save(update_fields=['token_paid_at'])

        past_ts = int((timezone.now() - timedelta(hours=1)).timestamp())
        admission.razorpay_payment_link = 'https://rzp.io/i/stale1'
        admission.razorpay_payment_link_id = 'plink_stale_1'
        admission.payment_history = [{
            'event': 'payment_link_created',
            'link_scope': 'student_fee',
            'student_fee_id': str(student_fee.id),
            'razorpay_payment_link': 'https://rzp.io/i/stale1',
            'razorpay_payment_link_id': 'plink_stale_1',
            'amount': 40000.0,
            'expire_by': past_ts,
            'status': 'payment_pending',
        }]
        admission.save(update_fields=['razorpay_payment_link', 'razorpay_payment_link_id', 'payment_history'])

        summary = process_24h_fee_escalation_and_expired_links()
        self.assertEqual(summary['escalated_count'], 1)
        self.assertEqual(summary['expired_links_processed'], 1)

        student_fee.refresh_from_db()
        self.assertEqual(student_fee.total_amount, Decimal('53000.00'))
        self.assertEqual(student_fee.amount_due, Decimal('43000.00'))
        self.assertEqual(mock_wa.call_count, 2)
        tpls = {c.kwargs.get('template_name') for c in mock_wa.call_args_list}
        self.assertEqual(tpls, {'student_fee_increased_after_24h', 'student_payment_link_expired'})

        # Legacy admission created before expire_by tracking MUST NOT receive expiry WhatsApp
        legacy_adm = Admission.objects.create(
            first_name='Legacy',
            surname='Applicant',
            email='legacy@example.com',
            phone_student='9000000001',
            course='cseet',
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='online',
            razorpay_payment_link='https://rzp.io/i/legacy1',
            razorpay_payment_link_id='plink_legacy_1',
            status='payment_pending',
            payment_history=[{
                'event': 'payment_link_created',
                'razorpay_payment_link': 'https://rzp.io/i/legacy1',
                'razorpay_payment_link_id': 'plink_legacy_1',
                'amount': 50000.0,
                'status': 'payment_pending',
            }],
        )
        mock_wa.reset_mock()
        summary2 = process_24h_fee_escalation_and_expired_links()
        self.assertEqual(summary2['expired_links_processed'], 0)
        self.assertEqual(mock_wa.call_count, 0)

    @patch('chat.notifications.send_whatsapp_with_fallback')
    @patch('fees.razorpay_service.create_payment_link')
    def test_admin_testing_mode_16_minutes_and_1_hour_timings(self, mock_create_link, mock_wa):
        # Configure Testing Mode (16 min for 24h window/1st link, 60 min = 1 hour for 2nd link)
        cfg = FeeTimingConfig.get_solo()
        cfg.admission_link_expiry_minutes = 16
        cfg.fee_escalation_after_minutes = 16
        cfg.first_remaining_link_expiry_minutes = 16
        cfg.second_remaining_link_expiry_minutes = 60
        cfg.save()

        # 1) Admission link expires in ~16 minutes
        adm = Admission.objects.create(
            first_name='Test',
            surname='Quick',
            email='quick@example.com',
            phone_student='9111222333',
            course='cseet',
            batch_attempt='may',
            attempt_year=2026,
            fee_structure=self.fee_structure,
            payment_type='full_payment',
            payment_choice='online',
            status='form_pending',
        )
        mock_create_link.return_value = {
            'success': True,
            'data': {'id': 'plink_quick_adm', 'short_url': 'https://rzp.io/i/qadm'},
        }
        setup_res = self.admin_client.post(
            f'/api/v1/admissions/{adm.id}/setup/',
            {'payment_type': 'full_payment', 'payment_choice': 'online'},
            content_type='application/json',
        )
        self.assertEqual(setup_res.status_code, 200)
        adm_delta = mock_create_link.call_args.kwargs['expire_by'] - int(timezone.now().timestamp())
        self.assertTrue(15 * 60 <= adm_delta <= 17 * 60, f"Expected ~16m expiry, got {adm_delta}s")

        # 2) Enrolled token student: 1st link expires in ~16 minutes
        admission, student, student_fee = self._create_enrolled_token_student()
        mock_create_link.reset_mock()
        mock_create_link.return_value = {
            'success': True,
            'data': {'id': 'plink_quick_1', 'short_url': 'https://rzp.io/i/q1'},
        }
        res1 = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'full_payment',
            'payment_choice': 'online',
        })
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(res1.json()['data']['amount'], 40000.0)
        self.assertEqual(res1.json()['data']['expiry_label'], '16 minutes')
        first_delta = mock_create_link.call_args.kwargs['expire_by'] - int(timezone.now().timestamp())
        self.assertTrue(15 * 60 <= first_delta <= 17 * 60, f"Expected ~16m expiry, got {first_delta}s")

        # 3) After 17 minutes -> fee escalates to 53,000 (43,000 remaining) and 2nd link expires in ~1 hour
        student_fee.token_paid_at = timezone.now() - timedelta(minutes=17)
        student_fee.save(update_fields=['token_paid_at'])
        process_payment_link_cancelled_event({
            'event': 'payment_link.expired',
            'payload': {
                'payment_link': {
                    'entity': {
                        'id': 'plink_quick_1',
                        'reference_id': f'SF_999_{student_fee.id.hex[:16]}',
                        'amount': 4000000,
                        'status': 'expired',
                        'notes': {'student_fee_id': str(student_fee.id)},
                    }
                }
            },
        })
        student_fee.refresh_from_db()
        self.assertTrue(student_fee.after_24h_fee_applied)
        self.assertEqual(student_fee.amount_due, Decimal('43000.00'))

        mock_create_link.reset_mock()
        mock_create_link.return_value = {
            'success': True,
            'data': {'id': 'plink_quick_2', 'short_url': 'https://rzp.io/i/q2'},
        }
        res2 = self.student_client.post('/api/v1/fees/my-fees/', {
            'payment_type': 'full_payment',
            'payment_choice': 'online',
        })
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.json()['data']['amount'], 43000.0)
        self.assertEqual(res2.json()['data']['expiry_label'], '1 hour')
        second_delta = mock_create_link.call_args.kwargs['expire_by'] - int(timezone.now().timestamp())
        self.assertTrue(58 * 60 <= second_delta <= 62 * 60, f"Expected ~60m (1h) expiry, got {second_delta}s")

    @patch('chat.notifications.send_whatsapp_with_fallback')
    def test_remaining_fee_receipt_shows_full_payment_not_installment(self, mock_wa):
        from fees.pdf_services import resolve_receipt_payment_type_and_installment, _reportlab_receipt_pdf
        from fees.utils import update_student_fee_status, create_installment_plan_from_fee_structure
        from django.template.loader import get_template

        # 1) Token (10,000) -> escalated after 24h to 53,000 -> Remaining (43,000) paid via portal
        admission, student, student_fee = self._create_enrolled_token_student()
        student_fee.refresh_from_db()
        token_payment = Payment.objects.filter(student_fee=student_fee).first()
        self.assertIsNotNone(token_payment)

        student_fee.token_paid_at = timezone.now() - timedelta(hours=25)
        student_fee.save(update_fields=['token_paid_at'])
        sync_student_fee_after_24_hours(student_fee)
        student_fee.refresh_from_db()
        self.assertEqual(student_fee.total_amount, Decimal('53000.00'))
        self.assertEqual(student_fee.amount_due, Decimal('43000.00'))

        remaining_payment = Payment.objects.create(
            student=student,
            student_fee=student_fee,
            amount=Decimal('43000.00'),
            payment_mode='online',
            transaction_ref='pay_REM_43000',
            status='verified',
            payment_date=timezone.now().date(),
            note='Auto-verified via Razorpay webhook. Link: plink_rem_1',
        )
        update_student_fee_status(student_fee.id)
        student_fee.refresh_from_db()

        # Token receipt must STILL resolve as 'token'
        pt_tok, info_tok = resolve_receipt_payment_type_and_installment(token_payment, admission=admission)
        self.assertEqual(pt_tok, 'token')
        self.assertEqual(info_tok['installment_label'], '')

        # Remaining fee receipt MUST resolve as 'full' (NOT 'installment')
        pt_rem, info_rem = resolve_receipt_payment_type_and_installment(remaining_payment, admission=admission)
        self.assertEqual(pt_rem, 'full')
        self.assertEqual(info_rem['installment_label'], '')

        # Verify HTML template checks Full Payment, not Installment
        html = get_template('fees/receipt.html').render({
            'receipt_no': remaining_payment.receipt_number,
            'receipt_date': '19 Dec, 2026',
            'student_name': student.full_name,
            'amount': '₹43,000.00',
            'amount_words': 'Rupees Forty Three Thousand Only',
            'batch_name': 'NAR_CSEET_JUNE_27_102',
            'payment_type': pt_rem,
            'installment_ordinal': info_rem['installment_ordinal'],
            'installment_label': info_rem['installment_label'],
            'payment_mode': 'online',
            'transaction_ref': remaining_payment.transaction_ref,
            'transaction_date': '19 Dec, 2026',
        })
        self.assertIn('>✓</strong> ] Full Payment', html)
        self.assertNotIn('>✓</strong> ] Installment', html)

        # Verify ReportLab PDF renders cleanly
        rl_buf = _reportlab_receipt_pdf({
            'receipt_no': remaining_payment.receipt_number,
            'receipt_date': '19 Dec, 2026',
            'student_name': student.full_name,
            'amount': 'Rs. 43,000.00',
            'amount_words': 'Rupees Forty Three Thousand Only',
            'batch_name': 'NAR_CSEET_JUNE_27_102',
            'payment_type': pt_rem,
            'installment_ordinal': info_rem['installment_ordinal'],
            'installment_label': info_rem['installment_label'],
            'payment_mode': 'online',
            'transaction_ref': remaining_payment.transaction_ref,
            'transaction_date': '19 Dec, 2026',
        })
        self.assertTrue(rl_buf.getvalue().startswith(b'%PDF'))

        # 2) Equal token & remaining fee (25,000 + 25,000 = 50,000): 1st = token, 2nd = full
        fs_eq = FeeStructure.objects.create(
            name='Equal Split Test',
            course=self.course,
            total_amount=Decimal('50000.00'),
            token_amount=Decimal('25000.00'),
        )
        adm_eq = Admission.objects.create(
            first_name='Equal',
            surname='Split',
            email='eq@example.com',
            phone_student='9123456780',
            course='cseet',
            fee_structure=fs_eq,
            payment_type='token',
            payment_choice='online',
            payment_amount=Decimal('25000.00'),
            status='enrolled',
        )
        sf_eq = StudentFee.objects.create(
            student=student,
            fee_structure=fs_eq,
            total_amount=Decimal('50000.00'),
        )
        p1 = Payment.objects.create(
            student=student,
            admission=adm_eq,
            student_fee=sf_eq,
            amount=Decimal('25000.00'),
            payment_mode='online',
            transaction_ref='TXN-EQ-1',
            status='verified',
            payment_date=timezone.now().date() - timedelta(days=1),
        )
        p2 = Payment.objects.create(
            student=student,
            admission=adm_eq,
            student_fee=sf_eq,
            amount=Decimal('25000.00'),
            payment_mode='cash',
            transaction_ref='TXN-EQ-2',
            status='approved',
            payment_date=timezone.now().date(),
        )
        self.assertEqual(resolve_receipt_payment_type_and_installment(p1, admission=adm_eq)[0], 'token')
        self.assertEqual(resolve_receipt_payment_type_and_installment(p2, admission=adm_eq)[0], 'full')

        # 3) Multi-installment plan (4 installments): final 4th installment MUST remain 'installment'
        fs_inst = FeeStructure.objects.create(
            name='4 Installment Test',
            course=self.course,
            total_amount=Decimal('40000.00'),
            token_amount=Decimal('10000.00'),
            installment_months=[4],
            installment_charge_percent=Decimal('1.00'),
        )
        sf_inst = StudentFee.objects.create(
            student=student,
            fee_structure=fs_inst,
            total_amount=Decimal('40000.00'),
        )
        plan, items = create_installment_plan_from_fee_structure(sf_inst, installment_months=4, created_by=self.super_admin)
        self.assertEqual(len(items), 4)
        for idx, item in enumerate(items, start=1):
            ip = Payment.objects.create(
                student=student,
                student_fee=sf_inst,
                installment_item=item,
                amount=item.amount,
                payment_mode='online',
                transaction_ref=f'TXN-4INST-{idx}',
                status='verified',
                payment_date=timezone.now().date() + timedelta(days=idx),
            )
            pt_i, info_i = resolve_receipt_payment_type_and_installment(ip, admission=admission)
            self.assertEqual(pt_i, 'installment')
            self.assertEqual(info_i['installment_number'], idx)
            self.assertEqual(info_i['total_installments'], 4)


