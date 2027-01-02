from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory, TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from auth_user.models import Organization
from batches.admin import SyllabusAdmin
from batches.models import Chapter, Course, CourseLevel, Subject, Syllabus, SyllabusModule
from batches.services import copy_syllabus_data

User = get_user_model()


class SyllabusCopyTestMixin:
    def _setup_sample_syllabus(self):
        self.org1 = Organization.objects.create(name='Org One')
        self.org2 = Organization.objects.create(name='Org Two')

        self.admin_user = User.objects.create_user(
            username='org1_admin',
            email='org1_admin@example.com',
            password='password123',
            role='admin_senior_executive',
            name='Org1 Admin',
            organization=self.org1,
            is_staff=True,
        )
        self.superuser = User.objects.create_superuser(
            username='super_tester',
            email='super@example.com',
            password='password123',
            name='Super Tester',
        )
        self.faculty_user = User.objects.create_user(
            username='faculty_one',
            email='faculty@example.com',
            password='password123',
            role='faculty',
            name='Faculty One',
            organization=self.org1,
        )

        self.course1 = Course.objects.create(
            organization=self.org1,
            name='CS Executive',
            code='CSE-TEST',
        )
        self.level1 = CourseLevel.objects.create(
            organization=self.org1,
            course=self.course1,
            name='Executive Level 1',
            course_type='cs_executive',
            order=1,
        )
        self.course2 = Course.objects.create(
            organization=self.org1,
            name='CS Professional',
            code='CSP-TEST',
        )
        self.level2 = CourseLevel.objects.create(
            organization=self.org1,
            course=self.course2,
            name='Professional Level 1',
            course_type='cs_professional',
            order=1,
        )

        # Source syllabus with modules, module-subjects, standalone subjects,
        # subject chapters, module chapters, direct syllabus chapters, and inactive items.
        self.source_syllabus = Syllabus.objects.create(
            organization=self.org1,
            level=self.level1,
            name='Old Syllabus 2022',
            year=2022,
            description='Original 2022 syllabus',
        )
        self.mod1 = SyllabusModule.objects.create(
            organization=self.org1,
            syllabus=self.source_syllabus,
            name='Module 1',
            order=1,
            description='First module',
        )
        self.inactive_mod = SyllabusModule.objects.create(
            organization=self.org1,
            syllabus=self.source_syllabus,
            name='Inactive Module',
            order=99,
            is_active=False,
        )

        self.mod_subject = Subject.objects.create(
            organization=self.org1,
            level=self.level1,
            syllabus=self.source_syllabus,
            module=self.mod1,
            name='Company Law',
        )
        self.standalone_subject = Subject.objects.create(
            organization=self.org1,
            level=self.level1,
            syllabus=self.source_syllabus,
            module=None,
            name='Tax Laws',
        )
        self.inactive_subject = Subject.objects.create(
            organization=self.org1,
            level=self.level1,
            syllabus=self.source_syllabus,
            module=self.mod1,
            name='Old Inactive Subject',
            is_active=False,
        )

        self.ch_mod_subj_1 = Chapter.objects.create(
            subject=self.mod_subject,
            syllabus=self.source_syllabus,
            module=self.mod1,
            name='Incorporation',
            order=1,
            description='Chapter 1 desc',
            duration_hours=6,
        )
        self.ch_mod_subj_1.faculties.add(self.faculty_user)

        self.ch_mod_subj_2 = Chapter.objects.create(
            subject=self.mod_subject,
            syllabus=self.source_syllabus,
            module=self.mod1,
            name='Share Capital',
            order=2,
            duration_hours=4,
        )
        self.ch_standalone_subj = Chapter.objects.create(
            subject=self.standalone_subject,
            syllabus=self.source_syllabus,
            module=None,
            name='Income Tax Basics',
            order=1,
            duration_hours=8,
        )
        self.ch_module_only = Chapter.objects.create(
            subject=None,
            syllabus=self.source_syllabus,
            module=self.mod1,
            name='Module Orientation',
            order=0,
            duration_hours=2,
        )
        self.ch_direct_syllabus = Chapter.objects.create(
            subject=None,
            syllabus=self.source_syllabus,
            module=None,
            name='General Overview',
            order=1,
            duration_hours=3,
        )
        self.ch_inactive = Chapter.objects.create(
            subject=self.mod_subject,
            syllabus=self.source_syllabus,
            module=self.mod1,
            name='Deprecated Chapter',
            order=99,
            duration_hours=5,
            is_active=False,
        )

        # Other organization's syllabus
        self.other_course = Course.objects.create(
            organization=self.org2,
            name='Other Org Course',
            code='OOC-TEST',
        )
        self.other_level = CourseLevel.objects.create(
            organization=self.org2,
            course=self.other_course,
            name='Other Level',
            order=1,
        )
        self.other_org_syllabus = Syllabus.objects.create(
            organization=self.org2,
            level=self.other_level,
            name='Other Org Syllabus',
            year=2025,
        )


