from datetime import date
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from auth_user.models import Organization, User
from leads.models import Lead, LeadFeedback, SalesDailyPlan
from leads.views import (
    LeadDetailView,
    LeadFeedbackListView,
    LeadListView,
    LeadStatusUpdateView,
    SalesDailyPlanDetailView,
    SalesDailyPlanView,
)
from leads.serializers import InquirySerializer


class InquiryQualificationOptionalTests(TestCase):
    def test_inquiry_can_be_submitted_without_qualification(self):
        serializer = InquirySerializer(data={
            'form_type': 'inquiry',
            'first_name': 'Prospective Student',
            'surname': 'Example',
            'father_name': 'Parent Example',
            'phone_student': '9876543210',
            'phone_father': '9876543211',
            'course': 'cseet',
            'group_module': 'full',
            'batch_attempt': 'june',
            'street': '123 Main Street',
            'city': 'Ahmedabad',
            'state': 'Gujarat',
            'reference': 'google',
            'consent': True,
            'inquiry_date': '2026-06-01',
            'tenth_school': 'Example School',
            'tenth_percentage': '80.00',
            'tenth_percentile': '85.00',
        })

        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertNotIn('qualification', serializer.validated_data)


class BranchlessContactLeadVisibilityTests(TestCase):
    def test_branchless_contact_lead_is_visible_to_organization_admin(self):
        organization = Organization.objects.create(name='Test Organization')
        admin = User.objects.create_user(
            username='lead-admin',
            email='lead-admin@example.com',
            password='password',
            role='super_admin',
            organization=organization,
        )
        Lead.objects.create(
            form_type='contact',
            first_name='Public Contact',
            phone_student='33333',
            course='cseet',
            consent=True,
            branch=None,
        )
        request = APIRequestFactory().get('/api/v1/leads/')
        force_authenticate(request, user=admin)

        response = LeadListView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        names = [lead['first_name'] for lead in response.data['data']]
        self.assertIn('Public Contact', names)


class SalesDailyPlanConflictTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.organization = Organization.objects.create(name='Sales Org')
        self.sales_user = User.objects.create_user(
            username='sales-exec',
            email='sales-exec@example.com',
            password='password',
            role='sales_executive',
            organization=self.organization,
        )
        self.plan_date = date(2026, 12, 10)

    def _create_plan(self, payload):
        request = self.factory.post('/api/v1/sales/plans/', payload, format='json')
        force_authenticate(request, user=self.sales_user)
        return SalesDailyPlanView.as_view()(request)

    def _patch_plan(self, plan_id, payload):
        request = self.factory.patch(f'/api/v1/sales/plans/{plan_id}/', payload, format='json')
        force_authenticate(request, user=self.sales_user)
        return SalesDailyPlanDetailView.as_view()(request, pk=plan_id)

    def _delete_plan(self, plan_id):
        request = self.factory.delete(f'/api/v1/sales/plans/{plan_id}/')
        force_authenticate(request, user=self.sales_user)
        return SalesDailyPlanDetailView.as_view()(request, pk=plan_id)

    def test_cancelled_plan_does_not_conflict_with_new_plan_in_same_slot(self):
        payload = {
            'plan_date': self.plan_date.isoformat(),
            'type': 'School Visit',
            'start_time': '14:00',
            'end_time': '16:00',
            'place': 'ABC School',
        }
        first_resp = self._create_plan(payload)
        self.assertEqual(first_resp.status_code, 201)
        first_plan_id = first_resp.data['id']

        # Cancel the first plan via DELETE endpoint
        cancel_resp = self._delete_plan(first_plan_id)
        self.assertEqual(cancel_resp.status_code, 200)

        # Creating a new plan for the exact same 2 PM - 4 PM slot must succeed
        second_resp = self._create_plan({
            **payload,
            'type': 'Seminar',
        })
        self.assertEqual(second_resp.status_code, 201)
        self.assertEqual(
            SalesDailyPlan.objects.filter(user=self.sales_user, plan_date=self.plan_date).count(),
            2,
        )

    def test_patch_cancelled_plan_allows_rebooking_and_blocks_reactivation_conflict(self):
        payload = {
            'plan_date': self.plan_date.isoformat(),
            'type': 'School Visit',
            'start_time': '14:00',
            'end_time': '16:00',
        }
        first_resp = self._create_plan(payload)
        self.assertEqual(first_resp.status_code, 201)
        first_plan_id = first_resp.data['id']

        # Cancel via PATCH
        cancel_resp = self._patch_plan(first_plan_id, {'status': 'cancelled'})
        self.assertEqual(cancel_resp.status_code, 200)

        # Create active plan in the same time slot
        second_resp = self._create_plan({**payload, 'type': 'Exhibition'})
        self.assertEqual(second_resp.status_code, 201)

        # Creating a third active plan in the same slot must still conflict (400)
        third_resp = self._create_plan({**payload, 'type': 'Meeting'})
        self.assertEqual(third_resp.status_code, 400)

        # Updating notes on the cancelled plan must NOT conflict
        edit_cancelled_resp = self._patch_plan(first_plan_id, {'description': 'Cancelled due to rain'})
        self.assertEqual(edit_cancelled_resp.status_code, 200)

        # Re-activating the cancelled plan into an occupied slot MUST conflict (400)
        reactivate_resp = self._patch_plan(first_plan_id, {'status': 'scheduled'})
        self.assertEqual(reactivate_resp.status_code, 400)

    def test_updating_existing_plan_via_post_does_not_self_conflict(self):
        payload = {
            'plan_date': self.plan_date.isoformat(),
            'type': 'School Visit',
            'start_time': '14:00',
            'end_time': '16:00',
        }
        create_resp = self._create_plan(payload)
        self.assertEqual(create_resp.status_code, 201)

        update_resp = self._create_plan({
            **payload,
            'id': create_resp.data['id'],
            'description': 'Updated agenda',
        })
        self.assertEqual(update_resp.status_code, 200)


