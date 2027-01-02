import logging

from django.db import transaction

from .models import Lead, LeadStage, LeadAssignmentLog, STAGE_NEW


logger = logging.getLogger(__name__)

# Azure Blob URL of the brochure PDF sent with the `contact_form_brochure__` WhatsApp template
CONTACT_FORM_BROCHURE_URL = "https://insightsinstitutes.blob.core.windows.net/media/Receipt_RCT-202612-0010.pdf"

# Public HTTPS URL of the YouTube thumbnail image sent with the `contact_form_video_` WhatsApp template
# (e.g. https://img.youtube.com/vi/<VIDEO_ID>/maxresdefault.jpg or Azure Blob image URL)
CONTACT_FORM_VIDEO_THUMBNAIL_URL = "https://img.youtube.com/vi/U0RfAivlOuE/maxresdefault.jpg"


class LeadService:

    @staticmethod
    @transaction.atomic
    def create_lead(validated_data: dict, user=None) -> Lead:
        """
        Creates a Lead + initial LeadStage from validated serializer data.

        - Called from view after serializer.is_valid()
        - user = None means system created (form submission)
        - transaction.atomic ensures if anything fails, nothing saves

        Args:
            validated_data : dict  — from serializer.validated_data
            user           : User  — pass request.user if staff creates manually from CRM

        Returns:
            Lead instance
        """

        try:
            # ── Step 1: Extract document files separately ─────────────────────
            # Files can't go into Lead.objects.create() directly with other fields
            # We save the lead first, then attach files (because upload path needs lead.id)

            doc_fields = {
                key: validated_data.pop(key)
                for key in list(validated_data.keys())
                if key.startswith('doc_')
            }

            # ── Step 2: Remove form_type from data — already in validated_data ─
            # Set initial stage based on form type
            form_type = validated_data.get('form_type')
            # Inquiry forms start in 'visited' status; an Admission is still
            # auto-created below so the student receives the brochure, video,
            # and admission-form WhatsApp messages in order (feedback is sent
            # later when a lead with an assigned counsellor moves to follow_up
            # or converted).
            initial_stage = 'visited' if form_type == 'inquiry' else STAGE_NEW
            validated_data['current_stage'] = initial_stage

            # Mark inquiry leads as visited immediately
            if initial_stage == 'visited':
                validated_data['is_visited'] = True

            # ── Step 2b: Extract assigned_to before creating the Lead ──────────
            # It is already resolved to a User instance (or None) by the serializer.
            # Only honour it when a real user initiated the request (not a public form).
            assigned_to_user = validated_data.pop('assigned_to', None)
            if user is not None and assigned_to_user is not None:
                # Store on the lead (field exists on model)
                validated_data['assigned_to'] = assigned_to_user
            # If user is None (public form submission) we silently ignore assigned_to.

            # Auto-populate branch from assignee or creating staff user if not explicitly passed
            if not validated_data.get('branch'):
                from onboarding.utils import _first_user_branch
                for candidate in (validated_data.get('assigned_to'), user):
                    candidate_branch = _first_user_branch(candidate)
                    if candidate_branch is not None:
                        validated_data['branch'] = candidate_branch
                        break

            # Auto-populate role attribution fields from creator/assignee if not explicitly provided
            from incentives.services import infer_role_bucket_for_user
            for candidate in (user, validated_data.get('assigned_to')):
                if candidate is not None:
                    bucket = infer_role_bucket_for_user(candidate)
                    if bucket and not validated_data.get(bucket):
                        validated_data[bucket] = candidate

            # ── Step 3: Create the Lead ───────────────────────────────────────
            lead = Lead.objects.create(**validated_data)

            # ── Step 4: Attach documents if any (registration form) ───────────
            if doc_fields:
                LeadService._attach_documents(lead, doc_fields)

            # ── Step 5: Create initial stage history entry ────────────────────
            LeadStage.objects.create(
                lead=lead,
                stage=initial_stage,
                changed_by=user,        # None = form submission, User = staff manual entry
                note=f"Lead created via {lead.form_type} form."
            )

            # ── Step 6: Log initial assignment if one was set at creation ───────
            if lead.assigned_to is not None:
                LeadAssignmentLog.objects.create(
                    lead=lead,
                    assigned_from=None,
                    assigned_to=lead.assigned_to,
                    changed_by=user,
                    note=f"Initial assignment at lead creation by {user}."
                )
                logger.info(
                    f"Lead {lead.id} assigned to {lead.assigned_to} at creation."
                )

            # ── Step 7: Auto-create Admission for inquiry form submissions ────────
            # Inquiry forms carry full student details, so we immediately create
            # an Admission record and notify the student with an admission-form link.
            if form_type == 'inquiry':
                try:
                    LeadService.send_contact_form_brochure_whatsapp(lead, delay_seconds=0)
                except Exception as _exc:
                    logger.error(
                        f"send_contact_form_brochure_whatsapp failed for inquiry lead {lead.id}: {_exc}"
                    )
                    # Non-fatal — the lead was created successfully.
                try:
                    LeadService.send_contact_form_video_whatsapp(lead, delay_seconds=3)
                except Exception as _exc:
                    logger.error(
                        f"send_contact_form_video_whatsapp failed for inquiry lead {lead.id}: {_exc}"
                    )
                    # Non-fatal — the lead was created successfully.
                try:
                    LeadService.auto_create_admission_for_lead(
                        lead,
                        changed_by=user,
                        send_whatsapp=True,
                        whatsapp_delay_seconds=6,
                    )
                except Exception as _exc:
                    logger.error(
                        f"auto_create_admission_for_lead failed for lead {lead.id}: {_exc}"
                    )
                    # Non-fatal — the lead was created successfully.
            elif form_type == 'contact':
                try:
                    LeadService.send_contact_form_brochure_whatsapp(lead)
                except Exception as _exc:
                    logger.error(
                        f"send_contact_form_brochure_whatsapp failed for lead {lead.id}: {_exc}"
                    )
                    # Non-fatal — the lead was created successfully.
                try:
                    LeadService.send_contact_form_video_whatsapp(lead, delay_seconds=3)
                except Exception as _exc:
                    logger.error(
                        f"send_contact_form_video_whatsapp failed for lead {lead.id}: {_exc}"
                    )
                    # Non-fatal — the lead was created successfully.

            logger.info(f"Lead created successfully — ID: {lead.id} | Form: {lead.form_type}")

            return lead

        except Exception as e:
            # transaction.atomic rolls back everything above automatically
            logger.error(f"Lead creation failed — {str(e)} | Data: {validated_data}")
            raise

    # ─────────────────────────────────────────────────────────────────────────

    @staticmethod
    def send_contact_form_brochure_whatsapp(lead, delay_seconds: int = 0):
        """
        Send the Meta WhatsApp brochure template (`contact_form_brochure__`)
        to the person who submitted a contact or inquiry form, attaching the
        PDF brochure configured in `CONTACT_FORM_BROCHURE_URL`.
        """
        phone = (getattr(lead, 'phone_student', None) or '').strip()
        if not phone:
            logger.info(f"Lead {lead.id} has no phone_student; skipping contact brochure WhatsApp.")
            return None

        from core.sender import WhatsAppSender
        from chat.notifications import send_whatsapp_with_fallback

        brochure_url = (CONTACT_FORM_BROCHURE_URL or '').strip()
        if not brochure_url:
            logger.warning(
                f"CONTACT_FORM_BROCHURE_URL is not set; "
                f"skipping 'contact_form_brochure__' WhatsApp for lead {lead.id}."
            )
            return None

        components = WhatsAppSender.build_template_components(
            header_media={
                "type": "document",
                "link": brochure_url,
                "filename": "IIPS_Brochure.pdf",
            }
        )

        fallback_body = (
            "Thank you for contacting Insight Institute of Professional Studies (IIPS) – "
            "Ahmedabad’s Exclusive Institute for Company Secretary (CS) Education, "
            "proudly serving students since 2012.\n\n"
            "We are delighted to connect with you and look forward to guiding you towards "
            "a successful Company Secretary career!\n\n"
            f"Brochure: {brochure_url}\n"
            "Contact Us: 8487996373\n"
            "Visit Us: https://www.insightinstitute.co"
        )

        task_id = send_whatsapp_with_fallback(
            to=phone,
            template_name="contact_form_brochure__",
            language_code="en",
            components=components,
            delay_seconds=delay_seconds,
            fallback_body=fallback_body,
            notification_type='leads',
            metadata={
                'type': 'contact_form_brochure',
                'lead_id': str(lead.id),
                'form_type': lead.form_type,
            },
        )
        logger.info(
            f"Queued contact brochure WhatsApp template 'contact_form_brochure__' "
            f"for lead {lead.id} ({phone}) with {delay_seconds}s delay, task={task_id}"
        )
        return task_id

    @staticmethod
    def send_contact_form_video_whatsapp(lead, delay_seconds: int = 3):
        """
        Send the Meta WhatsApp video template (`contact_form_video_`) after the
        brochure message, attaching the YouTube thumbnail image configured in
        `CONTACT_FORM_VIDEO_THUMBNAIL_URL`.
        """
        phone = (getattr(lead, 'phone_student', None) or '').strip()
        if not phone:
            logger.info(f"Lead {lead.id} has no phone_student; skipping contact video WhatsApp.")
            return None

        from core.sender import WhatsAppSender
        from chat.notifications import send_whatsapp_with_fallback

        thumbnail_url = (CONTACT_FORM_VIDEO_THUMBNAIL_URL or '').strip()
        if not thumbnail_url:
            logger.warning(
                f"CONTACT_FORM_VIDEO_THUMBNAIL_URL is not set; "
                f"skipping 'contact_form_video_' WhatsApp for contact lead {lead.id}."
            )
            return None

        components = WhatsAppSender.build_template_components(
            header_media={
                "type": "image",
                "link": thumbnail_url,
            }
        )

        fallback_body = (
            "Watch our video from Insight Institute of Professional Studies (IIPS) "
            "to learn more about our Company Secretary (CS) coaching and student success journey!"
        )

        task_id = send_whatsapp_with_fallback(
            to=phone,
            template_name="contact_form_video_",
            language_code="en_US",
            components=components,
            delay_seconds=delay_seconds,
            fallback_body=fallback_body,
            notification_type='leads',
            metadata={
                'type': 'contact_form_video',
                'lead_id': str(lead.id),
                'form_type': lead.form_type,
            },
        )
        logger.info(
            f"Queued contact video WhatsApp template 'contact_form_video_' "
            f"for lead {lead.id} ({phone}) with {delay_seconds}s delay, task={task_id}"
        )
        return task_id

    @staticmethod
    def send_inquiry_feedback_whatsapp(lead, delay_seconds: int = 9):
        """
        Send the Meta WhatsApp Flow feedback template (`counselling_feedback`)
        after an inquiry form is submitted so the student/parent can rate their
        counselling experience.
        """
        phone = (getattr(lead, 'phone_student', None) or '').strip()
        if not phone:
            logger.info(f"Lead {lead.id} has no phone_student; skipping inquiry feedback WhatsApp.")
            return None

        from chat.notifications import send_whatsapp_with_fallback

        components = [
            {
                "type": "button",
                "sub_type": "flow",
                "index": "0",
                "parameters": [
                    {
                        "type": "action",
                        "action": {
                            "flow_token": f"lead_feedback_{lead.id}",
                        },
                    }
                ],
            }
        ]

        fallback_body = (
            "Your feedback matters to us!\n\n"
            "Thank you for considering Insight Institute for your Company Secretary (CS) journey.\n\n"
            "We would appreciate your honest feedback about the counselling session.\n\n"
            "Your feedback will help us improve our counselling standards and student experience."
        )

        task_id = send_whatsapp_with_fallback(
            to=phone,
            template_name="counselling_feedback",
            language_code="en",
            components=components,
            delay_seconds=delay_seconds,
            fallback_body=fallback_body,
            notification_type='leads',
            metadata={
                'type': 'counselling_feedback',
                'lead_id': str(lead.id),
                'form_type': lead.form_type,
            },
        )
        logger.info(
            f"Queued inquiry feedback WhatsApp Flow template 'counselling_feedback' "
            f"for lead {lead.id} ({phone}) with {delay_seconds}s delay, task={task_id}"
        )
        return task_id

    @staticmethod
    def has_assigned_counsellor(lead) -> bool:
        """
        Return True if the lead has a counsellor assigned (via `lead.counsellor`,
        `lead.assigned_to` holding the counsellor role, or `'counsellor'` in
        `lead.role_attributions`).
        """
        from incentives.services import _user_matches_role

        if getattr(lead, 'counsellor_id', None):
            return True
        assigned = getattr(lead, 'assigned_to', None)
        if assigned is not None and _user_matches_role(assigned, 'counsellor'):
            return True
        attrs = getattr(lead, 'role_attributions', None)
        if isinstance(attrs, dict) and attrs.get('counsellor'):
            return True
        return False

    @staticmethod
    def send_feedback_whatsapp_once(lead, delay_seconds: int = 0):
        """
        Send the counselling feedback WhatsApp Flow (`counselling_feedback`)
        at most ONCE per lead, and only if the lead has a counsellor assigned.
        """
        if getattr(lead, 'feedback_whatsapp_sent', False):
            logger.info(
                f"Lead {lead.id} already received feedback WhatsApp — skipping duplicate send."
            )
            return None

        if not LeadService.has_assigned_counsellor(lead):
            logger.info(
                f"Lead {lead.id} has no assigned counsellor — skipping feedback WhatsApp."
            )
            return None

        task_id = LeadService.send_inquiry_feedback_whatsapp(
            lead,
            delay_seconds=delay_seconds,
        )
        if task_id:
            Lead.objects.filter(pk=lead.pk).update(feedback_whatsapp_sent=True)
            lead.feedback_whatsapp_sent = True
        return task_id

    # ─────────────────────────────────────────────────────────────────────────

    @staticmethod
    def sync_lead_to_admission(lead, new_assignee=None, acting_user=None):
        """
        Propagate branch, counsellor, and role attribution fields from a Lead
        onto its linked Admission (e.g., inquiry leads whose Admission was
        auto-created before a counsellor or branch was assigned).
        """
        from onboarding.models import Admission
        from onboarding.utils import _first_user_branch
        from incentives.services import _user_matches_role

        if lead.branch_id is None:
            for candidate in (
                new_assignee,
                getattr(lead, 'assigned_to', None),
                getattr(lead, 'counsellor', None),
                acting_user if (acting_user and getattr(acting_user, 'is_authenticated', False)) else None,
            ):
                resolved_branch = _first_user_branch(candidate)
                if resolved_branch is not None:
                    lead.branch = resolved_branch
                    lead.save(update_fields=['branch', 'updated_at'])
                    break

        admission = Admission.objects.filter(lead=lead).first()
        if admission is None:
            return None

        update_fields = []
        if admission.branch_id is None and lead.branch_id is not None:
            admission.branch = lead.branch
            update_fields.append('branch')

        if new_assignee is not None and _user_matches_role(new_assignee, 'counsellor'):
            if admission.assigned_counsellor_id != new_assignee.id:
                admission.assigned_counsellor = new_assignee
                update_fields.append('assigned_counsellor')
            if admission.counsellor_id != new_assignee.id:
                admission.counsellor = new_assignee
                update_fields.append('counsellor')
        else:
            counsellor_candidate = (
                lead.assigned_to
                if (lead.assigned_to and _user_matches_role(lead.assigned_to, 'counsellor'))
                else getattr(lead, 'counsellor', None)
            )
            if counsellor_candidate is not None:
                if admission.assigned_counsellor_id is None:
                    admission.assigned_counsellor = counsellor_candidate
                    update_fields.append('assigned_counsellor')
                if admission.counsellor_id is None:
                    admission.counsellor = counsellor_candidate
                    update_fields.append('counsellor')

        for role_field in ('tele_caller', 'sales_person', 'front_desk'):
            lead_val = getattr(lead, role_field, None)
            if lead_val is not None and getattr(admission, f'{role_field}_id', None) is None:
                setattr(admission, role_field, lead_val)
                update_fields.append(role_field)

        if getattr(lead, 'role_attributions', None):
            merged_attr = dict(admission.role_attributions or {})
            changed = False
            for k, v in lead.role_attributions.items():
                if merged_attr.get(k) != v:
                    merged_attr[k] = v
                    changed = True
            if changed:
                admission.role_attributions = merged_attr
                update_fields.append('role_attributions')

        if update_fields:
            admission.save(update_fields=update_fields + ['updated_at'])
        return admission

    @staticmethod
    def auto_create_admission_for_lead(lead, changed_by=None, send_whatsapp=True, whatsapp_delay_seconds=0):
        """
        Auto-create an Admission record from a Lead and optionally send the
        student their admission-form link via email and WhatsApp.

        Called automatically when:
          - An inquiry form is submitted (create_lead, form_type='inquiry', send_whatsapp=True)
          - A CRM user manually moves a lead to the 'converted' stage (send_whatsapp=False)

        Args:
            lead                   : Lead instance (already saved)
            changed_by             : User | None — the actor (None for public form submissions)
            send_whatsapp          : bool — whether to dispatch WhatsApp messages (True on inquiry form,
                                     False on manual stage change to 'converted')
            whatsapp_delay_seconds : int — delay before sending the student `admission_process` template

        Returns:
            Admission instance, or None if one already exists.
        """
        from django.conf import settings
        from onboarding.models import Admission, AdmissionStatusHistory

        # Idempotent: if an Admission already exists (e.g. inquiry form), still sync
        # branch, counsellor, and attribution updates from the lead.
        if Admission.objects.filter(lead=lead).exists():
            LeadService.sync_lead_to_admission(lead, acting_user=changed_by)
            logger.info(f"Admission already exists for lead {lead.id} — synced lead updates and skipped auto-create.")
            return None

        auto_note = (
            f"Auto-created from inquiry form lead #{lead.id} (visited). "
            f"Waiting for student to submit the admission form."
            if lead.current_stage == 'visited'
            else f"Auto-created from converted lead #{lead.id}. "
                 f"Waiting for student to submit the admission form."
        )
        from incentives.services import _user_matches_role, infer_role_bucket_for_user
        from onboarding.utils import _first_user_branch

        # Only assign lead.assigned_to as counsellor if they actually hold the counsellor role
        assigned_counsellor = (
            lead.assigned_to
            if (lead.assigned_to and _user_matches_role(lead.assigned_to, 'counsellor'))
            else (getattr(lead, 'counsellor', None) if getattr(lead, 'counsellor_id', None) else None)
        )
        if lead.branch_id is None:
            for candidate in (assigned_counsellor, lead.assigned_to, changed_by):
                resolved_branch = _first_user_branch(candidate)
                if resolved_branch is not None:
                    lead.branch = resolved_branch
                    lead.save(update_fields=['branch', 'updated_at'])
                    break
        tele_caller_user = getattr(lead, 'tele_caller', None)
        sales_person_user = getattr(lead, 'sales_person', None)
        front_desk_user = getattr(lead, 'front_desk', None)
        if lead.assigned_to:
            bucket = infer_role_bucket_for_user(lead.assigned_to)
            if bucket == 'tele_caller' and not tele_caller_user:
                tele_caller_user = lead.assigned_to
            elif bucket == 'sales_person' and not sales_person_user:
                sales_person_user = lead.assigned_to
            elif bucket == 'front_desk' and not front_desk_user:
                front_desk_user = lead.assigned_to

        admission = Admission(
            id=lead.id,
            lead=lead,
            branch=lead.branch,
            status='form_pending',
            note=auto_note,
            assigned_counsellor=assigned_counsellor,
            first_name=lead.first_name,
            surname=lead.surname or '',
            father_name=lead.father_name or '',
            mother_name='',
            dob=None,
            category='gen',
            email=lead.email or '',
            email_parent='',
            phone_student=lead.phone_student or '',
            phone_student_2='',
            phone_father=lead.phone_father or '',
            phone_father_2='',
            street=lead.street or '',
            apartment=lead.apartment or '',
            city=lead.city or '',
            state=lead.state or '',
            pincode='',
            country=lead.country or 'India',
            course=lead.course or 'cseet',
            group_module=lead.group_module or 'full',
            batch_attempt=lead.batch_attempt or 'june',
            location=lead.location or '',
            qualification=lead.qualification or 'appearing_12',
            reference=lead.reference or 'none',
            incentive_source=getattr(lead, 'incentive_source', None),
            school=getattr(lead, 'school', None),
            school_name_manual=getattr(lead, 'school_name_manual', '') or '',
            tele_caller=tele_caller_user,
            counsellor=getattr(lead, 'counsellor', None) or assigned_counsellor,
            sales_person=sales_person_user,
            front_desk=front_desk_user,
            role_attributions=dict(getattr(lead, 'role_attributions', None) or {}),
            consent=True,
            tenth_board=lead.tenth_board or None,
            tenth_medium=lead.tenth_medium or None,
            tenth_school=lead.tenth_school or '',
            tenth_coaching=lead.tenth_coaching or '',
            tenth_percentage=lead.tenth_percentage or 0,
            tenth_percentile=lead.tenth_percentile or 0,
            twelfth_board=lead.twelfth_board or None,
            twelfth_medium=lead.twelfth_medium or None,
            twelfth_school=lead.twelfth_school or '',
            twelfth_coaching=lead.twelfth_coaching or '',
            twelfth_percentage=lead.twelfth_percentage or 0,
            twelfth_percentile=lead.twelfth_percentile or 0,
            grad_university=getattr(lead, 'grad_university', '') or '',
            grad_college=getattr(lead, 'grad_college', '') or '',
            grad_last_sem=getattr(lead, 'grad_last_sem', '') or '',
        )
        admission.save()

        AdmissionStatusHistory.objects.create(
            admission=admission,
            status='form_pending',
            changed_by=changed_by,
            note=auto_note,
        )

        counsellor_name = assigned_counsellor.name if assigned_counsellor else 'Unassigned'
        logger.info(
            f"Admission {admission.id} auto-created from lead {lead.id} "
            f"(inquiry form), counsellor: {counsellor_name}"
        )

        # ── Send admission-form link to student ───────────────────────────────
        adm_code = getattr(admission, 'admission_code', None) or getattr(admission, 'admission_number', None) or f"IIPS-{admission.id:06d}"
        admission_link = (
            f"{getattr(settings, 'FRONTEND_BASE_URL', 'http://127.0.0.1:5173')}"
            f"/insight/student/admission-form?id={adm_code}"
        )
        # Meta `admission_process` URL button is configured as:
        # https://<domain>/insight/student/admission-form?id={{1}}
        # Pass only the dynamic admission reference ID suffix.
        button_url_path = str(adm_code)
        org_name = (
            getattr(admission.branch.organization, 'name', 'Insight Institute of Professional Studies')
            if getattr(admission, 'branch', None) and getattr(admission.branch, 'organization', None)
            else 'Insight Institute of Professional Studies'
        )
        student_name = f"{admission.first_name or ''} {admission.surname or ''}".strip() or 'Student'
        admission_wa_components = [
            {
                "type": "body",
                "parameters": [
                    {"type": "text", "text": student_name},
                    {"type": "text", "text": org_name},
                    {"type": "text", "text": str(adm_code)},
                ],
            },
            {
                "type": "button",
                "sub_type": "url",
                "index": 0,
                "parameters": [
                    {"type": "text", "text": button_url_path}
                ],
            },
        ]
        text_content = (
            f"Hello {student_name},\n\n"
            f"Thank you for filling the inquiry form with {org_name}. "
            f"We have received your details and are ready to proceed with your admission (Admission Code: {adm_code}).\n\n"
            f"Please tap the link below to complete your admission form and upload the required documents:\n\n"
            f"{admission_link}\n\n"
            f"If you have any questions, feel free to reach out.\n\n"
            f"Best Regards,\n{org_name}"
        )

        if admission.email:
            try:
                from core.sender import send_email
                send_email(
                    to=admission.email,
                    subject="Complete Your Admission Process",
                    text=text_content,
                    template="emails/admission_process.html",
                    template_context={
                        'student_name': student_name,
                        'admission_link': admission_link,
                        'admission_code': adm_code,
                        'primary_color': '#ed7c31',
                        'org_name': org_name,
                    },
                    organization=admission.branch.organization if getattr(admission, 'branch', None) else None,
                )
                logger.info(f"Admission form email sent to {admission.email} for admission {adm_code}")
            except Exception as exc:
                logger.error(f"Failed to send admission form email to {admission.email}: {exc}")

        if send_whatsapp and admission.phone_student:
            try:
                from chat.notifications import send_whatsapp_with_fallback
                send_whatsapp_with_fallback(
                    to=admission.phone_student,
                    template_name="admission_process",
                    language_code="en",
                    components=admission_wa_components,
                    delay_seconds=whatsapp_delay_seconds,
                    fallback_body=text_content,
                )
                logger.info(f"Admission form WhatsApp sent to {admission.phone_student} for admission {adm_code}")
            except Exception as exc:
                logger.error(f"Failed to send admission form WhatsApp to {admission.phone_student}: {exc}")

        # ── Lead Notifications (System & optional WhatsApp) ────────────────────
        try:
            from core.utils import notify_users_by_role
            from chat.notifications import send_system_notification, send_whatsapp_with_fallback

            course_display = getattr(lead, 'get_course_display', lambda: lead.course)() if hasattr(lead, 'get_course_display') else (lead.course or '')
            branch = admission.branch or getattr(lead, 'branch', None)
            org = getattr(branch, 'organization', None) if branch else None

            # 1. System Notification to Administrative Roles
            if lead.current_stage == 'visited':
                notif_title = f"New Inquiry Lead (Visited): {student_name}"
                notif_body = (
                    f"Inquiry received for {course_display}. "
                    f"Lead #{lead.id} arrived in Visited status (Admission {adm_code})."
                )
                counsellor_title = f"Inquiry Lead Assigned: {student_name}"
            else:
                notif_title = f"New Converted Lead: {student_name}"
                notif_body = (
                    f"Inquiry received for {course_display}. "
                    f"Lead #{lead.id} auto-converted to Admission {adm_code}."
                )
                counsellor_title = f"Converted Lead Assigned: {student_name}"
            notif_metadata = {
                'type': 'lead_converted',
                'lead_id': str(lead.id),
                'admission_id': str(admission.id),
                'admission_code': str(adm_code),
                'course': str(lead.course or ''),
                'student_name': str(student_name),
                'route': f"/insight/admissions/{adm_code}",
                'skip_whatsapp': True,
            }
            roles_to_notify = ['super_admin', 'branch_manager', 'front_desk', 'admin_executive', 'counsellor']
            exclude_ids = [assigned_counsellor.id] if assigned_counsellor and hasattr(assigned_counsellor, 'id') else None
            notify_users_by_role(
                roles=roles_to_notify,
                title=notif_title,
                body=notif_body,
                organization=org,
                branch=branch,
                metadata=notif_metadata,
                notification_type='lead',
                exclude_user_ids=exclude_ids,
            )

            # 2. Targeted System Notification for Assigned Counsellor
            if assigned_counsellor and hasattr(assigned_counsellor, 'id'):
                try:
                    counsellor_body = (
                        f"Inquiry for {course_display} (Admission {adm_code}) has been assigned to you. "
                        f"Lead #{lead.id}."
                    )
                    send_system_notification(
                        user_id=str(assigned_counsellor.id),
                        title=counsellor_title,
                        body=counsellor_body,
                        metadata=notif_metadata,
                        notification_type='lead',
                    )
                except Exception as c_err:
                    logger.error(f"Failed notifying assigned counsellor {assigned_counsellor.id}: {c_err}")

            # 3. WhatsApp Notification to Assigned Counsellor (New Lead Arrived)
            # Note: `admission_process` template is sent ONLY to the student's phone above.
            from chat.notifications import is_super_admin_user
            if send_whatsapp and assigned_counsellor and getattr(assigned_counsellor, 'phone', None) and not is_super_admin_user(assigned_counsellor):
                try:
                    counsellor_wa_text = (
                        f"🔔 New Lead Arrived & Assigned!\n\n"
                        f"Student: {student_name}\n"
                        f"Course: {course_display}\n"
                        f"Phone: {admission.phone_student or lead.phone_student}\n"
                        f"Admission ID: {adm_code}\n\n"
                        f"Please follow up with the student."
                    )
                    send_whatsapp_with_fallback(
                        to=assigned_counsellor.phone,
                        fallback_body=counsellor_wa_text,
                        user_id=str(assigned_counsellor.id),
                    )
                    logger.info(f"New lead WhatsApp sent to counsellor {assigned_counsellor.phone} for lead {lead.id}")
                except Exception as wa_c_err:
                    logger.error(f"Failed to send WhatsApp to counsellor {assigned_counsellor.id}: {wa_c_err}")

        except Exception as notif_e:
            logger.error(f"Error dispatching converted lead notifications for lead {lead.id}: {notif_e}")

        return admission

    @staticmethod
    def update_stage(lead_id: int, new_stage: str, user, note: str = '') -> Lead:
        """
        Moves a lead to a new stage.
        Called from CRM when staff updates lead status.

        Args:
            lead_id   : int    — Lead primary key
            new_stage : str    — must be a valid Lead.StageType choice
            user      : User   — staff member making the change (required)
            note      : str    — optional note about why stage changed

        Returns:
            Updated Lead instance
        """

        try:
            lead = Lead.objects.get(id=lead_id)
        except Lead.DoesNotExist:
            logger.warning(f"Stage update failed — Lead ID {lead_id} not found.")
            raise

        old_stage = lead.current_stage

        if old_stage == new_stage:
            # No change — don't create duplicate history entry
            return lead

        with transaction.atomic():
            lead.current_stage = new_stage
            lead.save(update_fields=['current_stage', 'updated_at'])

            LeadStage.objects.create(
                lead=lead,
                stage=new_stage,
                changed_by=user,
                note=note or f"Stage changed from {old_stage} to {new_stage}."
            )

        logger.info(
            f"Lead ID {lead.id} stage updated — "
            f"{old_stage} → {new_stage} by {user}"
        )

        return lead

    # ─────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _attach_documents(lead: Lead, doc_fields: dict) -> None:
        """
        Saves document files to the lead instance.
        Called internally after lead is created (needs lead.id for file path).

        Args:
            lead       : Lead  — already saved Lead instance
            doc_fields : dict  — {'doc_signature': <file>, 'doc_photo': <file>, ...}
        """

        for field_name, file in doc_fields.items():
            if file:
                setattr(lead, field_name, file)

        lead.save(update_fields=list(doc_fields.keys()))


