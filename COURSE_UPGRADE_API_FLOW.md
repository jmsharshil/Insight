# Course Upgrade API Flow — Payloads, Responses & Dual-Batch Lifecycle

> **Base URL:** `/api/v1/`  
> **Student / Parent Auth:** `Authorization: Bearer <student_or_parent_access_token>`  
> **Staff Auth (Payment Verification / Batch Activation):** `Authorization: Bearer <accountant_or_super_admin_access_token>`

---

## 1. Overview & Business Rules

### Supported Progression Paths
| Current `student.course` | Target `to_course` | Allowed `group_module` | Allowed `batch_attempt` |
| :--- | :--- | :--- | :--- |
| `cseet` | `cs_executive` | `both`, `full`, `all`, `module_1`, `module_2` | `june`, `dec` |
| `cs_executive` | `cs_professional` | `both`, `full`, `all`, `module_1`, `module_2`, `module_3` | `june`, `dec` |
| `cs_professional` | *(none — highest level)* | — | — |

*(Skipping levels such as `cseet → cs_professional` is rejected with `400 Bad Request`.)*

### Payment Gate, Dual-Batch & Batch Activation Rules
1. **No premature transfer on initiate:** Calling `POST /api/v1/students/<student_id>/upgrade-course/` creates a `CourseUpgrade` (`status: "payment_pending"`) and a `StudentFee` (`status: "approval_pending"`). No new batch is assigned yet.
2. **At least 1 verified payment triggers assignment:** As soon as **at least one payment** (full or partial/installment) on the upgrade `StudentFee` reaches a final approved state (`verified` for Online/Razorpay, `approved` for Cash, or `credited` for Cheque), `CourseUpgrade` automatically moves to `status: "completed"` and the new batch is assigned.
3. **Dual-batch behavior while current batch is still running (`is_active = true` and `end_date >= today`):**
   - The student stays on their **current running batch and course** (`student.batch`, `student.current_batch_name`, `student.course` remain unchanged).
   - The student is enrolled in **both batches** via `BatchStudent` (returned in `enrolled_batches` across Student APIs).
   - Once the old batch ends (`end_date < today`) or is manually deactivated (`PATCH /api/v1/batches/<old_batch_id>/` with `{"is_active": false}`), `student.course` and `student.batch` automatically promote to the upgraded course & batch.
4. **Immediate transfer when current batch is already ended / inactive:**
   - If the student's old batch is already completed (`end_date < today`), inactive (`is_active = false`), or missing, `student.course` and `student.batch` immediately update to the new upgraded course & batch.
5. **New auto-created upgrade batch activation:**
   - Newly auto-created upgrade batches are created with **`is_active: false`**.
   - They **auto-activate on `start_date`** via the hourly `auto_activate_scheduled_batches` scheduler task (`batches/tasks.py`).
   - Staff can also **manually activate** them anytime via `PATCH /api/v1/batches/<batch_id>/` with `{"is_active": true}`.

---

## 2. End-to-End Flow

```mermaid
flowchart TD
    S1["1. Student / Parent Initiates Upgrade<br/>POST /api/v1/students/{student_id}/upgrade-course/<br/>(optional result_document PDF/JPG/PNG)"] --> S2["CourseUpgrade = payment_pending<br/>StudentFee = approval_pending<br/>Student remains on current course"]

    S2 --> C{"Next Action"}
    C -->|Cancel before payment| CAN["POST .../upgrade-course/{upgrade_id}/cancel/<br/>Status → cancelled, unpaid fee deleted"]

    C -->|Pay via Portal / Razorpay / Cash / Cheque| P1["Submit Payment<br/>POST /api/v1/fees/my-fees/ or /api/v1/payments/"]
    P1 --> P2["Signal: CourseUpgrade → payment_submitted"]
    P2 --> P3["Verify Payment<br/>Razorpay Webhook / POST /api/v1/payments/{id}/verify/<br/>(status = verified / approved / credited)"]
    P3 --> AUTO["Signal Auto-Runs complete_upgrade()"]

    C -->|Staff Inline Confirm| COMP["POST .../upgrade-course/{upgrade_id}/complete/<br/>(with payment_mode, amount, transaction_ref)"]
    COMP --> AUTO

    AUTO --> BATCH["Reuse or Auto-Create Target Batch<br/>(is_active = false on auto-create)<br/>Enroll Student in BatchStudent"]
    BATCH --> RUN{"Old Batch Still<br/>Active & Running?"}
    RUN -->|Yes — Dual Batch| DUAL["Student Enrolled in BOTH Batches<br/>Primary course/batch stays on old batch<br/>is_dual_batch = true"]
    RUN -->|No — Ended / Inactive| PROMO["Primary course/batch switches<br/>immediately to upgraded course/batch"]

    DUAL --> LATER["On Old Batch End or Manual Deactivation<br/>→ Auto-Promote Primary Course & Batch"]
    BATCH --> ACT["New Batch Auto-Activates on start_date<br/>OR Staff Activates via PATCH /api/v1/batches/{id}/"]
```

