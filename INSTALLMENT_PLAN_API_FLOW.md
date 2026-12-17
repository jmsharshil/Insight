# Institute Installment Plan — Full API Flow (Independent of SchoFee)

> **Base URL:** `/api/v1/`  
> **Authentication:** Bearer Token (`Authorization: Bearer <access_token>`)  
> **Scope:** Independent institute installment plan lifecycle using `FeeStructure.installment_1_amount`–`installment_4_amount` (or custom installment items), without requiring a SchoFee loan application.

---

## End-to-End Flow

```mermaid
flowchart TD
    S1["1. Configure FeeStructure<br/>POST /api/v1/fee-structures/<br/>(installment_1..4_amount)"] --> S2["2. Get or Assign StudentFee<br/>GET or POST /api/v1/student-fees/"]
    S2 --> S3["3. Create Installment Plan<br/>POST /api/v1/installments/create/<br/>(omit items to use FeeStructure defaults)"]
    S3 --> S4{"Approval Needed?<br/>CSEET > 2 or Others > 4"}
    S4 -->|Yes: pending_approval| S5["4. Approve / Reject Plan<br/>POST /api/v1/installments/{plan_id}/approve/"]
    S4 -->|No: auto-approved| S6["5. View Plan & Items<br/>GET /api/v1/installments/"]
    S5 --> S6
    S6 --> S6P["5B. Student Portal View<br/>GET /api/v1/fees/my-fees/<br/>(installments_enabled: true)"]
    S6P --> S7P["6. Pay Installment (Online / Cash / Cheque)<br/>POST /api/v1/fees/my-fees/<br/>(payment_type: installment + installment_item_id)"]
    S6 --> S7A["6A. Admin Razorpay Link<br/>POST /api/v1/razorpay/generate-link/"]
    S6 --> S7B["6B. Admin Offline Payment<br/>POST /api/v1/payments/ → verify/"]
    S7P --> S8["Auto-Sync<br/>InstallmentItem.is_paid = true<br/>Plan → completed when all paid"]
    S7A --> S8
    S7B --> S8
```

### Flow Summary
1. **Fee Structure Setup** → Configure `installment_1_amount` through `installment_4_amount` on `FeeStructure`.
2. **Student Fee** → Use the student's existing `StudentFee` (auto-created on enrollment) or assign one via `POST /api/v1/student-fees/`.
3. **Create Installment Plan** → Call `POST /api/v1/installments/create/` with `student_fee_id` (and omit `items`) to auto-build the schedule from `FeeStructure` (+30, +60, +90, +120 days from `start_date`), or pass custom `items`.
4. **Approval (if required)** → Plans exceeding the auto-approval threshold (`CSEET > 2` items; `CS Executive / CS Professional > 4` items) start in `pending_approval` and are approved via `POST /api/v1/installments/<plan_id>/approve/`.
5. **View Plans** → List or inspect plans and item UUIDs via `GET /api/v1/installments/` or `GET /api/v1/student-fees/<student_fee_id>/`.
6. **Collect Installment Payments** → Pay each `installment_item` via Razorpay link or manual payment + verification; verified payments automatically mark items paid and complete the plan.

---

## Quick Endpoint Reference

