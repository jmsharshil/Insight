import datetime
from unittest.mock import patch

from django.db.models import Model
from django.test import TestCase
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


SENSITIVE_DETAIL_KEYS = {
    'place',
    'description',
    'location_link',
    'seminar_details',
    'seminar_given_by',
    'seminar_reference_by',
    'target_name',
    'target_number',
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

        # 1. Single-day Seminar on 2026-12-10 by sales1
        self.seminar_plan = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=datetime.date(2026, 12, 10),
            type="Seminar",
            start_time=datetime.time(10, 0),
            end_time=datetime.time(12, 0),
            place="St. Xavier High School",
            description="CS career guidance seminar",
            status="scheduled",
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

        # 3. Second event on 2026-12-10 by sales2 (same date as seminar!)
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

        # 4. Cancelled event on 2026-12-15 (should be hidden by default)
        self.cancelled_plan = SalesDailyPlan.objects.create(
            user=self.sales1,
            plan_date=datetime.date(2026, 12, 15),
            type="Seminar",
            start_time=datetime.time(11, 0),
            end_time=datetime.time(12, 0),
            place="Cancelled School",
            status="cancelled",
        )

        # 5. Standalone activity (no plan) on 2026-12-20 (should be included)
        self.standalone_activity = SalesDailyActivity.objects.create(
            user=self.sales1,
            plan=None,
            activity_date=datetime.date(2026, 12, 20),
            name="Coaching Tie-up Meeting",
            status="pending",
            target_name="Mr. Shah",
            notes="Discuss batch collaboration",
        )

        # 6. Auto-created "Daily Field Operations" container on 2026-12-10 (must be excluded)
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

    def test_monthly_calendar_admin_sees_all_events_and_multiday_clamping(self):
        self.client.force_authenticate(user=self.admin)
        resp = self.client.get('/api/v1/sales/calendar/?year=2026&month=12')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        data = resp.json()
        self.assertTrue(data['can_view_details'])
        self.assertEqual(data['year'], 2026)
        self.assertEqual(data['month'], 12)
        self.assertEqual(data['month_name'], 'December')
        self.assertEqual(data['start_date'], '2026-12-01')
        self.assertEqual(data['end_date'], '2026-12-31')
        self.assertEqual(data['total_events'], 4)
        self.assertEqual(
            data['dates_with_events'],
            ['2026-12-01', '2026-12-02', '2026-12-10', '2026-12-20'],
        )
        self.assertNotIn('2026-11-30', data['days'])
        self.assertNotIn('2026-12-15', data['days'])

        dec1 = data['days']['2026-12-01']
        self.assertEqual(dec1['event_count'], 1)
        self.assertTrue(dec1['events'][0]['is_multi_day'])
        self.assertEqual(dec1['events'][0]['start_time'], '09:30:00')
        self.assertEqual(dec1['events'][0]['end_time'], '17:30:00')

        dec10 = data['days']['2026-12-10']
        self.assertEqual(dec10['event_count'], 2)
        self.assertEqual(dec10['events'][0]['type'], 'Seminar')
        self.assertEqual(dec10['events'][0]['place'], 'St. Xavier High School')
        self.assertEqual(dec10['events'][1]['type'], 'School Visit')

    def test_monthly_calendar_all_sales_roles_see_full_team_calendar_with_only_name_and_timing(self):
        # Both sales_executive and sales_senior_executive see ALL team events (including other users)
        # but ONLY name/type + timing (no venue, description, target, seminar details)
        for sales_user in (self.sales1, self.sales_senior):
            self.client.force_authenticate(user=sales_user)
            resp = self.client.get('/api/v1/sales/calendar/?month=2026-12')
            self.assertEqual(resp.status_code, status.HTTP_200_OK)

            data = resp.json()
            self.assertFalse(data['can_view_details'])
            # Must see ALL 4 active team events across both sales1 and sales2
            self.assertEqual(data['total_events'], 4)
            self.assertEqual(
                data['dates_with_events'],
                ['2026-12-01', '2026-12-02', '2026-12-10', '2026-12-20'],
            )
            dec10_events = data['days']['2026-12-10']['events']
            self.assertEqual(len(dec10_events), 2)

            seminar = dec10_events[0]
            self.assertEqual(seminar['name'], 'Morning CS Seminar')
            self.assertEqual(seminar['type'], 'Seminar')
            self.assertEqual(seminar['title'], 'Seminar')  # place must NOT be appended
            self.assertEqual(seminar['start_time'], '10:00:00')
            self.assertEqual(seminar['end_time'], '12:00:00')
            self.assertEqual(seminar['user_name'], 'Rahul Sales')
            self.assertFalse(seminar['can_view_details'])
            self.assertTrue(SENSITIVE_DETAIL_KEYS.isdisjoint(seminar.keys()))

            visit = dec10_events[1]
            self.assertEqual(visit['type'], 'School Visit')
            self.assertEqual(visit['start_time'], '14:00:00')
            self.assertEqual(visit['end_time'], '15:30:00')
            self.assertEqual(visit['user_name'], 'Priya Sales')
            self.assertTrue(SENSITIVE_DETAIL_KEYS.isdisjoint(visit.keys()))

    def test_date_click_for_restricted_sales_user_returns_200_with_only_name_and_timing(self):
        self.client.force_authenticate(user=self.sales1)
        resp = self.client.get('/api/v1/sales/calendar/2026-12-10/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        data = resp.json()
        self.assertFalse(data['can_view_details'])
        self.assertEqual(data['date'], '2026-12-10')
        self.assertEqual(data['total_events'], 2)  # both own and sales2's event visible

        for ev in data['events']:
            self.assertFalse(ev['can_view_details'])
            self.assertTrue(SENSITIVE_DETAIL_KEYS.isdisjoint(ev.keys()))
            self.assertIn('name', ev)
            self.assertIn('start_time', ev)
            self.assertIn('end_time', ev)
            self.assertIn('day_start_time', ev)
            self.assertIn('day_end_time', ev)

        # Standalone activity on Dec 20 also restricted
        resp_act = self.client.get('/api/v1/sales/calendar/2026-12-20/')
        self.assertEqual(resp_act.status_code, status.HTTP_200_OK)
        ev_act = resp_act.json()['events'][0]
        self.assertEqual(ev_act['name'], 'Coaching Tie-up Meeting')
        self.assertFalse(ev_act['can_view_details'])
        self.assertTrue(SENSITIVE_DETAIL_KEYS.isdisjoint(ev_act.keys()))

    def test_restricted_search_does_not_leak_hidden_fields(self):
        self.client.force_authenticate(user=self.sales1)
        # 'Principal Desai' and 'St. Xavier' are hidden fields — must not match
        resp_hidden = self.client.get('/api/v1/sales/calendar/?month=2026-12&search=Principal Desai')
        self.assertEqual(resp_hidden.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_hidden.json()['total_events'], 0)

        # Searching visible name/type still works
        resp_visible = self.client.get('/api/v1/sales/calendar/?month=2026-12&search=Seminar')
        self.assertEqual(resp_visible.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_visible.json()['total_events'], 1)

    def test_date_detail_for_admin_cmo_and_branch_manager_returns_full_details(self):
        for privileged_user in (self.admin, self.cmo, self.branch_manager):
            self.client.force_authenticate(user=privileged_user)
            resp = self.client.get('/api/v1/sales/calendar/2026-12-10/')
            self.assertEqual(resp.status_code, status.HTTP_200_OK)

            data = resp.json()
            self.assertTrue(data['can_view_details'])
            self.assertEqual(data['date'], '2026-12-10')
            self.assertEqual(data['day_of_week'], 'Thursday')
            self.assertEqual(data['total_events'], 2)

            seminar = data['events'][0]
            self.assertTrue(seminar['can_view_details'])
            self.assertEqual(seminar['source'], 'plan')
            self.assertEqual(seminar['id'], str(self.seminar_plan.id))
            self.assertEqual(seminar['place'], 'St. Xavier High School')
            self.assertEqual(seminar['user_name'], 'Rahul Sales')
            self.assertEqual(seminar['user_phone'], '9876543210')
            self.assertEqual(seminar['day_start_time'], '10:00:00')
            self.assertEqual(seminar['day_end_time'], '12:00:00')
            self.assertEqual(seminar['seminar_details']['seminar_given_by'], 'CS Amit Patel')
            self.assertEqual(seminar['seminar_details']['seminar_reference_by'], 'Prof. Mehta')
            self.assertEqual(seminar['seminar_details']['students_expected'], 150)
            self.assertEqual(seminar['seminar_details']['students_attended'], 135)
            self.assertEqual(len(seminar['activities']), 1)
            self.assertEqual(len(seminar['custom_reminders']), 1)

    def test_monthly_calendar_yyyy_mm_format_and_include_cancelled(self):
        self.client.force_authenticate(user=self.cmo)
        resp = self.client.get('/api/v1/sales/calendar/?month=2026-12&include_cancelled=true')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        data = resp.json()
        self.assertIn('2026-12-15', data['days'])
        self.assertEqual(data['total_events'], 5)

    def test_date_detail_query_param_and_multiday_event_day(self):
        self.client.force_authenticate(user=self.admin)
        resp = self.client.get('/api/v1/sales/calendar/day/?date=2026-12-02')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        data = resp.json()
        self.assertEqual(data['date'], '2026-12-02')
        self.assertEqual(data['total_events'], 1)
        fair = data['events'][0]
        self.assertEqual(fair['id'], str(self.exhibition_plan.id))
        self.assertTrue(fair['is_multi_day'])
        self.assertEqual(fair['from_date'], '2026-11-30')
        self.assertEqual(fair['to_date'], '2026-12-02')
        self.assertEqual(fair['day_start_time'], '10:00:00')
        self.assertEqual(fair['day_end_time'], '16:00:00')

    def test_empty_date_and_invalid_inputs(self):
        self.client.force_authenticate(user=self.admin)

        resp_empty = self.client.get('/api/v1/sales/calendar/2026-12-25/')
        self.assertEqual(resp_empty.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_empty.json()['total_events'], 0)
        self.assertEqual(resp_empty.json()['events'], [])

        r1 = self.client.get('/api/v1/sales/calendar/?month=2026-15')
        self.assertEqual(r1.status_code, status.HTTP_400_BAD_REQUEST)

        r2 = self.client.get('/api/v1/sales/calendar/not-a-date/')
        self.assertEqual(r2.status_code, status.HTTP_400_BAD_REQUEST)
