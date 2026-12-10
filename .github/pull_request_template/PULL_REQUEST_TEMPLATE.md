# Pull Request Template

Please fill out the form below to help us review your PR efficiently.

---

## 📋 Summary

**Brief description of the change:**

```markdown
[Describe what this PR does, why it was done, and any related issues]
```

**Related Issues / Tickets:**

| Type | ID/Reference | Description |
|------|--------------|-------------|
| Bug Fix | | |
| Feature Request | | |
| Enhancement | | |
| Refactoring | | |
| Docs Only | | |

**Planning Issue and Acceptance Criteria:**

```markdown
Planning issue: #<number>

Acceptance criteria:
- [ ] <criterion copied from the planning issue>
- [ ] <criterion copied from the planning issue>
```

---

## ✅ Checklist

### Code Quality & Standards (GOOBYDESK)

- [ ] Follows AGENTS.md coding standards
- [ ] PEP8 compliant (black/black-formatted, flake8 clean)
- [ ] No single-character variable names
- [ ] Functions are ≤ 60 lines with single responsibility
- [ ] Google-style docstrings on all public functions/classes/modules
- [ ] Type hints used appropriately and readably
- [ ] Maximum nesting depth: 4 levels (use early returns/guard clauses)

### Security

- [ ] No hardcoded secrets or credentials
- [ ] Environment variables used for configuration
- [ ] Input validation applied to user-facing endpoints
- [ ] Content escaped/sanitized for rendering
- [ ] Parameterized queries used for database operations
- [ ] `shell=True` not used in subprocess calls
- [ ] Authentication & authorization checks explicit

### Testing

- [ ] Unit tests added/updated (coverage maintained)
- [ ] All existing tests still pass
- [ ] Edge cases covered (null, empty, boundary values)
- [ ] Security test cases included if applicable

### Performance & Safety-Critical (Power of 10 Principles)

- [ ] No recursion in production code (iterative approach used)
- [ ] Loop bounds are deterministic and verifiable
- [ ] Data structures have explicit size limits where applicable
- [ ] Short functions (< 60 lines), no nested deep logic
- [ ] All return values checked; `None` handled explicitly
- [ ] No metaprogramming (`exec`, `eval`) used

---

## 📝 Changes Made

### What and Why

**What changed:**

```markdown
[Summarize the implementation changes.]
```

**Why it changed:**

```markdown
[Explain the problem, requested outcome, or motivation.]
```

**How this satisfies the acceptance criteria:**

```markdown
[Map each acceptance criterion to the implementation and verification evidence.]
```

### New Files Created

| File | Description |
|------|-------------|
| | |

### Modified Files

| File | Description |
|------|-------------|
| | |

### Deleted Files

| File | Description |
|------|-------------|
| | |

---

## 🧪 Testing Notes

**How to test this change:**

```bash
# Steps to reproduce or verify the feature/fix
```

**Test Results (if applicable):**

```markdown
- [ ] Unit tests pass: flake8 / pytest
- [ ] Integration tests pass
- [ ] Manual verification steps documented above
```

---

## 📊 Metrics & Impact

| Aspect | Details |
|--------|---------|
| **Complexity** | [Low/Medium/High] |
| **Performance Impact** | [Negligible / Measurable improvement / Trade-off accepted] |
| **Security Impact** | [None / Reduced risk / Requires review] |
| **Documentation Updated** | [Yes/No] Which files? |

---

## 🤖 AI-Generated Changes (If Applicable)

If this PR was generated with or assisted by an AI agent:

```markdown
### Agent Used
[e.g., GPT-4, Claude, LM Studio Bionic]

### Prompt / Task Given
[Describe the task that the agent was asked to complete]

### Verification Steps Taken
[How you verified the output was correct and safe]

### Any Issues Found That Were Fixed
[List any issues discovered and how they were resolved]
```

---

## 📎 Attachments & Screenshots

| Type | Description | Link/Path |
|------|-------------|-----------|
| Screenshots | [Describe what is shown] | |
| Videos/GIFs | [Brief description] | |
| Logs/Tracebacks | [Brief context] | |

---

## 💬 Questions / Notes for Reviewers

```markdown
[Additional context, design decisions, or questions for reviewers]
```

---

**Thank you for your time reviewing this pull request!** 🐝