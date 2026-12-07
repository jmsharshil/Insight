# Insight ERP — Workflow and Model Relationship Diagrams

This is a code-oriented overview of the workflows and Django model relationships in the current repository. It complements the module API guides; it does not replace endpoint-level authorization or validation.

> **Reading the diagrams:** `A --> B` means a workflow or model relationship, not necessarily a database foreign key. Model diagrams show only the central links; fields, history, and optional relationships are noted below. Mermaid diagrams render in GitHub and most Markdown viewers that support Mermaid.

## 1. Full end-to-end workflow

```mermaid
flowchart TD
    SETUP["Organization and branch configured"] --> USERS["Users created, roles and branch access assigned"]
    USERS --> RBAC["User authenticates; role/module and endpoint checks apply"]
    SETUP --> ACADEMIC_SETUP["Courses, levels, syllabus, subjects, batches and timetable configured"]
    SETUP --> FEE_SETUP["Fee structures, payment accounts and policies configured"]
    SETUP --> STAFF_SETUP["Faculty/staff profiles, shifts and branch policies configured"]

    RBAC --> INQUIRY["Inquiry captured as Lead"]
    INQUIRY --> QUALIFY["Lead assigned; calls, follow-ups, visit and stage history updated"]
    QUALIFY -->|Lost / not proceeding| LEAD_CLOSED["Lead closed as lost"]
    QUALIFY -->|Interested / converted| ADMISSION["Admission record created; optional Lead link retained"]
    ADMISSION --> FORM["Applicant completes personal, education and contact details"]
    FORM --> DOCS["Documents collected and validated"]
    DOCS --> PAYMENT_SETUP["Fee structure and payment method selected; bank/payment link set up"]
    PAYMENT_SETUP --> PAYMENT["Payment made online or proof submitted"]
    PAYMENT --> PAYMENT_CHECK{"Payment verification"}
    PAYMENT_CHECK -->|Rejected / needs correction| PAYMENT_FIX["Applicant or staff corrects evidence / payment"]
    PAYMENT_FIX --> PAYMENT
    PAYMENT_CHECK -->|Accountant Level 1| ADMISSION_APPROVED["Admission set to approved"]
    PAYMENT_CHECK -->|Super admin final approval / eligible online flow| ENROLLED["Admission enrolled"]
    ADMISSION_APPROVED -->|Super admin final approval| ENROLLED
    PAYMENT_CHECK -->|Rejected| ADMISSION_REJECTED["Admission rejected"]

    ENROLLED --> ACCOUNT["Student login and parent link/accounts created or updated"]
    ACCOUNT --> PROFILE["Student profile and admission number created"]
    PROFILE --> STUDENT_FEE["Student fee and installment plan created/synchronized"]
    PROFILE --> BATCH_ASSIGN["Student assigned to active batch"]
    FEE_SETUP --> STUDENT_FEE
    ACADEMIC_SETUP --> BATCH_ASSIGN
    BATCH_ASSIGN --> CLASS["Timetabled classes delivered by assigned faculty"]
    CLASS --> SESSION_REPORT["Faculty records session, topics and chapters covered"]
    CLASS --> STUDENT_ATT["Student attendance recorded manually or by QR"]
    STUDENT_ATT --> FEE_GATE{"Overdue fee / attendance checks pass?"}
    STUDENT_FEE --> FEE_GATE
    FEE_GATE -->|No| ATT_BLOCK["QR attendance blocked or action required"]
    FEE_GATE -->|Yes| CLASS_PROGRESS["Attendance and academic progress continue"]
    CLASS_PROGRESS --> EXAM["Exam scheduled from academic plan"]
    EXAM --> EXAM_SESSION["Student sits exam; online/offline evidence recorded"]
    EXAM_SESSION --> MARKING["Paper checker / auto-marking produces marks"]
    MARKING --> QUERY_CHECK{"Checker query or recheck?"}
    QUERY_CHECK -->|Yes| QUERY_RESOLVE["Authorized admin resolves query / recheck"]
    QUERY_RESOLVE --> MARKING
    QUERY_CHECK -->|No| RESULT["Result published instantly or by authorized user"]
    RESULT --> STUDENT_VIEW["Student / parent views published result"]

    STAFF_SETUP --> STAFF_DAILY["Employee or faculty workday"]
    STAFF_DAILY --> STAFF_ATT["Employee check-in/out, faculty scans and session reports"]
    STAFF_DAILY --> LEAVE_REQ["Leave request, if required"]
    LEAVE_REQ --> LEAVE_REVIEW["Configured approver(s) review; approved leave updates balance"]
    STAFF_ATT --> PAY_INPUTS["Attendance, leave, sessions, extra hours and eligible work items"]
    LEAVE_REVIEW --> PAY_INPUTS
    QUALIFY --> SALES_PLAN["Sales staff plan daily visits and submit activity evidence"]
    SALES_PLAN --> ODOMETER["Travel distance submitted and approved"]
    PAY_INPUTS --> PAYROLL_DRAFT["Accountant generates monthly PayrollRun and PaySlips"]
    ODOMETER --> PAYROLL_DRAFT
    CLAIM["Staff submits expense reimbursement with proof"] --> CLAIM_REVIEW["Accountant / super admin reviews"]
    CLAIM_REVIEW -->|Approved| PAYROLL_DRAFT
    CLAIM_REVIEW -->|Rejected| CLAIM_CLOSED["Claim rejected with reason"]
    PAYROLL_DRAFT --> PAYROLL_REVIEW["Payroll reviewed and adjusted"]
    PAYROLL_REVIEW --> PAYROLL_APPROVE["Branch manager / super admin approves"]
    PAYROLL_APPROVE --> PAYROLL_DISBURSE["Accountant / super admin disburses"]
    PAYROLL_DISBURSE --> PAYROLL_FINAL["Payslips finalized; reimbursements/travel marked paid"]

    ADMISSION -->|Finance option| LOAN["Optional SchoFee loan application"]
    LOAN -->|Participants verified| ENROLLED
    PROFILE --> INVENTORY["Books / uniforms / items allocated or returned"]
    USERS --> SUPPORT["Support request, chat, notifications and audit trail available throughout"]
```

### Main applications

| Area | Django apps / key models |
|---|---|
| Identity and organization | `auth_user.Organization`, `auth_user.User`, `branch.Branch` |
| CRM and sales | `leads.Lead`, `LeadStage`, `LeadAssignmentLog`, `SalesDailyPlan`, `SalesDailyActivity`, `OdometerReading` |
| Admissions and students | `onboarding.Admission`, `AdmissionStatusHistory`, `students.Student`, `ParentLink`, `DigitalIDCard`, `BatchHistory` |
| Academic operations | `batches.Course`, `CourseLevel`, `Syllabus`, `SyllabusModule`, `Subject`, `Chapter`, `Batch`, `TimetableSlot`, `faculty.FacultyProfile`, `SessionReport` |
| Fees | `fees.FeeStructure`, `StudentFee`, `InstallmentPlan`, `InstallmentItem`, `Payment`, `Refund`, `BankAccount` |
| Attendance and leave | `attendance.AttendanceRecord`, `EmployeeAttendanceRecord`, `leave.LeaveApplication`, `LeaveBalance`, `PublicHoliday` |
| Exams and results | `exams.Exam`, `ExamSession`, `MarkSheet`, `results.PublishedResult`, `RecheckRequest`, `CheckerQuery` |
| Staff compensation | `payroll.PayrollRun`, `PaySlip`, `LateEntryPolicy`, `ExtraHoursApproval`, `reimbursements.Reimbursement` |
| Education-finance integration | `schofee_finance.FinanceApplication`, `FinanceParticipant`, `FinanceDocument`, `CourseMapping` |
| Operational support | `inventory.Item`, `StockTransaction`, `ItemAllocation`, `support.SupportQuery`, chat and audit-log models |

## 2. Role-wise workflow

### How roles are applied

- `User.role` is the primary role. `additional_roles` may add role module grants; `accessible_modules`, when explicitly set, is also relevant to module access.
- The default module grants are defined in [`auth_user/permissions.py`](../auth_user/permissions.py). Those grants are **not a promise that every endpoint/action is available** to every role in that module: many views apply narrower role checks.
- Users can be scoped to an organization and a primary branch, with additional branches available through `User.branches`. Data visibility and action permissions can also depend on branch.
- The role groups below summarize common handoffs. Exact action authorization should be checked in the relevant view, not inferred from a job title.