---

## 3. Quick Endpoint Reference

| # | Actor | Method | Endpoint | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| 1 | Student / Parent | `POST` | `/api/v1/students/<student_id>/upgrade-course/` | Initiate upgrade (JSON or `multipart/form-data` with `result_document`) |
| 2 | Student / Parent | `POST` | `/api/v1/fees/my-fees/` | Pay upgrade fee via Online (Razorpay), Cash, or Cheque |
| 2V | Staff / Razorpay | `POST` | `/api/v1/payments/<payment_id>/verify/` | Verify Cash/Cheque payment (`approved` / `credited`) → auto-completes upgrade |
| 3 | Student / Parent / Accountant / Super Admin | `POST` | `/api/v1/students/<student_id>/upgrade-course/<upgrade_id>/complete/` | Complete upgrade (standalone after verified payment, or inline payment by staff) |
| 4 | Student / Parent | `POST` | `/api/v1/students/<student_id>/upgrade-course/<upgrade_id>/cancel/` | Cancel pending upgrade (blocked if any verified payment exists) |
| 5 | Student / Parent / Staff | `GET` | `/api/v1/students/<student_id>/upgrade-history/` | List all upgrade records for a student (newest first) |
| 6 | Student / Staff | `GET` | `/api/v1/students/<student_id>/profile/` or `/api/v1/students/<student_id>/` | View `enrolled_batches` (both current & upgraded batches) |
| 7 | Staff / Admin | `PATCH` | `/api/v1/batches/<batch_id>/` | Manually activate upcoming batch (`is_active: true`) or close old batch (`is_active: false`) |

---

## 4. Detailed API Payloads & Responses

### 4.1 Initiate Course Upgrade

* **Endpoint:** `POST /api/v1/students/<uuid:student_id>/upgrade-course/`
* **Allowed Roles:** `student` (own profile only), `parents` (linked child only). Staff/Admin receive `403 Forbidden`.
* **Content-Type:** `multipart/form-data` *(when uploading `result_document`)* or `application/json`

#### Request Fields
| Field | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| `group_module` | string | **Yes** | `"both"`, `"full"`, `"all"`, `"module_1"`, `"module_2"`, `"module_3"` |
| `batch_attempt` | string | **Yes** | `"june"`, `"dec"` |
| `attempt_year` *(or `year`)* | integer | No | Target exam attempt year (e.g. `2027`, range `2020–2100`). Auto-calculated from ICSI registration deadlines if omitted. Used for matching year-specific `FeeStructure` and creating/matching the target batch. |
| `to_course` | string | No | `"cs_executive"` or `"cs_professional"`. Auto-inferred from `student.course` when omitted. |
| `fee_structure_id` | UUID | No | Override automatic target-course `FeeStructure` lookup |
| `batch_id` | UUID | No | Preferred target-course `Batch` UUID |
| `result_document` | file | No | Previous course passing result/marksheet (`application/pdf`, `image/jpeg`, `image/png`; max `5MB`) |
| `notes` | string | No | Optional remarks |

