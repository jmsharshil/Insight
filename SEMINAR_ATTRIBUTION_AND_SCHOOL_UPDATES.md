# Seminar Taken By & Seminar Reference By — API, Excel & Incentive Distribution Guide

This document covers the changes for adding **Seminar Taken By** (`seminar_taken_by`) and **Seminar Reference By** (`seminar_reference_by`) on Schools (single API + bulk Excel upload) and distributing incentives to them, along with the latest School fields (`google_map_link`, `bonus_pct_twelfth_80_to_90`, multiple `contact_persons`).

---

## 1. Database Migrations Required

Run on your database before testing:

```bash
python manage.py migrate incentives
```

Latest migrations included:
- `0008_schoolcontactperson.py` — Multiple contact persons per school (`SchoolContactPerson`)
- `0009_school_bonus_pct_twelfth_80_to_90_and_more.py` — Priority 2 bonus (`bonus_pct_twelfth_80_to_90`)
- `0010_school_google_map_link.py` — School Google Maps URL (`google_map_link`)
- `0011_school_seminar_reference_by_school_seminar_taken_by.py` — `seminar_taken_by` & `seminar_reference_by` User FKs on `School`

---

## 2. Fetch Internal ERP Users (Dropdown for Add/Edit School)

Both `seminar_taken_by` and `seminar_reference_by` must be **internal ERP users** (students and parents are rejected with `400 Bad Request`).

- **Endpoint:** `GET /api/auth/users/`
- **Headers:** `Authorization: Bearer <access_token>`
- Use the selected user's `id` (UUID) for `seminar_taken_by` and `seminar_reference_by`.

---

## 3. Add / Edit School API

### `POST /api/v1/incentives/schools/` *(Super Admin Only)*
### `PATCH /api/v1/incentives/schools/<school_id>/` *(Super Admin Only)*

