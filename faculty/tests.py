from datetime import date, time, timedelta
from unittest.mock import patch

from django.db.models import Model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from auth_user.models import Organization, User
from batches.models import Batch, BatchFaculty, Chapter, Course, Subject
from branch.models import Branch
from dashboard.services import _get_faculty_dashboard
from faculty.admin import SessionReportAdmin
from faculty.models import FacultyProfile, SessionReport
from faculty.views import (
    FacultyCheckoutSessionReportView,
    SessionDetailView,
    SessionListCreateView,
    SessionSummaryView,
)


class SessionReportFieldRemovalTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.org = Organization.objects.create(name='Test Org')
        with patch.object(
            Branch,
            'save',
            autospec=True,
            side_effect=lambda instance, *args, **kwargs: Model.save(instance, *args, **kwargs),
        ):
            self.branch = Branch.objects.create(
                name='Main Branch',
                organization=self.org,
                address='123 Main St',
                city='Ahmedabad',
                state='Gujarat',
                pincode='380001',
                phone='9876543210',
                email='main@example.com',
            )

        self.user = User.objects.create_user(
            username='session_faculty',
            email='session_faculty@example.com',
            password='test-password',
            name='Session Faculty',
            role='faculty',
            branch=self.branch,
            organization=self.org,
        )
        self.faculty = FacultyProfile.objects.create(
            user=self.user,
            branch=self.branch,
            qualification='CA',
            specialization='Accounting',
            joining_date=date(2026, 1, 1),
        )
        self.course = Course.objects.create(organization=self.org, name='CS Executive')
        self.subject = Subject.objects.create(organization=self.org, name='Company Law')
        self.batch = Batch.objects.create(
            organization=self.org,
            branch=self.branch,
            course=self.course,
            name='Batch A',
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
        )
        self.ch1 = Chapter.objects.create(subject=self.subject, name='Chapter 1', order=1, duration_hours=4)
        self.ch2 = Chapter.objects.create(subject=self.subject, name='Chapter 2', order=2, duration_hours=3)
        self.ch1.faculties.add(self.user)
        self.ch2.faculties.add(self.user)
        BatchFaculty.objects.create(batch=self.batch, faculty=self.faculty, subject=self.subject)

    def test_model_and_admin_exclude_removed_fields(self):
        field_names = {f.name for f in SessionReport._meta.get_fields()}
        self.assertNotIn('topics_covered', field_names)
        self.assertNotIn('completion_percentage', field_names)
        self.assertNotIn('topics_covered', SessionReportAdmin.list_display)
        self.assertNotIn('completion_percentage', SessionReportAdmin.list_display)

    def test_session_report_crud_summary_autofill_and_dashboard(self):
        # Create via POST /sessions/
        create_req = self.factory.post(
            '/api/v1/faculty/sessions/',
            {
                'batch_id': str(self.batch.id),
                'subject_id': str(self.subject.id),
                'chapter_covered': 'Chapter 1',
                'status': 'completed',
                'start_time': '09:00',
                'end_time': '10:30',
                'notes': 'Done',
            },
            format='json',
        )
        force_authenticate(create_req, user=self.user)
        create_resp = SessionListCreateView.as_view()(create_req)
        self.assertEqual(create_resp.status_code, 201)
        created_data = create_resp.data['data']
        self.assertNotIn('topics_covered', created_data)
        self.assertNotIn('completion_percentage', created_data)
        session_id = created_data['id']

        # List via GET /sessions/
        list_req = self.factory.get('/api/v1/faculty/sessions/?search=Chapter')
        force_authenticate(list_req, user=self.user)
        list_resp = SessionListCreateView.as_view()(list_req)
        self.assertEqual(list_resp.status_code, 200)

        # Update via PATCH /sessions/{id}/
        patch_req = self.factory.patch(
            f'/api/v1/faculty/sessions/{session_id}/',
            {'chapter_covered': 'Chapter 1 Revised', 'status': 'in_progress'},
            format='json',
        )
        force_authenticate(patch_req, user=self.user)
        patch_resp = SessionDetailView.as_view()(patch_req, session_id=session_id)
        self.assertEqual(patch_resp.status_code, 200)
        self.assertEqual(patch_resp.data['data']['chapter_covered'], 'Chapter 1 Revised')
        self.assertNotIn('topics_covered', patch_resp.data['data'])
        self.assertNotIn('completion_percentage', patch_resp.data['data'])

        # Summary via GET /sessions/summary/
        summary_req = self.factory.get('/api/v1/faculty/sessions/summary/')
        force_authenticate(summary_req, user=self.user)
        summary_resp = SessionSummaryView.as_view()(summary_req)
        self.assertEqual(summary_resp.status_code, 200)
        self.assertNotIn('avg_completion_percentage', summary_resp.data['data'])
        self.assertEqual(summary_resp.data['data']['total_sessions'], 1)

        # Autofill via GET /checkout-session-report/
        sr = SessionReport.objects.get(id=session_id)
        sr.session_date = timezone.localdate() - timedelta(days=1)
        sr.save()
        sr.chapters.set([self.ch1])

        autofill_req = self.factory.get('/api/v1/faculty/checkout-session-report/')
        force_authenticate(autofill_req, user=self.user)
        autofill_resp = FacultyCheckoutSessionReportView.as_view()(autofill_req)
        self.assertEqual(autofill_resp.status_code, 200)
        autofill_data = autofill_resp.data['data']
        self.assertNotIn('topics_covered', autofill_data)
        self.assertNotIn('completion_percentage', autofill_data)
        # Since previous session was in_progress, ch1 should be suggested again
        self.assertEqual(autofill_data['chapter_ids'], [str(self.ch1.id)])

        # Mark previous session completed -> next chapter (ch2) should be suggested
        sr.status = 'completed'
        sr.save()
        autofill_resp2 = FacultyCheckoutSessionReportView.as_view()(autofill_req)
        self.assertEqual(autofill_resp2.status_code, 200)
        self.assertEqual(autofill_resp2.data['data']['chapter_ids'], [str(self.ch2.id)])

        # Dashboard service works cleanly
        now = timezone.now()
        today = timezone.localdate()
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        dash = _get_faculty_dashboard(self.user, now, today, month_start)
        self.assertIn('kpis', dash)
        for item in dash['recent_sessions']:
            self.assertNotIn('completion_percentage', item)
        for item in dash['today_schedule']:
            self.assertNotIn('topics_covered', item)

    def test_chapter_completion_duration_and_delay_in_hours(self):
        # Chapter 1 has planned duration_hours = 4
        # Session 1: 2.5 hours (in_progress) -> completion = 2.5h, delay = 0.0h
        req1 = self.factory.post(
            '/api/v1/faculty/sessions/',
            {
                'batch_id': str(self.batch.id),
                'subject_id': str(self.subject.id),
                'chapter_ids': [str(self.ch1.id)],
                'status': 'in_progress',
                'start_time': '09:00',
                'end_time': '11:30',
            },
            format='json',
        )
        force_authenticate(req1, user=self.user)
        resp1 = SessionListCreateView.as_view()(req1)
        self.assertEqual(resp1.status_code, 201)
        d1 = resp1.data['data']
        self.assertEqual(d1['chapter_covered'], 'Chapter 1')
        self.assertEqual(d1['chapter_ids'], [str(self.ch1.id)])
        self.assertEqual(d1['duration_hours'], 2.5)
        self.assertEqual(d1['chapter_planned_duration_hours'], 4.0)
        self.assertEqual(d1['chapter_completion_duration_hours'], 2.5)
        self.assertEqual(d1['chapter_completion_delay_hours'], 0.0)
        self.assertFalse(d1['is_delayed'])

        # Session 2: 3.0 hours (completed) via chapter_covered name fallback -> total = 5.5h, delay = 1.5h
        req2 = self.factory.post(
            '/api/v1/faculty/sessions/',
            {
                'batch_id': str(self.batch.id),
                'subject_id': str(self.subject.id),
                'chapter_covered': 'Chapter 1',
                'status': 'completed',
                'start_time': '13:00',
                'end_time': '16:00',
            },
            format='json',
        )
        force_authenticate(req2, user=self.user)
        resp2 = SessionListCreateView.as_view()(req2)
        self.assertEqual(resp2.status_code, 201)
        d2 = resp2.data['data']
        self.assertEqual(d2['duration_hours'], 3.0)
        self.assertEqual(d2['chapter_planned_duration_hours'], 4.0)
        self.assertEqual(d2['chapter_completion_duration_hours'], 5.5)
        self.assertEqual(d2['chapter_completion_delay_hours'], 1.5)
        self.assertTrue(d2['is_delayed'])
        self.assertEqual(len(d2['chapter_progress']), 1)
        self.assertEqual(d2['chapter_progress'][0]['delay_hours'], 1.5)

        # GET /sessions/ and GET /sessions/{id}/ return the calculated hours and delay
        list_req = self.factory.get('/api/v1/faculty/sessions/')
        force_authenticate(list_req, user=self.user)
        list_resp = SessionListCreateView.as_view()(list_req)
        self.assertEqual(list_resp.status_code, 200)
        results = list_resp.data['data']
        self.assertEqual(len(results), 2)
        for item in results:
            self.assertEqual(item['chapter_planned_duration_hours'], 4.0)
            self.assertEqual(item['chapter_completion_duration_hours'], 5.5)
            self.assertEqual(item['chapter_completion_delay_hours'], 1.5)
            self.assertTrue(item['is_delayed'])

        detail_req = self.factory.get(f"/api/v1/faculty/sessions/{d2['id']}/")
        force_authenticate(detail_req, user=self.user)
        detail_resp = SessionDetailView.as_view()(detail_req, session_id=d2['id'])
        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp.data['data']['chapter_completion_duration_hours'], 5.5)
        self.assertEqual(detail_resp.data['data']['chapter_completion_delay_hours'], 1.5)

        # PATCH session 2 end_time to 14:00 (1.0h) -> total = 3.5h, delay = 0.0h
        patch_req = self.factory.patch(
            f"/api/v1/faculty/sessions/{d2['id']}/",
            {'end_time': '14:00'},
            format='json',
        )
        force_authenticate(patch_req, user=self.user)
        patch_resp = SessionDetailView.as_view()(patch_req, session_id=d2['id'])
        self.assertEqual(patch_resp.status_code, 200)
        self.assertEqual(patch_resp.data['data']['chapter_completion_duration_hours'], 3.5)
        self.assertEqual(patch_resp.data['data']['chapter_completion_delay_hours'], 0.0)
        self.assertFalse(patch_resp.data['data']['is_delayed'])

    def test_multi_chapter_split_zero_duration_and_batch_isolation(self):
        # Chapter with 0 planned duration should never show delay
        ch_zero = Chapter.objects.create(subject=self.subject, name='Chapter Zero', order=3, duration_hours=0)
        sr_zero = SessionReport.objects.create(
            faculty=self.faculty,
            branch=self.branch,
            batch=self.batch,
            subject=self.subject,
            session_date=timezone.localdate(),
            chapter_covered='Chapter Zero',
            status='completed',
            start_time=time(9, 0),
            end_time=time(11, 0),
        )
        sr_zero.chapters.set([ch_zero])

        detail_req = self.factory.get(f'/api/v1/faculty/sessions/{sr_zero.id}/')
        force_authenticate(detail_req, user=self.user)
        detail_resp = SessionDetailView.as_view()(detail_req, session_id=sr_zero.id)
        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp.data['data']['chapter_completion_duration_hours'], 2.0)
        self.assertEqual(detail_resp.data['data']['chapter_completion_delay_hours'], 0.0)
        self.assertFalse(detail_resp.data['data']['is_delayed'])

        # Another batch's session for ch1 should not affect self.batch's calculation
        other_batch = Batch.objects.create(
            organization=self.org,
            branch=self.branch,
            course=self.course,
            name='Batch B',
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
        )
        sr_other = SessionReport.objects.create(
            faculty=self.faculty,
            branch=self.branch,
            batch=other_batch,
            subject=self.subject,
            session_date=timezone.localdate(),
            chapter_covered='Chapter 1',
            status='completed',
            start_time=time(9, 0),
            end_time=time(15, 0),  # 6 hours on Batch B
        )
        sr_other.chapters.set([self.ch1])

        # Multi-chapter session on self.batch: 4 hours split across ch1 (planned 4h) & ch2 (planned 3h) -> 2h each
        sr_multi = SessionReport.objects.create(
            faculty=self.faculty,
            branch=self.branch,
            batch=self.batch,
            subject=self.subject,
            session_date=timezone.localdate(),
            chapter_covered='Chapter 1, Chapter 2',
            status='completed',
            start_time=time(10, 0),
            end_time=time(14, 0),  # 4 hours -> 2h ch1, 2h ch2
        )
        sr_multi.chapters.set([self.ch1, self.ch2])

        # Plus 2 hours solely on ch2 -> ch2 total = 4h vs planned 3h => 1h delay; ch1 total = 2h vs 4h => 0h delay
        sr_ch2 = SessionReport.objects.create(
            faculty=self.faculty,
            branch=self.branch,
            batch=self.batch,
            subject=self.subject,
            session_date=timezone.localdate(),
            chapter_covered='Chapter 2',
            status='completed',
            start_time=time(15, 0),
            end_time=time(17, 0),
        )
        sr_ch2.chapters.set([self.ch2])

        multi_req = self.factory.get(f'/api/v1/faculty/sessions/{sr_multi.id}/')
        force_authenticate(multi_req, user=self.user)
        multi_resp = SessionDetailView.as_view()(multi_req, session_id=sr_multi.id)
        self.assertEqual(multi_resp.status_code, 200)
        md = multi_resp.data['data']
        self.assertEqual(md['chapter_planned_duration_hours'], 7.0)
        self.assertEqual(md['chapter_completion_duration_hours'], 6.0)
        self.assertEqual(md['chapter_completion_delay_hours'], 1.0)
        self.assertTrue(md['is_delayed'])
        by_ch = {p['chapter_name']: p for p in md['chapter_progress']}
        self.assertEqual(by_ch['Chapter 1']['completion_duration_hours'], 2.0)
        self.assertEqual(by_ch['Chapter 1']['delay_hours'], 0.0)
        self.assertEqual(by_ch['Chapter 2']['completion_duration_hours'], 4.0)
        self.assertEqual(by_ch['Chapter 2']['delay_hours'], 1.0)


class SessionReportPYQNotificationTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.org = Organization.objects.create(name='PYQ Test Org')
        with patch.object(
            Branch,
            'save',
            autospec=True,
            side_effect=lambda instance, *args, **kwargs: Model.save(instance, *args, **kwargs),
        ):
            self.branch = Branch.objects.create(
                name='PYQ Branch',
                organization=self.org,
                address='123 Main St',
                city='Ahmedabad',
                state='Gujarat',
                pincode='380001',
                phone='9876543210',
                email='pyq@example.com',
            )

        self.super_admin = User.objects.create_user(
            username='pyq_super_admin',
            email='pyq_sa@example.com',
            password='test-password',
            name='Super Admin',
            role='super_admin',
            organization=self.org,
            is_active=True,
        )
        self.faculty_user = User.objects.create_user(
            username='pyq_faculty',
            email='pyq_faculty@example.com',
            password='test-password',
            name='Prof. Mehta',
            role='faculty',
            branch=self.branch,
            organization=self.org,
            is_active=True,
        )
        self.faculty = FacultyProfile.objects.create(
            user=self.faculty_user,
            branch=self.branch,
            qualification='CS',
            specialization='Law',
            joining_date=date(2026, 1, 1),
        )
        self.course = Course.objects.create(organization=self.org, name='CS Executive')
        self.subject = Subject.objects.create(organization=self.org, name='Company Law')
        self.batch = Batch.objects.create(
            organization=self.org,
            branch=self.branch,
            course=self.course,
            name='Batch PYQ',
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
        )
        self.ch1 = Chapter.objects.create(subject=self.subject, name='Chapter 1', order=1, duration_hours=4)
        BatchFaculty.objects.create(batch=self.batch, faculty=self.faculty, subject=self.subject)

    @patch('chat.notifications.send_system_notification')
    def test_in_progress_allows_null_pyq_and_does_not_notify(self, mock_notify):
        req = self.factory.post(
            '/api/v1/faculty/sessions/',
            {
                'batch_id': str(self.batch.id),
                'subject_id': str(self.subject.id),
                'chapter_ids': [str(self.ch1.id)],
                'status': 'in_progress',
                'start_time': '09:00',
                'end_time': '10:30',
            },
            format='json',
        )
        force_authenticate(req, user=self.faculty_user)
        resp = SessionListCreateView.as_view()(req)
        self.assertEqual(resp.status_code, 201)
        data = resp.data['data']
        self.assertIsNone(data['pyq_discussed'])
        self.assertIsNone(data['pyq_discussed_display'])
        mock_notify.assert_not_called()

    @patch('chat.notifications.send_system_notification')
    def test_completed_notifies_super_admin_with_pyq_yes_and_no(self, mock_notify):
        # 1. Completed with PYQ = "yes"
        req_yes = self.factory.post(
            '/api/v1/faculty/sessions/',
            {
                'batch_id': str(self.batch.id),
                'subject_id': str(self.subject.id),
                'chapter_ids': [str(self.ch1.id)],
                'status': 'completed',
                'pyq_discussed': 'yes',
                'start_time': '09:00',
                'end_time': '10:30',
            },
            format='json',
        )
        force_authenticate(req_yes, user=self.faculty_user)
        resp_yes = SessionListCreateView.as_view()(req_yes)
        self.assertEqual(resp_yes.status_code, 201)
        self.assertIs(resp_yes.data['data']['pyq_discussed'], True)
        self.assertEqual(resp_yes.data['data']['pyq_discussed_display'], 'Yes')

        mock_notify.assert_called_once()
        kwargs = mock_notify.call_args.kwargs
        self.assertEqual(kwargs['user_id'], str(self.super_admin.id))
        self.assertIn('Prof. Mehta', kwargs['body'])
        self.assertIn('Chapter 1', kwargs['body'])
        self.assertIn('PYQ discussed: Yes', kwargs['body'])
        self.assertEqual(kwargs['metadata']['type'], 'session_report_completed')
        self.assertIs(kwargs['metadata']['pyq_discussed'], True)

        # 2. Completed with PYQ = "no"
        mock_notify.reset_mock()
        req_no = self.factory.post(
            '/api/v1/faculty/sessions/',
            {
                'batch_id': str(self.batch.id),
                'subject_id': str(self.subject.id),
                'chapter_covered': 'Chapter 1',
                'status': 'completed',
                'pyq_discussed': 'no',
                'start_time': '11:00',
                'end_time': '12:00',
            },
            format='json',
        )
        force_authenticate(req_no, user=self.faculty_user)
        resp_no = SessionListCreateView.as_view()(req_no)
        self.assertEqual(resp_no.status_code, 201)
        self.assertIs(resp_no.data['data']['pyq_discussed'], False)
        self.assertEqual(resp_no.data['data']['pyq_discussed_display'], 'No')
        mock_notify.assert_called_once()
        self.assertIn('PYQ discussed: No', mock_notify.call_args.kwargs['body'])

    @patch('chat.notifications.send_system_notification')
    def test_patch_to_completed_notifies_once_and_non_status_edits_do_not_renotify(self, mock_notify):
        sr = SessionReport.objects.create(
            faculty=self.faculty,
            branch=self.branch,
            batch=self.batch,
            subject=self.subject,
            session_date=timezone.localdate(),
            chapter_covered='Chapter 1',
            status='in_progress',
            start_time=time(9, 0),
            end_time=time(10, 0),
        )

        # Transition to completed with pyq_discussed=True -> notifies super admin
        patch_req = self.factory.patch(
            f'/api/v1/faculty/sessions/{sr.id}/',
            {'status': 'completed', 'pyq_discussed': True},
            format='json',
        )
        force_authenticate(patch_req, user=self.faculty_user)
        patch_resp = SessionDetailView.as_view()(patch_req, session_id=sr.id)
        self.assertEqual(patch_resp.status_code, 200)
        self.assertIs(patch_resp.data['data']['pyq_discussed'], True)
        mock_notify.assert_called_once()
        self.assertIn('PYQ discussed: Yes', mock_notify.call_args.kwargs['body'])

        # Editing notes only on an already completed report should NOT re-notify
        mock_notify.reset_mock()
        patch_notes_req = self.factory.patch(
            f'/api/v1/faculty/sessions/{sr.id}/',
            {'notes': 'Updated notes only'},
            format='json',
        )
        force_authenticate(patch_notes_req, user=self.faculty_user)
        patch_notes_resp = SessionDetailView.as_view()(patch_notes_req, session_id=sr.id)
        self.assertEqual(patch_notes_resp.status_code, 200)
        mock_notify.assert_not_called()

    def test_super_admin_allowlist_permits_session_report_completed(self):
        from chat.notifications import is_notification_allowed_for_super_admin

        self.assertTrue(
            is_notification_allowed_for_super_admin(
                'system',
                {'type': 'session_report_completed', 'session_report_id': 'sr-1', 'pyq_discussed': True},
            )
        )