#### Example Request A — `multipart/form-data` (CS Executive → CS Professional with Result Upload)
```http
POST /api/v1/students/s1b2c3d4-5555-4000-8000-000000000005/upgrade-course/
Authorization: Bearer <student_access_token>
Content-Type: multipart/form-data

to_course=cs_professional
group_module=all
batch_attempt=dec
attempt_year=2027
notes=Cleared CS Executive both modules
result_document=@cs_executive_result.pdf
```

#### Example Request B — `application/json` (CSEET → CS Executive, `to_course` Auto-Inferred)
```json
{
  "group_module": "both",
  "batch_attempt": "dec",
  "attempt_year": 2027,
  "fee_structure_id": null,
  "batch_id": null,
  "notes": "Cleared CSEET June attempt"
}
```

#### Success Response (`201 Created`)
```json
{
  "success": true,
  "message": "Course upgrade initiated. Please confirm/verify the upgrade fee payment to complete the transfer to CS Professional.",
  "data": {
    "id": "u1a2b3c4-1111-4000-8000-000000000001",
    "student_id": "s1b2c3d4-5555-4000-8000-000000000005",
    "student_name": "Ayushi Kerai",
    "student_adm_no": "ADM-2026-000014",
    "from_course": "cs_executive",
    "to_course": "cs_professional",
    "group_module": "all",
    "batch_attempt": "dec",
    "attempt_year": 2027,
    "new_batch_id": null,
    "new_batch_name": null,
    "new_batch_is_active": null,
    "new_batch_start_date": null,
    "new_batch_end_date": null,
    "is_dual_batch": false,
    "status": "payment_pending",
    "status_display": "Payment Pending",
    "fee_id": "f1b2c3d4-4444-4000-8000-000000000009",
    "fee_total": "45000.00",
    "fee_paid": "0.00",
    "fee_status": "approval_pending",
    "result_document": "https://api.example.com/media/students/ADM-2026-000014/upgrade_results/cs_executive_result.pdf",
    "result_document_url": "https://api.example.com/media/students/ADM-2026-000014/upgrade_results/cs_executive_result.pdf",
    "initiated_by_name": "Ayushi Kerai",
    "completed_by_name": null,
    "initiated_at": "2026-12-17T10:30:00+05:30",
    "completed_at": null,
    "notes": "Cleared CS Executive both modules"
  }
}
```

---

### 4.2 Pay Upgrade Fee (Standard Fees / Student Portal Flow)

Once initiated, the new upgrade fee (`fee_id`) appears automatically in the student's fees (`GET /api/v1/fees/my-fees/`). Any of the standard payment modes can be used:

1. **Pending Payment Submitted** (`POST /api/v1/fees/my-fees/` or `POST /api/v1/payments/`):
   * When a Cash/Cheque payment is created with status `approval_pending` / `received` / `collected` / `deposited`, the `post_save` signal in `fees/signals.py` automatically updates `CourseUpgrade.status` from `"payment_pending"` → `"payment_submitted"`.
   * The student still does **not** get the new batch until verification completes.
2. **Payment Verified / Approved / Credited**:
   * **Online (Razorpay):** `POST /api/v1/razorpay/webhook/` creates `Payment(status="verified")`.
   * **Cash:** `POST /api/v1/payments/<payment_id>/verify/` (`received` → `approved`).
   * **Cheque:** `POST /api/v1/payments/<payment_id>/verify/` (`collected` → `deposited` → `credited`).
   * As soon as **at least one payment** (even a partial or 1st installment payment) reaches `verified`, `approved`, or `credited`, `fees/signals.py` automatically runs `StudentService.complete_upgrade()`:
     * Assigns/auto-creates the target batch (`is_active: false` if newly auto-created).
     * Enrolls the student in `BatchStudent` (keeping their running old batch intact if still active).
     * Marks `CourseUpgrade.status = "completed"`.

*(See [STUDENT_INSTALLMENT_PAYMENT_API_FLOW.md](STUDENT_INSTALLMENT_PAYMENT_API_FLOW.md) for full Cash, Cheque, and Razorpay payment payloads.)*

---

