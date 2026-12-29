import datetime
from unittest.mock import MagicMock, patch

from django.db.models import Model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from auth_user.models import Organization, User
from branch.models import Branch
from leads.models import (
    SalesDailyActivity,
    SalesDailyActivityTiming,
    SalesDailyPlan,
    SalesPlanReminder,
)
from leads.utils import (
    handle_sales_plan_whatsapp_approval,
    send_sales_plan_contact_approval_whatsapp,
)


SENSITIVE_DETAIL_KEYS = {
    'place',
    'description',
    'location_link',
    'seminar_details',
    'seminar_given_by',
    'seminar_reference_by',
    'target_name',
    'target_number',
    'contact_name',
    'contact_number',
    'contact_approval_status',
    'contact_responded_at',
    'students_expected',
    'students_attended',
    'activities',
    'custom_reminders',
    'photos',
    'user_phone',
    'user_email',
}


class SalesCalendarAPITests(TestCase):
    def setUp(self):
        self.blob_upload_patcher = patch('auditlog.blob_service.upload_log_file', return_value=True)
        self.blob_upload_patcher.start()
        self.wa_patcher = patch('chat.notifications.send_whatsapp_text', return_value=None)
        self.wa_patcher.start()

        self.client = APIClient()
        self.org = Organization.objects.create(name="Calendar Test Org")
        with patch.object(
            Branch,
            'save',
            autospec=True,
            side_effect=lambda instance, *args, **kwargs: Model.save(instance, *args, **kwargs),
        ):
            self.branch = Branch.objects.create(
                name="HQ Branch",
                organization=self.org,
                latitude=23.0225,
                longitude=72.5714,
                allowed_radius_meters=500,
            )

        self.admin = User.objects.create_user(
            username="cal_super_admin",
            email="cal_admin@test.com",
            password="password123",
            role="super_admin",
            organization=self.org,
            branch=self.branch,
            name="Admin User",
            is_active=True,
        )
        self.cmo = User.objects.create_user(
            username="cal_cmo",
            email="cal_cmo@test.com",
            password="password123",
            role="cmo",
            organization=self.org,
            branch=self.branch,
            name="CMO User",
            is_active=True,
        )
        self.branch_manager = User.objects.create_user(
            username="cal_bm",
            email="cal_bm@test.com",
            password="password123",
            role="branch_manager",
            organization=self.org,
            branch=self.branch,
            name="Branch Manager",
            is_active=True,
        )
        self.sales_senior = User.objects.create_user(
            username="cal_sales_senior",
            email="cal_senior@test.com",
            password="password123",
            role="sales_senior_executive",
            organization=self.org,
            branch=self.branch,
            name="Senior Sales",
            is_active=True,
        )
        self.sales1 = User.objects.create_user(
            username="cal_sales1",
            email="cal_sales1@test.com",
            password="password123",
            role="sales_executive",
            organization=self.org,
            branch=self.branch,
            name="Rahul Sales",
            phone="9876543210",
            is_active=True,
        )
        self.sales2 = User.objects.create_user(
            username="cal_sales2",
            email="cal_sales2@test.com",
            password="password123",
            role="sales_executive",
            organization=self.org,
            branch=self.branch,
            name="Priya Sales",
            phone="9876543211",
            is_active=True,
        )
        self.faculty_no_cal = User.objects.create_user(
            username="cal_faculty_no",
            email="cal_faculty_no@test.com",
            password="password123",
            role="faculty",
            organization=self.org,
            branch=self.branch,
            name="Faculty Without Calendar",
            is_active=True,
        )
        self.faculty_with_cal = User.objects.create_user(
            username="cal_faculty_yes",
            email="cal_faculty_yes@test.com",
            password="password123",
            role="faculty",
            organization=self.org,
            branch=self.branch,
            name="Faculty With Calendar",
            accessible_modules=['timetable', 'attendance', 'calendar'],
            is_active=True,
        )

        # 1. Single-day Seminar on 2026-12-10 by sales1
        self.seminar_plan = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=datetime.date(2026, 12, 10),
            type="Seminar",
            start_time=datetime.time(10, 0),
            end_time=datetime.time(12, 0),
            place="St. Xavier High School",
            description="CS career guidance seminar",
            status="confirmed",
            contact_approval_status="confirmed",
            self_vehicle=True,
        )
        self.seminar_activity = SalesDailyActivity.objects.create(
            user=self.sales1,
            plan=self.seminar_plan,
            activity_date=datetime.date(2026, 12, 10),
            name="Morning CS Seminar",
            status="pending",
            students_expected=150,
            students_attended=135,
            standard="12th",
            board="cbse",
            medium="english",
            seminar_reference_by="Prof. Mehta",
            seminar_given_by="CS Amit Patel",
            target_name="Principal Desai",
            target_number="9998887776",
            location_link="https://maps.google.com/?q=stxavier",
            notes="Projector required",
        )
        SalesPlanReminder.objects.create(
            plan=self.seminar_plan,
            reminder_time=timezone.make_aware(datetime.datetime(2026, 12, 9, 18, 0)),
            purpose="Confirm auditorium setup",
        )

        # 2. Multi-day Exhibition spanning Nov 30 -> Dec 2 by sales2 with per-day timings
        self.exhibition_plan = SalesDailyPlan.objects.create(
            user=self.sales2,
            plan_date=datetime.date(2026, 11, 30),
            type="Education Fair",
            start_time=datetime.time(9, 0),
            end_time=datetime.time(18, 0),
            place="Gujarat University Hall",
            description="3-day education fair stall",
            status="scheduled",
        )
        self.exhibition_activity = SalesDailyActivity.objects.create(
            user=self.sales2,
            plan=self.exhibition_plan,
            activity_date=datetime.date(2026, 11, 30),
            from_date=datetime.date(2026, 11, 30),
            to_date=datetime.date(2026, 12, 2),
            name="GU Education Fair",
            status="ongoing",
            students_expected=500,
        )
        SalesDailyActivityTiming.objects.create(
            activity=self.exhibition_activity,
            date=datetime.date(2026, 12, 1),
            start_time=datetime.time(9, 30),
            end_time=datetime.time(17, 30),
        )
        SalesDailyActivityTiming.objects.create(
            activity=self.exhibition_activity,
            date=datetime.date(2026, 12, 2),
            start_time=datetime.time(10, 0),
            end_time=datetime.time(16, 0),
        )

        # 3. Second event on 2026-12-10 by sales2
        self.visit_plan = SalesDailyPlan.objects.create(
            user=self.sales2,
            plan_date=datetime.date(2026, 12, 10),
            type="School Visit",
            start_time=datetime.time(14, 0),
            end_time=datetime.time(15, 30),
            place="Navrachana School",
            description="Principal meeting",
            status="scheduled",
        )

        # 4. Cancelled event on 2026-12-15 (hidden by default)
        self.cancelled_plan = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=datetime.date(2026, 12, 15),
            type="Seminar",
            start_time=datetime.time(11, 0),
            end_time=datetime.time(12, 0),
            place="Cancelled School",
            status="cancelled",
        )

        # 5. Rejected event on 2026-12-16 (also hidden by default)
        self.rejected_plan = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=datetime.date(2026, 12, 16),
            type="Meeting",
            start_time=datetime.time(11, 0),
            end_time=datetime.time(12, 0),
            place="Rejected School",
            status="rejected",
            contact_approval_status="rejected",
        )

        # 6. Standalone activity (no plan) on 2026-12-20
        self.standalone_activity = SalesDailyActivity.objects.create(
            user=self.sales1,
            plan=None,
            activity_date=datetime.date(2026, 12, 20),
            name="Coaching Tie-up Meeting",
            status="pending",
            target_name="Mr. Shah",
            notes="Discuss batch collaboration",
        )

        # 7. Auto-created "Daily Field Operations" container on 2026-12-10 (excluded)
        self.daily_ops = SalesDailyActivity.objects.create(
            user=self.sales1,
            plan=None,
            activity_date=datetime.date(2026, 12, 10),
            name="Daily Field Operations",
            status="ongoing",
        )

    def tearDown(self):
        self.blob_upload_patcher.stop()
        self.wa_patcher.stop()

    def test_calendar_rbac_accessible_modules_tick_and_untick(self):
        # Faculty without calendar module -> 403
        self.client.force_authenticate(user=self.faculty_no_cal)
        r_denied = self.client.get('/api/v1/sales/calendar/?month=2026-12')
        self.assertEqual(r_denied.status_code, status.HTTP_403_FORBIDDEN)

        # Faculty with 'calendar' ticked in accessible_modules -> 200 (restricted view)
        self.client.force_authenticate(user=self.faculty_with_cal)
        r_allowed = self.client.get('/api/v1/sales/calendar/?month=2026-12')
        self.assertEqual(r_allowed.status_code, status.HTTP_200_OK)
        self.assertFalse(r_allowed.json()['can_view_details'])
        self.assertEqual(r_allowed.json()['total_events'], 4)

        # Sales user with 'calendar' explicitly unticked -> 403
        self.sales1.accessible_modules = ['crm', 'attendance', 'payroll']
        self.sales1.save(update_fields=['accessible_modules'])
        self.client.force_authenticate(user=self.sales1)
        r_unticked = self.client.get('/api/v1/sales/calendar/?month=2026-12')
        self.assertEqual(r_unticked.status_code, status.HTTP_403_FORBIDDEN)

    def test_monthly_calendar_admin_sees_all_active_events_and_hides_cancelled_and_rejected(self):
        self.client.force_authenticate(user=self.admin)
        resp = self.client.get('/api/v1/sales/calendar/?year=2026&month=12')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        data = resp.json()
        self.assertTrue(data['can_view_details'])
        self.assertEqual(data['total_events'], 4)
        self.assertEqual(
            data['dates_with_events'],
            ['2026-12-01', '2026-12-02', '2026-12-10', '2026-12-20'],
        )
        self.assertNotIn('2026-12-15', data['days'])
        self.assertNotIn('2026-12-16', data['days'])

        # Filtering explicitly by status=rejected shows rejected plan
        resp_rej = self.client.get('/api/v1/sales/calendar/?month=2026-12&status=rejected')
        self.assertEqual(resp_rej.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_rej.json()['dates_with_events'], ['2026-12-16'])

    def test_monthly_calendar_all_sales_roles_see_full_team_calendar_with_only_name_and_timing(self):
        for sales_user in (self.sales1, self.sales_senior):
            self.client.force_authenticate(user=sales_user)
            resp = self.client.get('/api/v1/sales/calendar/?month=2026-12')
            self.assertEqual(resp.status_code, status.HTTP_200_OK)

            data = resp.json()
            self.assertFalse(data['can_view_details'])
            self.assertEqual(data['total_events'], 4)
            dec10_events = data['days']['2026-12-10']['events']
            self.assertEqual(len(dec10_events), 2)

            seminar = dec10_events[0]
            self.assertEqual(seminar['name'], 'Morning CS Seminar')
            self.assertEqual(seminar['type'], 'Seminar')
            self.assertEqual(seminar['title'], 'Seminar')
            self.assertEqual(seminar['start_time'], '10:00:00')
            self.assertEqual(seminar['end_time'], '12:00:00')
            self.assertEqual(seminar['status'], 'confirmed')
            self.assertFalse(seminar['can_view_details'])
            self.assertTrue(SENSITIVE_DETAIL_KEYS.isdisjoint(seminar.keys()))

    def test_date_click_for_restricted_sales_user_returns_200_with_only_name_and_timing(self):
        self.client.force_authenticate(user=self.sales1)
        resp = self.client.get('/api/v1/sales/calendar/2026-12-10/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        data = resp.json()
        self.assertFalse(data['can_view_details'])
        self.assertEqual(data['total_events'], 2)
        for ev in data['events']:
            self.assertFalse(ev['can_view_details'])
            self.assertTrue(SENSITIVE_DETAIL_KEYS.isdisjoint(ev.keys()))

    def test_date_detail_for_admin_cmo_and_branch_manager_returns_full_details(self):
        for privileged_user in (self.admin, self.cmo, self.branch_manager):
            self.client.force_authenticate(user=privileged_user)
            resp = self.client.get('/api/v1/sales/calendar/2026-12-10/')
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
            data = resp.json()
            self.assertTrue(data['can_view_details'])
            seminar = data['events'][0]
            self.assertEqual(seminar['place'], 'St. Xavier High School')
            self.assertEqual(seminar['seminar_details']['target_name'], 'Principal Desai')
            self.assertEqual(seminar['seminar_details']['target_number'], '9998887776')
            self.assertEqual(seminar['contact_approval_status'], 'confirmed')

    @patch('leads.utils.send_sales_plan_contact_approval_whatsapp', return_value=True)
    @patch('leads.utils.notify_sales_event_change', return_value=None)
    def test_create_plan_with_target_number_sets_pending_approval_and_triggers_whatsapp(
        self, mock_notify, mock_send_wa
    ):
        self.client.force_authenticate(user=self.sales1)
        resp = self.client.post(
            '/api/v1/sales/plans/',
            {
                'plan_date': '2026-12-22',
                'type': 'Seminar',
                'start_time': '10:00:00',
                'end_time': '12:00:00',
                'place': 'Delhi Public School',
                'description': 'CS Career Seminar',
                'target_name': 'Principal Joshi',
                'target_number': '9825011223',
            },
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        data = resp.json()
        self.assertEqual(data['status'], 'pending_approval')
        self.assertEqual(data['contact_approval_status'], 'pending')
        self.assertEqual(data['activities'][0]['target_name'], 'Principal Joshi')
        self.assertEqual(data['activities'][0]['target_number'], '9825011223')
        mock_send_wa.assert_called_once()

    @patch('leads.utils.send_sales_plan_contact_approval_whatsapp', return_value=True)
    @patch('leads.utils.notify_sales_event_change', return_value=None)
    def test_create_plan_without_contact_number_stays_scheduled_no_whatsapp(
        self, mock_notify, mock_send_wa
    ):
        self.client.force_authenticate(user=self.sales1)
        resp = self.client.post(
            '/api/v1/sales/plans/',
            {
                'plan_date': '2026-12-23',
                'type': 'School Visit',
                'start_time': '11:00:00',
                'end_time': '12:30:00',
                'place': 'Local School',
            },
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        data = resp.json()
        self.assertEqual(data['status'], 'scheduled')
        self.assertEqual(data['contact_approval_status'], 'not_required')
        mock_send_wa.assert_not_called()

    @patch('chat.notifications.send_system_notification', return_value=None)
    @patch('chat.notifications.send_whatsapp_text', return_value=None)
    def test_whatsapp_contact_approve_sets_status_confirmed(self, mock_wa_text, mock_sys_notif):
        plan = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=datetime.date(2026, 12, 24),
            type='Seminar',
            start_time=datetime.time(10, 0),
            end_time=datetime.time(11, 30),
            place='Zydus School',
            status='pending_approval',
            contact_approval_status='pending',
        )
        SalesDailyActivity.objects.create(
            user=self.sales1,
            plan=plan,
            activity_date=plan.plan_date,
            name='Zydus CS Seminar',
            target_name='Mrs. Patel',
            target_number='9825099887',
        )

        # Unauthorized number should not confirm
        handled_unauth = handle_sales_plan_whatsapp_approval(
            '919000000000', f'sales_plan_approve:{plan.id}', 'Confirm'
        )
        self.assertTrue(handled_unauth)
        plan.refresh_from_db()
        self.assertEqual(plan.status, 'pending_approval')

        # Authorized contact number (with country code 91) approves via button payload
        handled = handle_sales_plan_whatsapp_approval(
            '919825099887', f'sales_plan_approve:{plan.id}', 'Confirm'
        )
        self.assertTrue(handled)
        plan.refresh_from_db()
        self.assertEqual(plan.status, 'confirmed')
        self.assertEqual(plan.contact_approval_status, 'confirmed')
        self.assertIsNotNone(plan.contact_responded_at)
        mock_sys_notif.assert_called_once()

    @patch('chat.notifications.send_system_notification', return_value=None)
    @patch('chat.notifications.send_whatsapp_text', return_value=None)
    def test_whatsapp_contact_reject_via_static_reply_sets_rejected_and_frees_slot(
        self, mock_wa_text, mock_sys_notif
    ):
        plan = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=datetime.date(2026, 12, 26),
            type='Meeting',
            start_time=datetime.time(15, 0),
            end_time=datetime.time(16, 0),
            place='Udgam School',
            status='pending_approval',
            contact_approval_status='pending',
        )
        act = SalesDailyActivity.objects.create(
            user=self.sales1,
            plan=plan,
            activity_date=plan.plan_date,
            name='Udgam Meeting',
            target_name='Mr. Shah',
            target_number='+91 98250 77665',
        )

        # Contact taps static "Reject" button (no UUID in payload)
        handled = handle_sales_plan_whatsapp_approval('919825077665', 'Reject', 'Reject')
        self.assertTrue(handled)
        plan.refresh_from_db()
        act.refresh_from_db()
        self.assertEqual(plan.status, 'rejected')
        self.assertEqual(plan.contact_approval_status, 'rejected')
        self.assertEqual(act.status, 'cancelled')

        # Rejected plan should NOT cause a time-slot conflict for a new plan at the same time
        replacement = SalesDailyPlan(
            user=self.sales1,
            plan_date=datetime.date(2026, 12, 26),
            type='Meeting',
            start_time=datetime.time(15, 0),
            end_time=datetime.time(16, 0),
            status='scheduled',
        )
        replacement.clean()  # Should not raise ValidationError

    def test_send_whatsapp_falls_back_to_interactive_buttons_if_template_fails(self):
        plan = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=datetime.date(2026, 12, 27),
            type='Seminar',
            start_time=datetime.time(10, 0),
            end_time=datetime.time(11, 0),
            place='Test School',
            status='pending_approval',
            contact_approval_status='pending',
        )
        SalesDailyActivity.objects.create(
            user=self.sales1,
            plan=plan,
            activity_date=plan.plan_date,
            name='Test Seminar',
            target_name='Principal',
            target_number='9825012345',
        )
        fake_sender = MagicMock()
        fake_sender.send_template.side_effect = RuntimeError("Template not yet approved")
        with patch('core.utils._get_sender', return_value=fake_sender):
            ok = send_sales_plan_contact_approval_whatsapp(plan)
        self.assertTrue(ok)
        fake_sender.send_template.assert_called_once()
        fake_sender.send_interactive_buttons.assert_called_once()
        kwargs = fake_sender.send_interactive_buttons.call_args.kwargs
        self.assertEqual(kwargs['to'], '9825012345')
        self.assertEqual(kwargs['buttons'][0]['id'], f'sales_plan_approve:{plan.id}')
        self.assertEqual(kwargs['buttons'][1]['id'], f'sales_plan_reject:{plan.id}')

    def test_send_whatsapp_uses_hardcoded_meta_template(self):
        plan = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=datetime.date(2026, 12, 28),
            type='Seminar',
            start_time=datetime.time(10, 0),
            end_time=datetime.time(11, 0),
            place='Test School',
            status='pending_approval',
            contact_approval_status='pending',
        )
        SalesDailyActivity.objects.create(
            user=self.sales1,
            plan=plan,
            activity_date=plan.plan_date,
            name='Test Seminar',
            target_name='Principal',
            target_number='9825012345',
        )
        fake_sender = MagicMock()
        with patch('core.utils._get_sender', return_value=fake_sender):
            ok = send_sales_plan_contact_approval_whatsapp(plan)
        self.assertTrue(ok)
        fake_sender.send_template.assert_called_once()
        kwargs = fake_sender.send_template.call_args.kwargs
        self.assertEqual(kwargs['template_name'], 'sales_plan_confirmation')
        self.assertEqual(kwargs['language_code'], 'en')
        self.assertEqual(len(kwargs['components'][0]['parameters']), 6)
        self.assertEqual(
            kwargs['components'][1]['parameters'][0]['payload'],
            f'sales_plan_approve:{plan.id}',
        )
        self.assertEqual(
            kwargs['components'][2]['parameters'][0]['payload'],
            f'sales_plan_reject:{plan.id}',
        )
