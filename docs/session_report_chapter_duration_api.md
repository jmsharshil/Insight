# Faculty Session Report — Chapter Completion Duration & Delay API Documentation

## Overview

When chapters are added under a subject (`batches.Chapter`), each chapter defines a planned duration (`duration_hours`) and assigned faculties (`faculties`).
Using `SessionReport` records submitted by faculty, the API automatically calculates:

- **Session duration in hours** (`duration_hours`)
- **Planned chapter duration in hours** (`chapter_planned_duration_hours`)
- **Actual completion duration in hours** (`chapter_completion_duration_hours`) — summed across all session reports by the same faculty for the same `(batch, chapter)`
- **Completion delay in hours** (`chapter_completion_delay_hours`) — `max(0.0, chapter_completion_duration_hours - chapter_planned_duration_hours)` (always `0.0` if `planned_duration_hours == 0` or if completed within planned hours)
- **Delay flag** (`is_delayed`) — `true` when `chapter_completion_delay_hours > 0`
- **Per-chapter breakdown** (`chapter_progress`)

> **Notes:**
> - `topics_covered` and `completion_percentage` have been removed from `SessionReport`.
> - If a single session report covers multiple chapters (`N`), that session's duration is split evenly (`duration_minutes / N`) across each linked chapter so hours are not double-counted.
> - All endpoints require `Authorization: Bearer <access_token>`.

---

## Response Field Reference (Chapter Duration & Delay)

| Field | Type | Description |
|---|---|---|
| `duration_minutes` | `integer` | Duration of this session in minutes (`end_time - start_time`). |
| `duration_hours` | `float` | Duration of this session in hours (rounded to 2 decimals). |
| `chapter_ids` | `string[]` | UUIDs of chapters linked to this session report. |
| `chapter_planned_duration_hours` | `float` | Total planned duration in hours (`Chapter.duration_hours`) for the chapter(s) on this session. |
| `chapter_completion_duration_hours` | `float` | Total actual duration in hours logged across all session reports by this faculty for the chapter(s) in this batch. |
| `chapter_completion_delay_hours` | `float` | Delay in hours beyond planned duration (`max(0.0, completion - planned)`). |
| `is_delayed` | `boolean` | `true` if `chapter_completion_delay_hours > 0`, otherwise `false`. |
| `chapter_progress` | `object[]` | Per-chapter breakdown (`chapter_id`, `chapter_name`, `planned_duration_hours`, `completion_duration_hours`, `delay_hours`, `is_delayed`). |

---

## Endpoints

### 1. List Session Reports
**`GET /api/v1/faculty/sessions/`**

**Query Parameters:**
- `faculty_id` *(UUID, optional — admin/manager roles)*
- `batch_id` *(UUID, optional)*
- `subject_id` *(UUID, optional)*
- `status` *(`in_progress` | `completed`, optional)*
- `month` *(`YYYY-MM`, optional)*
- `search` *(searches `chapter_covered`, `notes`)*
- `page`, `page_size` *(pagination, default `page_size=50`, max `100`)*

**Response (`200 OK`):**
```json
{
  "success": true,
  "count": 2,
  "next": null,
  "previous": null,
  "page_size": 50,
  "data": [
    {
      "id": "f4b9c1a2-6d3e-4e8a-9f12-1a2b3c4d5e6f",
      "faculty": "98dad2dc-be2c-4850-a950-62ce660b7d0c",
      "faculty_name": "Dr. Anita Sharma",
      "batch": "d19c5c0f-5d1e-47a3-a142-cfcb8ab5a5ed",
      "batch_name": "NAR_CSEET_JUNE_27_102",
      "subject": "5de907cc-d3b8-470f-946e-df0bc09a7acb",
      "subject_name": "Company Law",
      "session_date": "2026-12-08",
      "chapter_covered": "Chapter 1: Incorporation of Companies",
      "chapter_ids": [
        "cdc68b8d-2ef3-4c0b-b64b-2436d6ea21c3"
      ],
      "status": "completed",
      "status_display": "Completed",
      "start_time": "13:00:00",
      "end_time": "16:00:00",
      "duration_minutes": 180,
      "duration_hours": 3.0,
      "chapter_planned_duration_hours": 4.0,
      "chapter_completion_duration_hours": 5.5,
      "chapter_completion_delay_hours": 1.5,
      "is_delayed": true,
      "chapter_progress": [
        {
          "chapter_id": "cdc68b8d-2ef3-4c0b-b64b-2436d6ea21c3",
          "chapter_name": "Chapter 1: Incorporation of Companies",
          "planned_duration_hours": 4.0,
          "completion_duration_hours": 5.5,
          "delay_hours": 1.5,
          "is_delayed": true
        }
      ],
      "notes": "Completed chapter with Q&A.",
      "created_at": "2026-12-08T10:35:00Z",
      "updated_at": "2026-12-08T10:35:00Z"
    }
  ]
}
```

