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

    def make_user(self, role, employment_type='full_time', additional_roles=None):
        self.user_count += 1
        return User.objects.create_user(
            username=f'leave-policy-user-{self.user_count}',
            email=f'leave-policy-user-{self.user_count}@example.com',
            password='password123',
            name='Leave Policy User',
            role=role,
            employment_type=employment_type,
            additional_roles=additional_roles or [],
            organization=self.organization,
            branch=self.branch,
        )

    def ensure_balance(self, user, leave_type, year=2026, total_days='10'):
        LeaveBalance.objects.update_or_create(
            user=user,
            leave_type=leave_type,
            year=year,
            defaults={
                'total_days': Decimal(total_days),
                'used_days': Decimal('0'),
            },
        )

    def submit_leave(self, user, from_date, now, leave_type='casual', to_date=None, supporting_document=None):
        self.client.force_authenticate(user=user)
        payload = {
            'leave_type': leave_type,
            'from_date': from_date,
            'to_date': to_date or from_date,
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

    def test_friday_noon_cutoff_applies_to_faculty_primary_supervisor_and_paper_checker(self):
        before_cutoff = timezone.make_aware(datetime(2026, 12, 4, 11, 59))
        friday_noon = timezone.make_aware(datetime(2026, 12, 4, 12, 0))
        cutoff_roles = [
            ('faculty', 'full_time'),
            ('exam_supervisor', 'full_time'),
            ('exam_supervisor', 'visiting'),
            ('paper_checker', 'full_time'),
        ]

        # Before Friday 12:00 PM: allowed for next week (Mon Dec 7)
        before_deadline = self.submit_leave(
            self.make_user('faculty'),
            '2026-12-07',
            before_cutoff,
        )
        self.assertEqual(before_deadline.status_code, 201)

        # At/after Friday 12:00 PM: blocked for casual and paid leave across next week
        for role, employment_type in cutoff_roles:
            for leave_type in ('casual', 'paid'):
                for target_date in ('2026-12-07', '2026-12-08', '2026-12-11'):
                    with self.subTest(role=role, employment_type=employment_type, leave_type=leave_type, target_date=target_date):
                        user = self.make_user(role, employment_type)
                        if leave_type == 'paid':
                            self.ensure_balance(user, 'paid')
                        response = self.submit_leave(
                            user,
                            target_date,
                            friday_noon,
                            leave_type=leave_type,
                        )
                        self.assertEqual(response.status_code, 400)
                        self.assertIn('before 12:00 PM', response.data['message'])

            # Next-next week Monday (Dec 14) is allowed even after Friday 12:00 PM
            for leave_type in ('casual', 'paid'):
                with self.subTest(role=role, employment_type=employment_type, leave_type=leave_type, next_next_week=True):
                    user = self.make_user(role, employment_type)
                    if leave_type == 'paid':
                        self.ensure_balance(user, 'paid')
                    response = self.submit_leave(
                        user,
                        '2026-12-14',
                        friday_noon,
                        leave_type=leave_type,
                    )
                    self.assertEqual(response.status_code, 201)

    def test_friday_cutoff_blocks_same_week_casual_and_paid_leave(self):
        monday_morning = timezone.make_aware(datetime(2026, 12, 7, 10, 0))
        faculty = self.make_user('faculty')
        self.ensure_balance(faculty, 'paid')

        # Tuesday of the same week -> previous Friday 12 PM already passed -> blocked
        same_week_casual = self.submit_leave(faculty, '2026-12-08', monday_morning, leave_type='casual')
        self.assertEqual(same_week_casual.status_code, 400)
        self.assertIn('before 12:00 PM', same_week_casual.data['message'])

        same_week_paid = self.submit_leave(faculty, '2026-12-08', monday_morning, leave_type='paid')
        self.assertEqual(same_week_paid.status_code, 400)
        self.assertIn('before 12:00 PM', same_week_paid.data['message'])

        # Next week Monday (Dec 14) -> cutoff is Fri Dec 11 12 PM -> allowed
        next_week_allowed = self.submit_leave(faculty, '2026-12-14', monday_morning, leave_type='casual')
        self.assertEqual(next_week_allowed.status_code, 201)

    def test_secondary_role_faculty_supervisor_or_paper_checker_enforces_friday_cutoff(self):
        before_cutoff = timezone.make_aware(datetime(2026, 12, 4, 11, 59))
        friday_noon = timezone.make_aware(datetime(2026, 12, 4, 12, 0))

        for secondary_role in ('faculty', 'exam_supervisor', 'paper_checker'):
            for leave_type in ('casual', 'paid'):
                with self.subTest(secondary_role=secondary_role, leave_type=leave_type, phase='blocked_next_week'):
                    user = self.make_user('accountant', additional_roles=[secondary_role])
                    if leave_type == 'paid':
                        self.ensure_balance(user, 'paid')
                    blocked = self.submit_leave(user, '2026-12-07', friday_noon, leave_type=leave_type)
                    self.assertEqual(blocked.status_code, 400)
                    self.assertIn('before 12:00 PM', blocked.data['message'])

                with self.subTest(secondary_role=secondary_role, leave_type=leave_type, phase='allowed_before_cutoff'):
                    user = self.make_user('accountant', additional_roles=[secondary_role])
                    if leave_type == 'paid':
                        self.ensure_balance(user, 'paid')
                    allowed_before = self.submit_leave(user, '2026-12-07', before_cutoff, leave_type=leave_type)
                    self.assertEqual(allowed_before.status_code, 201)

                with self.subTest(secondary_role=secondary_role, leave_type=leave_type, phase='allowed_next_next_week'):
                    user = self.make_user('accountant', additional_roles=[secondary_role])
                    if leave_type == 'paid':
                        self.ensure_balance(user, 'paid')
                    allowed_later = self.submit_leave(user, '2026-12-14', friday_noon, leave_type=leave_type)
                    self.assertEqual(allowed_later.status_code, 201)

        # Staff with an unrelated secondary role still uses the 3-day advance notice rule
        other_staff = self.make_user('accountant', additional_roles=['front_desk'])
        allowed_other = self.submit_leave(other_staff, '2026-12-07', friday_noon)
        self.assertEqual(allowed_other.status_code, 201)
        too_soon_other = self.submit_leave(other_staff, '2026-12-05', friday_noon)
        self.assertEqual(too_soon_other.status_code, 400)
        self.assertIn('at least 3 days', too_soon_other.data['message'])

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
        self.ensure_balance(staff_user, 'sick', total_days='5')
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

    def test_patch_leave_dates_enforces_friday_cutoff(self):
        friday_before = timezone.make_aware(datetime(2026, 12, 4, 11, 30))
        friday_after = timezone.make_aware(datetime(2026, 12, 4, 12, 15))
        supervisor = self.make_user('exam_supervisor', 'full_time')

        created = self.submit_leave(supervisor, '2026-12-14', friday_before, leave_type='casual')
        self.assertEqual(created.status_code, 201)
        leave_id = created.data['data']['id']

        self.client.force_authenticate(user=supervisor)
        with patch('leave.views.timezone.now', return_value=friday_after):
            # Moving date into locked next week -> blocked
            blocked_patch = self.client.patch(
                f'/api/v1/leave/{leave_id}/',
                {'from_date': '2026-12-08', 'to_date': '2026-12-08'},
                format='json',
            )
            self.assertEqual(blocked_patch.status_code, 400)
            self.assertIn('before 12:00 PM', blocked_patch.data['message'])

            # Updating reason only -> allowed
            reason_patch = self.client.patch(
                f'/api/v1/leave/{leave_id}/',
                {'reason': 'Updated reason'},
                format='json',
            )
            self.assertEqual(reason_patch.status_code, 200)