| Step | Method | Endpoint | Purpose |
| :--- | :--- | :--- | :--- |
| 1.1 | `POST` | `/api/v1/fee-structures/` | Create a FeeStructure with `installment_1..4_amount` |
| 1.2 | `PATCH` | `/api/v1/fee-structures/<uuid>/` | Update installment amounts on an existing FeeStructure |
| 2.1 | `GET` | `/api/v1/student-fees/?student_id=<uuid>` | Fetch an enrolled student's `StudentFee` |
| 2.2 | `POST` | `/api/v1/student-fees/` | Manually assign a `StudentFee` to a student |
| 3 | `POST` | `/api/v1/installments/create/` | Create an `InstallmentPlan` + `InstallmentItem`s |
| 4 | `POST` | `/api/v1/installments/<plan_uuid>/approve/` | Approve or reject a `pending_approval` plan |
| 5.1 | `GET` | `/api/v1/installments/?student_fee_id=<uuid>` | List installment plans & items for a `StudentFee` (Admin/Accountant) |
| 5.2 | `GET` | `/api/v1/student-fees/<student_fee_uuid>/` | View full `StudentFee` detail with nested `installment_plans` |
| 5.3 | `GET` | `/api/v1/fees/my-fees/` | **Student/Parent Portal:** View assigned installment plans, item statuses & payment options |
| 6.1 | `POST` | `/api/v1/fees/my-fees/` | **Student/Parent Portal:** Pay an installment via `online` (Razorpay), `cash`, or `cheque` |
| 6.2 | `POST` | `/api/v1/razorpay/generate-link/` | Generate Razorpay payment link for a specific `installment_item_id` (Admin) |
| 6.3 | `POST` | `/api/v1/payments/` | Record a manual/offline payment linked to an `installment_item` (Admin) |
| 6.4 | `POST` | `/api/v1/payments/<payment_uuid>/verify/` | Verify/approve a recorded payment (marks installment paid) |

---

## Detailed APIs & Responses

### Step 1: Configure `FeeStructure` with Installment Amounts

#### 1.1 Create Fee Structure
* **API:** `POST /api/v1/fee-structures/`
* **Notes:**
  * `installment_1_amount`–`installment_4_amount` and `after_24_hours_till_15_days_amount` are standalone optional fields (`>= 0`). They do **not** have to sum to `total_amount`.
  * Creating a `FeeStructure` does **not** auto-assign multi-installment plans to students (enrollment/auto-assign creates a default single lumpsum item; multi-installment plans are opt-in via Step 3).
