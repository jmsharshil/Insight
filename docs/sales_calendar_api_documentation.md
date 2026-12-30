# Sales Events Calendar — API Documentation

> **Base URL:** `https://<your-domain>/api/v1/`  
> **Authentication:** `Authorization: Bearer <access_token>` (Required on all endpoints)  
> **App / Module:** `leads` (Sales submodule)

---

## Role-Based Visibility & RBAC Module (`calendar`)

- **RBAC Module Key:** `calendar` (mapped to `^api/v1/sales/calendar/` in `auth_user/permissions.py`)
- **Default Roles with `calendar` access:**
  - Full-detail viewers: `super_admin`, `cmo`, `branch_manager`
  - Restricted sales viewers: `sales_senior_executive`, `sales_executive`, `tele_caller`, `senior_tele_caller`, `associate_bdm`, `counsellor`, `front_desk`
- **Add User / Update User (`accessible_modules`):**
  - Ticking `"calendar"` in `accessible_modules` for **any** user (e.g. `faculty`, `accountant`, `admin_executive`) immediately grants them access to the calendar endpoints (restricted name + timing view, unless their role is `super_admin`, `cmo`, or `branch_manager`).
  - Unticking `"calendar"` from a user's `accessible_modules` revokes access (`403 Forbidden`).

| Role Group | Roles | Calendar Scope | `can_view_details` | `can_view_inventory` | What They See |
| :--- | :--- | :--- | :---: | :---: | :--- |
| **Full Detail Viewers** | `super_admin`, `cmo`, `branch_manager` (and superusers) | Full organization calendar | `true` | `true` | Complete event details + inventory items & readiness status (`can_update_inventory: true`) |
| **Front Desk** | `front_desk`, `receptionist` | Full organization calendar | `false` | `true` | Event name/type, timing, dates, status, creator name **+ inventory items & readiness status** (`can_update_inventory: true`). Target contact, venue, seminar & photo details stay hidden. |
| **Restricted Viewers** | Sales roles (`sales_executive`, `sales_senior_executive`, `counsellor`, `tele_caller`, `senior_tele_caller`, `associate_bdm`) + any user with `"calendar"` ticked in `accessible_modules` | Full organization calendar (including events created by **other** salespersons) | `false` | `false` | **Only event name/type, timing, dates, status, and creator name** on both monthly and date-click endpoints. |
| **Without `calendar` Module** | Any role without `"calendar"` in `accessible_modules` / default modules | — | — | — | `403 Forbidden` |

> **Frontend Tip:** Use the top-level or per-event `can_view_details` boolean to decide whether to show the full event detail drawer/modal or a read-only timing/name card when a user clicks a calendar date.

---

## 1. Monthly Sales Events Calendar

Returns all scheduled events, seminars, education fairs/exhibitions, school visits, and standalone sales activities for a given month, grouped by date.

- **Endpoint:** `GET /api/v1/sales/calendar/`
- **Default behavior:** If `year` and `month` are omitted, returns the **current month**. Both `cancelled` and `rejected` events are excluded by default unless `include_cancelled=true` or `status=cancelled` / `status=rejected` is passed. Auto-generated `"Daily Field Operations"` check-in containers are always excluded.
- **Multi-day events:** Events with `from_date`–`to_date` or per-day `SalesDailyActivityTiming` entries appear on every day they span within the requested month (clamped to `[start_date, end_date]`), using each day's specific `start_time`/`end_time` when configured.

### Query Parameters

| Parameter | Type | Required | Description |
| :--- | :--- | :---: | :--- |
| `month` | string / int | No | Accepts `YYYY-MM` (e.g. `2026-12`) **or** month number `1`–`12` (paired with `year`). Defaults to current month. |
| `year` | int | No | 4-digit year (e.g. `2026`). Defaults to current year. Ignored if `month` is in `YYYY-MM` format. |
| `type` | string | No | Case-insensitive substring filter on event type or activity name (e.g. `seminar`, `fair`, `exhibition`, `school`). |
| `status` | string | No | Filter by status (`pending_approval`, `scheduled`, `confirmed`, `completed`, `rejected`, `cancelled`, `pending`, `ongoing`). |
| `include_cancelled` | boolean | No | Pass `true` / `1` / `yes` to include cancelled events. Default: `false`. |
| `user_id` | UUID | No | Filter events created by a specific salesperson. |
| `branch_id` | UUID | No | Filter events by the salesperson's branch. |
| `search` | string | No | Free-text search. For `can_view_details: true`, searches across title, place, description, target, speaker, notes, and user. For `can_view_details: false`, searches only visible fields (`type`, `name`, `user_name`). |

