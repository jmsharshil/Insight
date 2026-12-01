# Full Workflow Activity Diagram

This is the end-to-end activity across organization setup, inquiry, enrollment, education delivery, student assessment, finance and staff operations. The two lower paths run in parallel after the organization is configured.

```mermaid
flowchart TD
    START([Start]) --> ORG["Create organization and branch"]
    ORG --> STAFF["Create users, assign roles, branches and module access"]
    STAFF --> AUTH["User registers or signs in; OTP/password checks complete"]
    AUTH --> RBAC["Request passes authentication, module RBAC and endpoint role checks"]
    RBAC --> CONFIGACADEMIC
    RBAC --> CONFIGFEE
    RBAC --> CONFIGSTAFF

    subgraph STUDENT_PATH["Student acquisition and academic lifecycle"]
        INQUIRY["Capture inquiry as Lead"] --> ASSIGN["Assign lead to caller / sales / counsellor"]
        ASSIGN --> FOLLOW["Contact, record follow-up, visit and lead-stage changes"]
        FOLLOW --> OUTCOME{"Lead outcome"}
        OUTCOME -->|Lost| LOST["Mark lead lost"]
        OUTCOME -->|Interested / converted| ADMISSION["Create Admission and optional Lead link"]
        ADMISSION --> COMPLETE["Complete form and upload documents"]
        COMPLETE --> FEETYPE{"Payment type"}
        FEETYPE -->|Normal payment| BANK["Select fee structure and payment method"]
        FEETYPE -->|Finance| FINANCEAPP["Create or resume SchoFee FinanceApplication"]
        FINANCEAPP --> LOAN["Upload partner documents; create partner student and loan"]
        LOAN --> OTP{"Partner OTP / required actions complete?"}
        OTP -->|No| VERIFYOTP["Request and verify applicant / co-applicant OTP"]
        VERIFYOTP --> OTP
        OTP -->|Yes| BANK
        BANK --> METHOD{"Payment channel"}
        METHOD -->|Online| RP["Create payment link; applicant pays"]
        RP --> CALLBACK["Verify callback / signature"]
        METHOD -->|Cash / cheque / transfer| OFFLINE["Submit transaction evidence and payment proof"]
        CALLBACK --> PAYMENTREVIEW{"Payment verified / approval stage"}
        OFFLINE --> PAYMENTREVIEW
        PAYMENTREVIEW -->|Accountant Level 1| ADMAPPROVED["Level 1 payment check passes; no separate level1_approved status"]
        ADMAPPROVED --> SUPERFINAL["Super admin final admission approval"]
        PAYMENTREVIEW -->|Super admin finalizes eligible case| ENROLL["Admission status enrolled"]
        SUPERFINAL --> ENROLL
        PAYMENTREVIEW -->|Rejected / needs correction| PAYMENTFIX["Correct evidence, retry or reject admission"]
        PAYMENTFIX --> METHOD
        ENROLL --> USERCREATE["Create or update student and parent login accounts"]
        USERCREATE --> PROFILE["Create Student linked to Admission"]
        PROFILE --> ID["Create DigitalIDCard when photo exists"]
        PROFILE --> STUDENTFEE["Create StudentFee and installment plan"]
        PROFILE --> ASSIGNBATCH["Assign student to active batch"]
        CONFIGFEE --> STUDENTFEE
        CONFIGACADEMIC --> ASSIGNBATCH
        ASSIGNBATCH --> CLASS["Attend scheduled classes"]
        RBAC --> INQUIRY
        CLASS --> FACREPORT["Faculty submits SessionReport and covered chapters"]
        CLASS --> STUDLEAVEDEC{"Student leave requested?"}
        STUDLEAVEDEC -->|No| ATTMETHOD
        STUDLEAVEDEC -->|Yes| STUDLEAVE["Student or linked parent submits StudentLeaveApplication"]
        STUDLEAVE --> STUDLEAVEWHO{"Submitted by student?"}
        STUDLEAVEWHO -->|Yes| PARENTREVIEW["Linked parent approves or rejects"]
        STUDLEAVEWHO -->|No| STUDADMIN["Student-leave admin review"]
        PARENTREVIEW -->|Approved| STUDADMIN
        PARENTREVIEW -->|Rejected| CLASS
        STUDADMIN -->|Approved| CLASS
        STUDADMIN -->|Rejected| CLASS
        ATTMETHOD{"Attendance method"}
        ATTMETHOD -->|Faculty / admin| MANUAL["Record batch AttendanceRecord"]
        ATTMETHOD -->|Student QR| QR["Validate student, time, branch location, device and fee rules"]
        QR -->|Checks pass| QRATT["Write QRScanLog and AttendanceRecord"]
        QR -->|Check fails| QRBLOCK["Reject scan; record violation or fee block when applicable"]
        MANUAL --> PROGRESS["Track attendance and academic progress"]
        QRATT --> PROGRESS
        PROGRESS --> SCHEDULEEXAM["Schedule exam and configure papers / questions / rules"]
        SCHEDULEEXAM --> TAKEEXAM["Prepare seating; student starts online or sits offline exam"]
        TAKEEXAM --> EXAMCHECK{"Geo, screen and session checks pass?"}
        EXAMCHECK -->|No| EVENT["Record screen event / malpractice report for review"]
        EXAMCHECK -->|Yes| SUBMIT["Autosave and submit answers / paper"]
        SUBMIT --> MARK["Create/update MarkSheet; auto-mark or assign paper checker"]
        MARK --> QUERY{"Checker query or student recheck?"}
        QUERY -->|Yes| REVIEWQUERY["Authorized admin resolves query / approves recheck"]
        REVIEWQUERY --> MARK
        QUERY -->|No| PUBLISH{"Result release mode"}
        PUBLISH -->|Instant| RESULT["Publish eligible result"]
        PUBLISH -->|Manual| ADMINPUBLISH["Authorized user reviews and publishes result"]
        ADMINPUBLISH --> RESULT
        RESULT --> RESULTVIEW["Student / parent views result"]
        RESULTVIEW --> UPGRADE{"Course upgrade requested?"}
        UPGRADE -->|No| STUDENTEND["Continue studies / lifecycle"]
        UPGRADE -->|Yes| UPFEE["Create or link CourseUpgrade fee"]
        UPFEE --> UPVERIFY{"Upgrade fee verified?"}
        UPVERIFY -->|No| UPPAY["Submit payment / proof"]
        UPPAY --> UPVERIFY
        UPVERIFY -->|Yes| NEWBATCH["Resolve new course batch and complete upgrade"]
        NEWBATCH --> STUDENTEND
    end

    subgraph STAFF_PATH["Staff, sales, leave and monthly compensation"]
        SHIFT["Employee starts shift"] --> EMPATT["Record EmployeeAttendanceRecord check-in/out"]
        CONFIGSTAFF --> SHIFT
        RBAC --> SHIFT
        EMPATT --> LATE{"Late / missing time or correction?"}
        LATE -->|Yes| LATELOG["Create LateEntryRecord / manager correction"]
        LATE -->|No| WORKDAY["Record work activity"]
        LATELOG --> WORKDAY
        WORKDAY --> STAFFLEAVE{"Leave requested?"}
        STAFFLEAVE -->|Yes| LEAVEREQ["Submit LeaveApplication"]
        LEAVEREQ --> LEAVEREVIEW["Role-routed approvers review"]
        LEAVEREVIEW -->|Approved| LEAVEINPUT["Update leave balance and payroll inputs"]
        LEAVEREVIEW -->|Rejected| WORKDAY
        STAFFLEAVE -->|No| PAYINPUT["Attendance and work data available for payroll"]
        LEAVEINPUT --> PAYINPUT
        WORKDAY -->|Faculty work| FACINPUT["Session reports, QR scans and extra-hours requests"]
        WORKDAY -->|Sales work| SALESPLAN["Create SalesDailyPlan and SalesDailyActivity"]
        SALESPLAN --> PHOTO["Submit visit, selfie and odometer evidence"]
        PHOTO --> SALESATT{"Sales attendance approval"}
        SALESATT -->|CMO then super admin, or super admin directly| SALESMARK["Update sales attendance approval status"]
        SALESATT -->|Rejected| SALESFIX["Correct evidence and resubmit"]
        SALESFIX --> PHOTO
        SALESMARK --> PAYINPUT
        PHOTO --> ODOMETER["Review and approve / reject OdometerReading"]
        FACINPUT --> PAYINPUT
        ODOMETER --> PAYINPUT
        PAYINPUT --> CLAIM{"Reimbursement submitted?"}
        CLAIM -->|Yes| CLAIMREVIEW["Accountant / super admin reviews proof"]
        CLAIMREVIEW -->|Approved| CLAIMINPUT["Approved reimbursement linked to payroll"]
        CLAIMREVIEW -->|Rejected| CLAIMEND["Return rejection reason"]
        CLAIM -->|No| GENERATE["Accountant / super admin generates monthly PayrollRun"]
        CLAIMINPUT --> GENERATE
        GENERATE --> COMPUTE["Compute PaySlip by employee type and eligible source data"]
        COMPUTE --> DRAFT["Review draft, deductions, bonuses and approved expense inputs"]
        DRAFT --> APPROVE{"Payroll approver"}
        APPROVE -->|Branch manager / super admin approves| DISBURSE["Accountant / super admin disburses run"]
        APPROVE -->|Changes needed| DRAFT
        DISBURSE --> LOCK["Mark run / payslips disbursed and notify employees"]
        LOCK --> STAFFEND["Employee views payslip"]
    end

    STAFF --> SUPPORT["Support, chat, notifications and audit trail available throughout"]
    LOST --> SUPPORT
    STUDENTEND --> SUPPORT
    STAFFEND --> SUPPORT
    SUPPORT --> END([End / ongoing service])
```

## Notes

- The top-level branch is explicit: student operations and employee/payroll operations are related but distinct workflows.
- The flow includes only implemented cross-domain handoffs; it is not a page-navigation diagram.
- Several decision paths are branch-scoped and endpoint-guarded. Use the role-specific and module-specific diagrams for each local path.