### 4.3 Complete Course Upgrade (Standalone or Inline Payment Confirmation)

* **Endpoint:** `POST /api/v1/students/<uuid:student_id>/upgrade-course/<uuid:upgrade_id>/complete/`
* **Allowed Roles:**
  * `student` (own profile) / `parents` (linked child): Can call with `{}` **only if** a verified/approved/credited payment already exists on `student_fee`.
  * `accountant` / `super_admin`: Can also pass `payment_mode` inline to record & verify the payment and complete the upgrade atomically in one call.
* **Content-Type:** `application/json` or `multipart/form-data` *(if uploading/updating `result_document`)*

#### Request Fields
| Field | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| `payment_mode` | string | No | `"cash"`, `"online"`, `"cheque"`, `"dd"`, `"upi"` *(staff only: records + verifies payment inline)* |
| `amount` | decimal | No | Defaults to `student_fee.amount_due` (partial payment `> 0` is accepted) |
| `transaction_ref` | string | No | Receipt/cheque/UTR reference (max 100 chars) |
| `payment_date` | date (`YYYY-MM-DD`) | No | Defaults to today |
| `note` | string | No | Payment note |
| `result_document` | file | No | Optional result/marksheet upload or replacement (PDF/JPG/PNG, max 5MB) |

#### Example Request A — Inline Partial Payment by Accountant / Super Admin
```json
{
  "payment_mode": "cash",
  "amount": "10000.00",
  "transaction_ref": "CASH-2026-091",
  "payment_date": "2026-12-17",
  "note": "1st upgrade fee payment received at counter"
}
```

#### Example Request B — Standalone Completion (Payment Already Verified)
```json
{}
```

#### Success Response (`200 OK`) — Case 1: Dual-Batch Mode (Old Batch Still Running)
```json
{
  "success": true,
  "message": "Payment confirmed. New CS Professional batch assigned while your current batch remains active.",
  "data": {
    "id": "u1a2b3c4-1111-4000-8000-000000000001",
    "student_id": "s1b2c3d4-5555-4000-8000-000000000005",
    "student_name": "Ayushi Kerai",
    "student_adm_no": "ADM-2026-000014",
    "from_course": "cs_executive",
    "to_course": "cs_professional",
    "group_module": "all",
    "batch_attempt": "dec",
    "attempt_year": 2027,
    "new_batch_id": "b9999999-2222-4000-8000-000000000002",
    "new_batch_name": "1_CS_PROFESSIONAL_DEC_27_ALL_101",
    "new_batch_is_active": false,
    "new_batch_start_date": "2027-06-01",
    "new_batch_end_date": "2027-11-30",
    "is_dual_batch": true,
    "status": "completed",
    "status_display": "Completed",
    "fee_id": "f1b2c3d4-4444-4000-8000-000000000009",
    "fee_total": "45000.00",
    "fee_paid": "10000.00",
    "fee_status": "partial",
    "result_document": "https://api.example.com/media/students/ADM-2026-000014/upgrade_results/cs_executive_result.pdf",
    "result_document_url": "https://api.example.com/media/students/ADM-2026-000014/upgrade_results/cs_executive_result.pdf",
    "initiated_by_name": "Ayushi Kerai",
    "completed_by_name": "Accountant User",
    "initiated_at": "2026-12-17T10:30:00+05:30",
    "completed_at": "2026-12-17T10:42:15+05:30",
    "notes": "Cleared CS Executive both modules"
  }
}
```

