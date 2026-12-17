# Course Upgrade (CSEET → CS Executive → CS Professional) — Full Workflow & API Guide

This document describes the payment-gated workflow for upgrading an enrolled student along the CS course progression path (**CSEET → CS Executive** and **CS Executive → CS Professional**), including automatic batch resolution/creation upon payment confirmation.

### Supported Progression Paths
| Current `student.course` | Next `to_course` | Allowed `group_module` | Allowed `batch_attempt` |
| :--- | :--- | :--- | :--- |
| `cseet` | `cs_executive` | `both`, `full`, `all`, `module_1`, `module_2` | `june`, `dec` |
| `cs_executive` | `cs_professional` | `both`, `full`, `all`, `module_1`, `module_2`, `module_3` | `june`, `dec` |
| `cs_professional` | *(none — highest level)* | — | — |

### Dual-Batch & Batch Activation Rules
- **Payment gate:** New target-course batch assignment happens only after **at least one verified / approved / credited payment** is recorded on the upgrade fee.
- **Dual-batch mode (when current batch is still active & running, `is_active=True` and `end_date >= today`):**
  - The student stays on their **current running batch and course** (`student.batch`, `student.current_batch_name`, `student.course` remain unchanged).
  - The student is simultaneously enrolled in **both** batches via `BatchStudent`, and Student APIs (`GET /api/v1/students/`, `GET /api/v1/students/<id>/`, `GET /api/v1/students/<id>/profile/`) return both batches in `enrolled_batches` (`is_primary: true/false`).
  - Once the old batch finishes (`end_date < today`) or is manually deactivated (`PATCH /api/v1/batches/<id>/` with `{"is_active": false}`), `student.course` and `student.batch` automatically promote to the upgraded course & batch.
