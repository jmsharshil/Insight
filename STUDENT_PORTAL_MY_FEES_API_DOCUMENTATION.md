# Student Portal — My Fees API Documentation

This document describes the **`/api/v1/fees/my-fees/`** API request/response payloads and **what should be shown in the Student Portal (mobile app)** for:

- Institute / Course Fees (including remaining fees, 24-hour fee escalation, link expiry, and 15-day finance rule)
- Separate ICSI Fees (`pay_through_institute` vs. `pay_yourself`, including the 50% SC/ST concession and cash-only payment flow)
- Payment History and approval status tracking

---

## 1. Endpoints Overview

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/v1/fees/my-fees/` | Fetch complete fee summary, remaining institute fee options, ICSI fee breakdown/options, installments, payments, refunds, and payment history for the logged-in student (or parent). |
| `POST` | `/api/v1/fees/my-fees/` | Submit a remaining institute fee payment (online/cash/cheque), an installment payment, a finance request, or an **ICSI fee cash payment proof**. |

- **Authentication:** `Authorization: Bearer <access_token>` (roles: `student`, `parents`)
- **Optional Query Param (for parents or multi-enrollment students):** `?student_id=<uuid>`

---

## 2. `GET /api/v1/fees/my-fees/` — Response Examples

### 2.1 Example A: Token Paid + Remaining Institute Fees + ICSI `pay_through_institute` (General / OBC)

```json
{
  "success": true,
  "role": "student",
  "student_id": "8a72b6c1-4c3e-4fa0-86c0-798cb3d41f12",
  "admission_id": 297,
  "admission_number": "IIPS_NA_S_CSEET_M26_0001",
  "payment_history": [
    {
      "event": "payment_approved",
      "fee_type": "institute",
      "fee_type_display": "Institute Fee",
      "payment_type": "token",
      "payment_type_display": "Token Payment",
      "payment_choice": "online",
      "payment_choice_display": "Online",
      "amount": 10000.0,
      "total_fees": 50000.0,
      "remaining_fees": 40000.0,
      "receipt_number": "RCT-202612-0001",
      "status": "verified",
      "date": "2026-12-18",
      "payment_proof": null,
      "note": "Auto-verified from admission #297."
    }
  ],
  "data": {
    "admission_id": 297,
    "admission_number": "IIPS_NA_S_CSEET_M26_0001",
    "is_fully_paid": false,
    "is_institute_fees_paid": false,
    "is_icsi_fees_paid": false,
    "summary": {
      "total_billed": "50000.00",
      "total_discount": "0.00",
      "total_paid": "10000.00",
      "total_due": "40000.00",
      "icsi_fees_payment": "pay_through_institute",
      "icsi_discount_percent": 0.0,
      "icsi_fees_total": "9000.00",
      "icsi_fees_paid": "0.00",
      "icsi_fees_remaining": "9000.00",
      "icsi_fees_status": "pending"
    },
    "after_24h_fee_info": {
      "has_after_24h_tier": true,
      "after_24h_fee_applied": false,
      "after_24h_fee_applied_at": null,
      "original_total_amount": 50000.0,
      "after_24h_total_amount": 53000.0,
      "remaining_within_24h": 40000.0,
      "remaining_after_24h": 43000.0,
      "token_paid_at": "2026-12-18T09:20:00+00:00",
      "deadline_24h": "2026-12-19T09:20:00+00:00",
      "next_link_expiry": "24 hours"
    },
    "finance_notice": {
      "enrolled_date": "2026-12-18",
      "deadline_date": "2027-01-02",
      "deadline_date_display": "02 Jan 2027",
      "days_left": 15,
      "days_overdue": 0,
      "is_moved_to_finance": false,
      "status": "pending_payment",
      "note": "Please pay your remaining fee of ₹40,000 within 15 days of receiving your login credentials (deadline: 02 Jan 2027, 15 day(s) remaining). If not paid within 15 days, your fee balance will automatically be moved to the finance process."
    },
    "remaining_fee_options": {
      "amount_due": 40000.0,
      "finance_notice": {
        "enrolled_date": "2026-12-18",
        "deadline_date": "2027-01-02",
        "deadline_date_display": "02 Jan 2027",
        "days_left": 15,
        "days_overdue": 0,
        "is_moved_to_finance": false,
        "status": "pending_payment",
        "note": "..."
      },
      "payment_types": [
        { "key": "full_payment", "label": "Full Payment" },
        { "key": "finance", "label": "Installment/Finance (No Immediate Payment)" }
      ],
      "payment_choices": [
        { "key": "online", "label": "Online Transfer (Razorpay)" },
        { "key": "cash", "label": "Cash" },
        { "key": "cheque", "label": "Cheque" }
      ],
      "instruction": "..."
    },
    "icsi_fee_options": {
      "icsi_fees_payment": "pay_through_institute",
      "total_amount": 9000.0,
      "base_total_amount": 9000.0,
      "icsi_discount_percent": 0.0,
      "is_sc_st_concession": false,
      "amount_paid": 0.0,
      "amount_due": 9000.0,
      "icsi_registration_fees": 7500.0,
      "icsi_exam_fees": 1500.0,
      "status": "pending",
      "payment_type": "icsi_fees",
      "payment_choices": [
        { "key": "cash", "label": "Cash" }
      ],
      "has_pending_payment": false,
      "pending_payment": null,
      "instruction": "ICSI fees of ₹9,000 must be paid in Cash. Submit POST /api/v1/fees/my-fees/ with payment_type='icsi_fees', payment_choice='cash', and upload payment_proof."
    },
    "installment_payment_options": null,
    "fees": [
      {
        "id": "b12c34d5-1111-4222-8333-444455556666",
        "student": "8a72b6c1-4c3e-4fa0-86c0-798cb3d41f12",
        "student_name": "TULSI KERAI",
        "fee_structure": "c56d78e9-1111-4222-8333-444455556666",
        "fee_name": "CSEET_MAY_26",
        "total_amount": "50000.00",
        "original_total_amount": null,
        "after_24h_fee_applied": false,
        "after_24h_fee_applied_at": null,
        "token_paid_at": "2026-12-18T09:20:00Z",
        "discount": "0.00",
        "amount_paid": "10000.00",
        "amount_due": "40000.00",
        "status": "partial",
        "status_display": "Partial",
        "icsi_fees_payment": "pay_through_institute",
        "icsi_total_amount": "9000.00",
        "icsi_amount_paid": "0.00",
        "icsi_amount_due": "9000.00",
        "icsi_status": "pending",
        "icsi_status_display": "Pending",
        "due_date": "2027-01-17",
        "created_at": "2026-12-18T09:20:00Z",
        "course_name": "CSEET",
        "batch_name": "CSEET May 2026"
      }
    ],
    "installments": [],
    "installments_enabled": false,
    "payments": [
      {
        "id": "04127a67-6831-4eb6-b31b-193367a2354d",
        "amount": "10000.00",
        "fee_type": "institute",
        "fee_type_display": "Institute Fee",
        "payment_mode": "online",
        "payment_mode_display": "Online Transfer",
        "payment_type": "token",
        "payment_type_display": "Token Payment",
        "status": "verified",
        "status_display": "Verified",
        "receipt_number": "RCT-202612-0001",
        "payment_date": "2026-12-18",
        "transaction_ref": "pay_token_123",
        "payment_proof_url": null,
        "note": "Auto-verified from admission #297."
      }
    ],
    "refunds": [],
    "payment_history": [
      {
        "event": "payment_approved",
        "fee_type": "institute",
        "fee_type_display": "Institute Fee",
        "payment_type": "token",
        "payment_type_display": "Token Payment",
        "payment_choice": "online",
        "payment_choice_display": "Online",
        "amount": 10000.0,
        "total_fees": 50000.0,
        "remaining_fees": 40000.0,
        "receipt_number": "RCT-202612-0001",
        "status": "verified",
        "date": "2026-12-18",
        "payment_proof": null,
        "note": "Auto-verified from admission #297."
      }
    ]
  }
}
```

---

### 2.2 Example B: When Student Chose `pay_yourself` for ICSI Fees

Only the `summary` and `icsi_fee_options` fields change:

```json
{
  "data": {
    "is_fully_paid": false,
    "is_institute_fees_paid": false,
    "is_icsi_fees_paid": true,
    "summary": {
      "total_billed": "50000.00",
      "total_discount": "0.00",
      "total_paid": "10000.00",
      "total_due": "40000.00",
      "icsi_fees_payment": "pay_yourself",
      "icsi_discount_percent": 0.0,
      "icsi_fees_total": "0.00",
      "icsi_fees_paid": "0.00",
      "icsi_fees_remaining": "0.00",
      "icsi_fees_status": "not_applicable"
    },
    "icsi_fee_options": null
  }
}
```

---

### 2.3 Example C: When Student Category is `sc_st` + `pay_through_institute` (50% ICSI Concession)

```json
{
  "data": {
    "summary": {
      "total_billed": "50000.00",
      "total_discount": "0.00",
      "total_paid": "50000.00",
      "total_due": "0.00",
      "icsi_fees_payment": "pay_through_institute",
      "icsi_discount_percent": 50.0,
      "icsi_fees_total": "4500.00",
      "icsi_fees_paid": "0.00",
      "icsi_fees_remaining": "4500.00",
      "icsi_fees_status": "pending"
    },
    "remaining_fee_options": null,
    "icsi_fee_options": {
      "icsi_fees_payment": "pay_through_institute",
      "total_amount": 4500.0,
      "base_total_amount": 9000.0,
      "icsi_discount_percent": 50.0,
      "is_sc_st_concession": true,
      "amount_paid": 0.0,
      "amount_due": 4500.0,
      "icsi_registration_fees": 3750.0,
      "icsi_exam_fees": 750.0,
      "status": "pending",
      "payment_type": "icsi_fees",
      "payment_choices": [
        { "key": "cash", "label": "Cash" }
      ],
      "has_pending_payment": false,
      "pending_payment": null,
      "instruction": "ICSI fees of ₹4,500 (50% SC/ST concession applied) must be paid in Cash. Submit POST /api/v1/fees/my-fees/ with payment_type='icsi_fees', payment_choice='cash', and upload payment_proof."
    }
  }
}
```

---

### 2.4 Example D: After 24 Hours Without Paying Remaining Institute Fees (Fee Escalated ₹50,000 → ₹53,000)

```json
{
  "data": {
    "summary": {
      "total_billed": "53000.00",
      "total_discount": "0.00",
      "total_paid": "10000.00",
      "total_due": "43000.00"
    },
    "after_24h_fee_info": {
      "has_after_24h_tier": true,
      "after_24h_fee_applied": true,
      "after_24h_fee_applied_at": "2026-12-19T09:25:00+00:00",
      "original_total_amount": 50000.0,
      "after_24h_total_amount": 53000.0,
      "remaining_within_24h": 40000.0,
      "remaining_after_24h": 43000.0,
      "token_paid_at": "2026-12-18T09:20:00+00:00",
      "deadline_24h": "2026-12-19T09:20:00+00:00",
      "next_link_expiry": "15 days"
    },
    "remaining_fee_options": {
      "amount_due": 43000.0
    }
  }
}
```

---

## 3. `POST /api/v1/fees/my-fees/` — Submitting Payments

### 3.1 Pay Remaining Institute Fees (Online — Razorpay Link)

**Request (`application/json`):**
```json
{
  "payment_type": "full_payment",
  "payment_choice": "online"
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "payment_type": "full_payment",
  "payment_choice": "online",
  "message": "Razorpay payment link generated successfully for remaining fees.",
  "data": {
    "student_id": "8a72b6c1-4c3e-4fa0-86c0-798cb3d41f12",
    "admission_id": 297,
    "student_fee_id": "b12c34d5-1111-4222-8333-444455556666",
    "amount": 40000.0,
    "payment_link_url": "https://rzp.io/i/xyz123",
    "payment_link_id": "plink_abc123",
    "expire_by": 1797673200,
    "expires_at": "2026-12-19T09:20:00+00:00",
    "expiry_label": "24 hours",
    "fee_tier": "within_24h",
    "payment_mode": "online",
    "status": "link_generated"
  }
}
```
> After the 24-hour window expires, `amount` automatically becomes `43000.0`, `fee_tier` becomes `"after_24h"`, and `expiry_label` becomes `"15 days"`.

---

### 3.2 Pay Remaining Institute Fees (Cash or Cheque Proof Upload)

**Request (`multipart/form-data`):**
- `payment_type`: `"full_payment"`
- `payment_choice`: `"cash"` or `"cheque"`
- `payment_proof`: proof image/PDF file
- `transaction_ref`: receipt/cheque reference *(optional for cash; required if no proof for cheque)*
- `note`: optional remarks
- *(Cheque optional details: `payer_bank_name`, `cheque_number`, `name_on_cheque`, `cheque_date`)*

**Response (`201 Created`):**
```json
{
  "success": true,
  "payment_type": "full_payment",
  "payment_choice": "cash",
  "message": "Remaining fee payment proof for Cash submitted successfully! It is pending verification by the accountant and super admin.",
  "data": {
    "payment_id": "4e1c7e69-f57f-45d4-821d-ed3e09a5a32f",
    "receipt_number": "RCT-202612-0002",
    "student_id": "8a72b6c1-4c3e-4fa0-86c0-798cb3d41f12",
    "admission_id": 297,
    "student_fee_id": "b12c34d5-1111-4222-8333-444455556666",
    "amount": 40000.0,
    "payment_mode": "cash",
    "transaction_ref": "CASH-REM-001",
    "status": "approval_pending",
    "status_display": "Approval Pending",
    "payment_date": "2026-12-18",
    "payment_proof_url": "https://.../payments/proofs/cash_receipt.jpg"
  }
}
```

---

### 3.3 Pay ICSI Fees (Cash Only — Proof Upload)

**Request (`multipart/form-data`):**
- `payment_type`: `"icsi_fees"`
- `payment_choice`: `"cash"` *(only Cash is allowed; sending `"online"` or `"cheque"` returns `400 Bad Request`)*
- `payment_proof`: cash receipt / proof image or PDF
- `transaction_ref`: optional reference number
- `note`: optional remarks
- `amount`: optional *(automatically defaults to remaining ICSI amount — e.g. `9000.0` for General/OBC or `4500.0` for SC/ST)*

**Response (`201 Created`):**
```json
{
  "success": true,
  "payment_type": "icsi_fees",
  "payment_choice": "cash",
  "fee_type": "icsi",
  "message": "ICSI fee cash payment proof submitted successfully! It is pending verification by Front Desk / Accountant and final approval by Super Admin.",
  "data": {
    "payment_id": "9f8e7d6c-5b4a-4321-8765-abcdef123456",
    "receipt_number": "RCT-202612-0005",
    "student_id": "8a72b6c1-4c3e-4fa0-86c0-798cb3d41f12",
    "admission_id": 297,
    "student_fee_id": "b12c34d5-1111-4222-8333-444455556666",
    "fee_type": "icsi",
    "fee_type_display": "ICSI Fee",
    "payment_type": "icsi_fees",
    "payment_type_display": "ICSI Fees",
    "amount": 9000.0,
    "payment_mode": "cash",
    "transaction_ref": "ICSI-CASH-001",
    "status": "approval_pending",
    "status_display": "Approval Pending",
    "payment_date": "2026-12-18",
    "payment_proof_url": "https://.../payments/proofs/icsi_receipt.jpg"
  }
}
```

> **Error Responses to Handle in UI:**
> - `400 Bad Request` — Non-cash mode used for `icsi_fees`, student opted `pay_yourself`, ICSI fee already paid, or amount exceeds remaining balance.
> - `409 Conflict` — An active unpaid Razorpay link already exists (for institute fees), or an ICSI cash payment proof is already submitted and waiting for approval.

---

## 4. What Should Be Shown in the Student Portal (Mobile App)

### 4.1 Institute / Course Fees Section (Always Shown)
1. **Fee Summary Card:**
   - Display **Total Course Fees** (`summary.total_billed`), **Discount** (`summary.total_discount` if > 0), **Total Paid** (`summary.total_paid`), and **Remaining Fees** (`summary.total_due`).
   - Show overall institute status badge:
     - If `is_institute_fees_paid` is `true` (`summary.total_due == 0`): show **Paid** badge and hide the "Pay Remaining Fees" action.
     - If `summary.total_due > 0`: show **Pending / Partial** badge and show the **"Proceed to Pay Remaining Fees"** button.
2. **24-Hour Fee Escalation Banner (when `after_24h_fee_info` is present and `summary.total_due > 0`):**
   - While `after_24h_fee_applied` is `false`: inform the student of the `deadline_24h` cutoff — paying before the deadline keeps the remaining fee at `remaining_within_24h` (₹40,000); after the deadline it increases to `remaining_after_24h` (₹43,000).
   - Once `after_24h_fee_applied` is `true`: show an informational note that the 24-hour window has passed, so the updated total fee (`after_24h_total_amount`, ₹53,000) and remaining balance (`summary.total_due`, ₹43,000) apply.
3. **15-Day Finance Deadline Notice (when `finance_notice` is present):**
   - Show `finance_notice.note` (days left or moved-to-finance message).
4. **Proceed to Pay Remaining Fees Flow (when `remaining_fee_options` is not `null`):**
   - Let the student choose from `remaining_fee_options.payment_types` (`Full Payment`, `Installment/Finance`, and `Pay Installment` if `installments_enabled` is `true`).
   - For `Full Payment` or `Installment`, let the student choose from `Online (Razorpay)`, `Cash`, or `Cheque`:
     - **Online:** calls `POST /api/v1/fees/my-fees/` and opens `payment_link_url`, showing the link expiry label (`expiry_label`, e.g. `"24 hours"` or `"15 days"`).
     - **Cash / Cheque:** lets the student upload proof image/PDF, enter reference/cheque details, and submit; shows `"Pending Verification"` once submitted.

---

### 4.2 ICSI Fees Section (Conditional Display Rules)

| Condition in API Response | What to Show in Student Portal |
|---|---|
| **`summary.icsi_fees_payment == "pay_yourself"`** OR **`icsi_fee_options == null`** OR **`summary.icsi_fees_status == "not_applicable"`** | **Hide the entire ICSI Fees section.** Do not show any ICSI fee breakdown, ICSI total/remaining balance, or ICSI pay button anywhere on the screen. |
| **`summary.icsi_fees_payment == "pay_through_institute"`** AND **`icsi_fee_options != null`** | **Show a separate "ICSI Fees" card** (distinct from Institute Course Fees — never add ICSI fees into the ₹50,000 course fee total). |

When the **ICSI Fees** card is shown (`pay_through_institute`):
1. **ICSI Fee Breakdown:**
   - **ICSI Registration Fees:** `icsi_fee_options.icsi_registration_fees` (e.g. ₹7,500 — or ₹3,750 for SC/ST)
   - **ICSI Exam Fees:** `icsi_fee_options.icsi_exam_fees` (e.g. ₹1,500 — or ₹750 for SC/ST)
   - **SC/ST Concession Badge (only when `icsi_fee_options.is_sc_st_concession` is `true`):** display `"50% SC/ST Concession Applied"` and optionally show the original `base_total_amount` (₹9,000) struck through next to the payable `total_amount` (₹4,500).
   - **ICSI Total / Paid / Remaining:** `icsi_fee_options.total_amount`, `amount_paid`, and `amount_due`.
2. **ICSI Payment Action & Status States (Independent of Institute Fees):**
   - The student can pay ICSI fees **either before or after** paying remaining institute fees.
   - **Only Cash mode** is displayed (`icsi_fee_options.payment_choices` only contains `Cash`). Do not show Online/Razorpay or Cheque options for ICSI fees.
   - Display state based on `summary.icsi_fees_status` and `icsi_fee_options.has_pending_payment`:
     - **`pending`** (`has_pending_payment == false`): Show **"Pay ICSI Fees (Cash)"** button → opens cash proof upload form (proof upload + optional reference/note) → submits `POST /api/v1/fees/my-fees/` with `payment_type="icsi_fees"`, `payment_choice="cash"`.
     - **`approval_pending`** (`has_pending_payment == true`): Disable the submit button and show **"Cash Proof Submitted — Pending Front Desk / Accountant Verification"** along with `pending_payment.receipt_number`, `amount`, and uploaded proof preview.
     - **`received`** (`has_pending_payment == true`): Disable the submit button and show **"Cash Received — Pending Final Approval by Super Admin"**.
     - **`paid`** (`is_icsi_fees_paid == true`): Show **"ICSI Fees Paid"** green badge and hide the pay button.
     - **If previously rejected:** status returns to `pending` (`has_pending_payment == false`), the rejected entry remains visible in Payment History with the rejection reason, and the student can tap **"Pay ICSI Fees (Cash)"** again to re-upload proof.

---

### 4.3 Payments & Payment History Section (Always Shown)
- Render entries from `data.payments` and `data.payment_history` in chronological order.
- Clearly tag every entry with its fee category and payment type so students can tell Institute payments apart from ICSI payments at a glance:
  - `fee_type == "institute"` → e.g. **Token Payment**, **Full Payment**, **Installment**
  - `fee_type == "icsi"` → **ICSI Fees (Cash)**
- Show for each entry: **Amount**, **Mode** (`Online` / `Cash` / `Cheque`), **Date**, **Receipt Number**, **Status Badge** (`Verified` / `Approved` / `Approval Pending` / `Received` / `Collected` / `Deposited` / `Credited` / `Expired` / `Rejected` / `Bounced`), and a **View Proof / Receipt** button when `payment_proof_url` is present.
- If a Razorpay link entry in `payment_history` has `status == "expired"`, show an **"Expired"** badge and prompt the student to generate a new link from the Remaining Fees card.

---

### 4.4 Overall Completion State
- **`is_institute_fees_paid == true` and `is_icsi_fees_paid == false`:** Show Institute Fees as **Paid**, while keeping the **ICSI Fees** card active with its pending Cash payment button (do not mark the entire fee screen as fully settled yet).
- **`is_fully_paid == true`:** Both Institute Fees and applicable ICSI Fees (or `pay_yourself`) are completely settled — show **"All Fees Paid"** state with Payment History & receipts accessible.