#### Success Response (`200 OK`) — Case 2: Immediate Promotion (Old Batch Already Completed / Inactive)
```json
{
  "success": true,
  "message": "Payment confirmed and student upgraded to CS Professional.",
  "data": {
    "id": "u1a2b3c4-1111-4000-8000-000000000001",
    "student_id": "s1b2c3d4-5555-4000-8000-000000000005",
    "student_name": "Ayushi Kerai",
    "student_adm_no": "ADM-2026-000014",
    "from_course": "cs_executive",
    "to_course": "cs_professional",
    "group_module": "all",
    "batch_attempt": "dec",
    "attempt_year": 2027,
    "new_batch_id": "b9999999-2222-4000-8000-000000000002",
    "new_batch_name": "1_CS_PROFESSIONAL_DEC_27_ALL_101",
    "new_batch_is_active": false,
    "new_batch_start_date": "2027-06-01",
    "new_batch_end_date": "2027-11-30",
    "is_dual_batch": false,
    "status": "completed",
    "status_display": "Completed",
    "fee_id": "f1b2c3d4-4444-4000-8000-000000000009",
    "fee_total": "45000.00",
    "fee_paid": "45000.00",
    "fee_status": "paid",
    "result_document": "https://api.example.com/media/students/ADM-2026-000014/upgrade_results/cs_executive_result.pdf",
    "result_document_url": "https://api.example.com/media/students/ADM-2026-000014/upgrade_results/cs_executive_result.pdf",
    "initiated_by_name": "Ayushi Kerai",
    "completed_by_name": "Accountant User",
    "initiated_at": "2026-12-17T10:30:00+05:30",
    "completed_at": "2026-12-17T10:42:15+05:30",
    "notes": "Cleared CS Executive both modules"
  }
}
```

---

### 4.4 Cancel Pending Course Upgrade

* **Endpoint:** `POST /api/v1/students/<uuid:student_id>/upgrade-course/<uuid:upgrade_id>/cancel/`
* **Allowed Roles:** `student` (own profile only), `parents` (linked child only). Staff/Admin receive `403 Forbidden`.
* **Behavior:** Blocked if already `completed`/`cancelled` or if any final approved payment (`verified`, `approved`, `credited`) exists on `student_fee`. Deletes the linked `StudentFee` if it has zero payments.

#### Request Body
```json
{
  "reason": "Student deferred upgrade to next attempt"
}
```

#### Success Response (`200 OK`)
```json
{
  "success": true,
  "message": "Course upgrade cancelled.",
  "data": {
    "id": "u1a2b3c4-1111-4000-8000-000000000001",
    "student_id": "s1b2c3d4-5555-4000-8000-000000000005",
    "student_name": "Ayushi Kerai",
    "student_adm_no": "ADM-2026-000014",
    "from_course": "cs_executive",
    "to_course": "cs_professional",
    "group_module": "all",
    "batch_attempt": "dec",
    "attempt_year": 2027,
    "new_batch_id": null,
    "new_batch_name": null,
    "new_batch_is_active": null,
    "new_batch_start_date": null,
    "new_batch_end_date": null,
    "is_dual_batch": false,
    "status": "cancelled",
    "status_display": "Cancelled",
    "fee_id": null,
    "fee_total": null,
    "fee_paid": null,
    "fee_status": null,
    "result_document": null,
    "result_document_url": null,
    "initiated_by_name": "Ayushi Kerai",
    "completed_by_name": null,
    "initiated_at": "2026-12-17T10:30:00+05:30",
    "completed_at": null,
    "notes": "Cleared CS Executive both modules\nCancelled: Student deferred upgrade to next attempt"
  }
}
```

---

### 4.5 Course Upgrade History

* **Endpoint:** `GET /api/v1/students/<uuid:student_id>/upgrade-history/`
* **Allowed Roles:** Student (self), linked parent, or authorized staff/admin.

