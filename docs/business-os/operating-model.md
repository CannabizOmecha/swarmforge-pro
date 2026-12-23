# Evidence-Driven Business Operating System

**Purpose:** turn market evidence into customer value and collected contribution profit, using bounded AI agents for research, planning, production, testing and measurement.

**Implementation boundary:** this is the target operating model. The deterministic opportunity scorer in the business package is the first code increment. The rest is a staged roadmap, not a claim that autonomous research, outreach, product delivery or revenue integrations already exist.

## 1. First-principles objective

A business repeatedly solves a sufficiently important customer problem in exchange for more value than it consumes. Optimize for a verified customer problem and buyer, measurable customer outcome, collected revenue, positive contribution after direct delivery/acquisition/risk costs, repeatable delivery, and safe cash flow. Agent count, token volume, research pages, generated code and task completion percentages are diagnostics—not business outcomes.

## 2. Closed-loop operating cycle

Observe -> Discover -> Research -> Score -> Validate -> Design -> Build -> Verify -> Offer -> Deliver -> Measure -> Improve -> Observe.

Each stage produces a versioned artifact and evidence record. A model assertion alone cannot complete a stage.

| Stage | Agent work | Required artifact | Exit condition |
|---|---|---|---|
| Observe | Analyze approved CRM, analytics, support and operations data | Baseline + data coverage statement | Source, date range, missingness and permissions recorded |
| Discover | Identify costly, frequent, underserved jobs-to-be-done | Opportunity cards | Buyer, problem, workaround and consequence specified |
| Research | Gather competitor, pricing, demand and regulatory evidence | Source ledger + market map | Sources dated; conflicts and confidence logged |
| Score | Rank opportunity attractiveness and economics | Deterministic scorecard | Factors evidenced; unknowns remain unknown |
| Validate | Draft interviews, offer and pricing experiments | Experiment protocol | Falsifiable hypothesis, metric, sample, stop rule and approvals defined |
| Design | Convert validated needs into a narrow offer | Offer spec + acceptance tests | Buyer, promise, scope, exclusions, price hypothesis and delivery cost defined |
| Build | Implement minimum repeatable workflow | Versioned artifact | Scope traces to validated requirements |
| Verify | Run tests, adversarial checks and independent review | Test report + evidence manifest | Fixed criteria pass; no self-approval |
| Offer | Prepare proposal and sales materials | Approval-ready sales packet | Claims trace to evidence; human approves outreach/commitments |
| Deliver | Execute approved customer workflow | Delivery record | Consent, quality, escalation and support requirements met |
| Measure | Reconcile CRM, billing, refunds, costs and outcomes | Unit-economics report | Actual cash and direct costs reconciled to source records |
| Improve | Compare change against fixed baseline | Experiment report + rollback plan | Change wins predeclared metric without violating guardrails |

## 3. Opportunity model

The initial scorecard uses problem severity (20%), financial value (20%), frequency (15%), willingness to pay (15%), time to value (10%), market access (10%), repeatability (5%) and defensibility (5%). These are initial hypotheses, not universal constants. Calibrate them against paid validation, retention, contribution margin and delivery outcomes.

Each factor is rated 0-5 and must include at least one evidence reference. Missing evidence yields insufficient_evidence; it is not converted to zero. Evidence confidence is reported separately. A high score prioritizes research; it does not prove demand.

Contribution per won customer = revenue - direct delivery cost - acquisition cost - expected risk cost.

Expected value per qualified prospect = close probability x contribution per won customer - cost per qualified prospect.

All terms use one currency and clearly stated period. Prefer observed values; mark estimates. Do not scale negative-contribution offers.

## 4. First monetization wedge

Initial hypothesis: local service businesses lose revenue when inquiries are missed, answered slowly, poorly qualified or not followed up. A narrow service can capture inquiries, ask approved qualification questions, route them to a human, schedule follow-up and report outcomes. It must not make unsupported promises or impersonate an owner.

Sell outcomes in stages:
1. Paid diagnostic: map inquiry channels, response delays, handoff failures and conversion measurement.
2. Setup/implementation: configure one agreed workflow and baseline instrumentation.
3. Managed monthly service: monitor failures, improve routing and follow-up, report attributable outcomes.
4. Productized subscription: only after repeated delivery across paying customers proves common demand and support economics.

Do not set permanent prices from intuition. Research comparable offers, interview buyers, present transparent scope, test willingness to pay with real proposals, and compare collected revenue with delivery/acquisition cost. A prospect is not a customer until payment or a signed agreement is verified.

## 5. Self-improvement protocol

Every proposed change states the baseline version and metric; observed failure/opportunity and source; root-cause hypothesis and alternatives; proposed change; test population/duration; primary and guardrail metrics; stop conditions; independent evaluator; rollback method.

Run the smallest reversible test. Keep a change only if it beats the baseline on the predeclared metric, guardrails remain acceptable and evidence is reproducible. Inconclusive results retain the baseline. Agents may not rewrite metrics, acceptance criteria or safety policy after seeing results.

## 6. Separation of duties

Researcher gathers evidence but cannot certify its own claims. Builder creates artifacts but cannot approve its own release. Evaluator runs fixed tests independently. Red team searches for failure, manipulation, leakage and unsafe side effects. Portfolio judge recommends continue/revise/pause/retire using actual economics. Human owner approves external commitments and irreversible actions.

## 7. Autonomy boundary

Allowed inside a defined sandbox: read approved public sources, analyze authorized data, draft documents, create local code, run tests, simulate, compare results and prepare a pull request.

Requires explicit human approval: paid API usage beyond an approved cap, purchases, advertising spend, customer contact, publication, contracts, pricing commitments, personal-data disclosure, account changes, merges to protected branches, production deployments, destructive actions, security-policy changes and credential changes.

Agents cannot approve their own actions. Credentials are scoped, expiring and environment-separated. Default is deny; a goal statement does not grant permission.

## 8. Minimum business dashboard

Demand: qualified leads, source, buyer segment and interview evidence. Funnel: response time, contact rate, qualification, appointment and close rates. Customer value: outcome, time-to-value, retention, churn, refunds and complaints. Economics: cash collected, refunds, labor, model/tool cost, software/payment fees, contribution and runway. Quality: task success, false claims, escalations, incidents and recovery time. Evidence: source coverage, age, independent verification and unresolved conflicts.

Forecasts must never be displayed as actual revenue or model estimates as verified results.

## 9. Release gates

No paid customer workflow until buyer needs are validated; privacy/data handling is documented; deterministic and adversarial tests pass; human escalation works; costs are measured; rollback exists; and a human approves the offer and customer-facing operation.
