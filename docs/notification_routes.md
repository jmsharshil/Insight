# Notification Routes Reference

This document lists **every notification** sent across the Insight backend — both those **with a route** and those **without a route** — and shows the exact `route` value returned by `NotificationHistorySerializer.get_route()`.


---

## All Notifications (With & Without Route)

| # | Module | Notification / Event | Recipients | Route Status | API `route` Returned | Source |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Attendance** | Employee attendance violation (`late_entry`, `no_show`, `missing_checkout`) | Employee, `super_admin`, `branch_manager`, `admin_senior_executive`, `admin_executive` | Yes (Explicit URL) | `/attendance/violations` | `attendance/notifications.py:542-576` |
| 2 | **Attendance / Sales** | Sales activity violation (`sales_check_in_selfie`, `sales_missing_photo`) | Employee, `super_admin`, `branch_manager`, `admin_senior_executive`, `admin_executive` | Yes (Explicit URL) | `/attendance/violations` | `attendance/notifications.py:542-576` |
| 3 | **Attendance** | Student not checked in after 30 min | Admins | Fallback (`type`) | `checkin_delay_30` | `attendance/tasks.py:148` |
| 4 | **Attendance** | Student attendance marked | Student, Parent | No | `""` | `attendance/notifications.py:43-58` |
| 5 | **Attendance** | Student QR check-in / check-out | Parent | No | `""` | `attendance/notifications.py:94` |
| 6 | **Attendance** | Student missing check-in / check-out | Student, Parent | No | `""` | `attendance/notifications.py:155-175` |
| 7 | **Attendance** | Student low attendance warning / alert | Student, Parent | No | `""` | `attendance/notifications.py:202-217` |
| 8 | **Attendance** | Student attendance violation | Student, Parent | No | `""` | `attendance/notifications.py:243-257` |
| 9 | **Attendance** | Student attendance corrected | Student | No | `""` | `attendance/notifications.py:281` |
| 10 | **Attendance** | Employee attendance marked | Employee | No | `""` | `attendance/notifications.py:298` |
| 11 | **Attendance** | Faculty check-in / check-out & attendance marked | Faculty, `super_admin` | Yes (Explicit URL for `super_admin`) | `/attendance/faculty` | `attendance/notifications.py:289-375` |
| 12 | **Auth** | Test notification (`TestNotificationAPIView`) | Requesting user | Fallback (`type`) | `test_notification` | `auth_user/views.py:990` |
| 13 | **Batches** | Timetable published | Faculty, Students, Parents | Fallback (`type`) | `timetable_publish` | `batches/views.py:1982-1992` |
| 14 | **Chat** | New chat message | Target users or room participants | Yes (Explicit URL) | `/chat/{room_id}` | `chat/notifications.py:333-345` |
| 15 | **Chat / WhatsApp** | Queued WhatsApp history log (`_record_history`) | Recipient user | No | `""` | `chat/notifications.py:688-698` |
| 16 | **Exams** | Action required: upload exam materials | Faculty | No | `""` | `exams/services.py:44` |
| 17 | **Exams** | New exam scheduled | Students / Parents | No | `""` | `exams/services.py:67` |
| 18 | **Exams** | Assigned to exam | Faculty / Invigilators | No | `""` | `exams/services.py:93` |
| 19 | **Exams** | Exam reminder / Exam duty reminder / Urgent submit materials | Students, Faculty | No | `""` | `exams/services.py:155-197` |
| 20 | **Exams** | Material upload reminder | Faculty | No | `""` | `exams/tasks.py:241`, `exams/emails.py:224` |
| 21 | **Exams** | Paper assigned for checking | Checker | No | `""` | `exams/emails.py:63`, `exams/utils.py:302` |
| 22 | **Exams** | Answer key available | Checker | No | `""` | `exams/emails.py:105` |
| 23 | **Exams** | Action required: collect papers | Checker | No | `""` | `exams/emails.py:138` |
| 24 | **Exams** | Recheck request | Admin / Checker | No | `""` | `exams/emails.py:315` |
| 25 | **Fees** | Payment approval required | `super_admin`, `branch_manager` | No | `""` | `fees/services.py:182`, `fees/views.py:831` |
| 26 | **Fees** | Pending payment approvals reminder | `super_admin`, `branch_manager` | No | `""` | `fees/services.py:301` |
| 27 | **Fees** | Cash payment received — approval required | `super_admin` | No | `""` | `fees/views.py:1127` |
| 28 | **Fees** | Admission payment ready for final approval | `super_admin` | No | `""` | `fees/views.py:1689` |
| 29 | **Fees** | Remaining fee payment proof submitted | `accountant`, `super_admin` | No | `""` | `fees/views.py:3001` |
| 30 | **Inventory** | Inventory allocated / issued | Sales user, Student, Parent, Faculty | Yes (Explicit URL) | `/inventory/allocations/{allocation.id}` | `inventory/views.py:374-435` |
| 31 | **Inventory** | Inventory allocated (role broadcast) | `super_admin` | No | `""` | `inventory/views.py:367` |
| 32 | **Inventory** | Low stock forecast alert | Admins | No | `""` | `inventory/services.py:31` |
| 33 | **Leads** | Lead auto-converted to admission (inquiry form) | `super_admin`, `branch_manager`, `front_desk`, `admin_executive`, `counsellor`, assigned counsellor | Yes (Explicit URL) | `/insight/admissions/{adm_code}` | `leads/utils.py:300-337` |
| 34 | **Leads** | Lead reassigned | New assignee, previous assignee, managers & admins | Yes (Explicit URL) | `/leads/{lead.id}` | `leads/views.py:2293-2370` |
| 35 | **Leads** | Lead assigned (`LeadAssignView`) | Assigned counsellor / user | Yes (Explicit URL) | `/leads/{lead.id}` | `leads/views.py:2628-2636` |
| 36 | **Leads** | New lead assignment signal (`notify_new_lead_assignment`) | Assigned counsellor / user | Fallback (`type`) | `lead_assigned` | `leads/signals.py:100` |
| 37 | **Leads** | New non-inquiry lead received | `super_admin`, `branch_manager`, `front_desk`, `admin_executive` | No | `""` | `leads/views.py:1961` |
| 38 | **Leads** | Lead follow-up reminders (tomorrow / in 2 hours / overdue) | Assigned user | No | `""` | `leads/services.py:47-70` |
| 39 | **Sales** | Odometer reading approved | Submitting sales user | Yes (Explicit URL) | `/sales/odometer-readings/{reading.id}` | `leads/views.py:1424-1436` |
| 40 | **Sales** | Odometer reading rejected | Submitting sales user | Yes (Explicit URL) | `/sales/odometer-readings/{reading.id}` | `leads/views.py:1485-1498` |
| 41 | **Sales** | Sales plan reminders (scheduled) | Sales user | Fallback (`type`) | `sales_plan_reminder` | `leads/tasks.py:58-175` |
| 42 | **Sales** | Custom sales plan reminders | Sales user | Fallback (`type`) | `sales_plan_custom_reminder` | `leads/tasks.py:276` |
| 43 | **Sales** | Sales attendance approval request / CMO approved to super admins | Approvers / `super_admin` | Fallback (`type`) | `sales_attendance_approval` | `leads/utils.py:754-799` |
| 44 | **Sales** | Monthly travel expense / odometer approved | Sales user | Fallback (`type`) | `monthly_odometer_approved` | `leads/views.py:1679` |
| 45 | **Sales** | Monthly odometer rejected | Sales user | Fallback (`type`) | `monthly_odometer_rejected` | `leads/views.py:1785` |
| 46 | **Sales** | Sales attendance approved / rejected | Applicant | No | `""` | `leads/utils.py:1013-1056` |
| 46b | **Sales** | Sales event created / updated / cancelled by employee | `super_admin` | Yes (Explicit URL) | `/crm?tab=field-activities` | `leads/utils.py:notify_sales_event_change`, `leads/views.py` |
| 47 | **Leave** | New public holiday(s) created / Excel uploaded | Users | Fallback (`type`) | `public_holiday` | `leave/views.py:1194`, `leave/views.py:1462` |
| 48 | **Leave** | Half-day auto-deducted (late entry milestone) | Employee | No | `""` | `leave/utils.py:240` |
| 49 | **Leave** | Employee leave request pending approval (Step 1) | Approver | No | `""` | `leave/views.py:361` |
| 50 | **Leave** | Employee leave awaiting approval (Step 2) | Branch Manager | No | `""` | `leave/views.py:655`, `leave/utils.py:1339` |
| 51 | **Leave** | Employee leave approved / rejected (API & WhatsApp) | Applicant | No | `""` | `leave/views.py:532`, `leave/views.py:755`, `leave/utils.py:800`, `leave/utils.py:1119` |
| 52 | **Leave** | Student leave — parent approval needed | Parent | No | `""` | `leave/views.py:1815` |
| 53 | **Leave** | Student leave — new application by parent / ready for admin approval | Admin | No | `""` | `leave/views.py:1844`, `leave/views.py:1951`, `leave/utils.py:523` |
| 54 | **Leave** | Student leave approved / rejected (by parent or admin) | Student, Parent | No | `""` | `leave/views.py:2025-2127`, `leave/utils.py:586` |
| 55 | **Onboarding** | New admission completed / enrolled | `super_admin`, `branch_manager`, `admin_senior_executive`, `accountant`, `counsellor`, assigned counsellor | Yes (Explicit URL) | `/students/{student.id}` | `onboarding/notifications.py:818-851` |
| 56 | **Onboarding** | Admission payment proof submitted (Level 1) | `accountant` | No | `""` | `onboarding/utils.py:927` |
| 57 | **Onboarding** | Admission payment ready for final approval (Level 2) | `super_admin` | No | `""` | `onboarding/views.py:1616`, `onboarding/notifications.py:648` |
| 58 | **Payroll** | Payroll approved | Generator | No | `""` | `payroll/views.py:804` |
| 59 | **Payroll** | Payslip ready | Employee / Faculty | No | `""` | `payroll/views.py:877` |
| 60 | **Reimbursements** | New reimbursement claim submitted | Approvers | Yes (Explicit URL) | `/reimbursements/{reimbursement.id}` | `reimbursements/views.py:140-178` |
| 61 | **Reimbursements** | Reimbursement claim updated | Approvers | Yes (Explicit URL) | `/reimbursements/{updated.id}` | `reimbursements/views.py:258-300` |
| 62 | **Reimbursements** | Reimbursement approved (API & WhatsApp) | Claimant | Yes (Explicit URL) | `/reimbursements/{reimb.id}` | `reimbursements/views.py:392-406`, `reimbursements/utils.py:589-603` |
| 63 | **Reimbursements** | Reimbursement verified by accountant (API & WhatsApp) | Claimant | Yes (Explicit URL) | `/reimbursements/{reimb.id}` | `reimbursements/views.py:451-465`, `reimbursements/utils.py:664-678` |
| 64 | **Reimbursements** | Reimbursement pending final approval (API & WhatsApp) | Final approvers (`super_admin`) | Yes (Explicit URL) | `/reimbursements/{reimb.id}` | `reimbursements/views.py:477-491`, `reimbursements/utils.py:686-700` |
| 65 | **Reimbursements** | Reimbursement rejected (API & WhatsApp) | Claimant | Yes (Explicit URL) | `/reimbursements/{reimb.id}` | `reimbursements/views.py:567-581`, `reimbursements/utils.py:522-536` |
| 66 | **Results** | Exam result published | Students, Parents | Fallback (`type`) | `exam_result` | `results/utils.py:27-76` |
| 67 | **Support** | New support query created | Support staff / Admins | Yes (Explicit URL) | `/queries` | `support/views.py:45-55` |
| 68 | **Support** | Support query resolved | Query creator | Yes (Explicit URL) | `/queries/{query.id}` | `support/views.py:85-95` |
| 69 | **Support** | New reply to support query | Query creator / Support staff | Yes (Explicit URL) | `/queries/{query.id}` | `support/views.py:132-150` |
| 70 | **Support** | Support query forwarded | Target support user | Yes (Explicit URL) | `/queries/{query.id}` | `support/views.py:175-185` |

