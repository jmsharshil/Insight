import datetime
from unittest.mock import MagicMock, patch

from django.db.models import Model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from auth_user.models import Organization, User
from branch.models import Branch
from inventory.models import Item, ItemAllocation, ItemCategory
from leads.models import (
    SalesDailyActivity,
    SalesDailyActivityTiming,
    SalesDailyPlan,
    SalesPlanReminder,
)
from leads.tasks import (
    send_frontdesk_inventory_24h_reminders,
    send_sales_plan_contact_reminders_and_reconfirmations,
)
from leads.utils import (
    handle_sales_plan_whatsapp_approval,
    send_sales_plan_confirmed_reminder_whatsapp,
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
        self.front_desk = User.objects.create_user(
            username="cal_front_desk",
            email="cal_frontdesk@test.com",
            password="password123",
            role="front_desk",
            organization=self.org,
            branch=self.branch,
            name="Neha Front Desk",
            phone="9825000111",
            is_active=True,
        )
        self.item_category = ItemCategory.objects.create(
            branch=self.branch,
            name="Stationery",
        )
        self.brochure_item = Item.objects.create(
            name="CS Course Brochures",
            category=self.item_category,
            total_stock=500,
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
        self.seminar_allocation = ItemAllocation.objects.create(
            item=self.brochure_item,
            sales_user=self.sales1,
            quantity=100,
            status="issued",
            issued_by=self.sales1,
        )
        self.seminar_activity.inventory_allocations.add(self.seminar_allocation)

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
        # 10 seminar confirmation form parameters
        self.assertEqual(len(kwargs['components'][0]['parameters']), 10)
        self.assertEqual(kwargs['components'][0]['parameters'][0]['text'], 'Test School')
        self.assertEqual(kwargs['components'][0]['parameters'][4]['text'], 'Principal')
        self.assertEqual(kwargs['components'][0]['parameters'][5]['text'], '9825012345')
        self.assertEqual(
            kwargs['components'][1]['parameters'][0]['payload'],
            f'sales_plan_approve:{plan.id}',
        )
        self.assertEqual(
            kwargs['components'][2]['parameters'][0]['payload'],
            f'sales_plan_reject:{plan.id}',
        )

    def test_send_confirmed_reminder_uses_buttonless_template_and_plain_text_fallback(self):
        plan = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=datetime.date(2026, 12, 28),
            type='Seminar',
            start_time=datetime.time(10, 0),
            end_time=datetime.time(12, 0),
            place='St. Xavier School',
            status='confirmed',
            contact_approval_status='confirmed',
        )
        SalesDailyActivity.objects.create(
            user=self.sales1,
            plan=plan,
            activity_date=plan.plan_date,
            name='CS Seminar',
            target_name='Principal Desai',
            target_number='9825012345',
            students_expected=120,
            standard='12th',
            board='cbse',
            medium='english',
        )
        # 1. Uses button-less `sales_plan_reminder` template with 10 body params and ZERO button components
        fake_sender = MagicMock()
        with patch('core.utils._get_sender', return_value=fake_sender):
            ok = send_sales_plan_confirmed_reminder_whatsapp(plan, days_before=7)
        self.assertTrue(ok)
        fake_sender.send_template.assert_called_once()
        kwargs = fake_sender.send_template.call_args.kwargs
        self.assertEqual(kwargs['template_name'], 'sales_plan_reminder')
        self.assertEqual(kwargs['language_code'], 'en')
        self.assertEqual(len(kwargs['components']), 1)  # body only, NO buttons!
        self.assertEqual(len(kwargs['components'][0]['parameters']), 10)
        self.assertEqual(kwargs['components'][0]['parameters'][6]['text'], '120')
        self.assertEqual(kwargs['components'][0]['parameters'][7]['text'], 'English')
        self.assertEqual(kwargs['components'][0]['parameters'][8]['text'], '12th')
        self.assertEqual(kwargs['components'][0]['parameters'][9]['text'], 'CBSE')
        fake_sender.send_interactive_buttons.assert_not_called()

        # 2. If reminder template fails, falls back to plain text (NO buttons)
        fake_sender2 = MagicMock()
        fake_sender2.send_template.side_effect = RuntimeError("Reminder template not approved yet")
        with patch('core.utils._get_sender', return_value=fake_sender2), patch(
            'chat.notifications.send_whatsapp_text', return_value=None
        ) as mock_plain:
            ok2 = send_sales_plan_confirmed_reminder_whatsapp(plan, days_before=3)
        self.assertTrue(ok2)
        fake_sender2.send_interactive_buttons.assert_not_called()
        mock_plain.assert_called_once()

    def test_front_desk_calendar_sees_only_name_timing_and_inventory_data(self):
        self.client.force_authenticate(user=self.front_desk)

        # Monthly view
        resp_month = self.client.get('/api/v1/sales/calendar/?month=2026-12')
        self.assertEqual(resp_month.status_code, status.HTTP_200_OK)
        mdata = resp_month.json()
        self.assertFalse(mdata['can_view_details'])
        self.assertTrue(mdata['can_view_inventory'])
        self.assertTrue(mdata['can_update_inventory'])

        dec10_seminar = mdata['days']['2026-12-10']['events'][0]
        self.assertEqual(dec10_seminar['name'], 'Morning CS Seminar')
        self.assertEqual(dec10_seminar['start_time'], '10:00:00')
        self.assertEqual(dec10_seminar['end_time'], '12:00:00')
        self.assertTrue(dec10_seminar['has_inventory'])
        self.assertEqual(dec10_seminar['inventory_status'], 'pending')
        self.assertEqual(len(dec10_seminar['inventory_items']), 1)
        self.assertEqual(dec10_seminar['inventory_items'][0]['item_name'], 'CS Course Brochures')
        self.assertEqual(dec10_seminar['inventory_items'][0]['quantity'], 100)
        # Sensitive fields MUST remain hidden for Front Desk
        self.assertTrue(SENSITIVE_DETAIL_KEYS.isdisjoint(dec10_seminar.keys()))

        # Date-click view
        resp_day = self.client.get('/api/v1/sales/calendar/2026-12-10/')
        self.assertEqual(resp_day.status_code, status.HTTP_200_OK)
        ddata = resp_day.json()
        self.assertFalse(ddata['can_view_details'])
        self.assertTrue(ddata['can_view_inventory'])
        ev = ddata['events'][0]
        self.assertTrue(ev['has_inventory'])
        self.assertEqual(ev['inventory_items'][0]['item_name'], 'CS Course Brochures')
        self.assertTrue(SENSITIVE_DETAIL_KEYS.isdisjoint(ev.keys()))

        # Regular sales executive should NOT receive inventory_items
        self.client.force_authenticate(user=self.sales1)
        resp_sales = self.client.get('/api/v1/sales/calendar/2026-12-10/')
        self.assertEqual(resp_sales.status_code, status.HTTP_200_OK)
        self.assertFalse(resp_sales.json()['can_view_inventory'])
        self.assertNotIn('inventory_items', resp_sales.json()['events'][0])

    @patch('chat.notifications.send_whatsapp_text', return_value=None)
    @patch('leads.views.send_system_notification', return_value=None)
    def test_front_desk_can_mark_plan_inventory_ready_and_not_ready(
        self, mock_sys_notif, mock_wa_text
    ):
        # Regular sales user cannot mark inventory status -> 403
        self.client.force_authenticate(user=self.sales1)
        r_forbid = self.client.post(
            f'/api/v1/sales/plans/{self.seminar_plan.id}/inventory-status/',
            {'inventory_status': 'ready'},
            format='json',
        )
        self.assertEqual(r_forbid.status_code, status.HTTP_403_FORBIDDEN)

        # Front Desk marks plan WITHOUT inventory -> 400
        self.client.force_authenticate(user=self.front_desk)
        r_no_inv = self.client.post(
            f'/api/v1/sales/plans/{self.visit_plan.id}/inventory-status/',
            {'inventory_status': 'ready'},
            format='json',
        )
        self.assertEqual(r_no_inv.status_code, status.HTTP_400_BAD_REQUEST)

        # Front Desk marks seminar plan inventory as 'not_ready'
        r_not_ready = self.client.post(
            f'/api/v1/sales/plans/{self.seminar_plan.id}/inventory-status/',
            {'inventory_status': 'not_ready', 'notes': 'Brochures still at printer'},
            format='json',
        )
        self.assertEqual(r_not_ready.status_code, status.HTTP_200_OK)
        self.seminar_plan.refresh_from_db()
        self.assertEqual(self.seminar_plan.inventory_status, 'not_ready')
        self.assertEqual(self.seminar_plan.inventory_notes, 'Brochures still at printer')
        self.assertEqual(self.seminar_plan.inventory_updated_by_id, self.front_desk.id)
        self.assertIsNotNone(self.seminar_plan.inventory_updated_at)
        self.assertEqual(mock_sys_notif.call_count, 1)

        # Front Desk marks seminar plan inventory as 'ready'
        r_ready = self.client.patch(
            f'/api/v1/sales/plans/{self.seminar_plan.id}/inventory-status/',
            {'inventory_status': 'ready', 'notes': 'Packed at reception'},
            format='json',
        )
        self.assertEqual(r_ready.status_code, status.HTTP_200_OK)
        self.seminar_plan.refresh_from_db()
        self.assertEqual(self.seminar_plan.inventory_status, 'ready')
        self.assertEqual(r_ready.json()['inventory_status_display'], 'Ready')
        self.assertEqual(mock_sys_notif.call_count, 2)

    @patch('leads.tasks.send_whatsapp_with_fallback', return_value=None)
    @patch('leads.tasks.send_system_notification', return_value=None)
    def test_24h_frontdesk_reminder_only_for_pending_plans_with_inventory(
        self, mock_sys_notif, mock_wa
    ):
        now = timezone.now()
        old_time = now - datetime.timedelta(hours=25)
        recent_time = now - datetime.timedelta(hours=5)

        # 1. seminar_plan HAS inventory + pending + backdated 25h -> SHOULD remind
        SalesDailyPlan.objects.filter(pk=self.seminar_plan.pk).update(
            created_at=old_time, inventory_status='pending', inventory_24h_reminder_sent=False
        )

        # 2. visit_plan has NO inventory + pending + backdated 25h -> should NOT remind
        SalesDailyPlan.objects.filter(pk=self.visit_plan.pk).update(
            created_at=old_time, inventory_status='pending', inventory_24h_reminder_sent=False
        )

        # 3. Another plan WITH inventory + already marked 'ready' + backdated 25h -> should NOT remind
        ready_plan = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=datetime.date(2026, 12, 29),
            type='Seminar',
            start_time=datetime.time(10, 0),
            end_time=datetime.time(11, 0),
            status='scheduled',
            inventory_status='ready',
        )
        ready_act = SalesDailyActivity.objects.create(
            user=self.sales1, plan=ready_plan, activity_date=ready_plan.plan_date, name='Ready Seminar'
        )
        ready_alloc = ItemAllocation.objects.create(
            item=self.brochure_item, sales_user=self.sales1, quantity=20, status='issued', issued_by=self.sales1
        )
        ready_act.inventory_allocations.add(ready_alloc)
        SalesDailyPlan.objects.filter(pk=ready_plan.pk).update(created_at=old_time)

        # 4. Another plan WITH inventory + pending + created only 5h ago -> should NOT remind yet
        recent_plan = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=datetime.date(2026, 12, 30),
            type='Seminar',
            start_time=datetime.time(10, 0),
            end_time=datetime.time(11, 0),
            status='scheduled',
            inventory_status='pending',
        )
        recent_act = SalesDailyActivity.objects.create(
            user=self.sales1, plan=recent_plan, activity_date=recent_plan.plan_date, name='Recent Seminar'
        )
        recent_alloc = ItemAllocation.objects.create(
            item=self.brochure_item, sales_user=self.sales1, quantity=10, status='issued', issued_by=self.sales1
        )
        recent_act.inventory_allocations.add(recent_alloc)
        SalesDailyPlan.objects.filter(pk=recent_plan.pk).update(created_at=recent_time)

        res1 = send_frontdesk_inventory_24h_reminders()
        self.assertEqual(res1['reminded_plans'], 1)
        self.assertEqual(res1['notifications_sent'], 1)
        self.seminar_plan.refresh_from_db()
        self.assertTrue(self.seminar_plan.inventory_24h_reminder_sent)
        self.assertIsNotNone(self.seminar_plan.inventory_24h_reminder_sent_at)
        mock_sys_notif.assert_called_once()
        mock_wa.assert_called_once()

        # Second run should NOT re-notify
        res2 = send_frontdesk_inventory_24h_reminders()
        self.assertEqual(res2['reminded_plans'], 0)
        self.assertEqual(mock_sys_notif.call_count, 1)

    @patch('leads.utils.send_sales_plan_confirmed_reminder_whatsapp', return_value=True)
    @patch('leads.utils.send_sales_plan_contact_approval_whatsapp', return_value=True)
    @patch('chat.notifications.send_system_notification', return_value=None)
    @patch('chat.notifications.send_whatsapp_text', return_value=None)
    def test_approved_plan_gets_7d_3d_buttonless_reminders_and_1d_buttons_reconfirmation(
        self, mock_wa_text, mock_sys_notif, mock_send_with_buttons, mock_send_without_buttons
    ):
        now = timezone.localtime(timezone.now())
        old_created = now - datetime.timedelta(hours=30)

        # Plan 1: Confirmed, 156h (7 days) away -> SHOULD get 7d button-less reminder
        future_7d = now + datetime.timedelta(hours=156)
        p_7d = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=future_7d.date(),
            start_time=future_7d.time().replace(second=0, microsecond=0),
            type='Seminar',
            place='7d School',
            status='confirmed',
            contact_approval_status='confirmed',
        )
        SalesDailyActivity.objects.create(
            user=self.sales1, plan=p_7d, activity_date=p_7d.plan_date,
            name='7d Seminar', target_name='Mrs. Seven', target_number='9825011110',
        )
        SalesDailyPlan.objects.filter(pk=p_7d.pk).update(created_at=old_created)

        # Plan 2: Confirmed, 60h (3 days) away -> SHOULD get 3d button-less reminder
        future_3d = now + datetime.timedelta(hours=60)
        p_3d = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=future_3d.date(),
            start_time=future_3d.time().replace(second=0, microsecond=0),
            type='Seminar',
            place='3d School',
            status='confirmed',
            contact_approval_status='confirmed',
        )
        SalesDailyActivity.objects.create(
            user=self.sales1, plan=p_3d, activity_date=p_3d.plan_date,
            name='3d Seminar', target_name='Mrs. Three', target_number='9825011111',
        )
        SalesDailyPlan.objects.filter(pk=p_3d.pk).update(created_at=old_created)

        # Plan 3: Confirmed, 18h (1 day) away -> SHOULD get 1d WITH buttons re-confirmation (will Approve again)
        future_18h = now + datetime.timedelta(hours=18)
        p_reconfirm_yes = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=future_18h.date(),
            start_time=future_18h.time().replace(second=0, microsecond=0),
            type='Seminar',
            place='Tomorrow School A',
            status='confirmed',
            contact_approval_status='confirmed',
        )
        SalesDailyActivity.objects.create(
            user=self.sales1, plan=p_reconfirm_yes, activity_date=p_reconfirm_yes.plan_date,
            name='Tomorrow Seminar A', target_name='Principal A', target_number='9825022222',
        )
        SalesDailyPlan.objects.filter(pk=p_reconfirm_yes.pk).update(created_at=old_created)

        # Plan 4: Confirmed, 16h (1 day) away -> SHOULD get 1d WITH buttons re-confirmation (will Reject)
        future_16h = now + datetime.timedelta(hours=16)
        p_reconfirm_no = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=future_16h.date(),
            start_time=future_16h.time().replace(second=0, microsecond=0),
            type='Meeting',
            place='Tomorrow School B',
            status='confirmed',
            contact_approval_status='confirmed',
        )
        act_no = SalesDailyActivity.objects.create(
            user=self.sales1, plan=p_reconfirm_no, activity_date=p_reconfirm_no.plan_date,
            name='Tomorrow Meeting B', target_name='Principal B', target_number='9825033333',
        )
        SalesDailyPlan.objects.filter(pk=p_reconfirm_no.pk).update(created_at=old_created)

        counts = send_sales_plan_contact_reminders_and_reconfirmations()
        self.assertEqual(counts['confirmed_reminder_7d_sent'], 1)
        self.assertEqual(counts['confirmed_reminder_3d_sent'], 1)
        self.assertEqual(counts['reconfirm_1d_sent'], 2)
        self.assertEqual(counts['reminder_3d_sent'], 0)
        self.assertEqual(counts['reminder_2d_sent'], 0)
        self.assertEqual(counts['reminder_1d_sent'], 0)
        self.assertEqual(mock_send_without_buttons.call_count, 2)
        self.assertEqual(mock_send_with_buttons.call_count, 2)

        p_7d.refresh_from_db()
        p_3d.refresh_from_db()
        p_reconfirm_yes.refresh_from_db()
        p_reconfirm_no.refresh_from_db()
        self.assertTrue(p_7d.contact_confirmed_reminder_7d_sent)
        self.assertFalse(p_7d.contact_1d_reconfirm_sent)
        self.assertTrue(p_3d.contact_confirmed_reminder_3d_sent)
        self.assertFalse(p_3d.contact_1d_reconfirm_sent)
        self.assertTrue(p_reconfirm_yes.contact_1d_reconfirm_sent)
        self.assertEqual(p_reconfirm_yes.contact_1d_reconfirm_status, 'pending')
        self.assertTrue(p_reconfirm_no.contact_1d_reconfirm_sent)
        self.assertEqual(p_reconfirm_no.contact_1d_reconfirm_status, 'pending')

        # Target A taps Approve on 1-day-before re-confirmation -> stays confirmed
        handled_yes = handle_sales_plan_whatsapp_approval(
            '919825022222', f'sales_plan_approve:{p_reconfirm_yes.id}', 'Approve'
        )
        self.assertTrue(handled_yes)
        p_reconfirm_yes.refresh_from_db()
        self.assertEqual(p_reconfirm_yes.status, 'confirmed')
        self.assertEqual(p_reconfirm_yes.contact_1d_reconfirm_status, 'confirmed')
        self.assertIsNotNone(p_reconfirm_yes.contact_1d_responded_at)

        # Target B taps Reject (static reply) on 1-day-before re-confirmation -> becomes rejected & activity cancelled
        handled_no = handle_sales_plan_whatsapp_approval('919825033333', 'Reject', 'Reject')
        self.assertTrue(handled_no)
        p_reconfirm_no.refresh_from_db()
        act_no.refresh_from_db()
        self.assertEqual(p_reconfirm_no.status, 'rejected')
        self.assertEqual(p_reconfirm_no.contact_approval_status, 'rejected')
        self.assertEqual(p_reconfirm_no.contact_1d_reconfirm_status, 'rejected')
        self.assertEqual(act_no.status, 'cancelled')

    @patch('leads.utils.send_sales_plan_contact_approval_whatsapp', return_value=True)
    def test_no_action_gets_3d_2d_1d_reminders_and_rejected_gets_zero_reminders(
        self, mock_send_template
    ):
        now = timezone.localtime(timezone.now())
        old_created = now - datetime.timedelta(hours=30)
        recent_created = now - datetime.timedelta(hours=5)

        def _make_plan(hours_ahead, plan_status, created_at, phone):
            dt = now + datetime.timedelta(hours=hours_ahead)
            p = SalesDailyPlan.objects.create(
                user=self.sales1,
                plan_date=dt.date(),
                start_time=dt.time().replace(second=0, microsecond=0),
                type='Seminar',
                place='School',
                status=plan_status,
                contact_approval_status='pending' if plan_status == 'pending_approval' else plan_status,
            )
            SalesDailyActivity.objects.create(
                user=self.sales1, plan=p, activity_date=p.plan_date,
                name='Seminar', target_name='Contact', target_number=phone,
            )
            SalesDailyPlan.objects.filter(pk=p.pk).update(created_at=created_at)
            return p

        # 3 pending plans (created >24h ago) at 60h (3d), 36h (2d), 12h (1d) before event
        p3d = _make_plan(60, 'pending_approval', old_created, '9825040001')
        p2d = _make_plan(36, 'pending_approval', old_created, '9825040002')
        p1d = _make_plan(12, 'pending_approval', old_created, '9825040003')

        # Pending plan created <24h ago -> must NOT be reminded yet
        p_recent = _make_plan(36, 'pending_approval', recent_created, '9825040004')

        # Rejected plans at 60h, 36h, 12h -> must get ZERO reminders and ZERO 1d reconfirm
        p_rej_3d = _make_plan(60, 'rejected', old_created, '9825040005')
        p_rej_1d = _make_plan(12, 'rejected', old_created, '9825040006')

        counts = send_sales_plan_contact_reminders_and_reconfirmations()
        self.assertEqual(counts['reminder_3d_sent'], 1)
        self.assertEqual(counts['reminder_2d_sent'], 1)
        self.assertEqual(counts['reminder_1d_sent'], 1)
        self.assertEqual(counts['reconfirm_1d_sent'], 0)

        p3d.refresh_from_db()
        p2d.refresh_from_db()
        p1d.refresh_from_db()
        p_recent.refresh_from_db()
        p_rej_3d.refresh_from_db()
        p_rej_1d.refresh_from_db()

        self.assertTrue(p3d.contact_reminder_3d_sent)
        self.assertTrue(p2d.contact_reminder_2d_sent)
        self.assertTrue(p1d.contact_reminder_1d_sent)
        self.assertFalse(p_recent.contact_reminder_2d_sent)
        self.assertFalse(p_rej_3d.contact_reminder_3d_sent)
        self.assertFalse(p_rej_1d.contact_reminder_1d_sent)
        self.assertFalse(p_rej_1d.contact_1d_reconfirm_sent)

        # Second run does not duplicate any of them
        counts2 = send_sales_plan_contact_reminders_and_reconfirmations()
        self.assertEqual(sum(counts2.values()), 0)

    @patch('leads.utils.send_sales_plan_contact_approval_whatsapp', return_value=True)
    @patch('leads.utils.notify_sales_event_change', return_value=None)
    def test_editing_any_of_10_seminar_fields_resends_confirmation_and_skips_rejected_or_unrelated(
        self, mock_notify, mock_send_wa
    ):
        self.client.force_authenticate(user=self.sales1)

        # 1. Editing unrelated field (description) on a confirmed plan -> NO resend, stays confirmed
        r_unrelated = self.client.patch(
            f'/api/v1/sales/plans/{self.seminar_plan.id}/',
            {'description': 'Updated internal description only'},
            format='json',
        )
        self.assertEqual(r_unrelated.status_code, status.HTTP_200_OK)
        self.seminar_plan.refresh_from_db()
        self.assertEqual(self.seminar_plan.status, 'confirmed')
        mock_send_wa.assert_not_called()

        # 2. Editing seminar details via PATCH (e.g., time + attendees + board) -> resets to pending_approval & resends!
        r_patch = self.client.patch(
            f'/api/v1/sales/plans/{self.seminar_plan.id}/',
            {
                'start_time': '11:00:00',
                'end_time': '13:00:00',
                'students_expected': 200,
                'board': 'gseb',
            },
            format='json',
        )
        self.assertEqual(r_patch.status_code, status.HTTP_200_OK)
        self.seminar_plan.refresh_from_db()
        self.seminar_activity.refresh_from_db()
        self.assertEqual(self.seminar_plan.status, 'pending_approval')
        self.assertEqual(self.seminar_plan.contact_approval_status, 'pending')
        self.assertEqual(self.seminar_activity.students_expected, 200)
        self.assertEqual(self.seminar_activity.board, 'gseb')
        self.assertEqual(mock_send_wa.call_count, 1)

        # 3. Mark confirmed again, then edit place via POST /sales/plans/ with `id` -> resends again!
        self.seminar_plan.status = 'confirmed'
        self.seminar_plan.contact_approval_status = 'confirmed'
        self.seminar_plan.contact_confirmed_reminder_7d_sent = True
        self.seminar_plan.save()

        r_post_edit = self.client.post(
            '/api/v1/sales/plans/',
            {
                'id': str(self.seminar_plan.id),
                'place': 'St. Xavier Auditorium (New Wing)',
            },
            format='json',
        )
        self.assertEqual(r_post_edit.status_code, status.HTTP_200_OK)
        self.seminar_plan.refresh_from_db()
        self.assertEqual(self.seminar_plan.status, 'pending_approval')
        self.assertFalse(self.seminar_plan.contact_confirmed_reminder_7d_sent)
        self.assertEqual(mock_send_wa.call_count, 2)

        # 4. Editing a REJECTED plan -> stays rejected, does NOT resend confirmation
        SalesDailyActivity.objects.create(
            user=self.sales1,
            plan=self.rejected_plan,
            activity_date=self.rejected_plan.plan_date,
            name='Rejected Meeting',
            target_name='Someone',
            target_number='9825099999',
        )
        r_rej = self.client.patch(
            f'/api/v1/sales/plans/{self.rejected_plan.id}/',
            {'place': 'New Place', 'start_time': '12:00:00', 'end_time': '13:00:00'},
            format='json',
        )
        self.assertEqual(r_rej.status_code, status.HTTP_200_OK)
        self.rejected_plan.refresh_from_db()
        self.assertEqual(self.rejected_plan.status, 'rejected')
        self.assertEqual(mock_send_wa.call_count, 2)
