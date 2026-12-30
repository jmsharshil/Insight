# Sales Plan Inventory Readiness & 24-Hour Front Desk Reminder — API Documentation

> **Base URL:** `https://<your-domain>/api/v1/`  
> **Authentication:** `Authorization: Bearer <access_token>` (Required)  
> **App / Module:** `leads` (Sales submodule) + `scheduler`

---

## Overview & End-to-End Flow

1. **Salesperson creates a plan with inventory** (`POST /api/v1/sales/plans/` with `inventory_items`).
   - `SalesDailyPlan.inventory_status` starts as `"pending"` and `inventory_24h_reminder_sent` starts as `false`.
2. **Front Desk views the Sales Calendar** (`GET /api/v1/sales/calendar/` or `GET /api/v1/sales/calendar/<YYYY-MM-DD>/`).
   - Front Desk sees **only** event name/type, timing, dates, status, creator name, **plus** the requested inventory items (`inventory_items`) and readiness status (`inventory_status`).
   - Private fields (venue/place, target contact name/number, description, seminar speaker/details, photos, custom reminders) remain hidden (`can_view_details: false`).
3. **Front Desk marks inventory as `ready` or `not_ready`** (`POST` or `PATCH /api/v1/sales/plans/<uuid:pk>/inventory-status/`).
   - Updates `inventory_status`, `inventory_notes`, `inventory_updated_by`, and `inventory_updated_at`.
   - Automatically notifies the salesperson who created the plan via **in-app notification** (`notification_type="inventory"`) and **WhatsApp**.
4. **Automatic 24-Hour Reminder (if no action taken)**.
   - If **24 hours** pass after the plan was scheduled (`created_at + 24h`) and Front Desk has still not marked the inventory `ready` or `not_ready` (`inventory_status == "pending"`), the scheduled background task (`send_frontdesk_inventory_24h_reminders`, running every 15 minutes) automatically reminds the branch/organization Front Desk users via **in-app notification** (`action_required: true`) and **WhatsApp**.
   - Triggers **only** for active plans that have inventory items attached, and sends once per pending cycle (`inventory_24h_reminder_sent = true`).
5. **Re-allocation Reset**.
   - If additional `inventory_items` are later allocated to the plan, `inventory_status` automatically resets to `"pending"` and `inventory_24h_reminder_sent` resets to `false`.

---

## Role Permissions

| Role | Calendar Access | `can_view_details` | `can_view_inventory` | `can_update_inventory` | Can Call `inventory-status/` |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `front_desk`, `receptionist` | Yes (default `calendar` module) | `false` | `true` | `true` | **Yes** |
| `super_admin`, `cmo`, `branch_manager` | Yes | `true` | `true` | `true` | **Yes** |
| `sales_executive`, `sales_senior_executive`, `counsellor`, `tele_caller`, `senior_tele_caller`, `associate_bdm` | Yes (name + timing only) | `false` | `false` | `false` | No (`403`) |
| Other roles (with `calendar` ticked in `accessible_modules`) | Yes (name + timing only) | `false` | `false` | `false` | No (`403`) |

---

## Data Model Fields (`SalesDailyPlan`)

Migration: `leads/migrations/0050_salesdailyplan_inventory_readiness.py`

| Field | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `inventory_status` | `CharField(20)` | `'pending'` | Choices: `'pending'`, `'ready'`, `'not_ready'` |
| `inventory_notes` | `TextField` | `''` | Optional remark entered by Front Desk |
| `inventory_updated_by` | `ForeignKey(User)` | `null` | User who last updated inventory readiness |
| `inventory_updated_at` | `DateTimeField` | `null` | Timestamp of last readiness update |
| `inventory_24h_reminder_sent` | `BooleanField` | `False` | Whether the 24h pending reminder has been dispatched |
| `inventory_24h_reminder_sent_at` | `DateTimeField` | `null` | Timestamp when the 24h reminder was dispatched |

---

## 1. Update Plan Inventory Readiness (`Ready` / `Not Ready`)

- **Endpoints:**
  - `POST /api/v1/sales/plans/<uuid:pk>/inventory-status/`
  - `PATCH /api/v1/sales/plans/<uuid:pk>/inventory-status/`