# ═══════════════════════════════════════════════════════════════════════════════
# Sales Attendance Approval Workflow & WhatsApp Integration
# ═══════════════════════════════════════════════════════════════════════════════

def get_sales_attendance_approvers(sales_user):
    """
    Returns users who are CMO or Super Admin in the user's organization.
    Both CMO and Super Admin are authorized to approve sales attendance selfies.
    """
    from django.contrib.auth import get_user_model
    from django.db.models import Q
    User = get_user_model()
    org = getattr(sales_user, 'organization', None)

    qs = User.objects.filter(is_active=True)
    if org:
        qs = qs.filter(Q(organization=org) | Q(organization__isnull=True))

    approvers = []
    seen_ids = set()
    for u in qs:
        if u.id == sales_user.id or u.id in seen_ids:
            continue
        roles = [u.role] + (getattr(u, 'additional_roles', None) or [])
        if 'cmo' in roles or 'super_admin' in roles or getattr(u, 'is_superuser', False):
            approvers.append(u)
            seen_ids.add(u.id)

    return approvers


def get_sales_attendance_super_admins(sales_user):
    """
    Returns users who are Super Admin in the user's organization.
    """
    from django.contrib.auth import get_user_model
    from django.db.models import Q
    User = get_user_model()
    org = getattr(sales_user, 'organization', None)

    qs = User.objects.filter(is_active=True)
    if org:
        qs = qs.filter(Q(organization=org) | Q(organization__isnull=True))

    super_admins = []
    seen_ids = set()
    for u in qs:
        if u.id == sales_user.id or u.id in seen_ids:
            continue
        roles = [u.role] + (getattr(u, 'additional_roles', None) or [])
        if 'super_admin' in roles or getattr(u, 'is_superuser', False):
            super_admins.append(u)
            seen_ids.add(u.id)

    return super_admins


