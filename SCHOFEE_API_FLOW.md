# SchoFee Education Loan Integration — Full API Flow

> **Base URL:** `/api/v1/finance/`  
> **Identifier (`<pk>`):** Accepts our internal finance application ID (e.g., `14`), admission ID, or SchoFee `loanApplicationId`.

---

## End-to-End Flow

```mermaid
flowchart TD
    S0["0. Catalogs<br/>GET /courses/ & GET /banks/"] --> S1["1. Submit Admission (Finance)<br/>POST /api/v1/admissions/"]
    S1 --> S2["2. Create Student & Upload KYC<br/>POST /api/v1/finance/students/"]
    S2 --> S3["3. Create Loan Application<br/>POST /api/v1/finance/loans/"]
    S3 --> S4["4. Details, Consents & Required Actions<br/>GET .../consents/ & GET .../required-actions/"]
    S4 --> S5["5. Participant OTP Send & Verify<br/>POST .../participants/{id}/otp/send/ & verify/<br/>(Status: OTP_VERIFIED — No Enrollment)"]
    S5 --> S6["6. Credit Report & Bureau OTP<br/>POST .../credit-report/ → resend/ → verify/"]
    S6 --> S7["7. Bank Statements & Banking Report<br/>POST .../bank-statements/ → validate/ → banking-report/"]
    S7 --> S8["8. Reports, Loan 360 & CAM Check<br/>GET .../reports/ & loan360/ & camready/"]
    S8 --> S9["9. Offer Evaluation & Offers<br/>POST .../offer-evaluations/ → GET .../offers/"]
    S9 --> S10["10. Processing Fee Payment Link<br/>POST .../nbfc/{nbfcId}/payprocessingfee/"]
    S10 --> S11["11. Submit Offer & Poll Status<br/>POST .../submit/ → GET .../submissions/{id}/<br/>(Auto-Enrolls Student on SUBMITTED)"]
```

### Flow Summary
1. **Catalogs** → Fetch supported Courses & Banks.
2. **Admission** → Submit admission form with `"payment_type": "finance"`.
3. **Student Onboarding** → Upload KYC docs & create Student in SchoFee.
4. **Loan Creation** → Create Loan Application for that Student *(reusable for multiple loans per student)*.
5. **Consents & Required Actions** → Show consents to user & check which participants need OTP verification.
6. **Participant OTP** → Send & verify OTP for Applicant (and Co-Applicant if present) *(Status becomes `OTP_VERIFIED` — no enrollment yet)*.
7. **Credit Report** → Request credit report (automatically sends Bureau OTP) → optional Resend → Verify Bureau OTP.
8. **Bank Statements & Banking Report** → Upload → Validate → Request Banking Report *(optional Delete / Reupload)*.
9. **Reports, Loan 360 & CAM Check** → View PDF report links, Loan 360 overview/credit score, and verify `isProceedForCamReport: true`.
10. **Offer Evaluation & Offers** → Trigger evaluation → Fetch eligible NBFC offers.
11. **Processing Fee** → Generate Razorpay payment link for selected NBFC.
12. **Final Submission & Auto-Enrollment** → Submit offer → Poll submission status → **Auto-enrolls student when `status == "SUBMITTED"`**.
13. **Webhooks** → SchoFee pushes async status updates (`credit-report`, `banking-report`, `cam`, `payment`).

---

## Quick Endpoint Reference

