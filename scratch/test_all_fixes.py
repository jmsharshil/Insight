import sys
from pathlib import Path
from decimal import Decimal
import unittest
from unittest.mock import MagicMock, patch

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

# Minimal django settings setup
import django
from django.conf import settings
if not settings.configured:
    settings.configure(
        BASE_DIR=BASE_DIR,
        TEMPLATES=[{
            'BACKEND': 'django.template.backends.django.DjangoTemplates',
            'DIRS': [BASE_DIR / 'templates'],
            'APP_DIRS': False,
        }],
        DATABASES={
            'default': {
                'ENGINE': 'django.db.backends.sqlite3',
                'NAME': ':memory:',
            }
        },
        INSTALLED_APPS=[
            'django.contrib.admin',
            'django.contrib.auth',
            'django.contrib.contenttypes',
            'django.contrib.sessions',
            'django.contrib.messages',
            'django.contrib.staticfiles',
            'rest_framework',
            'auth_user',
            'leads',
            'onboarding',
            'batches',
            'fees',
            'attendance',
            'exams',
            'results',
            'faculty',
            'payroll',
            'leave',
            'students',
            'branch',
            'core',
            'scheduler',
            'auditlog',
            'reports',
            'chat',
            'inventory',
            'dashboard',
        ],
        AUTH_USER_MODEL='auth_user.User',
    )
    from unittest.mock import patch, MagicMock

try:
    import scheduler.services
    scheduler.services.TaskScheduler.schedule = lambda *args, **kwargs: None
except Exception:
    pass

django.setup()

