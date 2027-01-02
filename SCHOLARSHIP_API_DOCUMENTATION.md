# Lead Scholarship API Documentation

> **Base URL:** `/api/v1/`  
> **Auth Header:** `Authorization: Bearer <access_token>`  
> **Content-Type:** `application/json`

---

## 1. Overview & Workflow

When a counsellor moves a lead's status to **`converted`**, they can optionally grant a scholarship to that student alongside the conversion `note` using up to **2 distinct criteria** from the **5 predefined criteria**.

### End-to-End Lifecycle
1. **Counsellor converts lead (`PATCH /api/v1/leads/<lead_id>/status/`):**
   - Selects 0, 1, or up to 2 distinct criteria and enters an amount for each.
   - If **`Student's Reference`** (`student_reference`) is selected in either slot, the referring student's name (`student_reference_name`) is **required**.
   - `total_scholarship_amount` is automatically calculated as `scholarship_1_amount + scholarship_2_amount`.
   - The `LeadScholarship` record is created with `status = "pending"`, and `super_admin` users receive an action-required approval notification.
2. **Admission Form Before Approval:**
   - Students can open and submit their admission form even while a scholarship is still `pending`.
   - Until approved by Super Admin, `applied_scholarship_amount` / `scholarship_amount` is `0.00` (not deducted from payable fees), while `fee_breakdown` still indicates `scholarship_status: "pending"` and `requested_scholarship_amount`.
3. **Super Admin Approval or Rejection:**
   - **Approve (`POST`/`PATCH /api/v1/leads/scholarships/<id>/approve/`):** Super Admin approves the request (optionally adjusting criteria, amounts, or `student_reference_name`, and adding a `review_note`).
   - Upon approval, the scholarship is **automatically applied** to:
     - The `Lead` (`approved_scholarship_amount`)
     - The linked `Admission` (`total_fees`, `remaining_fees`, `payment_amount`, `fee_breakdown`, pending payment records / Razorpay link)
     - Any existing `StudentFee` records (`discount`, `discount_reason`, `amount_due`, and unpaid lumpsum `InstallmentItem`)
   - **Reject (`POST`/`PATCH /api/v1/leads/scholarships/<id>/reject/`):** Super Admin rejects with an optional `review_note`. Fees remain unchanged.
4. **Fee Deduction Rules:**
   - Approved scholarship is deducted from **Institute Fees only** (`net_institute_fees = max(0, original_total_fees - scholarship_amount)`).
   - **ICSI Fees** remain completely separate and unaffected by scholarship.
   - **Token Amount** remains unchanged unless the net institute fee after scholarship is lower than the token amount (in which case token caps at the net institute fee).

---

## 2. Data Model & Criteria

### Model: `LeadScholarship` (`leads/models.py`, table `lead_scholarships`)

| Field | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `id` | `BigAutoField` | Auto | Primary key |
| `lead` | `OneToOneField(Lead)` | — | Linked lead (`related_name='scholarship'`) |
| `scholarship_1_criteria` | `CharField(40)` | `""` | First scholarship criterion key |
| `scholarship_1_amount` | `DecimalField(10, 2)` | `0.00` | Amount for criterion 1 |
| `scholarship_2_criteria` | `CharField(40)` | `""` | Optional second scholarship criterion key |
| `scholarship_2_amount` | `DecimalField(10, 2)` | `0.00` | Amount for criterion 2 |
| `student_reference_name` | `CharField(150)` | `""` | Referring student's name (required when `student_reference` is chosen; auto-cleared otherwise) |
| `total_scholarship_amount` | `DecimalField(10, 2)` | `0.00` | Auto-calculated sum: `scholarship_1_amount + scholarship_2_amount` |
| `status` | `CharField(20)` | `"pending"` | Indexed: `pending`, `approved`, `rejected` |
| `note` | `TextField` | `""` | Conversion note submitted by counsellor |
| `requested_by` | `ForeignKey(User)` | `null` | Staff user who requested the scholarship |
| `reviewed_by` | `ForeignKey(User)` | `null` | Super Admin who approved/rejected |
| `reviewed_at` | `DateTimeField` | `null` | Timestamp of Super Admin review |
| `review_note` | `TextField` | `""` | Optional approval/rejection note from Super Admin |
| `created_at` | `DateTimeField` | Auto | Creation timestamp |
| `updated_at` | `DateTimeField` | Auto | Last updated timestamp |