* **Request (`application/json`):**
```json
{
  "name": "CS_EXECUTIVE_JUNE_27",
  "course": "c1a2b3c4-1111-4000-8000-000000000001",
  "level": "d2a2b3c4-2222-4000-8000-000000000002",
  "total_amount": "30000.00",
  "token_amount": "5000.00",
  "after_24_hours_till_15_days_amount": "32000.00",
  "installment_1_amount": "10000.00",
  "installment_2_amount": "9000.00",
  "installment_3_amount": "8000.00",
  "installment_4_amount": "7000.00",
  "is_active": true
}
```
* **Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Fee structure created.",
  "data": {
    "id": "f1a2b3c4-3333-4000-8000-000000000003",
    "name": "CS_EXECUTIVE_JUNE_27",
    "course": "c1a2b3c4-1111-4000-8000-000000000001",
    "course_name": "CS",
    "batch": null,
    "batch_name": null,
    "level": "d2a2b3c4-2222-4000-8000-000000000002",
    "level_name": "CS Executive",
    "syllabus": null,
    "syllabus_name": null,
    "modules_count": 0,
    "modules": [],
    "total_amount": "30000.00",
    "token_amount": "5000.00",
    "after_24_hours_till_15_days_amount": "32000.00",
    "installment_1_amount": "10000.00",
    "installment_2_amount": "9000.00",
    "installment_3_amount": "8000.00",
    "installment_4_amount": "7000.00",
    "is_active": true,
    "is_combo": false,
    "created_at": "2026-12-16T14:00:00+05:30",
    "updated_at": "2026-12-16T14:00:00+05:30"
  }
}
```

#### 1.2 Update Existing Fee Structure (Optional)
* **API:** `PATCH /api/v1/fee-structures/<fee_structure_uuid>/`
* **Request (`application/json`):**
```json
{
  "installment_1_amount": "10000.00",
  "installment_2_amount": "9000.00",
  "installment_3_amount": "8000.00",
  "installment_4_amount": "7000.00"
}
```
* **Response (`200 OK`):** Returns updated `FeeStructureDetailSerializer` under `data`.

---

### Step 2: Get or Assign `StudentFee`

> Each student can have only **one** `StudentFee` record (`StudentFeeCreateUpdateSerializer` enforces uniqueness per student). If the student was already enrolled via admission approval, use `GET` to retrieve their `student_fee_id`.

#### 2.1 Fetch Existing Student Fee
* **API:** `GET /api/v1/student-fees/?student_id=<student_uuid>`
* **Response (`200 OK`):**
```json
{
  "success": true,
  "count": 1,
  "next": null,
  "previous": null,
  "data": [
    {
      "id": "a1b2c3d4-4444-4000-8000-000000000004",
      "student": "s1b2c3d4-5555-4000-8000-000000000005",
      "student_name": "Ayushi Kerai",
      "fee_structure": "f1a2b3c4-3333-4000-8000-000000000003",
      "fee_name": "CS_EXECUTIVE_JUNE_27",
      "total_amount": "30000.00",
      "discount": "0.00",
      "amount_paid": "0.00",
      "amount_due": "30000.00",
      "status": "approval_pending",
      "status_display": "Approval Pending",
      "due_date": "2027-01-15",
      "created_at": "2026-12-16T14:05:00+05:30",
      "course_name": "CS",
      "batch_name": null
    }
  ]
}
```

#### 2.2 Assign New Student Fee (If Not Yet Created)
* **API:** `POST /api/v1/student-fees/`
* **Request (`application/json`):**
```json
{
  "student": "s1b2c3d4-5555-4000-8000-000000000005",
  "fee_structure": "f1a2b3c4-3333-4000-8000-000000000003",
  "total_amount": "30000.00",
  "discount": "0.00",
  "due_date": "2027-01-15"
}
```
* **Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Student fee assigned.",
  "data": {
    "id": "a1b2c3d4-4444-4000-8000-000000000004",
    "student": "s1b2c3d4-5555-4000-8000-000000000005",
    "student_name": "Ayushi Kerai",
    "student_email": "ayushi@example.com",
    "fee_structure": "f1a2b3c4-3333-4000-8000-000000000003",
    "fee_name": "CS_EXECUTIVE_JUNE_27",
    "total_amount": "30000.00",
    "discount": "0.00",
    "discount_reason": "",
    "amount_paid": "0.00",
    "amount_due": "30000.00",
    "status": "approval_pending",
    "status_display": "Approval Pending",
    "due_date": "2027-01-15",
    "payments": [],
    "installment_plans": [],
    "created_at": "2026-12-16T14:05:00+05:30",
    "updated_at": "2026-12-16T14:05:00+05:30"
  }
}
```

---

### Step 3: Create Installment Plan *(Admin / Accountant Only)*

* **API:** `POST /api/v1/installments/create/`
* **Allowed Roles:** `super_admin`, `admin`, `accountant`, `branch_manager`, `admin_senior_executive`, `admin_executive` *(students/parents receive `403 Forbidden`)*

#### Option A — Use `FeeStructure` Installment Amounts (Recommended)
Omit `items` (or pass `null` / `[]`). The backend reads all positive `installment_1_amount`..`installment_4_amount` from `student_fee.fee_structure` and schedules due dates **+30, +60, +90, +120 days** from `start_date` (defaults to today). Sum validation against `amount_due` is skipped so installment fees can include installment surcharges.

