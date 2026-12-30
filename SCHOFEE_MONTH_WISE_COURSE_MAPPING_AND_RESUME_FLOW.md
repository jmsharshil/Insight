# SchoFee Month-Wise Course Mapping & Incomplete Form/Loan Resume Flow

> **Base URL:** `/api/v1/`  
> **Scope:** Explains (1) how month-wise sub fee structures (`FeeStructureMonthPlan`) are generated and mapped to SchoFee courses based on the student's selected batch/course and `number_of_emis`, and (2) how reopening an admission link (`admission_id` / `IIPS-xxxxxx`) resumes **both** an incomplete admission form and an incomplete SchoFee finance application from the exact step the student stopped at.

---

## Part 1 — Month-Wise Sub Fee Structure Creation (`FeeStructure` → `FeeStructureMonthPlan`)

### 1.1 Overview
When an Admin creates or updates a `FeeStructure` with `installment_months` (for example `[2, 4]` or `[2, 4, 6]`):
- Insight automatically creates **one `FeeStructureMonthPlan` row per selected month** under that `FeeStructure` (for per-month Institute & SchoFee breakdown display on the UI/Admission form).
- When SchoFee's Create Course API is enabled (`SCHOFEE_CREATE_COURSE_ENABLED=True`), Insight creates **one SchoFee course per `FeeStructure`** via `POST /v1/courses` with `numberOfEmis` + `courseFeesByEmi` mapping every selected month to its exact calculated SchoFee total fee.

### 1.2 Exact Calculation Formula

Let:
- $B_{\text{inst}} = \text{FeeStructure.total\_amount}$ (Institute fee only)
- $I = \text{ICSI Registration Fees} + \text{ICSI Exam Fees}$ (if both `via_cseet` and `direct` registration fees are present on the same structure, $\max(\text{via\_cseet}, \text{direct})$ is used to avoid double-counting)
- $B_{\text{sf}} = B_{\text{inst}} + I$ (SchoFee base **includes ICSI fees**)
- $N =$ chosen tenure in months (e.g. `2`, `4`, `6`)
- $P =$ `installment_charge_percent` (default `1.00%` of base added **per installment**)
- $F =$ `schofee_processing_fee_percent` (default `1.00%` of $B_{\text{sf}}$ overall processing fee)

#### A. Institute Installment Plan (ICSI fees kept separate)
$$\text{institute\_per\_installment} = \operatorname{round}\!\left(\frac{B_{\text{inst}}}{N} + B_{\text{inst}} \times \frac{P}{100}\right)$$
$$\text{institute\_total} = \text{institute\_per\_installment} \times N$$

#### B. SchoFee Month-Wise Course (Includes ICSI fees + 1% per installment on base + 1% processing fee on base)
$$\text{per\_inst\_before\_processing} = \operatorname{round}\!\left(\frac{B_{\text{sf}}}{N} + B_{\text{sf}} \times \frac{P}{100}\right)$$
$$\text{processing\_fee} = \operatorname{round}\!\left(B_{\text{sf}} \times \frac{F}{100}\right)$$
$$\text{schofee\_total\_amount} = \left(\text{per\_inst\_before\_processing} \times N\right) + \text{processing\_fee}$$
$$\text{schofee\_per\_installment\_amount} = \operatorname{round}\!\left(\frac{\text{schofee\_total\_amount}}{N}\right)$$

*(All rounding uses `ROUND_HALF_UP` to the nearest whole rupee.)*

### 1.3 Worked Example
Given: `Institute Fee = ₹50,000`, `ICSI Fees = ₹5,000` (`₹3,000 reg + ₹2,000 exam`), `installment_months = [2, 4]`, `P = 1%`, `F = 1%` → **SchoFee Base = `₹55,000`**, **Processing Fee = `₹550`**:

| Sub-Structure | Months | Institute Per Month | Institute Total | SchoFee Base | Processing (1%) | **SchoFee Course Total** | SchoFee Per Month |
| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `CSEET_JUNE_27_2M` | `2` | ₹25,500 | ₹51,000 | ₹55,000 | ₹550 | **₹56,650** | ₹28,325 |
| `CSEET_JUNE_27_4M` | `4` | ₹13,000 | ₹52,000 | ₹55,000 | ₹550 | **₹57,750** | ₹14,438 |

