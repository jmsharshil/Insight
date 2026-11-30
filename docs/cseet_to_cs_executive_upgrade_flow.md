# CSEET to CS Executive Course Upgrade — Full Workflow & API Guide

This document describes the payment-gated workflow for upgrading an enrolled **CSEET** student to **CS Executive**, including automatic batch resolution/creation upon payment confirmation.

---

## 1. End-to-End Workflow Diagram

```mermaid
flowchart TD
    Start(["Enrolled Student on course = 'cseet'"]) --> InitReq["POST /api/v1/students/{id}/upgrade-course/"]

    InitReq --> RoleCheck{"Allowed Role?\n(student or linked parents only;\nscoped via _get_student)"}
    RoleCheck -- No --> Err403["403 Forbidden / 404 Not Found"]
    RoleCheck -- Yes --> ValidCheck{"course == 'cseet' AND\nno pending CourseUpgrade?"}
    ValidCheck -- No --> Err400A["400 Bad Request"]
    ValidCheck -- Yes --> FeeResolve{"Matching CS Executive\nFeeStructure found?"}
    FeeResolve -- No --> Err400B["400 Bad Request"]
    FeeResolve -- Yes --> CreateFee["Create StudentFee (approval_pending)\n+ InstallmentPlan + InstallmentItem"]

    CreateFee --> PreBatch["Check existing active CS Exec Batch\nwith capacity (optional preview link)"]
    PreBatch --> CreateUpgrade["Create CourseUpgrade\n(status = 'payment_pending')\nStudent STILL on 'cseet'"]

    CreateUpgrade --> Choice{"Next Action"}

    %% Cancel branch
    Choice -- Cancel --> CancelReq["POST .../upgrade-course/{upgrade_id}/cancel/"]
    CancelReq --> HasVerified{"Verified Payment\nexists?"}
    HasVerified -- Yes --> ErrCancel["400 Bad Request"]
    HasVerified -- No --> MarkCancel["CourseUpgrade.status = 'cancelled'\nDelete StudentFee if 0 payments"]

    %% Path A: Standard Payment Flow
    Choice -- "Path A: Fees / Razorpay Flow" --> PaySubmit["Record Payment\nPOST /api/v1/payments/\nor Razorpay Link"]
    PaySubmit --> PendingSig["fees/signals.py: payment_status_changed\nCourseUpgrade -> 'payment_submitted'\nStudent STILL on 'cseet'"]
    PendingSig --> VerifyPay["Verify Payment\nPOST /api/v1/payments/{payment_id}/verify/\nor Razorpay Webhook -> status = 'verified'"]
    VerifyPay --> VerifySig["fees/signals.py: payment_status_changed\nupdate_student_fee_status()\n-> StudentService.complete_upgrade()"]

    %% Path B: Complete Endpoint
    Choice -- "Path B: Complete Endpoint" --> CompleteReq["POST .../upgrade-course/{upgrade_id}/complete/"]
    CompleteReq --> InlineCheck{"payment_mode\nprovided inline?"}
    InlineCheck -- Yes --> VerifierRole{"super_admin or\naccountant?"}
    VerifierRole -- No --> Err403B["403 Forbidden"]
    VerifierRole -- Yes --> CreateVerifiedPay["Create Payment(status = 'verified')\n-> fires Signal -> complete_upgrade()"]
    InlineCheck -- No --> CheckPaid{"Verified Payment\nexists on fee?"}
    CheckPaid -- No --> ErrUnpaid["400 Bad Request:\nPayment not verified yet"]
    CheckPaid -- Yes --> RunComplete["StudentService.complete_upgrade()"]

    %% Completion & Batch Auto-Creation
    VerifySig --> LockRow["Lock CourseUpgrade row\n(select_for_update of='self')"]
    CreateVerifiedPay --> LockRow
    RunComplete --> LockRow

    LockRow --> BatchLookup{"Active CS Executive Batch\nfor branch/attempt/module/year\nwith room exists?"}
    BatchLookup -- Yes --> ReuseBatch["Use Existing CS Executive Batch"]
    BatchLookup -- No --> AutoCreateBatch["Increment BatchSequenceCounter\nCompute ICSI dates (get_batch_dates)\nCreate new Batch (is_auto_created = True)"]

    ReuseBatch --> DoTransfer["Update Student:\ncourse = 'cs_executive',\ngroup_module, batch_attempt,\nbatch, current_batch_name"]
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

    Note over StuParent,DB: Student remains on course='cseet' until payment is verified

    alt Path A — Standard Fees / Razorpay Flow
        StuParent->>FeeAPI: POST /api/v1/payments/ or /api/v1/fees/my-fees/ or Razorpay link
        FeeAPI->>DB: Save Payment (status='approval_pending')
        DB-->>Sig: post_save(Payment)
        Sig->>DB: CourseUpgrade.status = 'payment_submitted'
        Verifier->>FeeAPI: POST /api/v1/payments/{pid}/verify/ {"status": "verified"} (or Razorpay webhook)
        FeeAPI->>DB: Payment.status = 'verified' (skips old Admission history)
        DB-->>Sig: post_save(Payment)
        Sig->>DB: update_student_fee_status()
        Sig->>Svc: complete_upgrade(upgrade)
    else Path B — Complete Endpoint with Inline Payment Confirmation
        Verifier->>StuAPI: POST /api/v1/students/{id}/upgrade-course/{uid}/complete/ {"payment_mode": "cash"}
        StuAPI->>DB: Create Payment(status='verified')
        DB-->>Sig: post_save(Payment) -> complete_upgrade(upgrade)
    end

    Svc->>DB: Check/Find active CS Executive Batch with capacity
    opt No matching batch or all batches full
        Svc->>DB: Increment BatchSequenceCounter & create new Batch (is_auto_created=True)
    end
    Svc->>DB: Update Student (course='cs_executive', batch, current_batch_name)
    Svc->>DB: Enrol BatchStudent + Insert BatchHistory + CourseUpgrade(status='completed')
```