| Role / role group | Typical work in the implemented workflows |
|---|---|
| `super_admin` | Organization-wide administration; final admission enrollment; payroll approval/disbursement; fee/payment oversight; final leave approval; reimbursement approval; broad module access and audit visibility. |
| `branch_manager` | Branch operations across students, batches, attendance, fees, exams, faculty, leave, payroll review, and reimbursements access. Payroll run view/approval; leave approvals per the configured flow; branch-scoped oversight. |
| `admin_senior_executive`, `admin_executive`, `front_desk` | Administrative and student-facing operations, attendance, timetable/batch work, and assigned module tasks. `admin_senior_executive` is an explicit leave/admin reviewer in applicable views and supports recheck/result administration. |
| `counsellor`, `tele_caller`, `senior_tele_caller` | Lead follow-up and CRM work; counselling staff can be assigned admissions and students. Sales and admission access depends on view-level checks and branch/assignment scope. |
| `sales_executive`, `sales_senior_executive`, `associate_bdm`, `senior_bdm`, `deputy_bdm`, `cmo` | Sales/CRM work, daily plans and activities, attendance evidence and odometer submissions as enabled. The CMO has a specific first-stage leave approval role for the sales/counselling cohort. |
| `accountant` | Payment verification and fee operations; Level 1 admission-payment approval; payroll generation/view and disbursement; reimbursement review; fee-related accounting. |
| `head_coordinator` | Academic coordination and operational review; first-stage leave approver for many non-sales employees; module access includes courses, timetable, attendance, exams and results. |
| `faculty` | Assigned batches/timetable, teaching session reports, attendance, exams/results, leave, and self-service payroll/reimbursements as implemented. Faculty payroll is based on session/activity sources and faculty profile. |
| `exam_supervisor`, `paper_checker`, `printers` | Exam-day supervision, paper marking, and printing/inventory duties. Paper-checker compensation depends on submitted marksheets and unresolved queries/rechecks. |
| `student`, `parents` | Student/parent-facing timetable, attendance, fees, exams, chat, inventory, and student leave capabilities. Parent access can be linked to students. |
| `security`, `house_keeping` | Staff attendance and employee self-service such as leave/payroll modules where enabled. These roles have special payroll/leave rules and are not general student-facing operators. |

### Role-wise workflows

These are separate responsibility flows. A role's module grant does not itself authorize every step; endpoint role checks still apply.

#### CRM and admissions roles

```mermaid
flowchart LR
    subgraph INQUIRER["Prospect / applicant"]
        PROSPECT["Submit inquiry or admission details"]
        EVIDENCE["Upload documents and payment proof"]
    end
    subgraph SALES_ROLE["Tele-caller / sales executive / counsellor"]
        CREATE["Capture and qualify lead"]
        FOLLOW["Call, follow up, schedule visit and update stage"]
        ASSIGN["Work assigned leads / request transfer"]
    end
    subgraph LEADERSHIP["Senior sales / CMO / branch leadership"]
        REVIEWLEAD["Assign, reassign or review sales activity"]
        SALESATT["Review attendance / odometer submissions as permitted"]
        CMOATT["CMO first-stage sales attendance approval"]
    end
    subgraph FINANCE_ROLE["Accountant"]
        VERIFY["Verify eligible payment evidence (Level 1)"]
    end
    subgraph FINAL_ROLE["Super admin"]
        APPROVED_ADM["Admission marked approved after Level 1"]
        ENROLL["Final admission approval and enrollment"]
        OVERRIDE["Handle permitted exception / override"]
        FINALATT["Final sales attendance approval"]
    end
    CREATE --> FOLLOW --> ASSIGN
    REVIEWLEAD --> ASSIGN
    SALESATT --> CMOATT --> FINALATT
    SALESATT --> FINALATT
    SALESATT --> ODOMETER_REVIEW["Review odometer reading"]
    FOLLOW -->|interested / converted| PROSPECT
    PROSPECT --> EVIDENCE --> VERIFY
    VERIFY -->|Accountant Level 1| APPROVED_ADM --> ENROLL
    VERIFY -->|Super admin finalizes eligible case| ENROLL
    ENROLL -->|creates / synchronizes| STUDENT["Student profile, user(s), fee and batch follow-up"]
    OVERRIDE --> ENROLL
    FINALATT --> ATTENDANCE["EmployeeAttendanceRecord updated"]
    ODOMETER_REVIEW --> ODOMETER["Approved travel may feed payroll"]
```

#### Academic, faculty, exam and student roles

```mermaid
flowchart LR
    subgraph ADMIN_ROLE["Admin / head coordinator / branch manager"]
        SETUP["Create courses, syllabus, batches, timetables and exams"]
        REVIEW["Review academic operations, attendance exceptions and results"]
    end
    subgraph TEACHER_ROLE["Faculty"]
        TEACH["Teach assigned batch / subject"]
        REPORT["Submit session report and covered chapters"]
        ATTEND["Mark or support attendance where permitted"]
    end
    subgraph LEARNER_ROLE["Student / parent"]
        JOIN["View batch and timetable"]
        SCAN["Scan QR / participate in class"]
        EXAMTAKE["Sit assigned exam"]
        VIEWRESULT["View published result / request recheck"]
    end
    subgraph EXAM_ROLE["Exam supervisor / paper checker"]
        INVIGILATE["Supervise assigned exam"]
        MARK["Check assigned paper / submit marks"]
        QUERY["Raise checker query when blocked"]
    end
    SETUP --> TEACH --> REPORT
    SETUP --> ATTEND
    SETUP --> JOIN --> SCAN
    ATTEND --> REVIEW
    SCAN --> REVIEW
    SETUP --> EXAMTAKE --> INVIGILATE --> MARK
    MARK -->|query open| QUERY --> REVIEW
    MARK -->|complete| REVIEW --> VIEWRESULT
```

#### Employee, leave and finance roles

```mermaid
flowchart LR
    subgraph EMPLOYEE_ROLE["Employee / faculty / sales staff"]
        WORK["Record attendance, teaching or sales activity"]
        LEAVEFORM["Submit leave request"]
        EXPENSE["Submit expense claim with proof"]
        SELF["View own payslip / notifications"]
    end
    subgraph LEAVE_REVIEWERS["CMO / head coordinator / branch manager / super admin"]
        LEAVEREVIEW["Review assigned approval stage"]
    end
    subgraph PAYROLL_ACCOUNTING["Accountant"]
        GENERATE["Generate payroll and review payslips"]
        DISBURSE["Disburse approved payroll"]
        REIMBURSE["Review reimbursement claims"]
    end
    subgraph PAYROLL_APPROVERS["Branch manager / super admin"]
        PAYAPPROVE["Approve payroll run"]
    end
    WORK --> INPUTS["Attendance, leave, sessions, approved travel and eligible paper work"]
    LEAVEFORM --> LEAVEREVIEW -->|approved| INPUTS
    EXPENSE --> REIMBURSE -->|approved| INPUTS
    INPUTS --> GENERATE --> PAYAPPROVE --> DISBURSE --> SELF
```

## 3. End-to-end process workflows

### 3.1 Lead, sales activity, and admission

```mermaid
flowchart TD
    INQUIRY[Inquiry / lead captured] --> ASSIGN[Lead assigned manually]
    ASSIGN --> FOLLOWUP[Contact, follow-up, visit and stage updates]
    FOLLOWUP -->|not proceeding| LOST[Lead marked lost]
    FOLLOWUP -->|interested / converted| ADMISSION[Admission created and optionally linked to Lead]
    SALESPLAN[SalesDailyPlan] --> ACTIVITY[SalesDailyActivity]
    ACTIVITY --> PHOTOS[Visit evidence and odometer readings]
    PHOTOS --> SALESATT[Employee attendance evidence / check-in and check-out]
    ADMISSION --> FORM[Applicant completes form and documents]
    FORM --> BANK[Payment method / bank assignment / payment link]
    BANK --> PAYPROOF[Online confirmation or payment proof submitted]
    PAYPROOF --> VERIFY{Payment approval}
    VERIFY -->|Accountant verifies eligible offline payment| APPROVED[Admission status approved]
    VERIFY -->|Super admin finalizes eligible admission| ENROLLED[Admission status enrolled]
    APPROVED -->|Super admin final approval| ENROLLED
    ENROLLED --> ACCOUNT[Student and parent account(s)]
    ACCOUNT --> PROFILE[Student profile and admission number]
    PROFILE --> STUDENTFEE[StudentFee and installment plan]
    PROFILE --> BATCH[Batch assignment and student access]
    FORM --> HISTORY[AdmissionStatusHistory]
    PAYPROOF --> HISTORY
    VERIFY --> HISTORY
    ENROLLED --> HISTORY
```

**Role notes**

- Lead assignment is described in the `Lead` model as manual. `LeadAssignmentLog` records assignment changes; `LeadStage` records stage history.
- Admission final enrollment is explicitly restricted in the status-update view to `super_admin`/superuser. The payment-approval endpoint allows `accountant` and `super_admin`: accountant performs Level 1 verification; super admin can complete final enrollment and may skip Level 1 where allowed.
- The `Admission.status` choices currently are `form_pending`, `payment_pending`, `payment_submitted`, `approval_pending`, `approved`, `enrolled`, and `rejected`. The code does not define a separate `level1_approved` status.
- The status-history model records admission changes. Online payment handling uses Razorpay fields/webhook logic; offline paths require submitted proof for approval.