### 1.4 Syncing Month-Wise Courses to SchoFee (`POST /v1/courses`)
- **Auto-sync on create/update:** `POST /api/v1/fee-structures/` and `PATCH /api/v1/fee-structures/<uuid>/` rebuild `month_plans` and invoke `sync_fee_structure_courses_to_schofee()`.
- **Manual / On-demand sync:**
  - `GET /api/v1/fee-structures/<uuid>/sync-schofee-courses/` — inspect `month_plans[]` and `schofee_course_payloads[]` ready to send.
  - `POST /api/v1/fee-structures/<uuid>/sync-schofee-courses/` — syncs each unsynced month plan to SchoFee (`<NAME>_2M`, `<NAME>_4M`, …) so every created SchoFee course has its `_<N>M` suffix in `courseName`, parses SchoFee's `items[]` response (`{id, courseName, courseCode, courseFees, maxEmiMonths}`), saves `schofee_course_id` + `course_code`, and upserts `CourseMapping`.
- **Exact SchoFee `POST {{base_url}}/v1/courses` payload sent per month plan** (e.g. `CSEET_JUNE_27_2M` and `CSEET_JUNE_27_4M`):
```json
{
  "courseName": "CSEET_JUNE_27_4M",
  "courseTenure": 4,
  "courseFees": 55000,
  "courseType": 1,
  "isItJobGuaranteed": false,
  "isActive": true,
  "numberOfEmis": [4],
  "courseFeesByEmi": {
    "4": 57750
  }
}
```
  - `courseName` includes the `_<N>M` suffix (`CSEET_JUNE_27_2M`, `CSEET_JUNE_27_4M`, …).
  - `courseTenure` uses `FeeStructure.course_tenure` (in months) across **all** SchoFee courses created from that `FeeStructure`; if left blank, it falls back to the EMI month (`<N>`).
  - `courseFees` is the rounded SchoFee base fee (`Institute Fee + ICSI Fees`).
  - `courseFeesByEmi` maps `"<N>"` to that month's exact rounded `schofee_total_amount` (base + 1% of base per installment + 1% of base processing fee).
- **Settings / `.env` flags (`insight/settings.py`):**
  - `SCHOFEE_CREATE_COURSE_ENABLED=True` (enabled by default; set `False` to stage payloads without calling SchoFee)
  - `SCHOFEE_CREATE_COURSE_ENDPOINT=courses` (resolves to `POST {{base_url}}/v1/courses`)
  - `SCHOFEE_DEFAULT_COURSE_TYPE=1`
  - `SCHOFEE_IS_JOB_GUARANTEED=False`

---

## Part 2 — Mapping a Student's Admission & Chosen Months to the Exact SchoFee Course

```mermaid
flowchart TD
    A["1. Student fills Admission Form<br/>(course, batch_attempt, year, group_module)<br/>POST /api/v1/admissions/"] --> B["2. Backend auto-assigns<br/>admission.fee_structure<br/>Returns schofee_month_plans[]"]
    B --> C["3. Student selects payment_type='finance'<br/>and chooses number_of_emis (e.g. 4)"]
    C --> D["4. Student KYC & Registration<br/>POST /api/v1/finance/students/"]
    D --> E["5. Create Loan<br/>POST /api/v1/finance/loans/<br/>{ admission_id, number_of_emis: 4 }"]
    E --> F["6. resolve_schofee_course_for_admission()"]
    F --> G{"Matched synced<br/>FeeStructureMonthPlan<br/>for (fee_structure, months)?"}
    G -->|Yes| H["Send month_plan.schofee_course_id<br/>+ numberOfEmis=4 to SchoFee"]
    G -->|No| I["Fallback to CourseMapping<br/>(course_4m -> course -> default)"]
```

### 2.1 Resolution Priority (`resolve_schofee_course_for_admission`)
Implemented in `schofee_finance/services/course_sync.py` and used by `POST /api/v1/finance/loans/`, `POST /api/v1/finance/applications/`, and `SchoFeePipelineService._create_schofee_loan_application()`:

