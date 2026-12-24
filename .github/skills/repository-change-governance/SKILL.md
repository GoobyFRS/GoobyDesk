---
name: repository-change-governance
description: Guide GoobyDesk agents and contributors through issue-first planning, acceptance criteria, versioning, and pull request documentation.
---

# Repository Change Governance

Use this workflow for every code or configuration change.

## 1. Create the plan issue first

Before editing files:

1. Open a GitHub issue using the **Change Plan** issue form.
2. Apply the labels that best describe the work, including `planning` and one
   scope label such as `bug`, `enhancement`, `documentation`, or `maintenance`.
3. Record the expected outcome and measurable acceptance criteria.
4. Do not start implementation until the issue identifies the intended scope.

Acceptance criteria must describe observable results, not implementation steps.

## 2. Implement against the issue

Keep the change focused on the issue. Update the issue when the scope or
acceptance criteria change. Verify each criterion with an appropriate test,
check, or documented manual step.

## 3. Prepare work for main

Before opening a pull request targeting `main`:

- Bump the README current version by exactly `0.0.1` in patch version.
- Set the README revision date to the UTC date of the latest push.
- Use the repository pull request template.
- Link the planning issue.
- Explain what changed, why it changed, and how the implementation satisfies
  every acceptance criterion.
- Report the exact validation commands and their results.

The repository governance workflow validates only the issue link. Check the
version and revision date yourself. Do not bypass a failed check; correct the
source metadata or explain an intentional exception in the issue and pull
request.
