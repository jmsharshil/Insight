"""
Tests for Super Admin notification restrictions across all channels
(in-app NotificationHistory, FCM push, Email, and WhatsApp) as well as the
faculty attendance (#2) and sales event creation/change (#8) notifications.
"""
from datetime import date
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from auth_user.models import NotificationHistory, Organization, User
from branch.models import Branch
from chat.notifications import (
    filter_notifications_for_user,
    is_notification_allowed_for_super_admin,
    notify_new_message_whatsapp,
    send_fcm_notification,
    send_system_notification,
    send_whatsapp_media,
    send_whatsapp_template,
    send_whatsapp_text,
    send_whatsapp_with_fallback,
)
from core.utils import notify_users_by_role


class _SyncThread:
    """Runs threading.Thread targets synchronously for deterministic tests."""
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target = target
        self._args = args
        self._kwargs = kwargs or {}

    def start(self):
        if self._target:
            self._target(*self._args, **self._kwargs)


class SuperAdminNotificationRestrictionTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Insight Test Org")
        self.branch = Branch.objects.create(
            organization=self.org,
            name="Main Branch",
        )

        self.super_admin = User.objects.create_user(
            username="sa_notif_test",
            email="sa_notif@test.com",
            password="pass",
            name="Super Admin",
            role="super_admin",
            phone="919000000001",
            organization=self.org,
            fcm_token="fcm_sa_token",
            is_active=True,
        )
        self.additional_sa = User.objects.create_user(
            username="add_sa_notif_test",
            email="add_sa@test.com",
            password="pass",
            name="BM With Super Admin Role",
            role="branch_manager",
            additional_roles=["super_admin"],
            phone="919000000002",
            organization=self.org,
            branch=self.branch,
            fcm_token="fcm_add_sa_token",
            is_active=True,
        )
        self.branch_manager = User.objects.create_user(
            username="bm_notif_test",
            email="bm_notif@test.com",
            password="pass",
            name="Branch Manager",
            role="branch_manager",
            phone="919000000003",
            organization=self.org,
            branch=self.branch,
            fcm_token="fcm_bm_token",
            is_active=True,
        )
        self.cmo = User.objects.create_user(
            username="cmo_notif_test",
            email="cmo_notif@test.com",
            password="pass",
            name="CMO User",
            role="cmo",
            phone="919000000004",
            organization=self.org,
            fcm_token="fcm_cmo_token",
            is_active=True,
        )
        self.faculty = User.objects.create_user(
            username="fac_notif_test",
            email="fac_notif@test.com",
            password="pass",
            name="Prof. Sharma",
            role="faculty",
            phone="919000000005",
            organization=self.org,
            branch=self.branch,
            fcm_token="fcm_fac_token",
            is_active=True,
        )
        self.sales_emp = User.objects.create_user(
            username="sales_notif_test",
            email="sales_notif@test.com",
            password="pass",
            name="Rohan Sales",
            role="sales_executive",
            phone="919000000006",
            organization=self.org,
            branch=self.branch,
            fcm_token="fcm_sales_token",
            is_active=True,
        )

    # ── 1. Unit tests for policy helper ──────────────────────────────────────

    def test_allowlist_policy_permits_only_8_categories_and_auth(self):
        # Allowed 8 categories + authentication
        allowed_cases = [
            # 1. Employee & sales violations
            ("attendance", {"type": "employee_violation", "violation_type": "late_entry", "violation_key": "emp_att:1:late_entry"}),
            ("attendance", {"type": "employee_violation", "violation_type": "sales_missing_photo", "violation_key": "sales_viol:1"}),
            # 2. Faculty attendance
            ("attendance", {"type": "faculty_checkin", "faculty_id": "123"}),
            ("attendance", {"type": "faculty_checkout", "faculty_id": "123"}),
            ("attendance", {"type": "faculty_attendance", "faculty_id": "123"}),
            # 3. Reimbursement
            ("payroll", {"reimbursement_id": "r1", "type": "reimbursement_claim"}),
            (None, {"reimbursement_id": "r2"}),
            ("reimbursement", {}),
            # 4. Employee leave
            ("leave", {"leave_id": "l1", "approval_step": 1}),
            (None, {"leave_id": "l2", "status": "approved"}),
            # 5. Chat
            ("chat", {"type": "new_message", "room_id": "room1"}),
            (None, {"room_id": "room1", "message_id": "msg1"}),
            # 6. Inventory
            ("inventory", {"allocation_id": "a1", "item_id": "i1"}),
            (None, {"module": "inventory", "alert_count": 3}),
            # 7. Support
            ("support", {"type": "support_query_created", "query_id": "q1"}),
            (None, {"type": "support_query_reply", "query_id": "q1"}),
            # 8. Sales event creation / changes and sales attendance selfie approvals
            ("sales", {"type": "sales_event_created", "plan_id": "p1"}),
            ("sales", {"type": "sales_event_updated", "plan_id": "p1"}),
            ("sales", {"type": "sales_event_cancelled", "plan_id": "p1"}),
            ("sales", {"approval_id": "sa1", "type": "sales_attendance_approval"}),
            # Authentication
            ("authentication", {"type": "login_otp"}),
            (None, {"type": "password_set"}),
        ]
        for ntype, data in allowed_cases:
            with self.subTest(allowed=(ntype, data)):
                self.assertTrue(is_notification_allowed_for_super_admin(ntype, data))

        # Blocked categories
        blocked_cases = [
            ("fees", {"payment_id": "p1", "type": "payment_approval_pending"}),
            ("admission", {"admission_id": "a1", "step": "level_2_approval"}),
            ("leads", {"lead_id": "ld1", "type": "lead_reassigned"}),
            ("sales", {"plan_id": "p1", "type": "sales_plan_reminder"}),
            ("sales", {"odometer_reading_id": "o1", "type": "odometer_approved"}),
            ("leave", {"student_leave_id": "sl1", "step": "admin_approval"}),
            ("leave", {"type": "public_holiday", "holiday_id": "h1"}),
            ("attendance", {"student_id": "s1", "violation_type": "late_entry"}),
            ("attendance", {"student_id": "s1", "type": "checkin_delay_30"}),
            ("payroll", {"payroll_id": "pr1"}),
            ("payroll", {"payslip_id": "ps1"}),
            ("exam", {"exam_id": "e1"}),
            ("results", {"type": "exam_result"}),
            ("timetable", {"type": "timetable_publish"}),
            ("system", {"type": "test_notification"}),
            (None, {}),
        ]
        for ntype, data in blocked_cases:
            with self.subTest(blocked=(ntype, data)):
                self.assertFalse(is_notification_allowed_for_super_admin(ntype, data))

    # ── 2. Channel-level blocking for super_admin ────────────────────────────

    @patch("chat.notifications.threading.Thread", _SyncThread)
    @patch("chat.notifications.queue_whatsapp_text")
    @patch("chat.notifications.queue_whatsapp_template")
    @patch("core.sender.send_email")
    @patch("chat.notifications.send_fcm_notification")
    def test_send_system_notification_blocks_all_channels_for_super_admin(
        self, mock_fcm, mock_email, mock_wa_tmpl, mock_wa_text
    ):
        send_system_notification(
            user_id=str(self.super_admin.id),
            title="Payment Approval Required",
            body="Offline payment pending approval.",
            metadata={"payment_id": "pay-1", "type": "payment_approval_pending"},
            email_template="emails/generic.html",
            whatsapp_template="payment_approve_reject",
            notification_type="fees",
        )
        mock_fcm.assert_not_called()
        mock_email.assert_not_called()
        mock_wa_tmpl.assert_not_called()
        mock_wa_text.assert_not_called()
        self.assertEqual(NotificationHistory.objects.filter(user=self.super_admin).count(), 0)

        # Same notification DOES reach branch_manager across channels
        send_system_notification(
            user_id=str(self.branch_manager.id),
            title="Payment Approval Required",
            body="Offline payment pending approval.",
            metadata={"payment_id": "pay-1", "type": "payment_approval_pending"},
            email_template="emails/generic.html",
            whatsapp_template="payment_approve_reject",
            notification_type="fees",
        )
        mock_fcm.assert_called_once()
        mock_email.assert_called_once()
        mock_wa_tmpl.assert_called_once()

    @patch("chat.notifications.threading.Thread", _SyncThread)
    @patch("chat.notifications.queue_whatsapp_text")
    @patch("core.sender.send_email")
    @patch("chat.notifications._get_access_token", return_value=None)
    def test_send_system_notification_allows_whitelisted_types_for_super_admin(
        self, _mock_token, mock_email, mock_wa_text
    ):
        allowed_payloads = [
            ("support", {"type": "support_query_created", "query_id": "q-1"}),
            ("inventory", {"allocation_id": "alloc-1", "item_id": "item-1"}),
            ("payroll", {"reimbursement_id": "reimb-1", "type": "reimbursement_claim"}),
            ("leave", {"leave_id": "leave-1", "approval_step": 1}),
            ("chat", {"type": "new_message", "room_id": "room-1"}),
            ("attendance", {"type": "faculty_checkin", "faculty_id": str(self.faculty.id)}),
            ("sales", {"type": "sales_event_created", "plan_id": "plan-1"}),
            ("attendance", {"type": "employee_violation", "violation_key": "emp_att:1:late_entry"}),
        ]
        for idx, (ntype, meta) in enumerate(allowed_payloads, start=1):
            send_system_notification(
                user_id=str(self.super_admin.id),
                title=f"Allowed #{idx}",
                body=f"Body #{idx}",
                metadata=meta,
                email_template="emails/test.html",
                notification_type=ntype,
            )

        self.assertEqual(NotificationHistory.objects.filter(user=self.super_admin).count(), 8)
        self.assertEqual(mock_email.call_count, 8)
        self.assertEqual(mock_wa_text.call_count, 8)

    @patch("chat.notifications.queue_whatsapp_text")
    @patch("chat.notifications.queue_whatsapp_template")
    @patch("chat.notifications.queue_whatsapp_media")
    def test_direct_whatsapp_helpers_block_disallowed_and_allow_auth_and_allowed_types(
        self, mock_media, mock_tmpl, mock_text
    ):
        # Blocked direct WhatsApp calls to super_admin
        self.assertIsNone(
            send_whatsapp_text(to=self.super_admin.phone, body="Fee reminder", user_id=str(self.super_admin.id))
        )
        self.assertIsNone(
            send_whatsapp_template(
                to=self.super_admin.phone,
                template_name="payment_approve_reject",
                user_id=str(self.super_admin.id),
            )
        )
        self.assertIsNone(
            send_whatsapp_media(
                to=self.super_admin.phone,
                media_type="document",
                link="https://example.com/receipt.pdf",
                user_id=str(self.super_admin.id),
            )
        )
        self.assertIsNone(
            send_whatsapp_with_fallback(
                to=self.super_admin.phone,
                template_name="bulk_results_success_",
                fallback_body="Bulk results uploaded",
                user_id=str(self.super_admin.id),
            )
        )
        mock_text.assert_not_called()
        mock_tmpl.assert_not_called()
        mock_media.assert_not_called()

        # Allowed: Login OTP (auth), Reimbursement, Employee leave, Chat
        send_whatsapp_with_fallback(
            to=self.super_admin.phone,
            template_name="login_otp",
            fallback_body="123456 is your OTP",
            user_id=str(self.super_admin.id),
            notification_type="authentication",
        )
        send_whatsapp_with_fallback(
            to=self.super_admin.phone,
            template_name="reimbursement_claim_",
            fallback_body="New reimbursement claim",
            user_id=str(self.super_admin.id),
        )
        send_whatsapp_with_fallback(
            to=self.super_admin.phone,
            template_name="leave_applied_",
            fallback_body="Employee leave applied",
            user_id=str(self.super_admin.id),
        )
        notify_new_message_whatsapp(
            room_id="room-1",
            sender_name="Branch Manager",
            content="Hello super admin",
            recipient_phone=self.super_admin.phone,
            recipient_user_id=str(self.super_admin.id),
        )
        self.assertEqual(mock_tmpl.call_count, 3)
        self.assertEqual(mock_text.call_count, 1)

    @patch("chat.notifications._get_access_token", return_value=None)
    def test_send_fcm_notification_blocks_disallowed_for_super_admin(self, _mock_token):
        send_fcm_notification(
            token=self.super_admin.fcm_token,
            title="Test Blocked",
            body="Should not be saved",
            data={"type": "test_notification"},
            user_id=str(self.super_admin.id),
        )
        self.assertEqual(NotificationHistory.objects.filter(user=self.super_admin).count(), 0)

        send_fcm_notification(
            token=self.super_admin.fcm_token,
            title="New Chat Message",
            body="Hello",
            data={"type": "new_message", "room_id": "r1"},
            user_id=str(self.super_admin.id),
        )
        self.assertEqual(NotificationHistory.objects.filter(user=self.super_admin).count(), 1)

    # ── 3. notify_users_by_role filtering ────────────────────────────────────

    @patch("chat.notifications.threading.Thread", _SyncThread)
    @patch("chat.notifications.queue_whatsapp_text")
    @patch("chat.notifications._get_access_token", return_value=None)
    def test_notify_users_by_role_excludes_super_admin_for_blocked_types(self, _mock_token, _mock_wa):
        # Fees notification sent to super_admin + branch_manager:
        # branch_manager gets it; super_admin & additional_sa do NOT!
        notify_users_by_role(
            roles=["super_admin", "branch_manager"],
            title="Payment Approval Required",
            body="Student paid cash.",
            organization=self.org,
            branch=self.branch,
            metadata={"payment_id": "p1", "type": "payment_approval_pending"},
            notification_type="fees",
        )
        self.assertEqual(NotificationHistory.objects.filter(user=self.super_admin).count(), 0)
        self.assertEqual(NotificationHistory.objects.filter(user=self.additional_sa).count(), 0)
        self.assertEqual(NotificationHistory.objects.filter(user=self.branch_manager).count(), 1)

        # Inventory notification sent to super_admin IS allowed
        notify_users_by_role(
            roles=["super_admin"],
            title="Inventory Allocated",
            body="5x Books allocated.",
            organization=self.org,
            metadata={"allocation_id": "alloc-1", "item_id": "item-1"},
        )
        self.assertEqual(NotificationHistory.objects.filter(user=self.super_admin).count(), 1)
        self.assertEqual(NotificationHistory.objects.filter(user=self.additional_sa).count(), 1)

    # ── 4. #2 Faculty attendance notifications to super_admin ────────────────

    @patch("chat.notifications.threading.Thread", _SyncThread)
    @patch("chat.notifications.queue_whatsapp_text")
    @patch("chat.notifications._get_access_token", return_value=None)
    def test_faculty_checkin_and_marked_notify_super_admin_while_non_faculty_does_not(
        self, _mock_token, _mock_wa
    ):
        from attendance.notifications import (
            notify_employee_attendance_marked,
            notify_faculty_checkin,
        )

        notify_faculty_checkin(
            self.faculty,
            scan_type="check_in",
            scan_time=timezone.now(),
            is_late=True,
            late_minutes=12,
        )
        sa_notifs = NotificationHistory.objects.filter(user=self.super_admin)
        self.assertEqual(sa_notifs.count(), 1)
        self.assertEqual(sa_notifs.first().notification_type, "attendance")
        self.assertEqual(sa_notifs.first().data.get("type"), "faculty_checkin")
        self.assertEqual(sa_notifs.first().data.get("route"), "/attendance/faculty")
        self.assertIn("Prof. Sharma", sa_notifs.first().title)

        # Faculty attendance marked by admin also notifies super_admin
        notify_employee_attendance_marked(self.faculty, date(2026, 12, 10), "present")
        self.assertEqual(NotificationHistory.objects.filter(user=self.super_admin).count(), 2)

        # Non-faculty employee attendance marked does NOT notify super_admin
        notify_employee_attendance_marked(self.sales_emp, date(2026, 12, 10), "present")
        self.assertEqual(NotificationHistory.objects.filter(user=self.super_admin).count(), 2)

    # ── 5. #8 Sales event creation / update / cancellation notifications ─────

    @patch("chat.notifications.threading.Thread", _SyncThread)
    @patch("chat.notifications.queue_whatsapp_text")
    @patch("chat.notifications._get_access_token", return_value=None)
    def test_sales_event_create_update_cancel_notifies_super_admin(self, _mock_token, _mock_wa):
        client = APIClient()
        client.force_authenticate(user=self.sales_emp)

        # 1. Create a sales event (SalesDailyPlan)
        resp_create = client.post(
            "/api/v1/sales/plans/",
            {
                "plan_date": "2026-12-15",
                "type": "School Seminar",
                "place": "St. Xavier High School",
                "description": "Career seminar for 12th grade",
            },
            format="json",
        )
        self.assertEqual(resp_create.status_code, 201, resp_create.data)
        plan_id = resp_create.data["id"]

        created_notifs = NotificationHistory.objects.filter(
            user=self.super_admin,
            data__type="sales_event_created",
        )
        self.assertEqual(created_notifs.count(), 1)
        self.assertEqual(created_notifs.first().notification_type, "sales")
        self.assertIn("School Seminar", created_notifs.first().title)

        # 2. Update the sales event
        resp_patch = client.patch(
            f"/api/v1/sales/plans/{plan_id}/",
            {"place": "Updated Venue Hall"},
            format="json",
        )
        self.assertEqual(resp_patch.status_code, 200, resp_patch.data)
        self.assertEqual(
            NotificationHistory.objects.filter(
                user=self.super_admin,
                data__type="sales_event_updated",
            ).count(),
            1,
        )

        # 3. Cancel (delete) the sales event
        resp_del = client.delete(f"/api/v1/sales/plans/{plan_id}/")
        self.assertEqual(resp_del.status_code, 200, resp_del.data)
        self.assertEqual(
            NotificationHistory.objects.filter(
                user=self.super_admin,
                data__type="sales_event_cancelled",
            ).count(),
            1,
        )

    # ── 6. Sales attendance approval notifies both CMO and Super Admin ───────

    @patch("chat.notifications.threading.Thread", _SyncThread)
    @patch("leads.utils.send_sales_attendance_whatsapp_notification")
    @patch("chat.notifications.queue_whatsapp_text")
    @patch("chat.notifications._get_access_token", return_value=None)
    def test_sales_attendance_approval_notifies_cmo_and_super_admin_including_cmo_step2(
        self, _mock_token, mock_wa_text, mock_wa_sales_att
    ):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from leads.models import SalesActivityPhoto, SalesAttendanceApproval, SalesDailyActivity
        from leads.utils import (
            send_sales_attendance_approval_requests,
            send_sales_attendance_cmo_approved_to_super_admins,
        )

        activity = SalesDailyActivity.objects.create(
            user=self.sales_emp,
            activity_date=date(2026, 12, 10),
            name="School Visit",
        )
        photo = SalesActivityPhoto.objects.create(
            activity=activity,
            photo=SimpleUploadedFile("selfie.jpg", b"fakejpg", content_type="image/jpeg"),
            photo_type="end_selfie",
            latitude="19.076000",
            longitude="72.877700",
        )
        approval = SalesAttendanceApproval.objects.create(
            user=self.sales_emp,
            activity=activity,
            photo=photo,
            approval_type="check_out",
            date=date(2026, 12, 10),
            captured_at=timezone.now(),
        )
        send_sales_attendance_approval_requests(approval)

        # Both CMO and Super Admin receive Step 1 WhatsApp template + in-app notification
        wa_recipients = [call.args[1].id for call in mock_wa_sales_att.call_args_list]
        self.assertIn(self.cmo.id, wa_recipients)
        self.assertIn(self.super_admin.id, wa_recipients)
        self.assertEqual(NotificationHistory.objects.filter(user=self.cmo).count(), 1)
        self.assertEqual(NotificationHistory.objects.filter(user=self.super_admin).count(), 1)

        # Step 2: when CMO approves, Super Admin receives ONE short status text + in-app notification
        # (and does NOT re-send the Approve/Reject template since Super Admin already got it initially)
        mock_wa_sales_att.reset_mock()
        mock_wa_text.reset_mock()
        approval.cmo_approved_by = self.cmo
        send_sales_attendance_cmo_approved_to_super_admins(approval)

        mock_wa_sales_att.assert_not_called()
        step2_wa_phones = [call.kwargs.get("to") for call in mock_wa_text.call_args_list]
        self.assertIn(self.super_admin.phone, step2_wa_phones)
        self.assertIn(self.additional_sa.phone, step2_wa_phones)
        self.assertEqual(step2_wa_phones.count(self.super_admin.phone), 1)
        self.assertEqual(NotificationHistory.objects.filter(user=self.super_admin).count(), 2)

    # ── 7. Onboarding Level 2 payment WhatsApp blocked for super_admin ───────

    @patch("chat.notifications.queue_whatsapp_template")
    def test_onboarding_level2_payment_whatsapp_blocked_for_super_admin(self, mock_wa_tmpl):
        from types import SimpleNamespace
        from onboarding.notifications import send_payment_verification_whatsapp

        fake_admission = SimpleNamespace(
            id=999,
            branch=self.branch,
            first_name="Aarav",
            surname="Patel",
        )
        send_payment_verification_whatsapp(fake_admission, level=2)
        send_payment_verification_whatsapp(fake_admission, level=1, approver_user=self.super_admin)
        mock_wa_tmpl.assert_not_called()

    # ── 8. NotificationHistory & Popup APIs hide legacy disallowed rows ──────

    def test_notification_history_and_popup_apis_filter_for_super_admin(self):
        # Seed both allowed and legacy disallowed notifications directly in DB
        allowed_notif = NotificationHistory.objects.create(
            user=self.super_admin,
            title="Employee Leave Request",
            body="Rohan applied for leave",
            notification_type="leave",
            data={"leave_id": "lv-1", "approval_step": 1},
        )
        allowed_reimb = NotificationHistory.objects.create(
            user=self.super_admin,
            title="New Reimbursement Claim",
            body="Travel claim",
            notification_type="payroll",
            data={"reimbursement_id": "rm-1", "type": "reimbursement_claim"},
        )
        # Legacy disallowed rows
        NotificationHistory.objects.create(
            user=self.super_admin,
            title="Payment Approval Required",
            body="Cash fee payment",
            notification_type="fees",
            data={"payment_id": "pay-9", "type": "payment_approval_pending"},
        )
        NotificationHistory.objects.create(
            user=self.super_admin,
            title="New Public Holiday",
            body="Diwali",
            notification_type="system",
            data={"type": "public_holiday", "holiday_id": "hol-1"},
        )
        NotificationHistory.objects.create(
            user=self.super_admin,
            title="Student Leave Ready",
            body="Parent approved",
            notification_type="leave",
            data={"student_leave_id": "sl-1", "step": "admin_approval"},
        )

        # Same disallowed row for branch_manager remains visible to branch_manager
        bm_fee = NotificationHistory.objects.create(
            user=self.branch_manager,
            title="Payment Approval Required",
            body="Cash fee payment",
            notification_type="fees",
            data={"payment_id": "pay-9", "type": "payment_approval_pending"},
        )

        client = APIClient()
        client.force_authenticate(user=self.super_admin)

        popup_resp = client.get("/api/auth/notifications/popup/")
        self.assertEqual(popup_resp.status_code, 200)
        popup_ids = {item["id"] for item in popup_resp.data["data"]}
        self.assertEqual(popup_ids, {str(allowed_notif.id), str(allowed_reimb.id)})
        self.assertEqual(popup_resp.data["total_unread"], 2)

        list_resp = client.get("/api/auth/notifications/")
        self.assertEqual(list_resp.status_code, 200)
        results = list_resp.data.get("results", list_resp.data.get("data", []))
        list_ids = {item["id"] for item in results}
        self.assertEqual(list_ids, {str(allowed_notif.id), str(allowed_reimb.id)})

        # Branch manager still sees their fee notification
        client.force_authenticate(user=self.branch_manager)
        bm_popup = client.get("/api/auth/notifications/popup/")
        self.assertEqual(bm_popup.status_code, 200)
        self.assertEqual([item["id"] for item in bm_popup.data["data"]], [str(bm_fee.id)])
        # Fee notification without explicit route resolves to /fees
        self.assertEqual(bm_popup.data["data"][0]["route"], "/fees")

    # ── 9. Relative notification route resolution (no base URL) ──────────────

    @patch("chat.notifications._get_access_token", return_value=None)
    def test_notification_route_resolution_relative_paths_without_base_url(self, _mock_token):
        from auth_user.serializers import NotificationHistorySerializer
        from chat.notifications import resolve_notification_route

        event_cases = [
            ("checkin_delay_30", "attendance", "/attendance"),
            ("timetable_publish", "timetable", "/timetable"),
            ("lead_assigned", "leads", "/crm"),
            ("lead_transferred", "leads", "/crm"),
            ("sales_plan_reminder", "sales", "/crm?tab=field-activities"),
            ("sales_plan_custom_reminder", "sales", "/crm?tab=field-activities"),
            ("sales_attendance_approval", "sales", "/crm?tab=field-activities"),
            ("sales_event_created", "sales", "/crm?tab=field-activities"),
            ("monthly_odometer_approved", "sales", "/payroll?tab=odometer"),
            ("monthly_odometer_rejected", "sales", "/payroll?tab=odometer"),
            ("public_holiday", "leave", "/leave"),
            ("exam_result", "results", "/results"),
            ("test_notification", "system", ""),
        ]
        for event_type, ntype, expected in event_cases:
            with self.subTest(event=event_type):
                resolved = resolve_notification_route(notification_type=ntype, data={"type": event_type})
                self.assertEqual(resolved, expected)
                self.assertFalse(resolved.startswith("http"))

                notif = NotificationHistory(
                    user=self.branch_manager,
                    title="Test",
                    body="Body",
                    notification_type=ntype,
                    data={"type": event_type},
                )
                self.assertEqual(NotificationHistorySerializer(notif).data["route"], expected)

        type_fallback_cases = [
            ("admission", "/students"),
            ("attendance", "/attendance"),
            ("timetable", "/timetable"),
            ("chat", "/chat"),
            ("exam", "/exams"),
            ("fees", "/fees"),
            ("inventory", "/inventory"),
            ("leads", "/crm"),
            ("leave", "/leave"),
            ("payroll", "/payroll"),
            ("results", "/results"),
            ("sales", "/crm?tab=field-activities"),
            ("support", "/support"),
            ("system", ""),
            ("authentication", ""),
        ]
        for ntype, expected in type_fallback_cases:
            with self.subTest(notification_type=ntype):
                resolved = resolve_notification_route(notification_type=ntype, data={})
                self.assertEqual(resolved, expected)
                self.assertFalse(resolved.startswith("http"))

                notif = NotificationHistory(
                    user=self.branch_manager,
                    title="Test",
                    body="Body",
                    notification_type=ntype,
                    data={},
                )
                self.assertEqual(NotificationHistorySerializer(notif).data["route"], expected)

        # Explicit relative path is preserved without attaching frontend base URL
        self.assertEqual(
            resolve_notification_route(
                notification_type="attendance",
                data={"type": "employee_violation", "route": "/attendance/violations"},
            ),
            "/attendance/violations",
        )

        # send_fcm_notification stores resolved relative route in NotificationHistory.data
        send_fcm_notification(
            token=self.branch_manager.fcm_token,
            title="Timetable Published",
            body="New schedule",
            data={"type": "timetable_publish"},
            user_id=str(self.branch_manager.id),
        )
        saved = NotificationHistory.objects.filter(user=self.branch_manager, title="Timetable Published").first()
        self.assertIsNotNone(saved)
        self.assertEqual(saved.data.get("route"), "/timetable")

