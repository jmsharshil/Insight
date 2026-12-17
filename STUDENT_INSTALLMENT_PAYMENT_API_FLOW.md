# Student Portal Installment Payment — Cash, Cheque & Online API Flow

> **Base URL:** `/api/v1/`  
> **Student / Parent Auth:** `Authorization: Bearer <student_or_parent_access_token>`  
> **Staff Verification Auth:** `Authorization: Bearer <front_desk_accountant_or_super_admin_token>`  
> **Prerequisite:** An Admin or Accountant has already created (and, if needed, approved) an `InstallmentPlan` for the student via `POST /api/v1/installments/create/`.

---

## End-to-End Flow

```mermaid
flowchart TD
    S1["1. Student / Parent Fetches My Fees<br/>GET /api/v1/fees/my-fees/<br/>(installments_enabled: true)"] --> S2{"Choose Payment Mode<br/>for an unpaid InstallmentItem"}

    S2 -->|Online| O1["2A. Generate Razorpay Link<br/>POST /api/v1/fees/my-fees/<br/>(payment_type: installment, payment_choice: online)"]
    O1 --> O2["Student pays on Razorpay short_url<br/>(also sent via WhatsApp)"]
    O2 --> O3["Razorpay Webhook<br/>POST /api/v1/razorpay/webhook/<br/>(auto-creates verified Payment)"]
    O3 --> DONE

    S2 -->|Cash| C1["2B. Submit Cash Payment<br/>POST /api/v1/fees/my-fees/<br/>(payment_type: installment, payment_choice: cash)"]
    C1 --> C2["Front Desk / Accountant marks received<br/>POST /api/v1/payments/{id}/verify/"]
    C2 --> C3["Super Admin marks approved<br/>POST /api/v1/payments/{id}/verify/"]
    C3 --> DONE

    S2 -->|Cheque| Q1["2C. Submit Cheque Payment<br/>POST /api/v1/fees/my-fees/<br/>(payment_type: installment, payment_choice: cheque)"]
    Q1 --> Q2["Accountant / Super Admin: collected<br/>POST /api/v1/payments/{id}/verify/"]
    Q2 --> Q3["Accountant / Super Admin: deposited<br/>POST /api/v1/payments/{id}/verify/"]
    Q3 --> Q4["Accountant / Super Admin: credited (or bounced)<br/>POST /api/v1/payments/{id}/verify/"]
    Q4 --> DONE

    DONE["Auto-Sync Complete<br/>InstallmentItem.is_paid = true<br/>StudentFee updated + Receipt sent<br/>Plan → completed when all items paid"]
```

---

## Quick Endpoint Reference

| Step | Actor | Method | Endpoint | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| 1 | Student / Parent | `GET` | `/api/v1/fees/my-fees/` | Fetch assigned installment plan(s), per-item statuses, and `installment_item_id`s |
| 2A | Student / Parent | `POST` | `/api/v1/fees/my-fees/` | Pay installment **Online** (generates Razorpay link for exact installment amount) |
| 2A-W | Razorpay | `POST` | `/api/v1/razorpay/webhook/` | Auto-verifies online payment, links `installment_item`, marks item paid |
| 2B | Student / Parent | `POST` | `/api/v1/fees/my-fees/` | Submit **Cash** installment payment (`approval_pending`) |
| 2B-V | Staff | `POST` | `/api/v1/payments/<payment_id>/verify/` | Cash 2-step approval: `received` (Front Desk/Accountant) → `approved` (Super Admin) |
| 2C | Student / Parent | `POST` | `/api/v1/fees/my-fees/` | Submit **Cheque** installment payment with cheque ref/proof (`approval_pending`) |
| 2C-V | Staff | `POST` | `/api/v1/payments/<payment_id>/verify/` | Cheque 3-step lifecycle: `collected` → `deposited` → `credited` (or `bounced`) |
| 3 | Student / Parent | `GET` | `/api/v1/fees/my-fees/` | Refresh portal to see updated `is_paid`, `payment_status`, and next payable installment |

---

## Step 1: Student / Parent Fetches Assigned Installment Plan

* **API:** `GET /api/v1/fees/my-fees/`
* **Optional Query Param:** `?student_id=<student_uuid>` *(for parents linked to multiple students)*
* **Behavior:**
  * Returns `"installments_enabled": true` once an Admin/Accountant has created an installment plan for the student.
  * Auto-created default single-item lumpsum enrollment placeholders are hidden automatically.
  * Each item includes `id` (`installment_item_id`), `label` (`1st Installment`, `2nd Installment`, …), `amount`, `amount_remaining`, `payment_status`, `can_pay`, and `payment_choices: ["online", "cash", "cheque"]`.

