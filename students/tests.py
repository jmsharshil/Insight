from django.test import TestCase
from rest_framework.test import APIClient
from auth_user.models import User, Organization
from students.models import Student
from batches.models import Batch, Course
from onboarding.models import Admission
from branch.models import Branch
from fees.models import FeeStructure, StudentFee

class FilterSearchTestCase(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.org = Organization.objects.create(name="Test Org")
        self.branch = Branch.objects.create(name="Test Branch", organization=self.org)
        self.super_user = User.objects.create_user(
            username='superadmin',
            email='super@test.com',
            password='password123',
            name='Super Admin',
            role='super_admin',
            organization=self.org
        )
        self.client.force_authenticate(user=self.super_user)

        self.course = Course.objects.create(name="Test Course", course_type="crash_course", organization=self.org)
        self.batch = Batch.objects.create(name="Test Batch", course=self.course, organization=self.org, is_active=True, start_date="2026-01-01", end_date="2026-12-31")

        self.student1_user = User.objects.create_user(username='stu1', email='stu1@test.com', password='password123', name='Alice', role='student')
        self.student2_user = User.objects.create_user(username='stu2', email='stu2@test.com', password='password123', name='Bob', role='student')

        self.admission1 = Admission.objects.create(first_name='Alice', email='stu1@test.com', branch=self.branch, course=self.course, dob="2010-01-01", status="enrolled", phone_student="1234567890", tenth_percentage=90, tenth_percentile=90, twelfth_percentage=90, twelfth_percentile=90, attempt_year=2024, fee_structure='lumpsum')
        self.admission2 = Admission.objects.create(first_name='Bob', email='stu2@test.com', branch=self.branch, course=self.course, dob="2010-02-02", status="enrolled", phone_student="0987654321", tenth_percentage=85, tenth_percentile=85, twelfth_percentage=85, twelfth_percentile=85, attempt_year=2024, fee_structure='lumpsum')

        self.student1 = Student.objects.create(user=self.student1_user, branch=self.branch, batch=self.batch, admission_number="A001", dob="2010-01-01", admission=self.admission1)
        self.student2 = Student.objects.create(user=self.student2_user, branch=self.branch, batch=self.batch, admission_number="A002", dob="2010-02-02", admission=self.admission2)

    def test_student_list_search(self):
        # Search for 'Alice'
        response = self.client.get('/api/v1/students/?search=Alice')
        self.assertEqual(response.status_code, 200)
        data = response.json().get('data', [])
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]['user_name'], 'Alice')

        # Search for 'Bob'
        response = self.client.get('/api/v1/students/?search=Bob')
        self.assertEqual(response.status_code, 200)
        data = response.json().get('data', [])
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]['user_name'], 'Bob')

    def test_student_list_filter(self):
        # Filter by branch
        response = self.client.get(f'/api/v1/students/?branch_id={self.branch.id}')
        self.assertEqual(response.status_code, 200)
        data = response.json().get('data', [])
        self.assertEqual(len(data), 2)

    def test_student_list_ordering(self):
        # Order by name
        response = self.client.get('/api/v1/students/?ordering=user__name')
        self.assertEqual(response.status_code, 200)
        data = response.json().get('data', [])
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0]['user_name'], 'Alice')
        self.assertEqual(data[1]['user_name'], 'Bob')

        # Reverse ordering
        response = self.client.get('/api/v1/students/?ordering=-user__name')
        self.assertEqual(response.status_code, 200)
        data = response.json().get('data', [])
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0]['user_name'], 'Bob')
        self.assertEqual(data[1]['user_name'], 'Alice')