### Example Requests

```http
GET /api/v1/sales/calendar/
GET /api/v1/sales/calendar/?year=2026&month=12
GET /api/v1/sales/calendar/?month=2026-12&type=seminar
GET /api/v1/sales/calendar/?month=2026-12&include_cancelled=true
```

---

### Response — `200 OK` (`super_admin` / `cmo` / `branch_manager`, `can_view_details: true`)

```json
{
  "year": 2026,
  "month": 12,
  "month_name": "December",
  "start_date": "2026-12-01",
  "end_date": "2026-12-31",
  "can_view_details": true,
  "total_events": 3,
  "total_event_days": 3,
  "dates_with_events": [
    "2026-12-01",
    "2026-12-02",
    "2026-12-10"
  ],
  "calendar": [
    {
      "date": "2026-12-01",
      "event_count": 1,
      "events": [
        {
          "id": "b1a7f3c0-1111-4444-8888-aaaaaaaaaaaa",
          "source": "plan",
          "plan_id": "b1a7f3c0-1111-4444-8888-aaaaaaaaaaaa",
          "activity_id": "c2b8e4d1-2222-4444-8888-bbbbbbbbbbbb",
          "title": "Education Fair - Gujarat University Hall",
          "type": "Education Fair",
          "name": "GU Education Fair",
          "date": "2026-12-01",
          "plan_date": "2026-11-30",
          "from_date": "2026-11-30",
          "to_date": "2026-12-02",
          "is_multi_day": true,
          "start_time": "09:30:00",
          "end_time": "17:30:00",
          "place": "Gujarat University Hall",
          "location_link": "https://maps.google.com/?q=gujarat+university",
          "description": "3-day education fair stall",
          "status": "scheduled",
          "activity_status": "ongoing",
          "user": "7a8b9c0d-3333-4444-8888-cccccccccccc",
          "user_name": "Priya Sales",
          "students_expected": 500,
          "students_attended": null,
          "standard": "12th",
          "board": "cbse",
          "medium": "english",
          "seminar_given_by": "",
          "seminar_reference_by": "",
          "target_name": "",
          "can_view_details": true,
          "created_at": "2026-11-25T10:15:00+05:30"
        }
      ]
    },
    {
      "date": "2026-12-10",
      "event_count": 2,
      "events": [
        {
          "id": "d3c9f5e2-4444-4444-8888-dddddddddddd",
          "source": "plan",
          "plan_id": "d3c9f5e2-4444-4444-8888-dddddddddddd",
          "activity_id": "e4d0a6f3-5555-4444-8888-eeeeeeeeeeee",
          "title": "Seminar - St. Xavier High School",
          "type": "Seminar",
          "name": "Morning CS Seminar",
          "date": "2026-12-10",
          "plan_date": "2026-12-10",
          "from_date": "2026-12-10",
          "to_date": "2026-12-10",
          "is_multi_day": false,
          "start_time": "10:00:00",
          "end_time": "12:00:00",
          "place": "St. Xavier High School",
          "location_link": "https://maps.google.com/?q=stxavier",
          "description": "CS career guidance seminar",
          "status": "scheduled",
          "activity_status": "pending",
          "user": "1a2b3c4d-6666-4444-8888-ffffffffffff",
          "user_name": "Rahul Sales",
          "students_expected": 150,
          "students_attended": 135,
          "standard": "12th",
          "board": "cbse",
          "medium": "english",
          "seminar_given_by": "CS Amit Patel",
          "seminar_reference_by": "Prof. Mehta",
          "target_name": "Principal Desai",
          "can_view_details": true,
          "created_at": "2026-12-01T09:00:00+05:30"
        }
      ]
    }
  ],
  "days": {
    "2026-12-01": {
      "date": "2026-12-01",
      "event_count": 1,
      "events": [ "..." ]
    },
    "2026-12-10": {
      "date": "2026-12-10",
      "event_count": 2,
      "events": [ "..." ]
    }
  }
}
```