- **Allowed Roles:** `front_desk`, `receptionist`, `super_admin`, `cmo`, `branch_manager` (and superusers)

### Request Body

| Field | Alias | Type | Required | Description |
| :--- | :--- | :--- | :---: | :--- |
| `inventory_status` | `status` | string | Yes | Must be `"ready"` or `"not_ready"` |
| `notes` | `inventory_notes` | string | No | Optional remarks (e.g. reason why items are not ready, or pickup location) |

#### Example Request — Mark Ready

```http
POST /api/v1/sales/plans/d3c9f5e2-4444-4444-8888-dddddddddddd/inventory-status/
Authorization: Bearer <front_desk_token>
Content-Type: application/json

{
  "inventory_status": "ready",
  "notes": "All brochures and standees packed at reception desk"
}
```

#### Response — `200 OK` (`ready`)

```json
{
  "success": true,
  "message": "Inventory status marked as ready.",
  "plan_id": "d3c9f5e2-4444-4444-8888-dddddddddddd",
  "plan_date": "2026-12-10",
  "type": "Seminar",
  "has_inventory": true,
  "inventory_status": "ready",
  "inventory_status_display": "Ready",
  "inventory_notes": "All brochures and standees packed at reception desk",
  "inventory_updated_by": "550e8400-e29b-41d4-a716-446655440000",
  "inventory_updated_by_name": "Neha Front Desk",
  "inventory_updated_at": "2026-12-09T14:20:00+05:30",
  "inventory_24h_reminder_sent": false,
  "inventory_items": [
    {
      "allocation_id": "a1b2c3d4-0000-4444-8888-111111111111",
      "item_id": "f1e2d3c4-0000-4444-8888-222222222222",
      "item_name": "CS Course Brochures",
      "item_category": "Stationery",
      "quantity": 100,
      "allocation_status": "issued",
      "notes": ""
    }
  ]
}
```

#### Example Request — Mark Not Ready

```http
PATCH /api/v1/sales/plans/d3c9f5e2-4444-4444-8888-dddddddddddd/inventory-status/
Authorization: Bearer <front_desk_token>
Content-Type: application/json

{
  "inventory_status": "not_ready",
  "notes": "Brochures are still at the printer, expected by 5 PM"
}
```

#### Response — `200 OK` (`not_ready`)

```json
{
  "success": true,
  "message": "Inventory status marked as not ready.",
  "plan_id": "d3c9f5e2-4444-4444-8888-dddddddddddd",
  "plan_date": "2026-12-10",
  "type": "Seminar",
  "has_inventory": true,
  "inventory_status": "not_ready",
  "inventory_status_display": "Not Ready",
  "inventory_notes": "Brochures are still at the printer, expected by 5 PM",
  "inventory_updated_by": "550e8400-e29b-41d4-a716-446655440000",
  "inventory_updated_by_name": "Neha Front Desk",
  "inventory_updated_at": "2026-12-09T14:25:00+05:30",
  "inventory_24h_reminder_sent": false,
  "inventory_items": [
    {
      "allocation_id": "a1b2c3d4-0000-4444-8888-111111111111",
      "item_id": "f1e2d3c4-0000-4444-8888-222222222222",
      "item_name": "CS Course Brochures",
      "item_category": "Stationery",
      "quantity": 100,
      "allocation_status": "issued",
      "notes": ""
    }
  ]
}
```

---

### Error Responses

#### `400 Bad Request` — Invalid Status Value

```json
{
  "detail": "Invalid inventory_status. Must be 'ready' or 'not_ready'."
}
```

#### `400 Bad Request` — Plan Has No Inventory Attached

```json
{
  "detail": "This plan does not have any inventory items attached."
}
```

#### `400 Bad Request` — Plan Is Cancelled or Rejected

```json
{
  "detail": "Cannot update inventory readiness for a cancelled plan."
}
```

#### `403 Forbidden` — Unauthorized Role (e.g., `sales_executive`)

```json
{
  "detail": "Permission denied. Only Front Desk or managers can update inventory readiness."
}
```

#### `404 Not Found` — Plan Not Found (or Different Organization)

```json
{
  "detail": "Sales plan not found."
}
```

---

## 2. Front Desk View on the Sales Calendar