#### Success Response (`200 OK`)
```json
{
  "success": true,
  "count": 2,
  "data": [
    {
      "id": "u2a2b3c4-1111-4000-8000-000000000002",
      "student_id": "s1b2c3d4-5555-4000-8000-000000000005",
      "student_name": "Ayushi Kerai",
      "student_adm_no": "ADM-2026-000014",
      "from_course": "cs_executive",
      "to_course": "cs_professional",
      "group_module": "all",
      "batch_attempt": "dec",
      "attempt_year": 2027,
      "new_batch_id": "b9999999-2222-4000-8000-000000000002",
      "new_batch_name": "1_CS_PROFESSIONAL_DEC_27_ALL_101",
      "new_batch_is_active": false,
      "new_batch_start_date": "2027-06-01",
      "new_batch_end_date": "2027-11-30",
      "is_dual_batch": true,
      "status": "completed",
      "status_display": "Completed",
      "fee_id": "f1b2c3d4-4444-4000-8000-000000000009",
      "fee_total": "45000.00",
      "fee_paid": "10000.00",
      "fee_status": "partial",
      "result_document": "https://api.example.com/media/students/ADM-2026-000014/upgrade_results/cs_executive_result.pdf",
      "result_document_url": "https://api.example.com/media/students/ADM-2026-000014/upgrade_results/cs_executive_result.pdf",
      "initiated_by_name": "Ayushi Kerai",
      "completed_by_name": "Accountant User",
      "initiated_at": "2026-12-17T10:30:00+05:30",
      "completed_at": "2026-12-17T10:42:15+05:30",
      "notes": "Cleared CS Executive both modules"
    },
    {
      "id": "u1a2b3c4-1111-4000-8000-000000000001",
      "student_id": "s1b2c3d4-5555-4000-8000-000000000005",
      "student_name": "Ayushi Kerai",
      "student_adm_no": "ADM-2026-000014",
      "from_course": "cseet",
      "to_course": "cs_executive",
      "group_module": "both",
      "batch_attempt": "june",
      "attempt_year": 2027,
      "new_batch_id": "b8888888-2222-4000-8000-000000000001",
      "new_batch_name": "1_CS_EXECUTIVE_JUNE_27_BOTH_101",
      "new_batch_is_active": true,
      "new_batch_start_date": "2026-12-01",
      "new_batch_end_date": "2027-05-31",
      "is_dual_batch": false,
      "status": "completed",
      "status_display": "Completed",
      "fee_id": "f0b2c3d4-4444-4000-8000-000000000001",
      "fee_total": "25000.00",
      "fee_paid": "25000.00",
      "fee_status": "paid",
      "result_document": "https://api.example.com/media/students/ADM-2026-000014/upgrade_results/cseet_result.pdf",
      "result_document_url": "https://api.example.com/media/students/ADM-2026-000014/upgrade_results/cseet_result.pdf",
      "initiated_by_name": "Ayushi Kerai",
      "completed_by_name": "Accountant User",
      "initiated_at": "2026-06-15T11:00:00+05:30",
      "completed_at": "2026-06-16T09:15:00+05:30",
      "notes": "Cleared CSEET"
    }
  ]
}
```

---

### 4.6 View Dual Batches on Student APIs (`enrolled_batches`)

* **Endpoints:**
  * `GET /api/v1/students/<uuid:student_id>/profile/` *(Student / Parent)*
  * `GET /api/v1/students/<uuid:student_id>/` *(Staff / Admin detail)*
  * `GET /api/v1/students/` *(Staff / Admin list)*

#### Relevant Response Excerpt (`200 OK` — Dual-Batch Student)
```json
{
  "success": true,
  "data": {
    "id": "s1b2c3d4-5555-4000-8000-000000000005",
    "admission_number": "ADM-2026-000014",
    "full_name": "Ayushi Kerai",
    "course": "cs_executive",
    "group_module": "both",
    "batch_attempt": "june",
    "current_batch_name": "1_CS_EXECUTIVE_JUNE_27_BOTH_101",
    "enrolled_batches": [
      {
        "id": "b8888888-2222-4000-8000-000000000001",
        "name": "1_CS_EXECUTIVE_JUNE_27_BOTH_101",
        "batch_code": "BAT-2026-0012",
        "course_id": "c1111111-0000-4000-8000-000000000001",
        "course_name": "Company Secretary",
        "group_module": "both",
        "batch_attempt": "june",
        "attempt_year": 2027,
        "start_date": "2026-12-01",
        "end_date": "2027-05-31",
        "is_active": true,
        "is_auto_created": true,
        "is_primary": true,
        "enrolled_at": "2026-06-16T09:15:00+05:30"
      },
      {
        "id": "b9999999-2222-4000-8000-000000000002",
        "name": "1_CS_PROFESSIONAL_DEC_27_ALL_101",
        "batch_code": "BAT-2026-0045",
        "course_id": "c1111111-0000-4000-8000-000000000001",
        "course_name": "Company Secretary",
        "group_module": "all",
        "batch_attempt": "dec",
        "attempt_year": 2027,
        "start_date": "2027-06-01",
        "end_date": "2027-11-30",
        "is_active": false,
        "is_auto_created": true,
        "is_primary": false,
        "enrolled_at": "2026-12-17T10:42:15+05:30"
      }
    ]
  }
}
```