class CopySyllabusServiceTests(SyllabusCopyTestMixin, TestCase):
    def setUp(self):
        self._setup_sample_syllabus()

    def test_copy_syllabus_data_copies_modules_subjects_and_chapters(self):
        target = Syllabus.objects.create(
            organization=self.org1,
            level=self.level1,
            name='New Syllabus 2026',
            year=2026,
        )

        summary = copy_syllabus_data(self.source_syllabus, target)

        self.assertEqual(summary, {
            'modules_copied': 1,
            'subjects_copied': 2,
            'chapters_copied': 5,
        })

        # Modules copied (inactive skipped)
        new_modules = list(target.modules.all())
        self.assertEqual(len(new_modules), 1)
        new_mod = new_modules[0]
        self.assertEqual(new_mod.name, 'Module 1')
        self.assertEqual(new_mod.order, 1)
        self.assertEqual(new_mod.description, 'First module')
        self.assertNotEqual(new_mod.id, self.mod1.id)

        # Subjects copied with fresh unique codes and recalculated total_hours
        new_subjects = {s.name: s for s in target.subjects.all()}
        self.assertEqual(set(new_subjects.keys()), {'Company Law', 'Tax Laws'})

        new_company_law = new_subjects['Company Law']
        self.assertEqual(new_company_law.module_id, new_mod.id)
        self.assertEqual(new_company_law.level_id, self.level1.id)
        self.assertNotEqual(new_company_law.code, self.mod_subject.code)
        self.assertEqual(new_company_law.total_hours, 10)  # 6 + 4 (inactive 5 excluded)

        new_tax = new_subjects['Tax Laws']
        self.assertIsNone(new_tax.module_id)
        self.assertNotEqual(new_tax.code, self.standalone_subject.code)
        self.assertEqual(new_tax.total_hours, 8)

        # Chapters copied accurately and faculties NOT copied
        cl_chapters = list(new_company_law.chapters.order_by('order'))
        self.assertEqual([c.name for c in cl_chapters], ['Incorporation', 'Share Capital'])
        self.assertEqual(cl_chapters[0].duration_hours, 6)
        self.assertEqual(cl_chapters[0].description, 'Chapter 1 desc')
        self.assertEqual(cl_chapters[0].faculties.count(), 0)

        # Module-only chapter and syllabus-direct chapter preserved
        mod_only_chapters = list(Chapter.objects.filter(module=new_mod, subject__isnull=True))
        self.assertEqual([c.name for c in mod_only_chapters], ['Module Orientation'])
        self.assertEqual(mod_only_chapters[0].syllabus_id, target.id)

        direct_chapters = list(
            Chapter.objects.filter(syllabus=target, subject__isnull=True, module__isnull=True)
        )
        self.assertEqual([c.name for c in direct_chapters], ['General Overview'])

        # Source syllabus untouched
        self.assertEqual(self.source_syllabus.modules.count(), 2)
        self.assertEqual(self.source_syllabus.subjects.count(), 3)
        self.assertEqual(self.ch_mod_subj_1.faculties.count(), 1)

    def test_copy_syllabus_data_ignores_self_copy(self):
        summary = copy_syllabus_data(self.source_syllabus, self.source_syllabus)
        self.assertEqual(summary, {
            'modules_copied': 0,
            'subjects_copied': 0,
            'chapters_copied': 0,
        })