def send_sales_attendance_whatsapp_notification(approval, approver, is_step2=False):
    """
    Sends WhatsApp notification with template quick-reply buttons (Approve / Reject)
    to CMO or Super Admin for a sales person's start_selfie or end_selfie attendance.
    Includes the uploaded selfie photo link for approver verification.
    If is_step2=True, informs Super Admin that CMO has already verified the request.
    """
    if not approver or not getattr(approver, 'phone', None):
        return

    import os
    from django.conf import settings
    from django.utils import timezone
    from chat.notifications import send_whatsapp_with_fallback

    applicant_name = " ".join(str(getattr(approval.user, 'name', None) or approval.user.email).split())[:60]
    approval_type_display = approval.get_approval_type_display()  # "Check In" or "Check Out"
    date_str = str(approval.date)
    time_str = timezone.localtime(approval.captured_at).strftime("%I:%M %p") if approval.captured_at else ""
    
    loc_parts = []
    if approval.latitude and approval.longitude:
        loc_parts.append(f"GPS: {approval.latitude}, {approval.longitude}")
    if getattr(approval.activity, 'name', None) and approval.activity.name != "Daily Field Operations":
        loc_parts.append(approval.activity.name)
    loc_str = " ".join(" | ".join(loc_parts).split())[:60] if loc_parts else "Field selfie GPS logged"

    # Resolve selfie photo URL
    photo_url = ""
    try:
        photo_field = getattr(approval.photo, 'photo', None) if getattr(approval, 'photo', None) else None
        if photo_field and hasattr(photo_field, 'url'):
            raw_url = photo_field.url
            if raw_url.startswith("http://") or raw_url.startswith("https://"):
                photo_url = raw_url
            else:
                base_url = (
                    getattr(settings, 'BACKEND_URL', None) or
                    getattr(settings, 'SITE_URL', None) or
                    getattr(settings, 'BASE_URL', None) or
                    os.environ.get('BACKEND_URL', '') or
                    os.environ.get('SITE_URL', '')
                )
                if not base_url:
                    for h in getattr(settings, 'ALLOWED_HOSTS', []):
                        if h and h not in ('*', '127.0.0.1', 'localhost') and not h.startswith('.'):
                            base_url = f"https://{h}"
                            break
                photo_url = f"{base_url.rstrip('/')}{raw_url}" if base_url else raw_url
    except Exception as e:
        logger.warning("[WA SALES ATT] Failed resolving photo URL: %s", e)
        photo_url = ""

    photo_display = photo_url or "No photo uploaded"

    if is_step2:
        cmo_name = getattr(approval.cmo_approved_by, 'name', None) or 'CMO'
        req_type_text = f"Sales {approval_type_display} (CMO Approved)"
        notif_body = (
            f"Sales Attendance Final Approval Request:\n"
            f"Salesperson: {applicant_name}\n"
            f"Request: {approval_type_display} (Verified by CMO {cmo_name})\n"
            f"Date & Time: {date_str} {time_str}\n"
            f"Location: {loc_str}\n"
            f"Selfie Photo: {photo_display}\n\n"
            f"Reply 'sales_att_approve:{approval.id}' to Approve or 'sales_att_reject:{approval.id}' to Reject."
        )
    else:
        req_type_text = f"Sales {approval_type_display}"
        notif_body = (
            f"Sales Attendance Approval Request:\n"
            f"Salesperson: {applicant_name}\n"
            f"Request: {approval_type_display}\n"
            f"Date & Time: {date_str} {time_str}\n"
            f"Location: {loc_str}\n"
            f"Selfie Photo: {photo_display}\n\n"
            f"Reply 'sales_att_approve:{approval.id}' to Approve or 'sales_att_reject:{approval.id}' to Reject."
        )

    template_name = getattr(
        settings,
        'WHATSAPP_SALES_ATTENDANCE_APPROVAL_TEMPLATE',
        os.environ.get('WHATSAPP_SALES_ATTENDANCE_APPROVAL_TEMPLATE', 'sales_attendance_approval_')
    )

    header_img_url = photo_url or (
        "https://insightinstitute-fufvf3dbe0grg2b3.centralindia-01.azurewebsites.net/static/images/payment_receipt_placeholder.png"
    )

    components = [
        {
            "type": "header",
            "parameters": [
                {
                    "type": "image",
                    "image": {"link": header_img_url}
                }
            ]
        },
        {
            "type": "body",
            "parameters": [
                {"type": "text", "text": str(applicant_name)},
                {"type": "text", "text": str(req_type_text)},
                {"type": "text", "text": str(date_str)},
                {"type": "text", "text": str(time_str)},
                {"type": "text", "text": str(loc_str)},
            ]
        },
        {
            "type": "button",
            "sub_type": "quick_reply",
            "index": "0",
            "parameters": [{"type": "payload", "payload": f"sales_att_approve:{approval.id}"}]
        },
        {
            "type": "button",
            "sub_type": "quick_reply",
            "index": "1",
            "parameters": [{"type": "payload", "payload": f"sales_att_reject:{approval.id}"}]
        }
    ]

    try:
        send_whatsapp_with_fallback(
            to=approver.phone,
            template_name=template_name,
            language_code="en",
            components=components,
            fallback_body=notif_body,
            user_id=str(approver.id),
        )
        logger.info("[WA SALES ATT] Sent approval notification (%s) for %s to %s (%s)", template_name, approval.id, approver.name, approver.phone)
    except Exception as e:
        logger.error("[WA SALES ATT] Failed sending approval notification for %s to %s: %s", approval.id, approver.id, e)


