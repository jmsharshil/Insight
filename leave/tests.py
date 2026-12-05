import tempfile
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from auth_user.models import Organization, User
from branch.models import Branch
from leave.models import LeaveApplication, LeaveBalance


class EmployeeLeaveTimingPolicyTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.organization = Organization.objects.create(name='Leave Policy Test Org')
        self.branch = Branch.objects.create(
            name='Leave Policy Test Branch',
            address='123 Main Street',
            city='Ahmedabad',
            state='Gujarat',
            pincode='380001',
            phone='9876543210',
            email='leave-branch@example.com',
            organization=self.organization,
        )
        self.media_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.media_dir.cleanup)
        media_override = override_settings(MEDIA_ROOT=self.media_dir.name)
        media_override.enable()
        self.addCleanup(media_override.disable)
        self.user_count = 0

    def make_user(self, role, employment_type='full_time'):
        self.user_count += 1
        return User.objects.create_user(
            username=f'leave-policy-user-{self.user_count}',
            email=f'leave-policy-user-{self.user_count}@example.com',
            password='password123',
            name='Leave Policy User',
            role=role,
            employment_type=employment_type,
            organization=self.organization,
            branch=self.branch,
        )

    def submit_leave(self, user, from_date, now, leave_type='casual', supporting_document=None):
        self.client.force_authenticate(user=user)
        payload = {
            'leave_type': leave_type,
            'from_date': from_date,
            'to_date': from_date,
            'reason': 'Leave policy test',
        }
        if supporting_document:
            payload['supporting_document'] = supporting_document
        request_format = 'multipart' if supporting_document else 'json'
        with (
            patch('leave.views.timezone.now', return_value=now),
            patch('leave.views.notify'),
            patch('leave.utils.get_initial_approver_roles', return_value=[]),
        ):
            return self.client.post('/api/v1/leave/', payload, format=request_format)

    def test_friday_noon_cutoff_applies_only_to_selected_roles(self):
        friday_noon = timezone.make_aware(datetime(2026, 12, 4, 12, 0))
        cutoff_roles = [
            ('faculty', 'full_time'),
            ('exam_supervisor', 'visiting'),
            ('paper_checker', 'full_time'),
        ]

        before_deadline = self.submit_leave(
            self.make_user('faculty'),
            '2026-12-07',
            timezone.make_aware(datetime(2026, 12, 4, 11, 59)),
        )
        self.assertEqual(before_deadline.status_code, 201)

        for role, employment_type in cutoff_roles:
            with self.subTest(role=role, employment_type=employment_type):
                response = self.submit_leave(
                    self.make_user(role, employment_type),
                    '2026-12-07',
                    friday_noon,
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn('before 12:00 PM', response.data['message'])

        full_time_supervisor = self.make_user('exam_supervisor', 'full_time')
        response = self.submit_leave(
            full_time_supervisor,
            '2026-12-07',
            friday_noon,
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(LeaveApplication.objects.filter(applied_by=full_time_supervisor).count(), 1)

    def test_other_staff_need_three_days_notice_when_no_policy_exists(self):
        staff_user = self.make_user('accountant')
        wednesday = timezone.make_aware(datetime(2026, 12, 2, 9, 0))

        too_soon = self.submit_leave(staff_user, '2026-12-04', wednesday)
        self.assertEqual(too_soon.status_code, 400)
        self.assertIn('at least 3 days', too_soon.data['message'])

        enough_notice = self.submit_leave(staff_user, '2026-12-05', wednesday)
        self.assertEqual(enough_notice.status_code, 201)

    def test_sick_leave_bypasses_notice_and_cutoff_but_always_requires_proof(self):
        staff_user = self.make_user('paper_checker')
        LeaveBalance.objects.update_or_create(
            user=staff_user,
            leave_type='sick',
            year=2026,
            defaults={
                'total_days': Decimal('5'),
                'used_days': Decimal('0'),
            },
        )
        after_friday_cutoff = timezone.make_aware(datetime(2026, 12, 4, 12, 1))

        without_proof = self.submit_leave(
            staff_user,
            '2026-12-07',
            after_friday_cutoff,
            leave_type='sick',
        )
        self.assertEqual(without_proof.status_code, 400)
        self.assertIn('proof is required', without_proof.data['message'])

        with_proof = self.submit_leave(
            staff_user,
            '2026-12-07',
            after_friday_cutoff,
            leave_type='sick',
            supporting_document=SimpleUploadedFile(
                'medical-proof.pdf',
                b'test proof',
                content_type='application/pdf',
            ),
        )
        self.assertEqual(with_proof.status_code, 201)