| Step | Method | Endpoint | SchoFee API Hit |
| :--- | :--- | :--- | :--- |
| 0.1 | `GET` | `/api/v1/finance/courses/` | `GET /v1/courses` |
| 0.2 | `GET` | `/api/v1/finance/banks/` | `GET /v1/banks` |
| 1 | `POST` | `/api/v1/admissions/` | *(Internal admission creation)* |
| 2 | `POST` | `/api/v1/finance/students/` | `POST /v1/students/documents`, `POST /v1/students` |
| 3 | `POST` | `/api/v1/finance/loans/` | `POST /v1/loan-applications`, `GET /v1/loan-applications/{id}`, `GET .../required-actions` |
| 4.1 | `GET` | `/api/v1/finance/applications/<pk>/` | `GET /v1/loan-applications/{loanApplicationId}` |
| 4.2 | `GET` | `/api/v1/finance/applications/<pk>/consents/` | `GET /v1/loan-applications/{loanApplicationId}` |
| 4.3 | `GET` | `/api/v1/finance/applications/<pk>/required-actions/` | `GET /v1/loan-applications/{loanApplicationId}/required-actions` |
| 5.1 | `POST` | `/api/v1/finance/applications/<pk>/participants/<participant_id>/otp/send/` | `POST /v1/loan-applications/{loanApplicationId}/participants/{participantId}/otp-requests` |
| 5.2 | `POST` | `/api/v1/finance/applications/<pk>/participants/<participant_id>/otp/verify/` | `POST /v1/loan-applications/{loanApplicationId}/participants/{participantId}/otp-verifications` |
| 6.1 | `POST` | `/api/v1/finance/applications/<pk>/credit-report/` | `POST /v1/students/{studentId}/credit-report-requests` |
| 6.2 | `POST` | `/api/v1/finance/applications/<pk>/credit-report/otp/resend/` | `POST /v1/students/{studentId}/credit-otp-resends` |
| 6.3 | `POST` | `/api/v1/finance/applications/<pk>/credit-report/otp/verify/` | `POST /v1/students/{studentId}/credit-otp-verifications` |
| 7.1 | `POST` | `/api/v1/finance/applications/<pk>/bank-statements/` | `POST /v1/students/{studentId}/bank-statements` |
| 7.2 | `POST` | `/api/v1/finance/applications/<pk>/bank-statements/validate/` | `POST /v1/students/{studentId}/bank-statements/validations` |
| 7.3 | `POST` | `/api/v1/finance/applications/<pk>/banking-report/` | `POST /v1/students/{studentId}/banking-report-requests` |
| 7.4 | `POST` | `/api/v1/finance/applications/<pk>/bank-statements/<document_id>/delete/` | `POST /v1/students/{studentId}/bank-statements/{documentId}/delete` |
| 7.5 | `POST` | `/api/v1/finance/applications/<pk>/bank-statements/<document_id>/reupload/` | `POST /v1/students/{studentId}/bank-statements/{documentId}/reupload` |
| 8.1 | `GET` | `/api/v1/finance/applications/<pk>/reports/` | `GET /v1/students/{studentId}/reports` |
| 8.2 | `GET` | `/api/v1/finance/applications/<pk>/loan360/` | `GET /v1/loan-applications/{loanApplicationId}/loan360detail` |
| 8.3 | `GET` | `/api/v1/finance/applications/<pk>/camready/` | `GET /v1/loan-applications/{loanApplicationId}/{studentId}/camreadycheck` |
| 9.1 | `POST` | `/api/v1/finance/applications/<pk>/offer-evaluations/` | `POST /v1/loan-applications/{loanApplicationId}/offer-evaluations` |
| 9.2 | `GET` | `/api/v1/finance/applications/<pk>/offers/` | `GET /v1/loan-applications/{loanApplicationId}/offers` |
| 10 | `POST` | `/api/v1/finance/applications/<pk>/nbfc/<nbfc_id>/payprocessingfee/` | `POST /v1/loan-applications/{loanApplicationId}/{nbfcId}/payprocessingfees` |
| 11.1 | `POST` | `/api/v1/finance/applications/<pk>/submit/` | `POST /v1/loan-applications/{loanApplicationId}/submissions` |
| 11.2 | `GET` | `/api/v1/finance/applications/<pk>/submissions/<submission_id>/` | `GET /v1/loan-applications/{loanApplicationId}/submissions/{submissionId}` |
| 12 | `POST` | `/api/v1/finance/webhooks/schofee/` | *(Called by SchoFee)* |

