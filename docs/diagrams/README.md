# Standalone Insight Workflow Diagrams

Standalone diagram deliverables are organized by the requested view:

1. [Full workflow activity](./full_workflow_activity.md) - end-to-end student and staff activity, including decision points and cross-process handoffs.
2. [Complete model schema](./model_schema_full.md) - one consolidated ER diagram covering all 105 registered Django models, their fields and declared relationships.
3. [Domain-grouped model relationships](./model_relationships.md) - focused ER diagrams for easier domain-by-domain reading.
4. [Role workflow index](./role_workflows.md) - links to 24 individual role diagram files in [`roles/`](./roles/).
5. [Module workflow index](./module_process_workflows.md) - links to 23 individual module diagram files in [`modules/`](./modules/).

## Role-count note

`auth_user.User.ROLE_CHOICES` currently contains **24** roles, not 26. The two role names included in that list but missing from `ROLE_PERMISSIONS` are `senior_bdm` and `deputy_bdm`; without explicit access configuration, they fall back to `support` and `settings`. These are documented as-is rather than assigned invented permissions.

## Module coverage

The module-process diagrams cover all **23 custom API apps** mounted in `insight/urls.py`. Django's built-in `/admin/` is noted separately because it is not a custom app workflow.

Diagrams describe current code-level behavior. Endpoint guards, branch filters and configured module access remain authoritative for a particular user/action. The complete model schema includes Django admin/auth/contenttypes/session models registered by this project.
