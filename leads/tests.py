from datetime import date
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from auth_user.models import Organization, User
from leads.models import Lead, SalesDailyPlan
from leads.views import LeadListView, SalesDailyPlanDetailView, SalesDailyPlanView
from leads.models import Lead
from leads.serializers import InquirySerializer
from leads.views import LeadListView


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