---

## Detailed APIs & Responses

### Step 0: Catalogs

#### 0.1 Get Courses
* **API:** `GET /api/v1/finance/courses/`
* **SchoFee API:** `GET /v1/courses` *(if not cached locally)*
* **Response (`200 OK`):**
```json
{
  "success": true,
  "data": [
    {
      "id": 1,
      "schofee_course_id": "08df17d1-fa7c-4b78-8402-c0cd81634bb5",
      "schofee_course_name": "CSEET",
      "schofee_course_code": "CSEET01",
      "schofee_course_fees": "25000.00",
      "max_emi_months": 12,
      "local_course_slug": "cseet",
      "is_active": true
    }
  ]
}
```

#### 0.2 Get Supported Banks
* **API:** `GET /api/v1/finance/banks/`
* **SchoFee API:** `GET /v1/banks`
* **Response (`200 OK`):**
```json
{
  "success": true,
  "data": [
    { "institutionID": 1, "displayName": "HDFC Bank" },
    { "institutionID": 2, "displayName": "State Bank of India" }
  ]
}
```

---

### Step 1: Submit Admission Form (Finance)
* **API:** `POST /api/v1/admissions/`
* **Request (`application/json`):**
```json
{
  "first_name": "Ayushi",
  "surname": "Kerai",
  "email": "ayushi@example.com",
  "phone_student": "7490021566",
  "dob": "2002-08-15",
  "gender": "female",
  "city": "Ahmedabad",
  "state": "Gujarat",
  "pincode": "380001",
  "course": "cseet",
  "payment_type": "finance"
}
```
* **Response (`201 Created`):** Returns `"admission_id": "IIPS-000014"` (numeric ID `14`).

---

### Step 2: Create Student & Upload KYC Documents
* **API:** `POST /api/v1/finance/students/`
* **SchoFee APIs:** `POST /v1/students/documents` → `POST /v1/students`
* **Request (`multipart/form-data`):**
  * `admission_id`: `14` (or `IIPS-000014`)
  * `include_co_applicant`: `true` or `false`
  * Files: `file_student_aadhaar`, `file_applicant_pan`, `file_applicant_aadhaar` *(and optional `file_student_photo`, `file_applicant_photo`, `file_co_applicant_pan`, `file_co_applicant_aadhaar`, `file_co_applicant_photo`)*
  * Optional override fields: `student_pan`, `aadhaar`, `applicant_info`, `co_applicant_info`