---

## 4. API Endpoints Reference

### 4.1 Initiate Course Upgrade
- **Endpoint:** `POST /api/v1/students/<uuid:student_id>/upgrade-course/`
- **Allowed Roles:** `student` (own profile only), `parents` (linked child via `ParentLink` only) — staff/admin roles receive `403 Forbidden`.
- **Request Body:**
  ```json
  {
    "group_module": "both",
    "batch_attempt": "dec",
    "fee_structure_id": null,
    "batch_id": null,
    "notes": "Cleared CSEET May attempt"
  }
  ```
  - `group_module` *(required)*: `"both"`, `"full"`, `"all"`, `"module_1"`, `"module_2"`, `"module_3"`
  - `batch_attempt` *(required)*: `"june"`, `"dec"`
  - `fee_structure_id` *(optional UUID)*: override automatic CS Executive `FeeStructure` lookup
  - `batch_id` *(optional UUID)*: preferred CS Executive `Batch`
  - `notes` *(optional string)*
- **Response (`201 Created`):**
  ```json
  {
    "success": true,
    "message": "Course upgrade initiated. Please confirm/verify the upgrade fee payment to complete the transfer to CS Executive.",
    "data": {
      "id": "uuid",
      "student_id": "uuid",
      "student_name": "Student Tester",
      "student_adm_no": "ADM-2026-000001",
      "from_course": "cseet",
      "to_course": "cs_executive",
      "group_module": "both",
      "batch_attempt": "dec",
      "attempt_year": 2027,
      "new_batch_id": null,
      "new_batch_name": null,
      "status": "payment_pending",
      "status_display": "Payment Pending",
      "fee_id": "uuid",
      "fee_total": "25000.00",
      "fee_paid": "0.00",
      "fee_status": "approval_pending",
      "initiated_by_name": "Counsellor Name",
      "completed_by_name": null,
      "initiated_at": "2026-11-25T12:00:00+05:30",
      "completed_at": null,
      "notes": "Cleared CSEET May attempt"
    }
  }
  ```

---

### 4.2 Confirm Payment & Complete Upgrade
- **Endpoint:** `POST /api/v1/students/<uuid:student_id>/upgrade-course/<uuid:upgrade_id>/complete/`
- **Allowed Roles:** `student` (own profile), `parents` (linked child), `super_admin`, `accountant` *(inline `payment_mode` confirmation is strictly restricted to `super_admin` and `accountant`; students/parents can only trigger completion if payment is already verified)*
- **Request Body Option A (payment already verified via `/api/v1/payments/` or Razorpay):**
  ```json
  {}
  ```
- **Request Body Option B (record + verify payment inline & complete):**
  ```json
  {
    "payment_mode": "cash",
    "amount": 25000,
    "transaction_ref": "CASH-2026-01",
    "payment_date": "2026-11-25",
    "note": "Paid at branch counter"
  }
  ```
  - `payment_mode`: `"cash"`, `"online"`, `"cheque"`, `"dd"`, `"upi"`
  - `amount` *(optional)*: defaults to `student_fee.amount_due`
- **Behavior:**
  - Returns `400 Bad Request` if no verified payment exists on `student_fee` and `payment_mode` is not supplied.
  - Otherwise transfers the student to `cs_executive`, assigns an existing batch with capacity or auto-creates one, logs `BatchHistory`, and returns `200 OK`.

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
  - Blocked if `status` is already `completed`/`cancelled` or if a `verified` payment exists on `student_fee`.
  - Sets `status = "cancelled"` and deletes the linked `StudentFee` if zero payments exist against it.

---

### 4.4 Upgrade History
- **Endpoint:** `GET /api/v1/students/<uuid:student_id>/upgrade-history/`
- **Behavior:** Returns all `CourseUpgrade` records for the student ordered newest-first, with batch and fee summary fields.

---

## 5. Key Implementation Files

| Component | File | Purpose |
| :--- | :--- | :--- |
| Model | `students/models.py` | `CourseUpgrade` model (`student_course_upgrades` table) |
| Migration | `students/migrations/0004_courseupgrade.py` | Schema migration for `CourseUpgrade` |
| Service | `students/utils.py` | `StudentService.initiate_upgrade`, `complete_upgrade`, `cancel_upgrade`, `_resolve_or_create_cs_exec_batch` |
| Serializers | `students/serializers.py` | `CourseUpgradeInitiateSerializer`, `CourseUpgradeCompleteSerializer`, `CourseUpgradeReadSerializer`, `CourseUpgradeCancelSerializer` |
| Views & URLs | `students/views.py`, `students/urls.py` | Upgrade initiate, complete, cancel, and history endpoints |
| Signal Hook | `fees/signals.py` | Auto-updates `payment_submitted` on pending payment & auto-runs `complete_upgrade()` on payment verification |
| Verify Guard | `fees/views.py` | Prevents `PaymentVerifyView` from mutating historical CSEET `Admission` payment history on upgrade fees |