* **Response (`200 OK`):**
```json
{
  "success": true,
  "role": "student",
  "student_id": "s1b2c3d4-5555-4000-8000-000000000005",
  "admission_id": 14,
  "admission_number": "IIPS-2026-0014",
  "data": {
    "admission_id": 14,
    "admission_number": "IIPS-2026-0014",
    "is_fully_paid": false,
    "summary": {
      "total_billed": 30000.0,
      "total_discount": 0.0,
      "total_paid": 0.0,
      "total_due": 30000.0
    },
    "installments_enabled": true,
    "installment_payment_options": {
      "next_installment": {
        "id": "i1000001-7777-4000-8000-000000000001",
        "plan_id": "p1b2c3d4-6666-4000-8000-000000000006",
        "student_fee_id": "a1b2c3d4-4444-4000-8000-000000000004",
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
      },
      "total_installments_remaining": 30000.0,
      "payment_type": "installment",
      "payment_choices": [
        { "key": "online", "label": "Online Transfer (Razorpay)" },
        { "key": "cash", "label": "Cash" },
        { "key": "cheque", "label": "Cheque" }
      ],
      "instruction": "To pay an installment, submit POST /api/v1/fees/my-fees/ with payment_type=\"installment\", installment_item_id, and payment_choice (\"online\", \"cash\", or \"cheque\"). If online: Razorpay link is generated for the installment amount. If cash/cheque: payment entry is recorded and pending verification."
    },
    "installments": [
      {
        "id": "p1b2c3d4-6666-4000-8000-000000000006",
        "student_fee": "a1b2c3d4-4444-4000-8000-000000000004",
        "student_name": "Ayushi Kerai",
        "fee_name": "CS_EXECUTIVE_JUNE_27",
        "status": "approved",
        "status_display": "Approved",
        "approved_by": null,
        "approved_at": "2026-12-16T14:10:00+05:30",
        "rejection_reason": "",
        "created_at": "2026-12-16T14:10:00+05:30",
        "total_installment_amount": 30000.0,
        "total_paid_amount": 0.0,
        "total_remaining_amount": 30000.0,
        "paid_installments_count": 0,
        "total_installments_count": 3,
        "items": [
          {
            "id": "i1000001-7777-4000-8000-000000000001",
            "plan_id": "p1b2c3d4-6666-4000-8000-000000000006",
            "student_fee_id": "a1b2c3d4-4444-4000-8000-000000000004",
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
          },
          {
            "id": "i1000002-7777-4000-8000-000000000002",
            "plan_id": "p1b2c3d4-6666-4000-8000-000000000006",
            "student_fee_id": "a1b2c3d4-4444-4000-8000-000000000004",
            "installment_number": 2,
            "label": "2nd Installment",
            "amount": 10000.0,
            "due_date": "2027-02-14",
            "is_paid": false,
            "paid_at": null,
            "amount_paid": 0.0,
            "amount_remaining": 10000.0,
            "pending_payment_amount": 0.0,
            "payment_status": "pending",
            "is_overdue": false,
            "can_pay": true,
            "payment_choices": ["online", "cash", "cheque"]
          },
          {
            "id": "i1000003-7777-4000-8000-000000000003",
            "plan_id": "p1b2c3d4-6666-4000-8000-000000000006",
            "student_fee_id": "a1b2c3d4-4444-4000-8000-000000000004",
            "installment_number": 3,
            "label": "3rd Installment",
            "amount": 10000.0,
            "due_date": "2027-03-16",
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

### Item `payment_status` Values
| `payment_status` | Meaning | `can_pay` |
| :--- | :--- | :--- |
| `pending` | Unpaid and not past `due_date` | `true` *(if plan is `approved`/`active`)* |
| `overdue` | Unpaid and past `due_date` | `true` *(if plan is `approved`/`active`)* |
| `approval_pending` | Cash/Cheque payment already submitted, awaiting staff verification | `false` |
| `paid` | Verified payments cover full item amount (`is_paid: true`) | `false` |

---

## Flow A: Online Installment Payment (Razorpay)

### A.1 Student Generates Razorpay Link for Installment
* **API:** `POST /api/v1/fees/my-fees/`
* **Request (`application/json`):**
```json
{
  "payment_type": "installment",
  "installment_item_id": "i1000001-7777-4000-8000-000000000001",
  "payment_choice": "online"
}
```
*(If `installment_item_id` is omitted while `payment_type` is `"installment"`, the earliest unpaid approved installment item is selected automatically.)*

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
    "payment_link_url": "https://rzp.io/i/inst001",
    "payment_link_id": "plink_inst_001",
    "payment_mode": "online",
    "status": "link_generated"
  }
}
```
* **What happens automatically:**
  1. Razorpay link is generated for the exact installment remaining amount (`₹10,000`) with `notes: { student_fee_id, student_id, payment_type: "installment", installment_item_id }`.
  2. Payment link is recorded in `admission.payment_history` and sent to the student via WhatsApp (`razorpay_link` template).
  3. Calling `POST` again for the **same** installment while the link is still active returns `409 Conflict` (`status: "link_already_generated"`).