---

## Super Admin Notification Restriction Policy

`super_admin` users are restricted across **all channels** (in-app history/popup, FCM push, email, and WhatsApp) to receive **only** these 8 notification categories (plus account authentication OTP / password set-reset):

1. **Employee & sales violations** (`employee_violation` — attendance & sales activity violations)
2. **Faculty attendance** (`faculty_checkin`, `faculty_checkout`, `faculty_attendance`)
3. **Reimbursements** (`reimbursement_*` / `reimbursement_id`)
4. **Employee leave** (`leave_id` — excludes student leave and public holidays)
5. **Chat** (`chat` / `new_message`)
6. **Inventory** (`inventory` — allocations and low-stock forecast alerts)
7. **Support** (`support` — query created, resolved, reply, forwarded)
8. **Sales event creation & changes by employees** (`sales_event_created`, `sales_event_updated`, `sales_event_cancelled`)

All other notifications (fees, admissions/onboarding, leads, sales attendance approvals, sales reminders, odometer, student attendance/leave, public holidays, exams, results, timetable, payroll/payslips) are blocked for `super_admin` across all channels and filtered out of `NotificationHistory` APIs.

## Resolved Backend Route Fallbacks (`resolve_notification_route`)

When no explicit relative path (`/...`) is provided, both `send_fcm_notification()` and `NotificationHistorySerializer.get_route()` resolve relative frontend paths (never attaching a frontend base URL):