---

### Response — `200 OK` (Other Sales Roles, `can_view_details: false`)

All organization events (including events created by other salespersons) are returned, but **only name/type, timing, dates, status, and creator name** are exposed:

```json
{
  "year": 2026,
  "month": 12,
  "month_name": "December",
  "start_date": "2026-12-01",
  "end_date": "2026-12-31",
  "can_view_details": false,
  "total_events": 3,
  "total_event_days": 3,
  "dates_with_events": [
    "2026-12-01",
    "2026-12-02",
    "2026-12-10"
  ],
  "calendar": [
    {
      "date": "2026-12-10",
      "event_count": 2,
      "events": [
        {
          "id": "d3c9f5e2-4444-4444-8888-dddddddddddd",
          "source": "plan",
          "title": "Seminar",
          "type": "Seminar",
          "name": "Morning CS Seminar",
          "date": "2026-12-10",
          "from_date": "2026-12-10",
          "to_date": "2026-12-10",
          "is_multi_day": false,
          "start_time": "10:00:00",
          "end_time": "12:00:00",
          "status": "scheduled",
          "user": "1a2b3c4d-6666-4444-8888-ffffffffffff",
          "user_name": "Rahul Sales",
          "can_view_details": false,
          "created_at": "2026-12-01T09:00:00+05:30"
        },
        {
          "id": "f5e1b7a4-7777-4444-8888-999999999999",
          "source": "plan",
          "title": "School Visit",
          "type": "School Visit",
          "name": "School Visit",
          "date": "2026-12-10",
          "from_date": "2026-12-10",
          "to_date": "2026-12-10",
          "is_multi_day": false,
          "start_time": "14:00:00",
          "end_time": "15:30:00",
          "status": "scheduled",
          "user": "7a8b9c0d-3333-4444-8888-cccccccccccc",
          "user_name": "Priya Sales",
          "can_view_details": false,
          "created_at": "2026-12-02T11:30:00+05:30"
        }
      ]
    }
  ],
  "days": {
    "2026-12-10": {
      "date": "2026-12-10",
      "event_count": 2,
      "events": [ "..." ]
    }
  }
}
```

---

## 2. Events on a Particular Date (Date-Click API)

Called when a user clicks on a specific date in the calendar. Supports both path-parameter and query-parameter URL styles:

- **Endpoint (Path param):** `GET /api/v1/sales/calendar/<YYYY-MM-DD>/` (also supports `today`: `/api/v1/sales/calendar/today/`)
- **Endpoint (Query param):** `GET /api/v1/sales/calendar/day/?date=YYYY-MM-DD` (defaults to `today` if `date` is omitted)

### Parameters

| Parameter | Location | Type | Required | Description |
| :--- | :--- | :--- | :---: | :--- |
| `date_str` | Path | string | Conditional | `YYYY-MM-DD` or `today` when using `/sales/calendar/<date_str>/`. |
| `date` | Query | string | No | `YYYY-MM-DD` or `today` when using `/sales/calendar/day/`. Defaults to today. |
| `type` | Query | string | No | Filter by event type / activity name. |
| `status` | Query | string | No | Filter by event status. |
| `include_cancelled` | Query | boolean | No | Pass `true` to include cancelled events. Default: `false`. |
| `user_id` | Query | UUID | No | Filter by salesperson UUID. |
| `branch_id` | Query | UUID | No | Filter by branch UUID. |
| `search` | Query | string | No | Free-text search (respects `can_view_details` field scope). |

### Example Requests

```http
GET /api/v1/sales/calendar/2026-12-10/
GET /api/v1/sales/calendar/today/
GET /api/v1/sales/calendar/day/?date=2026-12-10
GET /api/v1/sales/calendar/2026-12-10/?type=seminar
```

---

### Response — `200 OK` (`super_admin` / `cmo` / `branch_manager`, `can_view_details: true`)

Returns full details of every scheduled event/seminar/activity on that date:

```json
{
  "date": "2026-12-10",
  "day_of_week": "Thursday",
  "can_view_details": true,
  "total_events": 1,
  "events": [
    {
      "id": "d3c9f5e2-4444-4444-8888-dddddddddddd",
      "source": "plan",
      "plan_id": "d3c9f5e2-4444-4444-8888-dddddddddddd",
      "title": "Seminar - St. Xavier High School",
      "user": "1a2b3c4d-6666-4444-8888-ffffffffffff",
      "user_name": "Rahul Sales",
      "user_email": "rahul@insight.com",
      "user_phone": "9876543210",
      "plan_date": "2026-12-10",
      "date": "2026-12-10",
      "selected_date": "2026-12-10",
      "type": "Seminar",
      "start_time": "10:00:00",
      "end_time": "12:00:00",
      "day_start_time": "10:00:00",
      "day_end_time": "12:00:00",
      "from_date": "2026-12-10",
      "to_date": "2026-12-10",
      "is_multi_day": false,
      "place": "St. Xavier High School",
      "description": "CS career guidance seminar",
      "status": "scheduled",
      "self_vehicle": true,
      "can_view_details": true,
      "seminar_details": {
        "standard": "12th",
        "board": "cbse",
        "medium": "english",
        "seminar_reference_by": "Prof. Mehta",
        "seminar_given_by": "CS Amit Patel",
        "students_expected": 150,
        "students_attended": 135,
        "target_name": "Principal Desai",
        "target_number": "9998887776",
        "location_link": "https://maps.google.com/?q=stxavier",
        "notes": "Projector required"
      },
      "activities": [
        {
          "id": "e4d0a6f3-5555-4444-8888-eeeeeeeeeeee",
          "name": "Morning CS Seminar",
          "user": "1a2b3c4d-6666-4444-8888-ffffffffffff",
          "user_name": "Rahul Sales",
          "plan": "d3c9f5e2-4444-4444-8888-dddddddddddd",
          "activity_date": "2026-12-10",
          "status": "pending",
          "notes": "Projector required",
          "students_expected": 150,
          "students_attended": 135,
          "standard": "12th",
          "board": "cbse",
          "medium": "english",
          "seminar_reference_by": "Prof. Mehta",
          "seminar_given_by": "CS Amit Patel",
          "target_name": "Principal Desai",
          "target_number": "9998887776",
          "location_link": "https://maps.google.com/?q=stxavier",
          "from_date": null,
          "to_date": null,
          "self_vehicle": false,
          "photos": [],
          "odometer_reading": null,
          "timings": [],
          "event_photo_slots": [
            {
              "date": "2026-12-10",
              "slots": [
                {
                  "slot": 1,
                  "type": "event_start_selfie",
                  "photo_id": null,
                  "photo_url": null,
                  "is_filled": false,
                  "timing": "10:00 AM to 11:00 AM"
                },
                {
                  "slot": 2,
                  "type": "event_end_selfie",
                  "photo_id": null,
                  "photo_url": null,
                  "is_filled": false,
                  "timing": "11:00 AM to 12:00 PM"
                }
              ]
            }
          ],
          "allocations": [],
          "violations": [],
          "attendance": null,
          "attendance_approvals": [],
          "is_checked_in": false,
          "check_in_method": null,
          "check_in_required": true,
          "created_at": "2026-12-01 09:00:00",
          "updated_at": "2026-12-01 09:00:00"
        }
      ],
      "custom_reminders": [
        {
          "id": "a9b8c7d6-0000-4444-8888-111111111111",
          "reminder_time": "2026-12-09 18:00:00",
          "purpose": "Confirm auditorium setup",
          "is_sent": false
        }
      ],
      "photos": [],
      "attendance": null,
      "is_checked_in": false,
      "check_in_method": null,
      "check_in_required": true,
      "reminder_two_days_before_sent": false,
      "reminder_one_day_before_sent": false,
      "reminder_day_of_event_sent": false,
      "created_at": "2026-12-01 09:00:00",
      "updated_at": "2026-12-01 09:00:00"
    }
  ]
}
```

---

### Response — `200 OK` (Other Sales Roles, `can_view_details: false`)

Returns `200 OK` with all events scheduled on that date across the organization, containing **only** event name/type, timing, dates, status, and creator name:

```json
{
  "date": "2026-12-10",
  "day_of_week": "Thursday",
  "can_view_details": false,
  "total_events": 2,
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
      "status": "scheduled",
      "user": "1a2b3c4d-6666-4444-8888-ffffffffffff",
      "user_name": "Rahul Sales",
      "can_view_details": false,
      "created_at": "2026-12-01T09:00:00+05:30"
    },
    {
      "id": "f5e1b7a4-7777-4444-8888-999999999999",
      "source": "plan",
      "title": "School Visit",
      "type": "School Visit",
      "name": "School Visit",
      "date": "2026-12-10",
      "selected_date": "2026-12-10",
      "from_date": "2026-12-10",
      "to_date": "2026-12-10",
      "is_multi_day": false,
      "start_time": "14:00:00",
      "end_time": "15:30:00",
      "day_start_time": "14:00:00",
      "day_end_time": "15:30:00",
      "status": "scheduled",
      "user": "7a8b9c0d-3333-4444-8888-cccccccccccc",
      "user_name": "Priya Sales",
      "can_view_details": false,
      "created_at": "2026-12-02T11:30:00+05:30"
    }
  ]
}
```

---

### Response — `200 OK` (No Events Scheduled on Date)

```json
{
  "date": "2026-12-25",
  "day_of_week": "Friday",
  "can_view_details": true,
  "total_events": 0,
  "events": []
}
```

---

## Error Responses

### `400 Bad Request` — Invalid Month / Year

```json
{
  "detail": "Invalid month/year. Use ?year=2026&month=12 or ?month=2026-12."
}
```

### `400 Bad Request` — Invalid Date Format

```json
{
  "detail": "Invalid date format. Use YYYY-MM-DD or \"today\"."
}
```

### `401 Unauthorized` — Missing / Invalid Token

```json
{
  "detail": "Authentication credentials were not provided."
}
```

### `403 Forbidden` — Unauthorized Role / Missing `calendar` Module

```json
{
  "detail": "Access denied. You do not have access to the calendar module."
}
```

---

## 3. Contact Person WhatsApp Approval Workflow (Plan Confirmation)

When a salesperson creates a plan (`POST /api/v1/sales/plans/`) or updates it (`PATCH /api/v1/sales/plans/<uuid>/`) with the existing **`target_name`** and **`target_number`** fields (either at top-level or inside `activities`):

1. **Initial Status:**
   - If `target_number` is provided → `status = "pending_approval"`, `contact_approval_status = "pending"`, and a WhatsApp message with **Confirm** / **Reject** buttons is sent to `target_number`.
   - If `target_number` is not provided → `status = "scheduled"`, `contact_approval_status = "not_required"`.
2. **When the Contact Person Replies on WhatsApp:**
   - **Tap Confirm / Approve** → `status = "confirmed"`, `contact_approval_status = "confirmed"`, `contact_responded_at` is recorded, confirmation WhatsApp is sent back, and the salesperson receives an in-app + WhatsApp notification.
   - **Tap Reject** → `status = "rejected"`, `contact_approval_status = "rejected"`, linked activities are marked `cancelled` (so they do not auto-start or block rescheduling the time slot), and the salesperson receives an in-app + WhatsApp notification. Rejected plans are hidden from the calendar by default.
3. **Automated Follow-up Reminders & 1-Day-Before Re-Confirmation** (`send_sales_plan_contact_reminders_and_reconfirmations` in `leads/tasks.py`, scheduled every 15 minutes in `scheduler/apps.py`, reusing the same `sales_plan_confirmation` template; triggers only after 24 hours from plan creation):
   - **If Approved First Time (`status = "confirmed"`):**
     - **1 day before the event** (`<= 24h` before event start), the target person receives the `sales_plan_confirmation` template again for final re-confirmation (`contact_1d_reconfirm_sent = true`, `contact_1d_reconfirm_status = "pending"`).
     - If they tap **Confirm** again → stays `"confirmed"` (`contact_1d_reconfirm_status = "confirmed"`), salesperson is notified.
     - If they tap **Reject** 1 day before → changes to `"rejected"` (`contact_1d_reconfirm_status = "rejected"`), linked activities are marked `"cancelled"`, and salesperson is notified immediately.
   - **If No Action Taken (`status = "pending_approval"`):**
     - Target person receives the `sales_plan_confirmation` reminder template **3 days before** (`48h–72h`), **2 days before** (`24h–48h`), and **1 day before** (`0h–24h`) the event (each at most once, and only after 24h from creation).
     - If they confirm on the 1-day-before reminder itself, no duplicate 1-day re-confirmation is sent.
   - **If Rejected First Time (`status = "rejected"`):**
     - **No** 3-day / 2-day / 1-day reminders and **no** 1-day-before re-confirmation are sent.

