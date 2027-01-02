# Topper Students API Documentation

> **Base URL:** `/api/v1/`  
> **Auth Header:** `Authorization: Bearer <access_token>`  
> **Content-Type:** `application/json`

---

## 1. Overview & Data Model

Students can be tagged as **Topper** using a single boolean flag on the `Student` model (`students/models.py`):

| Field | Type | Default | Indexed | Description |
| :--- | :--- | :--- | :--- | :--- |
| `is_topper` | `BooleanField` | `False` | `True` | Marks whether the student is tagged as a topper. |

- **Migration:** `students/migrations/0009_student_is_topper.py`
- **Admin Panel:** Exposed in `list_display` and `list_filter` on `StudentAdmin` and `StudentProfileAdmin` (`students/admin.py`).
- **Serializers:** `is_topper` is included on `StudentListSerializer`, `StudentDetailSerializer`, `StudentSelfProfileSerializer`, `PublishedResultSerializer`, `TopperStudentResultSerializer`, and attendance student/history/register responses.

### Role & Permission Rules
- **Marking / Unmarking a topper (`POST`/`PATCH /api/v1/students/<student_id>/topper/` and `PATCH /api/v1/students/<student_id>/`):**
  - Allowed for any authorized staff/admin role with access to the `students` module (enforced by `RBACMiddleware` in `auth_user/permissions.py`).
  - Explicitly blocked with `403 Forbidden` for `student` and `parents` roles.
- **Viewing topper lists, attendance, and results:**
  - Endpoints live under their respective module prefixes (`/api/v1/students/toppers/...`, `/api/v1/attendance/toppers/...`, `/api/v1/results/toppers/...`, `/api/v1/exams/<exam_id>/results/toppers/`) so existing RBAC module permissions (`students`, `attendance`, `results`, `exams`) and organization/branch/role scoping apply automatically.

---

## 2. Endpoint Index

### Students & Topper Tagging
| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` / `PATCH` | `/api/v1/students/<student_id>/topper/` | Mark, unmark, or toggle a student's `is_topper` flag |
| `PATCH` | `/api/v1/students/<student_id>/` | Update student profile (accepts `is_topper`) |
| `GET` | `/api/v1/students/?is_topper=true` | Filter existing student list by topper flag (`true` / `false`) |
| `GET` | `/api/v1/students/toppers/` | Paginated flat list of topper students |
| `GET` | `/api/v1/students/toppers/batch-wise/` | Topper students grouped batch-wise |

### Toppers Attendance
| Method | Endpoint | Mirrors |
| :--- | :--- | :--- |
| `GET` | `/api/v1/attendance/toppers/batch-wise/` | `/api/v1/attendance/batch-wise/` |
| `GET` | `/api/v1/attendance/toppers/students/` | `/api/v1/attendance/students/` |
| `GET` | `/api/v1/attendance/toppers/batches/register/` | `/api/v1/attendance/batches/register/` |
| `GET` | `/api/v1/attendance/toppers/batches/<batch_id>/register/` | `/api/v1/attendance/batches/<batch_id>/register/` |
| `GET` | `/api/v1/attendance/toppers/history/` | `/api/v1/attendance/history/` |

*(All mirrored existing attendance endpoints above also support `?is_topper=true` / `?is_topper=false`.)*

### Toppers Results
| Method | Endpoint | Mirrors |
| :--- | :--- | :--- |
| `GET` | `/api/v1/results/toppers/batch-wise/` | `/api/v1/results/batch-wise/` |
| `GET` | `/api/v1/results/toppers/subject-wise/` | `/api/v1/results/subject-wise/` |
| `GET` | `/api/v1/results/toppers/students/` | Paginated per-student published exam results for toppers |
| `GET` | `/api/v1/results/toppers/summary/` | `/api/v1/results/summary/` |
| `GET` | `/api/v1/results/toppers/analytics/` | `/api/v1/results/analytics/` |
| `GET` | `/api/v1/results/toppers/export/` | `/api/v1/results/export/` |
| `GET` | `/api/v1/exams/<exam_id>/results/toppers/` | `/api/v1/exams/<exam_id>/results/` |

*(All mirrored existing results endpoints above also support `?is_topper=true` / `?is_topper=false`.)*

---

## 3. Student Topper Tagging & List APIs

### 3.1 Mark / Unmark / Toggle Topper
`POST /api/v1/students/<student_id>/topper/`  
`PATCH /api/v1/students/<student_id>/topper/`

**Request Body:**
```json
{
  "is_topper": true
}
```
- Pass `{"is_topper": true}` to mark the student as a topper.
- Pass `{"is_topper": false}` to remove the student from the topper list.
- Pass `{}` (omit `is_topper`) to toggle the current value (`True ↔ False`).

**Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Student marked as topper.",
  "data": {
    "student_id": "550e8400-e29b-41d4-a716-446655440000",
    "admission_number": "IIPS_INC_STD_001",
    "full_name": "Aarav Patel",
    "is_topper": true
  }
}
```

