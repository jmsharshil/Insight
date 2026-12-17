# Cash & Cheque Payment Flow Documentation

This document describes the grouped Payment APIs, the **2-stage Cash Payment approval flow**, the **4-stage Cheque Payment lifecycle**, and **Bank Account credited/remaining capacity tracking**.

---

## 1. Payment Overview & Detail APIs

### 1.1 Payment Summary List — `GET /api/v1/payments/`

Returns **one grouped summary entry per student / admission** (no nested `payments` array), paginated by student/admission group.

- **Allowed Query Params:** `page`, `page_size`, `admission_id` / `admission`, `student_id` / `student`, `status`, `payment_mode`, `date_from`, `date_to`, `search`, `ordering`

#### Example Response (`200 OK`)
```json
{
  "success": true,
  "count": 32,
  "next": null,
  "previous": null,
  "page_size": 50,
  "data": [
    {
      "admission_id": 142,
      "admission_code": "IIPS-000142",
      "student_id": "8a72b6c1-4c3e-4fa0-86c0-798cb3d41f12",
      "admission_number": "IIPS_NA_S_CS_EXEC_J26_0001",
      "student_name": "RAHUL SHARMA",
      "student_email": "rahul@example.com",
      "student_phone": "9876543210",
      "course_name": "CS Executive",
      "batch_name": "June 2026",
      "fee_structure_name": "CS_EXECUTIVE_JUNE_26",
      "total_fees": "60000.00",
      "total_paid": "20000.00",
      "remaining_fees": "40000.00",
      "payment_count": 2,
      "latest_payment_date": "2026-12-01"
    }
  ]
}
```

---

### 1.2 Detailed Payment by Admission — `GET /api/v1/payments/<admission_id>/`

Returns the student/admission summary along with the full chronological **`payments`** array (token payment, remaining fee payments, cheque details, receipts, proofs, and statuses).

- **URL Param:** `admission_id` (integer, e.g. `/api/v1/payments/142/`)
- **Optional Query Params:** `status`, `payment_mode`, `date_from`, `date_to`

#### Example Response (`200 OK`)
```json
{
  "success": true,
  "data": {
    "admission_id": 142,
    "admission_code": "IIPS-000142",
    "student_id": "8a72b6c1-4c3e-4fa0-86c0-798cb3d41f12",
    "admission_number": "IIPS_NA_S_CS_EXEC_J26_0001",
    "student_name": "RAHUL SHARMA",
    "student_email": "rahul@example.com",
    "student_phone": "9876543210",
    "course_name": "CS Executive",
    "batch_name": "June 2026",
    "fee_structure_name": "CS_EXECUTIVE_JUNE_26",
    "total_fees": "60000.00",
    "total_paid": "20000.00",
    "remaining_fees": "40000.00",
    "payment_count": 2,
    "latest_payment_date": "2026-12-01",
    "payments": [
      {
        "id": "04127a67-6831-4eb6-b31b-193367a2354d",
        "amount": "20000.00",
        "payment_mode": "cash",
        "payment_mode_display": "Cash",
        "payment_type": "token",
        "payment_type_display": "Token Payment",
        "status": "approved",
        "status_display": "Approved",
        "receipt_number": "RCT-202611-0001",
        "payment_date": "2026-11-15",
        "transaction_ref": "CASH-001",
        "payment_proof_url": "https://.../proof.jpg",
        "payer_bank_name": "",
        "cheque_number": "",
        "name_on_cheque": "",
        "cheque_date": null,
        "deposited_amount": null,
        "deposit_bank_account": null,
        "deposit_bank_account_name": null,
        "deposit_date": null,
        "deposit_slip_url": null,
        "collected_at": null,
        "deposited_at": null,
        "credited_at": null,
        "bounced_at": null,
        "bounce_reason": "",
        "note": "Cash approved",
        "verified_at": "2026-11-15 11:00:00"
      },
      {
        "id": "4e1c7e69-f57f-45d4-821d-ed3e09a5a32f",
        "amount": "40000.00",
        "payment_mode": "cheque",
        "payment_mode_display": "Cheque",
        "payment_type": "full_payment",
        "payment_type_display": "Full Payment",
        "status": "deposited",
        "status_display": "Deposited",
        "receipt_number": "RCT-202612-0005",
        "payment_date": "2026-12-01",
        "transaction_ref": "CHQ-456789",
        "payment_proof_url": "https://.../cheque.jpg",
        "payer_bank_name": "ICICI Bank",
        "cheque_number": "CHQ-456789",
        "name_on_cheque": "Rahul Sharma",
        "cheque_date": "2026-12-01",
        "deposited_amount": "40000.00",
        "deposit_bank_account": "c1f8a210-...",
        "deposit_bank_account_name": "Insight HDFC Main — HDFC Bank (50200099988877)",
        "deposit_date": "2026-12-02",
        "deposit_slip_url": null,
        "collected_at": "2026-12-01 16:00:00",
        "deposited_at": "2026-12-02 10:30:00",
        "credited_at": null,
        "bounced_at": null,
        "bounce_reason": "",
        "note": "Deposited at HDFC CG Road branch",
        "verified_at": "2026-12-02 10:30:00"
      }
    ]
  }
}
```