* **Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Student created successfully in SchoFee.",
  "data": {
    "id": 14,
    "admission_id": 14,
    "admission_code": "IIPS-000014",
    "admission_name": "Ayushi Kerai",
    "external_student_ref": "INSIGHT-STU-14",
    "status": "STUDENT_CREATED",
    "schofee_student_id": "08df4f89-5bd8-48d6-8c6f-15ce33fc4ded",
    "participants": [
      {
        "id": 11,
        "schofee_participant_id": "08df4f89-5bda-4590-8fd8-2cbcc113f292",
        "role": "APPLICANT",
        "participant_user_type": 13,
        "full_name": "Ayushi Kerai",
        "mobile_number": "7490021566",
        "is_verified": false,
        "verified_at": null
      }
    ],
    "created_at": "2026-12-01 14:15:59",
    "updated_at": "2026-12-01 14:16:01"
  }
}
```

---

### Step 3: Create Loan Application
*(Can be called multiple times for the same `schofee_student_id` for different courses or terms.)*
* **API:** `POST /api/v1/finance/loans/`
* **SchoFee APIs:** `POST /v1/loan-applications` → `GET /v1/loan-applications/{loanApplicationId}` → `GET /v1/loan-applications/{loanApplicationId}/required-actions`
* **Request (`application/json`):**
```json
{
  "admission_id": 14,
  "schofee_student_id": "08df4f89-5bd8-48d6-8c6f-15ce33fc4ded",
  "number_of_emis": 12,
  "number_of_advance_emi": 0,
  "downpayment_amount": "0.00",
  "discount_amount": "1000.00"
}
```
* **Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Loan application created successfully in SchoFee.",
  "data": {
    "id": 14,
    "admission_id": 14,
    "admission_code": "IIPS-000014",
    "admission_name": "Ayushi Kerai",
    "status": "OTP_PENDING",
    "schofee_student_id": "08df4f89-5bd8-48d6-8c6f-15ce33fc4ded",
    "schofee_loan_app_id": "08df4f89-8f40-4c99-8e73-3ec4cd0f58e7",
    "number_of_emis": 12,
    "number_of_advance_emi": 0,
    "downpayment_amount": "0.00",
    "discount_amount": "1000.00",
    "estimated_emi_amount": "2083.33",
    "loan_application_code": "COLA261202",
    "schofee_status": "PENDING",
    "loan_structure": {
      "courseID": "08df17d1-fa7c-4b78-8402-c0cd81634bb5",
      "course": "CSEET",
      "agreedFee": 25000,
      "downPayment": 0,
      "emiPlanInMonths": 12,
      "emiAmount": 2083.33
    },
    "consent": {
      "consentedAt": null,
      "items": [
        {
          "line": "I explicitly agree to Terms and Conditions and Privacy Policy of Credorbit Technologies Private Limited (Brand Name “Schofee”).",
          "status": false
        }
      ]
    },
    "consents": [
      {
        "line": "I explicitly agree to Terms and Conditions and Privacy Policy of Credorbit Technologies Private Limited (Brand Name “Schofee”).",
        "status": false
      }
    ],
    "participants": [
      {
        "id": 11,
        "schofee_participant_id": "08df4f89-5bda-4590-8fd8-2cbcc113f292",
        "role": "APPLICANT",
        "participant_user_type": 13,
        "full_name": "Ayushi Kerai",
        "mobile_number": "7490021566",
        "is_verified": false,
        "verified_at": null
      }
    ]
  }
}
```

---

### Step 4: Read Loan Details, Consents & Required Actions

#### 4.1 Get Detailed Loan Application
* **API:** `GET /api/v1/finance/applications/<pk>/`
* **SchoFee API:** `GET /v1/loan-applications/{loanApplicationId}`
* **Response (`200 OK`):** Returns the full application object from Step 3 plus `schofee_details` (including `studentInfo`, `creditScore`, `abb`, `loanStructure`, `consent`, `applicants`, `coApplicants`, `bankDetails`, `status`).