* **Request (`application/json`):**
```json
{
  "student_fee_id": "a1b2c3d4-4444-4000-8000-000000000004",
  "start_date": "2026-12-16"
}
```
* **Response (`201 Created` — Auto-Approved):**
```json
{
  "success": true,
  "message": "Installment plan created and approved automatically.",
  "data": {
    "id": "p1b2c3d4-6666-4000-8000-000000000006",
    "student_fee": "a1b2c3d4-4444-4000-8000-000000000004",
    "student_name": "Ayushi Kerai",
    "status": "approved",
    "status_display": "Approved",
    "approved_by": null,
    "approved_at": "2026-12-16T14:10:00+05:30",
    "rejection_reason": "",
    "created_at": "2026-12-16T14:10:00+05:30",
    "items": [
      {
        "id": "i1000001-7777-4000-8000-000000000001",
        "amount": "10000.00",
        "due_date": "2027-01-15",
        "is_paid": false,
        "paid_at": null
      },
      {
        "id": "i1000002-7777-4000-8000-000000000002",
        "amount": "9000.00",
        "due_date": "2027-02-14",
        "is_paid": false,
        "paid_at": null
      },
      {
        "id": "i1000003-7777-4000-8000-000000000003",
        "amount": "8000.00",
        "due_date": "2027-03-16",
        "is_paid": false,
        "paid_at": null
      },
      {
        "id": "i1000004-7777-4000-8000-000000000004",
        "amount": "7000.00",
        "due_date": "2027-04-15",
        "is_paid": false,
        "paid_at": null
      }
    ]
  }
}
```
* **Error Response (`400 Bad Request` — FeeStructure has no installment amounts configured):**
```json
{
  "success": false,
  "message": "No installment items provided and the linked fee structure does not have installment amounts configured."
}
```

#### Option B — Custom Installment Schedule
Pass `items` explicitly. When custom `items` are supplied, the sum of all item amounts **must equal** `student_fee.amount_due` (within `±0.01`).

* **Request (`application/json`):**
```json
{
  "student_fee_id": "a1b2c3d4-4444-4000-8000-000000000004",
  "items": [
    { "amount": "15000.00", "due_date": "2027-01-15" },
    { "amount": "15000.00", "due_date": "2027-02-15" }
  ]
}
```
* **Error Response (`400 Bad Request` — Sum mismatch):**
```json
{
  "success": false,
  "message": "Sum of installment items (₹20000.0) must equal amount due (₹30000.00)."
}
```

#### Auto-Approval Rules (`get_installment_plan_status`)
| Course / Level | Auto-Approved (`approved`) | Requires Approval (`pending_approval`) |
| :--- | :--- | :--- |
| **CSEET** | `<= 2` installments | `> 2` installments |
| **CS Executive / CS Professional / Others** | `<= 4` installments | `> 4` installments |

When approval is required, Step 3 returns `201 Created` with `"message": "Installment plan created (pending approval)."` and `"status": "pending_approval"`.

---

### Step 4: Approve or Reject Installment Plan *(Only if `pending_approval`)*

