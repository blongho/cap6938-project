# Error codes

> **Contract document, generated** by `uv run nox -s codegen` from
> `src/nutricart/domain/errors.py`. Do not edit by hand. Codes are stable: they are
> added, never renamed or removed.

Every failed API call returns the envelope
`{"success": false, "message", "code", "errors", "request_id"}`. Clients branch on
`code` and the HTTP status, never on `message`.

| Code | HTTP status | Default message |
|---|---|---|
| `VALIDATION_FAILED` | 422 | The request is invalid. Correct the listed fields and try again. |
| `PARSE_FAILED` | 422 | The intake note could not be read reliably. Rephrase the note and try again. |
| `CONSTRAINT_CONFLICT` | 409 | The client's constraints conflict with each other. Relax one of them and try again. |
| `INFEASIBLE_PLAN` | 422 | No safe plan meets the nutrition targets with the available recipes. |
| `CONFIG_INVALID` | 500 | The service is misconfigured. |
| `EXTERNAL_SERVICE_ERROR` | 502 | A required external service failed. |
| `EXTERNAL_TIMEOUT` | 504 | A required external service did not respond in time. |
| `EXTERNAL_RATE_LIMITED` | 503 | A required external service is limiting requests. Try again shortly. |
| `EXTERNAL_UNAVAILABLE` | 503 | A required external service is unavailable. |
| `EXTERNAL_MALFORMED_RESPONSE` | 502 | A required external service returned a response that could not be used. |
| `CACHE_MISS` | 503 | The response needed for offline mode is not in the committed fixtures. |
| `RATE_LIMITED` | 429 | Too many requests. Wait before trying again. |
| `NOT_FOUND` | 404 | The requested resource does not exist. |
| `METHOD_NOT_ALLOWED` | 405 | This method is not allowed for the requested resource. |
| `PAYLOAD_TOO_LARGE` | 413 | The request body is larger than the service accepts. |
| `LENGTH_REQUIRED` | 411 | The request must declare its body length. |
| `REQUEST_REJECTED` | 400 | The request could not be processed. |
| `NOT_READY` | 503 | The service is not ready to handle requests yet. |
| `INTERNAL_ERROR` | 500 | An unexpected error occurred. Quote the request ID if you report it. |
