# Incentive Module — API Reference & End-to-End Flow

Complete documentation for the **Incentives** module (`incentives` app) in Insight ERP, covering source configuration, lead/admission capture (forms & Excel upload), automatic calculation on student enrollment, Super Admin review & approval, **13th-month joining-date annual payout**, payroll payslip integration, school payout ledger, and WhatsApp salary notifications.

---

## 1. End-to-End Architecture & Workflow

```mermaid
flowchart TD
    A[1. Super Admin Adds School & Incentive Source + % Split] --> B{2. Lead Capture Method}
    B -->|Contact / Inquiry / Admission Form| C[Select Source + School if required]
    B -->|Sales Excel Upload| D[Upload .xlsx/.csv + Map Source & School]
    C --> E[(Lead / Admission Saved with Source, School & Staff Attribution)]
    D --> E
    E --> F[3. Admission Payment Completed & Approved]
    F --> G[Student Created via StudentService.create_from_admission]
    G --> H[4. Incentive Calculation Engine Auto-Triggered]
    H --> I[Splits Total Amount across School, Tele Caller, Counsellor, Sales Person, Front Desk]
    I --> J[(Incentive Entries Created: status = pending_approval)]
    J --> K[5. Super Admin Reviews Entries - Optional Recipient/Amount Override]
    K -->|Reject| L[status = rejected - End]
    K -->|Approve| M[Compute 12-Month Cycle from User joining_date -> 13th Month Payout]
    M --> N[(status = approved - Scheduled for Annual Release)]
    N --> O{6. 13th Month Reached?}
    O -->|Staff: 13th Month Payroll Generated| P[Auto-Released: status = payable & Credited to PaySlip]
    P --> Q[Payroll Disbursed -> status = paid + WhatsApp Salary & Incentive Alert]
    O -->|School: Manual Settlement| R[School Payout Ledger -> mark-paid -> status = paid]
```

---

## 2. Core Business Rules

### 2.1 Source Types & School Requirement
| `source_type` | Display Label | `requires_school` Behavior | `school_percentage` Allowed? |
| --- | --- | --- | --- |
| `social_media` | Social Media | Auto-forced `false` | Must be `0.00` |
| `google_ads` | Google Ads | Auto-forced `false` | Must be `0.00` |
| `existing_student` | Existing Student | Auto-forced `false` | Must be `0.00` |
| `seminar_workshop` | Seminar / Workshop | Auto-forced `true` | Allowed (`0`–`100`) |
| `other` | Other | Configurable (`true` / `false`) | Allowed only when `requires_school = true` |

- **Static School + Dynamic Staff Roles:**
  - `school_percentage` is a **static field** on `IncentiveSource` (allowed only when `requires_school = true`).
  - Staff role splits are configured dynamically via **`role_distributions`** (array of `{ "role": "<role_code>", "percentage": "<decimal>" }`), where Super Admin picks **any staff role** from your existing roles API (`GET /api/v1/dropdowns/auth/` or `GET /api/v1/dropdowns/public/` → `data.roles`, excluding `student` and `parents`).
  - Sum of `school_percentage + sum(role_distributions[].percentage)` **must not exceed `100.00`**.
- **Commission Deduction:** Each source can define a fixed `commission_amount` (or tiered school slabs + priority bonus `%`). Staff role percentages are calculated on **`distributable_incentive_amount = max(0, total_incentive_amount - commission_amount)`** (e.g., `10000 - 4000 = 6000`). If `commission_amount >= total_incentive_amount` (remainder ≤ `0`), the **full commission is still paid out to the School / Agent**, and all staff roles receive **`0.00` (0% distribution — no staff entries created)**.
- When a form or Excel row uses a source with `requires_school = true`, the user must either select a `school` from the dropdown or provide `school_name_manual` (if the source itself has a default `school`, it is used as fallback).

### 2.2 Staff Recipient Auto-Detection (Priority Order)
When a `Student` is created, each staff role (`tele_caller`, `counsellor`, `sales_person`, `front_desk`) is resolved in order:
1. Explicit field on `Admission` (`admission.tele_caller`, `counsellor`, `sales_person`, `front_desk`)
2. Explicit field on linked `Lead` (`lead.tele_caller`, `counsellor`, `sales_person`, `front_desk`)
3. Direct links (`student.assigned_counsellor`, `admission.assigned_counsellor`, `lead.assigned_to`, `lead.updated_by`)
4. Role-matched chronological history (`LeadAssignmentLog`, `LeadStage.changed_by`, `AdmissionStatusHistory.changed_by`)
5. **Unassigned Roles Skipped:** If a configured staff role has no assigned/involved user for that lead/admission (or `school` has no linked school/manual school name), **no `IncentiveEntry` is created** for that role. Only actually assigned roles + linked school receive entries at their configured source percentages.
6. Super Admin can still view and **override** `recipient_user`, `school`, `school_name_manual`, or `amount` on created entries before/during approval.

**Role Mapping:**
- `tele_caller`: `tele_caller`, `senior_tele_caller`
- `counsellor`: `counsellor`
- `sales_person`: `sales_executive`, `sales_senior_executive`, `associate_bdm`, `senior_bdm`, `deputy_bdm`, `cmo`
- `front_desk`: `front_desk`

### 2.3 Annual Cycle Rule (Joining Date → 13th Month Salary)
Each employee's incentive year is tied to their `User.joining_date` (same anniversary principle as retention refund):
- A cycle starts in the employee's **joining month** and spans **12 months**.
- Approved incentives earned in that 12-month window release in the **13th month** (the joining anniversary month of the next year) and are credited on that month's `PaySlip`.

