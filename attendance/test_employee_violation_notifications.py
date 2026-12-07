from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from attendance.models import EmployeeAttendanceRecord
from attendance.tasks import (
    auto_mark_staff_absentees_eod,
    notify_pending_employee_violations,
)
from auth_user.models import NotificationHistory, Organization, User
from branch.models import Branch
from leads.models import SalesActivityPhoto, SalesDailyActivity


TINY_GIF = (
    b'\x47\x49\x46\x38\x39\x61\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff'
    b'\x00\x00\x00\x21\xf9\x04\x01\x00\x00\x00\x00\x2c\x00\x00\x00\x00'
    b'\x01\x00\x01\x00\x00\x02\x02\x44\x01\x00\x3b'
)


def _sync_thread(target=None, args=(), kwargs=None, **other):
    class DummyThread:
        def start(self):
            if target:
                target(*args, **(kwargs or {}))
    return DummyThread()


def _recent_weekday(today):
    """Return the most recent Monday-Friday date strictly before today (1 or 2 days ago if possible)."""
    for delta in (1, 2, 3):
        candidate = today - timedelta(days=delta)
        if candidate.weekday() < 5:
            return candidate
    return today - timedelta(days=1)


def _recent_sunday(today):
    """Return the most recent Sunday on or before today."""
    offset = (today.weekday() + 1) % 7
    return today - timedelta(days=offset)