### 3.2 Student fee and payment lifecycle

```mermaid
flowchart TD
    STRUCT[FeeStructure] --> APPLY[StudentFee created / applied]
    ENROLL[Admission enrolled] --> APPLY
    APPLY --> PLAN[InstallmentPlan]
    PLAN --> ITEM[InstallmentItem schedule]
    PLAN -->|long plan / policy requires| REVIEW[Plan approval]
    REVIEW -->|approved| DUES[Installments become payable]
    ITEM --> PAYMENT[Payment recorded against admission/student/fee/installment]
    PAYMENT --> CHECK{Payment verified?}
    CHECK -->|no| WAIT[Pending or rejected; balances unchanged]
    CHECK -->|yes| RECALC[Recalculate StudentFee paid/due and installment state]
    RECALC --> PAID{Balance remaining?}
    PAID -->|yes| PARTIAL[Partial / remaining installments]
    PAID -->|no| COMPLETE[Fee paid / plan completed]
    PAYMENT --> REFUND[Optional Refund]
    REFUND --> RECALC
    RECALC --> ATTENDANCE[Attendance eligibility checks overdue installments]
```

**Role notes:** Accountants and authorized admin roles handle fee structure/payment review subject to view-level permissions. Students/parents can access supported fee views. Attendance checks can block student QR attendance when an installment is sufficiently overdue; see the fees utility and attendance QR path.

### 3.3 Academic setup, teaching, and attendance

```mermaid
flowchart LR
    COURSE[Course] --> LEVEL[CourseLevel]
    LEVEL --> SYLLABUS[Syllabus]
    SYLLABUS --> MODULE[SyllabusModule]
    MODULE --> SUBJECT[Subject]
    SUBJECT --> CHAPTER[Chapter]
    COURSE --> BATCH[Batch]
    BATCH --> BS[BatchStudent]
    BS --> STUDENT[Student]
    BATCH --> BF[BatchFaculty]
    BF --> FACULTY[FacultyProfile]
    BATCH --> SLOT[TimetableSlot]
    SLOT --> SESSION[Faculty SessionReport]
    SLOT --> ATT[AttendanceRecord]
    STUDENT --> ATT
    BRANCH[Branch] --> ATT
    STUDENT --> QR[DigitalIDCard / QR]
    QR --> SCAN[QR scan validation and QRScanLog]
    SCAN --> ATT
    EMP[User employee] --> EATT[EmployeeAttendanceRecord]
    BRANCH --> EATT
```

- Admin/academic coordinators configure courses, levels, syllabus, batches, faculty assignments, and timetable.
- Faculty delivers sessions, submits `SessionReport`, and marks or supports attendance where permitted.
- Students use attendance/QR pathways; branch, timetable, geofence, and fee eligibility checks may apply.
- `StudentProfile` referenced by some apps is a proxy for `Student`, not a separate student table.

### 3.4 Exam, marking, publication, and recheck

```mermaid
flowchart TD
    SLOT[TimetableSlot / academic plan] --> EXAM[Exam scheduled]
    EXAM --> CONFIG[Questions, papers, exam settings, supervisors and checkers]
    STUDENT[Student] --> SESSION[ExamSession / seating]
    EXAM --> SESSION
    SESSION --> ANSWERS[StudentAnswer / submitted paper]
    EXAM --> MARKSHEET[MarkSheet]
    MARKSHEET --> CHECKER[Paper checker submits marks]
    CHECKER --> QUERY{Checker query?}
    QUERY -->|yes| RESOLVE[Admin / coordinator resolves query]
    RESOLVE --> CHECKER
    QUERY -->|no| PUBLISH{Result release mode}
    CHECKER --> PUBLISH
    PUBLISH -->|instant or authorized manual publish| RESULT[PublishedResult]
    STUDENT --> RECHECK[RecheckRequest]
    RESULT --> RECHECK
    RECHECK -->|approval and checker assignment| MARKSHEET
```

**Role notes:** Exam supervisors invigilate assigned exams; paper checkers mark assigned papers and may raise a query. Admin/academic roles manage exams, checker queries, recheck approvals, and result publication according to the endpoint's role checks. A recheck requires the related exam's answer key in the implemented flow. Open queries and in-progress rechecks can affect paper-checker payroll eligibility.

### 3.5 Employee attendance, leave, payroll, and reimbursements

```mermaid
flowchart TD
    EMPLOYEE[Employee / faculty] --> EATT[EmployeeAttendanceRecord]
    FAC[FacultyProfile] --> SESS[SessionReport and faculty QR scans]
    EMPLOYEE --> APPLY[LeaveApplication]
    POLICY[LeavePolicy / LeaveBalance / PublicHoliday] --> APPLY
    APPLY --> REVIEW{Approver sequence}
    REVIEW -->|approved| LEAVEINPUT[Leave and attendance payroll inputs]
    EATT --> COMPUTE[Payroll calculation]
    SESS --> COMPUTE
    POLICY --> COMPUTE
    LATE[LateEntryRecord / LateEntryPolicy] --> COMPUTE
    EXTRA[ExtraHoursApproval] --> COMPUTE
    PAPER[MarkSheet / CheckerQuery / RecheckRequest] --> COMPUTE
    EMPLOYEE --> CLAIM[Reimbursement claim]
    ACCOUNTANT[Accountant] -->|Level 1 if applicable| CLAIM
    SUPER[Super admin] -->|final/direct approval| CLAIM
    CLAIM --> COMPUTE
    ODOMETER[Approved sales OdometerReading] --> COMPUTE
    COMPUTE --> RUN[PayrollRun draft]
    RUN --> SLIPS[PaySlip per employee]
    SLIPS -->|review and adjust| APPROVE[Branch manager / super admin approval]
    APPROVE -->|approved| DISBURSE[Accountant / super admin disbursement]
    DISBURSE --> PAID[Disbursed; reimbursements marked paid]
```

**Leave approval handoff (current view logic and documented flow)**

| Applicant | First approver | Final approver |
|---|---|---|
| `counsellor`, `sales_senior_executive`, `sales_executive` | `cmo` | `super_admin` |
| `head_coordinator` | `branch_manager` | `super_admin` |
| Most other employees | `head_coordinator` | `branch_manager` |
| `branch_manager` | `super_admin` (single-stage) | — |

The leave documentation notes that if the second-stage approver is unavailable, the system may finalize after stage one. Final approval updates the leave balance. `security` and `house_keeping` are excluded from standard leave application in the current view constants; verify the endpoint behavior for any exception.

**Payroll action roles (explicit constants in `payroll/views.py`)**

| Action | Roles |
|---|---|
| Generate payroll | `accountant`, `super_admin` |
| View payroll runs | `accountant`, `super_admin`, `branch_manager` |
| Approve payroll | `branch_manager`, `super_admin` |
| Disburse payroll | `super_admin`, `accountant` |

The payroll calculation uses staff attendance and approved leave for non-faculty staff; faculty sessions/rates and applicable attendance for faculty; submitted papers for paper checkers; approved reimbursements; and approved sales travel readings. Draft runs/payslips may be recalculated from changing source data. Final/approved/disbursed behavior is governed by the payroll view and calculation utilities.

**Reimbursement review:** The current reimbursement view restricts approve/reject actions to `accountant` and `super_admin` (no branch-specific approver roles configured). Approved claims can be associated with a payroll run and payslip; disbursement marks them paid.

### 3.6 Inventory, support, chat, and notifications

```mermaid
flowchart LR
    BR[Branch] --> CAT[ItemCategory]
    CAT --> ITEM[Item]
    ITEM --> TX[StockTransaction]
    TX -->|updates quantity| ITEM
    ITEM --> ALLOC[ItemAllocation]
    ALLOC --> STUDENT[Student]
    ALLOC --> FACULTY[FacultyProfile]
    ALLOC --> SALES[Sales user]
    USER[User] --> SUPPORT[SupportQuery]
    SUPPORT --> MESSAGE[SupportQueryMessage]
    USER --> CHAT[ChatRoom / Message]
    USER --> NOTIF[NotificationHistory]
    USER --> AUDIT[AuditLog]
```

Inventory transactions maintain stock quantities and allocation can target a student, faculty member, or sales user. Support, chat, notification, and audit records are cross-cutting features rather than one mandatory business process.

### Standalone process diagrams

The following are intentionally separate Mermaid diagrams so each process can be read, shared, or maintained independently of the end-to-end view above.

#### 3.7 CRM lead lifecycle