---

## 2. Cash Payment Flow (`payment_mode == "cash"`)

### 2.1 Workflow Diagram

```mermaid
flowchart LR
    A["Student Submits Cash Payment<br/>status: approval_pending"] -->|"Front Desk / Accountant<br/>status: received"| B["Cash Collected<br/>status: received"]
    B -->|"Super Admin Only<br/>status: approved"| C["Final Approved<br/>status: approved<br/>(Updates total_paid, Enrolls Student, Sends Receipt)"]
    A -->|"Super Admin Direct<br/>status: approved"| C
    A -->|"Front Desk / Accountant / Super Admin<br/>status: rejected"| D["Rejected<br/>status: rejected"]
    B -->|"Super Admin Only<br/>status: rejected"| D
```

### 2.2 Rules & Role Permissions

| Role | Can mark `received`? | Can mark `approved`? | Can mark `rejected`? |
|---|---|---|---|
| `front_desk` | Yes (from `approval_pending`) | **No (`403`)** | Yes (only while `approval_pending`) |
| `accountant` | Yes (from `approval_pending`) | **No (`403`)** | Yes (only while `approval_pending`) |
| `super_admin` | Yes (from `approval_pending`) | **Yes (directly from `approval_pending` OR from `received`)** | Yes (from `approval_pending` or `received`) |

- **2-step vs Direct Approval:**
  - If **Front Desk** or **Accountant** confirms cash → status becomes **`received`**. `total_paid` is **not** updated yet, and **Super Admin** receives a notification for final approval.
  - If **Super Admin** approves (either after `received` **or directly** from `approval_pending`) → status becomes **`approved`** immediately with no second approval needed.
- **Side Effects on `approved`:**
  - Counts toward `total_paid` and `StudentFee.amount_paid`.
  - Updates `Admission` status to `enrolled` (creates `Student` profile & dispatches credentials if not already enrolled).
  - Updates installment item status (if linked) and generates/sends payment receipt.

### 2.3 Cash Payment API Calls

**Endpoint:** `POST /api/v1/payments/<payment_id>/verify/`

#### Step 1: Mark Cash as Received (`front_desk` or `accountant`)
**Request:**
```json
{
  "status": "received",
  "note": "Cash collected at front desk counter"
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Cash payment marked as received by Front Desk. Pending final approval by Super Admin.",
  "data": {
    "id": "04127a67-6831-4eb6-b31b-193367a2354d",
    "payment_mode": "cash",
    "status": "received",
    "status_display": "Received",
    "amount": "20000.00",
    "note": "Cash collected at front desk counter"
  }
}
```

