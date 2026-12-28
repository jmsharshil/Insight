import hashlib
import hmac
import json
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from auth_user.models import User
from batches.models import Batch, Course
from fees.models import BankAccount, FeeStructure, Payment, StudentFee
from fees.razorpay_service import (
    cancel_payment_link,
    create_payment_link,
    create_refund,
    fetch_payment_link,
    process_payment_link_paid_event,
    verify_webhook_signature,
)
from fees.utils import select_razorpay_bank_account
from onboarding.models import Admission
from students.models import Student


FOUR_ACCOUNTS = {
    'acc1': {'key_id': 'rzp_test_key_1', 'key_secret': 'rzp_test_sec_1', 'webhook_secret': ''},
    'acc2': {'key_id': 'rzp_test_key_2', 'key_secret': 'rzp_test_sec_2', 'webhook_secret': ''},
    'acc3': {'key_id': 'rzp_test_key_3', 'key_secret': 'rzp_test_sec_3', 'webhook_secret': ''},
    'acc4': {'key_id': 'rzp_test_key_4', 'key_secret': 'rzp_test_sec_4', 'webhook_secret': ''},
}


@override_settings(
    RAZORPAY_KEY_ID='rzp_test_key_1',
    RAZORPAY_KEY_SECRET='rzp_test_sec_1',
    RAZORPAY_WEBHOOK_SECRET='shared_wh_secret_123',
    RAZORPAY_WEBHOOK_SECRETS=[],
    RAZORPAY_ACCOUNTS=FOUR_ACCOUNTS,
)
class RazorpayMultiAccountRotationTests(TestCase):
    def setUp(self):
        self.banks = []
        for idx in range(1, 5):
            self.banks.append(
                BankAccount.objects.create(
                    name=f'Account {idx}',
                    bank_name=f'Bank {idx}',
                    account_number=f'990000000{idx}',
                    ifsc_code=f'TEST000000{idx}',
                    razorpay_account_key=f'acc{idx}',
                    is_active=True,
                    has_limit=True,
                    max_payment_amount=Decimal('10000.00'),
                )
            )
        self.course = Course.objects.create(name='CS Executive Multi', code='CSEMULTI')
        self.batch = Batch.objects.create(
            name='Dec 2026 Multi',
            course=self.course,
            start_date=date(2026, 7, 1),
            end_date=date(2026, 12, 31),
        )
        self.fee_structure = FeeStructure.objects.create(
            name='CS Executive Multi Test',
            course=self.course,
            batch=self.batch,
            total_amount=Decimal('20000.00'),
            token_amount=Decimal('5000.00'),
            institute_fees_all_modules=Decimal('20000.00'),
        )

    def _create_student_and_fee(self, email='sf.multi@example.com', username='sf_multi_student', bank=None):
        user = User.objects.create_user(
            username=username,
            email=email,
            password='Password@123',
            role='student',
            is_active=True,
        )
        admission = Admission.objects.create(
            first_name='Meera',
            surname='Patel',
            email=email,
            phone_student='9876543212',
            course='cs_executive',
            group_module='all',
            batch_attempt='dec',
            attempt_year=2026,
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='online',
            bank_account=bank or self.banks[0],
            status='enrolled',
        )
        student = Student.objects.create(
            user=user,
            admission=admission,
            batch=self.batch,
            first_name='Meera',
            surname='Patel',
            father_name='Raj',
            mother_name='Rita',
            dob=date(2002, 5, 10),
            category='general',
            email=email,
            phone_student='9876543212',
            phone_father='9876543213',
            street='123 Main St',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cs_executive',
            group_module='all',
            batch_attempt='dec',
            qualification='12th',
            location='Ahmedabad',
        )
        sf = StudentFee.objects.create(
            student=student,
            fee_structure=self.fee_structure,
            total_amount=Decimal('20000.00'),
            amount_paid=Decimal('5000.00'),
            status='partial',
        )
        return user, admission, student, sf

    def test_single_shared_webhook_secret_verifies_all_accounts(self):
        body = json.dumps({'event': 'payment_link.paid', 'account_id': 'acc_any_123'}).encode('utf-8')
        valid_sig = hmac.new(b'shared_wh_secret_123', body, hashlib.sha256).hexdigest()
        self.assertTrue(verify_webhook_signature(body, valid_sig))
        self.assertFalse(verify_webhook_signature(body, 'invalid_signature'))

    @patch('fees.razorpay_service.http_requests.post')
    def test_create_payment_link_uses_selected_account_credentials_and_attaches_notes(self, mock_post):
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {'id': 'plink_acc3_001', 'short_url': 'https://rzp.io/l/acc3'}
        mock_post.return_value = mock_resp

        res = create_payment_link(
            amount=5000,
            reference_id='ADM_101_1700000000',
            customer_name='Test Student',
            customer_email='student@example.com',
            customer_contact='9876543210',
            notes={'bank_account_id': str(self.banks[2].id)},
            account_key='acc3',
        )

        self.assertTrue(res['success'])
        self.assertEqual(res['account_key'], 'acc3')
        auth_used = mock_post.call_args.kwargs['auth']
        self.assertEqual(auth_used.username, 'rzp_test_key_3')
        self.assertEqual(auth_used.password, 'rzp_test_sec_3')
        sent_notes = mock_post.call_args.kwargs['json']['notes']
        self.assertEqual(sent_notes['razorpay_account_key'], 'acc3')
        self.assertEqual(sent_notes['bank_account_id'], str(self.banks[2].id))

    def test_rotation_skips_blocked_accounts_and_auto_resets_when_all_four_hit_limit(self):
        # Exhaust Account 1 completely -> should be blocked
        self.banks[0].credited_amount = Decimal('10000.00')
        self.banks[0].total_credited_amount = Decimal('10000.00')
        self.banks[0].save()
        self.banks[0].refresh_from_db()
        self.assertTrue(self.banks[0].is_limit_reached)

        for _ in range(15):
            bank, key = select_razorpay_bank_account(Decimal('5000.00'))
            self.assertIsNotNone(bank)
            self.assertNotEqual(bank.id, self.banks[0].id)
            self.assertIn(key, {'acc2', 'acc3', 'acc4'})

        # Exhaust remaining 3 accounts as well (all 4 at limit)
        for bank in self.banks[1:]:
            bank.credited_amount = Decimal('10000.00')
            bank.total_credited_amount = Decimal('10000.00')
            bank.save()

        # Next selection should auto-reset all 4 accounts for a new cycle
        chosen_bank, chosen_key = select_razorpay_bank_account(Decimal('5000.00'))
        self.assertIsNotNone(chosen_bank)
        self.assertIn(chosen_key, {'acc1', 'acc2', 'acc3', 'acc4'})

        for bank in self.banks:
            bank.refresh_from_db()
            self.assertEqual(bank.credited_amount, Decimal('0.00'))
            self.assertEqual(bank.remaining_capacity, Decimal('10000.00'))
            self.assertEqual(bank.total_credited_amount, Decimal('10000.00'))
            self.assertFalse(bank.is_limit_reached)
            self.assertIsNotNone(bank.last_reset_at)

    def test_rotation_auto_resets_when_all_four_have_smaller_remaining_capacity_than_payment(self):
        # All 4 accounts have ₹8,000 credited (₹2,000 remaining), but new payment is ₹5,000
        for bank in self.banks:
            bank.credited_amount = Decimal('8000.00')
            bank.total_credited_amount = Decimal('8000.00')
            bank.save()

        chosen_bank, chosen_key = select_razorpay_bank_account(Decimal('5000.00'))
        self.assertIsNotNone(chosen_bank)
        self.assertIn(chosen_key, {'acc1', 'acc2', 'acc3', 'acc4'})

        for bank in self.banks:
            bank.refresh_from_db()
            self.assertEqual(bank.credited_amount, Decimal('0.00'))
            self.assertEqual(bank.remaining_capacity, Decimal('10000.00'))
            self.assertEqual(bank.total_credited_amount, Decimal('8000.00'))

    def test_onboarding_setup_picks_open_account_and_passes_account_key(self):
        from onboarding.views import _setup_payment_bank_and_notify

        # Block acc1, acc2, acc4 -> only acc3 is open
        for bank in (self.banks[0], self.banks[1], self.banks[3]):
            bank.credited_amount = Decimal('10000.00')
            bank.total_credited_amount = Decimal('10000.00')
            bank.save()

        admission = Admission.objects.create(
            first_name='Kabir',
            surname='Mehta',
            email='kabir.multi@example.com',
            phone_student='9876543219',
            course='cs_executive',
            group_module='all',
            batch_attempt='dec',
            attempt_year=2026,
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='online',
            status='form_pending',
        )

        with (
            patch(
                'fees.razorpay_service.create_payment_link',
                return_value={'success': True, 'data': {'short_url': 'https://rzp.io/l/acc3_adm', 'id': 'plink_acc3_adm'}},
            ) as mock_create,
            patch('core.sender.send_email'),
            patch('chat.notifications.send_whatsapp_with_fallback'),
        ):
            _setup_payment_bank_and_notify(admission)

        admission.refresh_from_db()
        self.assertEqual(admission.bank_account_id, self.banks[2].id)
        self.assertEqual(mock_create.call_args.kwargs['account_key'], 'acc3')
        self.assertEqual(mock_create.call_args.kwargs['notes']['bank_account_id'], str(self.banks[2].id))
        self.assertEqual(mock_create.call_args.kwargs['notes']['razorpay_account_key'], 'acc3')

    def test_fees_generate_link_endpoint_picks_open_account_and_passes_account_key(self):
        # Block acc1, acc3, acc4 -> only acc2 is open
        for bank in (self.banks[0], self.banks[2], self.banks[3]):
            bank.credited_amount = Decimal('10000.00')
            bank.total_credited_amount = Decimal('10000.00')
            bank.save()

        _, _, _, sf = self._create_student_and_fee(
            email='gen.multi@example.com',
            username='gen_multi_student',
            bank=self.banks[0],
        )
        admin_user = User.objects.create_user(
            username='fee_gen_admin',
            email='fee.gen.admin@example.com',
            password='Password@123',
            role='super_admin',
            is_staff=True,
            is_superuser=True,
        )
        client = APIClient()
        client.force_authenticate(user=admin_user)

        with (
            patch(
                'fees.views.create_payment_link',
                return_value={'success': True, 'data': {'short_url': 'https://rzp.io/l/acc2_sf', 'id': 'plink_acc2_sf', 'status': 'created'}},
            ) as mock_create,
            patch('chat.notifications.send_whatsapp_with_fallback'),
        ):
            res = client.post(
                '/api/v1/razorpay/generate-link/',
                {'student_fee_id': str(sf.id), 'amount': 5000},
                format='json',
            )

        self.assertEqual(res.status_code, 201)
        self.assertEqual(mock_create.call_args.kwargs['account_key'], 'acc2')
        self.assertEqual(mock_create.call_args.kwargs['notes']['bank_account_id'], str(self.banks[1].id))
        self.assertEqual(mock_create.call_args.kwargs['notes']['razorpay_account_key'], 'acc2')

    def test_webhook_for_admission_credits_bank_limit_blocks_full_and_auto_resets_cycle(self):
        # Pre-fill banks 1, 2, 3 to full limit so only bank 4 (acc4) is left
        for bank in self.banks[:3]:
            bank.credited_amount = Decimal('10000.00')
            bank.total_credited_amount = Decimal('10000.00')
            bank.save()

        admission = Admission.objects.create(
            first_name='Aarav',
            surname='Shah',
            email='aarav.multi@example.com',
            phone_student='9876543211',
            course='cs_executive',
            group_module='all',
            batch_attempt='dec',
            attempt_year=2026,
            fee_structure=self.fee_structure,
            payment_type='token',
            payment_choice='online',
            payment_amount=Decimal('10000.00'),
            bank_account=self.banks[3],
            status='payment_pending',
        )

        payload = {
            'event': 'payment_link.paid',
            'payload': {
                'payment_link': {
                    'entity': {
                        'id': 'plink_adm_acc4',
                        'reference_id': f'ADM_{admission.id}_1700000001',
                        'amount_paid': 1000000,
                        'notes': {
                            'admission_id': str(admission.id),
                            'bank_account_id': str(self.banks[3].id),
                            'razorpay_account_key': 'acc4',
                        },
                    }
                },
                'payment': {
                    'entity': {
                        'id': 'pay_adm_acc4_001',
                        'amount': 1000000,
                    }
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
            res = process_payment_link_paid_event(payload, async_dispatch=False)
            # Duplicate retry must NOT double-credit bank
            dup_res = process_payment_link_paid_event(payload, async_dispatch=False)

        self.assertTrue(res['success'])
        self.assertTrue(dup_res['success'])
        # Direct multi-account payment must NOT trigger legacy Route transfer
        mock_transfer.assert_not_called()

        payment = Payment.objects.get(transaction_ref='pay_adm_acc4_001')
        self.assertEqual(payment.deposit_bank_account_id, self.banks[3].id)

        # Because bank 4 hit ₹10,000 and banks 1-3 were already at ₹10,000, cycle auto-reset fired!
        for bank in self.banks:
            bank.refresh_from_db()
            self.assertEqual(bank.credited_amount, Decimal('0.00'))
            self.assertEqual(bank.remaining_capacity, Decimal('10000.00'))
            self.assertEqual(bank.total_credited_amount, Decimal('10000.00'))
            self.assertFalse(bank.is_limit_reached)

    def test_webhook_for_student_fee_credits_bank_limit_without_double_counting(self):
        _, _, student, sf = self._create_student_and_fee(
            email='sf.multi@example.com',
            username='sf_multi_student',
            bank=self.banks[0],  # Admission was on Bank 1
        )

        # Remaining fee payment link was generated on Bank 3 (acc3) for ₹6,000
        payload = {
            'event': 'payment_link.paid',
            'payload': {
                'payment_link': {
                    'entity': {
                        'id': 'plink_sf_acc3',
                        'reference_id': f'SF_1700000002_{sf.id.hex[:16]}',
                        'amount_paid': 600000,
                        'notes': {
                            'student_fee_id': str(sf.id),
                            'student_id': str(student.id),
                            'bank_account_id': str(self.banks[2].id),
                            'razorpay_account_key': 'acc3',
                        },
                    }
                },
                'payment': {
                    'entity': {
                        'id': 'pay_sf_acc3_001',
                        'amount': 600000,
                    }
                },
            },
        }

        with (
            patch('fees.services.send_payment_receipt'),
            patch('fees.razorpay_service.transfer_payment_to_linked_account') as mock_transfer,
        ):
            res = process_payment_link_paid_event(payload, async_dispatch=False)

        self.assertTrue(res['success'])
        self.assertEqual(res['processed'], 'SF')
        mock_transfer.assert_not_called()

        # Bank 3 received ₹6,000 -> ₹4,000 remaining; Bank 1 untouched (no cross-bank leakage!)
        self.banks[2].refresh_from_db()
        self.banks[0].refresh_from_db()
        self.assertEqual(self.banks[2].credited_amount, Decimal('6000.00'))
        self.assertEqual(self.banks[2].remaining_capacity, Decimal('4000.00'))
        self.assertTrue(self.banks[2].is_under_threshold(Decimal('4000.00')))
        self.assertFalse(self.banks[2].is_under_threshold(Decimal('4001.00')))
        self.assertEqual(self.banks[0].credited_amount, Decimal('0.00'))
        self.assertTrue(self.banks[0].is_under_threshold(Decimal('10000.00')))

    @patch('fees.razorpay_service.http_requests.get')
    @patch('fees.razorpay_service.http_requests.post')
    def test_fetch_cancel_and_refund_fall_back_across_configured_accounts(self, mock_post, mock_get):
        # Simulate link living on acc2: first candidate returns 404, second candidate (acc2) returns 200
        resp_404 = MagicMock(status_code=404, text='{"error": "not found"}')
        resp_404.json.return_value = {'error': 'not found'}
        resp_200 = MagicMock(status_code=200)
        resp_200.json.return_value = {
            'id': 'plink_on_acc2',
            'reference_id': 'ADM_99',
            'short_url': 'https://rzp.io/l/acc2',
            'amount': 500000,
            'amount_paid': 0,
            'status': 'created',
            'payments': [],
        }

        def _get_side_effect(url, auth=None, timeout=15):
            if auth and auth.username == 'rzp_test_key_2':
                return resp_200
            return resp_404

        mock_get.side_effect = _get_side_effect
        res = fetch_payment_link('plink_on_acc2')
        self.assertTrue(res['success'])
        self.assertEqual(res['account_key'], 'acc2')

        # Cancel & refund should similarly locate acc4
        resp_cancel_200 = MagicMock(status_code=200)
        resp_cancel_200.json.return_value = {'id': 'plink_on_acc4', 'status': 'cancelled'}
        resp_refund_200 = MagicMock(status_code=200)
        resp_refund_200.json.return_value = {'id': 'rfnd_acc4', 'status': 'processed'}

        def _post_side_effect(url, auth=None, json=None, timeout=15):
            if auth and auth.username == 'rzp_test_key_4':
                return resp_refund_200 if '/refund' in url else resp_cancel_200
            return resp_404

        mock_post.side_effect = _post_side_effect
        cancel_res = cancel_payment_link('plink_on_acc4')
        self.assertTrue(cancel_res['success'])
        self.assertEqual(cancel_res['account_key'], 'acc4')

        refund_res = create_refund(payment_id='pay_on_acc4', amount=1000, reason='Test')
        self.assertTrue(refund_res['success'])
        self.assertEqual(refund_res['account_key'], 'acc4')

    def test_bank_account_api_exposes_and_updates_razorpay_account_key(self):
        admin_user = User.objects.create_user(
            username='bank_admin',
            email='bank.admin@example.com',
            password='Password@123',
            role='super_admin',
            is_staff=True,
            is_superuser=True,
        )
        client = APIClient()
        client.force_authenticate(user=admin_user)

        res = client.patch(
            f'/api/v1/bank-accounts/{self.banks[0].id}/',
            {'razorpay_account_key': 'acc1'},
            format='json',
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['data']['razorpay_account_key'], 'acc1')