- **New upgrade batch activation:**
  - Newly auto-created upgrade batches start with `is_active=False`.
  - They **auto-activate on `start_date`** via the hourly `auto_activate_scheduled_batches` scheduler task ([batches/tasks.py](file:///d:/Insight/batches/tasks.py)).
  - Staff can also **manually activate** them anytime via `PATCH /api/v1/batches/<batch_id>/` with `{"is_active": true}`.

---

## 1. End-to-End Workflow Diagram

```mermaid
flowchart TD
    Start(["Enrolled Student on 'cseet' or 'cs_executive'"]) --> InitReq["POST /api/v1/students/{id}/upgrade-course/"]

    InitReq --> RoleCheck{"Allowed Role?\n(student or linked parents only;\nscoped via _get_student)"}
    RoleCheck -- No --> Err403["403 Forbidden / 404 Not Found"]
    RoleCheck -- Yes --> ValidCheck{"course in ('cseet', 'cs_executive')\nAND valid next to_course\nAND no pending CourseUpgrade?"}
    ValidCheck -- No --> Err400A["400 Bad Request"]
    ValidCheck -- Yes --> FeeResolve{"Matching target-course\nFeeStructure found?"}
    FeeResolve -- No --> Err400B["400 Bad Request"]
    FeeResolve -- Yes --> CreateFee["Create StudentFee (approval_pending)\n+ InstallmentPlan + InstallmentItem"]

    CreateFee --> PreBatch["Check existing active target-course Batch\nwith capacity (optional preview link)"]
    PreBatch --> CreateUpgrade["Create CourseUpgrade\n(status = 'payment_pending')\nStudent STILL on current course"]

    CreateUpgrade --> Choice{"Next Action"}

    %% Cancel branch
    Choice -- Cancel --> CancelReq["POST .../upgrade-course/{upgrade_id}/cancel/"]
    CancelReq --> HasVerified{"Verified / Approved / Credited\nPayment exists?"}
    HasVerified -- Yes --> ErrCancel["400 Bad Request"]
    HasVerified -- No --> MarkCancel["CourseUpgrade.status = 'cancelled'\nDelete StudentFee if 0 payments"]

    %% Path A: Standard Payment Flow
    Choice -- "Path A: Fees / Razorpay Flow" --> PaySubmit["Record Payment\nPOST /api/v1/payments/\nor /api/v1/fees/my-fees/ or Razorpay"]
    PaySubmit --> PendingSig["fees/signals.py: payment_status_changed\nCourseUpgrade -> 'payment_submitted'\nStudent STILL on current course"]
    PendingSig --> VerifyPay["Verify Payment\nPOST /api/v1/payments/{payment_id}/verify/\nor Razorpay Webhook -> verified / approved / credited"]
    VerifyPay --> VerifySig["fees/signals.py: payment_status_changed\nupdate_student_fee_status()\n-> StudentService.complete_upgrade()"]

    %% Path B: Complete Endpoint
    Choice -- "Path B: Complete Endpoint" --> CompleteReq["POST .../upgrade-course/{upgrade_id}/complete/"]
    CompleteReq --> InlineCheck{"payment_mode\nprovided inline?"}
    InlineCheck -- Yes --> VerifierRole{"super_admin or\naccountant?"}
    VerifierRole -- No --> Err403B["403 Forbidden"]
    VerifierRole -- Yes --> CreateVerifiedPay["Create Payment(status = 'verified')\n-> fires Signal -> complete_upgrade()"]
    InlineCheck -- No --> CheckPaid{"Final approved Payment\nexists on fee?"}
    CheckPaid -- No --> ErrUnpaid["400 Bad Request:\nPayment not verified yet"]
    CheckPaid -- Yes --> RunComplete["StudentService.complete_upgrade()"]

    %% Completion & Batch Auto-Creation
    VerifySig --> LockRow["Lock CourseUpgrade row\n(select_for_update of='self')"]
    CreateVerifiedPay --> LockRow
    RunComplete --> LockRow

    LockRow --> BatchLookup{"Active target-course Batch\nfor branch/attempt/module/year\nwith room exists?"}
    BatchLookup -- Yes --> ReuseBatch["Use Existing Target-Course Batch"]
    BatchLookup -- No --> AutoCreateBatch["Increment BatchSequenceCounter\nCompute ICSI dates (get_batch_dates)\nCreate new Batch (is_auto_created = True)"]

    ReuseBatch --> DoTransfer["Update Student:\ncourse = upgrade.to_course,\ngroup_module, batch_attempt,\nbatch, current_batch_name"]
    AutoCreateBatch --> DoTransfer

    DoTransfer --> EnrolHistory["Create/Get BatchStudent\nLog BatchHistory entry\nCourseUpgrade.status = 'completed'"]
    EnrolHistory --> Done(["Upgrade Complete"])
```

---

## 2. State Lifecycle Diagram

```mermaid
stateDiagram-v2
    [*] --> payment_pending : Initiate Upgrade (StudentFee created)
    payment_pending --> payment_submitted : Pending / Level-1 Payment recorded
    payment_pending --> completed : Verified Payment (signal or inline confirm)
    payment_submitted --> completed : Payment verified (Accountant/Super Admin or Razorpay)
    payment_pending --> cancelled : Cancel Upgrade (deletes fee if 0 payments)
    payment_submitted --> cancelled : Cancel Upgrade (blocked if any verified payment exists)
    completed --> [*]
    cancelled --> [*]
```

---

## 3. Sequence Diagram (API + Signals)

```mermaid
sequenceDiagram
    actor StuParent as Student / Linked Parent
    actor Verifier as Accountant / Super Admin
    participant StuAPI as students.views
    participant Svc as StudentService
    participant FeeAPI as fees.views
    participant Sig as fees.signals
    participant DB as PostgreSQL (Insight)

    StuParent->>StuAPI: POST /api/v1/students/{id}/upgrade-course/
    StuAPI->>Svc: initiate_upgrade(...)
    Svc->>DB: Create StudentFee + InstallmentPlan + InstallmentItem
    Svc->>DB: Create CourseUpgrade (status='payment_pending')
    StuAPI-->>StuParent: 201 Created (upgrade_id, fee_id, fee_total)

    Note over StuParent,DB: Student remains on current course until payment is verified

    alt Path A — Standard Fees / Razorpay Flow
        StuParent->>FeeAPI: POST /api/v1/payments/ or /api/v1/fees/my-fees/ or Razorpay link
        FeeAPI->>DB: Save Payment (status='approval_pending')
        DB-->>Sig: post_save(Payment)
        Sig->>DB: CourseUpgrade.status = 'payment_submitted'
        Verifier->>FeeAPI: POST /api/v1/payments/{pid}/verify/ (verified / approved / credited) or Razorpay webhook
        FeeAPI->>DB: Payment marked final approved (skips old Admission history)
        DB-->>Sig: post_save(Payment)
        Sig->>DB: update_student_fee_status()
        Sig->>Svc: complete_upgrade(upgrade)
    else Path B — Complete Endpoint with Inline Payment Confirmation
        Verifier->>StuAPI: POST /api/v1/students/{id}/upgrade-course/{uid}/complete/ {"payment_mode": "cash"}
        StuAPI->>DB: Create Payment(status='verified')
        DB-->>Sig: post_save(Payment) -> complete_upgrade(upgrade)
    end

    Svc->>DB: Check/Find active target-course Batch with capacity
    opt No matching batch or all batches full
        Svc->>DB: Increment BatchSequenceCounter & create new Batch (is_auto_created=True)
    end
    Svc->>DB: Update Student (course=upgrade.to_course, batch, current_batch_name)
    Svc->>DB: Enrol BatchStudent + Insert BatchHistory + CourseUpgrade(status='completed')
```

---

## 4. API Endpoints Reference

### 4.1 Initiate Course Upgrade
- **Endpoint:** `POST /api/v1/students/<uuid:student_id>/upgrade-course/`
- **Allowed Roles:** `student` (own profile only), `parents` (linked child via `ParentLink` only) — staff/admin roles receive `403 Forbidden`.
- **Content-Type:** `multipart/form-data` *(when uploading `result_document`)* or `application/json`
- **Request Fields:**
  ```json
  {
    "to_course": "cs_professional",
    "group_module": "all",
    "batch_attempt": "dec",
    "attempt_year": 2027,
    "fee_structure_id": null,
    "batch_id": null,
    "result_document": "<PDF / JPG / PNG file, max 5MB>",
    "notes": "Cleared CS Executive both modules"
  }
  ```
  - `to_course` *(optional)*: `"cs_executive"` or `"cs_professional"`. Auto-inferred from `student.course` when omitted (`cseet → cs_executive`, `cs_executive → cs_professional`). Passing a mismatched target (e.g., skipping from `cseet` directly to `cs_professional`) returns `400 Bad Request`.
  - `group_module` *(required)*: `"both"`, `"full"`, `"all"`, `"module_1"`, `"module_2"`, `"module_3"`
  - `batch_attempt` *(required)*: `"june"`, `"dec"`
  - `attempt_year` *(optional integer, alias `year`)*: target exam year (e.g. `2027`, range `2020–2100`); auto-calculated from ICSI deadlines if omitted
  - `fee_structure_id` *(optional UUID)*: override automatic target-course `FeeStructure` lookup
  - `batch_id` *(optional UUID)*: preferred target-course `Batch`
  - `result_document` *(optional file)*: uploaded passing result/marksheet (`application/pdf`, `image/jpeg`, `image/png`; max 5MB)
  - `notes` *(optional string)*
- **Response (`201 Created`):**
  ```json
  {
    "success": true,
    "message": "Course upgrade initiated. Please confirm/verify the upgrade fee payment to complete the transfer to CS Professional.",
    "data": {
      "id": "uuid",
      "student_id": "uuid",
      "student_name": "Student Tester",
      "student_adm_no": "ADM-2026-000001",
      "from_course": "cs_executive",
      "to_course": "cs_professional",
      "group_module": "all",
      "batch_attempt": "dec",
      "attempt_year": 2027,
      "new_batch_id": null,
      "new_batch_name": null,
      "status": "payment_pending",
      "status_display": "Payment Pending",
      "fee_id": "uuid",
      "fee_total": "45000.00",
      "fee_paid": "0.00",
      "fee_status": "approval_pending",
      "result_document": "https://.../media/students/ADM-2026-000001/upgrade_results/result.pdf",
      "result_document_url": "https://.../media/students/ADM-2026-000001/upgrade_results/result.pdf",
      "initiated_by_name": "Student Tester",
      "completed_by_name": null,
      "initiated_at": "2026-12-16T12:00:00+05:30",
      "completed_at": null,
      "notes": "Cleared CS Executive both modules"
    }
  }
  ```

---

### 4.2 Confirm Payment & Complete Upgrade
- **Endpoint:** `POST /api/v1/students/<uuid:student_id>/upgrade-course/<uuid:upgrade_id>/complete/`
- **Allowed Roles:** `student` (own profile), `parents` (linked child), `super_admin`, `accountant` *(inline `payment_mode` confirmation is strictly restricted to `super_admin` and `accountant`; students/parents can only trigger completion if payment is already verified/approved/credited)*
- **Request Body Option A (payment already verified/approved/credited via `/api/v1/payments/` or Razorpay):**
  ```json
  {}
  ```
- **Request Body Option B (record + verify payment inline & complete):**
  ```json
  {
    "payment_mode": "cash",
    "amount": 45000,
    "transaction_ref": "CASH-2026-01",
    "payment_date": "2026-12-16",
    "note": "Paid at branch counter"
  }
  ```
  - `payment_mode`: `"cash"`, `"online"`, `"cheque"`, `"dd"`, `"upi"`
  - `amount` *(optional)*: defaults to `student_fee.amount_due`
  - `result_document` *(optional file via `multipart/form-data`)*: upload or replace the previous course's passing result/marksheet (PDF, JPG, PNG; max 5MB)
- **Behavior:**
  - Returns `400 Bad Request` if no final approved payment (`verified`, `approved`, or `credited`) exists on `student_fee` and `payment_mode` is not supplied.
  - Otherwise transfers the student to `upgrade.to_course` (`cs_executive` or `cs_professional`), assigns an existing batch with capacity or auto-creates one, logs `BatchHistory`, and returns `200 OK`.

---

### 4.3 Cancel Pending Upgrade
- **Endpoint:** `POST /api/v1/students/<uuid:student_id>/upgrade-course/<uuid:upgrade_id>/cancel/`
- **Allowed Roles:** `student` (own profile only), `parents` (linked child only) — staff/admin roles receive `403 Forbidden`.
- **Request Body:**
  ```json
  {
    "reason": "Student deferred admission to next cycle"
  }
  ```
- **Behavior:**
  - Blocked if `status` is already `completed`/`cancelled` or if a final approved payment (`verified`, `approved`, `credited`) exists on `student_fee`.
  - Sets `status = "cancelled"` and deletes the linked `StudentFee` if zero payments exist against it.

---

### 4.4 Upgrade History
- **Endpoint:** `GET /api/v1/students/<uuid:student_id>/upgrade-history/`
- **Behavior:** Returns all `CourseUpgrade` records for the student ordered newest-first (including multi-stage upgrades such as `cseet → cs_executive` followed by `cs_executive → cs_professional`), with batch and fee summary fields.

---

## 5. Key Implementation Files

| Component | File | Purpose |
| :--- | :--- | :--- |
| Model | `students/models.py` | `CourseUpgrade` model (`student_course_upgrades` table) |
| Migration | `students/migrations/0004_courseupgrade.py`, `0007_courseupgrade_result_document.py` | Schema migrations for `CourseUpgrade` and `result_document` |
| Service | `students/utils.py` | `StudentService.initiate_upgrade`, `complete_upgrade`, `cancel_upgrade`, `_resolve_upgrade_course`, `_resolve_or_create_upgrade_batch` |
| Serializers | `students/serializers.py` | `CourseUpgradeInitiateSerializer`, `CourseUpgradeCompleteSerializer`, `CourseUpgradeReadSerializer`, `CourseUpgradeCancelSerializer` |
| Views & URLs | `students/views.py`, `students/urls.py` | Upgrade initiate, complete, cancel, and history endpoints |
| Signal Hook | `fees/signals.py` | Auto-updates `payment_submitted` on pending payment & auto-runs `complete_upgrade()` on payment verification/approval/credit |
| Verify Guard | `fees/views.py` | Prevents `PaymentVerifyView` from mutating historical `Admission` payment history on upgrade fees |
