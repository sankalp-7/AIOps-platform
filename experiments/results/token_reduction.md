# Token reduction: full context vs top-3 context

Model: `claude-sonnet-5-5` | Root cause identified in both runs: **shipping**

## Comparison

| Run | Input file | Input tokens | Output tokens | Root cause |
|-----|------------|-------------:|--------------:|:----------:|
| 1 | `llm_context_all_services.json` | 692,698 | 3,151 | shipping |
| 2 | `llm_context_top3.json` | 116,174 | 3,375 | shipping |
| **Change** | | **-576,524 (-83.2%)** | +224 (+7.1%) | same |

## Run 1: all services (`llm_context_all_services.json`)

### Summary

**Likely origin: `shipping`.** The `intlShippingSlowdown` feature flag (variant `5sec`) makes the `/ship-order` handler sleep about 5 s for international shipments. `checkout` calls `shipping` synchronously, so the delay passes through `checkout` and `frontend` to the load generator. These are slow successes, not errors.

### Observations (from the evidence)

**Shipping logs.**
- 15 identical log lines, 12:40:35.697 to 12:44:33.511 (epoch 1796042435.697 to 1796042673.511):
  - `feature_flag_key="intlShippingSlowdown" ... feature_flag_variant="5sec"`
  - `Delaying international shipment due to intlShippingSlowdown feature flag delay_secs=5`
- The shipping log is capped at 500 lines and starts at 12:40:12 (1796042412), so earlier occurrences may have been cut off.

**Traces.**
- `shipping` `POST /ship-order` spans last about 5,006 to 5,009 ms:
  - `6798faaadc23670c` (trace `074f4b19…`, 5006 ms)
  - `449324738a220f97` (trace `2b1793e0…`, 5005 ms)
  - `b1e92912cd8089de` (trace `abf2bc6d…`, 5008 ms)
  - `46c0a765c74d892c` (trace `aeb59903…`, 5009 ms)
- The matching `checkout` `HTTP POST …/ship-order` client spans are the same length (for example `fa786f3a4ef945a5`, 5008.7 ms).
- Non-international orders ship in under 1 ms (`fedbc6faa81fe41e`, 0.073 ms; `32441f198071b7a2`, 0.129 ms).
- `checkout` `PlaceOrder` spans for the slow orders last about 5.1 to 5.4 s (`0d9acfaa12792454`, 5179 ms), and the `shipped` event lands about 5 s after `charged`.
- The slow orders used CAD (`demo.user_context.selected_currency="CAD"`), a plausible but unconfirmed marker of the international path.
- `get-quote`, `quote`, `payment`, `cart`, `email` and `product-catalog` spans are all fast (a few ms) in the same traces.

**Propagation.**
- `frontend` `POST /api/checkout` (`440e2e6a4c8e7435`) lasts 5206 ms.
- `load-generator` `user_checkout_multi` (`49a6ff7576776ad3`) lasts 5602 ms.
- Edge p95, `frontend`→`checkout`: about 100 to 290 ms until epoch 1796042321, then about 3.9 to 4.5 s from 1796042381.
- Edge p95, `checkout`→`shipping`: about 2.8 to 3.1 s from 1796042441 to 1796042621. This is lower than 5 s because fast `get-quote` calls dilute the percentile.
- Every `PlaceOrder` and `/api/checkout` span still returned OK/200. The steps after shipping (EmptyCart, email, Kafka publish) ran 5 s later, for example `EmptyCart` at 1796042669.2 versus `charged` at 1796042664.19.

### Ruled out or weak

- **Resources:** CPU, memory and network are flat for all services, including `shipping`, `checkout` and `valkey-cart`.
- **`currency`:** its log shows "BatchSpanProcessor queue is full - dropping span" (500 lines). That is telemetry loss, and `checkout`→`currency` latency is flat at about 4 ms.
- **`quote`, `payment`, `cart`, `valkey-cart`, `product-catalog`, `astronomy-db`:** all fast in the traces.
- **`kafka` and `fraud-detection`:** consuming normally. Kafka produce spans took 0 to 2 ms. The Kafka log lines show only normal metadata housekeeping.
- **`frontend-proxy` and `image-provider` edges:** these show a modest p95 rise but are unrelated to the checkout path.

### Hypotheses and gaps

- **Unanswered:** who or what enabled the flag (`flagd` config change, a deliberate fault injection) is not in the evidence. `flagd` evaluation spans or logs for `intlShippingSlowdown` are missing, and the shipping logs only show the result.
- **Timing discrepancy:** `frontend`→`checkout` p95 jumps one bucket (about 60 s) before `checkout`→`shipping` p95 does (1796042381 versus 1796042441). Shipping logs begin at 435.7 because of the cap. I cannot reconcile the one-bucket offset without earlier shipping logs and traces.
- **Stray traces:** some `quote` spans carry timestamps from 1793178xxx, and the `image-provider` spans have negative durations. These look like clock or export artifacts and are not used in this analysis.
- **Missing coverage:** `kafka` and `astronomy-db` have no traces. `accounting`, `currency` and `quote` have none either.
- **Not established:** I cannot tell whether the delay is the only fault, though no other fault is visible.