```mermaid
flowchart TD
    SOURCE["Prospect inquiry captured"] --> LEAD["Create Lead with contact, course and branch details"]
    LEAD --> ASSIGN["Senior / authorized user assigns owner"]
    ASSIGN --> OWNER["Assigned caller, counsellor or sales user works lead"]
    OWNER --> CONTACT["Record contact and update current stage"]
    CONTACT --> FOLLOWUP{"Follow-up required?"}
    FOLLOWUP -->|Yes| SETFOLLOW["Set follow-up date / reminder"]
    SETFOLLOW --> OWNER
    FOLLOWUP -->|Visit planned| VISIT["Schedule visit and record visit outcome"]
    VISIT --> OWNER
    OWNER --> STAGE{"Lead outcome"}
    STAGE -->|Interested / converted| CONVERT["Create or link Admission"]
    STAGE -->|Not proceeding| LOST["Mark lead lost"]
    STAGE -->|No response| REMIND["Reminder task / follow-up remains open"]
    REMIND --> OWNER
    ASSIGN --> LOG["LeadAssignmentLog"]
    CONTACT --> STAGELOG["LeadStage history"]
    CONVERT --> STAGELOG
    LOST --> STAGELOG
```

#### 3.8 Sales daily plan, activity evidence and odometer

```mermaid
flowchart TD
    STAFF["Sales employee checks in with start selfie / location"] --> PLAN["Create SalesDailyPlan for a date and time range"]
    PLAN --> VALIDATE{"Time range valid and no overlap?"}
    VALIDATE -->|No| FIXPLAN["Correct conflicting plan"]
    FIXPLAN --> PLAN
    VALIDATE -->|Yes| ACTIVITY["Create / use linked SalesDailyActivity"]
    ACTIVITY --> START["Upload visit/departure evidence and start odometer"]
    START --> VISIT["Complete visit; upload school / venue / meeting evidence"]
    VISIT --> END["Upload end odometer"]
    END --> DISTANCE["Calculate distance and eligible travel expense"]
    DISTANCE --> REVIEW["Authorized review of pending travel readings"]
    REVIEW -->|Rejected / correction needed| CORRECT["Correct or resubmit evidence"]
    CORRECT --> REVIEW
    REVIEW -->|Approved| ODOMETER["Approved OdometerReading"]
    STAFF --> CHECKOUT["End selfie / check-out"]
    ODOMETER --> PAYROLL["Include eligible travel amount in payroll"]
    PLAN --> REMINDERS["Send configured day-of / advance plan reminders"]
    STAFF --> ATTENDANCE_REVIEW["SalesAttendanceApproval for check-in / check-out"]
    ATTENDANCE_REVIEW -->|CMO approves| CMOOK["cmo_approved; await super admin"]
    CMOOK -->|Super admin approves| ATTENDANCE["EmployeeAttendanceRecord updated"]
    ATTENDANCE_REVIEW -->|Super admin directly approves| ATTENDANCE
    ATTENDANCE_REVIEW -->|Rejected| ATTENDANCE_REJECTED["Record rejection reason"]
```

#### 3.9 Admission, payment approval and enrollment

```mermaid
flowchart TD
    CREATE["Create Admission; optionally link Lead"] --> FORM["Complete applicant and course details"]
    FORM --> DOCUMENTS["Upload required / optional documents"]
    DOCUMENTS --> BANK["Select fee structure and payment type"]
    BANK --> METHOD{"Online or offline payment?"}
    METHOD -->|Online| LINK["Set up Razorpay payment link"]
    LINK --> ONLINE["Applicant pays through provider"]
    ONLINE --> WEBHOOK["Payment callback / signature verification"]
    METHOD -->|Cash / cheque / transfer| OFFLINE["Assign bank details and submit proof / transaction reference"]
    OFFLINE --> STATUS_SUBMITTED["payment_submitted or approval_pending"]
    WEBHOOK --> PAIDCHECK{"Online payment verified?"}
    PAIDCHECK -->|No| RETRY["Retry / reconcile payment; keep admission pending"]
    RETRY --> LINK
    PAIDCHECK -->|Yes| PAYMENTOK["Payment confirmed"]
    STATUS_SUBMITTED --> REVIEW["Accountant or super admin reviews eligible payment"]
    PAYMENTOK --> REVIEW
    REVIEW -->|Accountant Level 1| APPROVED["Set status approved"]
    APPROVED --> FINAL["Super admin performs final approval"]
    REVIEW -->|Super admin finalizes eligible case| FINAL
    REVIEW -->|Reject| REJECT["Set status rejected with reason"]
    FINAL --> ENROLLED["Set status enrolled"]
    ENROLLED --> ACCOUNTS["Create / update student and parent login accounts"]
    ACCOUNTS --> STUDENT["Create Student linked one-to-one to Admission"]
    STUDENT --> ID["Generate DigitalIDCard when a photo is available"]
    STUDENT --> FEE["Create/synchronize StudentFee and installment plan"]
    STUDENT --> BATCH["Resolve and assign batch"]
    FORM --> HISTORY["Record status changes in AdmissionStatusHistory"]
    STATUS_SUBMITTED --> HISTORY
    APPROVED --> HISTORY
    ENROLLED --> HISTORY
    REJECT --> HISTORY
```

#### 3.10 Student fee, installment, payment and refund

```mermaid
flowchart TD
    CONFIG["Configure FeeStructure and payment account"] --> STUDENTFEE["Apply structure to enrolled student"]
    STUDENTFEE --> PLAN["Create InstallmentPlan"]
    PLAN --> ITEM["Create InstallmentItem amounts and due dates"]
    PLAN --> MANY{"Plan exceeds policy threshold?"}
    MANY -->|Yes| APPROVAL["Wait for installment-plan approval"]
    APPROVAL -->|Approved| OPEN["Make plan payable"]
    APPROVAL -->|Rejected| REVISE["Revise plan / request again"]
    MANY -->|No| OPEN
    OPEN --> PAYMENT["Record Payment against student/admission/fee/installment"]
    PAYMENT --> VERIFY{"Payment approval outcome"}
    VERIFY -->|Awaiting review| PENDING["Keep approval_pending; do not count as paid"]
    VERIFY -->|Rejected| PAYREJECT["Mark rejected; do not count as paid"]
    VERIFY -->|Level 1 required| LEVEL1["Mark level_1_approved"]
    LEVEL1 --> FINALPAY["Super admin final verification"]
    FINALPAY --> RECALC["Mark verified and recalculate student fee"]
    VERIFY -->|Direct / online verified path| RECALC
    RECALC --> INSTALLMENTS["Update installment paid flags and plan status"]
    RECALC --> BALANCE{"Amount due?"}
    BALANCE -->|Greater than zero| PARTIAL["StudentFee partial / overdue as applicable"]
    BALANCE -->|Zero or less| PAID["StudentFee paid; plan may be completed"]
    PAYMENT --> REFUNDREQ["Optional refund request"]
    REFUNDREQ --> REFUNDREVIEW["Authorized user completes or rejects refund"]
    REFUNDREVIEW -->|Completed| RECALC
    PARTIAL --> ATT["Attendance QR checks overdue installment policy"]
```

#### 3.11 Optional SchoFee education-finance application

```mermaid
flowchart TD
    ADMISSION["Admission selects finance option"] --> INIT["Create / resume FinanceApplication"]
    INIT --> DOCS["Upload student, applicant and co-applicant documents"]
    DOCS --> EXTERNALSTUDENT["Create SchoFee student and participants"]
    EXTERNALSTUDENT --> TERMS["Create loan application with mapped course and loan terms"]
    TERMS --> ACTIONS{"SchoFee required actions remaining?"}
    ACTIONS -->|Yes| OTP["Request OTP for each required participant"]
    OTP --> VERIFY["Verify participant OTP and refresh required actions"]
    VERIFY --> ACTIONS
    ACTIONS -->|No| VERIFIED["FinanceApplication VERIFIED"]
    ACTIONS -->|Partner API error| FAILED["Save error code/message/trace; mark FAILED"]
    FAILED --> RESUME["Retry / resume from persisted pipeline checkpoint"]
    RESUME --> DOCS
    VERIFIED --> ENROLL["Enrollment service marks admission enrolled and synchronizes student/payment"]
    EXTERNALSTUDENT --> PARTICIPANTS["Persist FinanceParticipant rows"]
    DOCS --> DOCUMENTROWS["Persist internal FinanceDocument references"]
    TERMS --> COURSEMAP["Use CourseMapping to align SchoFee course with local course"]
```

#### 3.12 Course, syllabus, batch, faculty and timetable setup

```mermaid
flowchart TD
    COURSE["Create Course"] --> LEVEL["Add CourseLevel"]
    LEVEL --> SYLLABUS["Create Syllabus for level"]
    SYLLABUS --> MODULE["Optionally group by SyllabusModule"]
    MODULE --> SUBJECT["Create Subjects"]
    SYLLABUS --> SUBJECT
    SUBJECT --> CHAPTER["Add Chapters and planned duration"]
    COURSE --> BATCH["Create Batch for branch, attempt, year and course"]
    BATCH --> STUDENTASSIGN["Enroll Student in Batch"]
    BATCH --> FACULTYASSIGN["Assign FacultyProfile and optional Subject"]
    BATCH --> SLOT["Create TimetableSlot with time, subject, faculty and room"]
    SLOT --> CLASS["Deliver scheduled class"]
    CLASS --> REPORT["Faculty submits SessionReport, topics, chapters and completion"]
    REPORT --> PROGRESS["Academic progress / report views"]
```