1. **Explicit `course_id`** passed in request → uses it directly and attaches any matching `FeeStructureMonthPlan`.
2. **Exact Student `FeeStructureMonthPlan` (`resolution_source: "fee_structure_month_plan"`):**
   - Reads `admission.fee_structure` (auto-assigns it if not yet set).
   - Finds `FeeStructureMonthPlan(fee_structure=admission.fee_structure, months=number_of_emis, is_active=True)`.
   - If not yet synced and `SCHOFEE_CREATE_COURSE_ENABLED=True`, auto-syncs it on the fly.
   - Sends `month_plan.schofee_course_id` to SchoFee `POST /v1/loan-applications`.
3. **Tenure `CourseMapping` (`resolution_source: "course_mapping_tenure"`):**
   - Matches `CourseMapping(local_course_slug=f"{admission.course}_{number_of_emis}m", is_active=True)`.
4. **Broad Course `CourseMapping` (`resolution_source: "course_mapping_course"`):**
   - Matches `CourseMapping(local_course_slug=admission.course, is_active=True)`.
5. **Default active `CourseMapping` (`resolution_source: "course_mapping_default"`):**
   - Last-resort fallback when `allow_any_fallback=True`.

### 2.2 Example `POST /api/v1/finance/loans/` Request & Response
* **Request:**
```json
{
  "admission_id": 315,
  "number_of_emis": 4
}
```
* **Response (`201 Created` — excerpt):**
```json
{
  "success": true,
  "message": "Loan application created successfully in SchoFee.",
  "data": {
    "id": 42,
    "admission_id": 315,
    "admission_code": "IIPS-000315",
    "status": "OTP_PENDING",
    "resume_step": "PARTICIPANT_OTP",
    "is_completed": false,
    "next_action": "Complete participant OTP verification via /participants/<id>/otp/send/ & verify/.",
    "schofee_student_id": "08df4f89-5bd8-48d6-8c6f-15ce33fc4ded",
    "schofee_loan_app_id": "08df5012-1111-4000-8000-000000000001",
    "schofee_course_id": "sf-course-4m-exact",
    "number_of_emis": 4,
    "course_resolution_source": "fee_structure_month_plan",
    "matched_month_plan": {
      "months": 4,
      "name": "CSEET_JUNE_27_4M",
      "institute_base_amount": "50000.00",
      "icsi_fees_amount": "5000.00",
      "schofee_base_amount": "55000.00",
      "schofee_processing_fee_amount": "550.00",
      "schofee_total_amount": "57750.00",
      "schofee_per_installment_amount": "14438.00",
      "schofee_course_id": "sf-course-4m-exact"
    }
  }
}
```

---

## Part 3 — Resuming Incomplete Admission Form & Incomplete SchoFee Process by `admission_id`

Just like an incomplete Admission Form can be resumed by opening the student's admission link (`/admission-form?id=IIPS-000315`), **the SchoFee finance process is also fully resumable using the exact same `admission_id` (`IIPS-000315` or numeric `315`)**.

### 3.1 Single Fetch on Page Load (`GET /api/v1/admissions/<admission_id>/`)
When the student reopens their admission link (e.g. `GET /api/v1/admissions/IIPS-000315/`), the backend returns:
1. **All previously saved admission form fields** (personal info, course, batch attempt, module, uploaded docs, `payment_type`, `status`).
2. **`schofee_month_plans[]`** — the month-wise SchoFee plans for their matched `FeeStructure`.
3. **`finance_application`** — their latest saved SchoFee `FinanceApplication` (or `null` if not started), including:
   - `id`, `status`, `schofee_student_id`, `schofee_loan_app_id`, `schofee_course_id`, `number_of_emis`, `estimated_emi_amount`
   - `participants[]` (with `schofee_participant_id`, `role`, `is_verified`)
   - `bank_statements[]`, `credit_status`, `banking_status`, `evaluation_status`, `selected_offer_id`, `processing_fee_status`, `processing_fee_url`, `submission_status`
   - **`resume_step`**, **`is_completed`**, **`next_action`** (tells the frontend the exact screen/step to jump straight to!)