class ContactFormBrochureWhatsAppTests(TestCase):
    def test_contact_form_queues_brochure_and_video_whatsapp_templates(self):
        from unittest.mock import patch

        brochure_url = "https://insightsinstitutes.blob.core.windows.net/media/IIPS_Brochure.pdf"
        thumbnail_url = "https://img.youtube.com/vi/8cf1jzWKrks/maxresdefault.jpg"
        with patch('leads.utils.CONTACT_FORM_BROCHURE_URL', brochure_url), \
             patch('leads.utils.CONTACT_FORM_VIDEO_THUMBNAIL_URL', thumbnail_url), \
             patch('chat.notifications.send_whatsapp_with_fallback', return_value='task-123') as mock_wa, \
             patch('core.utils.notify_users_by_role'):
            request = APIRequestFactory().post(
                '/api/v1/leads/',
                {
                    'form_type': 'contact',
                    'first_name': 'Rahul',
                    'phone_student': '9876543210',
                    'course': 'cseet',
                    'consent': True,
                },
                format='json',
            )
            response = LeadListView.as_view()(request)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(mock_wa.call_count, 2)

        brochure_kwargs = mock_wa.call_args_list[0].kwargs
        self.assertEqual(brochure_kwargs['to'], '9876543210')
        self.assertEqual(brochure_kwargs['template_name'], 'contact_form_brochure__')
        self.assertEqual(brochure_kwargs['language_code'], 'en')
        self.assertEqual(
            brochure_kwargs['components'],
            [
                {
                    'type': 'header',
                    'parameters': [
                        {
                            'type': 'document',
                            'document': {
                                'link': brochure_url,
                                'filename': 'IIPS_Brochure.pdf',
                            },
                        }
                    ],
                }
            ],
        )

        video_kwargs = mock_wa.call_args_list[1].kwargs
        self.assertEqual(video_kwargs['to'], '9876543210')
        self.assertEqual(video_kwargs['template_name'], 'contact_form_video_')
        self.assertEqual(video_kwargs['language_code'], 'en_US')
        self.assertEqual(video_kwargs['delay_seconds'], 3)
        self.assertEqual(
            video_kwargs['components'],
            [
                {
                    'type': 'header',
                    'parameters': [
                        {
                            'type': 'image',
                            'image': {
                                'link': thumbnail_url,
                            },
                        }
                    ],
                }
            ],
        )

    def test_contact_form_skips_templates_when_urls_not_configured(self):
        from unittest.mock import patch

        with patch('leads.utils.CONTACT_FORM_BROCHURE_URL', ''), \
             patch('leads.utils.CONTACT_FORM_VIDEO_THUMBNAIL_URL', ''), \
             patch('chat.notifications.send_whatsapp_with_fallback') as mock_wa, \
             patch('core.utils.notify_users_by_role'):
            request = APIRequestFactory().post(
                '/api/v1/leads/',
                {
                    'form_type': 'contact',
                    'first_name': 'Priya',
                    'phone_student': '9876543219',
                    'course': 'cs_executive',
                    'consent': True,
                },
                format='json',
            )
            response = LeadListView.as_view()(request)

        self.assertEqual(response.status_code, 201, response.data)
        mock_wa.assert_not_called()

    def test_inquiry_form_queues_admission_then_brochure_and_video_whatsapp_templates(self):
        from unittest.mock import patch

        brochure_url = "https://insightsinstitutes.blob.core.windows.net/media/IIPS_Brochure.pdf"
        thumbnail_url = "https://img.youtube.com/vi/U0RfAivlOuE/maxresdefault.jpg"
        with patch('leads.utils.CONTACT_FORM_BROCHURE_URL', brochure_url), \
             patch('leads.utils.CONTACT_FORM_VIDEO_THUMBNAIL_URL', thumbnail_url), \
             patch('chat.notifications.send_whatsapp_with_fallback', return_value='task-123') as mock_wa, \
             patch('core.sender.send_email'), \
             patch('core.utils.notify_users_by_role'), \
             patch('chat.notifications.send_system_notification'):
            request = APIRequestFactory().post(
                '/api/v1/leads/',
                {
                    'form_type': 'inquiry',
                    'first_name': 'Amit',
                    'surname': 'Patel',
                    'father_name': 'Suresh Patel',
                    'phone_student': '9876543215',
                    'phone_father': '9876543216',
                    'course': 'cseet',
                    'group_module': 'full',
                    'batch_attempt': 'june',
                    'street': '123 Main Street',
                    'city': 'Ahmedabad',
                    'state': 'Gujarat',
                    'reference': 'google',
                    'consent': True,
                    'inquiry_date': '2026-06-01',
                    'tenth_school': 'Example School',
                    'tenth_percentage': '80.00',
                    'tenth_percentile': '85.00',
                },
                format='json',
            )
            response = LeadListView.as_view()(request)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['data']['stage'], 'visited')
        lead = Lead.objects.get(id=response.data['data']['lead_id'])
        self.assertEqual(lead.current_stage, 'visited')
        self.assertTrue(lead.is_visited)
        self.assertIsNone(lead.converted_at)
        self.assertFalse(lead.feedback_whatsapp_sent)

        student_calls = [
            call.kwargs for call in mock_wa.call_args_list
            if call.kwargs.get('to') == '9876543215'
        ]
        # Exact order on inquiry submission: brochure (0s) -> video (3s) -> admission (6s), NO feedback
        self.assertEqual(len(student_calls), 3)
        self.assertEqual(
            [c['template_name'] for c in student_calls],
            [
                'contact_form_brochure__',
                'contact_form_video_',
                'admission_process',
            ],
        )
        self.assertEqual(student_calls[0].get('delay_seconds', 0), 0)
        self.assertEqual(student_calls[0]['language_code'], 'en')
        self.assertEqual(student_calls[1]['delay_seconds'], 3)
        self.assertEqual(student_calls[1]['language_code'], 'en_US')
        self.assertEqual(student_calls[2]['delay_seconds'], 6)
        self.assertEqual(student_calls[2]['language_code'], 'en')

    def test_lead_status_change_to_converted_sends_no_whatsapp(self):
        from unittest.mock import patch

        organization = Organization.objects.create(name='Stage Org')
        admin = User.objects.create_user(
            username='stage-admin',
            email='stage-admin@example.com',
            password='password',
            role='super_admin',
            organization=organization,
        )

        # 1. Inquiry lead (starts in visited with Admission already created) -> converted
        brochure_url = "https://insightsinstitutes.blob.core.windows.net/media/IIPS_Brochure.pdf"
        thumbnail_url = "https://img.youtube.com/vi/U0RfAivlOuE/maxresdefault.jpg"
        with patch('leads.utils.CONTACT_FORM_BROCHURE_URL', brochure_url), \
             patch('leads.utils.CONTACT_FORM_VIDEO_THUMBNAIL_URL', thumbnail_url), \
             patch('chat.notifications.send_whatsapp_with_fallback', return_value='task-123') as mock_wa, \
             patch('core.sender.send_email'), \
             patch('core.utils.notify_users_by_role'), \
             patch('chat.notifications.send_system_notification'):
            create_req = APIRequestFactory().post(
                '/api/v1/leads/',
                {
                    'form_type': 'inquiry',
                    'first_name': 'Neha',
                    'surname': 'Shah',
                    'father_name': 'Kiran Shah',
                    'phone_student': '9876543220',
                    'phone_father': '9876543221',
                    'course': 'cseet',
                    'group_module': 'full',
                    'batch_attempt': 'june',
                    'street': '10 Ring Road',
                    'city': 'Ahmedabad',
                    'state': 'Gujarat',
                    'reference': 'google',
                    'consent': True,
                    'inquiry_date': '2026-06-01',
                    'tenth_school': 'Example School',
                    'tenth_percentage': '82.00',
                    'tenth_percentile': '87.00',
                },
                format='json',
            )
            create_resp = LeadListView.as_view()(create_req)
            self.assertEqual(create_resp.status_code, 201, create_resp.data)
            inquiry_lead_id = create_resp.data['data']['lead_id']

            mock_wa.reset_mock()

            patch_req = APIRequestFactory().patch(
                f'/api/v1/leads/{inquiry_lead_id}/status/',
                {'stage': 'converted', 'note': 'Student confirmed admission'},
                format='json',
            )
            force_authenticate(patch_req, user=admin)
            patch_resp = LeadStatusUpdateView.as_view()(patch_req, lead_id=inquiry_lead_id)

        self.assertEqual(patch_resp.status_code, 200, patch_resp.data)
        inquiry_lead = Lead.objects.get(id=inquiry_lead_id)
        self.assertEqual(inquiry_lead.current_stage, 'converted')
        self.assertIsNotNone(inquiry_lead.converted_at)
        mock_wa.assert_not_called()

        # 2. Contact lead (no prior Admission) -> converted also sends NO WhatsApp
        contact_lead = Lead.objects.create(
            form_type='contact',
            first_name='Rohan',
            surname='Mehta',
            phone_student='9876543225',
            course='cseet',
            consent=True,
            current_stage='visited',
        )
        with patch('chat.notifications.send_whatsapp_with_fallback', return_value='task-456') as mock_wa2, \
             patch('core.sender.send_email'), \
             patch('core.utils.notify_users_by_role'), \
             patch('chat.notifications.send_system_notification'):
            patch_req2 = APIRequestFactory().patch(
                f'/api/v1/leads/{contact_lead.id}/status/',
                {'stage': 'converted', 'note': 'Converted from visited'},
                format='json',
            )
            force_authenticate(patch_req2, user=admin)
            patch_resp2 = LeadStatusUpdateView.as_view()(patch_req2, lead_id=contact_lead.id)

        self.assertEqual(patch_resp2.status_code, 200, patch_resp2.data)
        contact_lead.refresh_from_db()
        self.assertEqual(contact_lead.current_stage, 'converted')
        self.assertIsNotNone(contact_lead.converted_at)
        mock_wa2.assert_not_called()

    def test_feedback_whatsapp_sent_once_on_followup_or_converted_when_counsellor_assigned(self):
        from unittest.mock import patch

        organization = Organization.objects.create(name='Feedback Stage Org')
        admin = User.objects.create_user(
            username='fb-stage-admin',
            email='fb-stage-admin@example.com',
            password='password',
            role='super_admin',
            organization=organization,
        )
        counsellor = User.objects.create_user(
            username='fb-counsellor',
            email='fb-counsellor@example.com',
            password='password',
            role='counsellor',
            organization=organization,
        )
        telecaller = User.objects.create_user(
            username='fb-telecaller',
            email='fb-telecaller@example.com',
            password='password',
            role='tele_caller',
            organization=organization,
        )

        # Case 1: Inquiry lead with counsellor assigned:
        # visited -> follow_up sends feedback ONCE; follow_up -> converted does NOT re-send.
        inquiry_lead = Lead.objects.create(
            form_type='inquiry',
            first_name='Aarav',
            surname='Joshi',
            phone_student='9876543301',
            course='cseet',
            consent=True,
            current_stage='visited',
            is_visited=True,
            assigned_to=counsellor,
            counsellor=counsellor,
        )
        with patch('chat.notifications.send_whatsapp_with_fallback', return_value='task-fb-1') as mock_wa, \
             patch('core.sender.send_email'), \
             patch('core.utils.notify_users_by_role'), \
             patch('chat.notifications.send_system_notification'):
            req_fu = APIRequestFactory().patch(
                f'/api/v1/leads/{inquiry_lead.id}/status/',
                {'stage': 'follow_up', 'followup_date': '2027-01-05T11:00:00Z', 'note': 'Follow up scheduled'},
                format='json',
            )
            force_authenticate(req_fu, user=admin)
            resp_fu = LeadStatusUpdateView.as_view()(req_fu, lead_id=inquiry_lead.id)

            self.assertEqual(resp_fu.status_code, 200, resp_fu.data)
            inquiry_lead.refresh_from_db()
            self.assertTrue(inquiry_lead.feedback_whatsapp_sent)
            self.assertEqual(mock_wa.call_count, 1)
            self.assertEqual(mock_wa.call_args.kwargs['template_name'], 'counselling_feedback')
            self.assertEqual(mock_wa.call_args.kwargs['to'], '9876543301')
            self.assertEqual(mock_wa.call_args.kwargs['delay_seconds'], 0)

            # Now move follow_up -> converted: feedback must NOT be sent again!
            mock_wa.reset_mock()
            req_conv = APIRequestFactory().patch(
                f'/api/v1/leads/{inquiry_lead.id}/status/',
                {'stage': 'converted', 'note': 'Confirmed admission'},
                format='json',
            )
            force_authenticate(req_conv, user=admin)
            resp_conv = LeadStatusUpdateView.as_view()(req_conv, lead_id=inquiry_lead.id)

            self.assertEqual(resp_conv.status_code, 200, resp_conv.data)
            mock_wa.assert_not_called()

        # Case 2: Contact lead with counsellor assigned moving directly visited -> converted
        # sends counselling_feedback ONCE (and does NOT send admission_process).
        contact_with_counsellor = Lead.objects.create(
            form_type='contact',
            first_name='Meera',
            surname='Desai',
            phone_student='9876543302',
            course='cseet',
            consent=True,
            current_stage='visited',
            assigned_to=counsellor,
        )
        with patch('chat.notifications.send_whatsapp_with_fallback', return_value='task-fb-2') as mock_wa2, \
             patch('core.sender.send_email'), \
             patch('core.utils.notify_users_by_role'), \
             patch('chat.notifications.send_system_notification'):
            req_direct = APIRequestFactory().patch(
                f'/api/v1/leads/{contact_with_counsellor.id}/status/',
                {'stage': 'converted', 'note': 'Direct conversion'},
                format='json',
            )
            force_authenticate(req_direct, user=admin)
            resp_direct = LeadStatusUpdateView.as_view()(req_direct, lead_id=contact_with_counsellor.id)

        self.assertEqual(resp_direct.status_code, 200, resp_direct.data)
        contact_with_counsellor.refresh_from_db()
        self.assertTrue(contact_with_counsellor.feedback_whatsapp_sent)
        self.assertEqual(mock_wa2.call_count, 1)
        self.assertEqual(mock_wa2.call_args.kwargs['template_name'], 'counselling_feedback')

        # Case 3: Lead with ONLY a telecaller (no counsellor assigned) moving to follow_up
        # and then converted sends NO feedback WhatsApp.
        tele_lead = Lead.objects.create(
            form_type='contact',
            first_name='Karan',
            surname='Patel',
            phone_student='9876543303',
            course='cseet',
            consent=True,
            current_stage='contacted',
            assigned_to=telecaller,
            tele_caller=telecaller,
        )
        with patch('chat.notifications.send_whatsapp_with_fallback', return_value='task-fb-3') as mock_wa3, \
             patch('core.sender.send_email'), \
             patch('core.utils.notify_users_by_role'), \
             patch('chat.notifications.send_system_notification'):
            req_t1 = APIRequestFactory().patch(
                f'/api/v1/leads/{tele_lead.id}/status/',
                {'stage': 'follow_up', 'followup_date': '2027-01-06T11:00:00Z', 'note': 'Call back'},
                format='json',
            )
            force_authenticate(req_t1, user=admin)
            resp_t1 = LeadStatusUpdateView.as_view()(req_t1, lead_id=tele_lead.id)
            self.assertEqual(resp_t1.status_code, 200, resp_t1.data)

            req_t2 = APIRequestFactory().patch(
                f'/api/v1/leads/{tele_lead.id}/status/',
                {'stage': 'converted', 'note': 'Converted without counsellor'},
                format='json',
            )
            force_authenticate(req_t2, user=admin)
            resp_t2 = LeadStatusUpdateView.as_view()(req_t2, lead_id=tele_lead.id)
            self.assertEqual(resp_t2.status_code, 200, resp_t2.data)

        tele_lead.refresh_from_db()
        self.assertFalse(tele_lead.feedback_whatsapp_sent)
        mock_wa3.assert_not_called()