#### 3.13 Student class attendance and QR validation

```mermaid
flowchart TD
    CLASS["Class / timetable slot is active"] --> MARK{"Attendance method"}
    MARK -->|Faculty/admin manual| MANUAL["Submit attendance records for batch/date"]
    MARK -->|Student QR scan| SCAN["Student scans branch/batch QR"]
    SCAN --> IDCHECK{"Student active and QR usable?"}
    IDCHECK -->|No| REJECT["Reject scan and return reason"]
    IDCHECK -->|Yes| LOCATION{"Within branch geofence and allowed time?"}
    LOCATION -->|No| VIOLATION["Log invalid scan / possible violation"]
    LOCATION -->|Yes| DEVICE{"Device / proxy checks pass?"}
    DEVICE -->|No| VIOLATION
    DEVICE -->|Yes| FEECHECK{"Overdue installment rule blocks?"}
    FEECHECK -->|Yes| FEEBLOCK["Block QR attendance and direct to fee follow-up"]
    FEECHECK -->|No| QRRECORD["Write QRScanLog and AttendanceRecord"]
    MANUAL --> RECORD["Create/update AttendanceRecord"]
    QRRECORD --> REPORT["Attendance reports, alerts and analytics"]
    RECORD --> REPORT
```

#### 3.14 Employee check-in/out and faculty session reporting

```mermaid
flowchart TD
    EMPLOYEE["Employee starts shift"] --> CHECKIN["Record check-in by scan, selfie or authorized manual entry"]
    CHECKIN --> DAILY["Create EmployeeAttendanceRecord for the check-in/session; multiple records per user/date are allowed"]
    DAILY --> CHECKOUT["Record check-out and location/time"]
    CHECKOUT --> DAILY
    FACULTY["Faculty assigned to batch/timetable"] --> FCHECK["Faculty QR check-in/out"]
    FCHECK --> FSCAN["FacultyQRScanLog with late/early fields"]
    FACULTY --> TEACH["Teach session"]
    TEACH --> SESSION["Submit SessionReport with subject, batch, chapters and duration"]
    DAILY --> PAYINPUT["Staff attendance payroll source"]
    FSCAN --> PAYINPUT
    SESSION --> PAYINPUT
    DAILY --> CORRECTION{"Correction required?"}
    CORRECTION -->|Yes| REVIEW["Authorized correction with note and actor"]
    REVIEW --> DAILY
```

#### 3.15 Employee leave request and approval

```mermaid
flowchart TD
    EMPLOYEE["Employee checks leave policy and balance"] --> APPLY["Submit LeaveApplication with dates, type and reason"]
    APPLY --> VALIDATE{"Dates, balance, overlap and policy valid?"}
    VALIDATE -->|No| FIX["Correct request"]
    FIX --> APPLY
    VALIDATE -->|Yes| FIRST["Route to first approver based on applicant role"]
    FIRST --> FIRSTDECISION{"First review"}
    FIRSTDECISION -->|Reject| REJECT["Reject with reason and notify applicant"]
    FIRSTDECISION -->|Approve| SECOND["Route to second approver when configured"]
    SECOND --> SECONDDECISION{"Final review"}
    SECONDDECISION -->|Reject| REJECT
    SECONDDECISION -->|Approve| FINAL["Mark leave approved"]
    FIRSTDECISION -->|No second approver configured| FINAL
    FINAL --> BALANCE["Deduct approved days from LeaveBalance"]
    FINAL --> ATTENDANCE["Leave affects attendance / payroll inputs"]
    LATE["LateEntryRecord threshold reached"] --> AUTO["May create auto-generated half-day LeaveApplication"]
    AUTO --> FIRST
```

#### 3.16 Student leave application and review

```mermaid
flowchart TD
    APPLICANT{"Who submits?"}
    APPLICANT -->|Student| STUDENT["Student selects own profile"]
    APPLICANT -->|Parent| PARENT["Parent selects a linked child through ParentLink"]
    APPLICANT -->|Authorized admin| ADMIN_SUBMIT["Admin selects student"]
    STUDENT --> HOLIDAY{"Requested dates overlap public holiday?"}
    PARENT --> HOLIDAY
    ADMIN_SUBMIT --> HOLIDAY
    HOLIDAY -->|Yes| BLOCK["Reject request submission with holiday detail"]
    HOLIDAY -->|No| CREATE["Create StudentLeaveApplication with pending status"]
    CREATE --> PARENTCHECK{"Parent already submitted / consulted?"}
    PARENTCHECK -->|Student submitted| PARENTREVIEW["Notify linked parent for approval"]
    PARENTREVIEW --> PARENTDECISION{"Parent approves?"}
    PARENTDECISION -->|No| REJECT["Reject with reason"]
    PARENTDECISION -->|Yes| ADMINREVIEW["Notify / route to student-leave admin"]
    PARENTCHECK -->|Parent or admin submitted| ADMINREVIEW
    ADMINREVIEW --> DECISION{"Authorized admin decision"}
    DECISION -->|Reject| REJECT
    DECISION -->|Approve| APPROVED["Mark student leave approved"]
    APPROVED --> NOTIFY["Notify student / parent and retain reviewer"]
```

The student-leave admin roles in the view are `super_admin`, `branch_manager`, `admin_senior_executive`, and `admin_executive`. A student-submitted request needs linked-parent approval before admin review; a parent-submitted request goes directly to admin review.

#### 3.17 Student course upgrade

```mermaid
flowchart TD
    CURRENT["Active student requests course upgrade"] --> REQUEST["Create CourseUpgrade with target course/group/attempt/year"]
    REQUEST --> FEE["Create or link required StudentFee"]
    FEE --> PENDING["CourseUpgrade status payment_pending"]
    PENDING --> SUBMIT["Record payment / submit proof"]
    SUBMIT --> SUBMITTED["CourseUpgrade status payment_submitted"]
    SUBMITTED --> VERIFY{"Required fee payment verified?"}
    VERIFY -->|No| WAIT["Await verification or resubmission"]
    WAIT --> SUBMIT
    VERIFY -->|Yes| BATCH["Resolve target Batch"]
    BATCH --> TRANSFER["Update student's course / batch assignment"]
    TRANSFER --> COMPLETE["Mark CourseUpgrade completed and record completed_by/time"]
    REQUEST --> CANCEL{"Cancelled before completion?"}
    CANCEL -->|Yes| CANCELLED["Mark upgrade cancelled"]
```

#### 3.18 Monthly payroll generation, approval and disbursement

```mermaid
flowchart TD
    SOURCE["Close / select month, year and branch"] --> GENERATE["Accountant or super admin generates PayrollRun"]
    GENERATE --> FACULTY["Compute faculty payslips from salary/session/rates/QR/session reports"]
    GENERATE --> EMPLOYEE["Compute staff payslips from salary, EmployeeAttendanceRecord and LeaveApplication"]
    GENERATE --> CHECKER["Compute paper-checker pay from submitted MarkSheets"]
    FACULTY --> INPUTS["Apply applicable late, absence, leave, retention and bonus rules"]
    EMPLOYEE --> INPUTS
    CHECKER --> QUERYGATE{"Open checker query or pending recheck?"}
    QUERYGATE -->|Yes| EXCLUDE["Exclude held paper work until resolved"]
    QUERYGATE -->|No| INPUTS
    INPUTS --> ADDONS["Add approved reimbursements and approved odometer travel"]
    EXCLUDE --> ADDONS
    ADDONS --> DRAFT["Save draft PayrollRun and PaySlips"]
    DRAFT --> LIVE{"Source data changed while draft?"}
    LIVE -->|Yes| REGENERATE["Signals / draft access recalculate affected payslips"]
    REGENERATE --> DRAFT
    LIVE -->|No| REVIEW["Accountant reviews payslips and adjustments"]
    REVIEW --> APPROVAL["Submit / move run to pending approval"]
    APPROVAL --> MANAGER{"Branch manager / super admin approves?"}
    MANAGER -->|No| REVIEW
    MANAGER -->|Yes| APPROVED["PayrollRun approved"]
    APPROVED --> DISBURSE["Accountant or super admin disburses"]
    DISBURSE --> FINAL["PayrollRun disbursed; payslips locked and notifications sent"]
```

#### 3.19 Staff expense reimbursement