class SyllabusCopyAPITests(SyllabusCopyTestMixin, TestCase):
    def setUp(self):
        self._setup_sample_syllabus()
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin_user)

    def test_api_create_syllabus_copies_from_existing_syllabus_same_level(self):
        url = reverse('syllabus-list', kwargs={
            'course_id': self.course1.id,
            'level_id': self.level1.id,
        })
        resp = self.client.post(
            url,
            {
                'name': 'Syllabus 2026',
                'year': 2026,
                'existing_syllabus': str(self.source_syllabus.id),
            },
            format='json',
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertTrue(resp.data['success'])
        data = resp.data['data']
        self.assertEqual(data['name'], 'Syllabus 2026')
        self.assertEqual(data['modules_count'], 1)
        self.assertEqual(len(data['modules']), 1)
        self.assertEqual(data['modules'][0]['name'], 'Module 1')
        self.assertEqual(len(data['modules'][0]['subjects']), 1)
        self.assertEqual(data['modules'][0]['subjects'][0]['name'], 'Company Law')
        self.assertEqual(len(data['subjects']), 1)
        self.assertEqual(data['subjects'][0]['name'], 'Tax Laws')
        self.assertNotIn('existing_syllabus', data)

    def test_api_create_syllabus_copies_from_another_course_level_same_org(self):
        url = reverse('syllabus-list', kwargs={
            'course_id': self.course2.id,
            'level_id': self.level2.id,
        })
        resp = self.client.post(
            url,
            {
                'name': 'Cross-Level Copy 2026',
                'year': 2026,
                'existing_syllabus': str(self.source_syllabus.id),
            },
            format='json',
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        new_syllabus = Syllabus.objects.get(pk=resp.data['data']['id'])
        self.assertEqual(new_syllabus.level_id, self.level2.id)
        for subj in new_syllabus.subjects.all():
            self.assertEqual(subj.level_id, self.level2.id)
            self.assertEqual(subj.syllabus_id, new_syllabus.id)

    def test_api_create_syllabus_without_or_empty_existing_syllabus(self):
        url = reverse('syllabus-list', kwargs={
            'course_id': self.course1.id,
            'level_id': self.level1.id,
        })
        resp1 = self.client.post(url, {'name': 'Blank Syllabus'}, format='json')
        self.assertEqual(resp1.status_code, 201, resp1.data)
        self.assertEqual(resp1.data['data']['modules_count'], 0)
        self.assertEqual(len(resp1.data['data']['subjects']), 0)

        resp2 = self.client.post(
            url,
            {'name': 'Empty String Syllabus', 'existing_syllabus': ''},
            format='multipart',
        )
        self.assertEqual(resp2.status_code, 201, resp2.data)
        self.assertEqual(resp2.data['data']['modules_count'], 0)

    def test_api_rejects_existing_syllabus_from_other_organization(self):
        url = reverse('syllabus-list', kwargs={
            'course_id': self.course1.id,
            'level_id': self.level1.id,
        })
        resp = self.client.post(
            url,
            {
                'name': 'Unauthorized Copy',
                'existing_syllabus': str(self.other_org_syllabus.id),
            },
            format='json',
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('existing_syllabus', resp.data['errors'])
        self.assertFalse(Syllabus.objects.filter(name='Unauthorized Copy').exists())

    def test_api_patch_ignores_existing_syllabus(self):
        target = Syllabus.objects.create(
            organization=self.org1,
            level=self.level1,
            name='Editable Syllabus',
        )
        url = reverse('syllabus-detail', kwargs={
            'course_id': self.course1.id,
            'level_id': self.level1.id,
            'pk': target.id,
        })
        resp = self.client.patch(
            url,
            {
                'name': 'Edited Syllabus',
                'existing_syllabus': str(self.source_syllabus.id),
            },
            format='json',
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        target.refresh_from_db()
        self.assertEqual(target.name, 'Edited Syllabus')
        self.assertEqual(target.modules.count(), 0)
        self.assertEqual(target.subjects.count(), 0)


class SyllabusCopyAdminTests(SyllabusCopyTestMixin, TestCase):
    def setUp(self):
        self._setup_sample_syllabus()
        self.site = AdminSite()
        self.admin = SyllabusAdmin(Syllabus, self.site)
        self.factory = RequestFactory()

    def _make_request(self, user, method='get'):
        request = getattr(self.factory, method)('/admin/batches/syllabus/add/')
        request.user = user
        setattr(request, 'session', 'session')
        setattr(request, '_messages', FallbackStorage(request))
        return request

    def test_admin_add_form_has_existing_syllabus_and_change_form_does_not(self):
        req = self._make_request(self.admin_user)

        add_fields = self.admin.get_fields(req, obj=None)
        self.assertIn('existing_syllabus', add_fields)
        self.assertEqual(add_fields.index('existing_syllabus'), add_fields.index('level') + 1)

        add_form_cls = self.admin.get_form(req, obj=None)
        qs = add_form_cls.base_fields['existing_syllabus'].queryset
        self.assertIn(self.source_syllabus, qs)
        self.assertNotIn(self.other_org_syllabus, qs)

        change_fields = self.admin.get_fields(req, obj=self.source_syllabus)
        self.assertNotIn('existing_syllabus', change_fields)

    def test_admin_save_model_copies_selected_existing_syllabus(self):
        req = self._make_request(self.superuser, method='post')
        form_cls = self.admin.get_form(req, obj=None)
        form = form_cls(data={
            'organization': str(self.org1.id),
            'level': str(self.level2.id),
            'existing_syllabus': str(self.source_syllabus.id),
            'name': 'Admin Copied Syllabus',
            'year': 2026,
            'description': 'Created from admin',
            'is_active': True,
        })
        self.assertTrue(form.is_valid(), form.errors)

        obj = form.save(commit=False)
        self.admin.save_model(req, obj, form, change=False)

        self.assertEqual(obj.modules.count(), 1)
        self.assertEqual(obj.subjects.count(), 2)
        self.assertEqual(
            Chapter.objects.filter(syllabus=obj).count(),
            5,
        )
        # Verify copied subjects belong to target level
        for subj in obj.subjects.all():
            self.assertEqual(subj.level_id, self.level2.id)