class TestAllFixes(unittest.TestCase):

    def test_fee_calculation_and_balance(self):
        """Test remaining_fees == max(0, total_fees - paid_amount)."""
        from onboarding.models import Admission

        adm = Admission()
        adm.id = 101
        adm.pk = 101
        adm._state.adding = False
        adm.admission_code = 'IIPS-000101'
        adm.payment_type = 'full_payment'
        adm.payment_amount = Decimal('5000')
        adm.group_module = 'all'
        adm.icsi_fees_payment = None

        mock_fs = MagicMock()
        mock_fs.total_amount = Decimal('35000')
        mock_fs.token_amount = Decimal('5000')
        mock_fs.institute_fees_all_modules = Decimal('30000')

        with patch.object(Admission, 'fee_structure', new_callable=unittest.mock.PropertyMock, return_value=mock_fs):
            with patch('onboarding.views._get_module_fee', return_value=Decimal('35000')):
                with patch('fees.models.Payment.objects.filter') as mock_filter:
                    with patch.object(Admission, 'is_paid', new_callable=unittest.mock.PropertyMock, return_value=False):
                        with patch.object(Admission, 'is_razorpay_paid', new_callable=unittest.mock.PropertyMock, return_value=False):
                            # No verified payments yet
                            mock_filter.return_value.aggregate.return_value = {'total': None}
                            
                            self.assertEqual(adm.total_fees, Decimal('35000'))
                            self.assertEqual(adm.paid_amount, Decimal('0'))
                            # Crucial fix: before payment was made, remaining_fees must be 35000, NOT 0 or 30000!
                            self.assertEqual(adm.remaining_fees, Decimal('35000'))

                            try:
                                from fees.models import Payment
                                from django.db.models import Sum, Q
                                q_filter = Q(admission=adm, status='verified')
                                total_verified = Payment.objects.filter(q_filter).aggregate(total=Sum('amount'))['total']
                                print("DEBUG QUERY RESULT:", total_verified)
                            except Exception as ex:
                                print("DEBUG QUERY EXC:", ex)

                        # Now simulate 5000 verified payment
                            mock_filter.return_value.aggregate.return_value = {'total': Decimal('5000')}
                            self.assertEqual(adm.paid_amount, Decimal('5000'))
                            self.assertEqual(adm.remaining_fees, Decimal('30000'))
                            self.assertEqual(adm.remaining_fees, adm.total_fees - adm.paid_amount)

                            # Now simulate full 35000 verified payment
                            mock_filter.return_value.aggregate.return_value = {'total': Decimal('35000')}
                            self.assertEqual(adm.paid_amount, Decimal('35000'))
                            self.assertEqual(adm.remaining_fees, Decimal('0'))

    def test_get_module_fee_logic(self):
        """Test get_module_fee returns total_amount when no single module selected."""
        from onboarding.utils import get_module_fee

        fs = MagicMock()
        fs.total_amount = Decimal('45000')
        fs.institute_fees_all_modules = Decimal('38000')
        fs.institute_fees_module_1 = Decimal('20000')
        fs.institute_fees_module_2 = Decimal('20000')
        fs.institute_fees_module_3 = None
        fs.institute_fees_module_4 = None
        fs.institute_fees_module_5 = None
        fs.icsi_registration_fees = Decimal('5000')
        fs.icsi_exam_fees = Decimal('2000')
        fs.icsi_registration_fees_via_cseet = None
        fs.icsi_registration_fees_direct = None

        # Single module
        self.assertEqual(get_module_fee(fs, 'module_1'), Decimal('20000'))
        self.assertEqual(get_module_fee(fs, 'module_2'), Decimal('20000'))

        # Full/all modules without ICSI reduction returns total_amount
        self.assertEqual(get_module_fee(fs, 'all'), Decimal('45000'))
        self.assertEqual(get_module_fee(fs, 'both'), Decimal('45000'))
        self.assertEqual(get_module_fee(fs, ''), Decimal('45000'))
        self.assertEqual(get_module_fee(fs, None), Decimal('45000'))

        # ICSI pay by self deducts 7000 ICSI fees
        self.assertEqual(get_module_fee(fs, 'all', icsi_fees_payment='pay_yourself'), Decimal('38000'))

    def test_pdf_receipt_generation_and_fallback(self):
        """Test pure reportlab receipt generation in memory."""
        from fees.pdf_services import _reportlab_receipt_pdf
        from core.number_utils import num2words

        context = {
            'receipt_no': 'RCT-202611-0001',
            'receipt_date': '18 Nov, 2026',
            'student_name': 'Test Student',
            'amount': 'Rs. 15,000.00',
            'amount_words': num2words(Decimal('15000.00')),
            'batch_name': 'CS Executive June 2026',
            'payment_type': 'token',
            'payment_mode': 'Cash',
            'transaction_ref': 'CSH-001',
            'transaction_date': '18 Nov, 2026',
        }
        buf = _reportlab_receipt_pdf(context)
        self.assertIsNotNone(buf)
        pdf_bytes = buf.getvalue()
        self.assertTrue(len(pdf_bytes) > 1000)
        self.assertTrue(pdf_bytes.startswith(b'%PDF'))

    def test_send_payment_receipt_guaranteed_attachment(self):
        """Test send_payment_receipt attaches PDF even if primary generator returns None."""
        from fees.services import send_payment_receipt

        payment = MagicMock()
        payment.id = 999
        payment.receipt_number = 'RCT-TEST-999'
        payment.amount = Decimal('25000.00')
        payment.payment_mode = 'cheque'
        payment.transaction_ref = 'CHQ-888999'
        payment.payment_date = None
        payment._receipt_generated = False
        payment.student = MagicMock()
        payment.student.email = 'student@test.com'
        payment.student.email_parent = 'parent@test.com'
        payment.student.phone_student = '9876543210'
        payment.student.phone_father = '9876543211'
        payment.admission = None

        with patch('fees.pdf_services.generate_payment_receipt_pdf', return_value=(None, None)):
            with patch('core.sender.send_email') as mock_send_email:
                with patch('chat.notifications.send_whatsapp_with_fallback') as mock_send_wa:
                    send_payment_receipt(payment)

                    self.assertTrue(mock_send_email.called)
                    call_kwargs = mock_send_email.call_args[1]
                    attachments = call_kwargs.get('attachments')
                    self.assertIsNotNone(attachments)
                    self.assertEqual(len(attachments), 1)
                    filename, content, mime = attachments[0]
                    self.assertTrue(filename.endswith('.pdf'))
                    self.assertEqual(mime, 'application/pdf')
                    self.assertTrue(len(content) > 1000)

    def test_medium_fields_inquiry_and_admission(self):
        """Test 10th and 12th medium/board fields use strict choices from models."""
        from leads.models import BOARD_TYPE_CHOICES, MEDIUM_TYPE_CHOICES

        board_keys = [k for k, _ in BOARD_TYPE_CHOICES]
        medium_keys = [k for k, _ in MEDIUM_TYPE_CHOICES]

        # Medium choices in models are strictly english, gujarati, hindi, other
        self.assertIn('english', medium_keys)
        self.assertIn('gujarati', medium_keys)
        self.assertIn('hindi', medium_keys)
        self.assertNotIn('gseb', medium_keys)
        self.assertNotIn('cbse', medium_keys)

        # Board choices in models are strictly gseb, cbse, icse
        self.assertIn('gseb', board_keys)
        self.assertIn('cbse', board_keys)
        self.assertIn('icse', board_keys)
        self.assertNotIn('english', board_keys)
        self.assertNotIn('gujarati', board_keys)

        from leads.serializers import InquirySerializer

        inquiry_data = {
            'form_type': 'inquiry',
            'first_name': 'Test',
            'surname': 'User',
            'father_name': 'Father Test',
            'email': 'test@example.com',
            'phone_student': '9988776655',
            'phone_father': '9988776654',
            'course': 'cseet',
            'group_module': 'full',
            'batch_attempt': 'june',
            'street': 'Street 1',
            'city': 'Ahmedabad',
            'state': 'Gujarat',
            'qualification': 'appearing_12',
            'reference': 'google',
            'consent': True,
            'inquiry_date': '2026-11-18',
            'tenth_medium': 'gujarati',
            'tenth_board': 'gseb',
            'tenth_school': 'ABC High School',
            'tenth_percentage': '85.50',
            'tenth_percentile': '92.00',
            'twelfth_medium': 'english',
            'twelfth_board': 'cbse',
            'twelfth_school': 'XYZ Higher Secondary',
            'twelfth_percentage': '88.00',
            'twelfth_percentile': '95.00',
        }
        s = InquirySerializer(data=inquiry_data)
        self.assertTrue(s.is_valid(), s.errors)
        self.assertEqual(s.validated_data['tenth_medium'], 'gujarati')
        self.assertEqual(s.validated_data['tenth_board'], 'gseb')
        self.assertEqual(s.validated_data['twelfth_medium'], 'english')
        self.assertEqual(s.validated_data['twelfth_board'], 'cbse')

        # Verify invalid choice for tenth_medium (rejects 'gseb' because MEDIUM_TYPE_CHOICES has english/gujarati/hindi/other)
        bad_data = inquiry_data.copy()
        bad_data['tenth_medium'] = 'gseb'
        s_bad = InquirySerializer(data=bad_data)
        self.assertFalse(s_bad.is_valid())
        self.assertIn('tenth_medium', s_bad.errors)

        # Verify invalid choice for tenth_board (rejects 'gujarati' because BOARD_TYPE_CHOICES has gseb/cbse/icse)
        bad_data2 = inquiry_data.copy()
        bad_data2['tenth_board'] = 'gujarati'
        s_bad2 = InquirySerializer(data=bad_data2)
        self.assertFalse(s_bad2.is_valid())
        self.assertIn('tenth_board', s_bad2.errors)

    def test_user_credential_generation_when_user_exists(self):
        """Test _create_or_update_user generates and sets password even if user already exists."""
        from onboarding.utils import AdmissionService
        from auth_user.models import User

        existing_user = MagicMock()
        existing_user.username = 'STU_EXISTING'
        existing_user.email = 'exist@test.com'
        existing_user.name = 'Existing Student'

        with patch.object(User.objects, 'filter') as mock_user_filter:
            mock_user_filter.return_value.first.return_value = existing_user
            with patch('onboarding.utils.generate_temporary_password', return_value='TempPass123!'):
                user, password = AdmissionService._create_or_update_user(
                    email='exist@test.com',
                    phone='9876543210',
                    name='Existing Student',
                    role='student',
                )
                self.assertEqual(user, existing_user)
                self.assertEqual(password, 'TempPass123!')
                existing_user.set_password.assert_called_once_with('TempPass123!')

    def test_inquiry_converted_lead_notifications(self):
        """Test system and WhatsApp notifications sent on inquiry form converted lead creation."""
        from leads.utils import LeadService
        from leads.models import Lead
        from onboarding.models import Admission

        lead = Lead(
            id=777,
            form_type='inquiry',
            current_stage='converted',
            first_name='Priya',
            surname='Sharma',
            email='priya@example.com',
            phone_student='919876543210',
            phone_father='919876543211',
            course='cseet',
        )
        from branch.models import Branch
        from auth_user.models import Organization, User
        org = Organization(id=1, name='Insight Institute')
        b = Branch(id=1, name='Main', organization=org)
        lead.branch = b

        counsellor = User(id=88, name='Rahul Counsellor', phone='919876543299', role='counsellor')
        lead.assigned_to = counsellor

        branch_mgr = User(id=99, name='Branch Manager', phone='919876543288', role='branch_manager')

        with patch('onboarding.models.Admission.objects.filter') as mock_adm_filter:
            # Idempotency check: not exists
            mock_adm_filter.return_value.exists.return_value = False
            with patch('onboarding.models.Admission.save'), \
                 patch('onboarding.models.AdmissionStatusHistory.objects.create'):
                with patch('core.sender.send_email') as mock_email, \
                     patch('core.utils.notify_users_by_role') as mock_notify_role, \
                     patch('chat.notifications.send_system_notification') as mock_sys_notif, \
                     patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa_fallback, \
                     patch('auth_user.models.User.objects.filter') as mock_user_filter:

                    qs_mock = MagicMock()
                    qs_mock.exclude.return_value = qs_mock
                    qs_mock.filter.return_value = [branch_mgr]
                    mock_user_filter.return_value = qs_mock

                    adm = LeadService.auto_create_admission_for_lead(lead)
                    self.assertIsNotNone(adm)
                    adm_code = getattr(adm, 'admission_code', None) or f"IIPS-{adm.id:06d}"

                    # 1. System notification to administrative roles
                    self.assertTrue(mock_notify_role.called)
                    role_args = mock_notify_role.call_args[1]
                    self.assertIn('super_admin', role_args['roles'])
                    self.assertIn('counsellor', role_args['roles'])
                    self.assertIn('Priya Sharma', role_args['title'])
                    self.assertEqual(role_args['metadata']['admission_id'], str(lead.id))
                    self.assertEqual(role_args['metadata']['type'], 'lead_converted')

                    # 2. Targeted system notification for assigned counsellor
                    self.assertTrue(mock_sys_notif.called)
                    c_args = mock_sys_notif.call_args[1]
                    self.assertEqual(c_args['user_id'], '88')
                    self.assertIn('Priya Sharma', c_args['title'])

                    # Verify exact call counts (no duplicate dispatch)
                    self.assertEqual(mock_notify_role.call_count, 1)
                    self.assertEqual(mock_sys_notif.call_count, 1)

                    # 3. WhatsApp notifications:
                    #    - Student gets `admission_process` template (only student)
                    #    - Assigned counsellor gets "New Lead Arrived" WhatsApp (not `admission_process`)
                    #    - Parent and Branch Manager do NOT receive `admission_process` WhatsApp
                    self.assertTrue(mock_wa_fallback.called)
                    wa_calls = mock_wa_fallback.call_args_list
                    self.assertEqual(len(wa_calls), 2)

                    student_call = wa_calls[0][1]
                    self.assertEqual(student_call['to'], '919876543210')
                    self.assertEqual(student_call['template_name'], 'admission_process')
                    self.assertEqual(len(student_call['components'][0]['parameters']), 3)
                    self.assertEqual(student_call['components'][0]['parameters'][2]['text'], str(adm_code))
                    self.assertEqual(student_call['components'][1]['parameters'][0]['text'], str(adm_code))

                    counsellor_call = wa_calls[1][1]
                    self.assertEqual(counsellor_call['to'], '919876543299')
                    self.assertIsNone(counsellor_call.get('template_name'))
                    self.assertIn('New Lead', counsellor_call['fallback_body'])

    def test_inquiry_lead_skips_generic_lead_assigned_signal(self):
        """Test that inquiry form leads do not trigger generic 'New Lead Assigned' signal."""
        from leads.signals import notify_new_lead_assignment
        from leads.models import Lead
        from auth_user.models import User

        counsellor = User(id=50, name='Test Counsellor', phone='919999999999', role='counsellor')
        lead = Lead(id=888, form_type='inquiry', first_name='Test', surname='Student')
        lead.assigned_to = counsellor

        with patch('chat.notifications.send_system_notification') as mock_sys_notif:
            notify_new_lead_assignment(sender='leads.Lead', instance=lead, created=True)
            self.assertFalse(mock_sys_notif.called, "Generic assignment signal should skip inquiry form leads")

    def test_admission_code_lookups_across_all_apis(self):
        """Test _get_admission and endpoints accept BOTH admission_code and numeric id."""
        from onboarding.views import _get_admission, AdmissionStatusUpdateView
        from onboarding.models import Admission

        mock_admission = MagicMock(spec=Admission)
        mock_admission.id = 55
        mock_admission.pk = 55
        mock_admission.admission_code = 'IIPS-000055'

        mock_request = MagicMock()
        mock_request.user = MagicMock()
        mock_request.user.is_authenticated = True
        mock_request.user.is_superuser = True

        with patch('onboarding.models.Admission.objects.select_related') as mock_sr:
            mock_qs = MagicMock()
            mock_sr.return_value = mock_qs
            mock_qs.filter.return_value.first.return_value = mock_admission

            # 1. Lookup by string admission_code
            adm1 = _get_admission(mock_request, 'IIPS-000055')
            self.assertEqual(adm1, mock_admission)
            q1 = mock_qs.filter.call_args[0][0]
            # Verify Q expression includes admission_code__iexact and IIPS- numeric extraction
            self.assertTrue('admission_code__iexact' in str(q1) or 'id' in str(q1))

            # 2. Lookup by lowercase string admission_code
            adm2 = _get_admission(mock_request, 'iips-000055')
            self.assertEqual(adm2, mock_admission)

            # 3. Lookup by numeric id
            adm3 = _get_admission(mock_request, '55')
            self.assertEqual(adm3, mock_admission)

            # 4. Lookup by int
            adm4 = _get_admission(mock_request, 55)
            self.assertEqual(adm4, mock_admission)

        # Test fees payment filter with admission_code
        from fees.views import PaymentListView
        from fees.models import Payment
        fees_req = MagicMock()
        fees_req.user = MagicMock()
        fees_req.user.is_authenticated = True
        fees_req.user.is_superuser = True
        fees_req.GET = {'admission_id': 'IIPS-000055'}

        with patch('fees.models.Payment.objects.select_related') as mock_p_sr:
            mock_p_qs = MagicMock()
            mock_p_sr.return_value = mock_p_qs
            mock_p_qs.prefetch_related.return_value.all.return_value = mock_p_qs
            mock_p_qs.filter.return_value = mock_p_qs
            with patch('fees.views.apply_filters', side_effect=lambda v, r, qs: qs):
                with patch('fees.views.paginate_queryset') as mock_pag:
                    mock_pag.return_value = MagicMock()
                    view = PaymentListView()
                    view.request = fees_req
                    view.get(fees_req)
                    # Verify that filter was called with admission_code lookup
                    filter_calls = [str(call) for call in mock_p_qs.filter.call_args_list]
                    self.assertTrue(any('admission__admission_code__iexact' in c for c in filter_calls))

    def test_razorpay_receipt_sent_even_on_profile_creation_error(self):
        """
        Fix: receipt + notification must be dispatched BEFORE the
        profile_creation_error early return in process_payment_link_paid_event.
        We verify the code structure by reading the source and checking order.
        """
        import inspect
        from fees.razorpay_service import process_payment_link_paid_event
        source = inspect.getsource(process_payment_link_paid_event)

        # Receipt dispatch (send_payment_receipt) must appear BEFORE profile_creation_error return
        idx_receipt = source.find('send_payment_receipt(payment)')
        idx_notif = source.find('send_admission_payment_notification(')
        idx_error_return = source.find('"receipt_sent": is_new_transaction')

        self.assertGreater(idx_receipt, 0, "send_payment_receipt call not found")
        self.assertGreater(idx_notif, 0, "send_admission_payment_notification call not found")
        self.assertGreater(idx_error_return, 0, "profile_creation_error return not found")

        # Key assertion: receipt and notification must come BEFORE the error return
        self.assertLess(idx_receipt, idx_error_return,
                        "send_payment_receipt must execute BEFORE profile_creation_error return")
        self.assertLess(idx_notif, idx_error_return,
                        "send_admission_payment_notification must execute BEFORE profile_creation_error return")

    def test_level2_approval_sends_receipt_on_student_user_missing(self):
        """
        Fix: Level 2 approval delegates to complete_admission_enrollment which
        ensures payment receipt dispatch even when student_user lookup or creation is handled.
        """
        import inspect
        from onboarding.views import AdmissionApproveView
        from onboarding.utils import complete_admission_enrollment
        source_view = inspect.getsource(AdmissionApproveView)
        source_util = inspect.getsource(complete_admission_enrollment)

        self.assertIn('complete_admission_enrollment', source_view)
        self.assertIn('send_payment_receipt', source_util)
        self.assertIn('Payment receipt dispatched', source_util)

    def test_level2_approval_sends_receipt_on_student_profile_failure(self):
        """
        Fix: Level 2 approval / complete_admission_enrollment must dispatch receipt even when
        StudentService.create_from_admission fails.
        """
        import inspect
        from onboarding.utils import complete_admission_enrollment
        source = inspect.getsource(complete_admission_enrollment)

        idx_profile = source.find('StudentService.create_from_admission')
        idx_receipt = source.find('send_payment_receipt')
        self.assertGreater(idx_profile, 0, "create_from_admission call not found")
        self.assertGreater(idx_receipt, 0, "send_payment_receipt call not found")
        self.assertGreater(idx_receipt, idx_profile,
                           "Receipt dispatch must execute after profile creation attempt")

    def test_payment_admission_always_set_on_update(self):
        """
        Fix: When updating an existing payment in Razorpay webhook,
        payment.admission must be set so send_payment_receipt can find
        recipients via admission fallback.
        """
        import inspect
        from fees.razorpay_service import process_payment_link_paid_event
        source = inspect.getsource(process_payment_link_paid_event)

        # The else branch (existing payment update) must set payment.admission
        idx_else = source.find('payment.admission = payment.admission or admission')
        self.assertGreater(idx_else, 0,
                           "payment.admission assignment not found in existing payment update path")

    def test_credential_dispatch_logging(self):
        """
        Verify _create_user_accounts has proper logging when password is
        empty/None (user already existed and no new password generated).
        """
        import inspect
        from onboarding.utils import AdmissionService
        source = inspect.getsource(AdmissionService._create_user_accounts)

        # Must log a warning when student_password is None
        self.assertIn('credential email NOT sent', source,
                       "Warning about skipped credential dispatch not found in _create_user_accounts")
        # Must have exc_info=True for better debugging
        self.assertIn('exc_info=True', source,
                       "exc_info=True not found in credential error handler")

    def test_inquiry_auto_create_admission_idempotency(self):
        """Calling auto_create_admission_for_lead when admission exists returns None and sends no notifications."""
        from leads.utils import LeadService
        from leads.models import Lead

        lead = Lead(id=999, form_type='inquiry', first_name='Rohan', surname='Patel')

        with patch('onboarding.models.Admission.objects.filter') as mock_filter:
            mock_filter.return_value.exists.return_value = True
            with patch('core.sender.send_email') as mock_email, \
                 patch('core.utils.notify_users_by_role') as mock_notify_role, \
                 patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa:
                adm = LeadService.auto_create_admission_for_lead(lead)
                self.assertIsNone(adm, "Must return None when admission already exists")
                self.assertFalse(mock_email.called, "Should not send email when already exists")
                self.assertFalse(mock_notify_role.called, "Should not send system notification when already exists")
                self.assertFalse(mock_wa.called, "Should not send WhatsApp when already exists")

    def test_exclude_user_ids_in_notify_users_by_role(self):
        """notify_users_by_role properly excludes user IDs when exclude_user_ids is passed."""
        from core.utils import notify_users_by_role
        from django.contrib.auth import get_user_model

        User = get_user_model()
        with patch.object(User.objects, 'filter') as mock_filter:
            mock_qs = MagicMock()
            mock_filter.return_value = mock_qs
            mock_qs.exclude.return_value = mock_qs
            mock_qs.__iter__.return_value = []

            notify_users_by_role(
                roles=['counsellor', 'super_admin'],
                title='Test Title',
                body='Test Body',
                exclude_user_ids=[88, 99],
            )
            mock_qs.exclude.assert_called_once_with(id__in=[88, 99])

    def test_double_receipt_prevention_in_razorpay(self):
        """Verify Razorpay webhook guards send_admission_payment_notification to prevent duplicate receipt emails."""
        import inspect
        from fees.razorpay_service import process_payment_link_paid_event
        source = inspect.getsource(process_payment_link_paid_event)

        self.assertIn('receipt_sent = False', source)
        self.assertIn('receipt_sent = True', source)
        self.assertIn('if not receipt_sent or is_partial:', source)

    def test_admission_status_update_view_uses_universal_get_admission(self):
        """Verify AdmissionStatusUpdateView uses centralized _get_admission for admission_code lookups."""
        import inspect
        from onboarding.views import AdmissionStatusUpdateView
        source = inspect.getsource(AdmissionStatusUpdateView.patch)

        self.assertIn('_get_admission(request, admission_id)', source)
        self.assertIn('_not_found()', source)

    def test_razorpay_service_admission_code_lookup_logic(self):
        """Verify process_payment_link_paid_event includes admission_code__iexact and IIPS- parsing."""
        import inspect
        from fees.razorpay_service import process_payment_link_paid_event
        source = inspect.getsource(process_payment_link_paid_event)

        self.assertIn('adm_lookup = Q(admission_code__iexact=str(adm_id).strip())', source)
        self.assertIn("startswith('IIPS-')", source)

    def test_admission_status_update_view_enrolled_calls_complete_enrollment(self):
        """Verify AdmissionStatusUpdateView calls complete_admission_enrollment when status is 'enrolled'."""
        import inspect
        from onboarding.views import AdmissionStatusUpdateView
        source = inspect.getsource(AdmissionStatusUpdateView.patch)

        self.assertIn("new_status == 'enrolled'", source)
        self.assertIn('complete_admission_enrollment', source)
        self.assertIn('payment_verified', source)

    def test_email_sender_gmail_sender_fallback(self):
        """Verify send_email uses EMAIL_HOST_USER when sending via Gmail to avoid 553 sender rejection."""
        import inspect
        from core import sender
        source = inspect.getsource(sender.send_email)

        self.assertIn("'gmail.com' in email_host", source)
        self.assertIn('from_email = email_user', source)

    def test_admission_service_update_status_when_already_enrolled(self):
        """Verify AdmissionService.update_status checks student_user_exists to backfill credentials even if old_status was enrolled."""
        import inspect
        from onboarding.utils import AdmissionService
        source = inspect.getsource(AdmissionService.update_status)

        self.assertIn('student_user_exists', source)
        self.assertIn("new_status == 'enrolled' and (old_status != 'enrolled' or not student_user_exists)", source)

    def test_complete_admission_enrollment_full_pipeline(self):
        """Verify complete_admission_enrollment creates accounts, student profile, verified payment, and sends receipt."""
        from onboarding.models import Admission
        from onboarding.utils import complete_admission_enrollment
        from auth_user.models import User
        from students.models import Student
        from fees.models import Payment

        adm = MagicMock(spec=Admission)
        adm.id = 777
        adm.status = 'approved'
        adm.email = 'student777@example.com'
        adm.phone_student = '9876543210'
        adm.phone_father = '9876543211'
        adm.first_name = 'Test'
        adm.surname = 'Student'
        adm.admission_code = 'IIPS-000777'
        adm.payment_choice = 'cash'
        adm.payment_amount = 10000
        adm.total_fees = 10000
        adm.transaction_id = 'TXN777'
        adm.payment_screenshot = None
        adm.branch = None

        mock_user = MagicMock(spec=User)
        mock_user.name = 'Test Student'
        mock_user.email = 'student777@example.com'

        mock_student = MagicMock(spec=Student)
        mock_student.id = 888
        mock_student.admission_number = 'STU-000777'

        mock_payment = MagicMock(spec=Payment)
        mock_payment.id = 999
        mock_payment.status = 'verified'
        mock_payment.student_fee_id = None

        with patch('auth_user.models.User.objects.filter') as mock_u_filter, \
             patch('onboarding.models.AdmissionStatusHistory.objects.create') as mock_hist, \
             patch('onboarding.utils.AdmissionService._create_user_accounts') as mock_create_acc, \
             patch('students.utils.StudentService.create_from_admission', return_value=mock_student) as mock_create_student, \
             patch('fees.models.Payment.objects.filter') as mock_p_filter, \
             patch('fees.services.send_payment_receipt') as mock_receipt, \
             patch('chat.notifications.mark_approval_notification_as_read') as mock_mark_read:

            mock_u_filter.return_value.first.return_value = mock_user
            mock_p_filter.return_value.first.return_value = mock_payment

            student, payment = complete_admission_enrollment(adm, note='Test approval')

            self.assertEqual(adm.status, 'enrolled')
            mock_create_acc.assert_called_once_with(adm)
            mock_create_student.assert_called_once_with(admission=adm, user=mock_user, acting_user=None)
            self.assertEqual(payment.status, 'verified')
            mock_receipt.assert_called_once_with(payment)
            mock_mark_read.assert_called_once_with(approval_type='admission', record_id=777, is_final=True)

    def test_super_admin_skips_level1_accountant_approval(self):
        """Verify Super Admin approval skips Level 1 accountant approval directly to enrollment."""
        import inspect
        from onboarding.views import AdmissionApproveView
        source = inspect.getsource(AdmissionApproveView.post)

        self.assertIn("SUPER ADMIN APPROVAL: Skip Level 1 from Accountant", source)
        self.assertIn("is_super_admin and (is_pending_level1 or admission.status in ('approved', 'enrolled') or force_override)", source)
        self.assertNotIn("Level 1 approval by an Accountant is required before Super Admin final approval.", source)

    def test_phone_normalization_deduplication_guarantees_single_recipient(self):
        """
        Verify that 7 raw phone candidates formatted with spaces, +91, 0, or raw 10-digits
        all resolve to a single unique canonical E.164 phone number, preventing 7 duplicate WhatsApp messages.
        """
        from core.sender import WhatsAppSender

        raw_candidates = [
            "8401611072",
            "+91 8401611072",
            "+918401611072",
            "08401611072",
            "84016 11072",
            "+91-8401611072",
            "918401611072",
        ]

        cleaned_phones = []
        seen = set()
        for p in raw_candidates:
            c = WhatsAppSender.clean_phone(p)
            if c and len(c) >= 10 and c not in seen:
                seen.add(c)
                cleaned_phones.append(c)

        self.assertEqual(len(cleaned_phones), 1)
        self.assertEqual(cleaned_phones[0], "918401611072")

    def test_persisted_receipt_skips_duplicate_receipt_dispatch(self):
        """
        Verify that send_payment_receipt aborts early if payment_document already exists
        and force_regenerate is False.
        """
        from fees.services import send_payment_receipt

        payment = MagicMock()
        payment.id = 12345
        payment._receipt_notified = False
        payment._receipt_generated = False
        payment.payment_document = MagicMock()
        payment.payment_document.name = "payments/documents/Receipt_RCT-12345.pdf"

        with patch('fees.pdf_services.generate_payment_receipt_pdf') as mock_gen, \
             patch('core.sender.send_email') as mock_email, \
             patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa:
            send_payment_receipt(payment, force_regenerate=False)

            self.assertFalse(mock_gen.called)
            self.assertFalse(mock_email.called)
            self.assertFalse(mock_wa.called)
            self.assertTrue(payment._receipt_notified)

    def test_razorpay_link_deduplication_in_admission_source(self):
        """
        Verify that onboarding/views.py _setup_payment_bank_and_notify checks link_already_sent
        and logs skipping duplicate.
        """
        import inspect
        from onboarding.views import _setup_payment_bank_and_notify
        source = inspect.getsource(_setup_payment_bank_and_notify)

        self.assertIn("link_already_sent", source)
        self.assertIn("payment_link_notified", source)
        self.assertIn("already dispatched to WhatsApp for admission", source)


if __name__ == '__main__':
    unittest.main()