**Request Body:**
```json
{
  "name": "Delhi Public School",
  "city": "Ahmedabad",
  "address": "Bopal, Ahmedabad",
  "google_map_link": "https://maps.google.com/?q=DPS+Bopal+Ahmedabad",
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
  "payout_to": "agent",
  "agent_name": "Ramesh Agent",
  "agent_contact": "9898001122",
  "seminar_taken_by": "u1111111-1111-4000-8000-000000000001",
  "seminar_reference_by": "u2222222-2222-4000-8000-000000000002",
  "commission_slab_1_to_5": "3000.00",
  "commission_slab_6_to_10": "4000.00",
  "commission_slab_above_10": "5000.00",
  "bonus_pct_twelfth_90_plus": "10.00",
  "bonus_pct_twelfth_80_to_90": "8.00",
  "bonus_pct_cbse": "15.00",
  "bonus_pct_english_medium": "5.00",
  "is_active": true
}
```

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
    "google_map_link": "https://maps.google.com/?q=DPS+Bopal+Ahmedabad",
    "contact_person": "Principal Verma",
    "contact_phone": "9876543200",
    "contact_email": "principal@dps.edu",
    "contact_persons": [
      { "id": "...", "name": "Principal Verma", "phone": "9876543200", "email": "principal@dps.edu" },
      { "id": "...", "name": "Coordinator Joshi", "phone": "9876543205", "email": "coordinator@dps.edu" }
    ],
    "agent_name": "Ramesh Agent",
    "agent_contact": "9898001122",
    "payout_to": "agent",
    "payout_to_display": "Agent",
    "seminar_taken_by": "u1111111-1111-4000-8000-000000000001",
    "seminar_taken_by_name": "Karan Sales",
    "seminar_reference_by": "u2222222-2222-4000-8000-000000000002",
    "seminar_reference_by_name": "Riya Tele",
    "commission_slab_1_to_5": "3000.00",
    "commission_slab_6_to_10": "4000.00",
    "commission_slab_above_10": "5000.00",
    "bonus_pct_twelfth_90_plus": "10.00",
    "bonus_pct_twelfth_80_to_90": "8.00",
    "bonus_pct_cbse": "15.00",
    "bonus_pct_english_medium": "5.00",
    "is_active": true
  }
}
```

**Validation Error Example (`400 Bad Request` — if student/parent user is passed):**
```json
{
  "success": false,
  "errors": {
    "seminar_taken_by": [
      "Must be an internal ERP staff/faculty user (not a student or parent)."
    ]
  }
}
```

---

## 4. Bulk School Excel Template & Upload

### Download Template
- **Endpoint:** `GET /api/v1/incentives/schools/excel-template/`
- Returns `schools_bulk_upload_template.xlsx` with **Sheet 1 (`Schools`)** and **Sheet 2 (`Instructions`)**.

### Fixed Excel Columns (26 Columns)

| # | Column | Required | Notes |
| --- | --- | --- | --- |
| 1 | `name` | **Yes** | Unique school name per organization |
| 2 | `city` | No | City name |
| 3 | `address` | No | Street address |
| 4 | `google_map_link` | No | Valid Google Maps URL |
| 5–7 | `contact_person_1`, `contact_phone_1`, `contact_email_1` | No | Contact Person 1 |
| 8–10 | `contact_person_2`, `contact_phone_2`, `contact_email_2` | No | Contact Person 2 |
| 11–13 | `contact_person_3`, `contact_phone_3`, `contact_email_3` | No | Contact Person 3 |
| 14 | `payout_to` | No | `school` or `agent` (default: `school`) |
| 15 | `agent_name` | Conditional | Required if `payout_to = agent` |
| 16 | `agent_contact` | No | Agent phone (max 20 chars) |
| 17 | `seminar_taken_by` | No | Internal ERP user's **full name**, `email`, `employee_id`, or `username` |
| 18 | `seminar_reference_by` | No | Internal ERP user's **full name**, `email`, `employee_id`, or `username` |
| 19 | `commission_slab_1_to_5` | No | Base commission for 1–5 full-paid students |
| 20 | `commission_slab_6_to_10` | No | Base commission for 6–10 full-paid students |
| 21 | `commission_slab_above_10` | No | Base commission for `> 10` full-paid students |
| 22 | `bonus_pct_twelfth_90_plus` | No | Priority 1: % increase if 12th `>= 90%` (`0–100`) |
| 23 | `bonus_pct_twelfth_80_to_90` | No | Priority 2: % increase if 12th `80% to <90%` (`0–100`) |
| 24 | `bonus_pct_cbse` | No | Priority 3: % increase if CBSE board (`0–100`) |
| 25 | `bonus_pct_english_medium` | No | Priority 4: % increase if English medium (`0–100`) |
| 26 | `is_active` | No | `true` or `false` (default: `true`) |

### Upload Endpoint
- **Endpoint:** `POST /api/v1/incentives/schools/excel-upload/` *(Super Admin Only, `multipart/form-data`)*
- **Form Fields:** `file` *(required)*, `branch` *(optional)*, `source_id` *(optional)*, `update_existing` (`true`/`false`, default `false`)

### How Excel Name Resolution Works for `seminar_taken_by` & `seminar_reference_by`
For each row, the value in `seminar_taken_by` / `seminar_reference_by` is matched against active internal ERP users in the organization in this priority order:
1. Exact case-insensitive match on `employee_id`, `email`, `username`, or `id`
2. Exact case-insensitive match on full **`name`** (extra spaces normalized)
   - **1 match** → automatically linked to that `User`
   - **Multiple users with the same name** → row error: `"Multiple ERP users named '<name>' found for '<field>'. Please enter their email or employee_id instead."`
   - **0 matches** → row error: `"Internal ERP user '<name>' not found for '<field>'."`

---

## 5. Configure Incentive Distribution (Yearly Breakdown & Source)

Both `seminar_taken_by` and `seminar_reference_by` can now be added directly inside `role_distributions`.

### `POST /api/v1/incentives/breakdowns/` *(Applies to ALL Sources)*
*(Also supported on `PATCH /api/v1/incentives/breakdowns/<id>/`, `POST /api/v1/incentives/sources/`, and `PATCH /api/v1/incentives/sources/<id>/`.)*

**Request Body:**
```json
{
  "year": 2026,
  "total_incentive_amount": "10000.00",
  "role_distributions": [
    { "role": "counsellor", "percentage": "30.00" },
    { "role": "tele_caller", "percentage": "15.00" },
    { "role": "seminar_taken_by", "percentage": "25.00" },
    { "role": "seminar_reference_by", "percentage": "15.00" }
  ],
  "is_active": true
}
```

**Valid Special Seminar Role Codes:**
| Role Code | Auto Display Label | Recipient Source |
| --- | --- | --- |
| `seminar_taken_by` | `Seminar Taken By` | `school.seminar_taken_by` |
| `seminar_reference_by` | `Seminar Reference By` | `school.seminar_reference_by` |

*(Total percentage across all entries in `role_distributions` must be `<= 100%`.)*

---

## 6. End-to-End Calculation Flow & Example

### Trigger Condition
Incentives are generated **only when the student pays 100% of their Institute Fee (excluding ICSI fees)** — i.e., `StudentFee.status == 'paid'` (`total_amount - discount - amount_paid <= 0`). ICSI fee payment status is ignored.

### Priority Bonus Order on School Commission (`1 → 2 → 3 → 4`, first configured match wins)
1. **Priority 1:** 12th marks `>= 90%` → `bonus_pct_twelfth_90_plus`
2. **Priority 2:** 12th marks `80% to <90%` → `bonus_pct_twelfth_80_to_90`
3. **Priority 3:** CBSE board → `bonus_pct_cbse`
4. **Priority 4:** English medium → `bonus_pct_english_medium`
- Else → `0%`

### Worked Example
- **Yearly Breakdown:** `total_incentive_amount = ₹10,000`
  - `counsellor = 30%`, `seminar_taken_by = 25%`, `seminar_reference_by = 15%`
- **School (`Nirvana High`):**
  - `commission_slab_1_to_5 = ₹2,000` (`payout_to = school`)
  - `seminar_taken_by = Karan Sales`
  - `seminar_reference_by = Riya Tele`
- **Student #1 enrolls from Seminar → Nirvana High (assigned Counsellor = Amit) and pays full Institute Fee:**
  - **Commission:** `₹2,000` → `School Commission` (`role_type: "school"`)
  - **Distributable Pool:** `max(0, 10000 - 2000) = ₹8,000`
  - **Counsellor (Amit):** `30% × ₹8,000 = ₹2,400`
  - **Seminar Taken By (Karan Sales):** `25% × ₹8,000 = ₹2,000`
  - **Seminar Reference By (Riya Tele):** `15% × ₹8,000 = ₹1,200`
  - **Tele Caller:** Not assigned on this lead → **skipped (no entry created)**
- **If student came from a non-school source (e.g. `Social Media`):**
  - No school linked → `seminar_taken_by` & `seminar_reference_by` are **automatically skipped** (no entries created).
  - Only assigned roles (e.g. Counsellor: `30% × ₹10,000 = ₹3,000`) receive entries.

### Payout Lifecycle
`seminar_taken_by` and `seminar_reference_by` entries follow the standard internal employee lifecycle:
1. Created with `status = "pending_approval"`
2. Super Admin approves (`POST /api/v1/incentives/entries/<id>/approve/`) → scheduled for each user's **13th-month annual payout** based on their `joining_date`
3. Visible immediately in:
   - `GET /api/v1/payroll/my/` (employee's monthly + total `incentive_summary`)
   - `GET /api/v1/incentives/user-retention-incentives/` (all users totals)
   - `GET /api/v1/incentives/user-retention-incentives/<user_id>/` (monthly + student-wise breakdown)
4. Added automatically to the employee's 13th-month `PaySlip` (`incentive_amount`) when the annual cycle completes.
