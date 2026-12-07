# Model Relationship Diagrams

For one consolidated ER diagram containing **all registered models and fields**, see [Complete Application ER Diagram](./model_schema_full.md). The diagrams below group primary relationships by domain for easier reading. A line from `A` to `B` means a database relationship, not necessarily an API permission or an automatic workflow transition. Nullable and optional foreign keys are shown as optional where relevant.

## 1. Organization, users and branch access

```mermaid
erDiagram
    Organization o|--o{ User : organization
    Organization o|--o{ Branch : organization
    Branch o|--o{ User : primary_branch
    User }o--o{ Branch : additional_branches
    User }o--o{ User : linked_students
    User ||--o{ EmailOTP : user
    User ||--o{ PasswordSetToken : user
    User ||--o{ NotificationHistory : notifications
    Organization o|--o{ AuditLog : organization
    User o|--o{ AuditLog : actor
```

`User.linked_students` is a directional self many-to-many relation intended for parent-to-student access. `User.branch` is the primary branch; `User.branches` is the additional multi-branch relation.

## 2. CRM, sales activity, admission and student identity

```mermaid
erDiagram
    Branch o|--o{ Lead : branch
    User o|--o{ Lead : assigned_to
    Lead ||--o{ LeadAssignmentLog : assignment_history
    Lead ||--o{ LeadStage : stage_history
    Lead ||--o{ LeadTransferRequest : transfer_requests
    Lead o|--o| Admission : converted_admission
    Branch o|--o{ Admission : branch
    User o|--o{ Admission : assigned_counsellor
    Admission ||--o{ AdmissionStatusHistory : status_history
    BankAccount o|--o{ Admission : bank_account
    Admission ||--o| Student : student_profile
    User ||--o{ Student : login_user
    Branch o|--o{ Student : branch
    Student ||--o{ ParentLink : parent_links
    User ||--o{ ParentLink : parent
    Student ||--o| DigitalIDCard : id_card
    Student ||--o{ BatchHistory : batch_history
    Student ||--o{ StudentStatusHistory : status_history
    Student ||--o{ CourseUpgrade : course_upgrades
```

The Lead-to-Admission relation is optional: admissions may be created without a linked lead. Student is one-to-one with its originating Admission; the Student login User is a separate foreign key. `ParentLink` and `User.linked_students` are separate ways the code represents student/parent relationships.

## 3. Courses, batches, timetables and faculty

```mermaid
erDiagram
    Organization o|--o{ Course : organization
    Course ||--o{ CourseLevel : levels
    CourseLevel ||--o{ Syllabus : syllabuses
    Syllabus ||--o{ SyllabusModule : modules
    CourseLevel o|--o{ Subject : level
    Syllabus o|--o{ Subject : syllabus
    SyllabusModule o|--o{ Subject : module
    Subject o|--o{ Chapter : subject_chapters
    Syllabus o|--o{ Chapter : direct_chapters
    SyllabusModule o|--o{ Chapter : module_chapters
    Course ||--o{ Batch : batches
    Branch o|--o{ Batch : branch
    Syllabus o|--o{ Batch : syllabus
    FeeStructure o|--o{ Batch : fee_structure
    Batch o|--o{ Student : current_batch
    Batch ||--o{ BatchStudent : enrollments
    Student ||--o{ BatchStudent : enrollments
    Batch ||--o{ BatchFaculty : assignments
    FacultyProfile ||--o{ BatchFaculty : assignments
    Subject o|--o{ BatchFaculty : assigned_subject
    Batch ||--o{ TimetableSlot : timetable
    Subject o|--o{ TimetableSlot : subject
    FacultyProfile o|--o{ TimetableSlot : faculty
    Classroom o|--o{ TimetableSlot : classroom
    TimetableSlot }o--o{ Chapter : covered_chapters
    TimetableSlot o|--o| Exam : scheduled_exam
    User ||--o| FacultyProfile : login_user
    Branch ||--o{ FacultyProfile : branch
    FacultyProfile ||--o{ SubjectHourlyRate : rates
    Subject ||--o{ SubjectHourlyRate : rates
    FacultyProfile ||--o{ SessionReport : reports
    Batch ||--o{ SessionReport : reports
    Subject ||--o{ SessionReport : subject
    SessionReport }o--o{ Chapter : covered_chapters
    Batch o|--o{ CourseUpgrade : new_batch
    StudentFee o|--o{ CourseUpgrade : upgrade_fee
```