**Error Responses:**
- `403 Forbidden`: When requested by `student` or `parents` role.
- `404 Not Found`: When `student_id` does not exist within scope.

---

### 3.2 Update Topper Flag via Student Profile Patch
`PATCH /api/v1/students/<student_id>/`

```json
{
  "is_topper": true
}
```
Returns the full `StudentDetailSerializer` payload with `"is_topper": true`.

---

### 3.3 Flat Topper Students List
`GET /api/v1/students/toppers/`

**Query Parameters:**
| Param | Description |
| :--- | :--- |
| `batch` or `batch_id` | Filter by batch UUID (matches primary `batch` and dual-batch `BatchStudent` enrollments) |
| `batch_name` | Filter by batch name |
| `branch` or `branch_id` | Filter by branch UUID |
| `course` | Filter by course code (`cseet`, `cs_executive`, `cs_professional`) |
| `status` | Filter by student status (`active`, `inactive`, `transferred`, `alumni`, `suspended`) |
| `search` | Search by `first_name`, `surname`, `admission_number`, `email`, `phone_student` |
| `ordering` | Sort by any `Student` field |
| `page`, `page_size` | Standard pagination (default `50`, max `100`) |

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
      "id": "550e8400-e29b-41d4-a716-446655440000",
      "admission_number": "IIPS_INC_STD_001",
      "full_name": "Aarav Patel",
      "email": "aarav@example.com",
      "phone_student": "9876543210",
      "course": "cseet",
      "group_module": "full",
      "batch_attempt": "june",
      "branch": "...",
      "branch_name": "Ahmedabad Main",
      "batch_name": "Batch Alpha",
      "enrolled_batches": [...],
      "status": "active",
      "status_display": "Active",
      "is_topper": true,
      "enrolled_at": "2026-01-10T10:00:00Z",
      "photo_url": null,
      "qr_image_url": null
    }
  ]
}
```

---

### 3.4 Batch-Wise Topper Students List
`GET /api/v1/students/toppers/batch-wise/`

Groups topper students by batch (including dual-batch enrollments via `BatchStudent`).

**Query Parameters:**
| Param | Description |
| :--- | :--- |
| `branch_id` or `branch` | Filter batches and toppers by branch UUID |
| `batch_id` or `batch` | Filter to a specific batch UUID |
| `course_id` | Filter batches by `Course` UUID |
| `course` | Filter toppers by course code |
| `status` | Filter toppers by student status |
| `is_active` | Filter batches by active status (`true` / `false`) |
| `search` | Search toppers by name, admission number, email, or phone |
| `include_empty` | Pass `true` to include batches with `topper_count: 0` (default `false`) |

**Response (`200 OK`):**
```json
{
  "success": true,
  "count": 1,
  "total_toppers": 1,
  "data": [
    {
      "batch_id": "11111111-1111-1111-1111-111111111111",
      "batch_name": "Batch Alpha",
      "batch_code": "TOP-ALPHA",
      "course_id": "22222222-2222-2222-2222-222222222222",
      "course_name": "Company Secretary",
      "branch_id": "33333333-3333-3333-3333-333333333333",
      "branch_name": "Ahmedabad Main",
      "group_module": "both",
      "batch_attempt": "june",
      "attempt_year": 2026,
      "start_date": "2026-01-01",
      "end_date": "2026-12-31",
      "is_active": true,
      "topper_count": 1,
      "students": [
        {
          "id": "550e8400-e29b-41d4-a716-446655440000",
          "admission_number": "IIPS_INC_STD_001",
          "full_name": "Aarav Patel",
          "is_topper": true
        }
      ]
    }
  ]
}
```
*(If any topper students have no batch assigned and `batch_id` is not filtered, an `unassigned_toppers` array is also included.)*

---

## 4. Toppers Attendance APIs

All topper attendance endpoints strictly include students where `is_topper = True`.

### 4.1 Batch-Wise Topper Attendance Summary
`GET /api/v1/attendance/toppers/batch-wise/`

**Query Parameters:**
- `date` (`YYYY-MM-DD`) — single day (defaults to today if no date range is provided)
- `date_from`, `date_to` (`YYYY-MM-DD`) — date range
- `branch_id` / `branch` — branch UUID
- `batch_id` / `batch` — batch UUID
- `faculty` — faculty profile UUID
- `include_empty` (`true` / `false`) — default `false` (only batches with toppers or topper attendance records)

**Response (`200 OK`):**
```json
{
  "success": true,
  "count": 1,
  "date": "2026-06-15",
  "data": [
    {
      "batch_id": "11111111-1111-1111-1111-111111111111",
      "batch_name": "Batch Alpha",
      "batch_code": "TOP-ALPHA",
      "total_students": 1,
      "present_count": 1,
      "absent_count": 0,
      "attendance_percentage": 100.0,
      "daily_attendance": [
        {
          "date": "2026-06-15",
          "present_count": 1,
          "absent_count": 0,
          "attendance_percentage": 100.0,
          "total_count": 1
        }
      ]
    }
  ]
}
```

---

### 4.2 Student-Wise Topper Attendance Summary
`GET /api/v1/attendance/toppers/students/`

**Query Parameters:**
- `batch_id` / `batch`, `branch_id` / `branch`, `course_id`, `student_id`, `enrollment_no`
- `date_from`, `date_to` (`YYYY-MM-DD`)
- `attendance_percentage_min`, `attendance_percentage_max`
- `late_entries=true`, `active_violations=true`, `status`, `search`, `page`, `page_size`

**Response (`200 OK`):**
```json
{
  "success": true,
  "count": 1,
  "page_size": 50,
  "data": [
    {
      "id": "550e8400-e29b-41d4-a716-446655440000",
      "student_profile": {
        "id": "550e8400-e29b-41d4-a716-446655440000",
        "name": "Aarav Patel",
        "roll_number": "01",
        "admission_number": "IIPS_INC_STD_001",
        "photo": null,
        "branch_name": "Ahmedabad Main",
        "batch_name": "Batch Alpha",
        "branch_id": "33333333-3333-3333-3333-333333333333",
        "batch_id": "11111111-1111-1111-1111-111111111111",
        "is_topper": true
      },
      "attendance_percentage": 100.0,
      "present_count": 1,
      "absent_count": 0,
      "late_count": 0,
      "last_attendance_date": "2026-06-15"
    }
  ]
}
```

---

### 4.3 Topper Batch Attendance Register (Monthly Matrix)
`GET /api/v1/attendance/toppers/batches/register/`  
`GET /api/v1/attendance/toppers/batches/<batch_id>/register/`

**Query Parameters:**
- `month` (`YYYY-MM`, defaults to current month)
- `batch_id` / `batch`, `branch_id` / `branch`

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "month": "2026-06",
    "dates": ["2026-06-01", "..."],
    "register": [
      {
        "student_id": "550e8400-e29b-41d4-a716-446655440000",
        "student_name": "Aarav Patel",
        "roll_number": "01",
        "branch_name": "Ahmedabad Main",
        "batch_name": "Batch Alpha",
        "is_topper": true,
        "attendance": {
          "2026-06-15": {
            "timetable_slot_id": null,
            "slot_code": null,
            "status": "present",
            "checked_in_at": null,
            "checked_out_at": null
          }
        }
      }
    ]
  }
}
```