#### 4.2 Get Consents Only (For UI Consent Screen)
* **API:** `GET /api/v1/finance/applications/<pk>/consents/`
* **SchoFee API:** `GET /v1/loan-applications/{loanApplicationId}`
* **Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "loan_application_id": "08df4f89-8f40-4c99-8e73-3ec4cd0f58e7",
    "loan_application_code": "COLA261202",
    "consented_at": null,
    "consents": [
      {
        "line": "I explicitly agree to Terms and Conditions and Privacy Policy of Credorbit Technologies Private Limited (Brand Name “Schofee”).",
        "status": false
      }
    ],
    "consent": {
      "consentedAt": null,
      "items": [
        {
          "line": "I explicitly agree to Terms and Conditions and Privacy Policy of Credorbit Technologies Private Limited (Brand Name “Schofee”).",
          "status": false
        }
      ]
    }
  }
}
```

#### 4.3 Get Required Actions (Before Sending OTP)
* **API:** `GET /api/v1/finance/applications/<pk>/required-actions/`
* **SchoFee API:** `GET /v1/loan-applications/{loanApplicationId}/required-actions`
* **Response (`200 OK` — Pending):**
```json
{
  "success": true,
  "data": {
    "loan_application_id": "08df4f89-8f40-4c99-8e73-3ec4cd0f58e7",
    "items": [
      {
        "type": "PARTICIPANT_VERIFICATION",
        "status": "PENDING",
        "participantId": "08df4f89-5bda-4590-8fd8-2cbcc113f292",
        "participantUserType": 13
      }
    ],
    "has_pending_actions": true,
    "message": "Request completed."
  }
}
```
* **Response (`200 OK` — All Verified):** `"items": []`, `"has_pending_actions": false`, `"message": "No required actions."`  
*(Participant types: `13` = Applicant, `5` = Co-Applicant.)*

---

### Step 5: Participant Verification OTP
*(Repeat for each pending `participantId` from Step 4.3. Does **not** auto-enroll the student.)*

#### 5.1 Send Participant OTP
* **API:** `POST /api/v1/finance/applications/<pk>/participants/<participant_id>/otp/send/`
* **SchoFee API:** `POST /v1/loan-applications/{loanApplicationId}/participants/{participantId}/otp-requests`
* **Request:** Empty body.
* **Response (`200 OK`):**
```json
{
  "success": true,
  "message": "OTP sent successfully to participant.",
  "data": {
    "verification_id": "019349e7-e4be-74a1-b847-e17f53cb099f",
    "status": "SENT"
  }
}
```

#### 5.2 Verify Participant OTP
* **API:** `POST /api/v1/finance/applications/<pk>/participants/<participant_id>/otp/verify/`
* **SchoFee API:** `POST /v1/loan-applications/{loanApplicationId}/participants/{participantId}/otp-verifications`
* **Request (`application/json`):**
```json
{
  "otp": "1234",
  "verification_id": "019349e7-e4be-74a1-b847-e17f53cb099f"
}
```
*(`verification_id` is optional — defaults to the last saved value.)*
* **Response (`200 OK`):**
```json
{
  "success": true,
  "message": "OTP verified successfully.",
  "data": {
    "verified": true,
    "required_actions_remaining": 0,
    "application_status": "OTP_VERIFIED"
  }
}
```

---

### Step 6: Credit Report & Bureau OTP

#### 6.1 Request Credit Report *(Automatically Sends Bureau OTP)*
* **API:** `POST /api/v1/finance/applications/<pk>/credit-report/`
* **SchoFee API:** `POST /v1/students/{studentId}/credit-report-requests`
* **Request (`application/json`):**
```json
{
  "participant_id": "08df4f89-5bda-4590-8fd8-2cbcc113f292"
}
```
*(`participant_id` is optional if there is only one applicant.)*
* **Response (`200 OK` if `OTP_REQUIRED`, `202 Accepted` if `PROCESSING`):**
```json
{
  "success": true,
  "message": "Credit report request submitted.",
  "data": {
    "requestId": "20854507-cd3c-4efd-a744-4145db04db07",
    "status": "OTP_REQUIRED",
    "otpRequired": true
  }
}
```
*(If bureau consent already exists, `status` is `"PROCESSING"` and `otpRequired` is `false` — skip Steps 6.2 & 6.3.)*

#### 6.2 Resend Bureau OTP *(Optional — max 3 resends)*
* **API:** `POST /api/v1/finance/applications/<pk>/credit-report/otp/resend/`
* **SchoFee API:** `POST /v1/students/{studentId}/credit-otp-resends`
* **Request (`application/json`):**
```json
{
  "request_id": "20854507-cd3c-4efd-a744-4145db04db07"
}
```
*(`request_id` is optional.)*
* **Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Credit OTP resent successfully.",
  "data": {
    "requestId": "20854507-cd3c-4efd-a744-4145db04db07",
    "status": "OTP_REQUIRED",
    "otpRequired": true
  }
}
```

