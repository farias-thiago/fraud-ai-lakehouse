# Fraud AI Lakehouse

[![CI](https://github.com/farias-thiago/fraud-ai-lakehouse/actions/workflows/ci.yml/badge.svg)](https://github.com/farias-thiago/fraud-ai-lakehouse/actions/workflows/ci.yml)
![Databricks](https://img.shields.io/badge/Databricks-Lakeflow%20%7C%20Unity%20Catalog-FF3621?logo=databricks&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![PySpark](https://img.shields.io/badge/PySpark-Declarative%20Pipelines-E25A1C?logo=apachespark&logoColor=white)
![MLflow](https://img.shields.io/badge/MLflow-Models%20%26%20GenAI%20eval-0194E2?logo=mlflow&logoColor=white)

An end-to-end fraud detection platform on Databricks, built on 6.3 million public mobile-money transactions
([PaySim](https://www.kaggle.com/datasets/ealaxi/paysim1)). Data arrives hour by hour, flows through a governed
medallion lakehouse, gets scored by a machine learning model **inside the pipeline**, and the riskiest alerts are
triaged by an LLM that returns structured, auditable decisions.

**[Open the Risk Intelligence report](https://thiagofarias.dev/reports/fraud-risk-intelligence.html)**: interactive filters and cross-filtering over results, LLM triage and disputes, in a light
and a dark theme.

### At a glance

| | |
|---|---|
| **Pipeline** | 6,362,620 transactions replayed hour by hour; bronze matches the source row for row, 16 rows quarantined with the rule they broke |
| **Model** | flags **93.5% of the fraud value** on an out-of-time test month; expected cost 64% lower than the best simple rule |
| **LLM triage** | releases 16% of the alert queue while letting through **5× fewer frauds** than cutting the lowest scores |
| **Disputes** | 8,543 messages in 4 languages turned into structured claims; amounts 99.99% correct, 100% matched to the right transaction |
| **Evaluation** | every prompt change scored on a frozen sample; the gate blocked an older prompt and promoted v4 |
| **Governance** | 33 columns classified in Unity Catalog, 12 masked; nothing personal is sent to the triage LLM |
| **Engineering** | Asset Bundles with 5 jobs, dashboard and Genie as code; 176 unit tests in CI |

Everything here was measured on the data and checked against an independent query or a ground truth; the
findings that did not go as planned are written down too (a simulator artifact, a miscalibrated LLM judge,
checker bugs).

---

## What this project demonstrates

| Area | What is implemented |
|---|---|
| **Ingestion** | Hourly file arrival replayed into a Unity Catalog volume, incremental ingestion with Auto Loader |
| **Declarative pipelines** | Lakeflow Spark Declarative Pipelines in SQL and Python, streaming tables, materialized views |
| **Data quality** | Hard rules that drop and quarantine rows (with the failed rule names), soft rules that only measure |
| **CDC / SCD Type 2** | Customer dimension built from a CDC feed with `AUTO CDC`, including deletes and out-of-order events |
| **Machine learning in the pipeline** | LightGBM model tracked in MLflow, registered in Unity Catalog as `@champion`, scored by the pipeline |
| **GenAI in the pipeline** | `ai_query` with JSON-schema output to triage alerts and to extract fields from multilingual free-text disputes, with grounding checks and prompt versioning |
| **Evaluation** | MLflow GenAI evaluation of prompt versions on a frozen sample; deterministic scorers gate, a calibrated LLM judge advises |
| **Governance** | PII classification tags and column masks in Unity Catalog, applied as code on every run |
| **Self-service** | Genie space over a curated view, with business definitions as instructions |
| **Engineering** | Databricks Asset Bundles (dev/prod), Python wheel artifact, GitHub Actions CI, unit tests |

---

## Architecture

```mermaid
flowchart LR
    subgraph SRC["Sources"]
        K[("Kaggle<br/>PaySim CSV")]
        G["Synthetic customer<br/>CDC generator"]
    end

    subgraph LAND["Landing volume"]
        S["staging/<br/>743 hourly files"]
        I["incoming/<br/>arrived hours"]
    end

    subgraph LKF["Lakeflow declarative pipeline"]
        B["Bronze<br/>Auto Loader"]
        SV["Silver<br/>expectations + dedup"]
        Q["Quarantine"]
        D["dim_customer<br/>SCD2 · AUTO CDC"]
        F["Point-in-time<br/>features"]
        M["Model scoring<br/>@champion"]
        AI["LLM triage<br/>ai_query"]
        GD["Gold<br/>alerts · KPIs"]
    end

    subgraph CONS["Consumers"]
        DB["AI/BI dashboard"]
        AG["Genie space<br/>(natural language)"]
    end

    K --> S
    G --> S
    S -- "replay job<br/>N hours per run" --> I
    I --> B --> SV
    SV -. "failed hard rule" .-> Q
    B --> D
    SV --> F --> M --> AI --> GD
    D --> GD
    GD --> DB
    GD --> AG
```

### Orchestration

```mermaid
flowchart LR
    J(["Job: fraud-ai-lakehouse-hourly"]) --> R["replay<br/>(Python wheel task)"]
    R --> P["pipeline update<br/>(Lakeflow task)"]
    P --> T["triage<br/>(LLM, ai_query)"]
    P --> X["dispute extraction<br/>(LLM, ai_query)"]
    T --> GV["governance<br/>(PII tags + masks)"]
    X --> GV
```

```mermaid
flowchart LR
    TJ(["Job: fraud-ai-lakehouse-train"]) --> TR["train 3 variants<br/>MLflow"] --> REG["register in Unity Catalog"] --> CC{"cheaper than<br/>@champion?"}
    CC -- yes --> CH["alias @champion"]
    CC -- no --> CL["alias @challenger"]
```

The job is scheduled hourly but deployed **paused**: the Databricks Free Edition has a daily compute quota, so runs
are started on demand.

![Hourly job: replay, pipeline, LLM tasks, governance](docs/screenshots/03-job-run.png)

### The pipeline in Databricks

One Lakeflow pipeline: transactions (bronze → silver + quarantine) and customers (bronze → validated events →
SCD2 dimension) meet in the point-in-time features, which the champion model scores into the alerts table;
dispute messages land in bronze for the LLM extraction, next to the evaluation-only ground truth.

![Lakeflow pipeline graph](docs/screenshots/01-pipeline-dag.png)

---

## Data

| Feed | Source | Rows | Notes |
|---|---|---:|---|
| Transactions | PaySim (Kaggle) | 6,362,620 | 743 simulated hours, `isFraud` label, 8,213 fraud cases |
| Customer events | Generated by `scripts/prepare_data.py` | 6,486,726 | 6,353,307 inserts (one per account), 127,066 changes, 6,353 closures |

PaySim has no calendar dates, so step 1 is anchored to `2025-01-01 00:00 UTC` and every step adds one hour.
All customer attributes are fake: emails use `example.com` and phones use the `555` range.

---

## Medallion layers

| Layer | Table | Type | Purpose |
|---|---|---|---|
| Bronze | `transactions_raw` | streaming table | Raw rows + source file + ingest time, `_rescued_data` for surprises |
| Bronze | `customer_events_raw` | streaming table | Raw CDC events |
| Bronze | `disputes_raw` | streaming table | Customer dispute messages (JSON) |
| Silver | `transactions` | streaming table | snake_case, decimals, `event_ts`, deterministic `transaction_id`, deduplicated |
| Silver | `transactions_quarantine` | streaming table | Rows that failed a hard rule, with `failed_rules` |
| Silver | `customer_events` | streaming table | Validated CDC events |
| Silver | `dim_customer` | streaming table (SCD2) | Customer history with `__START_AT` / `__END_AT` |
| Gold | `transaction_features` | materialized view | Point-in-time features per transaction |
| Gold | `scored_transactions` | materialized view | Champion model score, decision and top SHAP reasons for every transaction |
| Gold | `fraud_alerts` | materialized view | Transactions above the decision threshold (input of the LLM triage) |
| Gold | `alert_triage` | Delta table (job task) | LLM triage per alert and prompt version, with grounding check |
| Gold | `dispute_extraction` | Delta table (job task) | LLM extraction per message and prompt version, with grounding checks |
| Gold | `dispute_matches`, `feedback_labels` | views | Dispute → transaction match; fraud reports with `model_missed` |
| Gold | `fraud_analytics` | view | Curated for Genie: scores, alerts and latest triage, commented columns, no PII |
| ML | `fraud_model` | registered model | LightGBM in Unity Catalog with `@champion` / `@challenger` |
| Ops | `llm_calls` | Delta table (job task) | One row per LLM batch: rows, errors, ungrounded answers, seconds, tokens |
| Ops | `triage_eval_set`, `triage_eval_outputs`, `triage_judgements` | Delta tables | Frozen evaluation sample, candidate answers, cached judge verdicts |
| Ops | `dispute_truth` | materialized view | Ground truth of the synthetic disputes, evaluation only |

---

## Data quality

```mermaid
flowchart LR
    B["bronze.transactions_raw"] --> C{"hard rules"}
    C -- pass --> S["silver.transactions"]
    C -- fail --> Q["silver.transactions_quarantine<br/>+ failed_rules[]"]
    S --> W{"soft rules"}
    W -- "warn metric only" --> M["pipeline event log"]
```

| Rule | Strength | Check |
|---|---|---|
| `valid_step` | hard | step between 1 and 743 |
| `valid_type` | hard | one of CASH_IN, CASH_OUT, DEBIT, PAYMENT, TRANSFER |
| `positive_amount` | hard | amount > 0 |
| `has_accounts` | hard | origin and destination present |
| `valid_label` | hard | isFraud is 0 or 1 |
| `no_rescued_data` | hard | no unexpected columns or types |
| `orig_balance_consistent` | soft | old balance − amount = new balance (origin) |
| `dest_balance_consistent` | soft | old balance + amount = new balance (destination, non-merchant) |

The soft rules exist because PaySim is known to have balance fields that do not add up. Dropping those rows would
throw away real fraud cases, so the pipeline keeps them and reports how often it happens.

<img src="docs/screenshots/02-expectations.png" alt="Expectation results for silver.transactions" width="420" align="right"/>

Results on the full dataset (6,362,620 transactions):

- Bronze matches the source manifest; silver (6,362,604) + quarantine (16) = bronze, no duplicate `transaction_id`
- The 16 quarantined rows are all `CASH_OUT` labelled as fraud with amount 0 on an already empty account:
  the simulator trying to cash out a drained account. They are kept, with `failed_rules = ["positive_amount"]`
- `orig_balance_consistent` fails on 25.7% of the rows, `dest_balance_consistent` on 32.2%

<br clear="right"/>

---

## Customer dimension (SCD Type 2)

```mermaid
sequenceDiagram
    participant F as CDC feed
    participant D as dim_customer
    F->>D: step 12 UPSERT (tier LOW)
    Note over D: v1 open
    F->>D: step 240 UPSERT (tier HIGH)
    Note over D: v1 closed at step 240, v2 open
    F->>D: step 610 DELETE (account closed)
    Note over D: v2 closed at step 610
```

Events are ordered by `event_ts`, so a late file never overwrites newer data, and `__START_AT` / `__END_AT` are
the real validity timestamps of each version. Two customers from the table after the first 24 hours:

| customer_id | country | kyc_risk_tier | __START_AT | __END_AT |
|---|---|---|---|---|
| C1569228859 | FR | MEDIUM | 2025-01-01 10:00 | 2025-01-01 19:00 |
| C1569228859 | FR | **HIGH** | 2025-01-01 19:00 | *(current)* |
| C1064486935 | ES | MEDIUM | 2025-01-01 19:00 | 2025-01-01 21:00 |
| C1064486935 | **US** | MEDIUM | 2025-01-01 21:00 | *(current)* |

After 24 hours: 574,184 customers, 574,340 versions, 6 accounts closed (exactly the 6 DELETE events).

---

## Machine learning

### A finding first: PaySim's fraud is almost a one-line rule

The first model scored a PR-AUC of 1.000 on the out-of-time test, even without the balance-error features.
A perfect score on fraud data means something is wrong, so before going further I looked for the cause:

| | Fraud | Legit |
|---|---:|---:|
| Moves **exactly** the full origin balance (`amount == old balance`) | **97.8%** | **0.0%** |

The simulator's fraud script always empties the account, and legit transactions never move the exact balance.
It is not leakage from the future (the features were re-computed independently, see below), but every
balance-derived feature is close to the label. A model trained on them learns the simulator, not fraud.

So three variants are trained and compared, and the champion is the one that does **not** use any balance feature:

| Variant | Features | Test PR-AUC | Test ROC-AUC |
|---|---|---:|---:|
| `full` | all 17 | 1.000 | 1.000 |
| `no_balance_errors` | without the two balance-error features | 0.9999 | 1.000 |
| **`behavior_only`** (champion) | transaction + destination behaviour, no balance feature | **0.664** | **0.932** |

<p>
<img src="docs/images/full-feature-importance.png" width="380" alt="Feature importance of the full variant"/>
<img src="docs/images/champion-feature-importance.png" width="380" alt="Feature importance of the champion"/>
</p>

Left: the `full` variant is dominated by balance features. Right: the champion relies on the hour of the day
(24.7% of frauds happen between 1 and 6 a.m., against 0.2% of legit transfers and cash-outs), the amount compared
with what the destination usually receives, and the destination's history. `kyc_risk_tier` gets no weight, which is expected: it is random
synthetic data, and the model correctly ignores it.

### Training setup

- **Out-of-time split** on the simulated hour: train 1–500, validation 501–600, test 601–743 (1,592 frauds)
- **Point-in-time features**: every window ends one hour before the transaction; re-computing them with an
  independent query for sampled destinations gave identical values
- **Class imbalance**: all fraud + 10% of legit rows in training, re-weighted
- **Only `TRANSFER` and `CASH_OUT` are scored**: the other types never contain fraud (score 0, reason `type_not_scored`)

### The threshold is a business decision

A missed fraud costs its amount; every alert costs a review (25 per alert here). Minimising that cost alone
pushed the threshold to 0.0003 and flagged **81% of all transactions**, cheaper on paper and impossible for any
analyst team. The threshold is therefore the lowest-cost point **within an alert budget of 3%** of the scored
transactions, chosen on the validation window.

<p>
<img src="docs/images/champion-cost-curve.png" width="380" alt="Expected cost by threshold on validation"/>
<img src="docs/images/champion-pr-curve.png" width="380" alt="Precision-recall curve on the test window"/>
</p>

Result on the test window, against the simple alternatives:

| | Precision | Recall | Expected cost |
|---|---:|---:|---:|
| **Champion model** (threshold 0.02) | **45.3%** | **71.0%** | **173 M** |
| Rule: amount equals the full balance | 100% | 96.9% | 488 M |
| PaySim's own `isFlaggedFraud` | – | 0.5% | 2,616 M |
| No model | – | 0% | 2,658 M |

The full-balance rule catches more frauds by count but misses the largest ones: of the 154 frauds it never
matches, 145 move exactly 10 M from accounts holding 19 M on average, because PaySim splits large frauds into
10 M transfers. Missing those is expensive, so the model costs 64% less.

### Champion/challenger in Unity Catalog

Every training run registers a version of `fraud_lakehouse.ml.fraud_model` with its metrics and decision policy
as tags. A new version takes the `@champion` alias only if its expected cost is lower than the current champion's
with the same feature variant and decision policy; otherwise it becomes `@challenger`.

<img src="docs/screenshots/05-model-registry.png" width="560" alt="fraud_model versions in Unity Catalog with the champion alias"/>

### Scoring inside the pipeline

`gold_scoring.py` loads `models:/fraud_lakehouse.ml.fraud_model@champion` with `mlflow.pyfunc.spark_udf`, reads
the decision threshold from the champion's tags and takes the input columns from the model signature. Promoting a
new version changes what the next pipeline update uses, with no code change. Every row gets the score, the
decision and the three features that pushed the score up most (LightGBM TreeSHAP), which the LLM triage uses next:

```json
[{"feature": "hour_of_day", "value": 4.0, "contribution": 10.03},
 {"feature": "log_amount", "value": 16.05, "contribution": 7.23},
 {"feature": "is_transfer", "value": 0.0, "contribution": 2.51}]
```

Check: precision, recall and alert count re-computed in SQL from `gold.scored_transactions` match the training
job's MLflow metrics exactly (2,497 alerts, 0.4529, 0.7104).

![Lineage from features to alerts in Unity Catalog](docs/screenshots/06-lineage-gold.png)

---

## LLM triage of the alerts

The model says *whether* to alert. An analyst also needs to know *what to do* and *why*. A job task after the
pipeline sends each new alert to an LLM through `ai_query` and stores a structured, auditable decision.

```mermaid
flowchart LR
    A["gold.fraud_alerts"] --> C{"already triaged with<br/>this prompt version?"}
    C -- no --> P["context JSON<br/>(what the model saw +<br/>its SHAP reasons)"]
    P --> L["ai_query<br/>Llama 3.3 70B<br/>JSON schema"]
    L --> G["grounding check<br/>in SQL"]
    G --> T["gold.alert_triage"]
    L -.-> O["ops.llm_calls<br/>rows · errors · tokens · seconds"]
```

**Guardrails**

- **Structured output**: a JSON schema with enums (`risk_level`, `fraud_pattern`, `recommended_action`) plus a
  short `explanation` and the `evidence` fields it relied on. Calls use `failOnError => false`, so one bad answer
  never fails the batch; errors are stored and counted
- **Same information as the model**: the LLM gets the transaction, the destination history, the score and the top
  SHAP reasons. It never sees balances (the simulator signature) or the label, which is stored for evaluation only
- **Grounding check in SQL, not by the LLM**: `ungrounded_evidence` lists every cited field that is not visible in
  the context it received
- **Cache and cost control**: only alerts without a triage for the current prompt version are sent, newest hour
  first, then the highest expected loss (score × amount), capped per run. A new prompt version re-triages
- **Prompt versioning**: `prompt_id` = version + hash of instructions, schema and context fields, stored on every row

**One input and two answers (real rows, prompt v3)**

| Context sent | Answer |
|---|---|
| `TRANSFER` 327,773 at **3 a.m.** to a destination never seen before; score 0.95; reasons: hour 3, amount vs destination average *missing: no history*, 0 prior transfers in | **HIGH · UNUSUAL_HOUR · BLOCK_AND_CONTACT_CUSTOMER** — "Transfer at 3am with no destination history" *(fraud)* |
| `CASH_OUT` 192,334 at 7 a.m. to a destination with 7 prior transfers in, amount 1.2× its average; score 0.08 | **LOW · LIKELY_LEGIT · RELEASE** — "Low score (0.08) with no unusual evidence" *(legit)* |

### Does the LLM add anything over the score?

Measured on all 2,497 alerts of the out-of-time test window with the production prompt (v4); the prompt never
saw these labels:

| Decision | LLM | Model score alone, same number of alerts |
|---|---|---|
| **Escalate** (`HIGH`/`CRITICAL`, 360 alerts) | 358 frauds (99.4%) | 358 frauds |
| **Release** (`RELEASE`, 402 alerts, 16.1% of the queue) | lets through **18 frauds, 3.7 M** | lets through 98 frauds, 88.5 M |

- To **escalate**, the LLM ties with the score: it sees the same evidence, so it cannot rank the top better
- To **release**, it is far better: near the threshold the score is compressed, while the LLM combines the hour,
  the destination history and the amount. It removes a sixth of the analyst queue and lets through 5× fewer
  frauds (24× less fraud value) than cutting the lowest scores. With prompt v3 the gap was already 4× (28 vs 114)
- Its actions are calibrated: 99.4% fraud when it blocks, 90.2% when it holds, 36.9% when it monitors, 4.5% when
  it releases

### Prompt iterations

| Version | Change | Ungrounded answers |
|---|---|---:|
| v1 | first prototype (5 alerts): cited a missing average as "unusual amount" | – |
| v2 | null fields are never evidence; numbers rounded; at most 40 words | 51 of 2,500 (2.0%) |
| v3 | a model reason with no value is sent as `"missing: no history"`, because for the model the absence *is* the signal | **0 of 2,520** |
| v4 | amounts rounded to 2–3 significant digits; an amount 2x+ the destination average is never "nothing unusual" (found by the evaluation gate, below) | **0 of 2,600** |

All 51 v2 failures cited the same field, which pointed to a data representation problem rather than a prompt
problem. Each full run of about 2,500 alerts takes 2–3 minutes with no failed call; with v4 that is about
725 input and 49 output tokens per alert.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/report/ri-triage-dark.png">
  <img src="docs/screenshots/report/ri-triage-light.png" alt="LLM triage page of the Risk Intelligence report">
</picture>

---

## Customer disputes: free text in, structured labels out

In real fraud operations, labels arrive late and through customers: "I did not make this transfer". The project
simulates that feed and uses an LLM to turn it into data the platform can use.

```mermaid
flowchart LR
    M["Dispute messages<br/>EN · ES · FR · DE<br/>(JSON, hourly)"] --> B["bronze.disputes_raw<br/>Auto Loader"]
    B --> X["ai_query extraction<br/>claim · amount text · date<br/>type · language · summary"]
    X --> P["amount parser<br/>(Python UDF, tested)"]
    P --> E["gold.dispute_extraction"]
    E --> MT["gold.dispute_matches<br/>(SQL: customer, amount, date)"]
    MT --> F["gold.feedback_labels<br/>model missed + customer reported"]
```

**The data.** `scripts/prepare_disputes.py` writes 8,543 messages (4,690 English, 1,694 Spanish, 1,290 French,
869 German): 60% of fraud victims report (3,700 unauthorized transactions, 1,228 account takeovers), some legit
customers dispute anyway (2,210 "friendly fraud" claims, 1,105 wrong-amount complaints) and 300 messages are not
disputes at all. Amounts are written in local styles (`$9,839.64`, `138.373,64`, `about 9.8k`, `unos 10 mil`),
some messages omit the amount or the date, a few get the amount wrong. The ground truth sits in a separate table
used only for evaluation; the share of friendly fraud is a synthetic assumption.

**Accuracy against the ground truth** (all 8,543 messages):

| Field | v2 | v3 |
|---|---:|---:|
| Is it a dispute? | 100% | 100% |
| Claim type (4 classes + not a dispute) | 100% | 100% |
| Date, including `null` when the message has none | 100% | 100% |
| Language | 100% | 100% |
| **Amount** | 95.7% | **99.99%** |
| Transaction type (`UNKNOWN` when the message does not say) | 99.8% | 99.7% |

**What each prompt version fixed**, all found by the SQL grounding checks or the evaluation:

| Version | Problem found | Fix |
|---|---|---|
| v1 | filled a missing date with the date the message arrived (28 of 500); once returned *half* of a written amount | instructions: `received_at` is never the transaction date; never compute a value |
| v2 | misread 4.3% of amounts: European separators (`138.373,64` → 13,837.64) and dropped multipliers (`10000.0k` → 10,000) | the LLM copies the amount **verbatim** (`amount_text`); a unit-tested parser converts it, round-trip tested against every format the generator writes |
| v3 | the string `"null"` instead of a JSON null in 427 answers (not a hallucination, a format slip) | normalised in SQL and applied to stored rows without a new LLM call |

The LLM is good at *finding* information in text and unreliable at arithmetic on it, so the design gives each job
to the right tool. A full run over 8,543 messages takes about 4–6 minutes with no failed call.

**Matching and feedback** (SQL, no LLM):

- 8,235 of 8,243 disputes matched to a transaction, **all of them the right one**. The 8 without a match are
  fraud reports on zero-amount transactions that the data quality rules quarantined, so they are not in silver
- The model let **2,358** frauds through without an alert; customers reported **1,392 of them (59%)**. Those are
  the examples the model needs most
- But customer reports are **noisy labels**: only 69% of the 7,130 matched fraud reports are fraud, and among
  reports on transactions the model did not alert on, 2,182 of 3,574 are false. `gold.feedback_labels` therefore
  feeds an investigation queue, not the training set directly: retraining on raw reports would teach the model to
  believe friendly fraud

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/report/ri-disputes-dark.png">
  <img src="docs/screenshots/report/ri-disputes-light.png" alt="Disputes page of the Risk Intelligence report">
</picture>

---

## Evaluating the LLM: a regression gate for prompts

Every prompt change is scored on the same frozen sample before it reaches production, and the job fails if a
metric gets worse than the versioned baseline (`src/fraud_lakehouse/llm/evals/triage_baseline.json`, changed only
through a pull request).

```mermaid
flowchart LR
    P["prompt change<br/>(code)"] --> G["answers for the frozen<br/>200-alert sample<br/>(same SQL path as production)"]
    G --> S["MLflow GenAI evaluate<br/>deterministic scorers +<br/>advisory LLM judge"]
    S --> C{"worse than<br/>baseline?"}
    C -- yes --> F["job fails:<br/>prompt blocked"]
    C -- no --> OK["promote: new baseline,<br/>production triage"]
```

- **Frozen sample**: 200 alerts of the out-of-time window, 100 fraud and 100 legit, drawn once with a fixed seed
- **A candidate never touches production**: its answers go to `ops.triage_eval_outputs`
- **Gating scorers (deterministic)**: valid schema, grounded evidence, at most 40 words, `consistent_claims` (every
  number matches the alert at the precision it is written; an amount 2x or more the destination average is never
  called normal), block precision and the share of frauds released (tolerance: one fraud in 100)
- **LLM judge (advisory)**: faithfulness guidelines judged by a different model family (Qwen3 80B judging Llama
  3.3 70B), logged to MLflow with its rationale for every alert

| Prompt | consistent_claims | Frauds released | LLM judge | Gate |
|---|---:|---:|---:|---|
| v2 | 94.0% | 5.0% | 88.5% | **blocked**: 2 more frauds released than the baseline |
| v3 (previous baseline) | 94.5% | 3.0% | 81.5% | baseline |
| **v4 (production)** | **100%** | **2.0%** | 90.5% | passed, promoted |

v4 was written from what the gate found in v3: four large amounts copied with a wrong last digit, and seven
explanations saying "no unusual evidence" while the amount was 2.9x to 50x what the destination usually receives.

### Lessons from building the gate

- **An uncalibrated LLM judge measures the judge.** The first judge (MLflow `Guidelines`) rejected 37 of 200 v3
  explanations; a manual review found 3 real problems. It punished rounding (0.0214 written as 0.02) and words
  that matched the data ("low score"). A rewritten judge then called a 0.03 score "not low" because it is above
  the 0.02 alert threshold. The problems that mattered were all rule-checkable, so a deterministic scorer gates
  and the judge stays advisory until its agreement with that scorer is consistently above 90% (83% on v3, 90.5% on v4)
- **The checker needs tests too.** v4 first scored *worse* than v3; all 14 rejections were bugs in the checker
  ("usual amount" matched inside "12x usual amount", amounts in millions, "4.8x" read as 4). Each became a
  regression test
- **Measure coverage.** On Free Edition the real-time endpoints allow about one call per second and 117 of 200
  judge calls failed silently in one run. The judge now runs as `ai_query` batch inference with cached verdicts, and
  the gate fails as *inconclusive* if fewer than 95% of the answers were judged
- **Exact thresholds need explicit margins.** v2 was first blocked by a float rounding error (0.05 − 0.03 >
  0.02); the comparison now uses an explicit margin and the tolerance is expressed in frauds

---

## PII governance

Every column was classified and the classification lives in Unity Catalog as a column tag; the sensitive ones are
masked. `src/fraud_lakehouse/governance.py` applies it at the end of every hourly run, so a table the pipeline
creates or rebuilds is never left unmasked.

| Class (`pii` tag) | Columns | Where | Control |
|---|---|---|---|
| `direct` | `full_name`, `email`, `phone` | customer events (bronze, silver), `dim_customer` | **masked**: initials, `a***@domain`, last 4 digits |
| `free_text` | `message`, `summary_en` | `disputes_raw`, `dispute_extraction` | **masked**: `[redacted: N chars]` |
| `pseudonymous_id` | `customer_id`, `name_orig`, `name_dest` | transactions, features, scores, alerts, disputes | tagged; kept as join keys |
| `quasi_identifier` | `country` | customer tables | tagged |

What a user outside `pii_readers` sees (real query, removed from the group for the test):

| customer_id | full_name | email | phone | country | kyc_risk_tier |
|---|---|---|---|---|---|
| C1569228859 | C. O. | c***@example.com | \*\*\*-\*\*\*-0534 | FR | HIGH |
| C1064486935 | D. P. | d***@example.com | \*\*\*-\*\*\*-0204 | US | MEDIUM |

and a dispute message reads `[redacted: 112 chars]`, while claim type, extracted amount and ids stay usable.
12 masks and 33 classification tags are registered in Unity Catalog.

- **The pipeline identity is a member of `pii_readers`**: Lakeflow reads these columns (the SCD2 merge compares
  them), and masked values would create false changes
- **What reaches an LLM**: the triage context carries no identifier (a test enforces it against the classification);
  dispute messages are sent to a Databricks-hosted model inside the workspace
- **Free Edition limits**: only workspace-local groups exist, so masks use `is_member()` and Unity Catalog grants
  per group are not available (it only accepts account groups). On a full account the same code would use
  `is_account_group_member()` and grant bronze to engineers only

---

## Dashboard

Two views over the same SQL, kept in one place (`dashboards/queries.py`) so it can be tested on the warehouse first.
Model metrics come from the out-of-time test window only; the training period would flatter them.

- **[Risk Intelligence report](https://thiagofarias.dev/reports/fraud-risk-intelligence.html)** (`dashboards/report/build_report.py`):
  an interactive, self-contained HTML page. It carries small datasets from the warehouse (a 1,798-row cube that
  covers all 6.36M transactions, one row per triaged alert, one row per customer message) and recomputes every KPI
  and chart in the browser: filter bars on each page (dates, window, type, amount, SHAP reason; prompt, risk,
  action; language, claim, match status), Power BI-style cross-filtering when you click a bar or a point, and
  tooltips (Apache ECharts, embedded). Before the page is written, its own JavaScript runs in Node on the default
  filters and must reproduce the SQL numbers of the AI/BI dashboard on all nine KPIs, or the build stops. Each
  page says in a highlighted box what the AI does inside the pipeline, and an Information & rules page defines
  every metric with a search box. Teal is the model, gray what it is compared with, amber a warning; both themes
  pass a palette check for lightness, color-blind separation and contrast.
- **AI/BI dashboard** deployed by the bundle (`dashboards/fraud_overview.lvdash.json`, generated from
  `dashboards/build_dashboard.py`), for exploring the same numbers inside Databricks.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/report/ri-overview-dark.png">
  <img src="docs/screenshots/report/ri-overview-light.png" alt="Overview page of the Risk Intelligence report">
</picture>

What it shows, all re-computed from `gold.scored_transactions`:

- On the test window the model flags **93.5% of the fraud value** with 45.3% precision and 71% recall; its
  expected cost is $173.3M against $487.8M for the full-balance rule, which raises fewer alerts (1,542 vs 2,497)
  but catches only 81.7% of the fraud value
- Fraud keeps a steady pace of about 250 cases a day while legit volume drops from ~400K to ~20K a day after
  Jan 17, which is why the test window has a much higher fraud rate than training
- Most alerts are driven by the amount compared with what the destination usually receives
- Data quality: 16 rows quarantined, and the two balance rules fail on 25.7% and 32.2% of the rows

The AI/BI dashboard in Databricks:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/04-dashboard-dark.png">
  <img src="docs/screenshots/04-dashboard.png" alt="AI/BI dashboard in Databricks" width="640">
</picture>

---

## Genie: questions in plain English

A Genie space over `gold.fraud_analytics`, a curated view with one row per transaction, readable column names,
comments on every column and no personal data. The instructions pin the business definitions (precision, recall,
"fraud caught", and model quality reported on the test window only), so answers match the dashboard.
Space, view and sample questions live in `genie/`.

![Genie answering a question about the LLM triage](docs/screenshots/09-genie.png)

Checked against known answers: Genie returned 93.5% of fraud value flagged on the test window and 402 released
alerts with 18 frauds, the same numbers as the evaluation and the dashboard.

---

## Repository layout

```
databricks.yml            bundle: artifacts, variables, dev/prod targets
resources/                schemas + volume, pipeline, job
src/pipeline/             Lakeflow sources: bronze.sql, silver_transactions.py, customers.sql
src/pipeline/             ... gold_features.sql, gold_scoring.py (model inside the pipeline)
src/fraud_lakehouse/      Python package (wheel): timeline, split, customer CDC generator, replay
src/fraud_lakehouse/ml/   features, cost metrics, MLflow pyfunc model, training job, chart styles
src/fraud_lakehouse/llm/  triage and dispute prompts (versioned), JSON schemas, LLM jobs, amount parser
src/fraud_lakehouse/disputes.py  synthetic multilingual dispute generator + ground truth
scripts/                  download, prepare and upload the data
tests/                    pytest unit tests
dashboards/               AI/BI dashboard (queries, generator, .lvdash.json) and the HTML report
genie/                    Genie space definition and its curated view
src/fraud_lakehouse/governance.py  PII classification and column masks
src/fraud_lakehouse/llm/evals/     versioned evaluation baseline
.github/workflows/ci.yml  lint, tests, bundle validate/deploy
```

---

## How to run

Requirements: [uv](https://docs.astral.sh/uv/), the [Databricks CLI](https://docs.databricks.com/dev-tools/cli/),
a Databricks workspace (the [Free Edition](https://www.databricks.com/learn/free-edition) works) and a Kaggle API token.

```bash
# 1. data: download PaySim, split it into hourly files, generate customers and disputes
uv sync --extra data
uv run python scripts/download_paysim.py
uv run python scripts/prepare_data.py --source data/raw/PS_20174392719_1491204439457_log.csv
uv run python scripts/prepare_disputes.py --source data/raw/PS_20174392719_1491204439457_log.csv

# 2. workspace, once: a catalog (SQL editor) and a group whose members see PII
#    CREATE CATALOG fraud_lakehouse;
databricks groups create --display-name pii_readers   # then add the identity that runs the jobs

# 3. deploy everything (schemas, volume, pipeline, jobs, dashboard) and upload the hourly files
databricks bundle deploy -t prod
scripts/upload_to_volume.sh fraud_lakehouse landing

# 4. replay the month and run the pipeline, then train and promote the model
databricks bundle run -t prod fraud_hourly --params hours=743
databricks bundle run -t prod fraud_train

# 5. the next hourly run scores with @champion, triages alerts, extracts disputes and applies the masks
databricks bundle run -t prod fraud_hourly --params hours=1

# 6. evaluate the triage prompt against the baseline (fails on a regression)
databricks bundle run -t prod fraud_genai_eval

# 7. Genie: create the space once, then keep it in sync with genie/
databricks genie create-space <warehouse_id> "$(python3 genie/space.py)" --title "Fraud AI Lakehouse"
scripts/deploy_genie.sh <warehouse_id> <space_id>
```

Tests: `uv run pytest`

---

## Roadmap

- [x] Data preparation, synthetic customer CDC, hourly replay
- [x] Bundle with dev/prod targets, wheel artifact, CI
- [x] Bronze, silver with expectations and quarantine, SCD2 customer dimension
- [x] Point-in-time features
- [x] LightGBM model with MLflow, `@champion` scoring inside the pipeline, champion/challenger job
- [x] LLM alert triage with `ai_query`: structured output, grounding check, prompt-versioned cache, cost tracking
- [x] LLM extraction of free-text disputes (4 languages), matching to transactions, feedback labels
- [x] Genie space over a curated view (instructions and sample questions as code)
- [x] MLflow GenAI evaluation with a regression gate on prompt changes
- [x] PII governance: classification tags and column masks in Unity Catalog
- [x] AI/BI dashboard: fraud, model performance, data quality

Possible next steps, deliberately left out: retraining on *investigated* feedback labels (it needs a simulated
investigation outcome), drift monitoring panels, and an investigator agent with tool calling and vector search.

---

## Data credit

PaySim: E. A. Lopez-Rojas, A. Elmir and S. Axelsson, "PaySim: A financial mobile money simulator for fraud
detection", 28th European Modeling and Simulation Symposium (EMSS), 2016. Dataset published on Kaggle by
Edgar Lopez-Rojas.