```mermaid
flowchart TD
    STAFF["Eligible staff member incurs expense"] --> CLAIM["Submit Reimbursement with date, amount and proof"]
    CLAIM --> VALIDATE{"Claim allowed and complete?"}
    VALIDATE -->|No| CORRECT["Correct or resubmit"]
    CORRECT --> CLAIM
    VALIDATE -->|Yes| ACCOUNTANT["Accountant reviews claim"]
    ACCOUNTANT --> FIRST{"Accountant decision"}
    FIRST -->|Reject| REJECTED["Rejected with reason"]
    FIRST -->|Approve first stage| LEVEL1["approved_by_accountant"]
    LEVEL1 --> SUPER["Super admin final review"]
    FIRST -->|Direct approval allowed| APPROVED["approved"]
    SUPER -->|Approve| APPROVED
    SUPER -->|Reject| REJECTED
    APPROVED --> LINK["Link to applicable PayrollRun and PaySlip"]
    LINK --> DISBURSED{"Payroll disbursed?"}
    DISBURSED -->|No| WAIT["Await payroll disbursement"]
    WAIT --> DISBURSED
    DISBURSED -->|Yes| PAID["Set reimbursement is_paid"]
```

#### 3.20 Exam scheduling, participation and marking

```mermaid
flowchart TD
    BATCH["Select batch, branch and subject"] --> EXAM["Create Exam: mode, date, time, duration and marks"]
    EXAM --> PAPERS["Attach questions / selected SubjectPapers / answer key"]
    EXAM --> STAFF["Assign exam supervisors and paper checkers"]
    EXAM --> SEATS["Prepare seat arrangements / exam sessions"]
    SEATS --> STUDENT["Student enters exam session"]
    STUDENT --> VALIDATE{"Eligibility, time and configured geo/device checks pass?"}
    VALIDATE -->|No| FLAG["Reject or log malpractice/screen event"]
    VALIDATE -->|Yes| ANSWER["Capture answers or record offline paper participation"]
    ANSWER --> SUBMIT["Submit / close ExamSession"]
    SUBMIT --> MARKSHEET["Create or update MarkSheet"]
    MARKSHEET --> MARK["Auto-mark objective answers or assign checker"]
    MARK --> QUERY{"Paper checker needs clarification?"}
    QUERY -->|Yes| RESOLVE["Create CheckerQuery; authorized staff resolves"]
    RESOLVE --> MARK
    QUERY -->|No| COMPLETE["Submit marks and pass/fail"]
```

#### 3.21 Result publication and recheck

```mermaid
flowchart TD
    MARKS["Completed MarkSheets"] --> MODE{"Exam result_release_mode"}
    MODE -->|instant| PUBLISH["Publish eligible results automatically"]
    MODE -->|manual| ADMIN["Authorized admin reviews and triggers publication"]
    ADMIN --> PUBLISH
    PUBLISH --> STUDENT["Student / parent views PublishedResult"]
    STUDENT --> REQUEST{"Student requests recheck?"}
    REQUEST -->|No| END["Result lifecycle complete"]
    REQUEST -->|Yes| KEY{"Answer key present?"}
    KEY -->|No| BLOCK["Do not start recheck; request key upload"]
    KEY -->|Yes| RECHECK["Create RecheckRequest in approval_pending"]
    RECHECK --> REVIEW["Admin reviews request"]
    REVIEW -->|Reject| REJECT["Mark recheck rejected"]
    REVIEW -->|Approve| ASSIGN["Assign paper checker"]
    ASSIGN --> RECHECKMARK["Checker reviews and resubmits marks"]
    RECHECKMARK --> UPDATE["Update MarkSheet and publish corrected result as supported"]
    UPDATE --> END
```

#### 3.22 Inventory stock and item allocation

```mermaid
flowchart TD
    BRANCH["Select branch"] --> CATEGORY["Create ItemCategory"]
    CATEGORY --> ITEM["Create Item with stock and reorder threshold"]
    ITEM --> INWARD{"Stock action"}
    INWARD -->|Purchase / positive adjustment / return| ADD["Create positive StockTransaction"]
    INWARD -->|Issue / damage / negative adjustment| REMOVE["Create negative StockTransaction"]
    ADD --> STOCK["Update Item.total_stock"]
    REMOVE --> VALIDATE{"Sufficient stock?"}
    VALIDATE -->|No| ERROR["Reject transaction"]
    VALIDATE -->|Yes| STOCK
    STOCK --> REQUEST["Create ItemAllocation for exactly one recipient"]
    REQUEST --> RECIPIENT{"Student, faculty or sales user?"}
    RECIPIENT --> ISSUE["Issue item; notify recipient"]
    ISSUE --> RETURN{"Returned?"}
    RETURN -->|Yes| RETURN_TX["Record return and stock transaction"]
    RETURN_TX --> STOCK
    RETURN -->|No| ACTIVE["Keep allocation active"]
```

#### 3.23 Support query lifecycle

```mermaid
flowchart TD
    USER["User submits support query and optional attachment"] --> OPEN["SupportQuery status open"]
    OPEN --> ASSIGN["Support staff / manager assigned"]
    ASSIGN --> DISCUSS["User and staff exchange SupportQueryMessage"]
    DISCUSS --> RESOLUTION{"Can support resolve?"}
    RESOLUTION -->|No| FORWARD["Forward to another responsible user"]
    FORWARD --> DISCUSS
    RESOLUTION -->|Yes| RESOLVE["Staff posts resolution message and marks resolved"]
    RESOLVE --> USERREVIEW{"User accepts resolution?"}
    USERREVIEW -->|No| REOPEN["User replies; query reopened"]
    REOPEN --> DISCUSS
    USERREVIEW -->|Yes| CLOSED["Query remains resolved"]
```

#### 3.24 Direct/group chat and notification delivery

```mermaid
flowchart TD
    USER["Authenticated user"] --> ROOM{"Choose or create room"}
    ROOM -->|Direct| DIRECT["Resolve unique direct room for user pair"]
    ROOM -->|Group| GROUP["Create / select group room and participants"]
    DIRECT --> MESSAGE["Send text or attachment message"]
    GROUP --> MESSAGE
    MESSAGE --> TARGET{"Targeted message?"}
    TARGET -->|Yes| FILTER["Expose only sender, targets and super admin per visibility rules"]
    TARGET -->|No| VISIBLE["Expose to room participants per role visibility rules"]
    FILTER --> DELIVERY["Recipient connects; delivered_at recorded"]
    VISIBLE --> DELIVERY
    DELIVERY --> READ["MessageReadReceipt marks read"]
    USER --> NOTIFICATION["NotificationHistory / push notification where triggered"]
```

#### 3.25 Audit trail and reports

```mermaid
flowchart LR
    ACTION["User or system changes business data"] --> LOG["Audit middleware / domain history records actor, object and change"]
    ACTION --> EVENTS["Domain records: status, assignment, attendance, payment or approval history"]
    LOG --> FILTER["Authorized audit-log search and branch/org filtering"]
    EVENTS --> FILTER
    STUDENTS["Student, fee and attendance data"] --> REPORT["Reports / dashboards aggregate selected domain data"]
    SALES["Lead and sales activity"] --> REPORT
    PAYROLL["Payroll and leave data"] --> REPORT
    EXAMS["Exam and result data"] --> REPORT
    FILTER --> REVIEW["Authorized admin review"]
    REPORT --> REVIEW
```

## 4. Core model relationship diagrams

### 4.1 Organization, identity, CRM, admission, student, and fee

```mermaid
erDiagram
    ORGANIZATION o|--o{ BRANCH : contains
    ORGANIZATION o|--o{ USER : scopes
    BRANCH o|--o{ USER : primary_branch
    USER }o--o{ BRANCH : additional_branches
    USER }o--o{ USER : parent_linked_students
    BRANCH o|--o{ LEAD : receives
    USER o|--o{ LEAD : assigned_to
    LEAD o|--o| ADMISSION : may_convert_to
    BRANCH o|--o{ ADMISSION : scopes
    USER o|--o{ ADMISSION : counsellor
    FEE_STRUCTURE o|--o{ ADMISSION : selected_for
    BANK_ACCOUNT o|--o{ ADMISSION : payment_account
    ADMISSION ||--o{ ADMISSION_STATUS_HISTORY : history
    ADMISSION ||--o| STUDENT : enrolls_as
    USER ||--o{ STUDENT : login_account
    BRANCH o|--o{ STUDENT : scopes
    STUDENT ||--o{ PARENT_LINK : has
    USER ||--o{ PARENT_LINK : parent
    STUDENT ||--o| DIGITAL_ID_CARD : identifies
    STUDENT ||--o{ BATCH_STUDENT : enrollment_history
    BATCH ||--o{ BATCH_STUDENT : includes
    BATCH o|--o{ STUDENT : current_batch
    STUDENT ||--o{ STUDENT_FEE : owes
    FEE_STRUCTURE ||--o{ STUDENT_FEE : prices
    STUDENT ||--o{ COURSE_UPGRADE : requests
    STUDENT_FEE o|--o{ COURSE_UPGRADE : upgrade_fee
    BATCH o|--o{ COURSE_UPGRADE : target_batch
    STUDENT_FEE ||--o{ INSTALLMENT_PLAN : schedules
    INSTALLMENT_PLAN ||--o{ INSTALLMENT_ITEM : contains
    STUDENT_FEE o|--o{ PAYMENT : receives
    ADMISSION o|--o{ PAYMENT : may_receive
    INSTALLMENT_ITEM o|--o{ PAYMENT : may_settle
    PAYMENT ||--o{ REFUND : may_be_refunded
```

