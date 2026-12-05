# Role-wise Workflow Diagrams

Each role has its own standalone Mermaid diagram in [`roles/`](./roles/). This page is an index only.

The repository declares **24 roles** in `auth_user.User.ROLE_CHOICES`, not 26. The two roles without `ROLE_PERMISSIONS` entries are `senior_bdm` and `deputy_bdm`; absent explicit access configuration, they fall back to `support` and `settings`. Every diagram describes an operational path, not an access grant; endpoint role checks and branch scope remain authoritative.

1. [Super Admin (`super_admin`)](./roles/super_admin.md)
2. [Branch Manager (`branch_manager`)](./roles/branch_manager.md)
3. [Admin Senior Executive (`admin_senior_executive`)](./roles/admin_senior_executive.md)
4. [Admin Executive (`admin_executive`)](./roles/admin_executive.md)
5. [Front Desk (`front_desk`)](./roles/front_desk.md)
6. [Counsellor (`counsellor`)](./roles/counsellor.md)
7. [Sales Senior Executive (`sales_senior_executive`)](./roles/sales_senior_executive.md)
8. [Sales Executive (`sales_executive`)](./roles/sales_executive.md)
9. [Tele Caller (`tele_caller`)](./roles/tele_caller.md)
10. [Head Coordinator (`head_coordinator`)](./roles/head_coordinator.md)
11. [Senior Tele Caller (`senior_tele_caller`)](./roles/senior_tele_caller.md)
12. [CMO (`cmo`)](./roles/cmo.md)
13. [Associate Business Development Manager (`associate_bdm`)](./roles/associate_bdm.md)
14. [Printers (`printers`)](./roles/printers.md)
15. [Exam Supervisor (`exam_supervisor`)](./roles/exam_supervisor.md)
16. [Paper Checker (`paper_checker`)](./roles/paper_checker.md)
17. [Accountant (`accountant`)](./roles/accountant.md)
18. [Student (`student`)](./roles/student.md)
19. [Parent (`parents`)](./roles/parents.md)
20. [Faculty (`faculty`)](./roles/faculty.md)
21. [House Keeping (`house_keeping`)](./roles/house_keeping.md)
22. [Security (`security`)](./roles/security.md)
23. [Senior Business Development Manager (`senior_bdm`)](./roles/senior_bdm.md)
24. [Deputy Business Development Manager (`deputy_bdm`)](./roles/deputy_bdm.md)

See the source declarations in [`auth_user/models.py`](../../auth_user/models.py), the RBAC map in [`auth_user/permissions.py`](../../auth_user/permissions.py), and the [main diagram index](./README.md).
