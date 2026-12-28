from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient

from auth_user.models import NotificationHistory, Organization, User, WebFCMToken
from chat.notifications import (
    notify_new_message,
    send_fcm_notification,
    send_system_notification,
)


class _SyncThread:
    def __init__(self, target=None, args=(), kwargs=None, **other):
        self._target = target
        self._args = args
        self._kwargs = kwargs or {}

    def start(self):
        if self._target:
            self._target(*self._args, **self._kwargs)


def _mock_fcm_response(status_code=200, payload=None):
    resp = MagicMock()
    resp.status_code = status_code
    body = payload if payload is not None else {"name": "projects/insight-test/messages/123"}
    resp.json.return_value = body
    resp.text = str(body)
    return resp


class WebPushFCMTests(TestCase):
    def setUp(self):
        self.blob_upload_patcher = patch("auditlog.blob_service.upload_log_file", return_value=True)
        self.blob_upload_patcher.start()
        self.blob_download_patcher = patch("auditlog.blob_service.download_log_file", return_value="")
        self.blob_download_patcher.start()

        self.client = APIClient()
        self.org = Organization.objects.create(name="WebPush Test Institute")

        self.super_admin = User.objects.create_user(
            username="wp_sa",
            email="wp_sa@test.com",
            password="pass",
            name="Super Admin",
            role="super_admin",
            organization=self.org,
            is_active=True,
            fcm_token="mobile_sa_token",
        )
        self.counsellor = User.objects.create_user(
            username="wp_counsellor",
            email="wp_counsellor@test.com",
            password="pass",
            name="Priya Counsellor",
            role="counsellor",
            organization=self.org,
            is_active=True,
            fcm_token="mobile_counsellor_token",
        )
        self.web_only_student = User.objects.create_user(
            username="wp_student",
            email="wp_student@test.com",
            password="pass",
            name="Aarav Student",
            role="student",
            organization=self.org,
            is_active=True,
            fcm_token="",
        )

    def tearDown(self):
        self.blob_download_patcher.stop()
        self.blob_upload_patcher.stop()

    # ── 1. Web FCM Token Registration / Unregistration APIs ──────────────────

    def test_register_list_and_unregister_web_tokens_preserve_mobile_token(self):
        # Counsellor has canDelete=False in RBAC — verify DELETE on web FCM endpoint still works
        self.client.force_authenticate(user=self.counsellor)

        # Register Chrome token
        resp1 = self.client.post(
            "/api/auth/fcm-token/web/",
            {
                "token": "web_chrome_token_1",
                "browser": "Chrome",
                "device_name": "Chrome on Windows",
            },
            format="json",
        )
        self.assertEqual(resp1.status_code, status.HTTP_200_OK)
        self.assertTrue(resp1.data["success"])
        self.assertTrue(resp1.data["created"])

        # Register Edge token (using alternate `fcm_token` key)
        resp2 = self.client.post(
            "/api/auth/fcm-token/web/",
            {
                "fcm_token": "web_edge_token_2",
                "browser": "Edge",
                "device_name": "Edge on Laptop",
            },
            format="json",
        )
        self.assertEqual(resp2.status_code, status.HTTP_200_OK)
        self.assertTrue(resp2.data["created"])

        # Mobile token must remain completely untouched
        self.counsellor.refresh_from_db()
        self.assertEqual(self.counsellor.fcm_token, "mobile_counsellor_token")

        # GET lists both active web tokens
        list_resp = self.client.get("/api/auth/fcm-token/web/")
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(list_resp.data["count"], 2)
        self.assertTrue(list_resp.data["is_registered"])

        # Unregister only Chrome token via DELETE with query param
        del_resp = self.client.delete("/api/auth/fcm-token/web/?token=web_chrome_token_1")
        self.assertEqual(del_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(del_resp.data["removed_count"], 1)

        # Edge token & mobile token still exist
        self.assertEqual(WebFCMToken.objects.filter(user=self.counsellor).count(), 1)
        self.assertTrue(WebFCMToken.objects.filter(user=self.counsellor, token="web_edge_token_2").exists())
        self.counsellor.refresh_from_db()
        self.assertEqual(self.counsellor.fcm_token, "mobile_counsellor_token")

        # Unregister Edge token via POST convenience endpoint
        unreg_resp = self.client.post(
            "/api/auth/fcm-token/web/unregister/",
            {"token": "web_edge_token_2"},
            format="json",
        )
        self.assertEqual(unreg_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(unreg_resp.data["removed_count"], 1)
        self.assertEqual(WebFCMToken.objects.filter(user=self.counsellor).count(), 0)

        # Mobile token STILL untouched
        self.counsellor.refresh_from_db()
        self.assertEqual(self.counsellor.fcm_token, "mobile_counsellor_token")

    def test_shared_browser_token_reassigned_on_new_user_login(self):
        # User A registers browser token
        self.client.force_authenticate(user=self.counsellor)
        self.client.post("/api/auth/fcm-token/web/", {"token": "shared_pc_token"}, format="json")
        self.assertEqual(WebFCMToken.objects.get(token="shared_pc_token").user, self.counsellor)

        # User B logs into the same browser and registers the same token
        self.client.force_authenticate(user=self.web_only_student)
        resp = self.client.post("/api/auth/fcm-token/web/", {"token": "shared_pc_token"}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertFalse(resp.data["created"])

        # Token must now belong exclusively to User B
        self.assertEqual(WebFCMToken.objects.filter(token="shared_pc_token").count(), 1)
        self.assertEqual(WebFCMToken.objects.get(token="shared_pc_token").user, self.web_only_student)

    def test_unregister_requires_token_or_all_flag(self):
        self.client.force_authenticate(user=self.counsellor)
        WebFCMToken.objects.create(user=self.counsellor, token="tok_keep")

        bad_resp = self.client.delete("/api/auth/fcm-token/web/")
        self.assertEqual(bad_resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(WebFCMToken.objects.filter(user=self.counsellor).count(), 1)

        all_resp = self.client.delete("/api/auth/fcm-token/web/?all=true")
        self.assertEqual(all_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(all_resp.data["removed_count"], 1)
        self.assertEqual(WebFCMToken.objects.filter(user=self.counsellor).count(), 0)

    # ── 2. FCM Payload (`webpush` + `android` + `apns`) & Multi-Device Send ──

    @override_settings(
        FRONTEND_BASE_URL="https://crm.insightinstitute.co",
        FIREBASE_WEB_ICON_URL="https://crm.insightinstitute.co/logo192.png",
        FIREBASE_WEB_BADGE_URL="https://crm.insightinstitute.co/badge.png",
    )
    @patch("chat.notifications.requests.post")
    @patch("chat.notifications._get_project_id", return_value="insight-test-proj")
    @patch("chat.notifications._get_access_token", return_value="fake-oauth-token")
    def test_send_fcm_notification_sends_to_mobile_and_web_with_single_history(
        self, _mock_token, _mock_proj, mock_post
    ):
        mock_post.return_value = _mock_fcm_response(200)
        WebFCMToken.objects.create(user=self.counsellor, token="web_chrome_1", browser="Chrome")
        WebFCMToken.objects.create(user=self.counsellor, token="web_edge_2", browser="Edge")

        result = send_fcm_notification(
            token=self.counsellor.fcm_token,
            title="New Lead Assigned",
            body="You have been assigned a new lead.",
            data={"type": "lead_assigned", "lead_id": "42"},
            route="/leads/42",
            user_id=str(self.counsellor.id),
            notification_type="leads",
        )

        # Single NotificationHistory record — NO duplicates!
        self.assertEqual(NotificationHistory.objects.filter(user=self.counsellor).count(), 1)
        hist = NotificationHistory.objects.get(user=self.counsellor)
        self.assertEqual(hist.data["route"], "/leads/42")

        # 3 push calls: 1 mobile + 2 web browsers
        self.assertEqual(mock_post.call_count, 3)
        sent_tokens = [call.kwargs["json"]["message"]["token"] for call in mock_post.call_args_list]
        self.assertEqual(sent_tokens[0], "mobile_counsellor_token")
        self.assertEqual(set(sent_tokens[1:]), {"web_chrome_1", "web_edge_2"})

        # Inspect FCM payload structure (android, apns, and webpush all present)
        msg = mock_post.call_args_list[0].kwargs["json"]["message"]
        self.assertEqual(msg["notification"], {"title": "New Lead Assigned", "body": "You have been assigned a new lead."})
        self.assertEqual(msg["android"]["priority"], "HIGH")
        self.assertEqual(msg["android"]["notification"]["channel_id"], "insight_default")
        self.assertEqual(msg["apns"]["payload"]["aps"]["content-available"], 1)
        self.assertEqual(msg["webpush"]["headers"]["Urgency"], "high")
        self.assertEqual(msg["webpush"]["notification"]["title"], "New Lead Assigned")
        self.assertEqual(msg["webpush"]["notification"]["body"], "You have been assigned a new lead.")
        self.assertEqual(msg["webpush"]["notification"]["icon"], "https://crm.insightinstitute.co/logo192.png")
        self.assertEqual(msg["webpush"]["notification"]["badge"], "https://crm.insightinstitute.co/badge.png")
        self.assertEqual(msg["webpush"]["fcm_options"]["link"], "https://crm.insightinstitute.co/leads/42")

        # Summary result reports all 3 succeeded
        self.assertEqual(result["status_code"], 200)
        self.assertEqual(result["total_tokens"], 3)
        self.assertEqual(result["sent_count"], 3)

        # Web tokens have last_used_at stamped
        for wt in WebFCMToken.objects.filter(user=self.counsellor):
            self.assertIsNotNone(wt.last_used_at)

    @override_settings(FRONTEND_BASE_URL="http://localhost:5173")
    @patch("chat.notifications.requests.post")
    @patch("chat.notifications._get_project_id", return_value="insight-test-proj")
    @patch("chat.notifications._get_access_token", return_value="fake-oauth-token")
    def test_webpush_omits_fcm_options_link_for_non_https_localhost(
        self, _mock_token, _mock_proj, mock_post
    ):
        mock_post.return_value = _mock_fcm_response(200)
        WebFCMToken.objects.create(user=self.web_only_student, token="web_local_tok")

        send_fcm_notification(
            token="",
            title="Exam Scheduled",
            body="Physics test tomorrow at 10 AM",
            data={"type": "exam_scheduled"},
            route="/exams",
            user_id=str(self.web_only_student.id),
            notification_type="exam",
        )

        self.assertEqual(mock_post.call_count, 1)
        msg = mock_post.call_args.kwargs["json"]["message"]
        self.assertEqual(msg["token"], "web_local_tok")
        self.assertNotIn("fcm_options", msg["webpush"])
        self.assertEqual(msg["data"]["route"], "/exams")
        self.assertEqual(NotificationHistory.objects.filter(user=self.web_only_student).count(), 1)

    @patch("chat.notifications.requests.post")
    @patch("chat.notifications._get_project_id", return_value="insight-test-proj")
    @patch("chat.notifications._get_access_token", return_value="fake-oauth-token")
    def test_unregistered_web_token_is_deactivated_automatically(
        self, _mock_token, _mock_proj, mock_post
    ):
        unreg_resp = _mock_fcm_response(
            404,
            {
                "error": {
                    "code": 404,
                    "message": "Requested entity was not found.",
                    "status": "NOT_FOUND",
                    "details": [{"errorCode": "UNREGISTERED"}],
                }
            },
        )
        ok_resp = _mock_fcm_response(200)
        # First call is mobile token (200), second call is stale web token (404)
        mock_post.side_effect = [ok_resp, unreg_resp]

        stale = WebFCMToken.objects.create(user=self.counsellor, token="stale_browser_token")

        send_fcm_notification(
            token=self.counsellor.fcm_token,
            title="Ping",
            body="Check token cleanup",
            user_id=str(self.counsellor.id),
        )

        stale.refresh_from_db()
        self.assertFalse(stale.is_active)
        # Mobile token must stay untouched
        self.counsellor.refresh_from_db()
        self.assertEqual(self.counsellor.fcm_token, "mobile_counsellor_token")

    # ── 3. Integration with notify_new_message, send_system_notification, Test API ──

    @patch("chat.notifications.threading.Thread", _SyncThread)
    @patch("chat.notifications.requests.post")
    @patch("chat.notifications._get_project_id", return_value="insight-test-proj")
    @patch("chat.notifications._get_access_token", return_value="fake-oauth-token")
    def test_notify_new_message_delivers_to_web_only_user_without_duplicates(
        self, _mock_token, _mock_proj, mock_post
    ):
        mock_post.return_value = _mock_fcm_response(200)
        WebFCMToken.objects.create(user=self.web_only_student, token="student_chrome_tok")
        WebFCMToken.objects.create(user=self.web_only_student, token="student_edge_tok")

        notify_new_message(
            room_id="room-99",
            message_id="msg-1",
            sender_name="Priya Counsellor",
            content="Please check your timetable",
            participant_ids=[str(self.counsellor.id), str(self.web_only_student.id)],
            sender_id=str(self.counsellor.id),
        )

        # Student has no mobile token, only 2 web tokens -> both get pushed, 1 history record
        self.assertEqual(NotificationHistory.objects.filter(user=self.web_only_student).count(), 1)
        self.assertEqual(mock_post.call_count, 2)
        sent_tokens = {call.kwargs["json"]["message"]["token"] for call in mock_post.call_args_list}
        self.assertEqual(sent_tokens, {"student_chrome_tok", "student_edge_tok"})

    @patch("chat.notifications.threading.Thread", _SyncThread)
    @patch("chat.notifications.requests.post")
    @patch("chat.notifications._get_project_id", return_value="insight-test-proj")
    @patch("chat.notifications._get_access_token", return_value="fake-oauth-token")
    def test_super_admin_block_policy_also_blocks_web_push(
        self, _mock_token, _mock_proj, mock_post
    ):
        mock_post.return_value = _mock_fcm_response(200)
        WebFCMToken.objects.create(user=self.super_admin, token="sa_chrome_tok")

        # Fees notification is blocked for super_admin
        send_system_notification(
            user_id=str(self.super_admin.id),
            title="Fee Payment",
            body="Blocked for super admin",
            metadata={"payment_id": "p1", "skip_whatsapp": True},
            notification_type="fees",
        )
        self.assertEqual(NotificationHistory.objects.filter(user=self.super_admin).count(), 0)
        mock_post.assert_not_called()

    @patch("chat.notifications.requests.post")
    @patch("chat.notifications._get_project_id", return_value="insight-test-proj")
    @patch("chat.notifications._get_access_token", return_value="fake-oauth-token")
    def test_notification_api_works_for_web_only_user(
        self, _mock_token, _mock_proj, mock_post
    ):
        mock_post.return_value = _mock_fcm_response(200)
        self.client.force_authenticate(user=self.web_only_student)

        # Without any token -> 400
        resp_no_tok = self.client.post("/api/auth/test-notification/", {"title": "Hi", "body": "Test"}, format="json")
        self.assertEqual(resp_no_tok.status_code, status.HTTP_400_BAD_REQUEST)

        # Register web token -> TestNotificationAPIView now succeeds
        WebFCMToken.objects.create(user=self.web_only_student, token="student_web_test_tok")
        resp_ok = self.client.post("/api/auth/test-notification/", {"title": "Hi", "body": "Test"}, format="json")
        self.assertEqual(resp_ok.status_code, status.HTTP_200_OK)
        self.assertEqual(mock_post.call_count, 1)
        self.assertEqual(mock_post.call_args.kwargs["json"]["message"]["token"], "student_web_test_tok")
        self.assertEqual(NotificationHistory.objects.filter(user=self.web_only_student).count(), 1)

    # ── 4. Unified Logout API (/api/auth/logout/) ────────────────────────────

    def test_logout_api_removes_specific_web_token_and_preserves_other_browsers_and_mobile(self):
        self.client.force_authenticate(user=self.counsellor)
        WebFCMToken.objects.create(user=self.counsellor, token="chrome_tok", browser="Chrome")
        WebFCMToken.objects.create(user=self.counsellor, token="edge_tok", browser="Edge")

        resp = self.client.post("/api/auth/logout/", {"token": "chrome_tok"}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data["success"])
        self.assertEqual(resp.data["web_tokens_removed"], 1)
        self.assertFalse(resp.data["mobile_token_cleared"])

        # Chrome removed, Edge + mobile untouched
        self.assertFalse(WebFCMToken.objects.filter(user=self.counsellor, token="chrome_tok").exists())
        self.assertTrue(WebFCMToken.objects.filter(user=self.counsellor, token="edge_tok").exists())
        self.counsellor.refresh_from_db()
        self.assertEqual(self.counsellor.fcm_token, "mobile_counsellor_token")

    def test_logout_api_empty_body_matches_user_agent_and_preserves_mobile(self):
        self.client.force_authenticate(user=self.counsellor)
        WebFCMToken.objects.create(user=self.counsellor, token="chrome_tok", user_agent="ChromeUA/1.0")
        WebFCMToken.objects.create(user=self.counsellor, token="edge_tok", user_agent="EdgeUA/1.0")

        resp = self.client.post(
            "/api/auth/logout/",
            {},
            format="json",
            HTTP_USER_AGENT="ChromeUA/1.0",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["web_tokens_removed"], 1)
        self.assertFalse(resp.data["mobile_token_cleared"])

        self.assertFalse(WebFCMToken.objects.filter(user=self.counsellor, token="chrome_tok").exists())
        self.assertTrue(WebFCMToken.objects.filter(user=self.counsellor, token="edge_tok").exists())
        self.counsellor.refresh_from_db()
        self.assertEqual(self.counsellor.fcm_token, "mobile_counsellor_token")

    def test_logout_api_mobile_clears_mobile_token_without_touching_web(self):
        self.client.force_authenticate(user=self.counsellor)
        WebFCMToken.objects.create(user=self.counsellor, token="chrome_tok", browser="Chrome")

        resp = self.client.post("/api/auth/logout/", {"platform": "mobile"}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["web_tokens_removed"], 0)
        self.assertTrue(resp.data["mobile_token_cleared"])

        self.counsellor.refresh_from_db()
        self.assertEqual(self.counsellor.fcm_token, "")
        self.assertTrue(WebFCMToken.objects.filter(user=self.counsellor, token="chrome_tok").exists())