def notify_sales_event_change(*, plan=None, activity=None, action: str = 'created', actor=None):
    """
    Notify active super_admin users when an employee creates, updates, or cancels
    a sales event (SalesDailyPlan / SalesDailyActivity).
    """
    try:
        from django.contrib.auth import get_user_model
        from django.db.models import Q
        from chat.notifications import send_system_notification
        from core.utils import get_role_filter_q

        employee = actor or getattr(plan, 'user', None) or getattr(activity, 'user', None)
        if not employee:
            return

        employee_name = (
            getattr(employee, 'name', None)
            or getattr(employee, 'username', None)
            or getattr(employee, 'email', None)
            or 'Employee'
        )

        event_type_key = {
            'created': 'sales_event_created',
            'updated': 'sales_event_updated',
            'cancelled': 'sales_event_cancelled',
        }.get(action, 'sales_event_updated')

        action_label = {
            'created': 'Created',
            'updated': 'Updated',
            'cancelled': 'Cancelled',
        }.get(action, 'Updated')

        action_verb = {
            'created': 'created a new sales event',
            'updated': 'updated a sales event',
            'cancelled': 'cancelled a sales event',
        }.get(action, 'updated a sales event')

        event_name = (
            (getattr(plan, 'type', None) if plan else None)
            or (getattr(activity, 'name', None) if activity else None)
            or 'Sales Event'
        )
        event_date = (
            (getattr(plan, 'plan_date', None) if plan else None)
            or (getattr(activity, 'activity_date', None) if activity else None)
        )
        date_str = event_date.strftime('%d %b %Y') if hasattr(event_date, 'strftime') else str(event_date or '')
        place = (getattr(plan, 'place', '') if plan else '') or ''
        place_str = f" at {place}" if place else ""

        title = f"Sales Event {action_label}: {event_name}"
        date_part = f" on {date_str}" if date_str else ""
        body = f"{employee_name} {action_verb}: {event_name}{date_part}{place_str}."

        metadata = {
            'module': 'sales',
            'type': event_type_key,
            'action': action,
            'employee_id': str(employee.id),
            'employee_name': employee_name,
            'event_date': str(event_date or ''),
            'route': '/crm?tab=field-activities',
        }
        if plan is not None and getattr(plan, 'id', None):
            metadata['plan_id'] = str(plan.id)
        if activity is not None and getattr(activity, 'id', None):
            metadata['sales_activity_id'] = str(activity.id)

        org = getattr(employee, 'organization', None) or getattr(getattr(employee, 'branch', None), 'organization', None)
        User = get_user_model()
        sa_qs = User.objects.filter(get_role_filter_q(['super_admin']), is_active=True).exclude(id=employee.id)
        if org is not None:
            sa_qs = sa_qs.filter(Q(organization=org) | Q(organization__isnull=True))

        for sa in sa_qs.distinct():
            send_system_notification(
                user_id=str(sa.id),
                title=title,
                body=body,
                metadata=metadata,
                route='/crm?tab=field-activities',
                notification_type='sales',
            )
    except Exception as exc:
        logger.error("[SALES EVENT] Failed to notify super_admin of sales event %s: %s", action, exc)


def send_sales_attendance_approval_requests(approval):
    """
    Sends WhatsApp (template with Approve/Reject buttons) and in-app system notifications
    to BOTH CMO and Super Admin when a salesperson submits a check-in or check-out selfie.
    """
    from chat.notifications import send_system_notification
    approvers = get_sales_attendance_approvers(approval.user)
    if not approvers:
        logger.warning("[SALES ATT] No CMO or Super Admin approvers found for user %s", approval.user.id)
        return

    applicant_name = getattr(approval.user, 'name', 'Sales Employee')
    approval_type_display = approval.get_approval_type_display()

    for approver in approvers:
        # WhatsApp notification (template with Approve / Reject quick-reply buttons)
        send_sales_attendance_whatsapp_notification(approval, approver)

        # In-app / FCM notification (skip_whatsapp=True to avoid duplicate plain-text WA)
        try:
            send_system_notification(
                user_id=str(approver.id),
                title=f"Sales Attendance Approval Request: {applicant_name}",
                body=f"{applicant_name} submitted {approval_type_display} with selfie on {approval.date}. Please review and approve.",
                metadata={
                    "approval_id": str(approval.id),
                    "type": "sales_attendance_approval",
                    "skip_whatsapp": True,
                },
                notification_type="sales",
                action_required=True,
            )
        except Exception as e:
            logger.error("[SALES ATT] In-app notification to %s failed: %s", approver.id, e)


def send_sales_attendance_cmo_approved_to_super_admins(approval):
    """
    Called when CMO approves at Step 1.
    Sends ONE short WhatsApp status text + in-app notification to Super Admin(s)
    alerting them that CMO has approved and their final approval is pending.
    Does NOT re-send the `sales_attendance_approval_` template since Super Admin
    already received the Approve/Reject template initially when the selfie was uploaded.
    """
    from chat.notifications import send_system_notification, send_whatsapp_text
    super_admins = get_sales_attendance_super_admins(approval.user)
    if not super_admins:
        logger.warning("[SALES ATT] No Super Admin found for user %s to receive final approval", approval.user.id)
        return

    applicant_name = getattr(approval.user, 'name', 'Sales Employee')
    approval_type_display = approval.get_approval_type_display()
    cmo_name = getattr(approval.cmo_approved_by, 'name', None) or 'CMO'
    step2_meta = {
        "approval_id": str(approval.id),
        "type": "sales_attendance_approval",
        "step": "super_admin_final",
    }

    for sa in super_admins:
        # Short WhatsApp status message (does NOT re-send the approval template)
        if getattr(sa, 'phone', None):
            try:
                send_whatsapp_text(
                    to=sa.phone,
                    body=f"CMO {cmo_name} approved the {approval_type_display.lower()} request for {applicant_name} ({approval.date}). Your approval is pending.",
                    user_id=str(sa.id),
                    notification_type="sales",
                    metadata=step2_meta,
                )
            except Exception as e:
                logger.error("[SALES ATT] WhatsApp Step 2 text to Super Admin %s failed: %s", sa.id, e)

        # In-app / FCM notification only (skip_whatsapp=True to prevent duplicate WA)
        try:
            send_system_notification(
                user_id=str(sa.id),
                title=f"CMO Approved: Sales {approval_type_display} for {applicant_name}",
                body=f"CMO {cmo_name} approved the {approval_type_display.lower()} request for {applicant_name} ({approval.date}). Your final approval is pending.",
                metadata={**step2_meta, "skip_whatsapp": True},
                notification_type="sales",
                action_required=True,
            )
        except Exception as e:
            logger.error("[SALES ATT] In-app Step 2 notification to Super Admin %s failed: %s", sa.id, e)


def apply_sales_attendance_approval(approval, approver):
    """
    Applies approval for sales attendance:
    - If approver is CMO (and not Super Admin):
      - If status == 'pending': Moves status to 'cmo_approved', records cmo_approved_by & cmo_approved_at,
        and alerts Super Admin that final approval is pending. (Applicant is NOT notified yet).
      - If status == 'cmo_approved': Returns already approved by CMO.
    - If approver is Super Admin:
      - Can approve from 'pending' (direct approve) or from 'cmo_approved' (final approve).
      - Marks status as 'approved', creates/updates EmployeeAttendanceRecord, and notifies salesperson on final approval.
    """
    from django.utils import timezone
    from attendance.models import EmployeeAttendanceRecord
    from core.utils import get_user_branch_id
    from branch.models import Branch
    from chat.notifications import send_whatsapp_text, send_system_notification

    if approval.status == 'approved':
        return False, "This request has already been approved."
    if approval.status == 'rejected':
        return False, "This request has already been rejected."

    roles = [approver.role] + (getattr(approver, 'additional_roles', None) or [])
    user_is_sa = 'super_admin' in roles or getattr(approver, 'is_superuser', False)
    user_is_cmo = 'cmo' in roles

    if not user_is_sa and not user_is_cmo:
        return False, "Permission denied: Only CMO or Super Admin can approve sales attendance."

    now = timezone.now()
    applicant_name = getattr(approval.user, 'name', 'Employee')
    approval_type_disp = approval.get_approval_type_display()

    # ── CASE 1: CMO Approval (Step 1) ──────────────────────────────────────────
    if user_is_cmo and not user_is_sa:
        if approval.status == 'cmo_approved':
            return False, "This request has already been approved by CMO and is awaiting final Super Admin approval."

        approval.status = 'cmo_approved'
        approval.cmo_approved_by = approver
        approval.cmo_approved_at = now
        approval.save(update_fields=['status', 'cmo_approved_by', 'cmo_approved_at', 'updated_at'])

        # Notify Super Admins that CMO approved and approval is pending
        send_sales_attendance_cmo_approved_to_super_admins(approval)

        return True, "First approval completed by CMO. Awaiting Super Admin final approval."

    # ── CASE 2: Super Admin Direct / Final Approval ────────────────────────────
    approval.status = 'approved'
    approval.approved_by = approver
    approval.approved_at = now

    bid = get_user_branch_id(approval.user) or getattr(approval.user, 'branch_id', None)
    if not bid:
        first_branch = Branch.objects.filter(organization=approval.user.organization).first() or Branch.objects.first()
        bid = first_branch.id if first_branch else None

    # Clear stale absent record
    EmployeeAttendanceRecord.objects.filter(
        user=approval.user, date=approval.date, status='absent'
    ).delete()

    if approval.approval_type == 'check_in':
        today_local = timezone.localtime(now).date()
        existing_rec = EmployeeAttendanceRecord.objects.filter(
            user=approval.user, date=approval.date
        ).first()

        if existing_rec and existing_rec.checked_out_at:
            existing_rec.branch_id = existing_rec.branch_id or bid
            existing_rec.checked_in_at = approval.captured_at
            existing_rec.latitude = approval.latitude
            existing_rec.longitude = approval.longitude
            existing_rec.location_verified = False
            existing_rec.marked_by = approver
            existing_rec.check_in_method = 'selfie'
            existing_rec.status = 'present'
            existing_rec.save()
            from attendance.utils import apply_half_day_rule
            apply_half_day_rule(existing_rec, approval.user, existing_rec.checked_out_at)
            rec = existing_rec
        else:
            # Past-date check-in approved after the day already ended with no checkout:
            # match EOD rule (half_day for missing checkout, or absent if half-day leave was applied).
            if approval.date < today_local:
                has_half_day_leave = False
                try:
                    from leave.models import LeaveApplication
                    has_half_day_leave = LeaveApplication.objects.filter(
                        applied_by=approval.user,
                        from_date__lte=approval.date,
                        to_date__gte=approval.date,
                        is_half_day=True,
                        status__in=['approved', 'approval_pending'],
                    ).exists()
                except Exception:
                    pass
                checkin_status = 'absent' if has_half_day_leave else 'half_day'
            else:
                checkin_status = 'checkout_pending'

            rec, _ = EmployeeAttendanceRecord.objects.update_or_create(
                user=approval.user,
                date=approval.date,
                defaults={
                    'branch_id': bid,
                    'status': checkin_status,
                    'checked_in_at': approval.captured_at,
                    'latitude': approval.latitude,
                    'longitude': approval.longitude,
                    'location_verified': False,
                    'marked_by': approver,
                    'check_in_method': 'selfie',
                }
            )
        approval.attendance_record = rec
        approval.save()

    elif approval.approval_type == 'check_out':
        open_rec = EmployeeAttendanceRecord.objects.filter(
            user=approval.user,
            date=approval.date,
            checked_in_at__isnull=False,
        ).order_by('-checked_in_at').first()

        if open_rec:
            open_rec.checked_out_at = approval.captured_at
            open_rec.status = 'present'
            open_rec.check_out_method = 'selfie'
            if approval.latitude is not None and approval.longitude is not None:
                open_rec.checkout_latitude = approval.latitude
                open_rec.checkout_longitude = approval.longitude

            role = getattr(approval.user, 'role', '')
            if role not in {'faculty', 'sweeper', 'maid', 'driver'} and open_rec.checked_in_at:
                from decimal import Decimal
                checkout_time = approval.captured_at
                duration_mins = int((checkout_time - open_rec.checked_in_at).total_seconds() / 60)
                req_mins = 540
                target_dt = getattr(open_rec, 'date', None) or checkout_time.date()
                has_half_day_leave = False
                try:
                    from leave.models import LeaveApplication
                    if target_dt and hasattr(approval.user, 'id') and LeaveApplication.objects.filter(
                        applied_by=approval.user,
                        from_date__lte=target_dt,
                        to_date__gte=target_dt,
                        is_half_day=True,
                        status__in=['approved', 'approval_pending'],
                    ).exists():
                        req_mins = 300
                        has_half_day_leave = True
                except Exception:
                    pass

                if not has_half_day_leave:
                    if hasattr(approval.user, 'get_working_hours_for_date'):
                        dwh = approval.user.get_working_hours_for_date(target_dt)
                        if dwh > 0:
                            req_mins = int(Decimal(str(dwh)) * 60)
                    elif getattr(approval.user, 'working_hours', None) and approval.user.working_hours > 0:
                        req_mins = int(Decimal(str(approval.user.working_hours)) * 60)
                shortfall = max(0, req_mins - duration_mins)
                open_rec.shortfall_minutes = shortfall

            open_rec.save()
            from attendance.utils import apply_half_day_rule
            apply_half_day_rule(open_rec, approval.user, approval.captured_at)

            approval.attendance_record = open_rec
            approval.save()
        else:
            if bid:
                rec = EmployeeAttendanceRecord.objects.create(
                    user=approval.user,
                    branch_id=bid,
                    date=approval.date,
                    status='present',
                    checked_in_at=approval.captured_at,
                    checked_out_at=approval.captured_at,
                    latitude=approval.latitude,
                    longitude=approval.longitude,
                    location_verified=False,
                    checkout_latitude=approval.latitude,
                    checkout_longitude=approval.longitude,
                    checkout_location_verified=False,
                    marked_by=approver,
                    check_in_method='selfie',
                    check_out_method='selfie',
                )
                approval.attendance_record = rec
                approval.save()

    # Notify applicant of final approval (only on final approval)
    if getattr(approval.user, 'phone', None):
        try:
            send_whatsapp_text(
                to=approval.user.phone,
                body=f"Hello {applicant_name}, your sales {approval_type_disp.lower()} on {approval.date} has been APPROVED by Super Admin {approver.name}. Your attendance entry has arrived."
            )
        except Exception as e:
            logger.error("[SALES ATT] WhatsApp to applicant %s failed: %s", approval.user.id, e)

    try:
        send_system_notification(
            user_id=str(approval.user.id),
            title=f"Attendance {approval_type_disp} Approved",
            body=f"Your sales {approval_type_disp.lower()} on {approval.date} has been approved by Super Admin {approver.name}.",
            metadata={"approval_id": str(approval.id), "status": "approved", "skip_whatsapp": True}
        )
    except Exception as e:
        logger.error("[SALES ATT] In-app notification to applicant failed: %s", e)

    return True, f"Sales {approval.get_approval_type_display().lower()} approved successfully."