### 3.2 Live Refresh Endpoint (`GET /api/v1/finance/applications/<admission_id>/`)
- Accepts **both** `IIPS-000315` (`admission_code`), numeric `315` (`admission_id`), internal `FinanceApplication.id`, `schofee_loan_app_id`, or `schofee_student_id`.
- Refreshes live SchoFee loan details, required actions, consents, and `loan_structure` from SchoFee, and returns `resume_step`, `is_completed`, and `next_action`.

### 3.3 Resume Step Mapping (`finance_application.resume_step`)

| Saved DB State (`status` / checkpoints) | `resume_step` Returned | Screen / Next API to Resume From |
| :--- | :--- | :--- |
| No `FinanceApplication` or `schofee_student_id` is empty (`INITIATED` / `DOCUMENTS_UPLOADED`) | `CREATE_STUDENT_AND_KYC` | Upload KYC & register student (`POST /api/v1/finance/students/`) — already-uploaded docs are reused |
| `schofee_student_id` set, `schofee_loan_app_id` empty (`STUDENT_CREATED`) | `CREATE_LOAN` | Show `schofee_month_plans[]`, pick `number_of_emis` → `POST /api/v1/finance/loans/` |
| `LOAN_CREATED` or `OTP_PENDING` | `PARTICIPANT_OTP` | Show unverified participants from `participants[]` → OTP send & verify |
| `OTP_VERIFIED` (no `credit_request_id`) | `CREDIT_REPORT` | Request credit report (`POST .../credit-report/`) |
| `credit_status == "OTP_REQUIRED"` | `CREDIT_REPORT_OTP` | Enter Bureau OTP (`POST .../credit-report/otp/verify/`) |
| `CREDIT_PROCESSING` (OTP verified) | `CREDIT_REPORT_POLL` | Poll credit report status (`GET .../reports/`) |
| `CREDIT_READY` (banking not started) | `BANK_STATEMENTS` | Upload/validate bank statements & request banking report |
| `BANKING_PROCESSING` | `BANKING_REPORT_POLL` | Check banking report / CAM readiness (`GET .../camready/`) |
| `BANKING_READY` | `OFFER_EVALUATION` | Trigger offer evaluation (`POST .../offer-evaluations/`) |
| `EVALUATION_PROCESSING` | `OFFER_EVALUATION_POLL` | Poll NBFC offers (`GET .../offers/`) |
| `OFFERS_READY` | `SELECT_OFFER_OR_PAY_PROCESSING_FEE` | Display NBFC offers → pay processing fee or submit |
| `PAYMENT_PENDING` | `PAY_PROCESSING_FEE` | Open saved `processing_fee_url` to complete payment |
| `PAYMENT_PAID` | `SUBMIT_OFFER` | Submit selected offer (`POST .../submit/`) |
| `SUBMITTED` or `ENROLLED` | `COMPLETED` (`is_completed: true`) | Show completion / enrollment confirmation |
| `REJECTED` | `REJECTED` | Show rejection reason & offer institute installment plan |

### 3.4 Idempotency & No Duplicate Work on Resume
- **Student creation (`POST /api/v1/finance/students/`):** Uses deterministic `externalStudentRef = INSIGHT-STU-{admission_id}` and skips re-uploading already-saved KYC documents.
- **Loan creation (`POST /api/v1/finance/loans/`):** Reuses an existing active loan for the same `(student, course_id)` instead of creating duplicates unless `force_new=true`.
- **Frontend Resume Pattern:**
  1. On admission page load with `?id=IIPS-000315`, call `GET /api/v1/admissions/IIPS-000315/`.
  2. Pre-fill admission form fields from `data`.
  3. If `data.payment_type === "finance"` and `data.finance_application` exists and `!data.finance_application.is_completed`:
     - Optionally call `GET /api/v1/finance/applications/IIPS-000315/` for live SchoFee consents/required actions.
     - Route the student straight to `data.finance_application.resume_step` so they continue right where they left off without re-entering completed steps.