- **Migrations:** `leads/migrations/0054_leadscholarship.py`, `leads/migrations/0055_leadscholarship_student_reference_name.py`
- **Admin Panel:** Registered as `LeadScholarshipAdmin` in `leads/admin.py`.

### Predefined Scholarship Criteria (Max 2 Distinct Selectable)

| # | Key (`value`) | Display Label (`label`) | Requires `student_reference_name` |
| :--- | :--- | :--- | :--- |
| 1 | `90_and_above` | `90% & Above` | No |
| 2 | `85_and_above` | `85% & Above` | No |
| 3 | `twelfth_tutor_reference` | `12th Tutor Reference` | No |
| 4 | `student_reference` | `Student's Reference` | **Yes** |
| 5 | `cash_discount` | `Cash Discount` | No |

> **Note:** Both canonical keys (e.g. `"90_and_above"`) and display labels (e.g. `"90% & Above"`, `"Student’s Reference"`) are accepted in API requests and normalized automatically. Any 2 distinct criteria are allowed (including combining `90_and_above` and `85_and_above`); duplicate criteria are rejected.

---

## 3. Role & Permission Rules

| Action | Allowed Roles |
| :--- | :--- |
| View criteria list | Any authenticated user with `crm` module access |
| Submit scholarship on lead conversion | Staff permitted to modify that lead (`_can_modify_lead`) |
| List / view scholarship requests | `super_admin` sees all org requests; senior CRM roles see branch/org scope; counsellors see requests they initiated or leads assigned to them |
| Approve / Reject scholarship | **`super_admin` (or Django superuser) only** (`403 Forbidden` for all other roles) |

---

