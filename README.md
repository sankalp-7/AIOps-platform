# AIOps Platform (With Demo)

A simple AIOps platform with an RCA engine built using a **System Dependency Graph (SDG)**

<img width="982" height="635" alt="Screenshot 2026-10-03 at 3 44 50 PM" src="https://github.com/user-attachments/assets/2795c932-67dd-427b-b63d-608955f1267a" />


## Read before watching the demo

### The problem

Most companies now run their software as many small services that call each other (microservice architecture). That makes building and shipping faster, but it makes failures much harder to diagnose. When one service slows down, every service that depends on it slows down too, and the alerts light up across the whole call chain.

Observability tools are good at telling you **where** things look wrong. They are much less helpful at telling you **which service started it and why**. Engineers usually work that out by hand during an incident, under pressure.

The goal of this project is an RCA engine that, for any microservice application, finds the root cause of a fault and suggests a fix. It does this by combining live anomalies with a **Service Dependency Graph (SDG)**: a map of which services call which.

### Why not just ask an LLM?

An LLM is good at reading system context and reasoning about what went wrong. But giving it the logs, traces, metrics and events for every service is slow and expensive, and in this project that context was over 690,000 tokens for a single incident. The approach here is to **narrow the search space first** with fast ranking methods (MicroRCA and JEV), then send the LLM context for only the top three suspects.

### What happens in the demo

