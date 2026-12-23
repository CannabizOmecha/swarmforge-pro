# Inquiry-to-Revenue Measurement Contract

## Purpose

This is the minimum measurement contract for a local-business growth pilot. It measures inquiry handling and observed outcomes without pretending that missing CRM data means a failed lead. It is a reporting primitive, not a CRM integration and not proof that an intervention caused a change.

## Required record

One record per unique inquiry, with a stable inquiry ID, source, timezone-aware inquiry timestamp, explicit observation state for response, qualification, appointment and sale, stage timestamps when the event occurred, cash collected, refunds, staff minutes and one three-letter currency code.

Unknown is a first-class state. Use unknown when the business cannot verify the outcome. Use not_responded, not_qualified, not_booked or lost only when the relevant outcome was actually checked. Do not backfill unknowns as negative outcomes.

## Metric definitions

- Response rate = responded / inquiries with a known response outcome.
- Response latency = elapsed seconds from inquiry to first response; report median and nearest-rank p90 for responded inquiries.
- Qualification rate = qualified / inquiries with a known qualification outcome.
- Appointment rate = booked / qualified inquiries with a known appointment outcome.
- Close rate = won / qualified inquiries with a known sale outcome.
- Net cash collected = recorded gross cash collected minus recorded refunds.
- Staff time = sum of recorded staff minutes.

Every rate is accompanied by its observed denominator and unknown count. A rate with no observed denominator is null, not zero. Appointment and close rates use qualified leads only. Revenue is cash collected, not quoted value, pipeline value or projected lifetime value.

## Cohort and attribution rules

Compare equivalent, explicitly dated cohorts and disclose sample size, source mix, seasonality, promotions, pricing changes, duplicate handling and missing-data coverage. Keep lead source and cohort definitions stable. This report does not establish causal lift. Use a controlled experiment or a clearly qualified before/after analysis before making an incremental-revenue claim.

## Safety and privacy

Use only records the business has authorized us to process. Prefer pseudonymous inquiry IDs and aggregate reporting; do not place names, phone numbers, email addresses or message contents in this analytics layer. Customer-facing replies, pricing, promises and commitments remain human-approved until a separate release gate explicitly authorizes a bounded workflow.

## Release status

The module is deterministic and intended for offline tests and approved data exports. No CRM, phone, email, calendar, billing or production integration is included in this increment.