When a `front_desk` or `receptionist` user calls either calendar endpoint:
- `GET /api/v1/sales/calendar/?month=2026-12`
- `GET /api/v1/sales/calendar/2026-12-10/` (or `/api/v1/sales/calendar/day/?date=2026-12-10`)

They receive **only** schedule timing, event name, creator name, and inventory readiness data — all other sensitive fields remain hidden:

```json
{
  "date": "2026-12-10",
  "day_of_week": "Thursday",
  "can_view_details": false,
  "can_view_inventory": true,
  "can_update_inventory": true,
  "total_events": 1,
  "events": [
    {
      "id": "d3c9f5e2-4444-4444-8888-dddddddddddd",
      "source": "plan",
      "title": "Seminar",
      "type": "Seminar",
      "name": "Morning CS Seminar",
      "date": "2026-12-10",
      "selected_date": "2026-12-10",
      "from_date": "2026-12-10",
      "to_date": "2026-12-10",
      "is_multi_day": false,
      "start_time": "10:00:00",
      "end_time": "12:00:00",
      "day_start_time": "10:00:00",
      "day_end_time": "12:00:00",
      "status": "confirmed",
      "user": "1a2b3c4d-6666-4444-8888-ffffffffffff",
      "user_name": "Rahul Sales",
      "can_view_details": false,
      "can_view_inventory": true,
      "can_update_inventory": true,
      "has_inventory": true,
      "inventory_status": "pending",
      "inventory_status_display": "Pending",
      "inventory_notes": "",
      "inventory_updated_by": null,
      "inventory_updated_by_name": "",
      "inventory_updated_at": null,
      "inventory_24h_reminder_sent": false,
      "inventory_items": [
        {
          "allocation_id": "a1b2c3d4-0000-4444-8888-111111111111",
          "item_id": "f1e2d3c4-0000-4444-8888-222222222222",
          "item_name": "CS Course Brochures",
          "item_category": "Stationery",
          "quantity": 100,
          "allocation_status": "issued",
          "notes": ""
        }
      ],
      "created_at": "2026-12-01T09:00:00+05:30"
    }
  ]
}
```

> **Frontend Tip:** Show the **Ready / Not Ready** action buttons only when `event.can_update_inventory && event.has_inventory && event.source === "plan"`.

---

## 3. Notifications

### A. On Front Desk Ready / Not Ready Action (Sent to Salesperson)
- **In-App / Push (`NotificationHistory` + FCM):**
  - `notification_type`: `"inventory"`
  - `title`: `"Event Inventory Ready: <Event>"` or `"Event Inventory Not Ready: <Event>"`
  - `metadata.type`: `"sales_plan_inventory_ready"` or `"sales_plan_inventory_not_ready"`
- **WhatsApp:** Sent to `plan.user.phone` (if set) with the event name, date, updated status, item quantities, and notes.

### B. 24-Hour Pending Inventory Reminder (Sent to Front Desk)
- **Task:** `send_frontdesk_inventory_24h_reminders` in `leads/tasks.py`
- **Schedule:** Registered in `scheduler/apps.py` to run every **15 minutes** (`interval_seconds = 900`).
- **Eligibility Criteria (all must be true):**
  1. `activities__inventory_allocations__isnull=False` (plan has inventory attached)
  2. `status` is **not** in `['cancelled', 'rejected', 'completed']`
  3. `inventory_status == 'pending'` (Front Desk has not yet marked `ready` or `not_ready`)
  4. `created_at <= now - 24 hours`
  5. `inventory_24h_reminder_sent == False`
- **Recipients:** All active `front_desk` / `receptionist` users in the salesperson's branch (falls back to all active Front Desk users in the salesperson's organization if none are assigned to that branch).
- **Channels:**
  - **In-App / Push (`NotificationHistory` + FCM):** `notification_type="inventory"`, `action_required=True`, `metadata.type="frontdesk_inventory_24h_reminder"`
  - **WhatsApp:** Sent via `send_whatsapp_with_fallback` to each Front Desk user's phone number.
- Once sent, sets `inventory_24h_reminder_sent = True` and `inventory_24h_reminder_sent_at = now` so the same plan is not reminded repeatedly.