The demo runs the [OpenTelemetry Demo](https://opentelemetry.io/docs/demo/), an online telescope store made of about 20 microservices, and turns on a built-in fault that **slows down shipping for international orders**.

The interesting part is where the symptoms show up. The anomaly detector flags `frontend → checkout` as the worst edge (about 4,300 ms) and `checkout → shipping` second (about 3,600 ms). If you only follow the loudest alert, you'd blame the frontend or checkout. The actual culprit is **shipping**, and the point of the demo is to see whether the pipeline can work that out.

| Time | Stage | What to look for |
|------|-------|------------------|
| 0:10 | 1. Build the SDG | The service dependency graph that the later stages rely on |
| 0:30 | 2. Detect anomalies | Zero anomalies before the fault: this is the baseline |
| 0:46 | Inject the fault | Turning on `intlShippingSlowdown`; a US order checks out normally, an India order takes about 5 s |
| 1:39 | 2. Detect anomalies | Latency anomalies appear on the checkout path |
| 1:52 | 3. RCA engine | MicroRCA and JEV rankings; the top three suspects are `checkout`, `frontend` and `shipping` |
| 2:28 | 3. Context files | What the LLM will receive: all services vs. top three only |
| 3:06 | 4. LLM diagnosis | Both context files lead to `shipping`, but the top-three file uses about 83% fewer tokens |

https://github.com/user-attachments/assets/47610621-bb57-4b2d-bac1-bd9544926c12

---

## Workflow

The workflow is split into four stages, with a fault injected between stage 2 and stage 3. Ideally these would run as a single pipeline; they are kept separate so each stage is easy to run and inspect on its own.

| Stage | What it does | Script |
|-------|--------------|--------|
| 1 | Build the Service Dependency Graph | [`SDG/build_sdg_oteldemo.py`](SDG/build_sdg_oteldemo.py) |
| 2 | Continuously detect latency anomalies from Prometheus | [`Prometheus/collect_anomalies_oteldemo.py`](Prometheus/collect_anomalies_oteldemo.py) |
| — | Inject a fault | flagd feature flag, or [`inject-delay.sh`](experiments/faults/inject-delay.sh) |
| 3 | Rank root-cause candidates and build the LLM context | [`RCAEngine/rca_engine_with_rwr_otel.py`](RCAEngine/rca_engine_with_rwr_otel.py) |
| 4 | LLM diagnosis and remediation | [`LLM/llm_rca.py`](LLM/llm_rca.py) |

### Prerequisites

- The [OpenTelemetry Demo](https://opentelemetry.io/docs/demo/) running on Kubernetes in the `otel-demo` namespace (about 20 microservices), with Istio and Kiali for the service graph, plus Prometheus and Jaeger.
- A Python virtual environment with the project dependencies installed.
- Prometheus reachable at `http://localhost:9090` (for example with `kubectl port-forward`).
- `ANTHROPIC_API_KEY` set in your environment for stage 4.

Expose the demo storefront so you can drive traffic and toggle faults:

```bash
kubectl port-forward -n otel-demo svc/frontend-proxy 8080:8080
```

The store is then at `http://localhost:8080` and the feature-flag UI at `http://localhost:8080/feature`.

---

### Stage 1: Build the SDG

```bash
cd SDG
python3 build_sdg_oteldemo.py
```

This uses Kiali to build the runtime **Service Dependency Graph** of the OpenTelemetry Demo, which shows how the services connect to each other. The graph is saved as JSON and plotted for a quick visual check. It is used later as part of the context the LLM receives for its diagnosis.

---

### Stage 2: Start the Anomaly Detector

Start the detector **before** injecting a fault so it records a healthy baseline:

```bash
cd Prometheus
python3 collect_anomalies_oteldemo.py
```

The detector is edge-aware: it polls Prometheus every 60 seconds and compares the p95 latency of each service-to-service edge against its baseline.

- **High** severity: 5× baseline
- **Critical** severity: 10× baseline

With no fault injected it reports `active anomalies: 0`. Detected anomalies are written to JSON for the RCA engine. Leave it running.

Currently, the project primarily works with **latency faults**.

---

### Inject a Fault

**Option A: flagd feature flag (used in the demo video).** The OpenTelemetry Demo ships with built-in faults that can be toggled from the flagd UI at `http://localhost:8080/feature`. The demo turns on **`intlShippingSlowdown`**, which delays shipping responses for international orders.

To confirm the fault is visible in the application, place an order in the storefront:

- With the country set to **United States**, checkout completes normally.
- With any other country (for example **India**), checkout takes about **5 seconds**.

**Option B: `inject-delay.sh`.** Injects a fixed latency delay into a chosen service. This is the method used for the [Results](#results) below (2s delay per service):

```bash
experiments/faults/inject-delay.sh
```

Within a polling cycle or two, the anomaly detector from stage 2 starts reporting the affected edges. In the demo it flagged `frontend → checkout` at roughly 4,300 ms p95 (critical) and `checkout → shipping` at roughly 3,600 ms.

---

### Stage 3: Run the RCA Engine

```bash
cd RCAEngine
python3 rca_engine_with_rwr_otel.py
```

The engine takes the SDG from **stage 1** and the anomalies from **stage 2**, ranks root-cause candidates with two methods, and narrows the search space to the **top three** services.

#### Method 1: PageRank Using Random Walk With Restart

This approach is inspired by the **MicroRCA** paper.

The RCA pipeline follows a topology-aware approach in which service dependencies are combined with runtime anomalies to narrow down likely fault origins.

The system first identifies anomalous services using signals such as latency, error rate, CPU, and memory, and maps these services onto the live Service Dependency Graph derived from Istio telemetry.

Instead of simply selecting the service with the largest anomaly, the RCA engine analyzes how failures could propagate through upstream and downstream dependencies.

It then ranks candidate root causes based on:

- Anomaly severity
- Position and relationships within the dependency graph

#### Method 2: JEV

[JEV](https://typesafe.ai/blog/introducing-system-one-models-and-jev) is a small "System One" model from TypeSafe AI. It is built for fast, structured decisions: it reads unstructured input and returns typed outputs with confidence scores. Here it is used as a second ranker of root-cause candidates, alongside MicroRCA.

**Why this matters for AIOps.** LLMs are very good at reading a pile of system context and working out what went wrong. But in production you can't keep sending large amounts of telemetry to a large LLM every few minutes:

- **Cost.** Logs, metrics, traces, events and topology add up quickly, and you pay for every input token.
- **Speed.** Large models take a while to reason over that much context, and an RCA system needs to run continuously and answer quickly.

That is why graph-based methods such as **MicroRCA** are popular. They are fast, deterministic and cheap, so they can run on every suspicious signal without using up an API budget. The cost of that speed is accuracy: they rely on hand-made heuristics over the dependency graph.

**JEV changes that trade-off.** Because it is a learned model, it can be the fast reasoning layer itself. You get model-based decisions without the latency and cost of a large LLM. Across the fault-injection runs in [`experiments/results/`](experiments/results/), it consistently beat MicroRCA:

| Method | Top-1 | Top-3 |
|--------|:-----:|:-----:|
| MicroRCA | 6 / 20 | 18 / 20 |
| JEV | 16 / 20 | 20 / 20 |

**And it stays cheap.** All of my JEV experiments together used **187,731 tokens for a total of $0.0076**.

The result is a pipeline where JEV narrows the search space quickly and cheaply, and the large LLM in stage 4 only sees the top three candidates.

#### Output: LLM context files

After ranking, the engine collects context for the candidates (traces, Kubernetes events, application logs and resource information) and writes two context files plus an audit file:

| File | Contents |
|------|----------|
| `llm_context_all_services.json` | Context for every application service (19 in the demo) |
| `llm_context_top3.json` | Context for the top three candidates only |
| `llm_context_comparison.json` | Audit of what went into each file |

Both context files also include the SDG from stage 1 under the `dependency_edges` key.

In the demo run, the selected top three were `checkout`, `frontend` and `shipping`, and JEV ranked `shipping` first.

> If you see `WARNING: No unique Jaeger service for '<name>'`, check Jaeger's `/api/services` and set `JAEGER_SERVICE_MAP_JSON` to map those workloads to their Jaeger service names.

---

### Stage 4: LLM-Based Explanation and Remediation

```bash
cd LLM
python3 llm_rca.py llm_context_top3.json
python3 llm_rca.py llm_context_all_services.json   # optional, for comparison
```

`llm_rca.py` sends the context file to Claude (default model `claude-haiku-5-5`; override with `--model`). It prints the input and output token counts, a detailed explanation of the fault with suggested remediation, and a final `ROOT_CAUSE: <service>` line.

In the demo, the LLM identified `shipping` as the root cause and traced it to the `/ship-order` handler being delayed by about 5 seconds through the `intlShippingSlowdown` feature flag. The top-3 context reaches the same answer as the all-services context with roughly 83% fewer input tokens (see [Results](#results)).

---

### LLM context size: all services vs top-3

**For 28 collected traces-**

[`token_reduction.md`](experiments/results/token_reduction.md) compares the LLM RCA ([`llm_rca.py`](LLM/llm_rca.py)) given context for all services against context for only the top-3 candidates. Both runs identified `shipping` as the root cause.

| Run | Input file | Input tokens | Output tokens | Root cause |
|-----|------------|-------------:|--------------:|:----------:|
| 1 | `llm_context_all_services.json` | 692,698 | 3,151 | shipping |
| 2 | `llm_context_top3.json` | 116,174 | 3,375 | shipping |
| **Change** | | **-576,524 (-83.2%)** | +224 (+7.1%) | same |

**For 18 collected traces-**

[`token_reduction.md`](experiments/results/token_reduction.md) compares the LLM RCA ([`llm_rca.py`](LLM/llm_rca.py)) given context for all services against context for only the top-3 candidates. Both runs identified `shipping` as the root cause.

| Run | Input file | Input tokens | Output tokens | Root cause |
|-----|------------|-------------:|--------------:|:----------:|
| 1 | `llm_context_all_services.json` | 458,098 | 3,251 | shipping |
| 2 | `llm_context_top3.json` | 69,534 | 3,566 | shipping |
| **Change** | | **-388,564 (-84.8%)** | +315 (+9.6%) | same |

---

## Results

Raw outputs are in [`experiments/results/`](experiments/results/). Each fault was a 2s latency delay injected with `inject-delay.sh`.

### Fault injection: MicroRCA vs JEV

One file per faulted service (`<service>_fault.md`), each with full rankings as tables. Summary of Run 1&2 across the 20 faulted services:

| Method | Top-1 | Top-3 |
|--------|:-----:|:-----:|
| MicroRCA | 6 / 20 | 18 / 20 |
| JEV | 16 / 20 | 20 / 20 |

Per-service Top-1 / Top-3 (Run 1):

| Faulted service | MicroRCA Top-1 | MicroRCA Top-3 | JEV Top-1 | JEV Top-3 |
|-----------------|:--------------:|:--------------:|:---------:|:---------:|
| ad | yes | yes | yes | yes |
| cart | no | yes | yes | yes |
| checkout | yes | yes | yes | yes |
| currency | no | yes | yes | yes |
| email | no | yes | yes | yes |
| payment | no | yes | yes | yes |
| product_catalog | no | yes | no | yes |
| quote | no | no | no | yes |
| recommendation | yes | yes | yes | yes |
| shipping | no | yes | yes | yes |

---

# Demo
Other Demos on MicroRCA and Jev runnings present in /experiments