### Meta WhatsApp Template Setup Guide

Create the following **Utility** template in **Meta Business Manager → WhatsApp Manager → Message Templates → Create Template**:

- **Category:** `Utility`
- **Template Name:** `sales_plan_confirmation`
- **Language:** `English` (`en`)
- **Header:** None *(optional: Text header `Schedule Confirmation`)*
- **Body Text (exact 6 variables):**
  ```text
  Hello {{1}},

  We have scheduled a {{2}} with you:
  Date: {{3}}
  Timing: {{4}}
  Venue: {{5}}
  Coordinator: {{6}}

  Please confirm or reject this schedule using the buttons below.
  ```
- **Sample Values for Meta Review:**
  - `{{1}}` → `Principal Desai` *(Contact Name)*
  - `{{2}}` → `Seminar` *(Event Type / Name)*
  - `{{3}}` → `10 Dec 2026` *(Date / Date Range)*
  - `{{4}}` → `10:00 AM - 12:00 PM` *(Timing)*
  - `{{5}}` → `St. Xavier High School` *(Venue / Place)*
  - `{{6}}` → `Rahul Sharma` *(Salesperson Name)*
- **Buttons (2 Quick Reply Buttons):**
  1. Button 1 (Quick Reply): **`Confirm`**
  2. Button 2 (Quick Reply): **`Reject`**
- **Code Configuration (no `.env` needed):**
  - `SALES_PLAN_CONFIRMATION_TEMPLATE = "sales_plan_confirmation"` and `SALES_PLAN_CONFIRMATION_LANG = "en"` are configured directly in `leads/utils.py`.
  - If the template is not yet approved on Meta, the backend automatically falls back to WhatsApp Interactive Confirm/Reject buttons, and to plain-text fallback if needed.

---

## 4. Front Desk Inventory Readiness (`Ready` / `Not Ready`) & 24h Reminder

### Update Plan Inventory Readiness

Allows `front_desk`, `receptionist`, `super_admin`, `cmo`, and `branch_manager` to mark a plan's requested inventory items as **`ready`** or **`not_ready`** (only for active plans that have inventory items attached).

- **Endpoint:** `POST /api/v1/sales/plans/<uuid:pk>/inventory-status/` *(also accepts `PATCH`)*

#### Request Body

```json
{
  "inventory_status": "ready",
  "notes": "All brochures and standees packed at reception"
}
```
*(Allowed values for `inventory_status`: `"ready"` or `"not_ready"`. Also accepts `"status"` / `"inventory_notes"` aliases.)*

#### Response — `200 OK`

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
  "inventory_notes": "All brochures and standees packed at reception",
  "inventory_updated_by": "550e8400-e29b-41d4-a716-446655440000",
  "inventory_updated_by_name": "Neha Front Desk",
  "inventory_updated_at": "2026-12-09T14:20:00+05:30",
  "inventory_24h_reminder_sent": false,
  "inventory_items": [
    {
      "allocation_id": "a1b2c3d4-0000-4444-8888-111111111111",
      "item_id": "f1e2d3c4-0000-4444-8888-222222222222",
      "item_name": "CS Course Brochures",
      "item_category": "stationary",
      "quantity": 100,
      "allocation_status": "issued",
      "notes": ""
    }
  ]
}
```

- Automatically notifies the salesperson who created the plan (in-app + WhatsApp) with the updated status, items list, and notes.

### Automatic 24-Hour Front Desk Reminder

- Background task `send_frontdesk_inventory_24h_reminders` (`leads/tasks.py`, registered in `scheduler/apps.py` every 15 minutes).
- Triggers **24 hours after a plan is scheduled** (`created_at + 24h`) **only** when:
  1. The plan has inventory items attached,
  2. The plan is active (not `cancelled`, `rejected`, or `completed`),
  3. `inventory_status` is still `"pending"` (Front Desk has not marked `"ready"` or `"not_ready"` yet), and
  4. `inventory_24h_reminder_sent` is `false`.
- Sends an in-app notification (`action_required: true`) and WhatsApp reminder to the branch's active Front Desk users (falling back to the organization's Front Desk users) and sets `inventory_24h_reminder_sent = true`.