---

### 2. Get Single Session Report
**`GET /api/v1/faculty/sessions/<session_id>/`**

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "id": "f4b9c1a2-6d3e-4e8a-9f12-1a2b3c4d5e6f",
    "faculty": "98dad2dc-be2c-4850-a950-62ce660b7d0c",
    "faculty_name": "Dr. Anita Sharma",
    "batch": "d19c5c0f-5d1e-47a3-a142-cfcb8ab5a5ed",
    "batch_name": "NAR_CSEET_JUNE_27_102",
    "subject": "5de907cc-d3b8-470f-946e-df0bc09a7acb",
    "subject_name": "Company Law",
    "session_date": "2026-12-08",
    "chapter_covered": "Chapter 1: Incorporation of Companies",
    "chapter_ids": [
      "cdc68b8d-2ef3-4c0b-b64b-2436d6ea21c3"
    ],
    "status": "completed",
    "status_display": "Completed",
    "start_time": "13:00:00",
    "end_time": "16:00:00",
    "duration_minutes": 180,
    "duration_hours": 3.0,
    "chapter_planned_duration_hours": 4.0,
    "chapter_completion_duration_hours": 5.5,
    "chapter_completion_delay_hours": 1.5,
    "is_delayed": true,
    "chapter_progress": [
      {
        "chapter_id": "cdc68b8d-2ef3-4c0b-b64b-2436d6ea21c3",
        "chapter_name": "Chapter 1: Incorporation of Companies",
        "planned_duration_hours": 4.0,
        "completion_duration_hours": 5.5,
        "delay_hours": 1.5,
        "is_delayed": true
      }
    ],
    "notes": "Completed chapter with Q&A.",
    "created_at": "2026-12-08T10:35:00Z",
    "updated_at": "2026-12-08T10:35:00Z"
  }
}
```

---

### 3. Get Sessions for a Specific Faculty
**`GET /api/v1/faculty/<faculty_id>/sessions/`**

**Query Parameters:** `batch_id`, `subject_id`, `status`, `month` (`YYYY-MM`), `search`, `page`, `page_size`

**Response (`200 OK`):** Same paginated response structure as `GET /api/v1/faculty/sessions/`.

---

### 4. Create Session Report
**`POST /api/v1/faculty/sessions/`**

**Request Body:**
```json
{
  "batch_id": "d19c5c0f-5d1e-47a3-a142-cfcb8ab5a5ed",
  "subject_id": "5de907cc-d3b8-470f-946e-df0bc09a7acb",
  "session_date": "2026-12-08",
  "chapter_ids": [
    "cdc68b8d-2ef3-4c0b-b64b-2436d6ea21c3"
  ],
  "chapter_covered": "Chapter 1: Incorporation of Companies",
  "status": "in_progress",
  "start_time": "09:00",
  "end_time": "11:30",
  "notes": "Covered first half of chapter."
}
```
*(Admin users must also pass `faculty_id`. If `chapter_ids` is omitted, the backend falls back to matching `chapter_covered` names against chapters in `subject_id`.)*

**Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Session report created.",
  "data": {
    "id": "a1b2c3d4-1111-4222-8333-444455556666",
    "faculty": "98dad2dc-be2c-4850-a950-62ce660b7d0c",
    "faculty_name": "Dr. Anita Sharma",
    "batch": "d19c5c0f-5d1e-47a3-a142-cfcb8ab5a5ed",
    "batch_name": "NAR_CSEET_JUNE_27_102",
    "subject": "5de907cc-d3b8-470f-946e-df0bc09a7acb",
    "subject_name": "Company Law",
    "session_date": "2026-12-08",
    "chapter_covered": "Chapter 1: Incorporation of Companies",
    "chapter_ids": [
      "cdc68b8d-2ef3-4c0b-b64b-2436d6ea21c3"
    ],
    "status": "in_progress",
    "status_display": "In Progress",
    "start_time": "09:00:00",
    "end_time": "11:30:00",
    "duration_minutes": 150,
    "duration_hours": 2.5,
    "chapter_planned_duration_hours": 4.0,
    "chapter_completion_duration_hours": 2.5,
    "chapter_completion_delay_hours": 0.0,
    "is_delayed": false,
    "chapter_progress": [
      {
        "chapter_id": "cdc68b8d-2ef3-4c0b-b64b-2436d6ea21c3",
        "chapter_name": "Chapter 1: Incorporation of Companies",
        "planned_duration_hours": 4.0,
        "completion_duration_hours": 2.5,
        "delay_hours": 0.0,
        "is_delayed": false
      }
    ],
    "notes": "Covered first half of chapter.",
    "created_at": "2026-12-08T06:00:00Z",
    "updated_at": "2026-12-08T06:00:00Z"
  }
}
```