def apply_sales_attendance_rejection(approval, approver, reason=""):
    """
    Rejects the attendance request by CMO or Super Admin.
    """
    from django.utils import timezone
    from chat.notifications import send_whatsapp_text, send_system_notification

    if approval.status in ('approved', 'rejected'):
        return False, f"This request has already been {approval.get_status_display().lower()}."

    now = timezone.now()
    approval.status = 'rejected'
    approval.rejected_by = approver
    approval.rejected_at = now
    approval.rejection_reason = reason or f"Rejected by {approver.name}"
    approval.save()

    applicant_name = getattr(approval.user, 'name', 'Employee')
    approval_type_disp = approval.get_approval_type_display()

    # Notify applicant
    if getattr(approval.user, 'phone', None):
        try:
            send_whatsapp_text(
                to=approval.user.phone,
                body=f"Hello {applicant_name}, your sales {approval_type_disp.lower()} on {approval.date} was REJECTED by {approver.name}. Reason: {approval.rejection_reason}"
            )
        except Exception as e:
            logger.error("[SALES ATT] WhatsApp rejection to applicant %s failed: %s", approval.user.id, e)

    try:
        send_system_notification(
            user_id=str(approval.user.id),
            title=f"Attendance {approval_type_disp} Rejected",
            body=f"Your sales {approval_type_disp.lower()} on {approval.date} was rejected by {approver.name}.",
            metadata={"approval_id": str(approval.id), "status": "rejected", "skip_whatsapp": True}
        )
    except Exception as e:
        logger.error("[SALES ATT] In-app rejection to applicant failed: %s", e)

    return True, f"Sales {approval.get_approval_type_display().lower()} rejected."


def parse_sales_attendance_payload(payload_str, text_str=""):
    """
    Parses payload string (and optional text) to extract sales attendance action and UUID.
    Returns (action, approval_id) or (None, None).
    """
    import uuid
    if not payload_str and not text_str:
        return None, None

    candidates = [str(payload_str or "").strip(), str(text_str or "").strip()]
    action = None
    approval_id = None

    for s in candidates:
        if not s:
            continue
        s_lower = s.lower()
        if s_lower.startswith("sales_att_approve:") or s_lower.startswith("sales_attendance_approve:"):
            action = "approve"
            approval_id = s.split(":", 1)[1].strip()
            break
        elif s_lower.startswith("sales_att_reject:") or s_lower.startswith("sales_attendance_reject:"):
            action = "reject"
            approval_id = s.split(":", 1)[1].strip()
            break
        elif s_lower.startswith("sales_att_approve_") or s_lower.startswith("sales_attendance_approve_"):
            action = "approve"
            approval_id = s.split("_")[-1].strip()
            break
        elif s_lower.startswith("sales_att_reject_") or s_lower.startswith("sales_attendance_reject_"):
            action = "reject"
            approval_id = s.split("_")[-1].strip()
            break
        elif s_lower.startswith("approve_sales_att_") or s_lower.startswith("approve_sales_"):
            action = "approve"
            approval_id = s.split("_")[-1].strip()
            break
        elif s_lower.startswith("reject_sales_att_") or s_lower.startswith("reject_sales_"):
            action = "reject"
            approval_id = s.split("_")[-1].strip()
            break
        elif s_lower.startswith("approve sales ") or s_lower.startswith("sales approve "):
            action = "approve"
            approval_id = s.split()[-1].strip()
            break
        elif s_lower.startswith("reject sales ") or s_lower.startswith("sales reject "):
            action = "reject"
            approval_id = s.split()[-1].strip()
            break

    # Validate UUID
    if approval_id:
        try:
            uuid_obj = uuid.UUID(approval_id)
            approval_id = str(uuid_obj)
        except (ValueError, TypeError):
            approval_id = None

    return action, approval_id


def handle_sales_attendance_whatsapp_approval(sender_wa_id, payload_str, text_str=""):
    """
    Handles CMO or Super Admin approval/rejection for sales attendance selfies
    via WhatsApp Quick Reply buttons or text replies.
    """
    action, approval_id = parse_sales_attendance_payload(payload_str, text_str)
    if not action or not approval_id:
        return False

    from django.contrib.auth import get_user_model
    from django.db.models import Q
    from chat.notifications import send_whatsapp_text
    from .models import SalesAttendanceApproval

    try:
        approval = SalesAttendanceApproval.objects.select_related('user', 'activity').get(id=approval_id)
    except (SalesAttendanceApproval.DoesNotExist, ValueError, TypeError):
        logger.warning("[WA SALES ATT] SalesAttendanceApproval id=%s not found.", approval_id)
        send_whatsapp_text(to=sender_wa_id, body="Sales attendance approval request not found.")
        return True

    applicant_name = getattr(approval.user, 'name', 'Sales Employee')
    approval_type_disp = approval.get_approval_type_display()

    if approval.status in ('approved', 'rejected'):
        status_disp = approval.get_status_display()
        send_whatsapp_text(
            to=sender_wa_id,
            body=f"This {approval_type_disp.lower()} request for {applicant_name} has already been {status_disp.lower()}."
        )
        return True

    # Resolve approver user by sender phone number (handles '+91...', '91...', '0...', spaces/hyphens)
    from core.utils import find_users_by_wa_phone
    candidates = find_users_by_wa_phone(sender_wa_id, active_only=True)

    if not candidates:
        logger.warning("[WA SALES ATT] No active user found for sender_wa_id=%s", sender_wa_id)
        send_whatsapp_text(
            to=sender_wa_id,
            body="Unauthorized: Your phone number is not registered as an authorized approver."
        )
        return True

    # Filter out applicant if they have the same phone
    eligible = [u for u in candidates if u.id != approval.user_id] or candidates

    def user_has_approver_role(u):
        if not u:
            return False
        roles = [u.role] + (getattr(u, 'additional_roles', None) or [])
        return 'cmo' in roles or 'super_admin' in roles or getattr(u, 'is_superuser', False)

    approver = next((u for u in eligible if user_has_approver_role(u)), None)
    if not approver:
        send_whatsapp_text(
            to=sender_wa_id,
            body="Permission denied: Only CMO or Super Admin can approve sales attendance."
        )
        return True

    if approval.user_id == approver.id:
        send_whatsapp_text(
            to=sender_wa_id,
            body="You cannot approve your own attendance request."
        )
        return True

    roles = [approver.role] + (getattr(approver, 'additional_roles', None) or [])
    user_is_sa = 'super_admin' in roles or getattr(approver, 'is_superuser', False)
    user_is_cmo = 'cmo' in roles

    if approval.status == 'cmo_approved' and user_is_cmo and not user_is_sa:
        send_whatsapp_text(
            to=sender_wa_id,
            body=f"This {approval_type_disp.lower()} request for {applicant_name} has already been approved by CMO and is awaiting final Super Admin approval."
        )
        return True

    if action == 'approve':
        success, msg = apply_sales_attendance_approval(approval, approver)
        if success:
            is_final = (approval.status != 'cmo_approved')
            try:
                from chat.notifications import mark_approval_notification_as_read
                mark_approval_notification_as_read(
                    approval_type='sales_attendance',
                    record_id=approval.id,
                    user=approver if not is_final else None,
                    step=1 if not is_final else None,
                    is_final=is_final,
                    exclude_user=approval.user,
                    action_status='approved',
                )
            except Exception as notif_e:
                logger.error("[WA SALES ATT] Failed to mark notification as read: %s", notif_e)
            if approval.status == 'cmo_approved':
                send_whatsapp_text(
                    to=sender_wa_id,
                    body=f"✅ You have approved sales {approval_type_disp.lower()} for {applicant_name} (CMO Step 1). Request has been forwarded to Super Admin for final approval."
                )
            else:
                send_whatsapp_text(
                    to=sender_wa_id,
                    body=f"✅ You have APPROVED sales {approval_type_disp.lower()} for {applicant_name} ({approval.date}). Entry has arrived in attendance."
                )
        else:
            send_whatsapp_text(to=sender_wa_id, body=msg)
        return True

    elif action == 'reject':
        reason = f"Rejected via WhatsApp by {approver.name}"
        success, msg = apply_sales_attendance_rejection(approval, approver, reason=reason)
        if success:
            try:
                from chat.notifications import mark_approval_notification_as_read
                mark_approval_notification_as_read(
                    approval_type='sales_attendance',
                    record_id=approval.id,
                    is_final=True,
                    exclude_user=approval.user,
                    action_status='rejected',
                )
            except Exception as notif_e:
                logger.error("[WA SALES ATT] Failed to mark notification as read: %s", notif_e)
            send_whatsapp_text(
                to=sender_wa_id,
                body=f"❌ You have REJECTED sales {approval_type_disp.lower()} for {applicant_name} ({approval.date})."
            )
        else:
            send_whatsapp_text(to=sender_wa_id, body=msg)
        return True

    return False


def parse_feedback_flow_response(response_data: dict) -> dict:
    """
    Parse WhatsApp Flow feedback payload into normalized `LeadFeedback` fields.

    Supports both:
      - Direct Flow JSON field names (`student_name`, `knowledge`, `overall`, `remarks`, ...)
      - Meta WhatsApp Manager visual Form Builder auto-generated keys & indexed values
        (e.g. `screen_0_Name_of_Student_0`, `screen_1_Course_knowledge_0: "1_4_-_Very_Good"`,
        `screen_0_Feedback_given_by_2: "0_Student"`, `screen_0_Course_Enquired_For_4: "0_CSEET"`).
    """
    import re

    if not isinstance(response_data, dict):
        return {}

    lower_map = {str(k).lower(): v for k, v in response_data.items()}

    def _get_field(exact_keys, contains_patterns=(), exclude_patterns=()):
        for key in exact_keys:
            k_low = key.lower()
            if k_low in lower_map and lower_map[k_low] is not None:
                return lower_map[k_low]
        for k_low, val in lower_map.items():
            if val is None:
                continue
            if any(ex in k_low for ex in exclude_patterns):
                continue
            if any(pat in k_low for pat in contains_patterns):
                return val
        return None

    def _strip_index_prefix(raw_val) -> str:
        s = str(raw_val or '').strip()
        return re.sub(r'^\d+_', '', s).strip()

    def _parse_rating(raw_val):
        if raw_val is None or str(raw_val).strip() == '':
            return None
        s = str(raw_val).strip()
        # Meta visual builder format: "<option_index>_<rating>_-_Label" (e.g. "1_4_-_Very_Good", "3_2_-_Average")
        indexed_match = re.match(r'^\d+_([1-5])(?:_|-|\s|$)', s)
        if indexed_match:
            return int(indexed_match.group(1))
        match = re.search(r'[1-5]', s)
        return int(match.group(0)) if match else None

    student_name = str(
        _get_field(('student_name',), ('name_of_student', 'student_name')) or ''
    ).strip()[:150]

    mobile = str(
        _get_field(('mobile', 'phone'), ('mobile_number', 'mobile', 'phone')) or ''
    ).strip()[:32]

    raw_feedback_by = _strip_index_prefix(
        _get_field(('feedback_by',), ('feedback_given_by', 'feedback_by'))
    ).lower()
    feedback_by = ''
    for choice in ('student', 'parent', 'both'):
        if choice in raw_feedback_by:
            feedback_by = choice
            break

    counsellor_name = str(
        _get_field(('counsellor', 'counsellor_name'), ('counsellor', 'counselor')) or ''
    ).strip()[:150]

    raw_course = _strip_index_prefix(
        _get_field(('course',), ('course_enquired', 'course'), exclude_patterns=('knowledge',))
    ).lower().replace('_', ' ')
    course = ''
    if 'cseet' in raw_course:
        course = 'cseet'
    elif 'executive' in raw_course:
        course = 'executive'
    elif 'professional' in raw_course:
        course = 'professional'
    elif 'other' in raw_course:
        course = 'other'

    knowledge_rating = _parse_rating(_get_field(('knowledge',), ('knowledge',)))
    clarity_rating = _parse_rating(_get_field(('clarity',), ('clarity',)))
    fees_rating = _parse_rating(_get_field(('fees',), ('fees',)))
    communication_rating = _parse_rating(_get_field(('communication',), ('communication',)))
    doubts_rating = _parse_rating(_get_field(('doubts',), ('doubt',)))

    raw_overall = _get_field(('overall', 'rating'), ('overall', 'experience', 'choose_one'))
    rating = _parse_rating(raw_overall)

    raw_recommend = _strip_index_prefix(
        _get_field(('recommend',), ('recommend', 'choose_one'))
    ).lower()
    recommend = raw_recommend if raw_recommend in ('yes', 'no') else ''

    suggestion = str(
        _get_field(('remarks', 'suggestion'), ('remark', 'suggestion')) or ''
    ).strip()

    return {
        'student_name': student_name,
        'mobile': mobile,
        'feedback_by': feedback_by,
        'counsellor_name': counsellor_name,
        'course': course,
        'knowledge_rating': knowledge_rating,
        'clarity_rating': clarity_rating,
        'fees_rating': fees_rating,
        'communication_rating': communication_rating,
        'doubts_rating': doubts_rating,
        'recommend': recommend,
        'rating': rating,
        'suggestion': suggestion,
    }