---

### 4.7 Manual Batch Activation / Closing Old Batch

* **Endpoint:** `PATCH /api/v1/batches/<uuid:batch_id>/`
* **Allowed Roles:** Staff / Admin

#### A. Manually Activate an Upcoming Upgrade Batch Early
```json
{
  "is_active": true
}
```
#### Response (`200 OK`)
```json
{
  "success": true,
  "message": "Batch updated.",
  "data": {
    "id": "b9999999-2222-4000-8000-000000000002",
    "name": "1_CS_PROFESSIONAL_DEC_27_ALL_101",
    "batch_code": "BAT-2026-0045",
    "is_active": true,
    "start_date": "2027-06-01",
    "end_date": "2027-11-30"
  }
}
```

#### B. Manually Close/Deactivate an Old Batch (Auto-Promotes Dual-Batch Students)
```json
{
  "is_active": false
}
```
* Automatically promotes any dual-batch student whose old batch just closed so `student.course`, `student.batch`, and `student.current_batch_name` switch to their completed upgrade (`cs_professional` + `1_CS_PROFESSIONAL_DEC_27_ALL_101`).

---

## 5. Common Error Responses

| HTTP Status | Endpoint | Scenario | Example Response |
| :--- | :--- | :--- | :--- |
| `400 Bad Request` | `/upgrade-course/` | Already on `cs_professional` (highest level) | `{"success": false, "message": "Student ADM-2026-000014 is on course 'cs_professional', which cannot be upgraded further. Supported upgrades: CSEET → CS Executive, CS Executive → CS Professional."}` |
| `400 Bad Request` | `/upgrade-course/` | Invalid `to_course` (e.g., `cseet → cs_professional`) | `{"success": false, "message": "Invalid upgrade target 'CS Professional' for a CSEET student. Allowed next course is 'CS Executive' (cs_executive)."}` |
| `400 Bad Request` | `/upgrade-course/` | Pending upgrade already exists | `{"success": false, "message": "Student ADM-2026-000014 already has a pending upgrade (id=..., status=payment_pending)."}` |
| `400 Bad Request` | `/upgrade-course/` | Duplicate upgrade while dual-batch student awaits old batch end | `{"success": false, "message": "Student ADM-2026-000014 has already completed an upgrade from CSEET to CS Executive (id=...). Their new batch is assigned and will become primary once the current batch completes."}` |
| `400 Bad Request` | `/upgrade-course/` | Invalid `result_document` type or size > 5MB | `{"success": false, "errors": {"result_document": ["Unsupported file type 'text/plain'. Allowed: image/jpeg, image/png, application/pdf"]}}` |
| `400 Bad Request` | `/complete/` | No verified/approved/credited payment exists yet | `{"success": false, "message": "Cannot complete course upgrade: payment for the upgrade fee has not been verified yet."}` |
| `400 Bad Request` | `/cancel/` | A verified payment already exists on upgrade fee | `{"success": false, "message": "Cannot cancel upgrade ...: a verified payment already exists on its fee."}` |
| `403 Forbidden` | `/upgrade-course/` or `/cancel/` | Non-student / non-parent calls initiate or cancel | `{"success": false, "message": "Only the student or their linked parent can initiate a course upgrade."}` |
| `403 Forbidden` | `/complete/` | Student/parent tries inline `payment_mode` confirmation | `{"success": false, "message": "Only Super Admin or Accountant can confirm and verify upgrade payments inline."}` |
| `404 Not Found` | All upgrade endpoints | Invalid `student_id` or `upgrade_id` | `{"success": false, "message": "CourseUpgrade <id> not found for this student."}` |