**Examples (Employee joined on `2025-07-15`):**
| Student Enrolled (`earned_date`) | Incentive Cycle Window | 13th-Month Payout (`payout_month`/`payout_year`) |
| --- | --- | --- |
| `2025-10-15` | `2025-07-01` → `2026-06-30` | **July 2026** (`month=7, year=2026`) |
| `2026-02-20` | `2025-07-01` → `2026-06-30` | **July 2026** (`month=7, year=2026`) |
| `2026-07-05` | `2026-07-01` → `2027-06-30` | **July 2027** (`month=7, year=2027`) |

- Generating **June 2026** payroll does **not** include July 2026 incentives.
- Generating **July 2026** payroll automatically moves due `approved` entries to `payable`, credits `PaySlip.incentive_amount`, adds it to `net_salary`, and displays an **Annual Incentives Breakdown** table in the Payslip PDF.
- Disbursing July 2026 payroll marks linked entries `status = "paid"`, `is_paid = true`, and sends the **WhatsApp salary + annual incentive** notification.

### 2.4 Status Lifecycle
| Status | Meaning |
| --- | --- |
| `pending_approval` | Auto-generated on student enrollment; waiting for Super Admin review |
| `approved` | Approved by Super Admin; scheduled for employee's 13th-month annual payout |
| `payable` | 13th-month cycle completed; claimable/included in payroll payslip |
| `paid` | Disbursed via PayrollRun (staff) or manually settled (school) |
| `rejected` | Rejected by Super Admin (no payout) |

### 2.5 Authentication & Permissions
- **Base URL:** `/api/v1/incentives/`
- **Auth Header:** `Authorization: Bearer <JWT_ACCESS_TOKEN>` (except `/public/` dropdowns which are `AllowAny`).
- **Super Admin:** Full CRUD on schools & sources, edit/approve/reject/bulk-review entries, manual calculate, release-due, school `mark-paid`, WhatsApp trigger.
- **Branch Manager / Accountant / Admin Senior Executive:** Read access to entries, school payout ledger, and dashboard.
- **Other Staff Roles:** Read own entries (`GET /entries/` scoped to `recipient_user=request.user`), `GET /my-incentives/`, and Excel lead upload (for sales/CRM roles).

---

## 3. Complete API Reference

---

### 3.1 Public Form Dropdowns (No Auth)

#### `GET /api/v1/incentives/public/sources/`
Fetch active incentive sources for Contact / Inquiry / Admission forms.

**Query Params (optional):** `branch_id`, `organization_id`

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": [
    {
      "id": "a1b2c3d4-1111-4000-8000-000000000001",
      "name": "DPS Career Seminar 2026",
      "source_type": "seminar_workshop",
      "source_type_display": "Seminar / Workshop",
      "requires_school": true,
      "school": "b1b2c3d4-2222-4000-8000-000000000001",
      "school_name": "Delhi Public School",
      "branch": "c1c2c3d4-3333-4000-8000-000000000001"
    },
    {
      "id": "a1b2c3d4-1111-4000-8000-000000000002",
      "name": "Instagram Lead Ads",
      "source_type": "social_media",
      "source_type_display": "Social Media",
      "requires_school": false,
      "school": null,
      "school_name": null,
      "branch": "c1c2c3d4-3333-4000-8000-000000000001"
    }
  ],
  "source_types": [
    { "value": "social_media", "label": "Social Media" },
    { "value": "google_ads", "label": "Google Ads" },
    { "value": "existing_student", "label": "Existing Student" },
    { "value": "seminar_workshop", "label": "Seminar / Workshop" },
    { "value": "other", "label": "Other" }
  ]
}
```

---

#### `GET /api/v1/incentives/public/schools/`
Fetch active schools list for dropdown selection on forms.

**Query Params (optional):** `source_id` *(when a Seminar source is chosen, returns the schools linked to that seminar)*, `branch_id`, `organization_id`, `search`

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": [
    {
      "id": "b1b2c3d4-2222-4000-8000-000000000001",
      "name": "Delhi Public School",
      "city": "Ahmedabad",
      "branch": "c1c2c3d4-3333-4000-8000-000000000001",
      "payout_to": "agent",
      "payout_to_display": "Agent",
      "agent_name": "Ramesh Agent"
    }
  ]
}
```

---

### 3.2 School Master Management

#### `GET /api/v1/incentives/schools/`
List all schools (paginated).

**Query Params (optional):** `is_active` (`true`/`false`), `branch_id`, `search`, `page`, `page_size`

**Response (`200 OK`):**
```json
{
  "success": true,
  "count": 1,
  "next": null,
  "previous": null,
  "page_size": 50,
  "data": [
    {
      "id": "b1b2c3d4-2222-4000-8000-000000000001",
      "organization": "o1o2o3o4-0000-4000-8000-000000000001",
      "branch": "c1c2c3d4-3333-4000-8000-000000000001",
      "branch_name": "Ahmedabad Main",
      "name": "Delhi Public School",
      "city": "Ahmedabad",
      "address": "Bopal, Ahmedabad",
      "contact_person": "Principal Verma",
      "contact_phone": "9876543200",
      "contact_email": "principal@dps.edu",
      "is_active": true,
      "created_by": "u1u2u3u4-0000-4000-8000-000000000001",
      "created_by_name": "Super Admin",
      "created_at": "2026-12-19 10:50:00",
      "updated_at": "2026-12-19 10:50:00"
    }
  ]
}
```

---