> If `front_desk` or `accountant` sends `{"status": "approved"}`, the API returns **`403 Forbidden`**:
> ```json
> {
>   "success": false,
>   "message": "Permission denied. Only Super Admin can approve cash payments. Front Desk and Accountant can mark cash payments as 'received' or 'rejected'."
> }
> ```

#### Step 2: Approve Cash Payment (`super_admin` only — works from `approval_pending` or `received`)
**Request:**
```json
{
  "status": "approved",
  "note": "Cash handover verified"
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Cash payment approved successfully.",
  "data": {
    "id": "04127a67-6831-4eb6-b31b-193367a2354d",
    "payment_mode": "cash",
    "status": "approved",
    "status_display": "Approved",
    "amount": "20000.00",
    "note": "Cash handover verified"
  }
}
```

#### Reject Cash Payment
**Request:**
```json
{
  "status": "rejected",
  "note": "Invalid payment proof"
}
```

---

## 3. Cheque Payment Flow (`payment_mode == "cheque"`)

### 3.1 Workflow Diagram

```mermaid
flowchart LR
    A["Student Uploads Cheque Proof<br/>status: approval_pending"] -->|"Front Desk / Accountant / Super Admin<br/>status: collected"| B["Cheque Collected<br/>status: collected"]
    B -->|"Accountant / Super Admin<br/>status: deposited + Deposit Details"| C["Cheque Deposited<br/>status: deposited"]
    C -->|"Accountant / Super Admin<br/>status: credited"| D["Cheque Credited<br/>status: credited<br/>(+BankAccount.credited_amount,<br/>-BankAccount.remaining_capacity,<br/>Enrolls Student, Sends Receipt)"]
    C -->|"Accountant / Super Admin<br/>status: bounced"| E["Cheque Bounced<br/>status: bounced<br/>(No Bank Update, No Enrollment,<br/>Sends Bounce Email)"]
    A -->|"Accountant / Super Admin<br/>status: rejected"| F["Rejected<br/>status: rejected"]
    B -->|"Accountant / Super Admin<br/>status: rejected"| F
```

### 3.2 Rules & Role Permissions

| Role | `collected` | `deposited` | `credited` | `bounced` | `rejected` *(before deposit)* |
|---|---|---|---|---|---|
| `front_desk` | **Yes** | **No (`403`)** | **No (`403`)** | **No (`403`)** | **No (`403`)** |
| `accountant` | Yes | Yes | Yes | Yes | Yes |
| `super_admin` | Yes | Yes | Yes | Yes | Yes |

- **Strict sequential progression:**
  - `approval_pending` → `collected` (cannot jump directly to `deposited`).
  - `collected` → `deposited` (all required cheque & bank details must be submitted).
  - `deposited` → `credited` **or** `bounced` (cannot be rejected once deposited).

### 3.3 Cheque Payment API Calls

**Endpoint:** `POST /api/v1/payments/<payment_id>/verify/`

#### Step 1: Mark Cheque as Collected (`approval_pending` → `collected`)
**Request:**
```json
{
  "status": "collected",
  "note": "Physical cheque received at office"
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Cheque marked as collected successfully.",
  "data": {
    "id": "4e1c7e69-f57f-45d4-821d-ed3e09a5a32f",
    "payment_mode": "cheque",
    "status": "collected",
    "status_display": "Collected",
    "collected_at": "2026-12-01 16:00:00"
  }
}
```

#### Step 2: Mark Cheque as Deposited (`collected` → `deposited`)

All deposit details below are **required** (except `deposit_date` which defaults to today, `deposit_slip`, and `note`):

