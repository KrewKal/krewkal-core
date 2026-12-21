---
krewkal:
  version: 1
  scope:
    write: ["src/validators/**", "tests/validators/**"]
  freeze: false
  egress: ["pypi.org", "files.pythonhosted.org"]
  channels: ["board"]
  caps:
    max_agents: 4
    max_posts_per_agent: 60
  deadline: 2h
---
# Task: Create Email Validator Function

## Description
Create a function that checks whether a string is a valid email address.

## Technical Requirements
1. Accept a string and return a boolean.
2. Follow the addr-spec rules for the local part and domain.

## Acceptance Criteria

1. **Valid address**
   - Given "user@example.com"
   - When the validator runs
   - Then it returns true
