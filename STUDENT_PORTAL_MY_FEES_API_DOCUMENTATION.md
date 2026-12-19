# Student Portal — My Fees & Remaining Fee Payment Flow

This document explains the **`/api/v1/fees/my-fees/`** API responses (using live **Admission 299** data as reference) and **exactly what should be shown in the Student Portal (mobile app)** so a student who paid their token can view and proceed with their **remaining fees** using **Online**, **Cash**, **Cheque**, or **Finance** (same flow as the admission form), as well as **ICSI Fees** when applicable.

---

## 1. Endpoints Overview

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/v1/fees/my-fees/` | Fetch complete fee summary, remaining fee amount, 24-hour escalation info, finance deadline notice, payment options (Online / Cash / Cheque / Finance / Installments), ICSI fee breakdown (only when `pay_through_institute`), payments, refunds, and payment history. |
| `POST` | `/api/v1/fees/my-fees/` | Proceed with remaining fees via **Online** (Razorpay link), **Cash** (proof upload), **Cheque** (proof upload + cheque details), **Finance** (register finance & proceed to SchoFee loan flow), **Installment**, or **ICSI Fees** (Cash only). |

- **Authentication:** `Authorization: Bearer <access_token>` (roles: `student`, `parents`)
- **Optional Query Param:** `?student_id=<uuid>` (for parents or multi-enrollment students)

---

## 2. Live Reference Response — `GET /api/v1/fees/my-fees/` (Admission 299)

Scenario: Token of **₹10,000** paid yesterday → 24-hour window elapsed → total fee escalated from **₹50,000 → ₹54,000** → remaining fee to show & pay is **₹44,000** → ICSI choice is **`pay_yourself`** (so ICSI breakdown is hidden).

```json
{
  "success": true,
  "role": "student",
  "student_id": "21915996-5883-4133-b792-efd75694f4dc",
  "admission_id": 299,
  "admission_number": "IIPS_NA_S_CSEET_J27_0002",
  "data": {
    "admission_id": 299,
    "admission_number": "IIPS_NA_S_CSEET_J27_0002",
    "is_fully_paid": false,
    "is_institute_fees_paid": false,
    "is_icsi_fees_paid": true,
    "summary": {
      "total_billed": "54000.00",
      "total_discount": "0",
      "total_paid": "10000.00",
      "total_due": "44000.00",
      "icsi_fees_payment": "pay_yourself",
      "icsi_discount_percent": 0.0,
      "icsi_fees_total": "0",
      "icsi_fees_paid": "0",
      "icsi_fees_remaining": "0",
      "icsi_fees_status": "not_applicable"
    },
    "after_24h_fee_info": {
      "has_after_24h_tier": true,
      "after_24h_fee_applied": true,
      "after_24h_fee_applied_at": "2026-12-18T13:13:55.293076+00:00",
      "original_total_amount": 50000.0,
      "after_24h_total_amount": 54000.0,
      "remaining_within_24h": 40000.0,
      "remaining_after_24h": 44000.0,
      "token_paid_at": "2026-12-18T12:57:34.221061+00:00",
      "deadline_24h": "2026-12-18T13:13:34.221061+00:00",
      "next_link_expiry": "15 days"
    },
    "finance_notice": {
      "enrolled_date": "2026-12-18",
      "deadline_date": "2027-01-02",
      "deadline_date_display": "02 Jan 2027",
      "days_left": 14,
      "days_overdue": 0,
      "is_moved_to_finance": false,
      "status": "pending_payment",
      "note": "Please pay your remaining fee of ₹44,000 within 15 days of receiving your login credentials (deadline: 02 Jan 2027, 14 day(s) remaining). If not paid within 15 days, your fee balance will automatically be moved to the finance process."
    },
    "remaining_fee_options": {
      "amount_due": 44000.0,
      "finance_notice": {
        "enrolled_date": "2026-12-18",
        "deadline_date": "2027-01-02",
        "deadline_date_display": "02 Jan 2027",
        "days_left": 14,
        "days_overdue": 0,
        "is_moved_to_finance": false,
        "status": "pending_payment",
        "note": "Please pay your remaining fee of ₹44,000 within 15 days of receiving your login credentials (deadline: 02 Jan 2027, 14 day(s) remaining). If not paid within 15 days, your fee balance will automatically be moved to the finance process."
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
    "icsi_fee_options": null,
    "installment_payment_options": null,
    "fees": [
      {
        "id": "a03e07c5-fa6c-47fb-b0d6-71f3fa4d3723",
        "fee_name": "CSEET_JUNE_27",
        "total_amount": "54000.00",
        "original_total_amount": "50000.00",
        "after_24h_fee_applied": true,
        "after_24h_fee_applied_at": "2026-12-18 18:43:55",
        "token_paid_at": "2026-12-18 18:27:34",
        "discount": "0.00",
        "amount_paid": "10000.00",
        "amount_due": "44000.00",
        "status": "partial",
        "status_display": "Partial",
        "icsi_fees_payment": "pay_yourself",
        "icsi_total_amount": "0.00",
        "icsi_amount_paid": "0.00",
        "icsi_amount_due": "0.00",
        "icsi_status": "not_applicable"
      }
    ],
    "installments": [],
    "installments_enabled": false,
    "payments": [
      {
        "id": "75eedd36-54bf-43a0-a720-a9bb739302e2",
        "amount": "10000.00",
        "fee_type": "institute",
        "fee_type_display": "Institute Fee",
        "payment_mode": "online",
        "payment_mode_display": "Online Transfer",
        "payment_type": "token",
        "payment_type_display": "Token Payment",
        "status": "verified",
        "status_display": "Verified",
        "receipt_number": "RCT-202612-0017",
        "payment_date": "2026-12-18",
        "payment_proof_url": "https://.../Receipt_RCT-202612-0017.pdf"
      }
    ],
    "refunds": [],
    "payment_history": [
      {
        "event": "payment_approved",
        "fee_type": "institute",
        "payment_type": "token",
        "payment_type_display": "Token Payment",
        "payment_choice": "online",
        "amount": 10000.0,
        "total_fees": 54000.0,
        "remaining_fees": 44000.0,
        "status": "verified",
        "date": "2026-12-18"
      },
      {
        "event": "fee_escalated_after_24h",
        "fee_type": "institute",
        "status": "fee_updated",
        "previous_total_fees": 50000.0,
        "new_total_fees": 54000.0,
        "remaining_fees": 44000.0,
        "note": "24-hour window after token payment expired. Total fee updated from ₹50,000 to ₹54,000 (remaining fee: ₹44,000).",
        "date": "2026-12-18"
      }
    ]
  }
}
```

---

## 3. Which Remaining Fee Field to Show in the Student Portal

Always read the payable remaining institute fee from:
- **`data.summary.total_due`** *(or **`data.remaining_fee_options.amount_due`**)* — e.g. **`₹44,000.00`** for Admission 299.

Do **not** calculate `50000 - 10000` locally on the app. The backend automatically computes the exact live amount:
- **Within 24 hours of token payment:** `summary.total_billed` = `50000.00`, `summary.total_due` = **`40000.00`**.
- **After 24 hours of token payment:** `summary.total_billed` automatically updates to `54000.00` (`after_24h_fee_info.after_24h_fee_applied == true`), and `summary.total_due` automatically becomes **`44000.00`**.

When **`data.remaining_fee_options != null`** (and `summary.total_due > 0`), show the **"Pay Remaining Fees"** section with the **4 options** below (mirroring the admission form):

---

## 4. Proceeding with Remaining Fees from the Student Portal (`POST /api/v1/fees/my-fees/`)

### Option 1 — Online Transfer (Razorpay)

**What to show in portal:**
- Student selects **Full Payment** → **Online (Razorpay)**.
- Show the payable amount (`remaining_fee_options.amount_due`, e.g. ₹44,000) and link expiry info (`after_24h_fee_info.next_link_expiry`, e.g. `"24 hours"` within 24h or `"15 days"` after 24h).
- On tap **"Proceed to Pay Online"**, call `POST /api/v1/fees/my-fees/` and open `payment_link_url` in browser/WebView.
- If the API returns `409 Conflict` (`status: "link_already_generated"`), open the existing `data.payment_link_url` returned in the 409 payload instead of generating a duplicate.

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
    "student_id": "21915996-5883-4133-b792-efd75694f4dc",
    "admission_id": 299,
    "student_fee_id": "a03e07c5-fa6c-47fb-b0d6-71f3fa4d3723",
    "amount": 44000.0,
    "payment_link_url": "https://rzp.io/i/xyz123",
    "payment_link_id": "plink_abc123",
    "expire_by": 1798895000,
    "expires_at": "2027-01-02T13:13:55+00:00",
    "expiry_label": "15 days",
    "fee_tier": "after_24h",
    "payment_mode": "online",
    "status": "link_generated"
  }
}
```

---

### Option 2 — Cash Payment (Proof Upload)

**What to show in portal:**
- Student selects **Full Payment** → **Cash**.
- Show the payable remaining amount (`₹44,000`), a file picker to upload the **Cash Receipt / Proof** (`payment_proof`), optional **Reference Number** (`transaction_ref`), and optional **Note** (`note`).
- On submit, display **"Cash Proof Submitted — Pending Verification"** (goes through the 2-stage Cash Flow: `approval_pending` → `received` by Front Desk/Accountant → `approved` by Super Admin).

**Request (`multipart/form-data`):**
- `payment_type`: `"full_payment"`
- `payment_choice`: `"cash"`
- `payment_proof`: image/PDF file
- `transaction_ref`: optional reference
- `note`: optional remarks

**Response (`201 Created`):**
```json
{
  "success": true,
  "payment_type": "full_payment",
  "payment_choice": "cash",
  "message": "Remaining fee payment proof for Cash submitted successfully! It is pending verification by the accountant and super admin.",
  "data": {
    "payment_id": "4e1c7e69-f57f-45d4-821d-ed3e09a5a32f",
    "receipt_number": "RCT-202612-0018",
    "student_id": "21915996-5883-4133-b792-efd75694f4dc",
    "admission_id": 299,
    "student_fee_id": "a03e07c5-fa6c-47fb-b0d6-71f3fa4d3723",
    "amount": 44000.0,
    "payment_mode": "cash",
    "transaction_ref": "CASH-REM-299",
    "status": "approval_pending",
    "status_display": "Approval Pending",
    "payment_date": "2026-12-19",
    "payment_proof_url": "https://.../payments/proofs/cash_receipt.jpg"
  }
}
```

---

### Option 3 — Cheque Payment (Proof Upload + Cheque Details)

**What to show in portal:**
- Student selects **Full Payment** → **Cheque**.
- Show the payable remaining amount (`₹44,000`) and input fields matching the admission form:
  - **Cheque Photo / Proof** (`payment_proof`) and/or **Cheque Number** (`transaction_ref` / `cheque_number`) *(at least one is required)*
  - Optional: **Payer Bank Name** (`payer_bank_name`), **Name on Cheque** (`name_on_cheque`), **Cheque Date** (`cheque_date`, `YYYY-MM-DD`), **Note** (`note`).
- On submit, display **"Cheque Submitted — Pending Collection & Clearance"** (goes through the 4-stage Cheque Flow: `approval_pending` → `collected` → `deposited` → `credited` / `bounced`).

**Request (`multipart/form-data`):**
- `payment_type`: `"full_payment"`
- `payment_choice`: `"cheque"`
- `payment_proof`: cheque photo/PDF
- `transaction_ref` / `cheque_number`: cheque number
- `payer_bank_name`, `name_on_cheque`, `cheque_date`, `note`: optional

**Response (`201 Created`):**
Same structure as Cash above with `"payment_choice": "cheque"`, `"payment_mode": "cheque"`, and `"status": "approval_pending"`.

---

### Option 4 — Finance (Same SchoFee Loan Flow as Admission Form)

**What to show in portal:**
- Student selects **Installment / Finance**.
- **Step 1 (Register Finance on My Fees):** Call `POST /api/v1/fees/my-fees/` with `{"payment_type": "finance"}`. No immediate payment is taken; the backend marks the admission for finance and returns `admission_id` (`299`) and `amount_due` (`44000.0`).
- **Step 2 (Proceed to SchoFee Loan Steps — identical to Admission Form):** Using the returned `admission_id` (`299`) and remaining `amount_due` (`44000.0`), take the student through the exact same Finance/Loan flow documented in `SCHOFEE_API_FLOW.md`:
  1. Fetch banks/courses (`GET /api/v1/finance/courses/`, `GET /api/v1/finance/banks/`)
  2. Student KYC & onboarding (`POST /api/v1/finance/students/`)
  3. Create loan application (`POST /api/v1/finance/loans/` with `admission_id` & remaining loan amount)
  4. Consents & Required Actions → Participant OTP verification
  5. Credit Report & Bureau OTP → Bank Statements upload & validation
  6. Offer Evaluation → Select NBFC Offer → Pay Processing Fee → Final Submit
- **If Finance is Rejected:** Admin/Accountant creates an Installment Plan for the student → on the next `GET /api/v1/fees/my-fees/`, `data.installments_enabled` becomes `true`, `data.installments` lists each due installment, and `"Pay Installment"` (`payment_type: "installment"` + `installment_item_id`) appears automatically with Online / Cash / Cheque options.

**Step 1 Request (`application/json`):**
```json
{
  "payment_type": "finance"
}
```

**Step 1 Response (`200 OK`):**
```json
{
  "success": true,
  "payment_type": "finance",
  "message": "Installment/Finance option selected. No immediate payment is required. Our finance team will assist you with the process.",
  "data": {
    "student_id": "21915996-5883-4133-b792-efd75694f4dc",
    "admission_id": 299,
    "student_fee_id": "a03e07c5-fa6c-47fb-b0d6-71f3fa4d3723",
    "payment_type": "finance",
    "amount_due": 44000.0,
    "status": "finance_selected"
  }
}
```

---

## 5. ICSI Fees Section (Conditional Display Rules)

| API Condition | What Should Be Shown in Student Portal |
|---|---|
| **`summary.icsi_fees_payment == "pay_yourself"`** OR **`data.icsi_fee_options == null`** OR **`summary.icsi_fees_status == "not_applicable"`** *(like Admission 299)* | **Hide the entire ICSI Fees section.** Do not show any ICSI fee breakdown, balance, or pay button. |
| **`summary.icsi_fees_payment == "pay_through_institute"`** AND **`data.icsi_fee_options != null`** | **Show a separate "ICSI Fees" card** with Registration Fee + Exam Fee breakdown, optional `"50% SC/ST Concession Applied"` badge (when `is_sc_st_concession == true`), and a **Cash-only** payment flow. |

### Submitting ICSI Fees (Only when `pay_through_institute` and `icsi_fee_options.amount_due > 0`)

- Student can pay ICSI fees **independently** (either before or after paying remaining institute fees).
- **Cash only** (`payment_type: "icsi_fees"`, `payment_choice: "cash"`, `payment_proof: <file>`). Do not show Online, Cheque, or Finance options for ICSI fees.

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
    "receipt_number": "RCT-202612-0020",
    "fee_type": "icsi",
    "payment_type": "icsi_fees",
    "payment_type_display": "ICSI Fees",
    "amount": 9000.0,
    "payment_mode": "cash",
    "status": "approval_pending",
    "status_display": "Approval Pending",
    "payment_proof_url": "https://.../payments/proofs/icsi_receipt.jpg"
  }
}
```
*(For `sc_st` students, `amount` automatically defaults to 50%, e.g. `4500.0`.)*

---

## 6. Screen-by-Screen Display Checklist for Student Portal

1. **Top Institute Fee Summary Card:**
   - **Total Course Fees:** `summary.total_billed` (₹54,000 for Admission 299; if `after_24h_fee_info.after_24h_fee_applied == true`, optionally note original fee was ₹50,000)
   - **Total Paid:** `summary.total_paid` (₹10,000)
   - **Remaining Fees:** `summary.total_due` (**₹44,000**)
   - **Status Badge:** `Paid` if `is_institute_fees_paid == true`, else `Pending` / `Partial`.
2. **Notices (only when `summary.total_due > 0`):**
   - **24-Hour Fee Escalation Banner:** From `after_24h_fee_info` — shows deadline before escalation, or confirms post-24h fee (`₹54,000` total / `₹44,000` remaining) is active.
   - **15-Day Finance Notice:** From `finance_notice.note` (shows `days_left` and `deadline_date_display`, or moved-to-finance notice if `is_moved_to_finance == true`).
3. **Proceed to Pay Remaining Fees Action (only when `remaining_fee_options != null`):**
   - Show the 4 options matching the admission form: **Online (Razorpay)**, **Cash**, **Cheque**, and **Finance** (plus **Pay Installment** when `installments_enabled == true`).
4. **Separate ICSI Fees Card (only when `icsi_fee_options != null`):**
   - Show Registration + Exam breakdown, SC/ST 50% badge (if applicable), status (`Pending` / `Approval Pending` / `Received` / `Paid`), and **Cash-only** proof upload button when unpaid and no pending proof exists.
   - **Completely hidden** when `pay_yourself` (`icsi_fee_options == null`).
5. **Payments & Payment History List:**
   - Show all rows from `data.payments` and `data.payment_history` with clear labels (`Token Payment`, `Full Payment`, `Installment`, `ICSI Fees`), status badges (`Verified`, `Approved`, `Approval Pending`, `Received`, `Collected`, `Deposited`, `Credited`, `Expired`, `Rejected`, `Bounced`, `Fee Updated`), and receipt/proof viewer links.
6. **Overall Completion State:**
   - Use `is_institute_fees_paid`, `is_icsi_fees_paid`, and `is_fully_paid` to control card badges — only mark the whole fee screen **"All Fees Paid"** when `is_fully_paid == true`.