| Field | Required | Type | Description |
|---|---|---|---|
| `status` | Yes | string | Must be `"deposited"` |
| `payer_bank_name` | Yes | string | Payer's bank name printed on the cheque (e.g. `"ICICI Bank"`) |
| `cheque_number` | Yes | string | Cheque number (also synced to `transaction_ref`) |
| `name_on_cheque` | Yes | string | Account holder / drawer name printed on the cheque |
| `cheque_date` | Yes | date (`YYYY-MM-DD`) | Date written on the cheque |
| `deposited_amount` *(or `amount`)* | Yes | decimal (`> 0`) | Amount written/deposited on the cheque |
| `deposit_bank_account` *(or `bank_account`)* | Yes | UUID | Active `BankAccount` ID from `GET /api/v1/bank-accounts/` |
| `deposit_date` | No | date (`YYYY-MM-DD`) | Date cheque was deposited (defaults to today) |
| `deposit_slip` | No | file | Optional bank deposit slip upload (`multipart/form-data`) |
| `note` | No | string | Optional remarks |

**Request:**
```json
{
  "status": "deposited",
  "payer_bank_name": "ICICI Bank",
  "cheque_number": "CHQ-456789",
  "name_on_cheque": "Meera Joshi",
  "cheque_date": "2026-12-01",
  "deposited_amount": "20000.00",
  "deposit_bank_account": "c1f8a210-1234-4567-890a-bcdef1234567",
  "deposit_date": "2026-12-02",
  "note": "Deposited at HDFC CG Road branch"
}
```

**Validation Error (`400 Bad Request` if any required field is missing):**
```json
{
  "success": false,
  "message": "Please fill all required cheque deposit details.",
  "errors": {
    "payer_bank_name": "Payer bank name is required when marking cheque as deposited.",
    "cheque_number": "Cheque number is required when marking cheque as deposited.",
    "name_on_cheque": "Name on cheque is required when marking cheque as deposited.",
    "cheque_date": "Cheque date is required when marking cheque as deposited.",
    "deposited_amount": "A valid deposited amount (> 0) is required.",
    "deposit_bank_account": "Deposit bank account ID is required."
  }
}
```

> While in `deposited` status, `BankAccount.credited_amount` is **not** changed yet, `total_paid` is **not** incremented yet, and the student is **not** enrolled yet.

#### Step 3a: Mark Cheque as Credited (`deposited` → `credited`)
**Request:**
```json
{
  "status": "credited",
  "note": "Cleared in HDFC bank statement"
}
```

**Side Effects on `credited` (atomic transaction):**
1. Locks the selected `deposit_bank_account` (`select_for_update`):
   - `max_payment_amount` stays **unchanged**.
   - `credited_amount` += `deposited_amount`.
   - `remaining_capacity` = `max(0, max_payment_amount - credited_amount)`.
