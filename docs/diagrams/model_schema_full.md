# Complete Application ER Diagram

This single ER diagram covers all **105 Django-registered models**: 100 application models plus Django admin/auth/contenttypes/session models. It includes every concrete model field (primary keys, foreign keys and nullability), all declared foreign-key and many-to-many relationships, and proxy model aliases. Entity names are prefixed with their Django app label to distinguish identical class names. A proxy model is a Python model alias and does not create a new database table.

```mermaid
erDiagram
    admin_LogEntry {
        INT id PK
        DATETIME action_time
        STRING user FK
        STRING content_type FK NULL
        TEXT object_id NULL
        STRING object_repr
        INT action_flag
        TEXT change_message
    }
    attendance_AlertLog {
        UUID id PK
        STRING student FK
        STRING alert_type
        TEXT message
        DECIMAL threshold NULL
        DECIMAL current_pct NULL
        DATETIME sent_at
        BOOLEAN notified_parent
        BOOLEAN notified_admin
    }
    attendance_AttendanceRecord {
        UUID id PK
        STRING student FK
        STRING batch FK NULL
        STRING branch FK
        STRING timetable_slot FK NULL
        DATE date
        STRING status
        DATETIME checked_in_at NULL
        DATETIME checked_out_at NULL
        DECIMAL latitude NULL
        DECIMAL longitude NULL
        BOOLEAN location_verified
        STRING marked_by FK NULL
        DATETIME marked_at
        BOOLEAN is_corrected
        STRING corrected_by FK NULL
        TEXT correction_note
    }
    attendance_EmployeeAttendanceRecord {
        UUID id PK
        STRING user FK
        STRING branch FK
        STRING timetable_slot FK NULL
        DATE date
        STRING status
        DATETIME checked_in_at NULL
        DATETIME checked_out_at NULL
        STRING marked_by FK NULL
        DATETIME marked_at
        INT shortfall_minutes
        STRING check_in_method NULL
        STRING check_out_method NULL
        DECIMAL latitude NULL
        DECIMAL longitude NULL
        BOOLEAN location_verified
        DECIMAL checkout_latitude NULL
        DECIMAL checkout_longitude NULL
        BOOLEAN checkout_location_verified
        BOOLEAN is_corrected
        STRING corrected_by FK NULL
        TEXT correction_note
    }
    attendance_QRScanLog {
        UUID id PK
        STRING student FK
        STRING branch FK
        DATETIME scanned_at
        STRING scan_type
        STRING device_id
        STRING scanned_by FK NULL
        BOOLEAN is_valid
        STRING invalid_reason
        DECIMAL latitude NULL
        DECIMAL longitude NULL
        BOOLEAN location_verified NULL
        BOOLEAN time_verified NULL
        STRING validation_reason
        STRING timetable_slot FK NULL
    }
    attendance_ViolationRecord {
        UUID id PK
        STRING student FK NULL
        STRING user FK NULL
        STRING violation_type
        DATE date
        TEXT description
        BOOLEAN logged_by_admin
        BOOLEAN is_resolved
        STRING resolved_by FK NULL
        DATETIME resolved_at NULL
        STRING created_by FK NULL
        DATETIME created_at
    }
    auditlog_AuditLog {
        UUID id PK
        STRING user FK NULL
        STRING organization FK NULL
        STRING action
        STRING method
        TEXT path
        STRING endpoint_name
        STRING event
        INT status_code NULL
        TEXT query_params
        TEXT request_body
        TEXT response_summary
        STRING ip_address NULL
        TEXT user_agent
        STRING target_model
        STRING target_id
        DATETIME timestamp
        BOOLEAN flushed_to_blob
    }
    auth_Group {
        INT id PK
        STRING name
    }
    auth_Permission {
        INT id PK
        STRING name
        STRING content_type FK
        STRING codename
    }
    auth_user_EmailOTP {
        BIGINT id PK
        STRING user FK
        STRING otp
        DATETIME created_at
        BOOLEAN is_verified
    }
    auth_user_NotificationHistory {
        UUID id PK
        STRING user FK
        STRING title
        TEXT body
        JSON data
        STRING notification_type
        BOOLEAN is_read
        DATETIME created_at
    }
    auth_user_Organization {
        UUID id PK
        STRING name
        STRING logo_url
        TEXT footer_text
        STRING primary_color
        STRING website_url
        DATETIME created_at
    }
    auth_user_PasswordSetToken {
        BIGINT id PK
        STRING user FK
        STRING token
        DATETIME created_at
        BOOLEAN is_used
    }
    auth_user_User {
        STRING password
        DATETIME last_login NULL
        BOOLEAN is_superuser
        UUID id PK
        STRING organization FK NULL
        STRING username
        STRING email
        STRING phone NULL
        STRING name
        STRING role
        STRING branch FK NULL
        FILE profile_pic NULL
        TEXT fcm_token
        STRING employee_id NULL
        FILE photo NULL
        STRING qualification
        STRING specialization
        STRING subject_expertise
        STRING level
        STRING employment_type
        DATE joining_date NULL
        DECIMAL hourly_rate
        DECIMAL session_hours
        DECIMAL salary
        STRING bank_account
        STRING ifsc_code
        STRING pan_number
        STRING aadhar_number
        FILE qr_code NULL
        DATETIME work_start_time NULL
        DATETIME work_end_time NULL
        DECIMAL working_hours
        JSON weekly_schedule NULL
        BOOLEAN is_active
        BOOLEAN is_staff
        DECIMAL salary_retention_percentage
        DECIMAL per_paper_rate
        DECIMAL exam_pay_1_5_hours
        DECIMAL exam_pay_2_hours
        DECIMAL exam_pay_2_5_hours
        DECIMAL exam_pay_3_hours
        JSON accessible_modules NULL
        JSON additional_roles NULL
        DATETIME created_at
    }
    batches_Batch {
        UUID id PK
        STRING organization FK NULL
        STRING branch FK NULL
        STRING course FK
        STRING syllabus FK NULL
        STRING fee_structure FK NULL
        STRING name
        STRING batch_code
        STRING group_module
        STRING batch_attempt
        DATE start_date
        DATE end_date
        INT max_students
        STRING timing
        BOOLEAN is_active
        INT attempt_year NULL
        INT auto_sequence NULL
        BOOLEAN is_auto_created
        FILE qr_image NULL
        STRING chat_room FK NULL
        DATETIME created_at
        DATETIME updated_at
    }
    batches_BatchFaculty {
        UUID id PK
        STRING batch FK
        STRING faculty FK
        STRING subject FK NULL
        DATETIME assigned_at
    }
    batches_BatchSequenceCounter {
        UUID id PK
        STRING course_type
        STRING batch_attempt
        INT attempt_year
        STRING branch FK NULL
        INT last_sequence
    }
    batches_BatchStudent {
        UUID id PK
        STRING batch FK
        STRING student FK
        DATETIME enrolled_at
    }
    batches_Chapter {
        UUID id PK
        STRING subject FK NULL
        STRING syllabus FK NULL
        STRING module FK NULL
        STRING name
        INT order NULL
        TEXT description
        BOOLEAN is_active
        INT duration_hours
    }
    batches_Classroom {
        UUID id PK
        STRING organization FK NULL
        STRING name
        INT capacity
        BOOLEAN is_active
        DATETIME created_at
    }
    batches_Course {
        UUID id PK
        STRING organization FK NULL
        STRING name
        STRING code
        TEXT description
        BOOLEAN is_active
        DATETIME created_at
        DATETIME updated_at
    }
    batches_CourseLevel {
        UUID id PK
        STRING organization FK NULL
        STRING course FK
        STRING name
        STRING course_type
        INT duration_months
        DECIMAL fee_amount
        INT order NULL
        TEXT description
        BOOLEAN is_active
    }
    batches_Subject {
        UUID id PK
        STRING organization FK NULL
        STRING level FK NULL
        STRING syllabus FK NULL
        STRING module FK NULL
        STRING name
        STRING code
        INT total_hours
        BOOLEAN is_active
        DATETIME created_at
    }
    batches_Syllabus {
        UUID id PK
        STRING organization FK NULL
        STRING level FK
        STRING name
        INT year NULL
        TEXT description
        DATE start_date NULL
        DATE end_date NULL
        BOOLEAN is_active
        DATETIME created_at
    }
    batches_SyllabusModule {
        UUID id PK
        STRING organization FK NULL
        STRING syllabus FK
        STRING name
        INT order NULL
        TEXT description
        BOOLEAN is_active
        DATETIME created_at
    }
    batches_TimetableSlot {
        UUID id PK
        STRING organization FK NULL
        STRING batch FK
        STRING subject FK NULL
        STRING faculty FK NULL
        STRING classroom FK NULL
        INT day_of_week NULL
        DATETIME start_time NULL
        DATETIME end_time NULL
        BOOLEAN is_recurring
        DATE effective_from NULL
        DATE effective_to NULL
        STRING session_type
        STRING session_name
        STRING slot_code NULL
        DATE session_date NULL
        STRING exam FK NULL
        STRING created_by FK NULL
        DATETIME created_at
        DATETIME updated_at
    }
    branch_Branch {
        UUID id PK
        STRING organization FK NULL
        STRING name
        TEXT address
        STRING city
        STRING state
        STRING pincode
        STRING phone
        STRING email
        STRING principal_name
        FILE logo NULL
        DECIMAL latitude NULL
        DECIMAL longitude NULL
        INT allowed_radius_meters
        BOOLEAN is_active
        FILE qr_image NULL
        DATETIME created_at
        DATETIME updated_at
        BOOLEAN is_deleted
    }
    chat_ChatRoom {
        UUID id PK
        STRING name
        FILE avatar NULL
        STRING room_type
        STRING direct_hash
        BOOLEAN is_active
        DATETIME created_at
    }
    chat_Message {
        UUID id PK
        STRING room FK
        STRING sender FK
        TEXT content
        STRING file_url NULL
        STRING file_name NULL
        INT file_size NULL
        BOOLEAN is_deleted
        DATETIME delivered_at NULL
        DATETIME created_at
        DATETIME updated_at
    }
    chat_MessageReadReceipt {
        BIGINT id PK
        STRING message FK
        STRING user FK
        DATETIME read_at
    }
    chat_WhatsAppMessage {
        UUID id PK
        STRING wa_message_id
        STRING sender_wa_id
        STRING sender_name
        STRING user FK NULL
        STRING message_type
        TEXT content
        JSON extra_data
        STRING direction
        DATETIME created_at
    }
    contenttypes_ContentType {
        INT id PK
        STRING app_label
        STRING model
    }
    exams_AnswerKeyDistributionLog {
        UUID id PK
        STRING exam FK
        STRING sent_to FK NULL
        DATETIME sent_at
        DATETIME link_expires
    }
    exams_CheckerToken {
        UUID id PK
        STRING marksheet FK
        STRING token
        DATETIME created_at
        DATETIME expires_at
        BOOLEAN is_used
    }
    exams_Choice {
        UUID id PK
        STRING question FK
        STRING choice_text
        BOOLEAN is_correct
    }
    exams_Exam {
        UUID id PK
        STRING branch FK
        STRING batch FK NULL
        STRING subject FK NULL
        STRING faculty FK NULL
        STRING title
        STRING exam_type
        STRING exam_mode
        INT total_marks
        INT pass_marks
        INT duration_minutes
        DATE scheduled_date
        DATETIME start_time
        DATETIME end_time
        STRING status
        TEXT instructions
        DECIMAL geo_lat NULL
        DECIMAL geo_lon NULL
        INT geo_radius_meters
        INT geo_check_interval_minutes
        INT screen_lock_max_violations
        STRING screen_lock_action
        INT split_screen_max_warnings
        STRING split_screen_action
        STRING result_release_mode
        FILE answer_key NULL
        DECIMAL grace_marks
        TEXT grace_marks_note
        STRING created_by FK NULL
        BOOLEAN is_deleted
        DATETIME created_at
        BOOLEAN reminder_1d_sent
        BOOLEAN reminder_1h_sent
    }
    exams_ExamSession {
        UUID id PK
        STRING exam FK
        STRING student FK
        DATETIME started_at
        DATETIME submitted_at NULL
        BOOLEAN is_submitted
        BOOLEAN auto_submitted
        STRING ip_address NULL
        STRING device_fingerprint
        DECIMAL student_lat NULL
        DECIMAL student_lon NULL
        INT screen_lock_violations
        INT split_screen_warnings
        DATETIME last_geo_check_at NULL
        STRING assigned_paper FK NULL
        FILE uploaded_answer_sheet NULL
    }
    exams_MalpracticeReport {
        UUID id PK
        STRING exam FK
        STRING student FK
        STRING reported_by FK NULL
        TEXT description
        STRING severity
        DATETIME reported_at
        TEXT action_taken
    }
    exams_Question {
        UUID id PK
        STRING exam FK NULL
        STRING subject FK NULL
        TEXT question_text
        STRING question_type
        INT marks
        INT order
        FILE image NULL
        TEXT paragraph_text
    }
    exams_ScreenEvent {
        UUID id PK
        STRING session FK
        STRING event_type
        DATETIME occurred_at
        STRING action_taken
    }
    exams_SeatArrangement {
        UUID id PK
        STRING exam FK
        STRING student FK
        STRING room_name
        STRING seat_number
        INT row_number NULL
        STRING assigned_by FK NULL
    }
    exams_StudentAnswer {
        UUID id PK
        STRING session FK
        STRING question FK
        STRING selected_choice FK NULL
        TEXT text_answer
        DATETIME answered_at
    }
    exams_SubjectPaper {
        UUID id PK
        STRING subject FK
        STRING set_name
        FILE file
        FILE answer_key NULL
        INT no_of_questions
        DATETIME created_at
    }
    exams_SupervisorDutyLog {
        UUID id PK
        STRING exam FK
        STRING supervisor FK
        FILE start_photo NULL
        FILE end_photo NULL
        DATETIME start_submitted_at NULL
        DATETIME end_submitted_at NULL
        DECIMAL payable_hours
        INT late_minutes
        DATETIME created_at
        DATETIME updated_at
    }
    faculty_FacultyProfile {
        UUID id PK
        STRING user FK
        STRING branch FK
        STRING employee_id
        FILE photo NULL
        STRING qualification
        STRING specialization
        STRING subject_expertise
        STRING level
        STRING employment_type
        DATE joining_date
        DECIMAL hourly_rate
        DECIMAL session_hours
        DECIMAL salary
        DECIMAL salary_retention_percentage
        STRING bank_account
        STRING ifsc_code
        STRING pan_number
        FILE qr_code NULL
        BOOLEAN is_active
        DATETIME work_start_time NULL
        DATETIME work_end_time NULL
        DATETIME created_at
    }
    faculty_FacultyQRScanLog {
        UUID id PK
        STRING faculty FK
        STRING branch FK
        DATETIME scanned_at
        DECIMAL latitude NULL
        DECIMAL longitude NULL
        STRING scan_type
        BOOLEAN is_late
        INT late_minutes
        BOOLEAN is_early_checkout
        INT early_minutes
    }
    faculty_SessionReport {
        UUID id PK
        STRING faculty FK
        STRING branch FK
        STRING batch FK
        STRING subject FK
        STRING timetable_slot FK NULL
        DATE session_date
        STRING chapter_covered
        TEXT topics_covered
        INT completion_percentage
        STRING status
        DATETIME start_time
        DATETIME end_time
        INT duration_minutes
        TEXT notes
        DATETIME created_at
        DATETIME updated_at
    }
    faculty_SubjectHourlyRate {
        UUID id PK
        STRING faculty FK
        STRING subject FK
        DECIMAL hourly_rate
        DATE effective_from
        STRING created_by FK NULL
        DATETIME created_at
    }
    fees_BankAccount {
        UUID id PK
        STRING name
        STRING bank_name
        STRING account_number
        STRING ifsc_code
        STRING branch_name
        STRING m_id NULL
        STRING razorpay_account_id NULL
        BOOLEAN is_active
        DECIMAL max_payment_amount NULL
        DATETIME created_at
    }
    fees_FeeStructure {
        UUID id PK
        STRING name
        STRING course FK NULL
        STRING batch FK NULL
        STRING level FK NULL
        STRING syllabus FK NULL
        STRING attempt NULL
        STRING group_module NULL
        INT year NULL
        DECIMAL total_amount
        DECIMAL icsi_registration_fees
        DECIMAL icsi_exam_fees
        DECIMAL token_amount
        DECIMAL icsi_registration_fees_via_cseet
        DECIMAL icsi_registration_fees_direct
        DECIMAL institute_fees_all_modules
        DECIMAL institute_fees_module_1
        DECIMAL institute_fees_module_2
        DECIMAL institute_fees_module_3
        DECIMAL institute_fees_module_4
        DECIMAL institute_fees_module_5
        TEXT description
        BOOLEAN is_active
        BOOLEAN is_combo
        STRING created_by FK NULL
        DATETIME created_at
        DATETIME updated_at
    }
    fees_InstallmentItem {
        UUID id PK
        STRING plan FK
        DECIMAL amount
        DATE due_date
        BOOLEAN is_paid
        DATETIME paid_at NULL
    }
    fees_InstallmentPlan {
        UUID id PK
        STRING student_fee FK
        STRING created_by FK NULL
        STRING status
        STRING approved_by FK NULL
        DATETIME approved_at NULL
        STRING rejection_reason
        DATETIME created_at
    }
    fees_Payment {
        UUID id PK
        STRING student FK NULL
        STRING admission FK NULL
        STRING student_fee FK NULL
        STRING installment_item FK NULL
        DECIMAL amount
        STRING payment_mode
        STRING transaction_ref
        FILE payment_proof NULL
        FILE payment_document NULL
        STRING status
        STRING receipt_number
        STRING recorded_by FK NULL
        STRING verified_by FK NULL
        DATETIME verified_at NULL
        DATE payment_date
        TEXT note
        DATETIME created_at
        DATETIME updated_at
    }
    fees_Refund {
        UUID id PK
        STRING payment FK
        DECIMAL amount
        TEXT reason
        STRING processed_by FK NULL
        STRING status
        DATETIME created_at
    }
    fees_StudentFee {
        UUID id PK
        STRING student FK
        STRING fee_structure FK
        DECIMAL total_amount
        DECIMAL discount
        STRING discount_reason
        DECIMAL amount_paid
        STRING status
        DATE due_date NULL
        DATETIME created_at
        DATETIME updated_at
    }
    inventory_Item {
        UUID id PK
        STRING category FK
        STRING name
        TEXT description
        STRING size
        INT total_stock
        INT reorder_level
        DECIMAL unit_price
        BOOLEAN is_active
        DATETIME created_at
        DATETIME updated_at
    }
    inventory_ItemAllocation {
        UUID id PK
        STRING item FK
        STRING student FK NULL
        STRING faculty FK NULL
        STRING sales_user FK NULL
        INT quantity
        STRING status
        DATETIME issued_at
        STRING issued_by FK NULL
        DATETIME returned_at NULL
        TEXT return_notes
        TEXT notes
    }
    inventory_ItemCategory {
        UUID id PK
        STRING branch FK
        STRING name
        TEXT description
        BOOLEAN is_active
        DATETIME created_at
        DATETIME updated_at
    }
    inventory_StockTransaction {
        UUID id PK
        STRING item FK
        STRING transaction_type
        INT quantity
        DECIMAL unit_price NULL
        STRING reference
        FILE invoice_document NULL
        TEXT notes
        STRING created_by FK NULL
        DATETIME transaction_date
    }
    leads_Lead {
        BIGINT id PK
        STRING branch FK NULL
        STRING form_type
        STRING first_name
        STRING email NULL
        STRING phone_student
        STRING course NULL
        STRING group_module
        STRING batch_attempt
        STRING location
        BOOLEAN consent
        STRING current_stage
        TEXT note
        DATETIME created_at
        DATETIME updated_at
        DATE contacted_at NULL
        DATE interested_at NULL
        DATE followup_set_at NULL
        DATE converted_at NULL
        DATE visit_set_at NULL
        DATE lost_at NULL
        DATETIME followup_date NULL
        DATETIME visit_date NULL
        BOOLEAN is_visited
        STRING updated_by FK NULL
        BOOLEAN reminder_1d_sent
        BOOLEAN reminder_2h_sent
        DATE last_overdue_reminder_sent NULL
        STRING assigned_to FK NULL
        STRING surname
        STRING father_name
        TEXT street
        STRING apartment
        STRING city
        STRING state
        STRING country
        STRING phone_father
        STRING qualification
        STRING reference
        DATE inquiry_date NULL
        STRING reference_name
        STRING tenth_medium
        STRING tenth_board
        STRING tenth_school
        STRING tenth_coaching
        DECIMAL tenth_percentage NULL
        DECIMAL tenth_percentile NULL
        STRING twelfth_medium
        STRING twelfth_board
        STRING twelfth_school
        STRING twelfth_coaching
        DECIMAL twelfth_percentage NULL
        DECIMAL twelfth_percentile NULL
        STRING grad_university
        STRING grad_college
        STRING grad_last_sem
    }
    leads_LeadAssignmentLog {
        BIGINT id PK
        STRING lead FK
        STRING assigned_from FK NULL
        STRING assigned_to FK NULL
        STRING changed_by FK NULL
        TEXT note
        DATETIME changed_at
    }
    leads_LeadStage {
        BIGINT id PK
        STRING lead FK
        STRING stage
        STRING changed_by FK NULL
        TEXT note
        DATETIME changed_at
    }
    leads_LeadTransferRequest {
        BIGINT id PK
        STRING lead FK
        STRING requested_by FK
        TEXT reason
        STRING status
        STRING reviewed_by FK NULL
        STRING assigned_to FK NULL
        DATETIME created_at
        DATETIME updated_at
    }
    leads_OdometerReading {
        UUID id PK
        STRING activity FK
        STRING user FK
        STRING vehicle_type
        DECIMAL start_kms NULL
        DECIMAL end_kms NULL
        DECIMAL total_kms
        DECIMAL expense_per_km
        DECIMAL total_expense
        STRING status
        STRING approved_by FK NULL
        DATETIME approved_at NULL
        STRING rejected_by FK NULL
        DATETIME rejected_at NULL
        TEXT rejection_reason
        TEXT adjustment_reason
        STRING payroll_run FK NULL
        STRING payslip FK NULL
        BOOLEAN is_paid
        DATETIME created_at
        DATETIME updated_at
    }
    leads_SalesActivityPhoto {
        UUID id PK
        STRING activity FK
        STRING photo_type
        FILE photo
        STRING name
        DECIMAL latitude
        DECIMAL longitude
        DECIMAL odometer_kms NULL
        DATETIME captured_at
        DATETIME created_at
    }
    leads_SalesAttendanceApproval {
        UUID id PK
        STRING user FK
        STRING activity FK
        STRING photo FK
        STRING approval_type
        DATE date
        DATETIME captured_at
        DECIMAL latitude NULL
        DECIMAL longitude NULL
        STRING status
        STRING cmo_approved_by FK NULL
        DATETIME cmo_approved_at NULL
        STRING approved_by FK NULL
        DATETIME approved_at NULL
        STRING rejected_by FK NULL
        DATETIME rejected_at NULL
        TEXT rejection_reason
        STRING attendance_record FK NULL
        DATETIME created_at
        DATETIME updated_at
    }
    leads_SalesDailyActivity {
        UUID id PK
        STRING name
        STRING plan FK NULL
        STRING user FK
        DATE activity_date
        STRING status
        TEXT notes
        INT students_expected NULL
        INT students_attended NULL
        STRING target_name
        STRING target_number
        STRING standard NULL
        STRING board NULL
        STRING medium NULL
        STRING seminar_reference_by
        STRING seminar_given_by
        STRING location_link NULL
        DATE from_date NULL
        DATE to_date NULL
        BOOLEAN self_vehicle
        DATETIME created_at
        DATETIME updated_at
    }
    leads_SalesDailyActivityTiming {
        UUID id PK
        STRING activity FK
        DATE date
        DATETIME start_time
        DATETIME end_time
        DATETIME created_at
        DATETIME updated_at
    }
    leads_SalesDailyPlan {
        UUID id PK
        STRING user FK
        DATE plan_date
        STRING type
        DATETIME start_time NULL
        DATETIME end_time NULL
        STRING place
        TEXT description
        STRING status
        BOOLEAN self_vehicle
        BOOLEAN reminder_two_days_before_sent
        BOOLEAN reminder_one_day_before_sent
        BOOLEAN reminder_day_of_event_sent
        DATETIME created_at
        DATETIME updated_at
    }
    leads_SalesPlanReminder {
        UUID id PK
        STRING plan FK
        DATETIME reminder_time
        STRING purpose
        BOOLEAN is_sent
        DATETIME created_at
    }
    leave_LateEntryRecord {
        UUID id PK
        STRING user FK
        STRING branch FK
        DATE date
        DATETIME expected_time
        DATETIME actual_time
        INT late_minutes
        INT grace_minutes
        BOOLEAN is_penalized
        STRING penalty_type
        BOOLEAN auto_deduction_triggered
        STRING notes
        STRING recorded_by FK NULL
        DATETIME created_at
    }
    leave_LeaveApplication {
        UUID id PK
        STRING applied_by FK
        STRING branch FK NULL
        STRING leave_type
        DATE from_date
        DATE to_date
        BOOLEAN is_half_day
        STRING half_day_session
        DECIMAL total_days
        TEXT reason
        FILE supporting_document NULL
        BOOLEAN is_auto_generated
        STRING status
        STRING first_approver FK NULL
        DATETIME first_approved_at NULL
        STRING second_approver FK NULL
        DATETIME second_approved_at NULL
        STRING reviewed_by FK NULL
        DATETIME reviewed_at NULL
        STRING rejection_reason
        DATETIME created_at
    }
    leave_LeaveBalance {
        UUID id PK
        STRING user FK
        STRING leave_type
        INT year
        DECIMAL total_days
        DECIMAL used_days
        DECIMAL carried_forward
    }
    leave_LeavePolicy {
        UUID id PK
        STRING branch FK
        STRING leave_type
        INT annual_quota
        INT max_club_days
        BOOLEAN carry_forward
        INT max_carry_days
        INT min_advance_days
        BOOLEAN allow_half_day
        BOOLEAN sandwich_rule
        BOOLEAN is_active
    }
    leave_PublicHoliday {
        UUID id PK
        STRING branch FK NULL
        STRING organization FK NULL
        DATE date
        STRING name
        INT year
        STRING created_by FK NULL
        DATETIME created_at
    }
    leave_StudentLeaveApplication {
        UUID id PK
        STRING student FK
        STRING leave_type
        DATE from_date
        DATE to_date
        DATETIME from_time NULL
        DATETIME to_time NULL
        TEXT reason
        BOOLEAN is_capable_of_proof
        FILE proof_document NULL
        BOOLEAN parent_consulted
        DATE parent_signature_date NULL
        STRING received_by FK NULL
        STRING status
        STRING reviewed_by FK NULL
        DATETIME reviewed_at NULL
        STRING rejection_reason
        DATETIME created_at
    }
    onboarding_Admission {
        BIGINT id PK
        STRING admission_code
        STRING lead FK NULL
        STRING branch FK NULL
        STRING first_name
        STRING surname NULL
        STRING father_name NULL
        STRING mother_name NULL
        DATE dob NULL
        STRING gender NULL
        STRING category NULL
        STRING email NULL
        STRING email_parent NULL
        STRING phone_student
        STRING phone_student_2
        STRING phone_father NULL
        STRING phone_father_2
        TEXT street NULL
        STRING apartment
        STRING city NULL
        STRING state NULL
        STRING pincode NULL
        STRING country NULL
        STRING course NULL
        STRING group_module NULL
        STRING batch_attempt NULL
        STRING location NULL
        STRING qualification NULL
        STRING reference NULL
        BOOLEAN consent
        STRING reference_name
        STRING tenth_medium NULL
        STRING tenth_board NULL
        STRING tenth_school NULL
        STRING tenth_coaching
        DECIMAL tenth_percentage NULL
        DECIMAL tenth_percentile NULL
        STRING twelfth_medium NULL
        STRING twelfth_board NULL
        STRING twelfth_school NULL
        STRING twelfth_coaching
        DECIMAL twelfth_percentage NULL
        DECIMAL twelfth_percentile NULL
        STRING grad_university
        STRING grad_college
        STRING grad_last_sem
        FILE doc_signature NULL
        FILE doc_photo NULL
        FILE doc_dob_certificate NULL
        FILE doc_id_card NULL
        FILE doc_tenth_marksheet NULL
        FILE doc_twelfth_receipt NULL
        FILE doc_twelfth_marksheet NULL
        FILE doc_category_cert NULL
        FILE doc_pan_card NULL
        STRING assigned_counsellor FK NULL
        INT attempt_year NULL
        STRING fee_structure FK NULL
        BOOLEAN combo_offer
        STRING combo_future_batch FK NULL
        STRING payment_type NULL
        STRING payment_choice NULL
        STRING icsi_fees_payment NULL
        STRING status
        TEXT note
        DATETIME submitted_at
        DATETIME updated_at
        STRING razorpay_payment_link NULL
        STRING razorpay_payment_link_id NULL
        STRING razorpay_payment_id NULL
        STRING bank_account FK NULL
        FILE payment_screenshot NULL
        STRING transaction_id
        TEXT payment_note
        DATETIME payment_submitted_at NULL
        DECIMAL payment_amount NULL
        JSON payment_history
    }
    onboarding_AdmissionStatusHistory {
        BIGINT id PK
        STRING admission FK
        STRING status
        STRING changed_by FK NULL
        TEXT note
        DATETIME changed_at
    }
    payroll_ExtraHoursApproval {
        UUID id PK
        STRING faculty FK
        STRING chapter FK
        INT payroll_month
        INT payroll_year
        INT extra_minutes
        INT approved_extra_minutes NULL
        INT non_approved_extra_minutes
        JSON daily_details
        TEXT approval_reason
        STRING status
        STRING approved_by FK NULL
        DATETIME created_at
        DATETIME updated_at
    }
    payroll_LateEntryPolicy {
        UUID id PK
        STRING branch FK
        INT grace_period_minutes
        DECIMAL deduction_per_minute
        DECIMAL max_deduction_per_session
        DECIMAL absence_deduction_per_day
        INT late_entry_threshold
        BOOLEAN auto_halfday_deduction
        BOOLEAN is_active
        STRING created_by FK NULL
        DATETIME updated_at
    }
    payroll_PaySlip {
        UUID id PK
        STRING payroll_run FK
        STRING faculty FK NULL
        STRING user FK NULL
        DECIMAL basic_salary
        DECIMAL total_session_hours
        DECIMAL hour_based_amount
        DECIMAL late_penalty
        INT late_penalty_minutes
        JSON per_day_deduction_log
        DECIMAL absence_deductions
        DECIMAL leave_deductions
        DECIMAL retention_deduction
        DECIMAL retention_refund_amount
        DECIMAL other_deductions
        STRING deduction_note
        DECIMAL bonus
        DECIMAL attendance_bonus
        DECIMAL leave_encashment
        DECIMAL reimbursements_amount
        DECIMAL net_salary
        INT leaves_taken
        INT working_days
        INT sessions_conducted
        BOOLEAN is_disbursed
        BOOLEAN is_manually_adjusted
    }
    payroll_PayrollRun {
        UUID id PK
        STRING branch FK
        INT month
        INT year
        STRING status
        STRING generated_by FK NULL
        STRING approved_by FK NULL
        DATETIME generated_at
        DATETIME approved_at NULL
        DATETIME disbursed_at NULL
        DECIMAL total_amount
        TEXT notes
    }
    payroll_SessionLatePenaltyLog {
        UUID id PK
        STRING payslip FK
        STRING session_report FK
        DATETIME scheduled_time
        DATETIME actual_start
        INT late_minutes
        DECIMAL penalty_amount
        BOOLEAN grace_applied
    }
    reimbursements_Reimbursement {
        UUID id PK
        STRING user FK
        STRING branch FK NULL
        STRING title
        TEXT description
        DECIMAL amount
        FILE proof
        DATE expense_date
        STRING status
        STRING accountant_approved_by FK NULL
        DATETIME accountant_approved_at NULL
        STRING approved_by FK NULL
        DATETIME approved_at NULL
        STRING rejected_by FK NULL
        DATETIME rejected_at NULL
        TEXT rejection_reason
        STRING payroll_run FK NULL
        STRING payslip FK NULL
        BOOLEAN is_paid
        DATETIME created_at
        DATETIME updated_at
    }
    results_CheckerQuery {
        UUID id PK
        STRING marksheet FK
        STRING raised_by FK
        STRING query_type
        TEXT description
        FILE evidence NULL
        STRING status
        STRING resolved_by FK NULL
        DATETIME resolved_at NULL
        DATETIME created_at
    }
    results_MarkSheet {
        UUID id PK
        STRING exam FK
        STRING student FK
        STRING paper_checker FK NULL
        DECIMAL marks_obtained NULL
        BOOLEAN is_pass NULL
        TEXT remarks
        DATETIME checked_at NULL
        BOOLEAN is_rechecked
        DATETIME recheck_request_at NULL
        BOOLEAN is_submitted
        BOOLEAN is_collected
        BOOLEAN is_absent
        JSON question_marks
    }
    results_PublishedResult {
        UUID id PK
        STRING exam FK
        STRING student FK
        DECIMAL marks_obtained
        INT total_marks
        DECIMAL percentage
        BOOLEAN is_pass
        INT rank NULL
        DATETIME published_at
        STRING published_by FK NULL
    }
    results_RecheckRequest {
        UUID id PK
        STRING marksheet FK
        STRING requested_by FK
        TEXT reason
        FILE uploaded_marksheet NULL
        TEXT checker_notes
        STRING status
        STRING reviewed_by FK NULL
        DATETIME reviewed_at NULL
        STRING new_checker FK NULL
        DATETIME created_at
    }
    results_SubmissionReminderLog {
        UUID id PK
        STRING marksheet FK
        DATETIME sent_at
        INT reminder_count
    }
    scheduler_ScheduledTask {
        UUID id PK
        STRING task_type
        JSON task_kwargs
        STRING status
        DATETIME scheduled_at
        DATETIME started_at NULL
        DATETIME completed_at NULL
        TEXT error_message NULL
        INT retry_count
        INT max_retries
        BOOLEAN is_recurring
        INT interval_seconds NULL
        DATETIME created_at
        DATETIME updated_at
    }
    schofee_finance_CourseMapping {
        BIGINT id PK
        STRING local_course FK NULL
        STRING local_course_slug
        STRING schofee_course_id
        STRING schofee_course_name
        STRING schofee_course_code
        DECIMAL schofee_course_fees
        INT max_emi_months
        BOOLEAN is_active
        DATETIME created_at
        DATETIME updated_at
    }
    schofee_finance_FinanceApplication {
        BIGINT id PK
        STRING admission FK
        STRING schofee_student_id NULL
        STRING schofee_loan_app_id NULL
        STRING schofee_customer_id NULL
        STRING schofee_course_id NULL
        STRING external_student_ref
        STRING external_application_ref
        STRING status
        INT number_of_emis
        INT number_of_advance_emi
        DECIMAL downpayment_amount
        DECIMAL discount_amount NULL
        DECIMAL discount_percentage NULL
        DECIMAL estimated_emi_amount NULL
        STRING last_error_code NULL
        TEXT last_error_message NULL
        STRING last_trace_id NULL
        DATETIME created_at
        DATETIME updated_at
    }
    schofee_finance_FinanceDocument {
        BIGINT id PK
        STRING finance_application FK
        STRING owner_type
        INT document_for
        STRING schofee_path
        DATETIME uploaded_at
    }
    schofee_finance_FinanceParticipant {
        BIGINT id PK
        STRING finance_application FK
        STRING schofee_participant_id
        STRING role
        INT participant_user_type NULL
        STRING full_name
        STRING mobile_number
        STRING verification_id NULL
        BOOLEAN is_verified
        DATETIME verified_at NULL
        DATETIME created_at
        DATETIME updated_at
    }
    sessions_Session {
        STRING session_key PK
        TEXT session_data
        DATETIME expire_date
    }
    students_BatchHistory {
        UUID id PK
        STRING student FK
        STRING batch_name
        TEXT reason
        STRING changed_by FK NULL
        DATETIME changed_at
    }
    students_CourseUpgrade {
        UUID id PK
        STRING student FK
        STRING from_course
        STRING to_course
        STRING group_module
        STRING batch_attempt
        INT attempt_year NULL
        STRING new_batch FK NULL
        STRING student_fee FK NULL
        STRING status
        STRING initiated_by FK NULL
        STRING completed_by FK NULL
        DATETIME initiated_at
        DATETIME completed_at NULL
        TEXT notes
    }
    students_DigitalIDCard {
        UUID id PK
        STRING student FK
        STRING qr_data
        FILE qr_image NULL
        FILE card_image NULL
        BOOLEAN is_active
        DATETIME generated_at
        DATETIME regenerated_at NULL
    }
    students_InventoryIssue {
        UUID id PK
        STRING student FK
        STRING item_type
        STRING item_name
        INT quantity
        STRING size
        STRING isbn
        STRING issued_by FK NULL
        DATETIME issued_at
        DATETIME returned_at NULL
        TEXT notes
    }
    students_ParentLink {
        UUID id PK
        STRING student FK
        STRING parent FK
        STRING relationship
        BOOLEAN is_primary
        DATETIME linked_at
    }
    students_Student {
        UUID id PK
        STRING admission_number
        STRING admission FK
        STRING user FK
        STRING branch FK NULL
        STRING current_batch_name
        STRING batch FK NULL
        STRING roll_number
        BOOLEAN is_active
        BOOLEAN qr_blocked
        STRING first_name
        STRING surname
        STRING father_name
        STRING mother_name
        DATE dob
        STRING gender
        STRING blood_group
        STRING category
        STRING nationality
        STRING email
        STRING email_parent
        STRING phone_student
        STRING phone_student_2
        STRING phone_father
        STRING phone_father_2
        TEXT street
        STRING apartment
        STRING city
        STRING state
        STRING pincode
        STRING country
        STRING emergency_contact_name
        STRING emergency_contact_phone
        STRING emergency_contact_relationship
        STRING course
        STRING group_module
        STRING batch_attempt
        STRING qualification
        STRING location
        FILE photo NULL
        FILE doc_signature NULL
        FILE doc_dob_certificate NULL
        FILE doc_id_proof NULL
        FILE doc_tenth_marksheet NULL
        FILE doc_twelfth_marksheet NULL
        FILE doc_category_cert NULL
        FILE doc_graduation_cert NULL
        FILE doc_pan_card NULL
        STRING assigned_counsellor FK NULL
        STRING status
        DATETIME enrolled_at
        DATETIME created_at
        DATETIME updated_at
        TEXT notes
    }
    students_StudentProfile {
        UUID proxy_model
    }
    students_StudentStatusHistory {
        UUID id PK
        STRING student FK
        STRING old_status
        STRING new_status
        TEXT reason
        STRING changed_by FK NULL
        DATETIME changed_at
    }
    support_SupportQuery {
        UUID id PK
        STRING organization FK NULL
        STRING user FK
        STRING assigned_to FK NULL
        STRING title
        TEXT description
        FILE attachment NULL
        STRING status
        DATETIME created_at
    }
    support_SupportQueryMessage {
        UUID id PK
        STRING query FK
        STRING sender FK
        TEXT message
        FILE attachment NULL
        BOOLEAN is_resolution
        DATETIME created_at
    }
    auth_user_User ||--o{ admin_LogEntry : user
    contenttypes_ContentType o|--o{ admin_LogEntry : content_type
    students_Student ||--o{ attendance_AlertLog : student
    students_Student ||--o{ attendance_AttendanceRecord : student
    batches_Batch o|--o{ attendance_AttendanceRecord : batch
    branch_Branch ||--o{ attendance_AttendanceRecord : branch
    batches_TimetableSlot o|--o{ attendance_AttendanceRecord : timetable_slot
    auth_user_User o|--o{ attendance_AttendanceRecord : marked_by
    auth_user_User o|--o{ attendance_AttendanceRecord : corrected_by
    auth_user_User ||--o{ attendance_EmployeeAttendanceRecord : user
    branch_Branch ||--o{ attendance_EmployeeAttendanceRecord : branch
    batches_TimetableSlot o|--o{ attendance_EmployeeAttendanceRecord : timetable_slot
    auth_user_User o|--o{ attendance_EmployeeAttendanceRecord : marked_by
    auth_user_User o|--o{ attendance_EmployeeAttendanceRecord : corrected_by
    students_Student ||--o{ attendance_QRScanLog : student
    branch_Branch ||--o{ attendance_QRScanLog : branch
    auth_user_User o|--o{ attendance_QRScanLog : scanned_by
    batches_TimetableSlot o|--o{ attendance_QRScanLog : timetable_slot
    students_Student o|--o{ attendance_ViolationRecord : student
    auth_user_User o|--o{ attendance_ViolationRecord : user
    auth_user_User o|--o{ attendance_ViolationRecord : resolved_by
    auth_user_User o|--o{ attendance_ViolationRecord : created_by
    auth_user_User o|--o{ auditlog_AuditLog : user
    auth_user_Organization o|--o{ auditlog_AuditLog : organization
    auth_Group }o--o{ auth_Permission : permissions
    contenttypes_ContentType ||--o{ auth_Permission : content_type
    auth_user_User ||--o{ auth_user_EmailOTP : user
    auth_user_User ||--o{ auth_user_NotificationHistory : user
    auth_user_User ||--o{ auth_user_PasswordSetToken : user
    auth_user_Organization o|--o{ auth_user_User : organization
    branch_Branch o|--o{ auth_user_User : branch
    auth_user_User }o--o{ auth_Group : groups
    auth_user_User }o--o{ auth_Permission : user_permissions
    auth_user_User }o--o{ branch_Branch : branches
    auth_user_User }o--o{ auth_user_User : linked_students
    auth_user_User }o--o{ batches_CourseLevel : levels
    auth_user_Organization o|--o{ batches_Batch : organization
    branch_Branch o|--o{ batches_Batch : branch
    batches_Course ||--o{ batches_Batch : course
    batches_Syllabus o|--o{ batches_Batch : syllabus
    fees_FeeStructure o|--o{ batches_Batch : fee_structure
    chat_ChatRoom o|--o{ batches_Batch : chat_room
    batches_Batch ||--o{ batches_BatchFaculty : batch
    faculty_FacultyProfile ||--o{ batches_BatchFaculty : faculty
    batches_Subject o|--o{ batches_BatchFaculty : subject
    branch_Branch o|--o{ batches_BatchSequenceCounter : branch
    batches_Batch ||--o{ batches_BatchStudent : batch
    students_Student ||--o{ batches_BatchStudent : student
    batches_Subject o|--o{ batches_Chapter : subject
    batches_Syllabus o|--o{ batches_Chapter : syllabus
    batches_SyllabusModule o|--o{ batches_Chapter : module
    batches_Chapter }o--o{ auth_user_User : faculties
    auth_user_Organization o|--o{ batches_Classroom : organization
    auth_user_Organization o|--o{ batches_Course : organization
    auth_user_Organization o|--o{ batches_CourseLevel : organization
    batches_Course ||--o{ batches_CourseLevel : course
    auth_user_Organization o|--o{ batches_Subject : organization
    batches_CourseLevel o|--o{ batches_Subject : level
    batches_Syllabus o|--o{ batches_Subject : syllabus
    batches_SyllabusModule o|--o{ batches_Subject : module
    auth_user_Organization o|--o{ batches_Syllabus : organization
    batches_CourseLevel ||--o{ batches_Syllabus : level
    auth_user_Organization o|--o{ batches_SyllabusModule : organization
    batches_Syllabus ||--o{ batches_SyllabusModule : syllabus
    auth_user_Organization o|--o{ batches_TimetableSlot : organization
    batches_Batch ||--o{ batches_TimetableSlot : batch
    batches_Subject o|--o{ batches_TimetableSlot : subject
    faculty_FacultyProfile o|--o{ batches_TimetableSlot : faculty
    batches_Classroom o|--o{ batches_TimetableSlot : classroom
    exams_Exam o|--o{ batches_TimetableSlot : exam
    auth_user_User o|--o{ batches_TimetableSlot : created_by
    batches_TimetableSlot }o--o{ batches_Chapter : chapters
    batches_TimetableSlot }o--o{ auth_user_User : examiners
    batches_TimetableSlot }o--o{ auth_user_User : paper_checkers
    auth_user_Organization o|--o{ branch_Branch : organization
    chat_ChatRoom }o--o{ auth_user_User : participants
    chat_ChatRoom ||--o{ chat_Message : room
    auth_user_User ||--o{ chat_Message : sender
    chat_Message }o--o{ auth_user_User : targets
    chat_Message ||--o{ chat_MessageReadReceipt : message
    auth_user_User ||--o{ chat_MessageReadReceipt : user
    auth_user_User o|--o{ chat_WhatsAppMessage : user
    exams_Exam ||--o{ exams_AnswerKeyDistributionLog : exam
    auth_user_User o|--o{ exams_AnswerKeyDistributionLog : sent_to
    results_MarkSheet ||--o{ exams_CheckerToken : marksheet
    exams_Question ||--o{ exams_Choice : question
    branch_Branch ||--o{ exams_Exam : branch
    batches_Batch o|--o{ exams_Exam : batch
    batches_Subject o|--o{ exams_Exam : subject
    faculty_FacultyProfile o|--o{ exams_Exam : faculty
    auth_user_User o|--o{ exams_Exam : created_by
    exams_Exam }o--o{ exams_SubjectPaper : selected_papers
    exams_Exam }o--o{ auth_user_User : paper_checkers
    exams_Exam }o--o{ auth_user_User : supervisors
    exams_Exam ||--o{ exams_ExamSession : exam
    students_Student ||--o{ exams_ExamSession : student
    exams_SubjectPaper o|--o{ exams_ExamSession : assigned_paper
    exams_Exam ||--o{ exams_MalpracticeReport : exam
    students_Student ||--o{ exams_MalpracticeReport : student
    auth_user_User o|--o{ exams_MalpracticeReport : reported_by
    exams_Exam o|--o{ exams_Question : exam
    batches_Subject o|--o{ exams_Question : subject
    exams_ExamSession ||--o{ exams_ScreenEvent : session
    exams_Exam ||--o{ exams_SeatArrangement : exam
    students_Student ||--o{ exams_SeatArrangement : student
    auth_user_User o|--o{ exams_SeatArrangement : assigned_by
    exams_ExamSession ||--o{ exams_StudentAnswer : session
    exams_Question ||--o{ exams_StudentAnswer : question
    exams_Choice o|--o{ exams_StudentAnswer : selected_choice
    batches_Subject ||--o{ exams_SubjectPaper : subject
    exams_Exam ||--o{ exams_SupervisorDutyLog : exam
    auth_user_User ||--o{ exams_SupervisorDutyLog : supervisor
    auth_user_User ||--o{ faculty_FacultyProfile : user
    branch_Branch ||--o{ faculty_FacultyProfile : branch
    faculty_FacultyProfile }o--o{ batches_CourseLevel : levels
    faculty_FacultyProfile ||--o{ faculty_FacultyQRScanLog : faculty
    branch_Branch ||--o{ faculty_FacultyQRScanLog : branch
    faculty_FacultyProfile ||--o{ faculty_SessionReport : faculty
    branch_Branch ||--o{ faculty_SessionReport : branch
    batches_Batch ||--o{ faculty_SessionReport : batch
    batches_Subject ||--o{ faculty_SessionReport : subject
    batches_Subject o|--o{ faculty_SessionReport : timetable_slot
    faculty_SessionReport }o--o{ batches_Chapter : chapters
    faculty_FacultyProfile ||--o{ faculty_SubjectHourlyRate : faculty
    batches_Subject ||--o{ faculty_SubjectHourlyRate : subject
    auth_user_User o|--o{ faculty_SubjectHourlyRate : created_by
    batches_Course o|--o{ fees_FeeStructure : course
    batches_Batch o|--o{ fees_FeeStructure : batch
    batches_CourseLevel o|--o{ fees_FeeStructure : level
    batches_Syllabus o|--o{ fees_FeeStructure : syllabus
    auth_user_User o|--o{ fees_FeeStructure : created_by
    fees_InstallmentPlan ||--o{ fees_InstallmentItem : plan
    fees_StudentFee ||--o{ fees_InstallmentPlan : student_fee
    auth_user_User o|--o{ fees_InstallmentPlan : created_by
    auth_user_User o|--o{ fees_InstallmentPlan : approved_by
    students_Student o|--o{ fees_Payment : student
    onboarding_Admission o|--o{ fees_Payment : admission
    fees_StudentFee o|--o{ fees_Payment : student_fee
    fees_InstallmentItem o|--o{ fees_Payment : installment_item
    auth_user_User o|--o{ fees_Payment : recorded_by
    auth_user_User o|--o{ fees_Payment : verified_by
    fees_Payment ||--o{ fees_Refund : payment
    auth_user_User o|--o{ fees_Refund : processed_by
    students_Student ||--o{ fees_StudentFee : student
    fees_FeeStructure ||--o{ fees_StudentFee : fee_structure
    inventory_ItemCategory ||--o{ inventory_Item : category
    inventory_Item ||--o{ inventory_ItemAllocation : item
    students_StudentProfile o|--o{ inventory_ItemAllocation : student
    faculty_FacultyProfile o|--o{ inventory_ItemAllocation : faculty
    auth_user_User o|--o{ inventory_ItemAllocation : sales_user
    auth_user_User o|--o{ inventory_ItemAllocation : issued_by
    branch_Branch ||--o{ inventory_ItemCategory : branch
    inventory_Item ||--o{ inventory_StockTransaction : item
    auth_user_User o|--o{ inventory_StockTransaction : created_by
    branch_Branch o|--o{ leads_Lead : branch
    auth_user_User o|--o{ leads_Lead : updated_by
    auth_user_User o|--o{ leads_Lead : assigned_to
    leads_Lead ||--o{ leads_LeadAssignmentLog : lead
    auth_user_User o|--o{ leads_LeadAssignmentLog : assigned_from
    auth_user_User o|--o{ leads_LeadAssignmentLog : assigned_to
    auth_user_User o|--o{ leads_LeadAssignmentLog : changed_by
    leads_Lead ||--o{ leads_LeadStage : lead
    auth_user_User o|--o{ leads_LeadStage : changed_by
    leads_Lead ||--o{ leads_LeadTransferRequest : lead
    auth_user_User ||--o{ leads_LeadTransferRequest : requested_by
    auth_user_User o|--o{ leads_LeadTransferRequest : reviewed_by
    auth_user_User o|--o{ leads_LeadTransferRequest : assigned_to
    leads_SalesDailyActivity ||--o{ leads_OdometerReading : activity
    auth_user_User ||--o{ leads_OdometerReading : user
    auth_user_User o|--o{ leads_OdometerReading : approved_by
    auth_user_User o|--o{ leads_OdometerReading : rejected_by
    payroll_PayrollRun o|--o{ leads_OdometerReading : payroll_run
    payroll_PaySlip o|--o{ leads_OdometerReading : payslip
    leads_SalesDailyActivity ||--o{ leads_SalesActivityPhoto : activity
    auth_user_User ||--o{ leads_SalesAttendanceApproval : user
    leads_SalesDailyActivity ||--o{ leads_SalesAttendanceApproval : activity
    leads_SalesActivityPhoto ||--o{ leads_SalesAttendanceApproval : photo
    auth_user_User o|--o{ leads_SalesAttendanceApproval : cmo_approved_by
    auth_user_User o|--o{ leads_SalesAttendanceApproval : approved_by
    auth_user_User o|--o{ leads_SalesAttendanceApproval : rejected_by
    attendance_EmployeeAttendanceRecord o|--o{ leads_SalesAttendanceApproval : attendance_record
    leads_SalesDailyPlan o|--o{ leads_SalesDailyActivity : plan
    auth_user_User ||--o{ leads_SalesDailyActivity : user
    leads_SalesDailyActivity }o--o{ inventory_ItemAllocation : inventory_allocations
    leads_SalesDailyActivity ||--o{ leads_SalesDailyActivityTiming : activity
    auth_user_User ||--o{ leads_SalesDailyPlan : user
    leads_SalesDailyPlan ||--o{ leads_SalesPlanReminder : plan
    auth_user_User ||--o{ leave_LateEntryRecord : user
    branch_Branch ||--o{ leave_LateEntryRecord : branch
    auth_user_User o|--o{ leave_LateEntryRecord : recorded_by
    auth_user_User ||--o{ leave_LeaveApplication : applied_by
    branch_Branch o|--o{ leave_LeaveApplication : branch
    auth_user_User o|--o{ leave_LeaveApplication : first_approver
    auth_user_User o|--o{ leave_LeaveApplication : second_approver
    auth_user_User o|--o{ leave_LeaveApplication : reviewed_by
    auth_user_User ||--o{ leave_LeaveBalance : user
    branch_Branch ||--o{ leave_LeavePolicy : branch
    branch_Branch o|--o{ leave_PublicHoliday : branch
    auth_user_Organization o|--o{ leave_PublicHoliday : organization
    auth_user_User o|--o{ leave_PublicHoliday : created_by
    students_Student ||--o{ leave_StudentLeaveApplication : student
    auth_user_User o|--o{ leave_StudentLeaveApplication : received_by
    auth_user_User o|--o{ leave_StudentLeaveApplication : reviewed_by
    leads_Lead o|--o{ onboarding_Admission : lead
    branch_Branch o|--o{ onboarding_Admission : branch
    auth_user_User o|--o{ onboarding_Admission : assigned_counsellor
    fees_FeeStructure o|--o{ onboarding_Admission : fee_structure
    batches_Batch o|--o{ onboarding_Admission : combo_future_batch
    fees_BankAccount o|--o{ onboarding_Admission : bank_account
    onboarding_Admission ||--o{ onboarding_AdmissionStatusHistory : admission
    auth_user_User o|--o{ onboarding_AdmissionStatusHistory : changed_by
    faculty_FacultyProfile ||--o{ payroll_ExtraHoursApproval : faculty
    batches_Chapter ||--o{ payroll_ExtraHoursApproval : chapter
    auth_user_User o|--o{ payroll_ExtraHoursApproval : approved_by
    branch_Branch ||--o{ payroll_LateEntryPolicy : branch
    auth_user_User o|--o{ payroll_LateEntryPolicy : created_by
    payroll_PayrollRun ||--o{ payroll_PaySlip : payroll_run
    faculty_FacultyProfile o|--o{ payroll_PaySlip : faculty
    auth_user_User o|--o{ payroll_PaySlip : user
    branch_Branch ||--o{ payroll_PayrollRun : branch
    auth_user_User o|--o{ payroll_PayrollRun : generated_by
    auth_user_User o|--o{ payroll_PayrollRun : approved_by
    payroll_PaySlip ||--o{ payroll_SessionLatePenaltyLog : payslip
    faculty_SessionReport ||--o{ payroll_SessionLatePenaltyLog : session_report
    auth_user_User ||--o{ reimbursements_Reimbursement : user
    branch_Branch o|--o{ reimbursements_Reimbursement : branch
    auth_user_User o|--o{ reimbursements_Reimbursement : accountant_approved_by
    auth_user_User o|--o{ reimbursements_Reimbursement : approved_by
    auth_user_User o|--o{ reimbursements_Reimbursement : rejected_by
    payroll_PayrollRun o|--o{ reimbursements_Reimbursement : payroll_run
    payroll_PaySlip o|--o{ reimbursements_Reimbursement : payslip
    results_MarkSheet ||--o{ results_CheckerQuery : marksheet
    auth_user_User ||--o{ results_CheckerQuery : raised_by
    auth_user_User o|--o{ results_CheckerQuery : resolved_by
    exams_Exam ||--o{ results_MarkSheet : exam
    students_Student ||--o{ results_MarkSheet : student
    auth_user_User o|--o{ results_MarkSheet : paper_checker
    exams_Exam ||--o{ results_PublishedResult : exam
    students_Student ||--o{ results_PublishedResult : student
    auth_user_User o|--o{ results_PublishedResult : published_by
    results_MarkSheet ||--o{ results_RecheckRequest : marksheet
    students_Student ||--o{ results_RecheckRequest : requested_by
    auth_user_User o|--o{ results_RecheckRequest : reviewed_by
    auth_user_User o|--o{ results_RecheckRequest : new_checker
    results_MarkSheet ||--o{ results_SubmissionReminderLog : marksheet
    batches_Course o|--o{ schofee_finance_CourseMapping : local_course
    onboarding_Admission ||--o{ schofee_finance_FinanceApplication : admission
    schofee_finance_FinanceApplication ||--o{ schofee_finance_FinanceDocument : finance_application
    schofee_finance_FinanceApplication ||--o{ schofee_finance_FinanceParticipant : finance_application
    students_Student ||--o{ students_BatchHistory : student
    auth_user_User o|--o{ students_BatchHistory : changed_by
    students_Student ||--o{ students_CourseUpgrade : student
    batches_Batch o|--o{ students_CourseUpgrade : new_batch
    fees_StudentFee o|--o{ students_CourseUpgrade : student_fee
    auth_user_User o|--o{ students_CourseUpgrade : initiated_by
    auth_user_User o|--o{ students_CourseUpgrade : completed_by
    students_Student ||--o{ students_DigitalIDCard : student
    students_Student ||--o{ students_InventoryIssue : student
    auth_user_User o|--o{ students_InventoryIssue : issued_by
    students_Student ||--o{ students_ParentLink : student
    auth_user_User ||--o{ students_ParentLink : parent
    onboarding_Admission ||--o{ students_Student : admission
    auth_user_User ||--o{ students_Student : user
    branch_Branch o|--o{ students_Student : branch
    batches_Batch o|--o{ students_Student : batch
    auth_user_User o|--o{ students_Student : assigned_counsellor
    students_Student ||--|| students_StudentProfile : proxy_model_alias
    students_Student ||--o{ students_StudentStatusHistory : student
    auth_user_User o|--o{ students_StudentStatusHistory : changed_by
    auth_user_Organization o|--o{ support_SupportQuery : organization
    auth_user_User ||--o{ support_SupportQuery : user
    auth_user_User o|--o{ support_SupportQuery : assigned_to
    support_SupportQuery ||--o{ support_SupportQueryMessage : query
    auth_user_User ||--o{ support_SupportQueryMessage : sender
```

Coverage: 105 models across 24 registered apps; 274 relationships; 1 proxy model. Framework-owned and third-party package models are included when registered in this project. For a more readable domain-focused view, see [domain-grouped model relationships](./model_relationships.md).