---

## Run 2: top-3 services (`llm_context_top3.json`)

**RCA: slow checkouts via the shipping `/ship-order` path**

### Conclusion
The likely originating service is **shipping**. The mechanism is an intentional 5-second delay on international shipments, applied when the `intlShippingSlowdown` feature flag evaluates to variant `5sec`. This is a latency fault, not an error. All the spans I saw returned HTTP 200 or gRPC status 0.

### Observations (cited)

**Shipping logs (stdout)**
- `feature_flag_key="intlShippingSlowdown" … feature_flag_variant="5sec"` appears 15 times, from 1796042435.697 to 1796042673.511.
- `Delaying international shipment due to intlShippingSlowdown feature flag delay_secs=5` also appears 15 times, with the same first and last timestamps.
- The delay log at 435.6976 is followed by `Tracking ID Created 006c4a8b…` at 440.6988, which is 5.0 s later.

**Traces: slow `/ship-order` calls**

| Trace | Shipping span | Duration | Matching tracking ID in logs |
|---|---|---|---|
| `074f4b19…` | `6798faaadc23670c` POST /ship-order | 5006 ms | `15f73419…` created at 669.197 |
| `abf2bc6d…` | `b1e92912cd8089de` POST /ship-order | 5008 ms | `29e21d14…` created at 625.355 |
| `aeb59903…` | `46c0a765c74d892c` POST /ship-order | 5009 ms | `5a2156ba…` created at 563.708 |

- Each tracking ID is created at about the end of the 5 s span, which ties the slow spans to the delay log lines.
- The delay is inside shipping. The slow spans have no child spans, and the shipping span lasts almost exactly as long as checkout's client span `HTTP POST` (e.g. `fa786f3a4ef945a5`, 5008.7 ms).

**Traces: contrast**
- In trace `29b15ba4…`, `/ship-order` (`fedbc6faa81fe41e`) took 0.073 ms.
- `/get-quote` spans take about 3–6 ms (e.g. `e680eee6550d3d4f`, `1d2121c26557aa64`, `1930084458a06b10`).
- The quote service call is also fast (e.g. `abce8ec02573caa4`, 3.99 ms).

**Propagation chain (nested, so durations must not be added)**
- Shipping `/ship-order` takes ~5.0 s.
- Checkout `PlaceOrder` takes 5.10–5.28 s (`0d9acfaa12792454`, `559b68c02b0f4732`, `e8c7f2abfce846c8`), and the `shipped` event comes ~5 s after `prepared`.
- Frontend `POST /api/checkout` takes 5.2–5.4 s (`440e2e6a4c8e7435`, `34364cf6ccc99195`, `0f303141f72dd3c5`).
- The load-generator `user_checkout_*` spans take 5.2–5.6 s.
- Checkout's other dependencies (cart, currency, payment, product-catalog, email, kafka) are in the tens of milliseconds or less in those same traces.

**Metrics**
- The p95 for checkout→shipping rose from 14 ms (at 381) to ~2.8–3.1 s (441–621). It was 30.8 ms in the final bucket (681).
- The p95 for frontend→checkout rose from ≤287 ms to ~3.9–4.5 s from the 381 bucket onward.
- The p95 for frontend→shipping stayed at about 10–22 ms. The quote path is unaffected, so the problem is specific to ship-order.
- CPU, memory and network for shipping, checkout and frontend are flat. This is not resource saturation.
- The edges for checkout→cart, currency, payment, product-catalog and email, and for shipping→quote, show no matching degradation.

### Hypotheses (not directly proven)
- Only some orders are delayed. This fits the 5 s spans, the fast 0.073 ms `/ship-order` in trace `29b15ba4…`, and the 15 delay logs against many more tracking IDs. The trigger is probably "international" shipments, but the destination attribute is not in the spans.
- The slowdown is probably a deliberate flag-driven fault injection, but no evidence shows who or what set the flag.

### Gaps and caveats
- The shipping log is truncated at 500 lines (21 excluded), and the earliest retained line is 412.67. Earlier delay logs, and so the true onset, may be missing.
- Frontend→checkout p95 is already elevated in the 381 bucket, before the first retained delay log (435.7) and before the checkout→shipping jump (441). This is probably bucket alignment, truncated logs or sampling, but I can't confirm it.
- The drop of checkout→shipping p95 to 30.8 ms in the final bucket contradicts the delay log at 673.5. It may reflect few samples or bucket boundaries, so I can't say the fault ended.
- There are no flagd evaluation spans for `intlShippingSlowdown`, no flag configuration or change history, and no checkout or frontend logs. Kubernetes events are empty, which is not proof of no changes.
- Some `quote` spans carry epochs around 1793178xxx, outside the window. They are flagged `starts_before_window` and I ignored them.
- Retained traces are a small sample, so I can't estimate the fraction of affected orders from them.
