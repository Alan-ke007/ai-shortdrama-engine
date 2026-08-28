# Adapters

This layer normalizes model-service calls so the rest of the system does not care which provider is used.

Suggested adapter responsibilities:

- submit image jobs
- submit video jobs
- poll status
- fetch results
- report errors

Keep provider-specific payloads here, not in shot specs.