---

### 4.4 Topper Attendance History
`GET /api/v1/attendance/toppers/history/`

**Query Parameters:**
- `student_id`, `branch_id`, `batch_id`, `faculty_id`
- `date_from`, `date_to`, `attendance_status`, `session`, `subject`, `page`, `page_size`

**Response (`200 OK`):**
```json
{
  "success": true,
  "count": 1,
  "page_size": 50,
  "data": [
    {
      "student_id": "550e8400-e29b-41d4-a716-446655440000",
      "student_name": "Aarav Patel",
      "admission_number": "IIPS_INC_STD_001",
      "batch_id": "11111111-1111-1111-1111-111111111111",
      "batch_name": "Batch Alpha",
      "is_topper": true,
      "date": "2026-06-15",
      "check_in_time": null,
      "check_out_time": null,
      "status": "present",
      "late_status": "normal",
      "session": "General",
      "subject": "General / Other",
      "scanner_device": "N/A"
    }
  ]
}
```

---

## 5. Toppers Results APIs

All topper results endpoints aggregate or return `PublishedResult` records strictly for students with `is_topper = True`.

**Common Filter Parameters** (supported across all topper results endpoints):
- `branch_id` / `branch`, `batch_id` / `batch`, `subject_id` / `subject`, `faculty_id` / `faculty`, `exam_id` / `exam`, `student_id`
- `exam_mode` / `mode`, `exam_type` / `type`, `status` / `exam_status`
- `scheduled_date` / `date`, `date_from` / `start_date`, `date_to` / `end_date`
- `search` (matches exam title, subject name, student name, or admission number)

