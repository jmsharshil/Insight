import json
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings

from attendance.models import EmployeeAttendanceRecord
from auth_user.models import Organization
from branch.models import Branch
from chat.models import WhatsAppMessage
from leave.models import LeaveApplication, StudentLeaveApplication
from onboarding.models import Admission
from reimbursements.models import Reimbursement
from students.models import ParentLink, Student

User = get_user_model()


def _meta_button_payload(*, sender_from, wa_id, sender_name, payload, text, msg_id):
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "1578699527177983",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "918487996373",
                                "phone_number_id": "1168578376348442",
                            },
                            "contacts": [
                                {
                                    "profile": {"name": sender_name},
                                    "wa_id": wa_id,
                                }
                            ],
                            "messages": [
                                {
                                    "from": sender_from,
                                    "id": msg_id,
                                    "timestamp": "1795243238",
                                    "type": "button",
                                    "button": {
                                        "payload": payload,
                                        "text": text,
                                    },
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


@override_settings(WHATSAPP_CRM_WEBHOOK_URL="")
class WhatsAppWebhookApprovalButtonsTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.org = Organization.objects.create(name="Webhook Test Org")
        self.branch = Branch.objects.create(name="Main Branch", organization=self.org)

        self.faculty = User.objects.create_user(
            username="fac_wa",
            email="fac_wa@test.com",
            password="pass",
            role="faculty",
            name="Faculty One",
            phone="7016919565",
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        self.head_coordinator = User.objects.create_user(
            username="hc_wa",
            email="hc_wa@test.com",
            password="pass",
            role="head_coordinator",
            name="Tulsi HC",
            phone="7490021566",
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        # Stored with leading '0' like production DB
        self.branch_manager = User.objects.create_user(
            username="bm_wa",
            email="bm_wa@test.com",
            password="pass",
            role="branch_manager",
            name="Branch Mgr",
            phone="09664838362",
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        self.accountant = User.objects.create_user(
            username="acc_wa",
            email="acc_wa@test.com",
            password="pass",
            role="accountant",
            name="Accountant One",
            phone="9664838362",
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        self.super_admin = User.objects.create_user(
            username="sa_wa",
            email="sa_wa@test.com",
            password="pass",
            role="super_admin",
            name="Super Admin One",
            phone="9974545456",
            organization=self.org,
            is_active=True,
        )

    @patch("chat.webhook.WhatsAppWebhookView._mark_as_read")
    @patch("chat.notifications.send_whatsapp_with_fallback")
    @patch("chat.notifications.send_whatsapp_text")
    @patch("chat.notifications.send_system_notification")
    def test_faculty_leave_hc_then_bm_with_leading_zero_phone_and_attendance_sync(
        self, mock_sys, mock_wa_text, mock_wa_fb, mock_read
    ):
        leave = LeaveApplication.objects.create(
            applied_by=self.faculty,
            branch=self.branch,
            leave_type="casual",
            from_date=date(2026, 12, 15),
            to_date=date(2026, 12, 15),
            total_days=Decimal("1.0"),
            reason="Personal work",
            status="approval_pending",
        )

        # Step 1: Head Coordinator taps Approve (Meta sends '+91...' in from, '91...' in contacts.wa_id)
        body_hc = _meta_button_payload(
            sender_from="+917490021566",
            wa_id="917490021566",
            sender_name="Tulsi",
            payload=f"emp_leave_approve:{leave.id}",
            text="Approve",
            msg_id="wamid.hc.step1",
        )
        resp = self.client.post(
            "/api/v1/whatsapp/webhook/",
            data=json.dumps(body_hc),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)

        leave.refresh_from_db()
        self.assertEqual(leave.first_approver, self.head_coordinator)
        self.assertEqual(leave.status, "approval_pending")

        # Verify WhatsAppMessage resolved both sender_name and user despite '+91'
        logged = WhatsAppMessage.objects.get(wa_message_id="wamid.hc.step1")
        self.assertEqual(logged.sender_name, "Tulsi")
        self.assertEqual(logged.user, self.head_coordinator)

        # Step 2: Branch Manager (DB phone has leading '0') taps Approve -> final approval + attendance sync
        body_bm = _meta_button_payload(
            sender_from="+919664838362",
            wa_id="919664838362",
            sender_name="BM",
            payload=f"emp_leave_approve:{leave.id}",
            text="Approve",
            msg_id="wamid.bm.step2",
        )
        resp2 = self.client.post(
            "/api/v1/whatsapp/webhook/",
            data=json.dumps(body_bm),
            content_type="application/json",
        )
        self.assertEqual(resp2.status_code, 200)

        leave.refresh_from_db()
        self.assertEqual(leave.second_approver, self.branch_manager)
        self.assertEqual(leave.status, "approved")
        self.assertTrue(
            EmployeeAttendanceRecord.objects.filter(
                user=self.faculty,
                date=date(2026, 12, 15),
            ).exists()
        )

    @patch("chat.webhook.WhatsAppWebhookView._mark_as_read")
    @patch("chat.notifications.send_whatsapp_with_fallback")
    @patch("chat.notifications.send_whatsapp_text")
    @patch("chat.notifications.send_system_notification")
    def test_reimbursement_not_hijacked_by_student_leave_and_no_duplicate_sa_whatsapp(
        self, mock_sys, mock_wa_text, mock_wa_fb, mock_read
    ):
        # Also give the accountant's phone a parent account with 1 pending StudentLeaveApplication
        parent_user = User.objects.create_user(
            username="parent_same_phone",
            email="parent_same@test.com",
            password="pass",
            role="parents",
            name="Parent Same Phone",
            phone="9664838362",
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        student_user = User.objects.create_user(
            username="student_wa",
            email="student_wa@test.com",
            password="pass",
            role="student",
            name="Student One",
            organization=self.org,
            branch=self.branch,
            is_active=True,
        )
        admission = Admission.objects.create(
            first_name="Student",
            surname="One",
            email="student_wa@test.com",
            branch=self.branch,
            course="cseet",
            dob=date(2005, 1, 1),
            status="enrolled",
            phone_student="9000000001",
            tenth_percentage=90,
            tenth_percentile=90,
            twelfth_percentage=90,
            twelfth_percentile=90,
            attempt_year=2026,
        )
        student = Student.objects.create(
            user=student_user,
            branch=self.branch,
            admission=admission,
            admission_number="ADM-WA-0001",
            first_name="Student",
            surname="One",
            dob=date(2005, 1, 1),
            email="student_wa@test.com",
            phone_student="9000000001",
        )
        ParentLink.objects.create(parent=parent_user, student=student)
        student_leave = StudentLeaveApplication.objects.create(
            student=student,
            leave_type="casual",
            from_date=date(2026, 12, 16),
            to_date=date(2026, 12, 16),
            reason="Family event",
            status="pending",
            parent_consulted=False,
        )

        reimb = Reimbursement.objects.create(
            user=self.faculty,
            branch=self.branch,
            title="Stationery",
            amount=Decimal("450.00"),
            proof=SimpleUploadedFile("bill.pdf", b"%PDF-1.4", content_type="application/pdf"),
            status="pending",
        )

        # Accountant taps Approve on reimbursement button
        body = _meta_button_payload(
            sender_from="+919664838362",
            wa_id="919664838362",
            sender_name="Accountant",
            payload=f"reimb_approve:{reimb.id}",
            text="Approve",
            msg_id="wamid.reimb.acc",
        )
        resp = self.client.post(
            "/api/v1/whatsapp/webhook/",
            data=json.dumps(body),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)

        # Student leave must remain untouched
        student_leave.refresh_from_db()
        self.assertFalse(student_leave.parent_consulted)
        self.assertEqual(student_leave.status, "pending")

        # Reimbursement moved to approved_by_accountant
        reimb.refresh_from_db()
        self.assertEqual(reimb.status, "approved_by_accountant")
        self.assertEqual(reimb.accountant_approved_by, self.accountant)

        # Super Admin notified ONLY ONCE (no duplicate reimbursement_claim_update_ + reimbursement_claim_)
        sa_calls = [
            c for c in mock_wa_fb.call_args_list
            if c.kwargs.get("to") == self.super_admin.phone
        ]
        self.assertEqual(len(sa_calls), 1)
        self.assertEqual(sa_calls[0].kwargs.get("template_name"), "reimbursement_claim_")

        # Parent taps Approve on student leave button (with '+91' prefix) -> succeeds
        body_sl = _meta_button_payload(
            sender_from="+919664838362",
            wa_id="919664838362",
            sender_name="Parent",
            payload=f"approve_student_leave_{student_leave.id}",
            text="Approve Leave",
            msg_id="wamid.sl.parent",
        )
        resp_sl = self.client.post(
            "/api/v1/whatsapp/webhook/",
            data=json.dumps(body_sl),
            content_type="application/json",
        )
        self.assertEqual(resp_sl.status_code, 200)
        student_leave.refresh_from_db()
        self.assertTrue(student_leave.parent_consulted)

    @override_settings(WHATSAPP_CRM_WEBHOOK_URL="https://example.com/crm-webhook/")
    @patch("requests.post")
    @patch("chat.webhook.WhatsAppWebhookView._mark_as_read")
    def test_webhook_forwarding_skips_when_already_forwarded_header_present(self, mock_read, mock_post):
        body = {
            "object": "whatsapp_business_account",
            "entry": [],
        }
        resp = self.client.post(
            "/api/v1/whatsapp/webhook/",
            data=json.dumps(body),
            content_type="application/json",
            HTTP_X_INSIGHT_FORWARDED="1",
        )
        self.assertEqual(resp.status_code, 200)
        mock_post.assert_not_called()