class EmployeeViolationNotificationTests(TestCase):
    def setUp(self):
        self.thread_patcher = patch('threading.Thread', side_effect=_sync_thread)
        self.thread_patcher.start()

        self.fcm_patcher = patch('chat.notifications.send_fcm_notification', return_value={'status_code': 200})
        self.mock_fcm = self.fcm_patcher.start()

        self.wa_text_patcher = patch('chat.notifications.send_whatsapp_text')
        self.mock_wa_text = self.wa_text_patcher.start()

        self.email_patcher = patch('core.sender.send_email')
        self.mock_email = self.email_patcher.start()

        self.blob_upload_patcher = patch('auditlog.blob_service.upload_log_file', return_value=True)
        self.blob_upload_patcher.start()
        self.blob_download_patcher = patch('auditlog.blob_service.download_log_file', return_value='')
        self.blob_download_patcher.start()

        self.photo_storage_patcher = patch.object(
            SalesActivityPhoto._meta.get_field('photo').storage,
            'save',
            side_effect=lambda name, content, max_length=None: name,
        )
        self.photo_storage_patcher.start()

        self.client = APIClient()

        self.org = Organization.objects.create(name='ViolTest Org')
        self.other_org = Organization.objects.create(name='Other Org')

        with patch.object(Branch, 'save', lambda inst, *a, **kw: super(Branch, inst).save(*a, **kw)):
            self.branch1 = Branch.objects.create(name='Branch One', organization=self.org, is_active=True)
            self.branch2 = Branch.objects.create(name='Branch Two', organization=self.org, is_active=True)
            self.other_branch = Branch.objects.create(name='Other Branch', organization=self.other_org, is_active=True)

        self.super_admin = User.objects.create_user(
            username='sa_viol',
            email='sa_viol@test.com',
            password='pass',
            name='Super Admin',
            role='super_admin',
            organization=self.org,
            is_active=True,
            fcm_token='token_super_admin',
        )
        self.branch1_manager = User.objects.create_user(
            username='bm1_viol',
            email='bm1_viol@test.com',
            password='pass',
            name='Branch 1 Manager',
            role='branch_manager',
            organization=self.org,
            branch=self.branch1,
            is_active=True,
            fcm_token='token_bm1',
        )
        self.branch1_admin_exec = User.objects.create_user(
            username='ae1_viol',
            email='ae1_viol@test.com',
            password='pass',
            name='Branch 1 Admin Exec',
            role='admin_executive',
            organization=self.org,
            branch=self.branch1,
            is_active=True,
        )
        self.branch2_manager = User.objects.create_user(
            username='bm2_viol',
            email='bm2_viol@test.com',
            password='pass',
            name='Branch 2 Manager',
            role='branch_manager',
            organization=self.org,
            branch=self.branch2,
            is_active=True,
        )
        self.other_org_admin = User.objects.create_user(
            username='other_sa_viol',
            email='other_sa_viol@test.com',
            password='pass',
            name='Other Org Admin',
            role='super_admin',
            organization=self.other_org,
            is_active=True,
        )
        self.employee = User.objects.create_user(
            username='emp1_viol',
            email='emp1_viol@test.com',
            password='pass',
            name='Ravi Sharma',
            role='counsellor',
            organization=self.org,
            branch=self.branch1,
            is_active=True,
            fcm_token='token_emp1',
            phone='9999999999',
        )
        self.sales_emp = User.objects.create_user(
            username='sales1_viol',
            email='sales1_viol@test.com',
            password='pass',
            name='Meera Sales',
            role='sales',
            organization=self.org,
            branch=self.branch1,
            is_active=True,
            fcm_token='token_sales1',
            phone='8888888888',
        )
        self.peer_emp = User.objects.create_user(
            username='peer1_viol',
            email='peer1_viol@test.com',
            password='pass',
            name='Peer Staff',
            role='counsellor',
            organization=self.org,
            branch=self.branch1,
            is_active=True,
        )

    def tearDown(self):
        self.photo_storage_patcher.stop()
        self.blob_download_patcher.stop()
        self.blob_upload_patcher.stop()
        self.email_patcher.stop()
        self.wa_text_patcher.stop()
        self.fcm_patcher.stop()
        self.thread_patcher.stop()

    def test_late_attendance_notifies_employee_and_scoped_admins_inapp_and_fcm_only(self):
        today = timezone.localtime(timezone.now()).date()
        workday = _recent_weekday(today)

        rec = EmployeeAttendanceRecord.objects.create(
            user=self.employee,
            branch=self.branch1,
            date=workday,
            status='late',
            checked_in_at=timezone.now(),
        )

        # Employee + super_admin + branch1_manager + branch1_admin_exec notified
        for recipient in (self.employee, self.super_admin, self.branch1_manager, self.branch1_admin_exec):
            notifs = NotificationHistory.objects.filter(
                user=recipient,
                notification_type='attendance',
                data__violation_type='late_entry',
                data__violation_id=str(rec.id),
            )
            self.assertEqual(notifs.count(), 1, f"Expected 1 notification for {recipient.username}")

        # Out-of-scope admins and peer employees must NOT be notified
        for excluded in (self.branch2_manager, self.other_org_admin, self.peer_emp):
            self.assertEqual(
                NotificationHistory.objects.filter(user=excluded, data__violation_id=str(rec.id)).count(),
                0,
                f"Did not expect notification for {excluded.username}",
            )

        # FCM push dispatched ONLY for users with fcm_token (emp1, super_admin, bm1), with user_id=None
        self.assertEqual(self.mock_fcm.call_count, 3)
        pushed_tokens = {call.kwargs['token'] for call in self.mock_fcm.call_args_list}
        self.assertEqual(pushed_tokens, {'token_emp1', 'token_super_admin', 'token_bm1'})
        for call in self.mock_fcm.call_args_list:
            self.assertIsNone(call.kwargs['user_id'])

        # No WhatsApp or Email sent
        self.mock_wa_text.assert_not_called()
        self.mock_email.assert_not_called()

        # Re-saving the record must NOT duplicate notifications
        rec.correction_note = 'Updated note'
        rec.save()
        self.assertEqual(
            NotificationHistory.objects.filter(data__violation_id=str(rec.id)).count(),
            4,
        )

        # Verify visibility via /api/auth/notifications/ and /api/auth/notifications/popup/
        self.client.force_authenticate(user=self.employee)
        hist_resp = self.client.get('/api/auth/notifications/?type=attendance')
        self.assertEqual(hist_resp.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(len(hist_resp.data.get('data', hist_resp.data.get('results', []))), 1)

        popup_resp = self.client.get('/api/auth/notifications/popup/')
        self.assertEqual(popup_resp.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(popup_resp.data.get('total_unread', 0), 1)
        popup_titles = [item['title'] for item in popup_resp.data.get('data', [])]
        self.assertTrue(any('Late Entry' in t for t in popup_titles))

    def test_absent_on_working_day_notifies_but_sunday_absent_does_not(self):
        today = timezone.localtime(timezone.now()).date()
        workday = _recent_weekday(today)
        sunday = _recent_sunday(today)

        # Sunday absent should NOT trigger violation notifications
        EmployeeAttendanceRecord.objects.create(
            user=self.employee,
            branch=self.branch1,
            date=sunday,
            status='absent',
        )
        self.assertEqual(NotificationHistory.objects.count(), 0)

        # Working day absent SHOULD trigger violation notifications
        rec = EmployeeAttendanceRecord.objects.create(
            user=self.employee,
            branch=self.branch1,
            date=workday,
            status='absent',
        )
        self.assertEqual(
            NotificationHistory.objects.filter(
                user=self.employee,
                data__violation_type='no_show',
                data__violation_id=str(rec.id),
            ).count(),
            1,
        )
        self.assertEqual(
            NotificationHistory.objects.filter(
                user=self.branch1_manager,
                data__violation_type='no_show',
                data__violation_id=str(rec.id),
            ).count(),
            1,
        )

    def test_today_checkout_pending_not_notified_but_past_missing_checkout_is(self):
        now = timezone.localtime(timezone.now())
        today = now.date()
        yesterday = today - timedelta(days=1)

        # Normal check-in today (checkout_pending) must NOT notify
        EmployeeAttendanceRecord.objects.create(
            user=self.employee,
            branch=self.branch1,
            date=today,
            status='checkout_pending',
            checked_in_at=now,
        )
        self.assertEqual(NotificationHistory.objects.count(), 0)

        # Past-date checkout_pending MUST notify as missing_checkout
        past_rec = EmployeeAttendanceRecord.objects.create(
            user=self.employee,
            branch=self.branch1,
            date=yesterday,
            status='checkout_pending',
            checked_in_at=now - timedelta(days=1),
        )
        self.assertEqual(
            NotificationHistory.objects.filter(
                user=self.employee,
                data__violation_type='missing_checkout',
                data__violation_id=str(past_rec.id),
            ).count(),
            1,
        )
        self.assertEqual(
            NotificationHistory.objects.filter(
                user=self.super_admin,
                data__violation_type='missing_checkout',
                data__violation_id=str(past_rec.id),
            ).count(),
            1,
        )

    def test_eod_auto_mark_staff_absentees_notifies_bulk_absent_and_missing_checkout_without_dups(self):
        today = timezone.localtime(timezone.now()).date()
        workday = _recent_weekday(today)

        # employee checked in on workday but never checked out; peer_emp did not check in at all
        checkin_dt = timezone.make_aware(datetime.combine(workday, time(9, 30)))
        # Create as present first? No, create with status='checkout_pending' on workday -> wait:
        # Since workday < today, post_save would already notify missing_checkout.
        # To specifically test bulk_create & update in auto_mark_staff_absentees_eod, clear notifs after setup
        # or test with a future-checked-in record on today (if today is a weekday) or clear before calling EOD.
        emp_rec = EmployeeAttendanceRecord.objects.create(
            user=self.employee,
            branch=self.branch1,
            date=workday,
            status='checkout_pending',
            checked_in_at=checkin_dt,
        )
        NotificationHistory.objects.all().delete()

        auto_mark_staff_absentees_eod(target_date=workday)

        # 1. employee got updated to half_day (missing_checkout) -> notified
        emp_rec.refresh_from_db()
        self.assertEqual(emp_rec.status, 'half_day')
        self.assertEqual(
            NotificationHistory.objects.filter(
                user=self.employee,
                data__violation_type='missing_checkout',
                data__violation_id=str(emp_rec.id),
            ).count(),
            1,
        )

        # 2. peer_emp was bulk_created as absent -> notified (employee + branch1_manager + super_admin + branch1_admin_exec)
        peer_rec = EmployeeAttendanceRecord.objects.get(user=self.peer_emp, date=workday)
        self.assertEqual(peer_rec.status, 'absent')
        self.assertEqual(
            NotificationHistory.objects.filter(
                user=self.peer_emp,
                data__violation_type='no_show',
                data__violation_id=str(peer_rec.id),
            ).count(),
            1,
        )
        self.assertEqual(
            NotificationHistory.objects.filter(
                user=self.branch1_manager,
                data__violation_type='no_show',
                data__violation_id=str(peer_rec.id),
            ).count(),
            1,
        )

        # Re-running periodic violation scan must NOT duplicate any notification
        before_count = NotificationHistory.objects.count()
        notify_pending_employee_violations(lookback_days=3)
        self.assertEqual(NotificationHistory.objects.count(), before_count)

    def test_sales_violations_notify_via_periodic_task_and_api_without_dups(self):
        today = timezone.localtime(timezone.now()).date()
        yesterday = today - timedelta(days=1)

        # Daily Field Operations yesterday (end_time 23:59:59 -> grace period expired at 00:30 today)
        activity = SalesDailyActivity.objects.create(
            user=self.sales_emp,
            name='Daily Field Operations',
            activity_date=yesterday,
        )
        # Upload start_selfie WITHOUT QR check-in and WITHOUT end_selfie -> triggers both
        # 'sales_check_in_selfie' and 'sales_missing_photo'
        SalesActivityPhoto.objects.create(
            activity=activity,
            photo_type='start_selfie',
            photo=SimpleUploadedFile('start.gif', TINY_GIF, content_type='image/gif'),
            latitude=Decimal('23.022500'),
            longitude=Decimal('72.571400'),
            captured_at=timezone.make_aware(datetime.combine(yesterday, time(9, 15))),
        )

        # Run periodic task
        result = notify_pending_employee_violations(lookback_days=2)
        self.assertGreater(result['sales_notifications'], 0)

        # Sales employee and branch manager both notified for both violation types
        for recipient in (self.sales_emp, self.branch1_manager, self.super_admin):
            selfie_notifs = NotificationHistory.objects.filter(
                user=recipient,
                data__violation_type='sales_check_in_selfie',
                data__sales_activity_id=str(activity.id),
            )
            missing_notifs = NotificationHistory.objects.filter(
                user=recipient,
                data__violation_type='sales_missing_photo',
                data__sales_activity_id=str(activity.id),
            )
            self.assertEqual(selfie_notifs.count(), 1, f"Expected sales_check_in_selfie for {recipient.username}")
            self.assertEqual(missing_notifs.count(), 1, f"Expected sales_missing_photo for {recipient.username}")

        # Calling GET /api/v1/attendance/employee/violations/ must NOT duplicate notifications
        count_before = NotificationHistory.objects.count()
        self.client.force_authenticate(user=self.sales_emp)
        resp = self.client.get('/api/v1/attendance/employee/violations/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(NotificationHistory.objects.count(), count_before)

        # Check sales filter on notifications API also returns sales violation notifications
        sales_notif_resp = self.client.get('/api/auth/notifications/?type=sales')
        self.assertEqual(sales_notif_resp.status_code, status.HTTP_200_OK)
        items = sales_notif_resp.data.get('data', sales_notif_resp.data.get('results', []))
        self.assertGreaterEqual(len(items), 2)

    def test_branch_manager_own_violation_not_duplicated(self):
        today = timezone.localtime(timezone.now()).date()
        workday = _recent_weekday(today)

        rec = EmployeeAttendanceRecord.objects.create(
            user=self.branch1_manager,
            branch=self.branch1,
            date=workday,
            status='late',
            checked_in_at=timezone.now(),
        )

        # branch1_manager should receive only 1 notification (employee audience), not 2
        bm_notifs = NotificationHistory.objects.filter(
            user=self.branch1_manager,
            data__violation_id=str(rec.id),
        )
        self.assertEqual(bm_notifs.count(), 1)
        self.assertEqual(bm_notifs.first().data.get('audience'), 'employee')

        # super_admin still receives the admin notification
        sa_notifs = NotificationHistory.objects.filter(
            user=self.super_admin,
            data__violation_id=str(rec.id),
        )
        self.assertEqual(sa_notifs.count(), 1)
        self.assertEqual(sa_notifs.first().data.get('audience'), 'admin')