* **API:** `POST /api/v1/installments/<plan_uuid>/approve/`
* **Request (`application/json` — Approve):**
```json
{
  "status": "approved"
}
```
* **Request (`application/json` — Reject):**
```json
{
  "status": "rejected",
  "rejection_reason": "Too many installments requested."
}
```
* **Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Installment plan approved.",
  "data": {
    "id": "p1b2c3d4-6666-4000-8000-000000000006",
    "student_fee": "a1b2c3d4-4444-4000-8000-000000000004",
    "student_name": "Ayushi Kerai",
    "status": "approved",
    "status_display": "Approved",
    "approved_by": 1,
    "approved_at": "2026-12-16T14:15:00+05:30",
    "rejection_reason": "",
    "created_at": "2026-12-16T14:10:00+05:30",
    "items": [
      {
        "id": "i1000001-7777-4000-8000-000000000001",
        "amount": "10000.00",
        "due_date": "2027-01-15",
        "is_paid": false,
        "paid_at": null
      }
    ]
  }
}
```
> **Note:** Payments linked to a `pending_approval` installment plan cannot be verified/approved until the plan itself is approved.

---

### Step 5: View Installment Plans

#### 5.1 List Installment Plans
* **API:** `GET /api/v1/installments/?student_fee_id=<student_fee_uuid>&status=approved`
* **Response (`200 OK`):**
```json
{
  "success": true,
  "count": 1,
  "next": null,
  "previous": null,
  "data": [
    {
      "id": "p1b2c3d4-6666-4000-8000-000000000006",
      "student_fee": "a1b2c3d4-4444-4000-8000-000000000004",
      "student_name": "Ayushi Kerai",
      "status": "approved",
      "status_display": "Approved",
      "approved_by": null,
      "approved_at": "2026-12-16T14:10:00+05:30",
      "rejection_reason": "",
      "created_at": "2026-12-16T14:10:00+05:30",
      "items": [
        { "id": "i1000001-7777-4000-8000-000000000001", "amount": "10000.00", "due_date": "2027-01-15", "is_paid": false, "paid_at": null },
        { "id": "i1000002-7777-4000-8000-000000000002", "amount": "9000.00",  "due_date": "2027-02-14", "is_paid": false, "paid_at": null },
        { "id": "i1000003-7777-4000-8000-000000000003", "amount": "8000.00",  "due_date": "2027-03-16", "is_paid": false, "paid_at": null },
        { "id": "i1000004-7777-4000-8000-000000000004", "amount": "7000.00",  "due_date": "2027-04-15", "is_paid": false, "paid_at": null }
      ]
    }
  ]
}
```

#### 5.2 View Single Student Fee (Includes `installment_plans` & `payments`)
* **API:** `GET /api/v1/student-fees/<student_fee_uuid>/`

#### 5.3 Student / Parent Portal (`My Fees`)
* **API:** `GET /api/v1/fees/my-fees/` *(Authenticated as `student` or `parents`)*
* **Behavior:**
  * Shows only installment plans explicitly created by Admin/Accountant (auto-created single lumpsum enrollment placeholders are hidden).
  * Sets `installments_enabled: true` and returns `installments[]` + `installment_payment_options` (`online`, `cash`, `cheque`) once a plan exists for the student.
* **Response (`200 OK` — excerpt):**
```json
{
  "success": true,
  "role": "student",
  "student_id": "s1b2c3d4-5555-4000-8000-000000000005",
  "data": {
    "is_fully_paid": false,
    "installments_enabled": true,
    "installment_payment_options": {
      "next_installment": {
        "id": "i1000001-7777-4000-8000-000000000001",
        "installment_number": 1,
        "label": "1st Installment",
        "amount": 10000.0,
        "amount_remaining": 10000.0,
        "due_date": "2027-01-15",
        "payment_status": "pending",
        "can_pay": true,
        "payment_choices": ["online", "cash", "cheque"]
      },
      "total_installments_remaining": 34000.0,
      "payment_type": "installment",
      "payment_choices": [
        { "key": "online", "label": "Online Transfer (Razorpay)" },
        { "key": "cash", "label": "Cash" },
        { "key": "cheque", "label": "Cheque" }
      ]
    },
    "installments": [
      {
        "id": "p1b2c3d4-6666-4000-8000-000000000006",
        "student_fee": "a1b2c3d4-4444-4000-8000-000000000004",
        "student_name": "Ayushi Kerai",
        "fee_name": "CS_EXECUTIVE_JUNE_27",
        "status": "approved",
        "status_display": "Approved",
        "total_installment_amount": 34000.0,
        "total_paid_amount": 0.0,
        "total_remaining_amount": 34000.0,
        "paid_installments_count": 0,
        "total_installments_count": 4,
        "items": [
          {
            "id": "i1000001-7777-4000-8000-000000000001",
            "installment_number": 1,
            "label": "1st Installment",
            "amount": 10000.0,
            "due_date": "2027-01-15",
            "is_paid": false,
            "paid_at": null,
            "amount_paid": 0.0,
            "amount_remaining": 10000.0,
            "pending_payment_amount": 0.0,
            "payment_status": "pending",
            "is_overdue": false,
            "can_pay": true,
            "payment_choices": ["online", "cash", "cheque"]
          }
        ]
      }
    ]
  }
}
```

---

### Step 6: Collect Payment Against an Installment Item

#### Option A — Student / Parent Portal (`POST /api/v1/fees/my-fees/`)
Works identically to the remaining-fees payment flow, with `payment_type: "installment"` and `installment_item_id`. *(If `installment_item_id` is omitted with `payment_type: "installment"`, the earliest unpaid approved installment item is selected automatically.)*

##### 6A.1 Pay Installment Online (Razorpay Link)
* **Request (`application/json`):**
```json
{
  "payment_type": "installment",
  "installment_item_id": "i1000001-7777-4000-8000-000000000001",
  "payment_choice": "online"
}
```
* **Response (`200 OK`):**
```json
{
  "success": true,
  "payment_type": "installment",
  "payment_choice": "online",
  "message": "Razorpay payment link generated successfully for 1st Installment.",
  "data": {
    "student_id": "s1b2c3d4-5555-4000-8000-000000000005",
    "admission_id": 14,
    "student_fee_id": "a1b2c3d4-4444-4000-8000-000000000004",
    "installment_item_id": "i1000001-7777-4000-8000-000000000001",
    "installment_label": "1st Installment",
    "amount": 10000.0,
    "payment_link_url": "https://rzp.io/i/example123",
    "payment_link_id": "plink_Q1234567890",
    "payment_mode": "online",
    "status": "link_generated"
  }
}
```

##### 6A.2 Pay Installment via Cash or Cheque (Student Submission → Pending Verification)
* **Request (`multipart/form-data` or `application/json`):**
```json
{
  "payment_type": "installment",
  "installment_item_id": "i1000001-7777-4000-8000-000000000001",
  "payment_choice": "cheque",
  "transaction_ref": "CHQ-889900",
  "payer_bank_name": "HDFC Bank",
  "name_on_cheque": "Ramesh Kerai",
  "cheque_date": "2026-12-16",
  "payment_note": "1st installment cheque submitted"
}
```
*(For `cash`, `transaction_ref` and `payment_proof` are optional; for `cheque`, provide either `transaction_ref` or `payment_proof`. `amount` defaults to the installment item's remaining amount.)*
* **Response (`201 Created`):**
```json
{
  "success": true,
  "payment_type": "installment",
  "payment_choice": "cheque",
  "message": "1st Installment payment proof for Cheque submitted successfully! It is pending verification by the accountant and super admin.",
  "data": {
    "payment_id": "pay10001-8888-4000-8000-000000000008",
    "receipt_number": "RCT-202612-0001",
    "student_id": "s1b2c3d4-5555-4000-8000-000000000005",
    "admission_id": 14,
    "student_fee_id": "a1b2c3d4-4444-4000-8000-000000000004",
    "installment_item_id": "i1000001-7777-4000-8000-000000000001",
    "installment_label": "1st Installment",
    "amount": 10000.0,
    "payment_mode": "cheque",
    "transaction_ref": "CHQ-889900",
    "status": "approval_pending",
    "status_display": "Approval Pending",
    "payment_date": "2026-12-16",
    "payment_proof_url": null
  }
}
```
*(The Accountant/Super Admin verifies this payment in Step 6C.2 below, which automatically marks the `InstallmentItem` as paid and updates `StudentFee`.)*

#### Option B — Admin Online Payment Link (Razorpay)
* **API:** `POST /api/v1/razorpay/generate-link/`
* **Behavior:** Passing `installment_item_id` automatically sets the payment amount to `installment_item.amount`, attaches `installment_item_id` to Razorpay webhook notes, and sends the payment link to the student on WhatsApp.
* **Request (`application/json`):**
```json
{
  "student_fee_id": "a1b2c3d4-4444-4000-8000-000000000004",
  "installment_item_id": "i1000001-7777-4000-8000-000000000001"
}
```
* **Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Razorpay payment link created.",
  "data": {
    "payment_link_id": "plink_Q1234567890",
    "short_url": "https://rzp.io/i/example123",
    "amount": 10000.0,
    "payment_type": "token_full",
    "status": "created",
    "expire_by": 1766563200
  }
}
```
*(When the student completes payment on `short_url`, the Razorpay webhook creates a verified `Payment` linked to `installment_item_id` and marks the installment item paid.)*