---

### 5. Update Session Report
**`PATCH /api/v1/faculty/sessions/<session_id>/`** *(Allowed within 7 days of `session_date`)*

**Request Body:**
```json
{
  "chapter_ids": [
    "cdc68b8d-2ef3-4c0b-b64b-2436d6ea21c3"
  ],
  "status": "completed",
  "start_time": "13:00",
  "end_time": "14:00",
  "notes": "Updated timing."
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Session updated.",
  "data": {
    "id": "f4b9c1a2-6d3e-4e8a-9f12-1a2b3c4d5e6f",
    "faculty": "98dad2dc-be2c-4850-a950-62ce660b7d0c",
    "faculty_name": "Dr. Anita Sharma",
    "batch": "d19c5c0f-5d1e-47a3-a142-cfcb8ab5a5ed",
    "batch_name": "NAR_CSEET_JUNE_27_102",
    "subject": "5de907cc-d3b8-470f-946e-df0bc09a7acb",
    "subject_name": "Company Law",
    "session_date": "2026-12-08",
    "chapter_covered": "Chapter 1: Incorporation of Companies",
    "chapter_ids": [
      "cdc68b8d-2ef3-4c0b-b64b-2436d6ea21c3"
    ],
    "status": "completed",
    "status_display": "Completed",
    "start_time": "13:00:00",
    "end_time": "14:00:00",
    "duration_minutes": 60,
    "duration_hours": 1.0,
    "chapter_planned_duration_hours": 4.0,
    "chapter_completion_duration_hours": 3.5,
    "chapter_completion_delay_hours": 0.0,
    "is_delayed": false,
    "chapter_progress": [
      {
        "chapter_id": "cdc68b8d-2ef3-4c0b-b64b-2436d6ea21c3",
        "chapter_name": "Chapter 1: Incorporation of Companies",
        "planned_duration_hours": 4.0,
        "completion_duration_hours": 3.5,
        "delay_hours": 0.0,
        "is_delayed": false
      }
    ],
    "notes": "Updated timing.",
    "created_at": "2026-12-08T10:35:00Z",
    "updated_at": "2026-12-08T10:40:00Z"
  }
}
```

---

### 6. QR Check-out with Session Report
**`POST /api/v1/faculty/qr-checkin/`**

**Request Body:**
```json
{
  "qr_data": "EMP-2026-0001",
  "scan_type": "check_out",
  "latitude": 19.0760,
  "longitude": 72.8777,
  "session_reports": [
    {
      "batch_id": "d19c5c0f-5d1e-47a3-a142-cfcb8ab5a5ed",
      "subject_id": "5de907cc-d3b8-470f-946e-df0bc09a7acb",
      "chapter_ids": [
        "cdc68b8d-2ef3-4c0b-b64b-2436d6ea21c3"
      ],
      "status": "completed",
      "start_time": "13:00",
      "end_time": "16:00",
      "notes": "Completed chapter."
    }
  ]
}
```

**Response (`201 Created`):**
```json
{
  "success": true,
  "data": {
    "faculty_name": "Dr. Anita Sharma",
    "employee_id": "EMP-2026-0001",
    "scan_time": "2026-12-08T10:35:00Z",
    "scan_type": "check_out",
    "is_late": false,
    "late_minutes": 0
  },
  "message": "Check-out recorded."
}
```

---

### 7. Multi-Chapter Session Example
If a single 4-hour session covers two chapters — **Chapter 1** (`duration_hours: 4`) and **Chapter 2** (`duration_hours: 3`), and Chapter 2 also had an earlier 2-hour session:
- Chapter 1 gets `2.0h` (planned `4.0h`) → `delay_hours: 0.0`
- Chapter 2 gets `2.0h + 2.0h = 4.0h` (planned `3.0h`) → `delay_hours: 1.0`

```json
{
  "duration_minutes": 240,
  "duration_hours": 4.0,
  "chapter_planned_duration_hours": 7.0,
  "chapter_completion_duration_hours": 6.0,
  "chapter_completion_delay_hours": 1.0,
  "is_delayed": true,
  "chapter_progress": [
    {
      "chapter_id": "ch-1-uuid",
      "chapter_name": "Chapter 1",
      "planned_duration_hours": 4.0,
      "completion_duration_hours": 2.0,
      "delay_hours": 0.0,
      "is_delayed": false
    },
    {
      "chapter_id": "ch-2-uuid",
      "chapter_name": "Chapter 2",
      "planned_duration_hours": 3.0,
      "completion_duration_hours": 4.0,
      "delay_hours": 1.0,
      "is_delayed": true
    }
  ]
}
```
