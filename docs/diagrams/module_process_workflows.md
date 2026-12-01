# Module Process Workflow Diagrams

Each custom API app has its own standalone Mermaid workflow in [`modules/`](./modules/). This page is an index only. The project mounts **23 custom API apps**; all are listed below. Many apps share the `/api/v1/` URL prefix.

1. [`auth_user` - identity, access and notifications](./modules/auth_user.md)
2. [`auditlog` - audit history](./modules/auditlog.md)
3. [`leads` - CRM and sales activity](./modules/leads.md)
4. [`onboarding` - admission and enrollment](./modules/onboarding.md)
5. [`batches` - academic structure, batch and timetable](./modules/batches.md)
6. [`fees` - student fees, payments and refunds](./modules/fees.md)
7. [`attendance` - student and employee attendance](./modules/attendance.md)
8. [`exams` - exam setup and sitting](./modules/exams.md)
9. [`results` - marking, recheck and publication](./modules/results.md)
10. [`faculty` - faculty operations and class reports](./modules/faculty.md)
11. [`payroll` - payroll run and payslips](./modules/payroll.md)
12. [`leave` - employee leave and student leave](./modules/leave.md)
13. [`branch` - branch management](./modules/branch.md)
14. [`students` - student profile and lifecycle changes](./modules/students.md)
15. [`reports` - operational reports and exports](./modules/reports.md)
16. [`core` - shared lookup data](./modules/core.md)
17. [`scheduler` - scheduled task lifecycle](./modules/scheduler.md)
18. [`chat` - direct / group chat and messaging](./modules/chat.md)
19. [`inventory` - stock and allocations](./modules/inventory.md)
20. [`dashboard` - role-scoped dashboard summary](./modules/dashboard.md)
21. [`support` - support queries](./modules/support.md)
22. [`reimbursements` - expense claim review](./modules/reimbursements.md)
23. [`schofee_finance` - finance partner application](./modules/schofee_finance.md)

Django's built-in `/admin/` site is mounted separately and is not one of the custom API apps. See [`insight/urls.py`](../../insight/urls.py) for the application mounts and the [main diagram index](./README.md).