#### `POST /api/v1/incentives/schools/` *(Super Admin Only)*
Create a new school with agent details, payout destination (`school` or `agent`), tiered base commission slabs (`1–5`, `6–10`, `>10` enrolled students in the year), and strict priority bonus percentages (`1: 12th >= 90%` → `2: CBSE` → `3: English medium`, first match wins).

**Request Body:**
```json
{
  "name": "Delhi Public School",
  "city": "Ahmedabad",
  "address": "Bopal, Ahmedabad",
  "branch": "c1c2c3d4-3333-4000-8000-000000000001",
  "contact_persons": [
    {
      "name": "Principal Verma",
      "phone": "9876543200",
      "email": "principal@dps.edu"
    },
    {
      "name": "Coordinator Joshi",
      "phone": "9876543205",
      "email": "coordinator@dps.edu"
    }
  ],
  "agent_name": "Ramesh Agent",
  "agent_contact": "9898001122",
  "payout_to": "agent",
  "commission_slab_1_to_5": "3000.00",
  "commission_slab_6_to_10": "4000.00",
  "commission_slab_above_10": "5000.00",
  "bonus_pct_twelfth_90_plus": "10.00",
  "bonus_pct_cbse": "15.00",
  "bonus_pct_english_medium": "5.00",
  "is_active": true
}
```
*(Unlimited entries are supported in `contact_persons`. The first contact person is also automatically synced to the legacy `contact_person`, `contact_phone`, `contact_email` fields.)*

**Response (`201 Created`):**
```json
{
  "success": true,
  "message": "School created.",
  "data": {
    "id": "b1b2c3d4-2222-4000-8000-000000000001",
    "organization": "o1o2o3o4-0000-4000-8000-000000000001",
    "branch": "c1c2c3d4-3333-4000-8000-000000000001",
    "branch_name": "Ahmedabad Main",
    "name": "Delhi Public School",
    "city": "Ahmedabad",
    "address": "Bopal, Ahmedabad",
    "contact_person": "Principal Verma",
    "contact_phone": "9876543200",
    "contact_email": "principal@dps.edu",
    "agent_name": "Ramesh Agent",
    "agent_contact": "9898001122",
    "payout_to": "agent",
    "payout_to_display": "Agent",
    "commission_slab_1_to_5": "3000.00",
    "commission_slab_6_to_10": "4000.00",
    "commission_slab_above_10": "5000.00",
    "bonus_pct_twelfth_90_plus": "10.00",
    "bonus_pct_cbse": "15.00",
    "bonus_pct_english_medium": "5.00",
    "is_active": true,
    "created_by": "u1u2u3u4-0000-4000-8000-000000000001",
    "created_by_name": "Super Admin",
    "created_at": "2026-12-19 10:50:00",
    "updated_at": "2026-12-19 10:50:00"
  }
}
```

---

#### `GET / PATCH / DELETE /api/v1/incentives/schools/<uuid:pk>/`
- `GET`: Returns `{ "success": true, "data": { ... } }`
- `PATCH` *(Super Admin)*: Partial update, returns `{ "success": true, "message": "School updated.", "data": { ... } }`
- `DELETE` *(Super Admin)*: Deletes school, returns `{ "success": true, "message": "School deleted." }`

---

#### `GET /api/v1/incentives/schools/excel-template/` *(Authenticated)*
Downloads the fixed-format Excel template (`schools_bulk_upload_template.xlsx`) containing:
- **Sheet 1 (`Schools`)**: Styled fixed header row + 2 sample rows (`payout_to = school` and `payout_to = agent`)
- **Sheet 2 (`Instructions`)**: Column-by-column validation guide

**Fixed Excel Columns (`SCHOOL_EXCEL_COLUMNS` — supports up to 3 contact persons):**
`name` *(required)*, `city`, `address`, `contact_person_1`, `contact_phone_1`, `contact_email_1`, `contact_person_2`, `contact_phone_2`, `contact_email_2`, `contact_person_3`, `contact_phone_3`, `contact_email_3`, `payout_to` (`school`/`agent`), `agent_name` *(required if `payout_to=agent`)*, `agent_contact`, `commission_slab_1_to_5`, `commission_slab_6_to_10`, `commission_slab_above_10`, `bonus_pct_twelfth_90_plus`, `bonus_pct_cbse`, `bonus_pct_english_medium`, `is_active`.

---

#### `POST /api/v1/incentives/schools/excel-upload/` *(Super Admin Only)*
Bulk upload schools from `.xlsx` or `.csv` using the fixed template format (`multipart/form-data`).

**Form-Data Fields:**
| Key | Type | Required | Description |
| --- | --- | --- | --- |
| `file` | File | Yes | `.xlsx` or `.csv` matching the fixed columns above |
| `branch` / `branch_id` | UUID | No | Branch to assign to uploaded schools |
| `source_id` | UUID | No | Optional Seminar `IncentiveSource` UUID to auto-link all uploaded schools |
| `update_existing` | Boolean | No | Default `false`. If `true`, updates existing schools matched by `name` |

**Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Processed 2 row(s): 2 created, 0 updated, 0 failed.",
  "data": {
    "total_rows": 2,
    "created_count": 2,
    "updated_count": 0,
    "error_count": 0,
    "linked_to_source": "a1b2c3d4-1111-4000-8000-000000000001",
    "expected_columns": [
      "name", "city", "address",
      "contact_person_1", "contact_phone_1", "contact_email_1",
      "contact_person_2", "contact_phone_2", "contact_email_2",
      "contact_person_3", "contact_phone_3", "contact_email_3",
      "payout_to", "agent_name", "agent_contact",
      "commission_slab_1_to_5", "commission_slab_6_to_10", "commission_slab_above_10",
      "bonus_pct_twelfth_90_plus", "bonus_pct_cbse", "bonus_pct_english_medium", "is_active"
    ],
    "created_schools": [ "...School objects..." ],
    "updated_schools": [],
    "errors": []
  }
}
```

---

### 3.2.5 Yearly Incentive Breakdown (Applies to ALL Sources)

Super Admin configures one yearly breakdown (`year`, `total_incentive_amount`, and dynamic `role_distributions`). Saving or updating it automatically syncs `total_incentive_amount` and `role_distributions` to **all existing sources** (preserving each source's own `commission_amount`), auto-applies to **newly created sources**, and is used as the single source of truth when calculating student incentives for that year.

#### `GET /api/v1/incentives/breakdowns/`
List all yearly breakdowns (paginated).

**Query Params (optional):** `year`, `is_active`, `branch_id`, `page`, `page_size`

#### `POST /api/v1/incentives/breakdowns/` *(Super Admin Only)*
Create a yearly breakdown and automatically apply it to all sources.

**Request Body:**
```json
{
  "year": 2026,
  "total_incentive_amount": "10000.00",
  "role_distributions": [
    { "role": "tele_caller", "percentage": "15.00" },
    { "role": "counsellor", "percentage": "35.00" },
    { "role": "sales_executive", "percentage": "30.00" },
    { "role": "front_desk", "percentage": "20.00" }
  ],
  "description": "2026 standard incentive breakdown for all sources"
}
```

**Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Incentive breakdown for 2026 saved and applied to 4 source(s).",
  "applied_sources_count": 4,
  "data": {
    "id": "bd1bd2bd-1111-4000-8000-000000000001",
    "organization": "o1o2o3o4-0000-4000-8000-000000000001",
    "branch": null,
    "branch_name": null,
    "year": 2026,
    "total_incentive_amount": "10000.00",
    "role_distributions": [
      { "id": "...", "role": "tele_caller", "role_label": "Tele Caller", "percentage": "15.00" },
      { "id": "...", "role": "counsellor", "role_label": "Counsellor", "percentage": "35.00" },
      { "id": "...", "role": "sales_executive", "role_label": "Sales Executive", "percentage": "30.00" },
      { "id": "...", "role": "front_desk", "role_label": "Front Desk", "percentage": "20.00" }
    ],
    "total_percentage": "100.00",
    "description": "2026 standard incentive breakdown for all sources",
    "is_active": true,
    "created_by": "u1u2u3u4-0000-4000-8000-000000000001",
    "created_by_name": "Super Admin",
    "created_at": "2026-12-22 15:35:00",
    "updated_at": "2026-12-22 15:35:00"
  }
}
```

#### `GET / PATCH / DELETE /api/v1/incentives/breakdowns/<uuid:pk>/`
- `GET`: Fetch breakdown details.
- `PATCH` *(Super Admin)*: Update breakdown and automatically re-apply to all sources.
- `DELETE` *(Super Admin)*: Delete breakdown.

#### `POST /api/v1/incentives/breakdowns/<uuid:pk>/apply/` *(Super Admin Only)*
Manually re-apply a yearly breakdown to all matching sources on demand.

---

### 3.3 Incentive Source & Rules Configuration

#### `GET /api/v1/incentives/sources/`
List configured sources & incentive split rules (paginated).

**Query Params (optional):** `source_type`, `is_active`, `requires_school`, `branch_id`, `search`, `page`, `page_size`

**Response (`200 OK`):**
```json
{
  "success": true,
  "count": 1,
  "next": null,
  "previous": null,
  "page_size": 50,
  "data": [
    {
      "id": "a1b2c3d4-1111-4000-8000-000000000001",
      "organization": "o1o2o3o4-0000-4000-8000-000000000001",
      "branch": "c1c2c3d4-3333-4000-8000-000000000001",
      "branch_name": "Ahmedabad Main",
      "name": "DPS Career Seminar 2026",
      "source_type": "seminar_workshop",
      "source_type_display": "Seminar / Workshop",
      "requires_school": true,
      "school": "b1b2c3d4-2222-4000-8000-000000000001",
      "school_name": "Delhi Public School",
      "total_incentive_amount": "10000.00",
      "commission_amount": "4000.00",
      "distributable_incentive_amount": "6000.00",
      "school_percentage": "20.00",
      "role_distributions": [
        { "id": "r1r2r3r4-0001-4000-8000-000000000001", "role": "tele_caller", "role_label": "Tele Caller", "percentage": "15.00" },
        { "id": "r1r2r3r4-0002-4000-8000-000000000002", "role": "counsellor", "role_label": "Counsellor", "percentage": "30.00" },
        { "id": "r1r2r3r4-0003-4000-8000-000000000003", "role": "sales_executive", "role_label": "Sales Executive", "percentage": "20.00" },
        { "id": "r1r2r3r4-0004-4000-8000-000000000004", "role": "branch_manager", "role_label": "Branch Manager", "percentage": "5.00" },
        { "id": "r1r2r3r4-0005-4000-8000-000000000005", "role": "front_desk", "role_label": "Front Desk", "percentage": "10.00" }
      ],
      "total_percentage": "100.00",
      "description": "Annual 12th standard CS career seminar",
      "is_active": true,
      "created_by": "u1u2u3u4-0000-4000-8000-000000000001",
      "created_by_name": "Super Admin",
      "created_at": "2026-12-19 10:52:00",
      "updated_at": "2026-12-19 10:52:00"
    }
  ]
}
```

---

