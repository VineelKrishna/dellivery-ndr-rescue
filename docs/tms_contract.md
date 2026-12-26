# TMS sandbox contract

The [pilot pack](https://github.com/neeraj0786/aiopen-r2-datasets/releases/tag/dellivery-v1) README lists [the working sandbox](https://d2fx6o52qv8n2b.cloudfront.net/). On 26 December 2026 this host returned the Dellivery TMS text contract over HTTPS. The earlier `d1koyi9gmfyw6w.cloudfront.net` address from the Word brief failed DNS resolution during the same check. Use `TMS_BASE_URL=https://d2fx6o52qv8n2b.cloudfront.net`.

Authentication is `Authorization: Bearer <key>`. Create a tenant with `POST /v1/sandbox/tenants` and `{"name":"Dellivery NDR Rescue"}`. Keep the returned `api_key` in the private `TMS_API_KEY` environment variable for service polling. Evaluation requests supply a separate tenant key.

## Documented operations

| Operation | Request |
|---|---|
| `GET /v1/ndr?status=open&page=1&per_page=50` | NDR page; stop when `next_page` is null |
| `GET /v1/ndr?awb={awb}` | Matching NDR reason, courier remark and customer preference. Fall back to `status=closed` when needed. |
| `GET /v1/shipments/{awb}` | Shipment, status, and timeline |
| `POST /v1/shipments/{awb}/reattempt` | `{"date":"YYYY-MM-DD","slot":"morning|afternoon|evening","note":"..."}` |
| `POST /v1/shipments/{awb}/address` | `{"line1":"...","landmark":"...","city":"...","pincode":"..."}` |
| `POST /v1/shipments/{awb}/payment-mode` | `{"mode":"prepaid"}` |
| `POST /v1/shipments/{awb}/rto` | `{"reason":"..."}` |
| `POST /v1/shipments/{awb}/opt-out` | `{}` |
| `GET /v1/pincodes/{pincode}` | Serviceability lookup before an address write |
| `POST /v1/sandbox/ndr` | Test NDR creation with `reason_code`, `language`, and `customer_name` |

Writes accept the `Idempotency-Key` header. Re-attempt dates must be today through three days ahead in IST and cannot be Sunday. The API limit is 30 requests/minute per key. HTTP 429 responses include `Retry-After`; transient 5xx responses should be retried.

## Adapter behavior

These exact routes and bodies are configured in `app/config.py`. Address changes require an explicit positive pincode serviceability result. Re-attempt dates and slots are normalized to the TMS enum and validated before dispatch. Customer STOP is stored locally before the TMS opt-out request, so a TMS failure cannot resume automated messaging.

Every operation is persisted before dispatch and uses a stable operation key as `Idempotency-Key`. If a write response remains ambiguous, the agent attempts GET reconciliation and otherwise assigns the conversation for human review. The latest `next_attempt` must match both the date and slot. Historical timeline entries alone cannot confirm a booking. Address checks compare line, city, pincode and landmark. `PREPAID_PENDING` confirms a payment link request only. The agent tells the customer payment is pending.