## 4. Endpoint Index

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/v1/leads/scholarships/criteria/` | Get the 5 predefined criteria choices |
| `PATCH` | `/api/v1/leads/<lead_id>/status/` | Update lead stage to `converted` with note + optional scholarship (up to 2 criteria) |
| `GET` | `/api/v1/leads/scholarships/` | List scholarship requests with status summary and filters |
| `GET` | `/api/v1/leads/scholarships/<id>/` | Retrieve a single scholarship request |
| `POST` / `PATCH` | `/api/v1/leads/scholarships/<id>/approve/` | Super Admin approves scholarship (optional adjustments + review note) |
| `POST` / `PATCH` | `/api/v1/leads/scholarships/<id>/reject/` | Super Admin rejects scholarship (optional review note) |

Existing endpoints enriched with scholarship & fee breakdown data:
- `GET /api/v1/leads/` and `GET /api/v1/leads/<lead_id>/` (`scholarship`, `approved_scholarship_amount`)
- `GET /api/v1/admissions/`, `GET /api/v1/admissions/<admission_id>/`, `POST /api/v1/admissions/`, `POST /api/v1/admissions/<admission_id>/setup/`, `POST /api/v1/admissions/<admission_id>/payment/` (`original_total_fees`, `scholarship_amount`, `scholarship`, `fee_breakdown`, `total_fees`, `remaining_fees`)
- `GET /api/v1/student-fees/`, `GET /api/v1/student-fees/<pk>/` (`discount`, `discount_reason`, `net_amount`, `scholarship`, `amount_due`)
- `GET /api/v1/payments/`, `GET /api/v1/payments/<admission_id>/` (`original_total_fees`, `discount`, `scholarship_amount`, `scholarship`, `net_total_fees`, `remaining_fees`)

---

## 5. Endpoint Details

### 5.1 Get Scholarship Criteria
**`GET /api/v1/leads/scholarships/criteria/`**

**Response (`200 OK`):**
```json
{
  "success": true,
  "max_selectable": 2,
  "data": [
    { "value": "90_and_above", "label": "90% & Above", "requires_student_name": false },
    { "value": "85_and_above", "label": "85% & Above", "requires_student_name": false },
    { "value": "twelfth_tutor_reference", "label": "12th Tutor Reference", "requires_student_name": false },
    { "value": "student_reference", "label": "Student's Reference", "requires_student_name": true },
    { "value": "cash_discount", "label": "Cash Discount", "requires_student_name": false }
  ]
}
```

---

### 5.2 Convert Lead with Scholarship
**`PATCH /api/v1/leads/<lead_id>/status/`**

**Request Body (example with 2 criteria including Student's Reference):**
```json
{
  "stage": "converted",
  "note": "Student scored 92% in 12th and was referred by existing student",
  "scholarship_1_criteria": "90_and_above",
  "scholarship_1_amount": 5000,
  "scholarship_2_criteria": "student_reference",
  "scholarship_2_amount": 2000,
  "student_reference_name": "Riya Patel"
}
```

**Request Body (example without scholarship — still optional):**
```json
{
  "stage": "converted",
  "note": "Student confirmed admission without scholarship"
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Lead status updated successfully. Admission record created and assigned for counsellor review. Scholarship request submitted for Super Admin approval.",
  "data": {
    "lead_id": 42,
    "current_stage": "converted",
    "note": "Student scored 92% in 12th and was referred by existing student",
    "scholarship": {
      "id": 7,
      "lead": 42,
      "lead_name": "Aarav Shah",
      "lead_phone": "9876543210",
      "lead_course": "cseet",
      "lead_course_display": "CSEET",
      "lead_branch_id": "2c8b0f0a-...",
      "lead_branch_name": "Ahmedabad Main",
      "admission_id": 42,
      "admission_code": "IIPS-000042",
      "scholarship_1_criteria": "90_and_above",
      "scholarship_1_criteria_display": "90% & Above",
      "scholarship_1_amount": "5000.00",
      "scholarship_2_criteria": "student_reference",
      "scholarship_2_criteria_display": "Student's Reference",
      "scholarship_2_amount": "2000.00",
      "student_reference_name": "Riya Patel",
      "total_scholarship_amount": "7000.00",
      "applied_scholarship_amount": "0.00",
      "items": [
        {
          "slot": 1,
          "criteria": "90_and_above",
          "criteria_display": "90% & Above",
          "amount": "5000.00"
        },
        {
          "slot": 2,
          "criteria": "student_reference",
          "criteria_display": "Student's Reference",
          "amount": "2000.00",
          "student_reference_name": "Riya Patel"
        }
      ],
      "status": "pending",
      "status_display": "Pending Approval",
      "is_approved": false,
      "note": "Student scored 92% in 12th and was referred by existing student",
      "review_note": "",
      "requested_by_id": "9a1c...",
      "requested_by_name": "Test Counsellor",
      "reviewed_by_id": null,
      "reviewed_by_name": null,
      "reviewed_at": null,
      "created_at": "2026-12-31T15:10:00+05:30",
      "updated_at": "2026-12-31T15:10:00+05:30"
    },
    "admission": {
      "admission_id": 42,
      "admission_code": "IIPS-000042",
      "status": "form_pending",
      "assigned_counsellor": {
        "id": "9a1c...",
        "name": "Test Counsellor",
        "email": "counsellor@example.com"
      }
    }
  }
}
```

**Validation Errors (`400 Bad Request`):**
- Scholarship fields passed when `stage != "converted"`.
- Duplicate criteria (`scholarship_1_criteria == scholarship_2_criteria`).
- Criterion selected without a positive amount (`> 0`), or positive amount provided without a criterion.
- `student_reference` selected without a non-empty `student_reference_name`.
- Attempting to overwrite a lead that already has an `approved` scholarship.

---

### 5.3 List Scholarship Requests
**`GET /api/v1/leads/scholarships/`**

**Query Parameters:**
| Param | Example | Description |
| :--- | :--- | :--- |
| `status` | `pending`, `approved`, `rejected` | Filter by approval status |
| `lead_id` | `42` | Filter by specific lead ID |
| `search` | `Riya` | Search by lead name, phone, `student_reference_name`, `note`, or `review_note` |

**Response (`200 OK`):**
```json
{
  "success": true,
  "summary": {
    "total": 5,
    "pending": 2,
    "approved": 2,
    "rejected": 1
  },
  "data": [
    {
      "id": 7,
      "lead": 42,
      "lead_name": "Aarav Shah",
      "student_reference_name": "Riya Patel",
      "total_scholarship_amount": "7000.00",
      "applied_scholarship_amount": "0.00",
      "status": "pending",
      "status_display": "Pending Approval"
    }
  ]
}
```

---

### 5.4 Retrieve Scholarship Detail
**`GET /api/v1/leads/scholarships/<id>/`**

Returns `{ "success": true, "data": { ...LeadScholarshipSerializer... } }` or `404 Not Found`.

---

### 5.5 Approve Scholarship (Super Admin Only)
**`POST` / `PATCH /api/v1/leads/scholarships/<id>/approve/`**

**Request Body (direct approval without edits):**
```json
{
  "review_note": "Verified marksheet and student reference"
}
```

**Request Body (approval with amount/criteria adjustment):**
```json
{
  "scholarship_2_amount": 3000,
  "review_note": "Approved with adjusted reference amount"
}
```
*(Super Admin may optionally pass any of `scholarship_1_criteria`, `scholarship_1_amount`, `scholarship_2_criteria`, `scholarship_2_amount`, `student_reference_name`, and `review_note` / `note`.)*

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Scholarship approved and applied to the lead successfully.",
  "data": {
    "id": 7,
    "lead": 42,
    "scholarship_1_criteria": "90_and_above",
    "scholarship_1_amount": "5000.00",
    "scholarship_2_criteria": "student_reference",
    "scholarship_2_amount": "3000.00",
    "student_reference_name": "Riya Patel",
    "total_scholarship_amount": "8000.00",
    "applied_scholarship_amount": "8000.00",
    "status": "approved",
    "status_display": "Approved",
    "is_approved": true,
    "review_note": "Approved with adjusted reference amount",
    "reviewed_by_name": "Super Admin",
    "reviewed_at": "2026-12-31T15:15:00+05:30"
  }
}
```