---

### 5.1 Batch-Wise Topper Results
`GET /api/v1/results/toppers/batch-wise/`

**Response (`200 OK`):**
```json
{
  "success": true,
  "count": 1,
  "data": [
    {
      "batch_id": "11111111-1111-1111-1111-111111111111",
      "batch_name": "Batch Alpha",
      "total_students": 1,
      "appeared_students": 1,
      "passed_students": 1,
      "pass_percentage": 100.0,
      "average_marks": 92.0,
      "highest_marks": 92.0,
      "lowest_marks": 92.0,
      "percentage_comparison": {
        "present_percentage": 100.0,
        "highest_marks_percentage": 92.0,
        "lowest_marks_percentage": 92.0,
        "average_marks_percentage": 92.0,
        "pass_40_plus_percentage": 0.0,
        "aggregate_50_plus_percentage": 0.0,
        "exempt_60_plus_percentage": 100.0
      }
    }
  ]
}
```

---

### 5.2 Subject-Wise Topper Results
`GET /api/v1/results/toppers/subject-wise/`

Returns subject-level aggregated metrics (`subject_id`, `subject_name`, `total_students`, `appeared_students`, `passed_students`, `pass_percentage`, `average_marks`, `highest_marks`, `lowest_marks`, `percentage_comparison`) for toppers only.

---

### 5.3 Student-Wise Topper Exam Results List
`GET /api/v1/results/toppers/students/`

Paginated list of individual published exam results for topper students. Also supports `is_pass=true|false`, `page`, and `page_size`.