| Event / Key | Resolved `route` |
| :--- | :--- |
| `checkin_delay_30` | `/attendance` |
| `timetable_publish` | `/timetable` |
| `lead_assigned`, `lead_transferred` | `/crm` |
| `sales_plan_reminder`, `sales_plan_custom_reminder`, `sales_attendance_approval`, `sales_event_*` | `/crm?tab=field-activities` |
| `monthly_odometer_approved`, `monthly_odometer_rejected` | `/payroll?tab=odometer` |
| `public_holiday` | `/leave` |
| `exam_result` | `/results` |
| `test_notification` | `""` (no navigation) |
| Fallback by `notification_type` | `admission` → `/students`, `attendance` → `/attendance`, `timetable` → `/timetable`, `chat` → `/chat`, `exam` → `/exams`, `fees` → `/fees`, `inventory` → `/inventory`, `leads` → `/crm`, `leave` → `/leave`, `payroll` → `/payroll`, `results` → `/results`, `sales` → `/crm?tab=field-activities`, `support` → `/support`, `system` / `authentication` → `""` |

---

## Summary Counts

| Route Status | Count |
| :--- | :-: |
| **Yes (Explicit URL)** | 20 |
| **Fallback (`type` string)** | 11 |
| **No (`""`)** | 39 |
| **Total** | **70** |