**Errors:**
- `403 Forbidden`: Non-Super Admin user.
- `400 Bad Request`: Scholarship is not in `pending` status or adjusted values fail validation.

---

### 5.6 Reject Scholarship (Super Admin Only)
**`POST` / `PATCH /api/v1/leads/scholarships/<id>/reject/`**

**Request Body:**
```json
{
  "review_note": "Marksheet shows 83%, does not qualify"
}
```
*(Also accepts `reason` or `note` as aliases for `review_note`.)*

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Scholarship request rejected.",
  "data": {
    "id": 7,
    "lead": 42,
    "total_scholarship_amount": "7000.00",
    "applied_scholarship_amount": "0.00",
    "status": "rejected",
    "status_display": "Rejected",
    "is_approved": false,
    "review_note": "Marksheet shows 83%, does not qualify"
  }
}
```

---

## 6. Admission Form Fee Breakdown Integration

On `GET /api/v1/admissions/<admission_id>/`, `POST /api/v1/admissions/`, `POST /api/v1/admissions/<admission_id>/setup/`, and `POST /api/v1/admissions/<admission_id>/payment/`, the response includes:
- `original_total_fees`: Gross institute fees before scholarship (e.g. `50000.00`)
- `scholarship_amount`: Approved scholarship applied (`0.00` while pending/rejected; `8000.00` once approved)
- `total_fees`: Net institute fees payable (`max(0, original_total_fees - scholarship_amount)` → `42000.00`)
- `remaining_fees`: Net remaining institute fees after paid/token amount
- `scholarship`: Full `LeadScholarship` object (or `null`)
- `fee_breakdown`: Structured breakdown for the student admission UI:

### Example `fee_breakdown` (After Super Admin Approval)
```json
{
  "institute_fees": "50000.00",
  "original_total_fees": "50000.00",
  "scholarship_status": "approved",
  "scholarship_status_display": "Approved",
  "scholarship_applied": true,
  "scholarship_items": [
    {
      "slot": 1,
      "criteria": "90_and_above",
      "criteria_display": "90% & Above",
      "amount": "5000.00"
    },
    {
      "slot": 2,
      "criteria": "student_reference",
      "criteria_display": "Student's Reference",
      "amount": "3000.00",
      "student_reference_name": "Riya Patel"
    }
  ],
  "student_reference_name": "Riya Patel",
  "requested_scholarship_amount": "8000.00",
  "scholarship_amount": "8000.00",
  "net_institute_fees": "42000.00",
  "total_fees": "42000.00",
  "token_amount": "5000.00",
  "icsi_registration_fees": "1500.00",
  "icsi_exam_fees": "500.00",
  "icsi_discount_percent": 0,
  "icsi_fees_total": "2000.00",
  "total_payable_fees": "44000.00",
  "paid_amount": "0.00",
  "remaining_fees": "42000.00"
}
```

### Example `fee_breakdown` (While Still Pending Super Admin Approval)
```json
{
  "institute_fees": "50000.00",
  "original_total_fees": "50000.00",
  "scholarship_status": "pending",
  "scholarship_status_display": "Pending Approval",
  "scholarship_applied": false,
  "scholarship_items": [
    {
      "slot": 1,
      "criteria": "90_and_above",
      "criteria_display": "90% & Above",
      "amount": "5000.00"
    }
  ],
  "student_reference_name": null,
  "requested_scholarship_amount": "5000.00",
  "scholarship_amount": "0.00",
  "net_institute_fees": "50000.00",
  "total_fees": "50000.00",
  "token_amount": "5000.00",
  "icsi_registration_fees": "1500.00",
  "icsi_exam_fees": "500.00",
  "icsi_discount_percent": 0,
  "icsi_fees_total": "2000.00",
  "total_payable_fees": "52000.00",
  "paid_amount": "0.00",
  "remaining_fees": "50000.00"
}
```

---

## 7. Student Fees & Payments Sync

- **On Enrollment (`fees/services.py` → `create_student_fee`):**
  - `StudentFee.total_amount` = gross institute fee (`50000.00`).
  - `StudentFee.discount` = approved scholarship amount (`8000.00`).
  - `StudentFee.discount_reason` = e.g. `"Scholarship: 90% & Above (₹5000.00) + Student's Reference - Riya Patel (₹3000.00)"`.
  - `StudentFee.amount_due` = `total_amount - discount - amount_paid` (`42000.00`).
  - Default lumpsum `InstallmentItem.amount` = `42000.00`.
  - Month-based installment schedules (`calculate_month_based_installment_schedule`) automatically calculate installments on `total_amount - discount`.
- **Post-Enrollment Approval:**
  - If a student is already enrolled before Super Admin approves the scholarship, `apply_approved_scholarship_to_admission_and_fees()` updates `StudentFee.discount`, `discount_reason`, unpaid lumpsum `InstallmentItem.amount`, and recalculates `StudentFee.status` automatically.
- **Grouped Payments & Student Fees APIs:**
  - `GET /api/v1/student-fees/` and `/api/v1/student-fees/<pk>/` include `discount`, `discount_reason`, `net_amount`, and `scholarship`.
  - `GET /api/v1/payments/` and `/api/v1/payments/<admission_id>/` include `original_total_fees`, `discount`, `scholarship_amount`, `scholarship`, `net_total_fees`, and `remaining_fees`.

---

## 8. Notifications & Setup

### Notifications
- **On Scholarship Submission:** Action-required notification sent to `super_admin` (`type: "scholarship_approval_pending"`, allowlisted in `chat/notifications.py`).
- **On Approval / Rejection:** Pending approval notification is marked as read and the requesting counsellor receives an in-app notification (`type: "scholarship_approved"` or `"scholarship_rejected"`).

### Migration & Tests
```bash
# Apply migration
python manage.py migrate leads

# Run automated scholarship tests
python manage.py test leads.test_scholarship
```
