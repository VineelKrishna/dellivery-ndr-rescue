# Dellivery NDR Rescue: discovery note

## Users and current workflow

The primary users are Dellivery operations agents, who work failed-delivery queues and contact customers manually by phone. Customers need a low-friction way to explain whether they were unavailable, need an address corrected, did not place the order, refuse it, or want a new slot or prepaid payment. Brand operations leaders own service levels and RTO cost; TMS administrators own shipment data and write-back permissions.

Today a first-attempt COD failure becomes an NDR. An operations agent reviews the reason, calls the customer, records a proposed slot or correction, and updates the transport system. Unanswered calls, language mismatch, incomplete addresses, and delayed updates can turn a recoverable NDR into a return to origin (RTO).

## Business problem and success measures

Dellivery ships for about 2,000 D2C brands. The brief estimates that 18% of COD deliveries fail on the first attempt and each RTO costs a brand ₹150–₹200. The pilot should measure first-attempt NDR recovery, re-attempt success, RTO rate, customer contact rate, median and average time to resolution, opt-out rate, and cost per rescued shipment. Compare equivalent cohorts by brand, reason and city. Count a rescue only on TMS-confirmed delivery.

In week one, track the share of NDRs with an initial message within 30 minutes. Over four weeks, aim to cut RTO from 31% to below 24%, raise re-attempt success above 70%, keep median resolution under two hours and spend at most ₹10 per confirmed rescue. These are pilot targets. The sample conversation tests cannot measure actual delivery rates or cost.

## Scope and non-scope

The pilot will fetch NDR/shipment data, start English/Hindi/Hinglish/Tamil conversations, collect and validate a new slot or corrected address (including pincode and landmark), handle refusal and opt-out, write supported outcomes to the TMS, keep a shipment timeline, send one reminder, and let an operator take over or resume a conversation.

The pilot excludes refunds or discounts, payment collection, delivery guarantees, carrier dispatch, customer identity proofing, production WhatsApp credentials, two-way voice support, and claiming serviceability without an authoritative pincode service. The app will only report a TMS action as complete after it has confirmed the write.

The optional voice pilot makes one outbound reminder call after an unanswered chat reminder, only for explicitly approved numbers. It directs the customer back to chat and hands unresolved cases to operations. Track answered calls and later chat replies separately from confirmed deliveries.

## Risks and assumptions

The TMS is paginated, rate-limited to 30 requests per minute, and may return intermittent 500 errors or lose a successful write response. Replaying an ambiguous write can cause a duplicate reschedule. The sandbox documents `Idempotency-Key`. Operations persist that stable key and reconcile ambiguous results against shipment state. Exact routes and auth are recorded in `data/tms-openapi.txt` and `docs/tms_contract.md`.

The supplied release pack contains 2,000 NDRs and 300 multilingual conversations. Its gold conversations are scenarios without live AWBs, so the local evaluator uses an offline fake TMS and synthetic shipment records; it does not mutate the hosted sandbox. Pincode serviceability is checked through the TMS before address writes. Messages and shipment fields contain personal data and require restricted access, TLS, encrypted production storage, redaction from prompts/logs, retention limits, and audited human access.
