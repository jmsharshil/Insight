# Institute Installment Plan — Full API Flow (Month-Based, Independent of SchoFee)

> **Base URL:** `/api/v1/`  
> **Authentication:** Bearer Token (`Authorization: Bearer <access_token>`)  
> **Scope:** Independent institute-level installment plan lifecycle driven by `FeeStructure.installment_months` (e.g. `[2, 4, 6]`) and `FeeStructure.installment_charge_percent` (default `1.00%` per installment), with automatic rounding, admission token deduction (with overflow carryover), Super Admin approval, and storage of `total_fees_after_installment`.

---

## End-to-End Flow

```mermaid
flowchart TD
    S1["1. Configure FeeStructure<br/>POST /api/v1/fee-structures/<br/>(installment_months: [2, 4, 6], charge: 1%)"] --> S2["2. Get or Assign StudentFee<br/>GET or POST /api/v1/student-fees/"]
    S2 --> S3["3. Create Installment Plan<br/>POST /api/v1/installments/create/<br/>(Accountant / Counsellor / Admin)"]
    S3 --> S4["Always starts in pending_approval<br/>(Super Admin notified)"]
    S4 --> S5["4. Super Admin Approves / Rejects<br/>POST /api/v1/installments/{plan_id}/approve/<br/>Stores total_fees_after_installment on StudentFee"]
    S5 -->|Approved| S6["5. View Plan & Items<br/>GET /api/v1/installments/"]
    S6 --> S6P["5B. Student Portal View<br/>GET /api/v1/fees/my-fees/<br/>(installments_enabled: true)"]
    S6P --> S7P["6. Pay Installment (Online / Cash / Cheque)<br/>POST /api/v1/fees/my-fees/<br/>(payment_type: installment + installment_item_id)"]
    S6 --> S7A["6A. Admin Razorpay Link<br/>POST /api/v1/razorpay/generate-link/"]
    S6 --> S7B["6B. Admin Offline Payment<br/>POST /api/v1/payments/ → verify/"]
    S7P --> S8["Auto-Sync<br/>InstallmentItem.is_paid = true<br/>Plan → completed when all paid"]
    S7A --> S8
    S7B --> S8
```

### Calculation Formula
Given net institute fee $B = \text{total\_amount} - \text{discount}$, chosen month option $N \in \text{FeeStructure.installment\_months}$, per-installment charge percentage $P$ (default `1.00%`), and verified admission token already paid $T$:

1. **Per-installment gross amount (1% of total fee added per installment, rounded to nearest whole rupee):**
   $$\text{per\_installment\_amount} = \operatorname{round}\!\left(\frac{B}{N} + B \times \frac{P}{100}\right)$$
2. **Total fees after installment:**
   $$\text{total\_amount\_after\_installment} = \text{per\_installment\_amount} \times N$$
3. **Token deduction from 1st installment (with overflow carryover):**
   - Token paid $T$ is deducted from Installment 1 first.
   - If $T > \text{per\_installment\_amount}$, Installment 1 becomes `₹0.00` (`is_paid: true`) and the remaining token balance automatically carries over to Installment 2 (and subsequent installments if needed).
4. **Due dates:** Spaced every 30 days from `start_date` (`+30`, `+60`, …, `+30*N` days).
5. **Approval & Persistence:** Every plan starts as `pending_approval`. Once **Super Admin** approves it, `StudentFee.total_fees_after_installment` and `StudentFee.total_amount` are updated (while preserving `StudentFee.original_total_amount`) and the plan becomes visible & payable in the Student Portal.

---

## Quick Endpoint Reference

| Step | Method | Endpoint | Allowed Roles | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| 1.1 | `POST` | `/api/v1/fee-structures/` | Admin / Super Admin | Create `FeeStructure` with `installment_months` & `installment_charge_percent` |
| 1.2 | `PATCH` | `/api/v1/fee-structures/<uuid>/` | Admin / Super Admin | Update `installment_months` or `installment_charge_percent` |
| 2.1 | `GET` | `/api/v1/student-fees/?student_id=<uuid>` | Staff | Fetch an enrolled student's `StudentFee` |
| 2.2 | `POST` | `/api/v1/student-fees/` | Staff | Manually assign a `StudentFee` to a student |
| 3 | `POST` | `/api/v1/installments/create/` | Accountant, Counsellor, Admin, Super Admin | Create month-based `InstallmentPlan` (`pending_approval`) |
| 4 | `POST` | `/api/v1/installments/<plan_uuid>/approve/` | **Super Admin only** | Approve or reject a `pending_approval` plan |
| 5.1 | `GET` | `/api/v1/installments/?student_fee_id=<uuid>` | Staff | List installment plans & items for a `StudentFee` |
| 5.2 | `GET` | `/api/v1/student-fees/<student_fee_uuid>/` | Staff | View full `StudentFee` detail with `total_fees_after_installment` & `installment_plans` |
| 5.3 | `GET` | `/api/v1/fees/my-fees/` | Student / Parents | View approved installment plans, item statuses & payment options |
| 6.1 | `POST` | `/api/v1/fees/my-fees/` | Student / Parents | Pay an installment via `online` (Razorpay), `cash`, or `cheque` |
| 6.2 | `POST` | `/api/v1/razorpay/generate-link/` | Staff | Generate Razorpay payment link for a specific `installment_item_id` |
| 6.3 | `POST` | `/api/v1/payments/` | Staff | Record a manual/offline payment linked to an `installment_item` |
| 6.4 | `POST` | `/api/v1/payments/<payment_uuid>/verify/` | Accountant / Super Admin | Verify/approve a recorded payment (marks installment paid) |