#### Option C — Admin Manual / Offline Payment (Cash, Cheque, UPI, Online Transfer, DD)

##### 6C.1 Record Payment
* **API:** `POST /api/v1/payments/`
* **Payment Modes:** `cash`, `online`, `cheque`, `dd`, `upi`
* **Request (`application/json` or `multipart/form-data` if uploading `payment_proof`):**
```json
{
  "student": "s1b2c3d4-5555-4000-8000-000000000005",
  "student_fee": "a1b2c3d4-4444-4000-8000-000000000004",
  "installment_item": "i1000001-7777-4000-8000-000000000001",
  "amount": "10000.00",
  "payment_mode": "upi",
  "transaction_ref": "UPI-435199001122",
  "payment_date": "2026-12-16",
  "note": "1st installment received"
}
```
* **Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Payment recorded.",
  "data": {
    "id": "pay10001-8888-4000-8000-000000000008",
    "student": "s1b2c3d4-5555-4000-8000-000000000005",
    "student_name": "Ayushi Kerai",
    "student_fee": "a1b2c3d4-4444-4000-8000-000000000004",
    "installment_item": "i1000001-7777-4000-8000-000000000001",
    "amount": "10000.00",
    "payment_mode": "upi",
    "payment_mode_display": "UPI",
    "transaction_ref": "UPI-435199001122",
    "status": "approval_pending",
    "status_display": "Approval Pending",
    "receipt_number": "RCT-202612-0001",
    "payment_date": "2026-12-16",
    "note": "1st installment received",
    "refunds": [],
    "created_at": "2026-12-16T14:20:00+05:30"
  }
}
```

##### 6C.2 Verify / Approve Payment
* **API:** `POST /api/v1/payments/<payment_uuid>/verify/`
* **Roles Allowed:**
  * **Cash:** Front Desk / Accountant marks `received` → Super Admin marks `approved`.
  * **Cheque:** Accountant / Super Admin moves `collected` → `deposited` → `credited` (or `bounced`).
  * **UPI / Online / DD:** Accountant / Super Admin marks `verified` or `approved` (or `rejected`).
* **Request (`application/json`):**
```json
{
  "status": "verified",
  "note": "Verified in bank statement"
}
```
* **Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Payment verified.",
  "data": {
    "id": "pay10001-8888-4000-8000-000000000008",
    "student": "s1b2c3d4-5555-4000-8000-000000000005",
    "student_fee": "a1b2c3d4-4444-4000-8000-000000000004",
    "installment_item": "i1000001-7777-4000-8000-000000000001",
    "amount": "10000.00",
    "payment_mode": "upi",
    "status": "verified",
    "status_display": "Verified",
    "receipt_number": "RCT-202612-0001",
    "verified_by": 1,
    "verified_at": "2026-12-16T14:22:00+05:30"
  }
}
```

---

## Automatic Side Effects & Rules

| Trigger | Automatic Behavior |
| :--- | :--- |
| Payment reaches final approved status (`verified`, `approved`, `credited`) | `update_student_fee_status()` recalculates `StudentFee.amount_paid` and updates `StudentFee.status` (`partial` → `paid`). |
| Sum of verified payments for an `InstallmentItem` `>= item.amount` | `mark_installment_paid()` sets `InstallmentItem.is_paid = True` and `paid_at`. |
| All `InstallmentItem`s in a plan have `is_paid = True` | `InstallmentPlan.status` automatically transitions to `completed`. |
| Receipt generation | Payment receipt displays the installment chronology (`1st Installment`, `2nd Installment`, `3rd Installment`, `4th Installment`). |
| Unpaid installment `> 15 days` past `due_date` | `has_overdue_installment()` returns `True` and blocks student attendance QR check-in until cleared. |
| `GET /api/v1/fees/my-fees/` | Automatically sets `"installments_enabled": true` and exposes admin/accountant-created installment plans (with per-item `payment_status`, `can_pay`, and `online`/`cash`/`cheque` options). Default single-item lumpsum enrollment plans remain hidden. |
