import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.db.backends.postgresql.base import DatabaseWrapper as PGDatabaseWrapper
from django.db.models import Q
from django.test import TestCase
from rest_framework.test import APIClient

from auth_user.models import NotificationHistory, Organization, User
from branch.models import Branch
from chat.notifications import _exclude_json_values, mark_approval_notification_as_read
from leave.models import LeaveApplication
from leave.utils import handle_employee_leave_whatsapp_approval


class ApprovalNotificationReadOnActionTests(TestCase):
    """
    Verifies that approval/action notifications move to Read (`is_read=True`)
    immediately when approved, rejected, cancelled, or resolved via System API
    or WhatsApp, while preserving applicant outcome notifications and next-step
    approver notifications as Unread (`is_read=False`).
    """

    def setUp(self):
        self.org = Organization.objects.create(name="Test Org")
        self.branch = Branch.objects.create(name="Main Branch", organization=self.org)

        self.super_admin = User.objects.create_user(
            username="sa_notif_test",
            email="sa@notiftest.com",
            password="pass1234",
            name="Super Admin",
            role="super_admin",
            phone="+919999000001",
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        self.cmo = User.objects.create_user(
            username="cmo_notif_test",
            email="cmo@notiftest.com",
            password="pass1234",
            name="CMO User",
            role="cmo",
            phone="+919999000002",
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        self.sales_user = User.objects.create_user(
            username="sales_notif_test",
            email="sales@notiftest.com",
            password="pass1234",
            name="Sales Rep",
            role="sales_executive",
            phone="+919999000003",
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        self.hc = User.objects.create_user(
            username="hc_notif_test",
            email="hc@notiftest.com",
            password="pass1234",
            name="Head Coordinator",
            role="head_coordinator",
            phone="+919999000004",
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        self.bm = User.objects.create_user(
            username="bm_notif_test",
            email="bm@notiftest.com",
            password="pass1234",
            name="Branch Manager",
            role="branch_manager",
            phone="+919999000005",
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        self.faculty = User.objects.create_user(
            username="fac_notif_test",
            email="fac@notiftest.com",
            password="pass1234",
            name="Faculty User",
            role="faculty",
            phone="+919999000006",
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )

    def _create_leave(self, applicant):
        start = date.today() + timedelta(days=5)
        return LeaveApplication.objects.create(
            applied_by=applicant,
            branch=self.branch,
            leave_type="unpaid",
            from_date=start,
            to_date=start,
            total_days=Decimal("1.0"),
            reason="Personal work",
            status="approval_pending",
        )

    def _create_leave_notif(self, recipient, leave_app, step=1, action_required=True):
        return NotificationHistory.objects.create(
            user=recipient,
            title="Leave request pending approval",
            body=f"{leave_app.applied_by.name} applied for leave",
            data={"leave_id": str(leave_app.id), "approval_step": step, "skip_whatsapp": True},
            notification_type="leave",
            is_read=False,
            action_required=action_required,
            action_status="pending" if action_required else "none",
        )

    def test_postgresql_exclude_json_values_guards_missing_key(self):
        """
        Regression test for PostgreSQL JSONB bug:
        `_exclude_json_values` must include a `has_key` guard so rows missing the
        excluded key (e.g. pending leave notifications without `data['status']`)
        are NOT dropped by SQL `NOT (NULL IN (...))`.
        """
        qs = _exclude_json_values(
            NotificationHistory.objects.filter(is_read=False, data__leave_id="abc"),
            "status",
            ["approved", "rejected"],
        )
        compiler = qs.query.get_compiler(connection=PGDatabaseWrapper({}))
        sql, _params = compiler.as_sql()
        # PostgreSQL `has_key` compiles to the `?` operator inside NOT (...)
        self.assertIn("?", sql)
        self.assertIn("NOT", sql)

    @patch("chat.notifications.send_system_notification")
    @patch("chat.notifications.send_whatsapp_with_fallback")
    def test_super_admin_approves_leave_from_system_marks_notification_read(self, _mock_wa, _mock_notif):
        app = self._create_leave(self.sales_user)
        sa_notif = self._create_leave_notif(self.super_admin, app, step=1)
        cmo_notif = self._create_leave_notif(self.cmo, app, step=1)

        client = APIClient()
        client.force_authenticate(user=self.super_admin)
        resp = client.post(f"/api/v1/leave/{app.id}/approve/")
        self.assertEqual(resp.status_code, 200)

        sa_notif.refresh_from_db()
        cmo_notif.refresh_from_db()
        self.assertTrue(sa_notif.is_read)
        self.assertTrue(cmo_notif.is_read)

        # Popup unread endpoint should NOT return this notification for Super Admin
        popup_resp = client.get("/api/auth/notifications/popup/")
        self.assertEqual(popup_resp.status_code, 200)
        unread_ids = [n["id"] for n in popup_resp.data["data"]]
        self.assertNotIn(str(sa_notif.id), unread_ids)

    @patch("chat.notifications.send_system_notification")
    @patch("chat.notifications.send_whatsapp_with_fallback")
    @patch("chat.notifications.send_whatsapp_text")
    def test_super_admin_approves_leave_from_whatsapp_marks_notification_read(
        self, _mock_wa_text, _mock_wa_fb, _mock_notif
    ):
        app = self._create_leave(self.sales_user)
        sa_notif = self._create_leave_notif(self.super_admin, app, step=1)
        cmo_notif = self._create_leave_notif(self.cmo, app, step=1)

        handled = handle_employee_leave_whatsapp_approval(
            sender_wa_id=self.super_admin.phone,
            payload_str=f"emp_leave_approve:{app.id}",
        )
        self.assertTrue(handled)

        app.refresh_from_db()
        sa_notif.refresh_from_db()
        cmo_notif.refresh_from_db()
        self.assertEqual(app.status, "approved")
        self.assertTrue(sa_notif.is_read)
        self.assertTrue(cmo_notif.is_read)

    @patch("chat.notifications.send_system_notification")
    @patch("chat.notifications.send_whatsapp_with_fallback")
    @patch("chat.notifications.send_whatsapp_text")
    def test_super_admin_rejects_leave_from_whatsapp_and_system_marks_read(
        self, _mock_wa_text, _mock_wa_fb, _mock_notif
    ):
        # WhatsApp rejection
        app1 = self._create_leave(self.sales_user)
        sa_notif1 = self._create_leave_notif(self.super_admin, app1, step=1)
        cmo_notif1 = self._create_leave_notif(self.cmo, app1, step=1)

        handled = handle_employee_leave_whatsapp_approval(
            sender_wa_id=self.super_admin.phone,
            payload_str=f"emp_leave_reject:{app1.id}",
        )
        self.assertTrue(handled)
        sa_notif1.refresh_from_db()
        cmo_notif1.refresh_from_db()
        self.assertTrue(sa_notif1.is_read)
        self.assertTrue(cmo_notif1.is_read)

        # System rejection
        app2 = self._create_leave(self.faculty)
        sa_notif2 = self._create_leave_notif(self.super_admin, app2, step=1)
        hc_notif2 = self._create_leave_notif(self.hc, app2, step=1)

        client = APIClient()
        client.force_authenticate(user=self.super_admin)
        resp = client.post(f"/api/v1/leave/{app2.id}/reject/", {"reason": "Not feasible"})
        self.assertEqual(resp.status_code, 200)
        sa_notif2.refresh_from_db()
        hc_notif2.refresh_from_db()
        self.assertTrue(sa_notif2.is_read)
        self.assertTrue(hc_notif2.is_read)

    @patch("chat.notifications.send_system_notification")
    @patch("chat.notifications.send_whatsapp_with_fallback")
    def test_step1_cmo_approval_marks_cmo_read_but_keeps_super_admin_unread(self, _mock_wa, _mock_notif):
        app = self._create_leave(self.sales_user)
        sa_notif = self._create_leave_notif(self.super_admin, app, step=1)
        cmo_notif = self._create_leave_notif(self.cmo, app, step=1)

        client = APIClient()
        client.force_authenticate(user=self.cmo)
        resp = client.post(f"/api/v1/leave/{app.id}/approve/")
        self.assertEqual(resp.status_code, 200)

        cmo_notif.refresh_from_db()
        sa_notif.refresh_from_db()
        self.assertTrue(cmo_notif.is_read)
        # Super Admin still needs to give final approval, so their notification stays unread!
        self.assertFalse(sa_notif.is_read)

        # Now Super Admin completes final approval -> Super Admin's notification becomes read
        client.force_authenticate(user=self.super_admin)
        resp2 = client.post(f"/api/v1/leave/{app.id}/approve/")
        self.assertEqual(resp2.status_code, 200)
        sa_notif.refresh_from_db()
        self.assertTrue(sa_notif.is_read)

    def test_leave_cancel_marks_approver_notifications_read(self):
        app = self._create_leave(self.sales_user)
        sa_notif = self._create_leave_notif(self.super_admin, app, step=1)
        cmo_notif = self._create_leave_notif(self.cmo, app, step=1)

        client = APIClient()
        client.force_authenticate(user=self.sales_user)
        resp = client.delete(f"/api/v1/leave/{app.id}/")
        self.assertEqual(resp.status_code, 200)

        sa_notif.refresh_from_db()
        cmo_notif.refresh_from_db()
        self.assertTrue(sa_notif.is_read)
        self.assertTrue(cmo_notif.is_read)

    def test_applicant_outcome_notification_stays_unread(self):
        app = self._create_leave(self.sales_user)
        sa_notif = self._create_leave_notif(self.super_admin, app, step=1)
        applicant_outcome = NotificationHistory.objects.create(
            user=self.sales_user,
            title="Leave Approved",
            body="Your leave has been approved.",
            data={"leave_id": str(app.id), "status": "approved"},
            notification_type="leave",
            is_read=False,
        )

        # Even if exclude_user were omitted, status='approved' must NOT be marked read
        updated = mark_approval_notification_as_read(
            approval_type="leave",
            record_id=app.id,
            is_final=True,
        )
        self.assertEqual(updated, 1)
        sa_notif.refresh_from_db()
        applicant_outcome.refresh_from_db()
        self.assertTrue(sa_notif.is_read)
        self.assertFalse(applicant_outcome.is_read)

    def test_all_approval_types_mark_pending_read_and_preserve_outcomes(self):
        # 1. Student leave
        sl_id = str(uuid.uuid4())
        sl_parent = NotificationHistory.objects.create(
            user=self.bm,
            title="Student Leave Request",
            body="Pending parent approval",
            data={"student_leave_id": sl_id, "step": "parent_approval"},
            notification_type="leave",
        )
        sl_admin = NotificationHistory.objects.create(
            user=self.super_admin,
            title="Student Leave Ready for Admin Approval",
            body="Pending admin approval",
            data={"student_leave_id": sl_id, "step": "admin_approval"},
            notification_type="leave",
        )
        sl_outcome = NotificationHistory.objects.create(
            user=self.faculty,
            title="Student Leave Approved",
            body="Approved",
            data={"student_leave_id": sl_id, "status": "approved"},
            notification_type="leave",
        )
        mark_approval_notification_as_read(approval_type="student_leave", record_id=sl_id, step="parent_approval")
        sl_parent.refresh_from_db()
        sl_admin.refresh_from_db()
        self.assertTrue(sl_parent.is_read)
        self.assertFalse(sl_admin.is_read)

        mark_approval_notification_as_read(approval_type="student_leave", record_id=sl_id, is_final=True)
        sl_admin.refresh_from_db()
        sl_outcome.refresh_from_db()
        self.assertTrue(sl_admin.is_read)
        self.assertFalse(sl_outcome.is_read)

        # 2. Sales attendance (initial has NO `step` key; step-2 has `step='super_admin_final'`)
        att_id = str(uuid.uuid4())
        att_cmo = NotificationHistory.objects.create(
            user=self.cmo,
            title="Sales Attendance Approval Request",
            body="Pending",
            data={"approval_id": att_id, "type": "sales_attendance_approval"},
            notification_type="attendance",
        )
        att_sa_final = NotificationHistory.objects.create(
            user=self.super_admin,
            title="CMO Approved: Sales Attendance",
            body="Final pending",
            data={"approval_id": att_id, "type": "sales_attendance_approval", "step": "super_admin_final"},
            notification_type="attendance",
        )
        mark_approval_notification_as_read(approval_type="sales_attendance", record_id=att_id, step=1)
        att_cmo.refresh_from_db()
        att_sa_final.refresh_from_db()
        self.assertTrue(att_cmo.is_read)
        self.assertFalse(att_sa_final.is_read)

        mark_approval_notification_as_read(approval_type="sales_attendance", record_id=att_id, is_final=True)
        att_sa_final.refresh_from_db()
        self.assertTrue(att_sa_final.is_read)

        # 3. Payment (Step 1 vs Step 2)
        pay_id = str(uuid.uuid4())
        pay_l1 = NotificationHistory.objects.create(
            user=self.bm,
            title="Payment Approval Required",
            body="Pending",
            data={"payment_id": pay_id, "type": "payment_approval_pending"},
            notification_type="fees",
        )
        pay_l2 = NotificationHistory.objects.create(
            user=self.super_admin,
            title="Cash Payment Received — Approval Required",
            body="Final",
            data={"payment_id": pay_id, "step": "level_2_approval", "type": "payment_approval_pending"},
            notification_type="fees",
        )
        mark_approval_notification_as_read(approval_type="payment", record_id=pay_id, step=1)
        pay_l1.refresh_from_db()
        pay_l2.refresh_from_db()
        self.assertTrue(pay_l1.is_read)
        self.assertFalse(pay_l2.is_read)

        mark_approval_notification_as_read(approval_type="payment", record_id=pay_id, is_final=True)
        pay_l2.refresh_from_db()
        self.assertTrue(pay_l2.is_read)

        # 4. Reimbursement, Installment Plan, Refund, Odometer, Payroll, Recheck, Support Query
        cases = [
            ("reimbursement", {"reimbursement_id": str(uuid.uuid4()), "type": "reimbursement_claim"}, "reimbursement_id"),
            ("installment_plan", {"installment_plan_id": str(uuid.uuid4())}, "installment_plan_id"),
            ("refund", {"refund_id": str(uuid.uuid4())}, "refund_id"),
            ("odometer", {"odometer_reading_id": str(uuid.uuid4())}, "odometer_reading_id"),
            ("payroll", {"payroll_run_id": str(uuid.uuid4())}, "payroll_run_id"),
            ("recheck", {"recheck_id": str(uuid.uuid4())}, "recheck_id"),
            ("support_query", {"query_id": str(uuid.uuid4()), "type": "support_query_created"}, "query_id"),
        ]
        for approval_type, payload, key in cases:
            notif = NotificationHistory.objects.create(
                user=self.super_admin,
                title=f"Pending {approval_type}",
                body="Action required",
                data=payload,
            )
            count = mark_approval_notification_as_read(
                approval_type=approval_type,
                record_id=payload[key],
                is_final=True,
            )
            notif.refresh_from_db()
            self.assertEqual(count, 1, f"Failed for {approval_type}")
            self.assertTrue(notif.is_read, f"Notification stayed unread for {approval_type}")

    @patch("chat.notifications.send_system_notification")
    @patch("chat.notifications.send_whatsapp_with_fallback")
    def test_action_required_cmo_step1_vs_super_admin_direct_approve(self, _mock_wa, _mock_notif):
        # 1. CMO approves Step 1 -> removed from CMO's action_required tab ONLY; stays in Super Admin's
        app1 = self._create_leave(self.sales_user)
        sa_notif1 = self._create_leave_notif(self.super_admin, app1, step=1, action_required=True)
        cmo_notif1 = self._create_leave_notif(self.cmo, app1, step=1, action_required=True)

        cmo_client = APIClient()
        cmo_client.force_authenticate(user=self.cmo)
        sa_client = APIClient()
        sa_client.force_authenticate(user=self.super_admin)

        # Before action: both see it in ?action_required=true
        self.assertEqual(cmo_client.get("/api/auth/notifications/?action_required=true").data["count"], 1)
        self.assertEqual(sa_client.get("/api/auth/notifications/?action_required=true").data["count"], 1)

        # CMO approves Step 1
        resp = cmo_client.post(f"/api/v1/leave/{app1.id}/approve/")
        self.assertEqual(resp.status_code, 200)

        cmo_notif1.refresh_from_db()
        sa_notif1.refresh_from_db()
        self.assertFalse(cmo_notif1.action_required)
        self.assertEqual(cmo_notif1.action_status, "approved")
        self.assertIsNotNone(cmo_notif1.action_taken_at)

        self.assertTrue(sa_notif1.action_required)
        self.assertEqual(sa_notif1.action_status, "pending")
        self.assertIsNone(sa_notif1.action_taken_at)

        # API check: CMO tab empty, Super Admin tab still has 1
        self.assertEqual(cmo_client.get("/api/auth/notifications/?action_required=true").data["count"], 0)
        self.assertEqual(sa_client.get("/api/auth/notifications/?action_required=true").data["count"], 1)

        # Super Admin completes final approval -> cleared from Super Admin too
        resp2 = sa_client.post(f"/api/v1/leave/{app1.id}/approve/")
        self.assertEqual(resp2.status_code, 200)
        sa_notif1.refresh_from_db()
        self.assertFalse(sa_notif1.action_required)
        self.assertEqual(sa_notif1.action_status, "approved")
        self.assertEqual(sa_client.get("/api/auth/notifications/?action_required=true").data["count"], 0)

        # 2. Super Admin directly approves (skipping CMO) -> removed from BOTH CMO and Super Admin
        app2 = self._create_leave(self.sales_user)
        sa_notif2 = self._create_leave_notif(self.super_admin, app2, step=1, action_required=True)
        cmo_notif2 = self._create_leave_notif(self.cmo, app2, step=1, action_required=True)

        resp3 = sa_client.post(f"/api/v1/leave/{app2.id}/approve/")
        self.assertEqual(resp3.status_code, 200)

        sa_notif2.refresh_from_db()
        cmo_notif2.refresh_from_db()
        self.assertFalse(sa_notif2.action_required)
        self.assertEqual(sa_notif2.action_status, "approved")
        self.assertFalse(cmo_notif2.action_required)
        self.assertEqual(cmo_notif2.action_status, "approved")
        self.assertEqual(cmo_client.get("/api/auth/notifications/?action_required=true").data["count"], 0)
        self.assertEqual(sa_client.get("/api/auth/notifications/?action_required=true").data["count"], 0)

    @patch("chat.notifications.send_system_notification")
    @patch("chat.notifications.send_whatsapp_with_fallback")
    def test_reading_notification_keeps_action_required_until_approved_or_rejected(self, _mock_wa, _mock_notif):
        app = self._create_leave(self.sales_user)
        sa_notif = self._create_leave_notif(self.super_admin, app, step=1, action_required=True)
        info_notif = NotificationHistory.objects.create(
            user=self.super_admin,
            title="Employee Violation",
            body="Late entry recorded",
            data={"type": "employee_violation", "violation_type": "late_entry"},
            notification_type="attendance",
            is_read=False,
            action_required=False,
            action_status="none",
        )

        sa_client = APIClient()
        sa_client.force_authenticate(user=self.super_admin)

        # Marking all notifications as read must NOT clear action_required
        patch_resp = sa_client.patch("/api/auth/notifications/")
        self.assertEqual(patch_resp.status_code, 200)

        sa_notif.refresh_from_db()
        info_notif.refresh_from_db()
        self.assertTrue(sa_notif.is_read)
        self.assertTrue(sa_notif.action_required)
        self.assertEqual(sa_notif.action_status, "pending")
        self.assertFalse(info_notif.action_required)

        # Action-required tab STILL contains sa_notif and NOT info_notif
        ar_resp = sa_client.get("/api/auth/notifications/?action_required=true")
        self.assertEqual(ar_resp.status_code, 200)
        self.assertEqual(ar_resp.data["count"], 1)
        self.assertEqual(ar_resp.data["action_required_count"], 1)
        self.assertEqual(ar_resp.data["data"][0]["id"], str(sa_notif.id))

        # Non-action-required tab contains info_notif
        non_ar_resp = sa_client.get("/api/auth/notifications/?action_required=false")
        self.assertEqual(non_ar_resp.status_code, 200)
        self.assertEqual(non_ar_resp.data["count"], 1)
        self.assertEqual(non_ar_resp.data["data"][0]["id"], str(info_notif.id))

        # Now Super Admin rejects the leave -> even though sa_notif was already is_read=True,
        # action_required MUST become False and action_status='rejected'
        rej_resp = sa_client.post(f"/api/v1/leave/{app.id}/reject/", {"reason": "Busy schedule"})
        self.assertEqual(rej_resp.status_code, 200)

        sa_notif.refresh_from_db()
        self.assertFalse(sa_notif.action_required)
        self.assertEqual(sa_notif.action_status, "rejected")
        self.assertIsNotNone(sa_notif.action_taken_at)

        # Action-required tab is now empty and action_status=rejected returns it
        ar_after = sa_client.get("/api/auth/notifications/?action_required=true")
        self.assertEqual(ar_after.data["count"], 0)
        self.assertEqual(ar_after.data["action_required_count"], 0)

        rej_filter = sa_client.get("/api/auth/notifications/?action_status=rejected")
        self.assertEqual(rej_filter.data["count"], 1)
        self.assertEqual(rej_filter.data["data"][0]["id"], str(sa_notif.id))

    def test_send_fcm_notification_sets_action_required_and_status(self):
        from chat.notifications import send_fcm_notification

        send_fcm_notification(
            token="",
            title="New Reimbursement Claim",
            body="Claim submitted",
            data={"reimbursement_id": "123", "type": "reimbursement_claim"},
            user_id=str(self.super_admin.id),
            notification_type="payroll",
            action_required=True,
        )
        send_fcm_notification(
            token="",
            title="Sales Event Updated",
            body="Event updated",
            data={"type": "sales_event_updated"},
            user_id=str(self.super_admin.id),
            notification_type="sales",
        )

        reimb_n = NotificationHistory.objects.get(user=self.super_admin, title="New Reimbursement Claim")
        event_n = NotificationHistory.objects.get(user=self.super_admin, title="Sales Event Updated")

        self.assertTrue(reimb_n.action_required)
        self.assertEqual(reimb_n.action_status, "pending")
        self.assertFalse(event_n.action_required)
        self.assertEqual(event_n.action_status, "none")

        # Mark reimbursement rejected -> clears action_required and sets action_status='rejected'
        mark_approval_notification_as_read(
            approval_type="reimbursement",
            record_id="123",
            is_final=True,
            action_status="rejected",
        )
        reimb_n.refresh_from_db()
        self.assertFalse(reimb_n.action_required)
        self.assertEqual(reimb_n.action_status, "rejected")
        self.assertTrue(reimb_n.is_read)