#### 6.3 Verify Bureau OTP *(If `otpRequired: true` — max 5 attempts)*
* **API:** `POST /api/v1/finance/applications/<pk>/credit-report/otp/verify/`
* **SchoFee API:** `POST /v1/students/{studentId}/credit-otp-verifications`
* **Request (`application/json`):**
```json
{
  "otp": "123456",
  "request_id": "20854507-cd3c-4efd-a744-4145db04db07"
}
```
*(`request_id` is optional.)*
* **Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Credit OTP verified. Report processing.",
  "data": {
    "requestId": "20854507-cd3c-4efd-a744-4145db04db07",
    "status": "PROCESSING"
  }
}
```

---

### Step 7: Bank Statements & Banking Report

#### 7.1 Upload Bank Statements
* **API:** `POST /api/v1/finance/applications/<pk>/bank-statements/`
* **SchoFee API:** `POST /v1/students/{studentId}/bank-statements`
* **Request (`multipart/form-data`):**
  * `bank_id`: `1` *(institutionID from Step 0.2)*
  * `files`: One or more PDF bank statement files
  * `password`: *(optional — if PDF is password-protected)*
* **Response (`201 Created`):**
```json
{
  "success": true,
  "message": "Bank statements uploaded successfully.",
  "data": {
    "documentIds": ["019349eb-83ec-70e0-a7d2-747d7fa1e944"],
    "status": "UPLOADED",
    "bankId": 1
  }
}
```

#### 7.2 Validate Bank Statements
* **API:** `POST /api/v1/finance/applications/<pk>/bank-statements/validate/`
* **SchoFee API:** `POST /v1/students/{studentId}/bank-statements/validations`
* **Request (`application/json`):**
```json
{
  "bank_id": 1,
  "document_ids": ["019349eb-83ec-70e0-a7d2-747d7fa1e944"]
}
```
*(Both fields are optional — defaults to the uploaded bank & statements.)*
* **Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Bank statement validation complete.",
  "data": {
    "status": "VALID"
  }
}
```

#### 7.3 Request Banking Report
* **API:** `POST /api/v1/finance/applications/<pk>/banking-report/`
* **SchoFee API:** `POST /v1/students/{studentId}/banking-report-requests`
* **Request (`application/json`):**
```json
{
  "bank_id": 1,
  "document_ids": ["019349eb-83ec-70e0-a7d2-747d7fa1e944"]
}
```
*(Both fields are optional — defaults to validated statements.)*
* **Response (`202 Accepted`):**
```json
{
  "success": true,
  "message": "Banking report requested for processing.",
  "data": {
    "requestId": "019349ec-14a0-7110-8b1e-b81628ca9120",
    "status": "PROCESSING"
  }
}
```

#### 7.4 Delete Bank Statement *(Optional)*
* **API:** `POST /api/v1/finance/applications/<pk>/bank-statements/<document_id>/delete/`
* **SchoFee API:** `POST /v1/students/{studentId}/bank-statements/{documentId}/delete`
* **Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Bank statement deleted.",
  "data": {
    "documentId": "019349eb-83ec-70e0-a7d2-747d7fa1e944",
    "status": "DELETED"
  }
}
```

#### 7.5 Reupload / Replace Bank Statement *(Optional)*
* **API:** `POST /api/v1/finance/applications/<pk>/bank-statements/<document_id>/reupload/`
* **SchoFee API:** `POST /v1/students/{studentId}/bank-statements/{documentId}/reupload`
* **Request (`multipart/form-data`):** `file` (new PDF), `password` (optional)
* **Response (`200 OK`):**
```json
{
  "success": true,
  "message": "Bank statement replaced.",
  "data": {
    "documentId": "019349eb-83ec-70e0-a7d2-747d7fa1e944",
    "status": "UPLOADED"
  }
}
```

---

### Step 8: Reports, Loan 360 & CAM Readiness

#### 8.1 Get Student Reports (PDF Links)
* **API:** `GET /api/v1/finance/applications/<pk>/reports/`
* **SchoFee API:** `GET /v1/students/{studentId}/reports`
* **Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "studentID": "08df4f89-5bd8-48d6-8c6f-15ce33fc4ded",
    "studentName": "Ayushi Kerai",
    "studentCode": "COS261202",
    "institute": "INSIGHT INSTITUTE OF PROFESSIONAL STUDIES PRIVATE LIMITED",
    "studentReports": [
      {
        "name": "Credit Analytics Report",
        "filePath": "https://files.example.com/credit.pdf?sig=...",
        "reportType": 1
      },
      {
        "name": "Banking Report",
        "filePath": "https://files.example.com/banking.pdf?sig=...",
        "reportType": 3
      }
    ]
  }
}
```
> **Report Types:** `1` = Credit Report, `3` = Banking Report, `8` = CAM.  
> **Note:** If a credit lookup completes with `NO_HIT` (no credit history at bureau), no credit PDF is generated.