class LeadFeedbackWebhookAndAPITests(TestCase):
    @staticmethod
    def _meta_flow_payload(*, sender_from, sender_name, msg_id, response_dict):
        import json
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
                                        "wa_id": sender_from,
                                    }
                                ],
                                "messages": [
                                    {
                                        "from": sender_from,
                                        "id": msg_id,
                                        "timestamp": "1798461500",
                                        "type": "interactive",
                                        "interactive": {
                                            "type": "nfm_reply",
                                            "nfm_reply": {
                                                "response_json": json.dumps(response_dict),
                                                "body": "Sent",
                                                "name": "flow",
                                            },
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                }
            ],
        }

    def test_webhook_stores_flow_feedback_idempotently_and_exposes_via_api(self):
        import json
        from unittest.mock import patch
        from django.test import Client, override_settings

        organization = Organization.objects.create(name='Feedback Org')
        admin = User.objects.create_user(
            username='fb-admin',
            email='fb-admin@example.com',
            password='password',
            role='super_admin',
            organization=organization,
        )
        lead = Lead.objects.create(
            form_type='inquiry',
            first_name='Karan',
            surname='Joshi',
            phone_student='9876543299',
            course='cseet',
            consent=True,
        )

        payload = self._meta_flow_payload(
            sender_from='919876543299',
            sender_name='Karan Joshi',
            msg_id='wamid.feedback.001',
            response_dict={
                'student_name': 'Karan Joshi',
                'mobile': '9876543299',
                'feedback_by': 'student',
                'counsellor': 'Priya Patel',
                'course': 'cseet',
                'knowledge': '5',
                'clarity': '4',
                'fees': '5',
                'communication': '5',
                'doubts': '4',
                'overall': '5',
                'remarks': 'Very helpful counsellors!',
                'flow_token': f'lead_feedback_{lead.id}',
            },
        )

        client = Client()
        with override_settings(WHATSAPP_CRM_WEBHOOK_URL=''), \
             patch('chat.webhook.WhatsAppWebhookView._mark_as_read'), \
             patch('auditlog.blob_service.upload_log_file', create=True):
            resp1 = client.post(
                '/api/v1/whatsapp/webhook/',
                data=json.dumps(payload),
                content_type='application/json',
            )
            # Meta webhook retry with same wamid must be idempotent
            resp2 = client.post(
                '/api/v1/whatsapp/webhook/',
                data=json.dumps(payload),
                content_type='application/json',
            )

        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(LeadFeedback.objects.count(), 1)

        fb = LeadFeedback.objects.first()
        self.assertEqual(fb.lead_id, lead.id)
        self.assertEqual(fb.student_name, 'Karan Joshi')
        self.assertEqual(fb.mobile, '9876543299')
        self.assertEqual(fb.feedback_by, 'student')
        self.assertEqual(fb.counsellor_name, 'Priya Patel')
        self.assertEqual(fb.course, 'cseet')
        self.assertEqual(fb.knowledge_rating, 5)
        self.assertEqual(fb.clarity_rating, 4)
        self.assertEqual(fb.fees_rating, 5)
        self.assertEqual(fb.communication_rating, 5)
        self.assertEqual(fb.doubts_rating, 4)
        self.assertEqual(fb.rating, 5)
        self.assertEqual(fb.suggestion, 'Very helpful counsellors!')
        self.assertEqual(fb.flow_token, f'lead_feedback_{lead.id}')

        # Fallback phone matching via submitted `mobile` when parent submits from a different WA number
        payload_fallback = self._meta_flow_payload(
            sender_from='919000011111',
            sender_name='Parent Joshi',
            msg_id='wamid.feedback.002',
            response_dict={
                'student_name': 'Karan Joshi',
                'mobile': '9876543299',
                'feedback_by': 'parent',
                'counsellor': 'Priya Patel',
                'course': 'executive',
                'knowledge': '3',
                'clarity': '4',
                'fees': '3',
                'communication': '4',
                'doubts': '3',
                'overall': '3',
                'flow_token': 'unused',
            },
        )
        with override_settings(WHATSAPP_CRM_WEBHOOK_URL=''), \
             patch('chat.webhook.WhatsAppWebhookView._mark_as_read'), \
             patch('auditlog.blob_service.upload_log_file', create=True):
            resp3 = client.post(
                '/api/v1/whatsapp/webhook/',
                data=json.dumps(payload_fallback),
                content_type='application/json',
            )
        self.assertEqual(resp3.status_code, 200)
        self.assertEqual(LeadFeedback.objects.count(), 2)
        fb2 = LeadFeedback.objects.get(wa_message_id='wamid.feedback.002')
        self.assertEqual(fb2.lead_id, lead.id)
        self.assertEqual(fb2.feedback_by, 'parent')
        self.assertEqual(fb2.course, 'executive')
        self.assertEqual(fb2.knowledge_rating, 3)
        self.assertEqual(fb2.clarity_rating, 4)
        self.assertEqual(fb2.fees_rating, 3)
        self.assertEqual(fb2.communication_rating, 4)
        self.assertEqual(fb2.doubts_rating, 3)
        self.assertEqual(fb2.rating, 3)
        self.assertEqual(fb2.suggestion, '')

        # Verify GET /api/v1/leads/feedbacks/
        list_req = APIRequestFactory().get('/api/v1/leads/feedbacks/')
        force_authenticate(list_req, user=admin)
        list_resp = LeadFeedbackListView.as_view()(list_req)
        self.assertEqual(list_resp.status_code, 200)
        self.assertEqual(list_resp.data['summary']['total_count'], 2)
        self.assertEqual(list_resp.data['summary']['average_rating'], 4.0)
        self.assertEqual(list_resp.data['summary']['average_knowledge_rating'], 4.0)
        self.assertEqual(list_resp.data['summary']['average_clarity_rating'], 4.0)
        self.assertEqual(list_resp.data['summary']['average_fees_rating'], 4.0)
        self.assertEqual(list_resp.data['summary']['average_communication_rating'], 4.5)
        self.assertEqual(list_resp.data['summary']['average_doubts_rating'], 3.5)

        # Verify LeadDetailView includes feedbacks with new fields
        detail_req = APIRequestFactory().get(f'/api/v1/leads/{lead.id}/')
        force_authenticate(detail_req, user=admin)
        detail_resp = LeadDetailView.as_view()(detail_req, lead_id=lead.id)
        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(len(detail_resp.data['data']['feedbacks']), 2)
        self.assertEqual(detail_resp.data['data']['feedbacks'][0]['overall_rating'], 3)

    def test_webhook_parses_meta_visual_flow_builder_keys_and_indexed_values(self):
        import json
        from unittest.mock import patch
        from django.test import Client, override_settings

        lead = Lead.objects.create(
            form_type='inquiry',
            first_name='Tulsi',
            surname='Kerai',
            phone_student='7490021566',
            course='cseet',
            consent=True,
        )

        meta_builder_response = {
            "flow_token": f"lead_feedback_{lead.id}",
            "screen_0_Name_of_Student_0": "Tulsi kerai",
            "screen_0_Mobile_Number_1": "7490021566",
            "screen_0_Feedback_given_by_2": "0_Student",
            "screen_0_Counsellors_Name_3": "Sgehhd",
            "screen_0_Course_Enquired_For_4": "0_CSEET",
            "screen_1_Course_knowledge_0": "1_4_-_Very_Good",
            "screen_1_Clarity_1": "3_2_-_Average",
            "screen_1_Fees__facilities_2": "3_2_-_Average",
            "screen_1_Communication_3": "3_2_-_Average",
            "screen_2_Doubt_solving_0": "2_3_-_Good",
            "screen_2_Choose_one_1": "2_3_-_Good",
            "screen_2_Your_remarks_2": "Jdjdjdn",
        }
        payload = self._meta_flow_payload(
            sender_from='917490021566',
            sender_name='Tulsi',
            msg_id='wamid.feedback.meta.builder.001',
            response_dict=meta_builder_response,
        )

        client = Client()
        with override_settings(WHATSAPP_CRM_WEBHOOK_URL=''), \
             patch('chat.webhook.WhatsAppWebhookView._mark_as_read'), \
             patch('auditlog.blob_service.upload_log_file', create=True):
            resp = client.post(
                '/api/v1/whatsapp/webhook/',
                data=json.dumps(payload),
                content_type='application/json',
            )

        self.assertEqual(resp.status_code, 200)
        fb = LeadFeedback.objects.get(wa_message_id='wamid.feedback.meta.builder.001')
        self.assertEqual(fb.lead_id, lead.id)
        self.assertEqual(fb.student_name, 'Tulsi Kerai')
        self.assertEqual(fb.mobile, '7490021566')
        self.assertEqual(fb.feedback_by, 'student')
        self.assertEqual(fb.counsellor_name, 'Sgehhd')
        self.assertEqual(fb.course, 'cseet')
        self.assertEqual(fb.knowledge_rating, 4)
        self.assertEqual(fb.clarity_rating, 2)
        self.assertEqual(fb.fees_rating, 2)
        self.assertEqual(fb.communication_rating, 2)
        self.assertEqual(fb.doubts_rating, 3)
        self.assertEqual(fb.rating, 3)
        self.assertEqual(fb.recommend, '')
        self.assertEqual(fb.suggestion, 'Jdjdjdn')

    def test_webhook_questions_only_flow_autofills_lead_and_assigned_counsellor(self):
        import json
        from unittest.mock import patch
        from django.test import Client, override_settings

        organization = Organization.objects.create(name='Questions Only Org')
        counsellor = User.objects.create_user(
            username='assigned-counsellor',
            email='assigned-counsellor@example.com',
            password='password',
            name='Priya Sharma',
            role='counsellor',
            organization=organization,
        )
        lead = Lead.objects.create(
            form_type='inquiry',
            first_name='Dev',
            surname='Patel',
            phone_student='9876543399',
            course='cs_executive',
            consent=True,
            current_stage='follow_up',
            assigned_to=counsellor,
            counsellor=counsellor,
        )

        # Questions-only WhatsApp Flow response (no student_name, mobile, feedback_by, counsellor, or course)
        questions_only_response = {
            "flow_token": f"lead_feedback_{lead.id}",
            "knowledge": "5",
            "clarity": "4",
            "fees": "5",
            "communication": "5",
            "doubts": "4",
            "overall": "5",
            "remarks": "Great counselling session!",
        }
        payload = self._meta_flow_payload(
            sender_from='919876543399',
            sender_name='Dev WA',
            msg_id='wamid.feedback.questions.only.001',
            response_dict=questions_only_response,
        )

        client = Client()
        with override_settings(WHATSAPP_CRM_WEBHOOK_URL=''), \
             patch('chat.webhook.WhatsAppWebhookView._mark_as_read'), \
             patch('auditlog.blob_service.upload_log_file', create=True):
            resp = client.post(
                '/api/v1/whatsapp/webhook/',
                data=json.dumps(payload),
                content_type='application/json',
            )

        self.assertEqual(resp.status_code, 200)
        fb = LeadFeedback.objects.get(wa_message_id='wamid.feedback.questions.only.001')
        self.assertEqual(fb.lead_id, lead.id)
        self.assertEqual(fb.student_name, 'Dev Patel')
        self.assertEqual(fb.mobile, '9876543399')
        self.assertEqual(fb.counsellor_name, 'Priya Sharma')
        self.assertEqual(fb.course, 'executive')
        self.assertEqual(fb.feedback_by, '')
        self.assertEqual(fb.knowledge_rating, 5)
        self.assertEqual(fb.clarity_rating, 4)
        self.assertEqual(fb.fees_rating, 5)
        self.assertEqual(fb.communication_rating, 5)
        self.assertEqual(fb.doubts_rating, 4)
        self.assertEqual(fb.rating, 5)
        self.assertEqual(fb.suggestion, 'Great counselling session!')