def handle_inquiry_feedback_flow_response(
    *,
    sender_wa_id: str,
    sender_name: str,
    response_data: dict,
    msg_id: str = None,
):
    """
    Persist a submitted WhatsApp Flow feedback response (`counselling_feedback`
    or legacy `customer_feedback_rating`) into `LeadFeedback`.

    Resolves the linked `Lead` by:
      1. `flow_token` (e.g. `lead_feedback_<lead_id>`)
      2. Fallback: latest Lead matching `sender_wa_id` or submitted `mobile`
         (preferring `form_type='inquiry'`)

    Returns the saved `LeadFeedback` instance if this payload looks like a feedback
    submission, or `None` otherwise.
    """
    import re
    from django.db.models import Q
    from core.utils import normalize_wa_phone
    from .models import LeadFeedback

    if not isinstance(response_data, dict):
        return None

    flow_token = str(response_data.get('flow_token') or '').strip()
    feedback_keywords = (
        'overall', 'rating', 'recommend', 'suggestion', 'remark',
        'knowledge', 'clarity', 'fees', 'communication', 'doubt',
        'feedback_by', 'feedback_given_by', 'counsellor', 'counselor',
    )
    lower_keys = [str(k).lower() for k in response_data.keys()]
    is_feedback_flow = flow_token.startswith('lead_feedback_') or any(
        kw in key for key in lower_keys for kw in feedback_keywords
    )
    if not is_feedback_flow:
        return None

    def _find_lead_by_phone(phone_val):
        if not phone_val:
            return None
        digits, phone_10 = normalize_wa_phone(phone_val)
        if not digits:
            return None
        phone_q = (
            Q(phone_student=phone_val)
            | Q(phone_student=digits)
            | Q(phone_student=f'+{digits}')
        )
        if phone_10:
            phone_q |= (
                Q(phone_student=phone_10)
                | Q(phone_student=f'0{phone_10}')
                | Q(phone_student=f'91{phone_10}')
                | Q(phone_student=f'+91{phone_10}')
                | Q(phone_student__endswith=phone_10)
            )
        return (
            Lead.objects.filter(phone_q, form_type='inquiry').order_by('-created_at').first()
            or Lead.objects.filter(phone_q).order_by('-created_at').first()
        )

    parsed = parse_feedback_flow_response(response_data)

    # 1. Resolve Lead via flow_token ("lead_feedback_<id>")
    lead = None
    token_match = re.match(r'^lead_feedback_(\d+)$', flow_token)
    if token_match:
        lead = Lead.objects.filter(id=int(token_match.group(1))).first()

    # 2. Fallback: match most recent Lead by sender WhatsApp phone or submitted mobile
    if lead is None:
        lead = _find_lead_by_phone(sender_wa_id) or _find_lead_by_phone(parsed['mobile'])

    # Auto-populate student_name, mobile, counsellor_name, and course from the linked Lead
    # (so the WhatsApp Flow only needs to ask the feedback questions).
    resolved_student_name = ''
    resolved_mobile = ''
    resolved_counsellor_name = ''
    resolved_course = ''

    if lead is not None:
        resolved_student_name = f"{lead.first_name or ''} {lead.surname or ''}".strip()[:150]
        resolved_mobile = (lead.phone_student or '').strip()[:32]

        from incentives.services import _user_matches_role
        from django.contrib.auth import get_user_model

        counsellor_user = getattr(lead, 'counsellor', None)
        if counsellor_user is None:
            assigned = getattr(lead, 'assigned_to', None)
            if assigned is not None and _user_matches_role(assigned, 'counsellor'):
                counsellor_user = assigned
        if counsellor_user is None:
            attrs = getattr(lead, 'role_attributions', None)
            c_id = attrs.get('counsellor') if isinstance(attrs, dict) else None
            if c_id:
                User = get_user_model()
                counsellor_user = User.objects.filter(id=c_id).first()
        if counsellor_user is None:
            counsellor_user = getattr(lead, 'assigned_to', None)

        if counsellor_user is not None:
            resolved_counsellor_name = (
                getattr(counsellor_user, 'name', None)
                or f"{getattr(counsellor_user, 'first_name', '')} {getattr(counsellor_user, 'last_name', '')}".strip()
                or getattr(counsellor_user, 'email', '')
                or ''
            ).strip()[:150]

        lead_course_raw = (getattr(lead, 'course', None) or '').strip().lower()
        if lead_course_raw == 'cseet':
            resolved_course = 'cseet'
        elif lead_course_raw in ('cs_executive', 'executive'):
            resolved_course = 'executive'
        elif lead_course_raw in ('cs_professional', 'professional'):
            resolved_course = 'professional'
        elif lead_course_raw:
            resolved_course = 'other'

    parsed['student_name'] = (
        resolved_student_name
        or parsed['student_name']
        or str(sender_name or '').strip()[:150]
    )
    parsed['mobile'] = (
        resolved_mobile
        or parsed['mobile']
        or str(sender_wa_id or '').strip()[:32]
    )
    parsed['counsellor_name'] = resolved_counsellor_name or parsed['counsellor_name']
    parsed['course'] = parsed['course'] or resolved_course

    defaults = {
        'lead': lead,
        'sender_wa_id': str(sender_wa_id or '').strip(),
        'sender_name': str(sender_name or '').strip(),
        'flow_token': flow_token,
        **parsed,
        'raw_response': response_data,
    }

    if msg_id:
        feedback, created = LeadFeedback.objects.get_or_create(
            wa_message_id=msg_id,
            defaults=defaults,
        )
    else:
        feedback = LeadFeedback.objects.create(**defaults)
        created = True

    logger.info(
        "[WA FEEDBACK] %s LeadFeedback id=%s lead=%s student=%s overall=%s "
        "ratings=(k=%s,c=%s,f=%s,cm=%s,d=%s) from=%s",
        "Saved" if created else "Duplicate skipped",
        feedback.id,
        feedback.lead_id,
        feedback.student_name or '-',
        feedback.rating,
        feedback.knowledge_rating,
        feedback.clarity_rating,
        feedback.fees_rating,
        feedback.communication_rating,
        feedback.doubts_rating,
        sender_wa_id,
    )
    return feedback


# ═══════════════════════════════════════════════════════════════════════════════
# Sales Plan Contact Confirmation Workflow (WhatsApp Approve / Reject)
# ═══════════════════════════════════════════════════════════════════════════════

SALES_PLAN_CONFIRMATION_TEMPLATE = "sales_plan_confirmation"
SALES_PLAN_REMINDER_TEMPLATE = "sales_plan_reminder"
SALES_PLAN_CONFIRMATION_LANG = "en"


def _normalize_phone_digits(phone: str) -> str:
    import re
    return re.sub(r'\D+', '', str(phone or ''))


def _phones_match(phone_a: str, phone_b: str) -> bool:
    a = _normalize_phone_digits(phone_a)
    b = _normalize_phone_digits(phone_b)
    if not a or not b or len(a) < 7 or len(b) < 7:
        return False
    if a == b:
        return True
    if len(a) >= 10 and len(b) >= 10 and a[-10:] == b[-10:]:
        return True
    return False


def _format_plan_schedule_for_whatsapp(plan, activity=None):
    """Build clean human-readable schedule details for WhatsApp confirmation."""
    event_label = (
        getattr(plan, 'type', '')
        or (getattr(activity, 'name', '') if activity else '')
        or 'Meeting / Seminar'
    ).strip()

    from_date = getattr(activity, 'from_date', None) if activity else None
    to_date = getattr(activity, 'to_date', None) if activity else None
    if from_date and to_date and to_date > from_date:
        date_str = f"{from_date.strftime('%d %b %Y')} to {to_date.strftime('%d %b %Y')}"
    elif getattr(plan, 'plan_date', None):
        date_str = plan.plan_date.strftime('%d %b %Y')
    elif activity and getattr(activity, 'activity_date', None):
        date_str = activity.activity_date.strftime('%d %b %Y')
    else:
        date_str = "Scheduled Date"

    start_time = getattr(plan, 'start_time', None)
    end_time = getattr(plan, 'end_time', None)
    if start_time and end_time:
        time_str = f"{start_time.strftime('%I:%M %p').lstrip('0')} - {end_time.strftime('%I:%M %p').lstrip('0')}"
    elif start_time:
        time_str = start_time.strftime('%I:%M %p').lstrip('0')
    else:
        time_str = "As discussed"

    place_str = (getattr(plan, 'place', '') or '').strip() or "As discussed"
    salesperson_name = (
        getattr(getattr(plan, 'user', None), 'name', None)
        or getattr(getattr(plan, 'user', None), 'email', None)
        or 'Insight Institute Team'
    )
    return event_label, date_str, time_str, place_str, salesperson_name


def _build_seminar_template_details(plan, activity=None):
    """
    Build the exact 10 ordered parameters for `sales_plan_confirmation` (with
    Approve/Reject buttons) and `sales_plan_reminder` (without buttons):
      1. School / Institute Name
      2. Date of Seminar
      3. Day of Seminar
      4. Time of Seminar
      5. Name of Contact Person
      6. Contact Person's Mobile Number
      7. Expected / Confirmed Number of Attendees
      8. Medium
      9. Standard
     10. Board
    """
    if activity is None and getattr(plan, 'pk', None):
        activity = plan.activities.exclude(target_number='').first() or plan.activities.first()

    school_name = (
        (getattr(plan, 'place', '') or '').strip()
        or (getattr(activity, 'name', '') if activity else '').strip()
        or 'As discussed'
    )

    from_date = getattr(activity, 'from_date', None) if activity else None
    to_date = getattr(activity, 'to_date', None) if activity else None
    if from_date and to_date and to_date > from_date:
        date_str = f"{from_date.strftime('%d %b %Y')} to {to_date.strftime('%d %b %Y')}"
        day_str = f"{from_date.strftime('%A')} to {to_date.strftime('%A')}"
    elif getattr(plan, 'plan_date', None):
        date_str = plan.plan_date.strftime('%d %b %Y')
        day_str = plan.plan_date.strftime('%A')
    elif activity and getattr(activity, 'activity_date', None):
        date_str = activity.activity_date.strftime('%d %b %Y')
        day_str = activity.activity_date.strftime('%A')
    else:
        date_str = 'As discussed'
        day_str = 'As discussed'

    start_time = getattr(plan, 'start_time', None)
    end_time = getattr(plan, 'end_time', None)
    if start_time and end_time:
        time_str = f"{start_time.strftime('%I:%M %p').lstrip('0')} - {end_time.strftime('%I:%M %p').lstrip('0')}"
    elif start_time:
        time_str = start_time.strftime('%I:%M %p').lstrip('0')
    else:
        time_str = 'As discussed'

    contact_name = (
        (getattr(activity, 'target_name', '') if activity else '') or 'Sir/Madam'
    ).strip()
    contact_number = (
        (getattr(activity, 'target_number', '') if activity else '') or ''
    ).strip()

    attendees_val = getattr(activity, 'students_expected', None) if activity else None
    if attendees_val is None and activity:
        attendees_val = getattr(activity, 'students_attended', None)
    attendees_str = str(attendees_val) if attendees_val not in (None, '') else 'To be confirmed'

    if activity and getattr(activity, 'medium', None):
        medium_str = activity.get_medium_display()
    else:
        medium_str = 'N/A'

    if activity and getattr(activity, 'standard', None):
        standard_str = activity.get_standard_display()
    else:
        standard_str = 'N/A'

    if activity and getattr(activity, 'board', None):
        board_str = activity.get_board_display()
    else:
        board_str = 'N/A'

    return {
        'school_name': school_name,
        'date_str': date_str,
        'day_str': day_str,
        'time_str': time_str,
        'contact_name': contact_name,
        'contact_number': contact_number,
        'attendees_str': attendees_str,
        'medium_str': medium_str,
        'standard_str': standard_str,
        'board_str': board_str,
        'params': [
            str(school_name)[:60],
            str(date_str)[:60],
            str(day_str)[:60],
            str(time_str)[:60],
            str(contact_name)[:60],
            str(contact_number)[:60],
            str(attendees_str)[:60],
            str(medium_str)[:60],
            str(standard_str)[:60],
            str(board_str)[:60],
        ],
    }


