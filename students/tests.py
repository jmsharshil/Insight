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