`Student` also has a direct current-batch foreign key in addition to the `BatchStudent` enrollment model. `SessionReport.timetable_slot` is currently a foreign key to `batches.Subject` (not to `TimetableSlot`); the diagram therefore shows the model's actual Subject relation and does not draw a timetable-slot relation for that field.

## 4. Fees, installments and payment records

```mermaid
erDiagram
    Course o|--o{ FeeStructure : course
    CourseLevel o|--o{ FeeStructure : level
    Batch o|--o{ FeeStructure : batch
    Syllabus o|--o{ FeeStructure : syllabus
    Student ||--o{ StudentFee : fees
    FeeStructure ||--o{ StudentFee : assigned_structure
    StudentFee ||--o{ InstallmentPlan : plans
    InstallmentPlan ||--o{ InstallmentItem : installments
    StudentFee ||--o{ Payment : payments
    Admission o|--o{ Payment : admission_payment
    InstallmentItem o|--o{ Payment : installment_payment
    User o|--o{ Payment : recorded_by
    User o|--o{ Payment : verified_by
    Payment ||--o{ Refund : refunds
```

The fee models include manual payment evidence and payment-provider data. A successful provider callback or manual proof is not, by itself, a universal approval: payment verification and admission approval checks remain in the relevant views.

## 5. Attendance, leave and student requests

```mermaid
erDiagram
    Student ||--o{ AttendanceRecord : attendance
    Batch ||--o{ AttendanceRecord : attendance
    Branch o|--o{ AttendanceRecord : branch
    TimetableSlot o|--o{ AttendanceRecord : timetable_slot
    Student ||--o{ QRScanLog : scans
    Branch o|--o{ QRScanLog : branch
    TimetableSlot o|--o{ QRScanLog : timetable_slot
    Student ||--o{ AlertLog : alerts
    Student ||--o{ ViolationRecord : violations
    User ||--o{ EmployeeAttendanceRecord : employee_attendance
    Branch o|--o{ EmployeeAttendanceRecord : branch
    TimetableSlot o|--o{ EmployeeAttendanceRecord : timetable_slot
    Organization o|--o{ PublicHoliday : organization
    Branch o|--o{ PublicHoliday : branch
    Branch ||--o{ LeavePolicy : policies
    User ||--o{ LeaveBalance : balances
    User ||--o{ LeaveApplication : applications
    Branch o|--o{ LeaveApplication : branch
    User o|--o{ LeaveApplication : first_approver
    User o|--o{ LeaveApplication : second_approver
    User ||--o{ LateEntryRecord : late_entries
    Student ||--o{ StudentLeaveApplication : student_requests
    User o|--o{ StudentLeaveApplication : parent_review
    User o|--o{ StudentLeaveApplication : admin_review
```

Employee attendance, student attendance and student leave are separate model flows. `EmployeeAttendanceRecord` currently has no uniqueness constraint on `(user, date)`.

## 6. Exams, submissions, checking and published results

```mermaid
erDiagram
    Branch ||--o{ Exam : exams
    Batch o|--o{ Exam : batch
    Subject o|--o{ Exam : subject
    FacultyProfile o|--o{ Exam : assigned_faculty
    Exam }o--o{ SubjectPaper : selected_papers
    Exam }o--o{ User : paper_checkers
    Exam }o--o{ User : supervisors
    Subject ||--o{ SubjectPaper : papers
    Exam o|--o{ Question : exam_questions
    Subject o|--o{ Question : question_bank
    Question ||--o{ Choice : choices
    Exam ||--o{ ExamSession : sessions
    Student ||--o{ ExamSession : sessions
    SubjectPaper o|--o{ ExamSession : assigned_paper
    ExamSession ||--o{ StudentAnswer : answers
    Question ||--o{ StudentAnswer : responses
    Choice o|--o{ StudentAnswer : selected_choice
    Exam ||--o{ SeatArrangement : seating
    Student ||--o{ SeatArrangement : seat
    Exam ||--o{ MalpracticeReport : incidents
    Student ||--o{ MalpracticeReport : incidents
    ExamSession ||--o{ ScreenEvent : screen_events
    Exam ||--o{ MarkSheet : marksheets
    Student ||--o{ MarkSheet : marksheets
    User o|--o{ MarkSheet : paper_checker
    MarkSheet ||--o{ RecheckRequest : rechecks
    Student ||--o{ RecheckRequest : requested_by
    Exam ||--o{ PublishedResult : published_results
    Student ||--o{ PublishedResult : published_results
    MarkSheet o|--o{ PublishedResult : source_marksheet
    MarkSheet ||--o{ CheckerQuery : checker_queries
```