**Response (`200 OK`):**
```json
{
  "success": true,
  "count": 1,
  "next": null,
  "previous": null,
  "page_size": 50,
  "percentage_comparison": {
    "present_percentage": 100.0,
    "highest_marks_percentage": 92.0,
    "lowest_marks_percentage": 92.0,
    "average_marks_percentage": 92.0,
    "pass_40_plus_percentage": 0.0,
    "aggregate_50_plus_percentage": 0.0,
    "exempt_60_plus_percentage": 100.0
  },
  "data": [
    {
      "id": "99999999-9999-9999-9999-999999999999",
      "exam": "88888888-8888-8888-8888-888888888888",
      "student": "550e8400-e29b-41d4-a716-446655440000",
      "student_name": "Aarav Patel",
      "roll_number": "01",
      "admission_number": "IIPS_INC_STD_001",
      "is_topper": true,
      "exam_title": "Company Law Mock Test",
      "exam_type": "unit_test",
      "exam_mode": "offline",
      "scheduled_date": "2026-06-15",
      "subject_id": "77777777-7777-7777-7777-777777777777",
      "subject_name": "Company Law",
      "batch_id": "11111111-1111-1111-1111-111111111111",
      "batch_name": "Batch Alpha",
      "branch_id": "33333333-3333-3333-3333-333333333333",
      "branch_name": "Ahmedabad Main",
      "marks_obtained": "92.00",
      "total_marks": 100,
      "percentage": 92.0,
      "percentile": 100.0,
      "grade_status": "exempt",
      "is_pass": true,
      "rank": 1,
      "published_at": "2026-06-15T12:00:00Z"
    }
  ]
}
```

---

### 5.4 Topper Results Summary & Analytics
`GET /api/v1/results/toppers/summary/`  
`GET /api/v1/results/toppers/analytics/`

Returns the same overall summary (`overall`, `top_subjects`, `top_faculty`, `top_batches`, `delay_stats`, `total_published_results`) scoped strictly to topper students.

---

### 5.5 Exam-Specific Topper Results
`GET /api/v1/exams/<exam_id>/results/toppers/`  
*(Also available via `GET /api/v1/exams/<exam_id>/results/?is_topper=true`)*

Returns published results for that exam filtered to topper students, including topper-scoped `exam_attendance_percentage` and `percentage_comparison`.

---

### 5.6 Export Topper Results (CSV / Excel)
`GET /api/v1/results/toppers/export/`  
*(Also available via `GET /api/v1/results/export/?is_topper=true`)*

Mirrors `/api/v1/results/export/` scoped strictly to `is_topper = True` students. Allowed for `super_admin`, `admin_senior_executive`, `branch_manager`, `head_coordinator`, and `cmo`.

**Supported `type` Query Parameter:**
| `type` value | Format | Description |
| :--- | :--- | :--- |
| `students` *(default when `exam_id` is omitted)* | `.csv` | Detailed per-student published exam results for toppers (`Student Name`, `Admission Number`, `Roll Number`, `Is Topper`, `Batch Name`, `Branch Name`, `Subject Name`, `Exam Title`, `Scheduled Date`, `Marks Obtained`, `Total Marks`, `Percentage`, `Rank`, `Is Pass`, `Published At`) |
| `exam` *(requires `exam_id=<uuid>`; default when `exam_id` is provided)* | `.xlsx` | Per-exam topper results Excel workbook |
| `batch-wise` | `.csv` | Batch-wise aggregated topper results |
| `subject-wise` | `.csv` | Subject-wise aggregated topper results |
| `faculty-wise` | `.csv` | Faculty-wise aggregated topper results |
| `summary` / `analytics` | `.csv` | Overall topper summary + top subjects |

Supports all common results filters (`branch_id`, `batch_id`, `subject_id`, `faculty_id`, `exam_id`, `student_id`, `exam_mode`, `exam_type`, `status`, `scheduled_date`, `date_from`, `date_to`, `is_pass`, `search`).

**Examples:**
- `GET /api/v1/results/toppers/export/` — downloads `topper_results_students_YYYYMMDD.csv`
- `GET /api/v1/results/toppers/export/?type=batch-wise&branch_id=<uuid>` — downloads `topper_results_batch-wise_YYYYMMDD.csv`
- `GET /api/v1/results/toppers/export/?type=exam&exam_id=<uuid>` — downloads `topper_results_exam_YYYYMMDD.xlsx`

---

## 6. Setup & Verification

### Apply Migration
```powershell
python manage.py migrate students
```

### Run Automated Tests
```powershell
python manage.py test students.tests.StudentTopperTagTest --verbosity=2
```