### 4.2 Academic, attendance, faculty, exams, and results

```mermaid
erDiagram
    COURSE ||--o{ COURSE_LEVEL : offers
    ORGANIZATION o|--o{ COURSE : owns
    ORGANIZATION o|--o{ COURSE_LEVEL : owns
    COURSE_LEVEL ||--o{ SYLLABUS : defines
    ORGANIZATION o|--o{ SYLLABUS : owns
    SYLLABUS ||--o{ SYLLABUS_MODULE : groups
    ORGANIZATION o|--o{ SYLLABUS_MODULE : owns
    SYLLABUS ||--o{ SUBJECT : covers
    SYLLABUS_MODULE ||--o{ SUBJECT : groups
    ORGANIZATION o|--o{ SUBJECT : owns
    SUBJECT ||--o{ CHAPTER : contains
    COURSE ||--o{ BATCH : runs
    FEE_STRUCTURE o|--o{ BATCH : associated_fee
    BRANCH o|--o{ BATCH : hosts
    BATCH ||--o{ BATCH_STUDENT : includes
    STUDENT ||--o{ BATCH_STUDENT : enrolls
    BATCH ||--o{ BATCH_FACULTY : assigns
    FACULTY_PROFILE ||--o{ BATCH_FACULTY : teaches
    SUBJECT ||--o{ BATCH_FACULTY : optionally_for
    BATCH ||--o{ TIMETABLE_SLOT : schedules
    SUBJECT ||--o{ TIMETABLE_SLOT : scheduled_subject
    CLASSROOM o|--o{ TIMETABLE_SLOT : room
    USER o|--o{ TIMETABLE_SLOT : assigned_faculty
    ORGANIZATION o|--o{ TIMETABLE_SLOT : owns
    CHAT_ROOM o|--o| BATCH : batch_chat
    FACULTY_PROFILE ||--o{ SESSION_REPORT : reports
    BATCH ||--o{ SESSION_REPORT : taught_to
    FACULTY_PROFILE ||--o{ SUBJECT_HOURLY_RATE : has_rates
    SUBJECT ||--o{ SUBJECT_HOURLY_RATE : rate_for
    STUDENT ||--o{ ATTENDANCE_RECORD : attends
    BATCH ||--o{ ATTENDANCE_RECORD : attendance_for
    TIMETABLE_SLOT ||--o{ ATTENDANCE_RECORD : class_slot
    USER ||--o| FACULTY_PROFILE : faculty_login
    BRANCH ||--o{ EMPLOYEE_ATTENDANCE_RECORD : records
    USER ||--o{ EMPLOYEE_ATTENDANCE_RECORD : staff_attendance
    BRANCH ||--o{ EXAM : hosts
    BATCH o|--o{ EXAM : assessed_by
    SUBJECT o|--o{ EXAM : assesses
    FACULTY_PROFILE o|--o{ EXAM : exam_faculty
    TIMETABLE_SLOT o|--o| EXAM : optionally_links
    EXAM ||--o{ EXAM_SESSION : conducts
    EXAM }o--o{ SUBJECT_PAPER : may_select
    EXAM }o--o{ USER : assigns_supervisors_or_checkers
    SUBJECT_PAPER ||--o{ EXAM_SESSION : assigned_paper
    STUDENT ||--o{ EXAM_SESSION : sits
    EXAM ||--o{ MARKSHEET : generates
    STUDENT ||--o{ MARKSHEET : receives
    USER ||--o{ MARKSHEET : checker
    MARKSHEET ||--o{ RECHECK_REQUEST : may_be_rechecked
    MARKSHEET ||--o{ CHECKER_QUERY : may_have_query
    EXAM ||--o{ PUBLISHED_RESULT : publishes
    STUDENT ||--o{ PUBLISHED_RESULT : receives
```

### 4.3 Employee operations and compensation

```mermaid
erDiagram
    BRANCH ||--o{ LEAVE_POLICY : configures
    USER ||--o{ LEAVE_BALANCE : accrues
    USER ||--o{ LEAVE_APPLICATION : requests
    BRANCH o|--o{ LEAVE_APPLICATION : scopes
    STUDENT ||--o{ STUDENT_LEAVE_APPLICATION : requests
    USER o|--o{ STUDENT_LEAVE_APPLICATION : receives_or_reviews
    ORGANIZATION o|--o{ PUBLIC_HOLIDAY : scopes
    BRANCH o|--o{ PUBLIC_HOLIDAY : scopes
    USER ||--o{ LATE_ENTRY_RECORD : has
    BRANCH ||--o{ LATE_ENTRY_RECORD : scopes
    BRANCH ||--o{ LATE_ENTRY_POLICY : configures
    BRANCH ||--o{ PAYROLL_RUN : processes
    USER o|--o{ PAYROLL_RUN : generates
    PAYROLL_RUN ||--o{ PAYSLIP : contains
    USER o|--o{ PAYSLIP : staff_payee
    FACULTY_PROFILE o|--o{ PAYSLIP : faculty_payee
    PAYSLIP ||--o{ SESSION_LATE_PENALTY_LOG : audits
    SESSION_REPORT ||--o{ SESSION_LATE_PENALTY_LOG : source_session
    FACULTY_PROFILE ||--o{ EXTRA_HOURS_APPROVAL : requests
    CHAPTER ||--o{ EXTRA_HOURS_APPROVAL : measures
    USER ||--o{ REIMBURSEMENT : submits
    PAYROLL_RUN o|--o{ REIMBURSEMENT : includes
    PAYSLIP o|--o{ REIMBURSEMENT : credits
    PAYROLL_RUN o|--o{ ODOMETER_READING : includes
    PAYSLIP o|--o{ ODOMETER_READING : credits
    BRANCH ||--o{ FACULTY_PROFILE : hosts
    USER ||--o{ SALES_DAILY_PLAN : plans
    SALES_DAILY_PLAN o|--o{ SALES_DAILY_ACTIVITY : contains
    SALES_DAILY_ACTIVITY ||--o| ODOMETER_READING : documents
```

### 4.4 CRM, sales plans and travel claims

```mermaid
erDiagram
    BRANCH o|--o{ LEAD : scopes
    USER o|--o{ LEAD : assigned_owner
    LEAD ||--o{ LEAD_STAGE : stage_history
    LEAD ||--o{ LEAD_ASSIGNMENT_LOG : assignment_history
    LEAD ||--o{ LEAD_TRANSFER_REQUEST : transfer_requests
    USER ||--o{ LEAD_TRANSFER_REQUEST : requests_or_reviews
    USER ||--o{ SALES_DAILY_PLAN : creates
    SALES_DAILY_PLAN o|--o{ SALES_DAILY_ACTIVITY : contains
    SALES_DAILY_ACTIVITY ||--o{ SALES_DAILY_ACTIVITY_TIMING : timings
    SALES_DAILY_ACTIVITY ||--o{ SALES_ACTIVITY_PHOTO : evidence
    SALES_DAILY_ACTIVITY ||--o| ODOMETER_READING : travel_claim
    USER ||--o{ ODOMETER_READING : submits_or_owns_activity
    SALES_DAILY_ACTIVITY ||--o{ SALES_ATTENDANCE_APPROVAL : attendance_evidence
    SALES_ACTIVITY_PHOTO ||--o{ SALES_ATTENDANCE_APPROVAL : selfie
    USER ||--o{ SALES_ATTENDANCE_APPROVAL : salesperson
    EMPLOYEE_ATTENDANCE_RECORD o|--o{ SALES_ATTENDANCE_APPROVAL : resulting_attendance
```

### 4.5 Optional education-finance integration

```mermaid
erDiagram
    ADMISSION ||--o{ FINANCE_APPLICATION : may_finance
    FINANCE_APPLICATION ||--o{ FINANCE_PARTICIPANT : has_applicant_or_coapplicant
    FINANCE_APPLICATION ||--o{ FINANCE_DOCUMENT : stores_partner_document_reference
    COURSE o|--o{ COURSE_MAPPING : maps_local_course
```

`FinanceApplication` also stores external student, loan-application, customer, and course identifiers plus pipeline status/errors; these external IDs are scalar values, not foreign keys to local models.

### 4.6 Exams, attendance evidence and audit details