### A.2 Student Pays on Razorpay → Automatic Webhook Completion
* Student opens `payment_link_url` and completes payment.
* Razorpay triggers `POST /api/v1/razorpay/webhook/` (`payment_link.paid`).
* Backend reads `notes.installment_item_id`, creates a verified `Payment` (`status: "verified"`, `payment_mode: "online"`, `installment_item: <item_1>`), calls `update_student_fee_status()` → `mark_installment_paid()`:
  * Sets `InstallmentItem.is_paid = True` and `paid_at`.
  * Updates `StudentFee.amount_paid` and `status` (`partial` / `paid`).
  * Generates and sends the PDF payment receipt showing **`1st Installment`**.
  * Marks `InstallmentPlan.status = "completed"` when all items are paid.

---

## Flow B: Cash Installment Payment

### B.1 Student Submits Cash Installment Entry
* **API:** `POST /api/v1/fees/my-fees/`
* **Request (`application/json` or `multipart/form-data` if attaching `payment_proof`):**
```json
{
  "payment_type": "installment",
  "installment_item_id": "i1000001-7777-4000-8000-000000000001",
  "payment_choice": "cash",
  "payment_note": "Cash paid at branch counter"
}
```
*(Optional: `amount` defaults to the installment item's remaining amount; cannot exceed `amount_remaining`.)*

* **Response (`201 Created`):**
```json
{
  "success": true,
  "payment_type": "installment",
  "payment_choice": "cash",
  "message": "1st Installment payment proof for Cash submitted successfully! It is pending verification by the accountant and super admin.",
  "data": {
    "payment_id": "pay10001-8888-4000-8000-000000000001",
    "receipt_number": "RCT-202612-0001",
    "student_id": "s1b2c3d4-5555-4000-8000-000000000005",
    "admission_id": 14,
    "student_fee_id": "a1b2c3d4-4444-4000-8000-000000000004",
    "installment_item_id": "i1000001-7777-4000-8000-000000000001",
    "installment_label": "1st Installment",
    "amount": 10000.0,
    "payment_mode": "cash",
    "transaction_ref": "",
    "status": "approval_pending",
    "status_display": "Approval Pending",
    "payment_date": "2026-12-16",
    "payment_proof_url": null
  }
}
```
* While pending, `GET /api/v1/fees/my-fees/` shows `"payment_status": "approval_pending"`, `"pending_payment_amount": 10000.0`, `"can_pay": false` for that item, and duplicate submissions return `409 Conflict`.

### B.2 Stage 1 — Front Desk / Accountant Marks Cash Received
* **API:** `POST /api/v1/payments/<payment_id>/verify/`
* **Roles:** `front_desk`, `accountant`, `super_admin`
* **Request (`application/json`):**
```json
{
  "status": "received",
  "note": "Cash received at front desk"
}
```
* **Response (`200 OK`):** Payment moves to `status: "received"`.

### B.3 Stage 2 — Super Admin Final Approval
* **API:** `POST /api/v1/payments/<payment_id>/verify/`
* **Roles:** `super_admin`
* **Request (`application/json`):**
```json
{
  "status": "approved",
  "note": "Cash verified and approved"
}
```
* **Response (`200 OK`):**
  * Payment moves to `status: "approved"`.
  * `InstallmentItem.is_paid` automatically becomes `true`.
  * `StudentFee.amount_paid` and `status` update, receipt PDF is sent, and `InstallmentPlan.status` becomes `"completed"` once all items are paid.

---

## Flow C: Cheque Installment Payment

### C.1 Student Submits Cheque Installment Entry
* **API:** `POST /api/v1/fees/my-fees/`
* **Validation:** Either `transaction_ref` (cheque number) **or** `payment_proof` (cheque photo) is **required** (`400` if both are missing).
* **Request (`multipart/form-data` or `application/json`):**
```json
{
  "payment_type": "installment",
  "installment_item_id": "i1000002-7777-4000-8000-000000000002",
  "payment_choice": "cheque",
  "transaction_ref": "CHQ-112233",
  "payer_bank_name": "HDFC Bank",
  "name_on_cheque": "Ramesh Kerai",
  "cheque_date": "2026-12-16",
  "payment_note": "2nd installment cheque submitted"
}
```
* **Response (`201 Created`):**
```json
{
  "success": true,
  "payment_type": "installment",
  "payment_choice": "cheque",
  "message": "2nd Installment payment proof for Cheque submitted successfully! It is pending verification by the accountant and super admin.",
  "data": {
    "payment_id": "pay10002-8888-4000-8000-000000000002",
    "receipt_number": "RCT-202612-0002",
    "student_id": "s1b2c3d4-5555-4000-8000-000000000005",
    "admission_id": 14,
    "student_fee_id": "a1b2c3d4-4444-4000-8000-000000000004",
    "installment_item_id": "i1000002-7777-4000-8000-000000000002",
    "installment_label": "2nd Installment",
    "amount": 10000.0,
    "payment_mode": "cheque",
    "transaction_ref": "CHQ-112233",
    "status": "approval_pending",
    "status_display": "Approval Pending",
    "payment_date": "2026-12-16",
    "payment_proof_url": null
  }
}
```

### C.2 Stage 1 — Accountant / Super Admin Marks Cheque Collected
* **API:** `POST /api/v1/payments/<payment_id>/verify/`
* **Roles:** `accountant`, `super_admin`
* **Request (`application/json`):**
```json
{
  "status": "collected",
  "note": "Physical cheque collected"
}
```
* **Response (`200 OK`):** `"message": "Cheque marked as collected successfully."`

### C.3 Stage 2 — Accountant / Super Admin Marks Cheque Deposited
* **API:** `POST /api/v1/payments/<payment_id>/verify/`
* **Request (`multipart/form-data` or `application/json`):**
```json
{
  "status": "deposited",
  "payer_bank_name": "HDFC Bank",
  "cheque_number": "CHQ-112233",
  "name_on_cheque": "Ramesh Kerai",
  "cheque_date": "2026-12-16",
  "deposited_amount": "10000.00",
  "deposit_bank_account": "<bank_account_uuid>",
  "deposit_date": "2026-12-17",
  "note": "Deposited in institute account"
}
```
*(Optional file: `deposit_slip`.)*
* **Response (`200 OK`):** `"message": "Cheque marked as deposited successfully."`

### C.4 Stage 3 — Accountant / Super Admin Marks Cheque Credited *(or Bounced)*
* **API:** `POST /api/v1/payments/<payment_id>/verify/`
* **Request (`application/json` — Credited):**
```json
{
  "status": "credited",
  "note": "Cheque cleared in bank statement"
}
```
* **Request (`application/json` — Bounced):**
```json
{
  "status": "bounced",
  "bounce_reason": "Insufficient funds"
}
```
* **On `credited` (`200 OK`):**
  * `InstallmentItem.is_paid` becomes `true`, `StudentFee` updates, receipt PDF is sent, and `InstallmentPlan.status` transitions to `"completed"` once all items are paid.
* **On `bounced` (`200 OK`):**
  * `InstallmentItem` remains unpaid (`can_pay: true` again in `GET /api/v1/fees/my-fees/`), allowing the student to pay that installment again.

---

## Common Error Responses (`POST /api/v1/fees/my-fees/`)

| HTTP Status | Scenario | Example Message |
| :--- | :--- | :--- |
| `400 Bad Request` | Plan not yet approved | `"This installment plan is pending approval and cannot be paid yet."` |
| `400 Bad Request` | Installment already paid | `"This installment has already been paid."` |
| `400 Bad Request` | Cheque missing number & photo | `"Please provide the cheque number (transaction_ref) or upload a photo of the cheque (payment_proof)."` |
| `400 Bad Request` | Amount exceeds installment balance | `"Payment amount (₹15000) exceeds the remaining installment amount (₹10000.00)."` |
| `403 Forbidden` | Non-student / non-parent token | `"Only students or parents can access this API."` |
| `404 Not Found` | `installment_item_id` does not belong to student | `"Installment item not found for this student."` |
| `409 Conflict` | Pending Cash/Cheque already submitted for same item | `"A payment for this installment is already submitted and pending verification."` |
| `409 Conflict` | Active unpaid Razorpay link already exists for same item | `"Your payment link for this payment is already generated. Please pay from the payment history."` |