class StudentDetailAdmissionAndFeesTest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.organization = Organization.objects.create(name='Student Detail Org')
        self.branch = Branch.objects.create(
            name='Student Detail Branch',
            city='Ahmedabad',
            organization=self.organization,
        )
        self.admin = User.objects.create_user(
            username='student-detail-admin',
            email='student-detail-admin@example.com',
            password='password123',
            name='Student Detail Admin',
            role='super_admin',
            organization=self.organization,
        )
        self.client.force_authenticate(user=self.admin)

        self.admission = Admission.objects.create(
            first_name='Student',
            surname='Detail',
            father_name='Parent',
            mother_name='Parent',
            dob='2005-01-01',
            category='gen',
            email='student-detail@example.com',
            email_parent='parent@example.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='123 Main Street',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cseet',
            group_module='full',
            batch_attempt='june',
            qualification='pass_12',
            reference='google',
            tenth_medium='english',
            tenth_school='Test School',
            tenth_percentage='80.00',
            tenth_percentile='85.00',
            twelfth_medium='english',
            twelfth_school='Test School',
            twelfth_percentage='88.00',
            twelfth_percentile='92.00',
            branch=self.branch,
            status='enrolled',
        )
        self.student_user = User.objects.create_user(
            username='student-detail-user',
            email='student-detail@example.com',
            password='password123',
            name='Student Detail',
            role='student',
        )
        self.student = Student.objects.create(
            admission=self.admission,
            user=self.student_user,
            branch=self.branch,
            first_name='Student',
            surname='Detail',
            father_name='Parent',
            mother_name='Parent',
            dob='2005-01-01',
            category='gen',
            email='student-detail@example.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='123 Main Street',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cseet',
            group_module='full',
            batch_attempt='june',
            qualification='pass_12',
            location='Ahmedabad',
        )
        fee_structure = FeeStructure.objects.create(
            name='CSEET Student Detail Fee',
            total_amount='50000.00',
        )
        StudentFee.objects.create(
            student=self.student,
            fee_structure=fee_structure,
            total_amount='50000.00',
            amount_paid='15000.00',
        )
        self.url = f'/api/v1/students/{self.student.id}/'

    def test_detail_includes_full_admission_and_fee_details(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual(data['admission']['twelfth_school'], 'Test School')
        self.assertEqual(data['admission']['twelfth_percentage'], '88.00')
        self.assertEqual(data['admission']['twelfth_percentile'], '92.00')
        self.assertEqual(len(data['fees']), 1)
        self.assertEqual(data['fees'][0]['total_amount'], '50000.00')
        self.assertEqual(data['fees'][0]['amount_paid'], '15000.00')
        self.assertEqual(data['fees'][0]['amount_due'], '35000.00')

    def test_patch_updates_admission_percentages_and_rejects_out_of_range(self):
        response = self.client.patch(
            self.url,
            {
                'admission': {
                    'twelfth_percentage': '89.50',
                    'twelfth_percentile': '93.25',
                    'cseet_percentage': '150.00',
                    'cs_executive_percentage': '425.50',
                    'cs_professional_percentage': '510.00',
                },
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.admission.refresh_from_db()
        self.assertEqual(str(self.admission.twelfth_percentage), '89.50')
        self.assertEqual(str(self.admission.twelfth_percentile), '93.25')
        self.assertEqual(str(self.admission.cseet_percentage), '150.00')
        self.assertEqual(str(self.admission.cs_executive_percentage), '425.50')
        self.assertEqual(str(self.admission.cs_professional_percentage), '510.00')

        invalid_response = self.client.patch(
            self.url,
            {'admission': {'cseet_percentage': '-1.00'}},
            format='json',
        )
        self.assertEqual(invalid_response.status_code, 400)
        self.admission.refresh_from_db()
        self.assertEqual(str(self.admission.cseet_percentage), '150.00')

        invalid_twelfth_response = self.client.patch(
            self.url,
            {'admission': {'twelfth_percentage': '100.01'}},
            format='json',
        )
        self.assertEqual(invalid_twelfth_response.status_code, 400)
        self.admission.refresh_from_db()
        self.assertEqual(str(self.admission.twelfth_percentage), '89.50')


class CourseUpgradeProgressionTest(TestCase):
    def setUp(self):
        from batches.models import CourseLevel

        self.client = APIClient()
        self.org = Organization.objects.create(name='Upgrade Org')
        self.branch = Branch.objects.create(
            name='BRN-2026-0001',
            city='Ahmedabad',
            organization=self.org,
        )
        self.accountant = User.objects.create_user(
            username='upgrade-accountant',
            email='upgrade-acc@example.com',
            password='password123',
            name='Accountant User',
            role='accountant',
            organization=self.org,
        )
        self.student_user = User.objects.create_user(
            username='upgrade-student',
            email='upgrade-stu@example.com',
            password='password123',
            name='Upgrade Student',
            role='student',
            organization=self.org,
        )

        # Single parent Course with 3 CourseLevels (CSEET, CS Executive, CS Professional)
        self.cs_course = Course.objects.create(
            name='Company Secretary',
            organization=self.org,
            is_active=True,
        )
        self.cseet_level = CourseLevel.objects.create(
            organization=self.org,
            course=self.cs_course,
            name='CSEET',
            course_type='cseet',
        )
        self.exec_level = CourseLevel.objects.create(
            organization=self.org,
            course=self.cs_course,
            name='CS Executive',
            course_type='cs_executive',
        )
        self.prof_level = CourseLevel.objects.create(
            organization=self.org,
            course=self.cs_course,
            name='CS Professional',
            course_type='cs_professional',
        )

        self.exec_fee_structure = FeeStructure.objects.create(
            name='CS Executive Both Dec',
            course=self.cs_course,
            level=self.exec_level,
            attempt='dec',
            group_module='both',
            total_amount='25000.00',
            is_active=True,
        )
        self.prof_fee_structure = FeeStructure.objects.create(
            name='CS Professional All Dec',
            course=self.cs_course,
            level=self.prof_level,
            attempt='dec',
            group_module='all',
            total_amount='45000.00',
            is_active=True,
        )

        self.admission = Admission.objects.create(
            first_name='Upgrade',
            surname='Student',
            father_name='Parent',
            mother_name='Parent',
            dob='2004-05-01',
            category='gen',
            email='upgrade-stu@example.com',
            email_parent='upgrade-parent@example.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='123 Main Street',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cseet',
            group_module='full',
            batch_attempt='june',
            qualification='pass_12',
            reference='google',
            tenth_medium='english',
            tenth_school='Test School',
            tenth_percentage='80.00',
            tenth_percentile='85.00',
            twelfth_medium='english',
            twelfth_school='Test School',
            twelfth_percentage='88.00',
            twelfth_percentile='92.00',
            branch=self.branch,
            status='enrolled',
        )
        self.student = Student.objects.create(
            admission=self.admission,
            user=self.student_user,
            branch=self.branch,
            first_name='Upgrade',
            surname='Student',
            father_name='Parent',
            mother_name='Parent',
            dob='2004-05-01',
            category='gen',
            email='upgrade-stu@example.com',
            phone_student='9876543210',
            phone_father='9876543211',
            street='123 Main Street',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            course='cseet',
            group_module='full',
            batch_attempt='june',
            qualification='pass_12',
            location='Ahmedabad',
        )

    def test_cs_executive_to_cs_professional_full_flow_and_auto_batch(self):
        from students.models import CourseUpgrade, BatchHistory
        from batches.models import BatchStudent

        self.student.course = 'cs_executive'
        self.student.group_module = 'both'
        self.student.batch_attempt = 'dec'
        self.student.save(update_fields=['course', 'group_module', 'batch_attempt'])

        # Initiate upgrade as student (to_course auto-inferred as cs_professional)
        self.client.force_authenticate(user=self.student_user)
        init_url = f'/api/v1/students/{self.student.id}/upgrade-course/'
        res = self.client.post(
            init_url,
            {
                'group_module': 'all',
                'batch_attempt': 'dec',
                'notes': 'Cleared CS Executive both modules',
            },
            format='json',
        )
        self.assertEqual(res.status_code, 201, res.json())
        payload = res.json()
        self.assertIn('CS Professional', payload['message'])
        upgrade_data = payload['data']
        self.assertEqual(upgrade_data['from_course'], 'cs_executive')
        self.assertEqual(upgrade_data['to_course'], 'cs_professional')
        self.assertEqual(upgrade_data['status'], 'payment_pending')
        self.assertEqual(upgrade_data['fee_total'], '45000.00')

        # Student must stay on cs_executive until payment is verified
        self.student.refresh_from_db()
        self.assertEqual(self.student.course, 'cs_executive')

        # Completing without verified payment fails
        upgrade_id = upgrade_data['id']
        complete_url = f'/api/v1/students/{self.student.id}/upgrade-course/{upgrade_id}/complete/'
        res_unpaid = self.client.post(complete_url, {}, format='json')
        self.assertEqual(res_unpaid.status_code, 400)

        # Accountant records & verifies payment inline -> completes upgrade to CS Professional
        self.client.force_authenticate(user=self.accountant)
        res_complete = self.client.post(
            complete_url,
            {'payment_mode': 'cash', 'transaction_ref': 'CASH-PRO-001'},
            format='json',
        )
        self.assertEqual(res_complete.status_code, 200, res_complete.json())
        comp_payload = res_complete.json()
        self.assertIn('CS Professional', comp_payload['message'])
        self.assertEqual(comp_payload['data']['status'], 'completed')
        self.assertIn('CS_PROFESSIONAL', comp_payload['data']['new_batch_name'])

        self.student.refresh_from_db()
        self.assertEqual(self.student.course, 'cs_professional')
        self.assertEqual(self.student.group_module, 'all')
        self.assertEqual(self.student.batch_attempt, 'dec')
        self.assertIsNotNone(self.student.batch)
        self.assertTrue(BatchStudent.objects.filter(batch=self.student.batch, student=self.student).exists())
        self.assertTrue(
            BatchHistory.objects.filter(
                student=self.student,
                reason__icontains='CS Executive to CS Professional',
            ).exists()
        )

        # Further upgrade from cs_professional is blocked
        self.client.force_authenticate(user=self.student_user)
        res_again = self.client.post(
            init_url,
            {'group_module': 'module_1', 'batch_attempt': 'june'},
            format='json',
        )
        self.assertEqual(res_again.status_code, 400)
        self.assertEqual(CourseUpgrade.objects.filter(student=self.student).count(), 1)

    def test_multi_stage_progression_cseet_to_exec_to_professional_with_signal(self):
        from fees.models import Payment
        from students.models import CourseUpgrade

        init_url = f'/api/v1/students/{self.student.id}/upgrade-course/'

        # Cannot skip straight from CSEET to CS Professional
        self.client.force_authenticate(user=self.student_user)
        skip_res = self.client.post(
            init_url,
            {'to_course': 'cs_professional', 'group_module': 'both', 'batch_attempt': 'dec'},
            format='json',
        )
        self.assertEqual(skip_res.status_code, 400)

        # Stage 1: CSEET -> CS Executive
        r1 = self.client.post(
            init_url,
            {'group_module': 'both', 'batch_attempt': 'dec'},
            format='json',
        )
        self.assertEqual(r1.status_code, 201, r1.json())
        up1_id = r1.json()['data']['id']

        self.client.force_authenticate(user=self.accountant)
        r1_comp = self.client.post(
            f'/api/v1/students/{self.student.id}/upgrade-course/{up1_id}/complete/',
            {'payment_mode': 'online', 'transaction_ref': 'TXN-EXEC-1'},
            format='json',
        )
        self.assertEqual(r1_comp.status_code, 200, r1_comp.json())
        exec_batch_id = r1_comp.json()['data']['new_batch_id']
        self.assertIn('CS_EXECUTIVE', r1_comp.json()['data']['new_batch_name'])

        # Stage 2: CS Executive -> CS Professional (completed automatically via Payment status='approved')
        self.client.force_authenticate(user=self.student_user)
        r2 = self.client.post(
            init_url,
            {'to_course': 'cs_professional', 'group_module': 'both', 'batch_attempt': 'dec'},
            format='json',
        )
        self.assertEqual(r2.status_code, 201, r2.json())
        up2_id = r2.json()['data']['id']
        up2 = CourseUpgrade.objects.get(id=up2_id)

        # Pending payment transitions upgrade to payment_submitted
        from django.utils import timezone
        payment = Payment.objects.create(
            student=self.student,
            student_fee=up2.student_fee,
            amount=up2.student_fee.total_amount,
            payment_mode='cash',
            payment_date=timezone.now().date(),
            status='approval_pending',
        )
        up2.refresh_from_db()
        self.assertEqual(up2.status, 'payment_submitted')

        # Cash approval (status='approved') auto-completes upgrade & creates a DISTINCT CS Professional batch
        payment.status = 'approved'
        payment.verified_by = self.accountant
        payment.save()

        up2.refresh_from_db()
        self.student.refresh_from_db()
        self.assertEqual(up2.status, 'completed')
        self.assertEqual(self.student.course, 'cs_professional')
        self.assertNotEqual(str(up2.new_batch_id), exec_batch_id)
        self.assertIn('CS_PROFESSIONAL', up2.new_batch.name)

        # Upgrade history shows both completed upgrades
        hist_res = self.client.get(f'/api/v1/students/{self.student.id}/upgrade-history/')
        self.assertEqual(hist_res.status_code, 200)
        self.assertEqual(hist_res.json()['count'], 2)
        pairs = {(u['from_course'], u['to_course'], u['status']) for u in hist_res.json()['data']}
        self.assertEqual(
            pairs,
            {
                ('cseet', 'cs_executive', 'completed'),
                ('cs_executive', 'cs_professional', 'completed'),
            },
        )

    def test_cancel_cs_professional_upgrade_cleans_up_unpaid_fee(self):
        self.student.course = 'cs_executive'
        self.student.save(update_fields=['course'])

        self.client.force_authenticate(user=self.student_user)
        init_res = self.client.post(
            f'/api/v1/students/{self.student.id}/upgrade-course/',
            {'group_module': 'module_1', 'batch_attempt': 'june'},
            format='json',
        )
        self.assertEqual(init_res.status_code, 201, init_res.json())
        up_id = init_res.json()['data']['id']
        fee_id = init_res.json()['data']['fee_id']

        cancel_res = self.client.post(
            f'/api/v1/students/{self.student.id}/upgrade-course/{up_id}/cancel/',
            {'reason': 'Deferred to next attempt'},
            format='json',
        )
        self.assertEqual(cancel_res.status_code, 200, cancel_res.json())
        self.assertEqual(cancel_res.json()['data']['status'], 'cancelled')
        self.assertFalse(StudentFee.objects.filter(id=fee_id).exists())

    def test_upload_result_document_on_initiate_and_validation(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.student.course = 'cs_executive'
        self.student.save(update_fields=['course'])
        self.client.force_authenticate(user=self.student_user)
        init_url = f'/api/v1/students/{self.student.id}/upgrade-course/'

        # Reject unsupported file type (e.g. text/plain)
        bad_file = SimpleUploadedFile('result.txt', b'not a pdf', content_type='text/plain')
        bad_res = self.client.post(
            init_url,
            {
                'group_module': 'all',
                'batch_attempt': 'dec',
                'result_document': bad_file,
            },
            format='multipart',
        )
        self.assertEqual(bad_res.status_code, 400)
        self.assertIn('result_document', bad_res.json().get('errors', {}))

        # Accept valid PDF upload via multipart/form-data
        pdf_file = SimpleUploadedFile(
            'cs_exec_result.pdf',
            b'%PDF-1.4 sample result content',
            content_type='application/pdf',
        )
        ok_res = self.client.post(
            init_url,
            {
                'group_module': 'all',
                'batch_attempt': 'dec',
                'notes': 'Attached CS Executive marksheet',
                'result_document': pdf_file,
            },
            format='multipart',
        )
        self.assertEqual(ok_res.status_code, 201, ok_res.json())
        data = ok_res.json()['data']
        self.assertIsNotNone(data['result_document'])
        self.assertIsNotNone(data['result_document_url'])
        self.assertIn('upgrade_results', data['result_document_url'])
        self.assertIn('cs_exec_result', data['result_document_url'])

        # Upgrade history also returns result_document_url
        hist_res = self.client.get(f'/api/v1/students/{self.student.id}/upgrade-history/')
        self.assertEqual(hist_res.status_code, 200)
        self.assertEqual(hist_res.json()['count'], 1)
        self.assertEqual(hist_res.json()['data'][0]['result_document_url'], data['result_document_url'])

    def test_dual_batch_while_current_batch_running_auto_and_manual_activation(self):
        from datetime import timedelta
        from django.utils import timezone
        from batches.models import BatchStudent
        from batches.tasks import auto_activate_scheduled_batches

        today = timezone.localdate()
        # Student has an active, currently running CSEET batch (not yet completed)
        running_cseet_batch = Batch.objects.create(
            course=self.cs_course,
            name='1_CSEET_JUNE_27_FULL_101',
            batch_attempt='june',
            attempt_year=today.year + 1,
            group_module='full',
            is_active=True,
            start_date=today - timedelta(days=10),
            end_date=today + timedelta(days=60),
            organization=self.org,
            branch=self.branch,
        )
        self.student.batch = running_cseet_batch
        self.student.current_batch_name = running_cseet_batch.name
        self.student.save(update_fields=['batch', 'current_batch_name'])
        BatchStudent.objects.create(batch=running_cseet_batch, student=self.student)

        # 1. Initiate upgrade CSEET -> CS Executive with explicit year
        self.client.force_authenticate(user=self.student_user)
        init_url = f'/api/v1/students/{self.student.id}/upgrade-course/'
        target_year = today.year + 2
        init_res = self.client.post(
            init_url,
            {'group_module': 'both', 'batch_attempt': 'dec', 'year': target_year},
            format='json',
        )
        self.assertEqual(init_res.status_code, 201, init_res.json())
        self.assertEqual(init_res.json()['data']['attempt_year'], target_year)
        up_id = init_res.json()['data']['id']

        # 2. Complete with at least one verified payment (partial payment works too!)
        self.client.force_authenticate(user=self.accountant)
        comp_res = self.client.post(
            f'/api/v1/students/{self.student.id}/upgrade-course/{up_id}/complete/',
            {'payment_mode': 'cash', 'amount': '5000.00', 'transaction_ref': 'PARTIAL-01'},
            format='json',
        )
        self.assertEqual(comp_res.status_code, 200, comp_res.json())
        comp_data = comp_res.json()['data']
        self.assertEqual(comp_data['status'], 'completed')
        self.assertTrue(comp_data['is_dual_batch'])
        self.assertFalse(comp_data['new_batch_is_active'])

        new_batch = Batch.objects.get(id=comp_data['new_batch_id'])
        self.assertFalse(new_batch.is_active)

        # Option A: Primary student.course and student.batch STAY on running CSEET batch
        self.student.refresh_from_db()
        self.assertEqual(self.student.course, 'cseet')
        self.assertEqual(self.student.batch_id, running_cseet_batch.id)

        # Student is now enrolled in BOTH batches (2 batches)
        enrolled_ids = set(
            BatchStudent.objects.filter(student=self.student).values_list('batch_id', flat=True)
        )
        self.assertEqual(enrolled_ids, {running_cseet_batch.id, new_batch.id})

        # Student detail & self-profile APIs expose both batches in enrolled_batches
        self.client.force_authenticate(user=self.student_user)
        profile_res = self.client.get(f'/api/v1/students/{self.student.id}/profile/')
        self.assertEqual(profile_res.status_code, 200)
        enrolled_batches = profile_res.json()['data']['enrolled_batches']
        self.assertEqual(len(enrolled_batches), 2)
        by_id = {b['id']: b for b in enrolled_batches}
        self.assertTrue(by_id[str(running_cseet_batch.id)]['is_primary'])
        self.assertTrue(by_id[str(running_cseet_batch.id)]['is_active'])
        self.assertFalse(by_id[str(new_batch.id)]['is_primary'])
        self.assertFalse(by_id[str(new_batch.id)]['is_active'])

        # Duplicate upgrade attempt while dual-batch is active is rejected
        dup_res = self.client.post(
            init_url,
            {'group_module': 'both', 'batch_attempt': 'dec'},
            format='json',
        )
        self.assertEqual(dup_res.status_code, 400)

        # 3. Auto-activation on batch start_date (and NOT before start_date)
        future_start = today + timedelta(days=30)
        new_batch.start_date = future_start
        new_batch.end_date = future_start + timedelta(days=150)
        new_batch.save(update_fields=['start_date', 'end_date'])

        before_result = auto_activate_scheduled_batches(today=future_start - timedelta(days=1))
        self.assertEqual(before_result['activated_batches_count'], 0)
        new_batch.refresh_from_db()
        self.assertFalse(new_batch.is_active)

        on_start_result = auto_activate_scheduled_batches(today=future_start)
        self.assertIn(str(new_batch.id), on_start_result['activated_batch_ids'])
        new_batch.refresh_from_db()
        self.assertTrue(new_batch.is_active)

        # 4. Manual activation via PATCH /api/v1/batches/<id>/ works even before start_date
        new_batch.is_active = False
        new_batch.save(update_fields=['is_active'])
        self.client.force_authenticate(user=self.accountant)
        patch_res = self.client.patch(
            f'/api/v1/batches/{new_batch.id}/',
            {'is_active': True},
            format='json',
        )
        self.assertEqual(patch_res.status_code, 200, patch_res.json())
        new_batch.refresh_from_db()
        self.assertTrue(new_batch.is_active)

        # 5. Once old running CSEET batch ends (or is deactivated), student auto-promotes to CS Executive
        deactivate_res = self.client.patch(
            f'/api/v1/batches/{running_cseet_batch.id}/',
            {'is_active': False},
            format='json',
        )
        self.assertEqual(deactivate_res.status_code, 200)
        self.student.refresh_from_db()
        self.assertEqual(self.student.course, 'cs_executive')
        self.assertEqual(self.student.batch_id, new_batch.id)
        self.assertEqual(self.student.current_batch_name, new_batch.name)


class StudentTopperTagTest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.org = Organization.objects.create(name='Topper Test Org')
        self.branch = Branch.objects.create(
            name='Topper Branch',
            city='Ahmedabad',
            organization=self.org,
        )
        self.admin = User.objects.create_user(
            username='topper-admin',
            email='topper-admin@example.com',
            password='password123',
            name='Topper Admin',
            role='super_admin',
            organization=self.org,
        )
        self.counsellor = User.objects.create_user(
            username='topper-counsellor',
            email='topper-counsellor@example.com',
            password='password123',
            name='Topper Counsellor',
            role='counsellor',
            organization=self.org,
            branch=self.branch,
        )
        self.student_user_1 = User.objects.create_user(
            username='topper-stu-1',
            email='topper-stu-1@example.com',
            password='password123',
            name='Aarav Patel',
            role='student',
            organization=self.org,
        )
        self.student_user_2 = User.objects.create_user(
            username='topper-stu-2',
            email='topper-stu-2@example.com',
            password='password123',
            name='Diya Shah',
            role='student',
            organization=self.org,
        )
        self.parent_user = User.objects.create_user(
            username='topper-parent',
            email='topper-parent@example.com',
            password='password123',
            name='Parent User',
            role='parents',
            organization=self.org,
        )

        self.student_1 = self._create_student(self.student_user_1, 'Aarav', 'Patel', 'topper-stu-1@example.com')
        self.student_2 = self._create_student(self.student_user_2, 'Diya', 'Shah', 'topper-stu-2@example.com')

    def _create_student(self, user, first_name, surname, email):
        admission = Admission.objects.create(
            first_name=first_name,
            surname=surname,
            father_name='Father',
            mother_name='Mother',
            dob='2005-01-01',
            category='gen',
            email=email,
            email_parent='parent@example.com',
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
            reference='google',
            tenth_medium='english',
            tenth_school='School',
            tenth_percentage='85.00',
            tenth_percentile='90.00',
            twelfth_medium='english',
            twelfth_school='School',
            twelfth_percentage='90.00',
            twelfth_percentile='95.00',
            branch=self.branch,
            status='enrolled',
        )
        return Student.objects.create(
            admission=admission,
            user=user,
            branch=self.branch,
            first_name=first_name,
            surname=surname,
            father_name='Father',
            mother_name='Mother',
            dob='2005-01-01',
            category='gen',
            email=email,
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

    def test_mark_unmark_and_list_topper_students(self):
        self.client.force_authenticate(user=self.admin)

        # Initially no toppers
        res = self.client.get('/api/v1/students/toppers/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['count'], 0)

        # Mark student_1 as topper via dedicated endpoint
        mark_res = self.client.post(
            f'/api/v1/students/{self.student_1.id}/topper/',
            {'is_topper': True},
            format='json',
        )
        self.assertEqual(mark_res.status_code, 200)
        self.assertTrue(mark_res.json()['data']['is_topper'])
        self.student_1.refresh_from_db()
        self.assertTrue(self.student_1.is_topper)

        # Topper list includes only student_1
        toppers_res = self.client.get('/api/v1/students/toppers/')
        self.assertEqual(toppers_res.status_code, 200)
        toppers_data = toppers_res.json()['data']
        self.assertEqual(len(toppers_data), 1)
        self.assertEqual(toppers_data[0]['id'], str(self.student_1.id))
        self.assertTrue(toppers_data[0]['is_topper'])

        # Student list filter ?is_topper=true and ?is_topper=false
        filter_true = self.client.get('/api/v1/students/?is_topper=true')
        self.assertEqual(filter_true.status_code, 200)
        self.assertEqual([s['id'] for s in filter_true.json()['data']], [str(self.student_1.id)])

        filter_false = self.client.get('/api/v1/students/?is_topper=false')
        self.assertEqual(filter_false.status_code, 200)
        self.assertEqual([s['id'] for s in filter_false.json()['data']], [str(self.student_2.id)])

        # Detail and self-profile expose is_topper
        detail_res = self.client.get(f'/api/v1/students/{self.student_1.id}/')
        self.assertEqual(detail_res.status_code, 200)
        self.assertTrue(detail_res.json()['data']['is_topper'])

        profile_res = self.client.get(f'/api/v1/students/{self.student_1.id}/profile/')
        self.assertEqual(profile_res.status_code, 200)
        self.assertTrue(profile_res.json()['data']['is_topper'])

        # Toggle via POST with empty payload unmarks student_1
        toggle_res = self.client.post(f'/api/v1/students/{self.student_1.id}/topper/', {}, format='json')
        self.assertEqual(toggle_res.status_code, 200)
        self.assertFalse(toggle_res.json()['data']['is_topper'])

        # Topper list is empty again
        self.assertEqual(self.client.get('/api/v1/students/toppers/').json()['count'], 0)

    def test_patch_student_and_staff_can_mark_topper_but_student_parent_forbidden(self):
        # Counsellor (staff user with students access) can mark topper via PATCH /students/<id>/
        self.client.force_authenticate(user=self.counsellor)
        patch_res = self.client.patch(
            f'/api/v1/students/{self.student_2.id}/',
            {'is_topper': True},
            format='json',
        )
        self.assertEqual(patch_res.status_code, 200)
        self.assertTrue(patch_res.json()['data']['is_topper'])

        toppers_res = self.client.get('/api/v1/students/toppers/')
        self.assertEqual(toppers_res.status_code, 200)
        self.assertEqual([s['id'] for s in toppers_res.json()['data']], [str(self.student_2.id)])

        # Student role cannot mark/unmark topper
        self.client.force_authenticate(user=self.student_user_1)
        stu_res = self.client.post(
            f'/api/v1/students/{self.student_1.id}/topper/',
            {'is_topper': True},
            format='json',
        )
        self.assertEqual(stu_res.status_code, 403)

        # Parent role cannot mark/unmark topper
        self.client.force_authenticate(user=self.parent_user)
        parent_res = self.client.post(
            f'/api/v1/students/{self.student_1.id}/topper/',
            {'is_topper': True},
            format='json',
        )
        self.assertEqual(parent_res.status_code, 403)

    def test_batch_wise_toppers_attendance_and_results_endpoints(self):
        from datetime import date, time
        from batches.models import BatchStudent, Subject
        from attendance.models import AttendanceRecord
        from exams.models import Exam
        from results.models import PublishedResult

        course = Course.objects.create(
            name='Topper CS Course',
            code='TOP-CS-01',
            organization=self.org,
        )
        subject = Subject.objects.create(
            name='Company Law',
            code='CL-101',
            organization=self.org,
        )
        batch_a = Batch.objects.create(
            name='Batch Alpha',
            batch_code='TOP-ALPHA',
            organization=self.org,
            branch=self.branch,
            course=course,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_active=True,
        )
        batch_b = Batch.objects.create(
            name='Batch Beta',
            batch_code='TOP-BETA',
            organization=self.org,
            branch=self.branch,
            course=course,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_active=True,
        )

        # Assign both students to batch_a, mark ONLY student_1 as topper
        self.student_1.batch = batch_a
        self.student_1.current_batch_name = batch_a.name
        self.student_1.is_topper = True
        self.student_1.save(update_fields=['batch', 'current_batch_name', 'is_topper'])
        BatchStudent.objects.create(batch=batch_a, student=self.student_1)

        self.student_2.batch = batch_a
        self.student_2.current_batch_name = batch_a.name
        self.student_2.is_topper = False
        self.student_2.save(update_fields=['batch', 'current_batch_name', 'is_topper'])
        BatchStudent.objects.create(batch=batch_a, student=self.student_2)

        # Attendance records for both students on 2026-06-15
        att_date = date(2026, 6, 15)
        AttendanceRecord.objects.create(
            student=self.student_1,
            batch=batch_a,
            branch=self.branch,
            date=att_date,
            status='present',
        )
        AttendanceRecord.objects.create(
            student=self.student_2,
            batch=batch_a,
            branch=self.branch,
            date=att_date,
            status='absent',
        )

        # Exam & PublishedResults for both students
        exam = Exam.objects.create(
            branch=self.branch,
            batch=batch_a,
            subject=subject,
            title='Company Law Mock Test',
            exam_type='unit_test',
            exam_mode='offline',
            total_marks=100,
            pass_marks=40,
            duration_minutes=90,
            scheduled_date=att_date,
            start_time=time(10, 0),
            end_time=time(11, 30),
            status='published',
        )
        PublishedResult.objects.create(
            exam=exam,
            student=self.student_1,
            marks_obtained=92,
            total_marks=100,
            percentage=92.0,
            is_pass=True,
            rank=1,
            published_by=self.admin,
        )
        PublishedResult.objects.create(
            exam=exam,
            student=self.student_2,
            marks_obtained=30,
            total_marks=100,
            percentage=30.0,
            is_pass=False,
            rank=2,
            published_by=self.admin,
        )

        self.client.force_authenticate(user=self.admin)

        # 1. Batch-wise topper students list (excludes batch_b with 0 toppers by default)
        bw_students_res = self.client.get('/api/v1/students/toppers/batch-wise/')
        self.assertEqual(bw_students_res.status_code, 200)
        bw_payload = bw_students_res.json()
        self.assertEqual(bw_payload['count'], 1)
        self.assertEqual(bw_payload['total_toppers'], 1)
        self.assertEqual(bw_payload['data'][0]['batch_id'], str(batch_a.id))
        self.assertEqual(bw_payload['data'][0]['topper_count'], 1)
        self.assertEqual([s['id'] for s in bw_payload['data'][0]['students']], [str(self.student_1.id)])

        # include_empty=true returns batch_b with topper_count=0 as well
        bw_all_res = self.client.get('/api/v1/students/toppers/batch-wise/?include_empty=true')
        self.assertEqual(bw_all_res.status_code, 200)
        self.assertEqual(bw_all_res.json()['count'], 2)

        # 2. Toppers Attendance endpoints
        att_students_res = self.client.get(f'/api/v1/attendance/toppers/students/?batch_id={batch_a.id}')
        self.assertEqual(att_students_res.status_code, 200)
        self.assertEqual([s['id'] for s in att_students_res.json()['data']], [str(self.student_1.id)])
        self.assertEqual(att_students_res.json()['data'][0]['attendance_percentage'], 100.0)
        self.assertTrue(att_students_res.json()['data'][0]['student_profile']['is_topper'])

        # Existing attendance students endpoint supports ?is_topper=true
        att_filter_res = self.client.get(f'/api/v1/attendance/students/?batch_id={batch_a.id}&is_topper=true')
        self.assertEqual(att_filter_res.status_code, 200)
        self.assertEqual([s['id'] for s in att_filter_res.json()['data']], [str(self.student_1.id)])

        att_bw_res = self.client.get(f'/api/v1/attendance/toppers/batch-wise/?date={att_date.isoformat()}')
        self.assertEqual(att_bw_res.status_code, 200)
        att_bw_data = att_bw_res.json()['data']
        self.assertEqual(len(att_bw_data), 1)
        self.assertEqual(att_bw_data[0]['batch_id'], str(batch_a.id))
        self.assertEqual(att_bw_data[0]['total_students'], 1)
        self.assertEqual(att_bw_data[0]['present_count'], 1)
        self.assertEqual(att_bw_data[0]['absent_count'], 0)
        self.assertEqual(att_bw_data[0]['attendance_percentage'], 100.0)

        att_reg_res = self.client.get(f'/api/v1/attendance/toppers/batches/{batch_a.id}/register/?month=2026-06')
        self.assertEqual(att_reg_res.status_code, 200)
        reg_rows = att_reg_res.json()['data']['register']
        self.assertEqual([r['student_id'] for r in reg_rows], [str(self.student_1.id)])

        att_hist_res = self.client.get(f'/api/v1/attendance/toppers/history/?batch_id={batch_a.id}')
        self.assertEqual(att_hist_res.status_code, 200)
        hist_rows = att_hist_res.json()['data']
        self.assertEqual(len(hist_rows), 1)
        self.assertEqual(hist_rows[0]['student_id'], str(self.student_1.id))
        self.assertEqual(hist_rows[0]['status'], 'present')

        # 3. Toppers Results endpoints
        res_bw = self.client.get('/api/v1/results/toppers/batch-wise/')
        self.assertEqual(res_bw.status_code, 200)
        self.assertEqual(len(res_bw.json()['data']), 1)
        self.assertEqual(res_bw.json()['data'][0]['batch_id'], str(batch_a.id))
        self.assertEqual(res_bw.json()['data'][0]['total_students'], 1)
        self.assertEqual(res_bw.json()['data'][0]['passed_students'], 1)
        self.assertEqual(res_bw.json()['data'][0]['pass_percentage'], 100.0)

        res_subj = self.client.get('/api/v1/results/toppers/subject-wise/')
        self.assertEqual(res_subj.status_code, 200)
        self.assertEqual(len(res_subj.json()['data']), 1)
        self.assertEqual(res_subj.json()['data'][0]['subject_id'], str(subject.id))
        self.assertEqual(res_subj.json()['data'][0]['total_students'], 1)

        res_students = self.client.get(f'/api/v1/results/toppers/students/?batch_id={batch_a.id}')
        self.assertEqual(res_students.status_code, 200)
        self.assertEqual(res_students.json()['count'], 1)
        self.assertEqual(res_students.json()['data'][0]['student'], str(self.student_1.id))
        self.assertEqual(res_students.json()['data'][0]['batch_name'], batch_a.name)
        self.assertEqual(res_students.json()['data'][0]['subject_name'], subject.name)
        self.assertTrue(res_students.json()['data'][0]['is_topper'])

        res_summary = self.client.get('/api/v1/results/toppers/summary/')
        self.assertEqual(res_summary.status_code, 200)
        self.assertEqual(res_summary.json()['data']['overall']['total_students'], 1)
        self.assertEqual(res_summary.json()['data']['overall']['pass_percentage'], 100.0)

        res_exam_toppers = self.client.get(f'/api/v1/exams/{exam.id}/results/toppers/')
        self.assertEqual(res_exam_toppers.status_code, 200)
        self.assertEqual(res_exam_toppers.json()['count'], 1)
        self.assertEqual(res_exam_toppers.json()['data'][0]['student'], str(self.student_1.id))

        res_exam_filter = self.client.get(f'/api/v1/exams/{exam.id}/results/?is_topper=true')
        self.assertEqual(res_exam_filter.status_code, 200)
        self.assertEqual(res_exam_filter.json()['count'], 1)
        self.assertEqual(res_exam_filter.json()['data'][0]['student'], str(self.student_1.id))

        # 4. Toppers Results Export endpoints (CSV & Excel)
        export_default = self.client.get(f'/api/v1/results/toppers/export/?batch_id={batch_a.id}')
        self.assertEqual(export_default.status_code, 200)
        self.assertIn('text/csv', export_default['Content-Type'])
        self.assertIn('topper_results_students_', export_default['Content-Disposition'])
        csv_text = export_default.content.decode('utf-8')
        self.assertIn('Aarav Patel', csv_text)
        self.assertNotIn('Diya Shah', csv_text)

        export_bw = self.client.get('/api/v1/results/toppers/export/?type=batch-wise')
        self.assertEqual(export_bw.status_code, 200)
        bw_csv = export_bw.content.decode('utf-8')
        self.assertIn('Batch Alpha', bw_csv)
        self.assertIn(',1,1,100.0,', bw_csv)

        export_subj = self.client.get('/api/v1/results/toppers/export/?type=subject-wise')
        self.assertEqual(export_subj.status_code, 200)
        self.assertIn('Company Law', export_subj.content.decode('utf-8'))

        export_exam = self.client.get(f'/api/v1/results/toppers/export/?type=exam&exam_id={exam.id}')
        self.assertEqual(export_exam.status_code, 200)
        self.assertIn('spreadsheetml.sheet', export_exam['Content-Type'])
        self.assertIn('topper_results_exam_', export_exam['Content-Disposition'])

        # Verify Excel workbook contains only topper student (header + 1 topper row)
        from io import BytesIO
        from openpyxl import load_workbook
        wb = load_workbook(BytesIO(export_exam.content))
        ws = wb.active
        names = [ws.cell(row=r, column=1).value for r in range(2, ws.max_row + 1)]
        self.assertEqual(names, ['Aarav Patel'])