def _format_seminar_confirmation_body(details, is_reminder_without_buttons=False, days_before=None):
    header_line = (
        f"📋 SEMINAR REMINDER ({days_before} Days to Go)"
        if is_reminder_without_buttons and days_before
        else ("📋 SEMINAR REMINDER" if is_reminder_without_buttons else "📋 SEMINAR CONFIRMATION FORM")
    )
    intro_line = (
        "This is a gentle reminder for your confirmed seminar with the following details:"
        if is_reminder_without_buttons
        else "Kindly confirm the following details regarding the seminar:"
    )
    closing_line = (
        "We look forward to conducting a wonderful seminar at your institute."
        if is_reminder_without_buttons
        else "Kindly verify and confirm the above details so that we can make the necessary arrangements for the seminar."
    )
    return (
        f"INSIGHT INSTITUTE OF PROFESSIONAL STUDIES\n"
        f"{header_line}\n\n"
        f"Dear Sir/Madam,\n\n"
        f"Greetings from Insight Institute!\n\n"
        f"{intro_line}\n\n"
        f"🏫 1. School / Institute Name: {details['school_name']}\n"
        f"📅 2. Date of Seminar: {details['date_str']}\n"
        f"📆 3. Day of Seminar: {details['day_str']}\n"
        f"⏰ 4. Time of Seminar: {details['time_str']}\n"
        f"👤 5. Name of Contact Person: {details['contact_name']}\n"
        f"📞 6. Contact Person’s Mobile Number: {details['contact_number']}\n"
        f"👥 7. Expected / Confirmed Number of Attendees: {details['attendees_str']}\n"
        f"📚 8. Medium: {details['medium_str']}\n"
        f"🎓 9. Standard: {details['standard_str']}\n"
        f"🏛️ 10. Board: {details['board_str']}\n\n"
        f"{closing_line}\n\n"
        f"Thank you for your valuable cooperation.\n\n"
        f"Team INSIGHT Institute\n"
        f"Ahmedabad"
    )


def send_sales_plan_contact_approval_whatsapp(plan, activity=None):
    """
    Sends the Seminar Confirmation Form WhatsApp template WITH Approve / Reject
    buttons to the target person (`activity.target_number`).

    Used for:
      - Initial confirmation when plan is created
      - No-action reminders (3d / 2d / 1d before)
      - 1-day-before re-confirmation after initial approval

    Delivery order:
      1. Official Meta WhatsApp template (`sales_plan_confirmation`, lang `en`)
         with 10 body variables and 2 Quick Reply buttons (`Approve` / `Reject`).
      2. WhatsApp Interactive Buttons (`Approve` / `Reject`) fallback.
      3. Plain text message fallback.
    """
    from chat.notifications import send_whatsapp_text

    if activity is None:
        activity = (
            plan.activities.exclude(target_number='').first() or plan.activities.first()
            if getattr(plan, 'pk', None)
            else None
        )

    details = _build_seminar_template_details(plan, activity=activity)
    contact_number = details['contact_number']
    if not contact_number:
        return False

    body_text = _format_seminar_confirmation_body(details, is_reminder_without_buttons=False)

    approve_payload = f"sales_plan_approve:{plan.id}"
    reject_payload = f"sales_plan_reject:{plan.id}"

    template_name = SALES_PLAN_CONFIRMATION_TEMPLATE
    template_lang = SALES_PLAN_CONFIRMATION_LANG

    # 1. Try Meta WhatsApp template (10 params + Approve / Reject buttons)
    if template_name:
        try:
            from core.utils import _get_sender
            sender = _get_sender()
            components = [
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": val} for val in details['params']],
                },
                {
                    "type": "button",
                    "sub_type": "quick_reply",
                    "index": "0",
                    "parameters": [{"type": "payload", "payload": approve_payload}],
                },
                {
                    "type": "button",
                    "sub_type": "quick_reply",
                    "index": "1",
                    "parameters": [{"type": "payload", "payload": reject_payload}],
                },
            ]
            sender.send_template(
                to=contact_number,
                template_name=template_name,
                language_code=template_lang,
                components=components,
            )
            logger.info(
                "[WA SALES PLAN] Sent template '%s' confirmation for plan %s to %s",
                template_name, plan.id, contact_number,
            )
            return True
        except Exception as exc:
            logger.warning(
                "[WA SALES PLAN] Template '%s' failed for plan %s (%s) — falling back to interactive buttons.",
                template_name, plan.id, exc,
            )

    # 2. Fallback to Interactive Quick-Reply Buttons
    try:
        from core.utils import _get_sender
        sender = _get_sender()
        sender.send_interactive_buttons(
            to=contact_number,
            body_text=body_text[:1024],
            buttons=[
                {"id": approve_payload, "title": "Approve"},
                {"id": reject_payload, "title": "Reject"},
            ],
            footer_text="Team INSIGHT Institute, Ahmedabad",
        )
        logger.info(
            "[WA SALES PLAN] Sent interactive buttons confirmation for plan %s to %s",
            plan.id, contact_number,
        )
        return True
    except Exception as exc:
        logger.warning(
            "[WA SALES PLAN] Interactive buttons failed for plan %s (%s) — falling back to text.",
            plan.id, exc,
        )

    # 3. Fallback to plain text message
    try:
        text_fallback = (
            f"{body_text}\n\n"
            f"Reply 'Approve' to confirm or 'Reject' to decline."
        )
        send_whatsapp_text(to=contact_number, body=text_fallback)
        logger.info(
            "[WA SALES PLAN] Sent text confirmation fallback for plan %s to %s",
            plan.id, contact_number,
        )
        return True
    except Exception as exc:
        logger.error(
            "[WA SALES PLAN] Failed all WhatsApp sends for plan %s to %s: %s",
            plan.id, contact_number, exc,
        )
        return False


def send_sales_plan_confirmed_reminder_whatsapp(plan, activity=None, days_before=None):
    """
    Sends a button-less Seminar Reminder WhatsApp message to the target person
    AFTER initial approval (used for 7-days-before and 3-days-before reminders).

    Delivery order:
      1. Official Meta WhatsApp template (`sales_plan_reminder`, lang `en`)
         with 10 body variables and NO Approve/Reject buttons.
      2. Plain text reminder fallback (NO buttons).
    """
    from chat.notifications import send_whatsapp_text

    if activity is None:
        activity = (
            plan.activities.exclude(target_number='').first() or plan.activities.first()
            if getattr(plan, 'pk', None)
            else None
        )

    details = _build_seminar_template_details(plan, activity=activity)
    contact_number = details['contact_number']
    if not contact_number:
        return False

    body_text = _format_seminar_confirmation_body(
        details,
        is_reminder_without_buttons=True,
        days_before=days_before,
    )

    template_name = SALES_PLAN_REMINDER_TEMPLATE
    template_lang = SALES_PLAN_CONFIRMATION_LANG

    # 1. Try Meta WhatsApp button-less reminder template (10 body params, NO buttons)
    if template_name:
        try:
            from core.utils import _get_sender
            sender = _get_sender()
            components = [
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": val} for val in details['params']],
                },
            ]
            sender.send_template(
                to=contact_number,
                template_name=template_name,
                language_code=template_lang,
                components=components,
            )
            logger.info(
                "[WA SALES PLAN] Sent button-less template '%s' (%sd reminder) for plan %s to %s",
                template_name, days_before, plan.id, contact_number,
            )
            return True
        except Exception as exc:
            logger.warning(
                "[WA SALES PLAN] Reminder template '%s' failed for plan %s (%s) — falling back to plain text.",
                template_name, plan.id, exc,
            )

    # 2. Fallback to plain text reminder (NO buttons)
    try:
        send_whatsapp_text(to=contact_number, body=body_text)
        logger.info(
            "[WA SALES PLAN] Sent plain-text button-less reminder (%sd) for plan %s to %s",
            days_before, plan.id, contact_number,
        )
        return True
    except Exception as exc:
        logger.error(
            "[WA SALES PLAN] Failed sending button-less reminder for plan %s to %s: %s",
            plan.id, contact_number, exc,
        )
        return False


def parse_sales_plan_approval_payload(payload_str, text_str=""):
    """
    Parse WhatsApp button payload or text reply for a SalesDailyPlan approval.
    Returns:
      - (action, plan_uuid_str) when payload carries an explicit plan UUID
      - (action, None) when a simple static quick-reply ('Confirm', 'Approve', 'Reject') is sent
      - (None, None) when the message is unrelated
    """
    import uuid

    candidates = [str(payload_str or "").strip(), str(text_str or "").strip()]
    action = None
    plan_id = None

    approve_prefixes = (
        "sales_plan_approve:",
        "sales_plan_confirm:",
        "sales_plan_approve_",
        "sales_plan_confirm_",
        "approve_sales_plan_",
        "confirm_sales_plan_",
    )
    reject_prefixes = (
        "sales_plan_reject:",
        "sales_plan_decline:",
        "sales_plan_reject_",
        "sales_plan_decline_",
        "reject_sales_plan_",
        "decline_sales_plan_",
    )

    for s in candidates:
        if not s:
            continue
        s_lower = s.lower()
        for pref in approve_prefixes:
            if s_lower.startswith(pref):
                action = "confirm"
                plan_id = s[len(pref):].strip()
                break
        if action:
            break
        for pref in reject_prefixes:
            if s_lower.startswith(pref):
                action = "reject"
                plan_id = s[len(pref):].strip()
                break
        if action:
            break

    if plan_id:
        try:
            plan_id = str(uuid.UUID(plan_id))
        except (ValueError, TypeError):
            return None, None
        return action, plan_id

    # Support simple static Quick-Reply button labels / plain-text replies
    for s in candidates:
        if not s:
            continue
        cleaned = s.strip().lower()
        if cleaned in ("confirm", "confirmed", "approve", "approved", "confirm schedule", "approve plan", "yes"):
            return "confirm", None
        if cleaned in ("reject", "rejected", "decline", "declined", "reject schedule", "reject plan", "no"):
            return "reject", None

    return None, None


