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
                    'cseet_percentage': '76.00',
                    'cs_executive_percentage': '82.50',
                    'cs_professional_percentage': '91.00',
                },
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.admission.refresh_from_db()
        self.assertEqual(str(self.admission.twelfth_percentage), '89.50')
        self.assertEqual(str(self.admission.twelfth_percentile), '93.25')
        self.assertEqual(str(self.admission.cseet_percentage), '76.00')
        self.assertEqual(str(self.admission.cs_executive_percentage), '82.50')
        self.assertEqual(str(self.admission.cs_professional_percentage), '91.00')

        invalid_response = self.client.patch(
            self.url,
            {'admission': {'cseet_percentage': '100.01'}},
            format='json',
        )
        self.assertEqual(invalid_response.status_code, 400)
        self.admission.refresh_from_db()
        self.assertEqual(str(self.admission.cseet_percentage), '76.00')