```mermaid
erDiagram
    EXAM o|--o{ QUESTION : contains
    QUESTION ||--o{ CHOICE : offers
    SUBJECT ||--o{ SUBJECT_PAPER : has_papers
    EXAM ||--o{ EXAM_SESSION : schedules
    STUDENT ||--o{ EXAM_SESSION : sits
    EXAM_SESSION ||--o{ STUDENT_ANSWER : contains
    QUESTION ||--o{ STUDENT_ANSWER : answered
    CHOICE ||--o{ STUDENT_ANSWER : selected_choice
    EXAM ||--o{ SEAT_ARRANGEMENT : assigns
    STUDENT ||--o{ SEAT_ARRANGEMENT : seated
    EXAM ||--o{ MALPRACTICE_REPORT : may_flag
    STUDENT ||--o{ MALPRACTICE_REPORT : subject
    EXAM_SESSION ||--o{ SCREEN_EVENT : records
    EXAM ||--o{ SUPERVISOR_DUTY_LOG : tracks
    USER ||--o{ SUPERVISOR_DUTY_LOG : supervisor
    STUDENT ||--o{ QR_SCAN_LOG : scans
    BRANCH ||--o{ QR_SCAN_LOG : scan_location
    TIMETABLE_SLOT o|--o{ QR_SCAN_LOG : scheduled_scan
    STUDENT ||--o{ ALERT_LOG : receives
    STUDENT ||--o{ VIOLATION_RECORD : may_have
    USER o|--o{ VIOLATION_RECORD : staff_subject
```

### 4.7 Inventory, support, chat and notifications

```mermaid
erDiagram
    BRANCH ||--o{ ITEM_CATEGORY : stocks
    ITEM_CATEGORY ||--o{ ITEM : groups
    ITEM ||--o{ STOCK_TRANSACTION : stock_ledger
    ITEM ||--o{ ITEM_ALLOCATION : allocated
    STUDENT o|--o{ ITEM_ALLOCATION : receives
    FACULTY_PROFILE o|--o{ ITEM_ALLOCATION : receives
    USER o|--o{ ITEM_ALLOCATION : sales_recipient
    USER ||--o{ SUPPORT_QUERY : raises
    USER o|--o{ SUPPORT_QUERY : assigned_to
    SUPPORT_QUERY ||--o{ SUPPORT_QUERY_MESSAGE : conversation
    USER ||--o{ SUPPORT_QUERY_MESSAGE : sends
    CHAT_ROOM }o--o{ USER : participants
    CHAT_ROOM ||--o{ MESSAGE : contains
    USER ||--o{ MESSAGE : sends
    MESSAGE }o--o{ USER : targeted_recipients
    MESSAGE ||--o{ MESSAGE_READ_RECEIPT : read_state
    USER ||--o{ MESSAGE_READ_RECEIPT : reads
    USER ||--o{ NOTIFICATION_HISTORY : receives
    USER o|--o{ AUDIT_LOG : actor
```

### Relationship details and caveats

- In Mermaid ERDs, `||` means exactly one, `o|` zero-or-one, `o{` zero-or-many, and `}o--o{` many-to-many. Optionality follows nullable foreign keys where represented.
- The diagrams are a selective view of actual model links, not a generated complete schema. Many models also point to `User`, `Branch`, `Organization`, or provide audit/history fields.
- `Admission.lead` is a nullable `OneToOneField`; an admission may originate without a lead. `AdmissionStatusHistory` is the explicit admission history table.
- `Student.admission` is `OneToOne`; `Student.user` is a `ForeignKey` in the current model, not a `OneToOneField`. `ParentLink` explicitly joins a student to a parent user.
- `StudentProfile` is a proxy model sharing the `Student` table.
- `BatchStudent` is an explicit join model between students and batches. `BatchFaculty` similarly joins faculty, batch, and optional subject.
- `Student` also has a nullable direct `batch` FK for the current batch, alongside `BatchStudent` enrollment rows.
- `EmployeeAttendanceRecord` has no database uniqueness constraint on `(user, date)` in the current model; multiple check-in records per employee/day are supported.
- `SessionReport.timetable_slot` is named as a timetable-slot link, but its current FK target is `batches.Subject`, not `batches.TimetableSlot`. The teaching workflow diagram treats a timetable slot as the operational plan; it should not be read as a direct database relation.
- `FinanceApplication` has a foreign key to `Admission`; the SchoFee IDs and course IDs it stores are external identifiers. `FinanceParticipant` and `FinanceDocument` are child records of the local finance application.
- `Payment` can point at an admission, student, student fee, and/or installment item; optionality allows different lifecycle stages. `Refund` is linked to a payment.
- `PaySlip` supports two payee shapes: `faculty` or `user`; business logic chooses one based on employee type. `Reimbursement` optionally links to the run and payslip.
- Employee payroll data is not one-to-one with employee attendance: it is computed from multiple source records. Likewise, faculty payroll uses session/scan/rate inputs.
- Some diagram edges express model links with more than one relation represented by the same model pair (for example `User` roles on `Lead` and `SupportQuery`); labels distinguish those relations.
- Branch and organization scoping are not present on every model in a uniform way. Follow the actual model and view filters for tenant/branch visibility.

## 5. Status and approval summary

| Process | Important state sequence / outcome |
|---|---|
| Lead | New lead → contact/follow-up/visit/interested/conversion or lost; stage/assignment changes have history records. |
| Admission | `form_pending` → `payment_pending` → `payment_submitted` / `approval_pending` → `approved` → `enrolled`; `rejected` is also available. Actual permitted transitions depend on endpoint and payment mode. |
| Student fee | `approval_pending` → `partial` / `paid` / `overdue`; recalculated from verified payment and completed refund data. |
| Installment plan | `pending_approval` → `approved` / `rejected` → `active` → `completed` as configured; plan approval threshold depends on the fee utility's course/level rules. |
| Payment | `approval_pending` → `level_1_approved` → `verified`, or direct to `verified`; can also be `rejected`. |
| Refund | `approval_pending` → `completed` or `rejected`; only completed refunds reduce the recalculated amount paid. |
| Reimbursement | `pending` → `approved_by_accountant` → `approved`, or `rejected`; endpoint permits direct/final approval according to role and current state. |
| Leave | `approval_pending` → approval stage(s) → approved, or rejected; approved balance updates feed payroll. |
| Student leave | `pending` → parent approval if student-submitted → admin `approved` or `rejected`; `cancelled` is available. |
| Course upgrade | `payment_pending` → `payment_submitted` → `completed`, or `cancelled`; transfer happens after fee payment verification. |
| Payroll | `draft` → `pending_approval` → `approved` → `disbursed`; exact allowable transitions and automatic draft recalculation are implemented in payroll views/utilities. |
| Item allocation | `pending` → `issued` → `returned` where the allocation approval path uses those states. Stock is also updated by `StockTransaction`. |
| Recheck | `approval_pending` → `approved` / `rejected` → `completed`; an open checker query may hold marking/payroll eligibility. |
| SchoFee finance | `INITIATED` → `DOCUMENTS_UPLOADED` → `STUDENT_CREATED` → `LOAN_CREATED` → optional `OTP_PENDING` → `VERIFIED`; API errors can leave it `FAILED` for resumable retry. |
| Sales attendance approval | `pending` → `cmo_approved` → `approved`, or direct super-admin approval / `rejected`. |

## 6. Source map and maintenance

These are the most useful source files for validating or updating this overview:

- Role/module policy: [`auth_user/permissions.py`](../auth_user/permissions.py), role fields in [`auth_user/models.py`](../auth_user/models.py)
- Lead and admission: [`leads/models.py`](../leads/models.py), [`onboarding/models.py`](../onboarding/models.py), [`onboarding/views.py`](../onboarding/views.py)
- Student and fees: [`students/models.py`](../students/models.py), [`fees/models.py`](../fees/models.py), [`fees/utils.py`](../fees/utils.py)
- Academic and attendance: [`batches/models.py`](../batches/models.py), [`faculty/models.py`](../faculty/models.py), [`attendance/models.py`](../attendance/models.py)
- Leave and payroll: [`leave/models.py`](../leave/models.py), [`payroll/models.py`](../payroll/models.py), [`payroll/views.py`](../payroll/views.py), [`payroll/utils.py`](../payroll/utils.py)
- Reimbursements and sales: [`reimbursements/models.py`](../reimbursements/models.py), [`reimbursements/views.py`](../reimbursements/views.py), [`leads/models.py`](../leads/models.py)
- Exams and results: [`exams/models.py`](../exams/models.py), [`results/models.py`](../results/models.py)
- SchoFee integration: [`schofee_finance/models.py`](../schofee_finance/models.py), [`schofee_finance/services/pipeline.py`](../schofee_finance/services/pipeline.py)
- Support and inventory: [`support/models.py`](../support/models.py), [`inventory/models.py`](../inventory/models.py)
- API root mounts: [`insight/urls.py`](../insight/urls.py)

When a workflow changes, update the corresponding module guide as well as this cross-module reference. If a diagram and an endpoint's role guard disagree, the endpoint/view and its tests are authoritative.