2. Marks payment `status = "credited"` and records `credited_at`.
3. Counts the payment in `total_paid` and updates `StudentFee.amount_paid` & `InstallmentItem`.
4. **Enrolls the student** (`Admission.status` → `"enrolled"`, creates `Student` profile & sends credentials if not already enrolled).
5. Generates and sends the payment receipt.

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Cheque credited successfully. Bank account updated and student enrolled.",
  "data": {
    "id": "4e1c7e69-f57f-45d4-821d-ed3e09a5a32f",
    "payment_mode": "cheque",
    "status": "credited",
    "status_display": "Credited",
    "amount": "20000.00",
    "deposited_amount": "20000.00",
    "payer_bank_name": "ICICI Bank",
    "cheque_number": "CHQ-456789",
    "name_on_cheque": "Meera Joshi",
    "cheque_date": "2026-12-01",
    "deposit_date": "2026-12-02",
    "deposit_bank_account": "c1f8a210-1234-4567-890a-bcdef1234567",
    "deposit_bank_account_name": "Insight HDFC Main — HDFC Bank (50200099988877)",
    "credited_at": "2026-12-03 10:15:00"
  },
  "bank_account": {
    "id": "c1f8a210-1234-4567-890a-bcdef1234567",
    "name": "Insight HDFC Main",
    "bank_name": "HDFC Bank",
    "account_number": "50200099988877",
    "ifsc_code": "HDFC0000567",
    "branch_name": "CG Road",
    "m_id": null,
    "razorpay_account_id": null,
    "is_active": true,
    "max_payment_amount": "500000.00",
    "credited_amount": "20000.00",
    "remaining_capacity": "480000.00"
  }
}
```

#### Step 3b: Mark Cheque as Bounced (`deposited` → `bounced`)
**Request:**
```json
{
  "status": "bounced",
  "bounce_reason": "Insufficient funds",
  "note": "Returned by bank on 2026-12-03"
}
```

**Side Effects on `bounced`:**
- Marks payment `status = "bounced"`, records `bounced_at` and `bounce_reason`.
- Does **not** modify `BankAccount.credited_amount` or `remaining_capacity`.
- Does **not** increment `total_paid` or enroll the student.
- Logs `payment_bounced` in admission payment history and emails the student/parent.

---

## 4. Bank Account Capacity Tracking (`GET /api/v1/bank-accounts/`)

Each `BankAccount` tracks three amount fields:

| Field | Mutable on Cheque Credit? | Description |
|---|---|---|
| `max_payment_amount` | **No** *(remains constant)* | Configured total limit of the bank account |
| `credited_amount` | **Yes** *(increases)* | Cumulative amount credited into this account |
| `remaining_capacity` | **Auto-calculated** | `max(0.00, max_payment_amount - credited_amount)` (`null` if no limit is set) |

#### Example (`GET /api/v1/bank-accounts/`)
```json
{
  "success": true,
  "count": 1,
  "data": [
    {
      "id": "c1f8a210-1234-4567-890a-bcdef1234567",
      "name": "Insight HDFC Main",
      "bank_name": "HDFC Bank",
      "account_number": "50200099988877",
      "ifsc_code": "HDFC0000567",
      "branch_name": "CG Road",
      "m_id": null,
      "razorpay_account_id": null,
      "is_active": true,
      "max_payment_amount": "500000.00",
      "credited_amount": "20000.00",
      "remaining_capacity": "480000.00"
    }
  ]
}
```

---

## 5. Frontend Action Buttons Quick Reference

| `payment_mode` | Current `status` | `front_desk` Actions | `accountant` Actions | `super_admin` Actions |
|---|---|---|---|---|
| `cash` | `approval_pending` | **Received**, **Reject** | **Received**, **Reject** | **Approve**, **Received**, **Reject** |
| `cash` | `received` | *(Waiting for Super Admin)* | *(Waiting for Super Admin)* | **Approve**, **Reject** |
| `cash` | `approved` / `rejected` | *(Final — no actions)* | *(Final — no actions)* | *(Final — no actions)* |
| `cheque` | `approval_pending` | **Collected** | **Collected**, **Reject** | **Collected**, **Reject** |
| `cheque` | `collected` | *(None)* | **Deposited** *(opens deposit form)*, **Reject** | **Deposited** *(opens deposit form)*, **Reject** |
| `cheque` | `deposited` | *(None)* | **Credited**, **Bounced** | **Credited**, **Bounced** |
| `cheque` | `credited` / `bounced` / `rejected` | *(Final — no actions)* | *(Final — no actions)* | *(Final — no actions)* |

---

## 6. Database Migrations

Apply the migrations before testing in your environment:

```bash
python manage.py migrate fees
```

Included migrations:
- `fees/migrations/0015_alter_payment_status.py` — Adds `received` and `approved` statuses.
- `fees/migrations/0016_cheque_flow_and_bank_capacity.py` — Adds cheque statuses (`collected`, `deposited`, `credited`, `bounced`), cheque detail fields on `Payment`, and `credited_amount` / `remaining_capacity` on `BankAccount` (with data backfill for existing bank accounts).