def apply_sales_plan_contact_decision(plan, action: str, reason: str = "", sender_wa_id: str = ""):
    """
    Applies a contact person's 'confirm' or 'reject' decision to a SalesDailyPlan,
    handling BOTH:
      1. Initial / reminder response (`plan.status == 'pending_approval'`), and
      2. 1-day-before re-confirmation (`plan.status == 'confirmed'` and
         `plan.contact_1d_reconfirm_status == 'pending'`).

    Updates linked activities, sends WhatsApp confirmation back to the contact person,
    and notifies the salesperson (in-app + WhatsApp).
    """
    from django.utils import timezone
    from chat.notifications import send_system_notification, send_whatsapp_text

    is_reconfirm = (
        plan.status == 'confirmed'
        and getattr(plan, 'contact_1d_reconfirm_status', 'not_sent') == 'pending'
    )

    if plan.status in ('rejected', 'cancelled', 'completed') or (
        plan.status == 'confirmed' and not is_reconfirm
    ):
        return False, f"This schedule is already {plan.get_status_display().lower()}."

    now = timezone.now()
    activity = plan.activities.exclude(target_number='').first() or plan.activities.first()
    event_label, date_str, time_str, place_str, salesperson_name = _format_plan_schedule_for_whatsapp(
        plan, activity=activity
    )
    contact_name = (activity.target_name if activity and activity.target_name else '') or 'Contact Person'

    if action == 'confirm':
        update_fields = ['status', 'contact_approval_status', 'updated_at']
        plan.status = 'confirmed'
        plan.contact_approval_status = 'confirmed'

        if is_reconfirm:
            plan.contact_1d_reconfirm_status = 'confirmed'
            plan.contact_1d_responded_at = now
            update_fields.extend(['contact_1d_reconfirm_status', 'contact_1d_responded_at'])

            contact_reply = (
                f"Thank you for re-confirming, {contact_name}! Your *{event_label}* on *{date_str}* "
                f"({time_str}) at {place_str} remains *Confirmed*."
            )
            notif_title = f"Plan Re-Confirmed (1 Day Before): {event_label}"
            notif_body = (
                f"{contact_name} has RE-CONFIRMED the {event_label} scheduled for "
                f"{date_str} ({time_str}) at {place_str}."
            )
            sales_wa_body = (
                f"Hello {salesperson_name},\n\n"
                f"Good news! *{contact_name}* has *RE-CONFIRMED* tomorrow's *{event_label}*:\n"
                f"Date: {date_str}\n"
                f"Timing: {time_str}\n"
                f"Venue: {place_str}"
            )
            event_meta_type = 'sales_plan_reconfirmed'
            result_msg = "Plan re-confirmed successfully."
        else:
            plan.contact_responded_at = now
            update_fields.append('contact_responded_at')
            # If they confirmed on the 1-day-before reminder itself, no duplicate 1-day re-confirmation needed
            if getattr(plan, 'contact_reminder_1d_sent', False):
                plan.contact_1d_reconfirm_sent = True
                plan.contact_1d_reconfirm_status = 'confirmed'
                plan.contact_1d_responded_at = now
                update_fields.extend([
                    'contact_1d_reconfirm_sent', 'contact_1d_reconfirm_status', 'contact_1d_responded_at'
                ])

            contact_reply = (
                f"Thank you, {contact_name}! Your *{event_label}* on *{date_str}* "
                f"({time_str}) at {place_str} has been *Confirmed*."
            )
            notif_title = f"Plan Confirmed: {event_label}"
            notif_body = (
                f"{contact_name} has CONFIRMED the {event_label} scheduled for "
                f"{date_str} ({time_str}) at {place_str}."
            )
            sales_wa_body = (
                f"Hello {salesperson_name},\n\n"
                f"Good news! *{contact_name}* has *CONFIRMED* your scheduled *{event_label}*:\n"
                f"Date: {date_str}\n"
                f"Timing: {time_str}\n"
                f"Venue: {place_str}"
            )
            event_meta_type = 'sales_plan_confirmed'
            result_msg = "Plan confirmed successfully."

        plan.save(update_fields=update_fields)
    else:
        update_fields = [
            'status', 'contact_approval_status',
            'contact_rejection_reason', 'updated_at',
        ]
        plan.status = 'rejected'
        plan.contact_approval_status = 'rejected'
        if reason:
            plan.contact_rejection_reason = reason

        if is_reconfirm:
            plan.contact_1d_reconfirm_status = 'rejected'
            plan.contact_1d_responded_at = now
            update_fields.extend(['contact_1d_reconfirm_status', 'contact_1d_responded_at'])
            notif_title = f"Plan Rejected (1 Day Before): {event_label}"
            notif_body = (
                f"{contact_name} has REJECTED the 1-day-before re-confirmation for "
                f"{event_label} on {date_str} ({time_str}) at {place_str}."
            )
            sales_wa_body = (
                f"Hello {salesperson_name},\n\n"
                f"*{contact_name}* has *REJECTED* the 1-day-before confirmation for *{event_label}*:\n"
                f"Date: {date_str}\n"
                f"Timing: {time_str}\n"
                f"Venue: {place_str}\n\n"
                f"Please follow up immediately to reschedule."
            )
            event_meta_type = 'sales_plan_1d_rejected'
        else:
            plan.contact_responded_at = now
            update_fields.append('contact_responded_at')
            notif_title = f"Plan Rejected: {event_label}"
            notif_body = (
                f"{contact_name} has REJECTED the {event_label} scheduled for "
                f"{date_str} ({time_str}) at {place_str}."
            )
            sales_wa_body = (
                f"Hello {salesperson_name},\n\n"
                f"*{contact_name}* has *REJECTED* your scheduled *{event_label}*:\n"
                f"Date: {date_str}\n"
                f"Timing: {time_str}\n"
                f"Venue: {place_str}\n\n"
                f"Please follow up to reschedule."
            )
            event_meta_type = 'sales_plan_rejected'

        plan.save(update_fields=update_fields)
        # Mark linked activities cancelled so they do not auto-start or show as active
        plan.activities.exclude(status='cancelled').update(status='cancelled')

        contact_reply = (
            f"Thank you for letting us know, {contact_name}. The *{event_label}* on "
            f"*{date_str}* ({time_str}) has been marked as *Rejected*. "
            f"Our team ({salesperson_name}) will reach out to reschedule if needed."
        )
        result_msg = "Plan rejected."

    reply_to_phone = sender_wa_id or (activity.target_number if activity else '')
    if reply_to_phone:
        try:
            send_whatsapp_text(to=reply_to_phone, body=contact_reply)
        except Exception as exc:
            logger.error("[WA SALES PLAN] Failed sending confirmation reply to %s: %s", reply_to_phone, exc)

    if plan.user_id:
        try:
            send_system_notification(
                user_id=str(plan.user_id),
                title=notif_title,
                body=notif_body,
                metadata={
                    'module': 'sales',
                    'type': event_meta_type,
                    'plan_id': str(plan.id),
                    'status': plan.status,
                    'is_1d_reconfirm': is_reconfirm,
                    'contact_name': contact_name,
                    'plan_date': str(plan.plan_date),
                    'skip_whatsapp': True,
                },
                notification_type='sales',
            )
        except Exception as exc:
            logger.error("[WA SALES PLAN] Failed sending in-app notification to %s: %s", plan.user_id, exc)

        if getattr(plan.user, 'phone', None):
            try:
                send_whatsapp_text(to=plan.user.phone, body=sales_wa_body, user_id=str(plan.user_id))
            except Exception as exc:
                logger.error("[WA SALES PLAN] Failed sending WhatsApp update to salesperson %s: %s", plan.user_id, exc)

    return True, result_msg


def handle_sales_plan_whatsapp_approval(sender_wa_id, payload_str, text_str=""):
    """
    WhatsApp webhook handler for contact person Confirm / Reject replies
    on scheduled SalesDailyPlan events (initial approval, 3d/2d/1d reminders,
    and 1-day-before re-confirmation).
    Returns True if the incoming message was handled as a sales plan response,
    False otherwise so other handlers can process it.
    """
    from django.db.models import Q
    from chat.notifications import send_whatsapp_text
    from .models import SalesDailyPlan

    action, plan_id = parse_sales_plan_approval_payload(payload_str, text_str)
    if not action:
        return False

    plan = None
    if plan_id:
        try:
            plan = SalesDailyPlan.objects.select_related('user').prefetch_related('activities').get(id=plan_id)
        except (SalesDailyPlan.DoesNotExist, ValueError, TypeError):
            logger.warning("[WA SALES PLAN] SalesDailyPlan id=%s not found.", plan_id)
            send_whatsapp_text(to=sender_wa_id, body="Scheduled plan not found.")
            return True

        # Verify sender phone matches the linked activity's target_number
        allowed_numbers = [act.target_number for act in plan.activities.all() if act.target_number]

        if allowed_numbers and not any(_phones_match(sender_wa_id, num) for num in allowed_numbers):
            logger.warning(
                "[WA SALES PLAN] Unauthorized sender %s tried to %s plan %s (expected %s)",
                sender_wa_id, action, plan.id, allowed_numbers,
            )
            send_whatsapp_text(
                to=sender_wa_id,
                body="Sorry, your phone number does not match the contact registered for this scheduled event.",
            )
            return True
    else:
        # Static button text ('Confirm'/'Reject') without UUID — look up latest plan
        # awaiting either initial confirmation OR 1-day-before re-confirmation.
        pending_plans = (
            SalesDailyPlan.objects.filter(
                Q(status='pending_approval')
                | Q(status='confirmed', contact_1d_reconfirm_status='pending')
            )
            .select_related('user')
            .prefetch_related('activities')
            .order_by('-updated_at', '-created_at')
        )
        for candidate in pending_plans:
            candidate_numbers = [act.target_number for act in candidate.activities.all() if act.target_number]
            if any(_phones_match(sender_wa_id, num) for num in candidate_numbers):
                plan = candidate
                break

        if plan is None:
            # Not a pending sales plan for this sender — let other webhook handlers try
            return False

    is_reconfirm = (
        plan.status == 'confirmed'
        and getattr(plan, 'contact_1d_reconfirm_status', 'not_sent') == 'pending'
    )
    if plan.status in ('rejected', 'cancelled', 'completed') or (
        plan.status == 'confirmed' and not is_reconfirm
    ):
        send_whatsapp_text(
            to=sender_wa_id,
            body=f"This scheduled event has already been marked as {plan.get_status_display().lower()}.",
        )
        return True

    apply_sales_plan_contact_decision(plan, action=action, sender_wa_id=sender_wa_id)
    return True


# ═══════════════════════════════════════════════════════════════════════════════
# Lead Scholarship — Sync Approved Scholarship to Admission & StudentFee
# ═══════════════════════════════════════════════════════════════════════════════

def apply_approved_scholarship_to_admission_and_fees(scholarship, acting_user=None):
    """
    Sync an approved LeadScholarship to its linked Admission (unpaid payment amount /
    pending offline payment / Razorpay link) and any existing StudentFee records.
    Safe and idempotent — calling multiple times will never double-deduct.
    """
    from decimal import Decimal

    if not scholarship or scholarship.status != 'approved':
        return

    lead = scholarship.lead
    if not lead:
        return

    try:
        admission = lead.admission
    except Exception:
        admission = None

    if admission is None:
        return

    # 1. Sync unpaid Admission payment amount & pending admission payment
    try:
        if (
            admission.fee_structure_id
            and not admission.is_paid
            and not admission.is_razorpay_paid
            and admission.status not in ('enrolled', 'approved')
            and admission.payment_type in ('token', 'full_payment')
        ):
            new_amount = admission.get_effective_payment_amount()
            if new_amount is not None and Decimal(str(admission.payment_amount or 0)) != new_amount:
                admission.payment_amount = new_amount
                admission.save(update_fields=['payment_amount', 'updated_at'])

            # Update pending (unverified) institute payment on this admission if full_payment
            if admission.payment_type == 'full_payment' and new_amount is not None:
                from fees.models import Payment
                pending_payments = Payment.objects.filter(
                    admission=admission,
                    fee_type='institute',
                    status='approval_pending',
                )
                for pmt in pending_payments:
                    if Decimal(str(pmt.amount or 0)) != new_amount:
                        pmt.amount = new_amount
                        pmt.save(update_fields=['amount', 'updated_at'])

            # If an unpaid Razorpay link was already generated for the old amount,
            # attempt to refresh it safely (non-fatal if Razorpay is not configured).
            if admission.razorpay_payment_link and admission.payment_type == 'full_payment':
                try:
                    from onboarding.views import _setup_payment_bank_and_notify
                    _setup_payment_bank_and_notify(admission)
                except Exception as rp_exc:
                    logger.warning(
                        "Scholarship %s: could not refresh Razorpay link for admission %s: %s",
                        scholarship.id, admission.id, rp_exc,
                    )
    except Exception as adm_exc:
        logger.error(
            "Scholarship %s: failed syncing admission %s: %s",
            scholarship.id, getattr(admission, 'id', None), adm_exc,
        )

    # 2. Sync existing StudentFee records if student is already enrolled
    try:
        student = getattr(admission, 'student_profile', None)
    except Exception:
        student = None

    if student is not None:
        try:
            from fees.models import InstallmentItem
            from fees.utils import update_student_fee_status

            applied = scholarship.applied_amount
            reason = scholarship.discount_reason_text

            for sf in student.student_fees.all():
                sf_total = Decimal(str(sf.total_amount or 0))
                new_discount = min(sf_total, applied).quantize(Decimal('0.01'))
                sf.discount = new_discount
                if reason:
                    sf.discount_reason = reason
                sf.save(update_fields=['discount', 'discount_reason', 'updated_at'])

                # Update single lumpsum unpaid installment item if present
                for plan in sf.installment_plans.filter(installment_months__isnull=True):
                    items = list(plan.items.all())
                    if len(items) == 1 and not items[0].is_paid:
                        net_amt = max(Decimal('0.00'), sf_total - new_discount).quantize(Decimal('0.01'))
                        if Decimal(str(items[0].amount or 0)) != net_amt:
                            items[0].amount = net_amt
                            items[0].save(update_fields=['amount'])

                update_student_fee_status(sf.id)
        except Exception as sf_exc:
            logger.error(
                "Scholarship %s: failed syncing StudentFee for student %s: %s",
                scholarship.id, getattr(student, 'id', None), sf_exc,
            )