#### 8.2 Get Loan 360 Overview (Status, Credit Score & Timeline)
* **API:** `GET /api/v1/finance/applications/<pk>/loan360/`
* **SchoFee API:** `GET /v1/loan-applications/{loanApplicationId}/loan360detail`
* **Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "loanApplicationId": "08df4f89-8f40-4c99-8e73-3ec4cd0f58e7",
    "isCreditReportRequired": true,
    "isCreditReportFetched": true,
    "creditReportFetchedTime": "2026-12-02T15:39:49.915659",
    "isBankingReportRequired": true,
    "isBankingReportFetched": true,
    "bankingReportFetchedTime": "2026-12-03T10:25:10.123456",
    "studentDetail": {
      "studentId": "08df4f89-5bd8-48d6-8c6f-15ce33fc4ded",
      "name": "Ayushi Kerai",
      "loanApplicationCode": "COLA261202",
      "creditScore": 750,
      "lastFetchedCreditScore": 750
    },
    "loanDetail": {
      "nbfcBankName": "",
      "currentStatus": "Initiated Applications",
      "lstLoanTimelineJourney": []
    },
    "reports": [
      { "name": "Credit Analytics Report", "reportType": 1 },
      { "name": "Banking Report", "reportType": 3 }
    ]
  }
}
```

#### 8.3 CAM Readiness Check
* **API:** `GET /api/v1/finance/applications/<pk>/camready/`
* **SchoFee API:** `GET /v1/loan-applications/{loanApplicationId}/{studentId}/camreadycheck`
* **Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "isProceedForCamReport": true,
    "reports": [
      { "reportType": "Credit Analytics Report", "status": "Completed" },
      { "reportType": "Banking Report", "status": "Completed" }
    ]
  }
}
```

---

### Step 9: Offer Evaluation & Offers

#### 9.1 Trigger Offer Evaluation *(Requires `isProceedForCamReport: true`)*
* **API:** `POST /api/v1/finance/applications/<pk>/offer-evaluations/`
* **SchoFee API:** `POST /v1/loan-applications/{loanApplicationId}/offer-evaluations`
* **Request:** Empty body.
* **Response (`202 Accepted`):**
```json
{
  "success": true,
  "message": "Offer evaluation initiated.",
  "data": {
    "evaluationId": "019349ef-9c98-7550-ba12-f709c9103c80",
    "status": "PROCESSING"
  }
}
```

