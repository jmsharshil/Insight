from django.test import TestCase
from django.urls import reverse
from unittest.mock import patch, MagicMock
from auditlog.models import AuditLog
from auditlog.tasks import flush_logs_to_blob
from auth_user.models import User, Organization
from datetime import datetime
from django.utils import timezone


class AuditLogFlushTests(TestCase):
    @patch("auditlog.tasks.AuditLog")
    def test_flush_logs_to_blob_no_logs(self, mock_audit_log):
        """Test that flush does nothing when no unflushed logs exist."""
        # Mock the full queryset chain; list() will evaluate to empty
        mock_sliced_qs = []
        mock_order_by = MagicMock()
        mock_order_by.__getitem__.return_value = mock_sliced_qs
        mock_select = MagicMock()
        mock_select.order_by.return_value = mock_order_by
        mock_filter = MagicMock()
        mock_filter.select_related.return_value = mock_select
        mock_audit_log.objects.filter.return_value = mock_filter

        flush_logs_to_blob()

        mock_audit_log.objects.filter.assert_called_once_with(flushed_to_blob=False)
        mock_filter.select_related.assert_called_once_with("user", "organization")
        mock_order_by.__getitem__.assert_called_once_with(slice(None, 500))

    @patch("auditlog.tasks.upload_log_file")
    @patch("auditlog.tasks.AuditLog")
    def test_flush_logs_to_blob_exception(self, mock_audit_log, mock_upload):
        """Test exception handling during flush."""
        mock_audit_log.objects.filter.side_effect = Exception("Database error")

        with self.assertLogs("auditlog.tasks", level="ERROR") as log_cm:
            flush_logs_to_blob()

        self.assertTrue(
            any("Error during flush: Database error" in msg for msg in log_cm.output)
        )

    @patch("auditlog.tasks.upload_log_file")
    @patch("auditlog.tasks.AuditLog")
    def test_flush_logs_to_blob_success(self, mock_audit_log, mock_upload_log_file):
        """Test successful flush with realistic mocks, grouping, and bulk update."""
        now = timezone.now()
        mock_org = MagicMock()
        mock_org.name = "TestOrg"
        mock_user = MagicMock()
        mock_user.name = "Test User"
        mock_user.email = "test@example.com"
        mock_user.role = "admin"
        mock_user.id = 42

        mock_log1 = MagicMock(
            id=1,
            flushed_to_blob=False,
            timestamp=now,
            organization=mock_org,
            user=mock_user,
            user_id=42,
            organization_id=1,
            action="CREATE",
            method="POST",
            path="/api/v1/exams/1/schedule/",
            endpoint_name="exam-schedule",
            status_code=200,
            query_params="",
            request_body="{}",
            response_summary='{"success": "bool"}',
            ip_address="127.0.0.1",
            user_agent="Mozilla/5.0",
            target_model="",
            target_id="",
        )
        mock_log2 = MagicMock(
            id=2,
            flushed_to_blob=False,
            timestamp=now,
            organization=mock_org,
            user=mock_user,
            user_id=42,
            organization_id=1,
            action="CREATE",
            method="POST",
            path="/api/v1/exams/1/submit/",
            endpoint_name="exam-submit",
            status_code=200,
            query_params="",
            request_body='{"session_id": 99}',
            response_summary='{"submitted": "bool"}',
            ip_address="127.0.0.1",
            user_agent="Mozilla/5.0",
            target_model="",
            target_id="",
        )

        # Mock the queryset chain properly (filter -> select_related -> order_by -> slice)
        mock_sliced_qs = [mock_log1, mock_log2]
        mock_order_by = MagicMock()
        mock_order_by.__getitem__.return_value = mock_sliced_qs  # for [:BATCH_SIZE]
        mock_select = MagicMock()
        mock_select.order_by.return_value = mock_order_by
        mock_filter = MagicMock()
        mock_filter.select_related.return_value = mock_select
        mock_audit_log.objects.filter.return_value = mock_filter

        mock_upload_log_file.return_value = True

        flush_logs_to_blob()

        # Verify query for unflushed logs
        mock_audit_log.objects.filter.assert_any_call(flushed_to_blob=False)
        mock_filter.select_related.assert_called_once_with("user", "organization")
        mock_order_by.__getitem__.assert_called_once_with(slice(None, 500))

        # Verify upload called (with grouped data - note: defaultdict groups into 1 call here)
        self.assertEqual(mock_upload_log_file.call_count, 1)
        args, _ = mock_upload_log_file.call_args
        self.assertEqual(args[0], "TestOrg")  # organization_name
        self.assertEqual(args[1], "Test User")  # user_name
        self.assertEqual(len(args[3]), 2)  # 2 log entries in list

        # Verify mark-as-flushed (second filter + update)
        mock_audit_log.objects.filter.assert_any_call(id__in=[1, 2])
        # Since filter mock is reused, check that update was called
        mock_audit_log.objects.filter.return_value.update.assert_called_once_with(
            flushed_to_blob=True
        )


class AuditLogAdminTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Test Org")
        self.admin_user = User.objects.create_superuser(
            username="audit_admin",
            email="audit_admin@example.com",
            password="testpassword123",
            name="Audit Admin",
            organization=self.org,
        )
        self.client.force_login(self.admin_user)

    def test_add_audit_log_from_admin(self):
        add_url = reverse("admin:auditlog_auditlog_add")
        get_resp = self.client.get(add_url)
        self.assertEqual(get_resp.status_code, 200)

        post_data = {
            "user": str(self.admin_user.id),
            "organization": str(self.org.id),
            "action": "CREATE",
            "event": "Manual admin entry",
            "method": "POST",
            "path": "/api/v1/manual/",
            "endpoint_name": "manual-entry",
            "status_code": 201,
            "query_params": "",
            "request_body": '{"note": "test"}',
            "response_summary": '{"ok": true}',
            "ip_address": "127.0.0.1",
            "user_agent": "AdminPanel",
            "target_model": "leads.Lead",
            "target_id": "42",
            "timestamp_0": "2026-12-04",
            "timestamp_1": "12:00:00",
            "flushed_to_blob": False,
        }
        post_resp = self.client.post(add_url, post_data)
        self.assertEqual(post_resp.status_code, 302)

        log = AuditLog.objects.get(path="/api/v1/manual/")
        self.assertEqual(log.user, self.admin_user)
        self.assertEqual(log.organization, self.org)
        self.assertEqual(log.action, "CREATE")
        self.assertEqual(log.event, "Manual admin entry")
        self.assertEqual(log.method, "POST")
        self.assertEqual(log.status_code, 201)
        self.assertEqual(log.target_model, "leads.Lead")
        self.assertEqual(log.target_id, "42")

    def test_edit_audit_log_from_admin(self):
        log = AuditLog.objects.create(
            user=self.admin_user,
            organization=self.org,
            action="READ",
            event="Initial event",
            method="GET",
            path="/api/v1/initial/",
            status_code=200,
        )
        change_url = reverse("admin:auditlog_auditlog_change", args=[log.id])
        get_resp = self.client.get(change_url)
        self.assertEqual(get_resp.status_code, 200)

        post_data = {
            "user": str(self.admin_user.id),
            "organization": str(self.org.id),
            "action": "UPDATE",
            "event": "Updated event",
            "method": "PATCH",
            "path": "/api/v1/updated/",
            "endpoint_name": "updated-view",
            "status_code": 200,
            "query_params": "a=1",
            "request_body": "{}",
            "response_summary": "{}",
            "ip_address": "10.0.0.1",
            "user_agent": "AdminPanel",
            "target_model": "",
            "target_id": "",
            "timestamp_0": "2026-12-04",
            "timestamp_1": "12:30:00",
            "flushed_to_blob": True,
        }
        post_resp = self.client.post(change_url, post_data)
        self.assertEqual(post_resp.status_code, 302)

        log.refresh_from_db()
        self.assertEqual(log.action, "UPDATE")
        self.assertEqual(log.event, "Updated event")
        self.assertEqual(log.method, "PATCH")
        self.assertEqual(log.path, "/api/v1/updated/")
        self.assertTrue(log.flushed_to_blob)