## 7. Payroll, leave penalties, extra hours and reimbursements

```mermaid
erDiagram
    Branch ||--o{ PayrollRun : runs
    User o|--o{ PayrollRun : generated_by
    User o|--o{ PayrollRun : approved_by
    PayrollRun ||--o{ PaySlip : payslips
    User o|--o{ PaySlip : employee
    FacultyProfile o|--o{ PaySlip : faculty
    PaySlip ||--o{ SessionLatePenaltyLog : penalties
    FacultyProfile ||--o{ ExtraHoursApproval : extra_hours
    Chapter ||--o{ ExtraHoursApproval : chapter
    SessionReport ||--o{ SessionLatePenaltyLog : session_report
    User ||--o{ Reimbursement : claimant
    Branch o|--o{ Reimbursement : branch
    PayrollRun o|--o{ Reimbursement : payroll_run
    PaySlip o|--o{ Reimbursement : payslip
    User o|--o{ Reimbursement : reviewer
    SalesDailyPlan ||--o{ SalesDailyActivity : activities
    User ||--o{ SalesDailyPlan : owner
    SalesDailyActivity ||--o{ SalesActivityPhoto : photos
    SalesDailyActivity ||--o{ OdometerReading : readings
    SalesDailyActivity ||--o| SalesAttendanceApproval : attendance_review
    PayrollRun o|--o{ OdometerReading : payroll_link
    PaySlip o|--o{ OdometerReading : payslip_link
```

Some payroll source records are separate models and are not represented by a single direct foreign key from every attendance/leave record to a payslip. This diagram shows explicit database relations only.

## 8. Inventory, support, chat, finance integration and scheduled work

```mermaid
erDiagram
    Branch ||--o{ ItemCategory : categories
    ItemCategory ||--o{ Item : items
    Item ||--o{ StockTransaction : transactions
    Item ||--o{ ItemAllocation : allocations
    Student o|--o{ ItemAllocation : student_allocations
    FacultyProfile o|--o{ ItemAllocation : faculty_allocations
    User o|--o{ ItemAllocation : sales_allocations
    User o|--o{ StockTransaction : created_by
    Student o|--o{ InventoryIssue : issues
    SupportQuery ||--o{ SupportQueryMessage : messages
    Organization o|--o{ SupportQuery : organization
    User o|--o{ SupportQuery : requester
    User o|--o{ SupportQuery : assigned_to
    User }o--o{ ChatRoom : participants
    Batch o|--o| ChatRoom : batch_room
    ChatRoom ||--o{ Message : messages
    User ||--o{ Message : sender
    Message ||--o{ MessageReadReceipt : read_receipts
    User ||--o{ MessageReadReceipt : reader
    Admission ||--o{ FinanceApplication : finance_applications
    FinanceApplication ||--o{ FinanceParticipant : participants
    FinanceApplication ||--o{ FinanceDocument : documents
    Course o|--o{ CourseMapping : local_course
    User o|--o{ AuditLog : actor
```

`ScheduledTask` is a self-contained scheduler record with no foreign-key relationship to a business model. `WhatsAppMessage`, provider/webhook records and several workflow/audit logs are likewise omitted where they do not represent a core entity link in the diagrams above.

## Sources

- [`auth_user/models.py`](../../auth_user/models.py)
- [`branch/models.py`](../../branch/models.py)
- [`leads/models.py`](../../leads/models.py)
- [`onboarding/models.py`](../../onboarding/models.py)
- [`students/models.py`](../../students/models.py)
- [`batches/models.py`](../../batches/models.py)
- [`fees/models.py`](../../fees/models.py)
- [`attendance/models.py`](../../attendance/models.py)
- [`leave/models.py`](../../leave/models.py)
- [`exams/models.py`](../../exams/models.py)
- [`results/models.py`](../../results/models.py)
- [`faculty/models.py`](../../faculty/models.py)
- [`payroll/models.py`](../../payroll/models.py)
- [`reimbursements/models.py`](../../reimbursements/models.py)
- [`inventory/models.py`](../../inventory/models.py)
- [`support/models.py`](../../support/models.py)
- [`chat/models.py`](../../chat/models.py)
- [`schofee_finance/models.py`](../../schofee_finance/models.py)