---

## Detailed APIs & Responses

### Step 1: Configure `FeeStructure` with `installment_months`

#### 1.1 Create Fee Structure
* **API:** `POST /api/v1/fee-structures/`
* **Notes:**
  * `installment_months` accepts a list of positive integers (e.g. `[2]` or `[2, 4, 6]`), automatically deduplicated and sorted.
  * `installment_charge_percent` defaults to `"1.00"` (1% per installment).
* **Request (`application/json`):**
```json
{
  "name": "CS_EXECUTIVE_JUNE_27",
  "course": "c1a2b3c4-1111-4000-8000-000000000001",
  "level": "d2a2b3c4-2222-4000-8000-000000000002",
  "total_amount": "30000.00",
  "token_amount": "5000.00",
  "after_24_hours_till_15_days_amount": "32000.00",
  "installment_months": [2, 4, 6],
  "installment_charge_percent": "1.00",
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
    "total_amount": "30000.00",
    "token_amount": "5000.00",
    "after_24_hours_till_15_days_amount": "32000.00",
    "installment_months": [2, 4, 6],
    "installment_charge_percent": "1.00",
    "is_active": true
  }
}
```

---

### Step 2: Create Installment Plan *(Accountant / Counsellor / Admin)*

* **API:** `POST /api/v1/installments/create/`
* **Allowed Roles:** `accountant`, `counsellor`, `admin`, `branch_manager`, `admin_senior_executive`, `admin_executive`, `super_admin` *(students/parents receive `403 Forbidden`)*
* **Behavior:**
  * Pass `student_fee_id` and `installment_months` (must be one of the values configured on `FeeStructure.installment_months`; optional only if `FeeStructure.installment_months` has a single option).
  * Always created with `status: "pending_approval"` and notifies Super Admin.

* **Request (`application/json` — Example: ₹30,000 fee, ₹5,000 token paid, 2 months):**
```json
{
  "student_fee_id": "a1b2c3d4-4444-4000-8000-000000000004",
  "installment_months": 2,
  "start_date": "2026-12-16"
}
```
* **Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Installment plan created and pending Super Admin approval.",
  "data": {
    "id": "p1b2c3d4-6666-4000-8000-000000000006",
    "student_fee": "a1b2c3d4-4444-4000-8000-000000000004",
    "student_name": "Ayushi Kerai",
    "installment_months": 2,
    "charge_percentage": "1.00",
    "base_amount": "30000.00",
    "per_installment_amount": "15300.00",
    "token_deducted": "5000.00",
    "total_amount_after_installment": "30600.00",
    "status": "pending_approval",
    "status_display": "Pending Approval",
    "approved_by": null,
    "approved_at": null,
    "rejection_reason": "",
    "created_at": "2026-12-16T14:10:00+05:30",
    "items": [
      {
        "id": "i1000001-7777-4000-8000-000000000001",
        "original_amount": "15300.00",
        "token_deducted": "5000.00",
        "amount": "10300.00",
        "due_date": "2027-01-15",
        "is_paid": false,
        "paid_at": null
      },
      {
        "id": "i1000002-7777-4000-8000-000000000002",
        "original_amount": "15300.00",
        "token_deducted": "0.00",
        "amount": "15300.00",
        "due_date": "2027-02-14",
        "is_paid": false,
        "paid_at": null
      }
    ]
  }
}
```

---

### Step 3: Approve or Reject Installment Plan *(Super Admin Only)*

* **API:** `POST /api/v1/installments/<plan_uuid>/approve/`
* **Allowed Roles:** `super_admin` *(all other roles receive `403 Forbidden`)*
* **Side Effects on Approval:**
  * Marks `plan.status = "approved"`, sets `approved_by` and `approved_at`.
  * Saves `StudentFee.original_total_amount` (if unset), stores `StudentFee.total_fees_after_installment = 30600.00`, and updates `StudentFee.total_amount = 30600.00` so `amount_due` (`25600.00`) equals the sum of remaining installment items (`10300.00 + 15300.00`).
  * Enables the plan in the Student/Parent Portal (`GET /api/v1/fees/my-fees/` → `installments_enabled: true`).
* **Request (`application/json`):**
```json
{
  "status": "approved"
}
```
* **Response (`200 OK`):** Returns updated `InstallmentPlanListSerializer` with `"status": "approved"`.

---

### Step 4: Student / Parent Portal & Payment Collection

* **View Approved Installments:** `GET /api/v1/fees/my-fees/`
  * Unapproved (`pending_approval`) plans are hidden (`installments_enabled: false`) until Super Admin approves them.
  * Once approved, returns `installments_enabled: true`, full plan breakdown (`installment_months`, `charge_percentage`, `per_installment_amount`, `token_deducted`, `total_amount_after_installment`), and per-item `original_amount`, `token_deducted`, and net `amount`.
* **Pay an Installment:** `POST /api/v1/fees/my-fees/` with `payment_type: "installment"`, `installment_item_id`, and `payment_choice: "online" | "cash" | "cheque"`.
* **Automatic Completion:** When all installment items are paid & verified, `InstallmentPlan.status` becomes `"completed"` and `StudentFee.status` becomes `"paid"`.