#### 9.2 Get Eligible NBFC Offers
* **API:** `GET /api/v1/finance/applications/<pk>/offers/`
* **SchoFee API:** `GET /v1/loan-applications/{loanApplicationId}/offers`
* **Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "loanApplicationId": "08df4f89-8f40-4c99-8e73-3ec4cd0f58e7",
    "evaluationId": "019349ef-9c98-7550-ba12-f709c9103c80",
    "evaluationStatus": "READY",
    "policyEvaluationStatus": "APPROVED",
    "items": [
      {
        "offerId": "019349f0-21a4-7930-b498-842c2628b760",
        "nbfcId": "00000000-0000-4000-8000-000000000011",
        "lenderName": "Armour Capital",
        "emiAmount": 2083.33,
        "tenureInMonths": 12,
        "processingFee": 500
      }
    ]
  }
}
```

---

### Step 10: Processing Fee Payment Link
* **API:** `POST /api/v1/finance/applications/<pk>/nbfc/<nbfc_id>/payprocessingfee/`
* **SchoFee API:** `POST /v1/loan-applications/{loanApplicationId}/{nbfcId}/payprocessingfees`
* **Request:** Empty body.
* **Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "loanApplicationId": "08df4f89-8f40-4c99-8e73-3ec4cd0f58e7",
    "nbfcId": "00000000-0000-4000-8000-000000000011",
    "amount": 500,
    "currency": "INR",
    "status": "PAYMENT_REQUIRED",
    "linkId": "plink_xyz123",
    "shortUrl": "https://rzp.io/i/exampleLink",
    "expiresAt": "2026-12-06T10:00:00Z"
  }
}
```
*(Direct the student to `shortUrl` to pay. Possible statuses: `PAYMENT_REQUIRED`, `PAID`, `NOT_REQUIRED`.)*

---

### Step 11: Final Submission & Auto-Enrollment

#### 11.1 Submit Selected Offer to Lender
* **API:** `POST /api/v1/finance/applications/<pk>/submit/`
* **SchoFee API:** `POST /v1/loan-applications/{loanApplicationId}/submissions`
* **Request (`application/json`):**
```json
{
  "offer_id": "019349f0-21a4-7930-b498-842c2628b760"
}
```
* **Response (`202 Accepted`):**
```json
{
  "success": true,
  "message": "Offer submitted to lender. Poll submission status to complete auto-enrollment.",
  "data": {
    "submissionId": "019349f1-3310-7412-8bb0-c11029ab0921",
    "status": "ACCEPTED"
  }
}
```

#### 11.2 Check Submission Status *(Triggers Auto-Enrollment on `SUBMITTED`)*
* **API:** `GET /api/v1/finance/applications/<pk>/submissions/<submission_id>/`
* **SchoFee API:** `GET /v1/loan-applications/{loanApplicationId}/submissions/{submissionId}`
* **Response (`200 OK` — Confirmed & Enrolled):**
```json
{
  "success": true,
  "data": {
    "submission": {
      "submissionId": "019349f1-3310-7412-8bb0-c11029ab0921",
      "status": "SUBMITTED",
      "errorCode": null
    },
    "application_status": "ENROLLED",
    "is_enrolled": true,
    "enrolled_at": "2026-12-05T10:55:00.123456Z"
  }
}
```
> **Auto-Enrollment Trigger:** Only when `submission.status == "SUBMITTED"`, the admission is marked `enrolled`, the student user & profile are created, and a verified `finance` payment record is saved.

---

### Step 12: Webhook Receiver (Called by SchoFee)
* **API:** `POST /api/v1/finance/webhooks/schofee/`
* **Public URL to share with SchoFee:** `https://<your-domain>/api/v1/finance/webhooks/schofee/`
* **Handled Events:**
  * `credit-report.ready`, `credit-report.failed`
  * `banking-report.ready`, `banking-report.failed`
  * `cam.ready`, `cam.rejected`, `cam.failed`
  * `payment.paid`, `payment.failed`, `payment.partially_paid`, `payment.cancelled`, `payment.expired`, `payment.authorized`, `payment.captured`
* **Response (`200 OK`):**
```json
{
  "status": "processed",
  "eventId": "00000000-0000-4000-8000-000000000101"
}
```
*(Replayed duplicate events return `{ "status": "already_processed", "eventId": "..." }`.)*

---

## Standard Error Response (All Endpoints)
```json
{
  "success": false,
  "message": "Human-readable error message.",
  "error_code": "VALIDATION_ERROR",
  "trace_id": "85dfd3f24e8546a688c5577a98fa4029"
}
```