#### `POST /api/v1/incentives/sources/` *(Super Admin Only)*
Create a new incentive source. When an active yearly `IncentiveBreakdown` exists, you only need to pass `name`, `source_type`, optional `school`, and the source's **`commission_amount`** — `total_incentive_amount` and `role_distributions` are auto-applied from the yearly breakdown, and `distributable_incentive_amount` (`total_incentive_amount - commission_amount`) + per-role `calculated_amount` are computed immediately.

**Request Body (with Active Yearly Breakdown of ₹10,000):**
```json
{
  "name": "DPS Career Seminar 2026",
  "source_type": "seminar_workshop",
  "school": "b1b2c3d4-2222-4000-8000-000000000001",
  "branch": "c1c2c3d4-3333-4000-8000-000000000001",
  "commission_amount": "4000.00",
  "description": "Annual 12th standard CS career seminar"
}
```

**Success Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Incentive source & rules saved.",
  "data": {
    "id": "a1b2c3d4-1111-4000-8000-000000000001",
    "organization": "o1o2o3o4-0000-4000-8000-000000000001",
    "branch": "c1c2c3d4-3333-4000-8000-000000000001",
    "branch_name": "Ahmedabad Main",
    "name": "DPS Career Seminar 2026",
    "source_type": "seminar_workshop",
    "source_type_display": "Seminar / Workshop",
    "requires_school": true,
    "school": "b1b2c3d4-2222-4000-8000-000000000001",
    "school_name": "Delhi Public School",
    "total_incentive_amount": "10000.00",
    "commission_amount": "4000.00",
    "distributable_incentive_amount": "6000.00",
    "role_distributions": [
      { "id": "r1r2r3r4-0001-4000-8000-000000000001", "role": "tele_caller", "role_label": "Tele Caller", "percentage": "15.00", "calculated_amount": "900.00" },
      { "id": "r1r2r3r4-0002-4000-8000-000000000002", "role": "counsellor", "role_label": "Counsellor", "percentage": "35.00", "calculated_amount": "2100.00" },
      { "id": "r1r2r3r4-0003-4000-8000-000000000003", "role": "sales_executive", "role_label": "Sales Executive", "percentage": "30.00", "calculated_amount": "1800.00" },
      { "id": "r1r2r3r4-0004-4000-8000-000000000004", "role": "front_desk", "role_label": "Front Desk", "percentage": "20.00", "calculated_amount": "1200.00" }
    ],
    "total_percentage": "100.00",
    "description": "Annual 12th standard CS career seminar",
    "is_active": true,
    "created_by": "u1u2u3u4-0000-4000-8000-000000000001",
    "created_by_name": "Super Admin",
    "created_at": "2026-12-19 10:52:00",
    "updated_at": "2026-12-19 10:52:00"
  }
}
```

**Validation Error Example (`400 Bad Request`):**
```json
{
  "success": false,
  "errors": {
    "school_percentage": [
      "School percentage must be 0 when this source does not require a school."
    ]
  }
}
```

---

#### `GET / PATCH / DELETE /api/v1/incentives/sources/<uuid:pk>/`
- `GET`: Single source detail
- `PATCH` *(Super Admin)*: Partial update of rules/amount/active status
- `DELETE` *(Super Admin)*: Delete source

---

### 3.4 Lead & Admission Capture Integration

#### `POST /api/v1/leads/` *(Contact / Inquiry Form — Updated)*
Supports new optional fields: `incentive_source`, `school`, `school_name_manual`, `tele_caller`, `counsellor`, `sales_person`, `front_desk`.

**Request Body (Contact Form Example):**
```json
{
  "form_type": "contact",
  "branch": "c1c2c3d4-3333-4000-8000-000000000001",
  "first_name": "Dev",
  "phone_student": "9876500111",
  "email": "dev.test@example.com",
  "course": "cseet",
  "consent": true,
  "incentive_source": "a1b2c3d4-1111-4000-8000-000000000001",
  "school": "b1b2c3d4-2222-4000-8000-000000000001",
  "tele_caller": "<TELE_CALLER_UUID>",
  "counsellor": "<COUNSELLOR_UUID>",
  "sales_person": "<SALES_PERSON_UUID>",
  "front_desk": "<FRONT_DESK_UUID>"
}
```
> If the school is not in the dropdown list, omit `school` and send `"school_name_manual": "New Horizon School"`.

**Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Thank you! Your inquiry has been received. We will contact you shortly.",
  "tag": "new",
  "data": {
    "lead_id": 105,
    "form_type": "contact",
    "form_type_display": "Contact Form",
    "course": "cseet",
    "course_display": "CSEET",
    "group_module": "",
    "group_module_display": null,
    "batch_attempt": "",
    "batch_attempt_display": null,
    "name": "Dev",
    "stage": "new",
    "stage_display": "New",
    "assigned_to_id": null,
    "assigned_to_name": null
  }
}
```

---

#### `GET /api/v1/incentives/leads/excel-template/`
Downloads a pre-formatted Excel file (`sales_leads_template.xlsx`) with columns:
`first_name`, `surname`, `phone_student`, `email`, `course`, `group_module`, `batch_attempt`, `location`, `source_name`, `source_type`, `school_name`, `note`.

**Response (`200 OK`):** Binary `.xlsx` file download.

---

#### `POST /api/v1/incentives/leads/excel-upload/`
Bulk import leads from `.xlsx`, `.xls`, or `.csv` (`multipart/form-data`).

**Form-Data Fields:**
| Key | Type | Required | Description |
| --- | --- | --- | --- |
| `file` | File | Yes | `.xlsx`, `.xls`, or `.csv` file |
| `incentive_source` | UUID | No | Default source if a row doesn't specify `source_name`/`source_type` |
| `branch` | UUID | No | Defaults to uploader's branch |
| `sales_person` | UUID | No | Defaults to logged-in uploader |

**Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Processed 2 row(s): 2 created, 0 failed.",
  "data": {
    "total_rows": 2,
    "created_count": 2,
    "error_count": 0,
    "created_leads": [
      {
        "row": 2,
        "lead_id": 106,
        "name": "Meera Shah",
        "source": "DPS Career Seminar 2026",
        "school": "Delhi Public School"
      },
      {
        "row": 3,
        "lead_id": 107,
        "name": "Kabir Joshi",
        "source": "DPS Career Seminar 2026",
        "school": "Custom Valley School"
      }
    ],
    "errors": []
  }
}
```

---

#### `POST /api/v1/admissions/` *(Admission Form — Updated)*
Accepts `lead_id` (inherits `incentive_source`, `school`, `school_name_manual`, and staff attributions automatically from the lead) OR accepts them directly if submitted without a prior lead.

---

### 3.5 Incentive Entries, Calculation & Super Admin Review

#### `GET /api/v1/incentives/entries/`
List incentive entries (paginated). Managers/Admins see all org/branch entries; regular staff automatically see only their own.

**Query Params (optional):** `status`, `role_type`, `source`, `school`, `recipient_user`, `student`, `branch`, `payout_year`, `payout_month`, `is_paid`, `search`, `page`, `page_size`

**Response (`200 OK`):**
```json
{
  "success": true,
  "count": 5,
  "next": null,
  "previous": null,
  "page_size": 50,
  "data": [
    {
      "id": "e1e2e3e4-5555-4000-8000-000000000001",
      "organization": "o1o2o3o4-0000-4000-8000-000000000001",
      "branch": "c1c2c3d4-3333-4000-8000-000000000001",
      "branch_name": "Ahmedabad Main",
      "source": "a1b2c3d4-1111-4000-8000-000000000001",
      "source_name": "DPS Career Seminar 2026",
      "source_type": "seminar_workshop",
      "lead": 105,
      "admission": 42,
      "admission_code": "IIPS-000042",
      "student": "s1s2s3s4-4444-4000-8000-000000000001",
      "student_name": "Dev Sharma",
      "admission_number": "IIPS_AHM_S_CSEET_J26_0001",
      "role_type": "counsellor",
      "role_type_display": "Counsellor",
      "recipient_user": "u1u2u3u4-2222-4000-8000-000000000002",
      "recipient_user_name": "Amit Counsellor",
      "recipient_user_email": "counsellor@insight.test",
      "recipient_user_role": "counsellor",
      "recipient_joining_date": "2025-07-01",
      "school": null,
      "school_name": null,
      "school_name_manual": "",
      "recipient_display_name": "Amit Counsellor",
      "total_incentive_amount": "10000.00",
      "commission_amount": "4000.00",
      "distributable_amount": "6000.00",
      "percentage": "30.00",
      "amount": "1800.00",
      "status": "pending_approval",
      "status_display": "Pending Approval",
      "reviewed_by": null,
      "reviewed_by_name": null,
      "reviewed_at": null,
      "review_notes": "",
      "rejection_reason": "",
      "earned_date": "2025-10-15",
      "cycle_start_date": "2025-07-01",
      "cycle_end_date": "2026-06-30",
      "payout_month": 7,
      "payout_year": 2026,
      "payout_month_label": "July 2026",
      "released_at": null,
      "payroll_run": null,
      "payslip": null,
      "is_paid": false,
      "paid_at": null,
      "payment_reference": "",
      "whatsapp_notified_at": null,
      "created_at": "2025-10-15 11:00:00",
      "updated_at": "2025-10-15 11:00:00"
    }
  ]
}
```

---

#### `GET / PATCH /api/v1/incentives/entries/<uuid:pk>/`
- `GET`: Fetch single incentive entry detail.
- `PATCH` *(Super Admin Only — only while `status = "pending_approval"`)*: Override recipient, school, or amount. Changing `recipient_user` automatically recalculates `cycle_start_date`, `cycle_end_date`, `payout_month`, and `payout_year` from the new user's `joining_date`.

**PATCH Request Body:**
```json
{
  "recipient_user": "u1u2u3u4-9999-4000-8000-000000000009",
  "amount": "650.00",
  "review_notes": "Updated recipient to primary counsellor"
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Incentive entry updated.",
  "data": { "...IncentiveEntry object..." }
}
```

---

#### `POST /api/v1/incentives/entries/<uuid:pk>/approve/` *(Super Admin Only)*
Approves a pending entry and schedules it for the employee's 13th-month annual payout (or marks `payable` immediately if the 13th month has already arrived). Accepts optional override fields (`recipient_user`, `school`, `school_name_manual`, `amount`, `review_notes`).

**Request Body:**
```json
{
  "review_notes": "Verified admission and source"
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Incentive approved (status: Approved (Scheduled for Annual Release)).",
  "data": {
    "id": "e1e2e3e4-5555-4000-8000-000000000001",
    "role_type": "counsellor",
    "amount": "600.00",
    "status": "approved",
    "status_display": "Approved (Scheduled for Annual Release)",
    "cycle_start_date": "2025-07-01",
    "cycle_end_date": "2026-06-30",
    "payout_month": 7,
    "payout_year": 2026,
    "payout_month_label": "July 2026",
    "reviewed_by_name": "Super Admin",
    "reviewed_at": "2026-01-15 10:30:00",
    "review_notes": "Verified admission and source"
  }
}
```

---

#### `POST /api/v1/incentives/entries/<uuid:pk>/reject/` *(Super Admin Only)*
Rejects a pending entry (`status = "rejected"`).

**Request Body:**
```json
{
  "rejection_reason": "Duplicate walk-in attribution"
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Incentive entry rejected.",
  "data": {
    "id": "e1e2e3e4-5555-4000-8000-000000000005",
    "status": "rejected",
    "status_display": "Rejected",
    "rejection_reason": "Duplicate walk-in attribution",
    "reviewed_by_name": "Super Admin",
    "reviewed_at": "2026-01-15 10:32:00"
  }
}
```

---

#### `POST /api/v1/incentives/entries/bulk-review/` *(Super Admin Only)*
Bulk approve or reject pending entries by `entry_ids` list or `student_id`.

**Request Body:**
```json
{
  "action": "approve",
  "student_id": "s1s2s3s4-4444-4000-8000-000000000001",
  "review_notes": "Bulk approved after verification"
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "5 incentive entry/entries approved.",
  "count": 5,
  "data": [ "...array of IncentiveEntry objects..." ]
}
```

---

#### `POST /api/v1/incentives/calculate/<uuid:student_id>/` *(Super Admin Only)*
Manually trigger calculation (or recalculate pending entries with `force: true`) for an enrolled student.

**Request Body:**
```json
{
  "force": false
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Generated 5 incentive entry/entries for Dev Sharma.",
  "count": 5,
  "data": [ "...array of IncentiveEntry objects..." ]
}
```

---

### 3.6 Annual Payout Release, School Ledger, WhatsApp & Dashboards

#### `POST /api/v1/incentives/release-due/` *(Super Admin Only)*
Transitions all `approved` entries whose `(payout_year, payout_month) <= (year, month)` into `status = "payable"` and notifies affected employees. *(Note: this also runs automatically whenever monthly payroll is generated and via the daily scheduler task.)*

**Request Body (all optional; defaults to current year/month):**
```json
{
  "year": 2026,
  "month": 7,
  "branch_id": "c1c2c3d4-3333-4000-8000-000000000001"
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Released 3 incentive entry/entries totaling ₹1100.00.",
  "count": 3,
  "total_amount": "1100.00",
  "data": [ "...array of released IncentiveEntry objects..." ]
}
```

---

#### `GET /api/v1/incentives/school-payouts/` *(Managers / Super Admin)*
View School incentive ledger grouped by school + itemized entries.

**Query Params (optional):** `school_id`, `status`

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "schools_summary": [
      {
        "school_id": "b1b2c3d4-2222-4000-8000-000000000001",
        "school_name": "Delhi Public School",
        "entries_count": 1,
        "pending_approval_amount": "0.00",
        "approved_amount": "400.00",
        "payable_amount": "0.00",
        "paid_amount": "0.00",
        "total_eligible_amount": "400.00"
      }
    ],
    "entries": [ "...array of school IncentiveEntry objects..." ]
  }
}
```

---

#### `POST /api/v1/incentives/school-payouts/<uuid:pk>/mark-paid/` *(Super Admin Only)*
Manually settle an `approved` or `payable` school incentive entry.

**Request Body:**
```json
{
  "payment_reference": "NEFT-DPS-202607",
  "review_notes": "Transferred to DPS bank account"
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "School incentive marked as paid.",
  "data": {
    "id": "e1e2e3e4-5555-4000-8000-000000000000",
    "role_type": "school",
    "recipient_display_name": "Delhi Public School",
    "amount": "400.00",
    "status": "paid",
    "status_display": "Paid / Disbursed",
    "is_paid": true,
    "paid_at": "2026-07-10 14:20:00",
    "payment_reference": "NEFT-DPS-202607"
  }
}
```

---

#### `POST /api/v1/incentives/notify-whatsapp/` *(Super Admin Only)*
Dispatch (or re-send) WhatsApp salary + annual incentive summary message for a specific payslip or an entire payroll run.

**Request Body (provide either `payslip_id` or `payroll_run_id`):**
```json
{
  "payslip_id": "p1p2p3p4-7777-4000-8000-000000000001"
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Dispatched WhatsApp incentive notification for 1 payslip(s).",
  "sent_count": 1
}
```

**Sample WhatsApp Message Sent:**
> Hello Amit Counsellor,
> Your July 2026 salary has been processed with your Annual Incentive!
> Annual Incentive Credited: ₹600.00 (1 admission(s))
> Annual Cycle: Jul 2025 – Jun 2026
> Total Net Salary: ₹30600.00
> Thank you for your contribution!

---

#### `GET /api/v1/incentives/dashboard/` *(Managers / Super Admin)*
Overview dashboard with totals by status, role breakdown, and upcoming annual payouts by month/year.

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "status_summary": {
      "pending_approval": { "label": "Pending Approval", "count": 2, "total_amount": "800.00" },
      "approved": { "label": "Approved (Scheduled for Annual Release)", "count": 1, "total_amount": "400.00" },
      "payable": { "label": "Payable (Claimable in Payslip)", "count": 0, "total_amount": "0.00" },
      "paid": { "label": "Paid / Disbursed", "count": 1, "total_amount": "600.00" },
      "rejected": { "label": "Rejected", "count": 1, "total_amount": "200.00" }
    },
    "role_breakdown": [
      { "role_type": "counsellor", "count": 1, "total_amount": "600.00" },
      { "role_type": "sales_person", "count": 1, "total_amount": "500.00" },
      { "role_type": "school", "count": 1, "total_amount": "400.00" },
      { "role_type": "tele_caller", "count": 1, "total_amount": "300.00" }
    ],
    "upcoming_annual_payouts": [
      {
        "payout_year": 2026,
        "payout_month": 7,
        "count": 2,
        "total_amount": "900.00",
        "label": "July 2026"
      }
    ],
    "active_sources_count": 2,
    "active_schools_count": 1
  }
}
```

---

#### `GET /api/v1/incentives/my-incentives/` *(Any Authenticated Staff)*
Logged-in employee's personal joining date, current annual cycle window, next 13th-month payout month, status totals, and itemized entries.

**Query Params (optional):** `status`

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "joining_date": "2025-07-01",
    "current_cycle": {
      "cycle_start_date": "2026-07-01",
      "cycle_end_date": "2027-06-30",
      "payout_month": 7,
      "payout_year": 2027,
      "payout_label": "July 2027"
    },
    "summary": {
      "pending_approval": { "count": 0, "amount": "0.00" },
      "approved": { "count": 0, "amount": "0.00" },
      "payable": { "count": 0, "amount": "0.00" },
      "paid": { "count": 1, "amount": "600.00" },
      "rejected": { "count": 0, "amount": "0.00" }
    },
    "entries": [ "...array of user's IncentiveEntry objects..." ]
  }
}
```

---

### 3.7 Payroll Payslip Integration Fields

When payroll runs for an employee's **13th month** (`POST /api/v1/payroll/`), `GET /api/v1/payroll/<payroll_id>/payslips/`, `GET /api/v1/payslips/<payslip_id>/`, and `GET /api/v1/payroll/my/` include:

```json
{
  "id": "p1p2p3p4-7777-4000-8000-000000000001",
  "basic_salary": "30000.00",
  "reimbursements_amount": "0.00",
  "incentive_amount": "600.00",
  "incentive_notes": [
    {
      "id": "e1e2e3e4-5555-4000-8000-000000000001",
      "earned_date": "2025-10-15",
      "student_name": "Dev Sharma",
      "admission_number": "IIPS_AHM_S_CSEET_J26_0001",
      "source_name": "DPS Career Seminar 2026",
      "role_type": "counsellor",
      "role_display": "Counsellor",
      "percentage": 30.0,
      "amount": 600.0,
      "cycle_start_date": "2025-07-01",
      "cycle_end_date": "2026-06-30",
      "status": "paid"
    }
  ],
  "net_salary": "30600.00",
  "is_disbursed": true
}
```

When `POST /api/v1/payroll/<payroll_id>/disburse/` is called:
1. All linked `IncentiveEntry` rows update to `status = "paid"`, `is_paid = true`, `paid_at = now`.
2. Payslip email (PDF includes **Annual Incentive** row & breakdown table) + **WhatsApp salary & annual incentive message** are dispatched automatically.

---

## 4. Step-by-Step End-to-End Testing Checklist

1. **Apply Migrations:**
   ```bash
   python manage.py migrate
   ```
2. **Pre-condition:** Ensure your test staff users (`tele_caller`, `counsellor`, `sales_executive`, `front_desk`) have `joining_date` (e.g., `2025-07-01`) and `phone` populated.
3. **Login as Super Admin:** `POST /api/auth/login/` → copy JWT token.
4. **Create School:** `POST /api/v1/incentives/schools/` → save `<SCHOOL_UUID>`.
5. **Create Source + Rules:** `POST /api/v1/incentives/sources/` (e.g. `seminar_workshop`, `total_incentive_amount = 2000.00`, split `20/15/30/25/10%`) → save `<SOURCE_UUID>`.
6. **Verify Public Dropdowns:** `GET /api/v1/incentives/public/sources/` and `GET /api/v1/incentives/public/schools/` without auth header.
7. **Capture Lead:**
   - Form path: `POST /api/v1/leads/` with `incentive_source` & `school` (or `school_name_manual`).
   - Excel path: `GET /api/v1/incentives/leads/excel-template/` → fill → `POST /api/v1/incentives/leads/excel-upload/`.
8. **Enroll Student:**
   - `POST /api/v1/admissions/` with `lead_id`
   - `POST /api/v1/admissions/<ADMISSION_ID>/payment/`
   - `POST /api/v1/admissions/<ADMISSION_ID>/approve/` (creates `Student` and auto-triggers incentive engine).
9. **Inspect Pending Entries:** `GET /api/v1/incentives/entries/?status=pending_approval` → verify 5 entries (`₹400`, `₹300`, `₹600`, `₹500`, `₹200`).
10. **Review Entries:**
    - Approve Counsellor/School/Tele Caller via `POST /api/v1/incentives/entries/<ID>/approve/`.
    - Reject Front Desk via `POST /api/v1/incentives/entries/<ID>/reject/`.
11. **Verify Annual Cycle & Payroll:**
    - Login as Counsellor → `GET /api/v1/incentives/my-incentives/` (confirm cycle & `payout_label = "July 2026"`).
    - Generate **June 2026** payroll (`POST /api/v1/payroll/`) → verify `incentive_amount == "0.00"`.
    - Generate **July 2026** payroll (`POST /api/v1/payroll/`) → verify `incentive_amount == "600.00"` and entry status became `payable`.
    - Approve (`POST /api/v1/payroll/<RUN_ID>/approve/`) & Disburse (`POST /api/v1/payroll/<RUN_ID>/disburse/`) → verify entry status became `paid`, `is_paid == true`, and WhatsApp alert was triggered.
12. **Settle School Payout:** `GET /api/v1/incentives/school-payouts/` → `POST /api/v1/incentives/school-payouts/<SCHOOL_ENTRY_ID>/mark-paid/`.
13. **Verify Dashboard:** `GET /api/v1/incentives/dashboard/`.
