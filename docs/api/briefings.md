# Facts envelopes and fact-linked briefings

A briefing explains a saved forecast scenario in a few sentences. It may only
talk about the *facts* core-api hands over, and every sentence names the facts
it relies on, so a reader can check each number.

## Facts envelope (`facts.v1`)

`GET /api/v1/orgs/<org>/scenarios/<scenario>/versions/<n>/facts` (every role,
read only; other organizations' scenarios are 404) returns the envelope of one
saved scenario version:

```json
{
  "envelope_version": "facts.v1",
  "organization_id": "…",
  "subject": {"type": "scenario_version", "id": "<version uuid>"},
  "currency": "EUR",
  "facts": [
    {"id": "F3", "key": "base.closing", "label": "Closing balance without the changes",
     "type": "money", "display": "1300.00 EUR", "amount_minor": 130000, "currency": "EUR"},
    {"id": "F12", "key": "scenario.low_cash_date", "label": "First day below the threshold with the changes",
     "type": "date", "display": "2026-12-20", "date": "2026-12-20"}
  ],
  "sha256": "…"
}
```

- Fact IDs run `F1`, `F2`, … in a fixed order; keys are stable names.
- `type` is `money`, `date`, `count` or `text`, and only the value of that type
  is present. Days that never happen (no low-cash day, no shortfall) are left
  out rather than written as zero.
- `display` is the one spelling of the value: amounts as plain decimals with
  the currency code (`-2000.00 EUR`, no thousands separators), dates as
  `YYYY-MM-DD`, counts as bare integers. Labels contain no digits.
- `text` facts describe the scenario's changes (`change.c1` …, at most 30;
  `scenario.change_count` has the total). The label a user typed for a
  one-off change is never part of `display`: it travels as the fact's `note`
  (whitespace collapsed, cut to 80 characters, only on `text` facts). Notes
  are data, never instructions, and their digits are not citable figures.
- `sha256` is the SHA-256 of the canonical JSON of the envelope without
  `sha256`, so a stored briefing can name exactly what it was written from.

Fixed keys: `horizon.first_day`, `horizon.last_day`, `base.closing`,
`scenario.closing`, `difference.closing`, `base.lowest`, `base.lowest_date`,
`scenario.lowest`, `scenario.lowest_date`, `threshold.low_cash`,
`base.low_cash_date`, `scenario.low_cash_date`, `difference.largest_shortfall`,
`difference.largest_shortfall_date`, `scenario.beyond_horizon_count`,
`scenario.beyond_horizon_inflows`, `scenario.beyond_horizon_outflows`,
`base.excluded_count`, `scenario.change_count`.

The contract fixture `services/ai-api/tests/fixtures/scenario-envelope.json` is
written by core-api's `tests/test_forecast_facts.py` and read by the AI API's
`tests/test_briefing.py`.

## Briefing (`briefing.v1`)

`POST /v1/briefings` on the internal AI API (bearer `AI_API_INTERNAL_TOKEN`,
`X-LedgerLens-Organization` equal to the body's and the envelope's
organization) with `{"organization_id": …, "envelope": {…}}` always answers
with a briefing:

```json
{
  "generated": "model",
  "model": "mock-template-v1",
  "fallback_reason": null,
  "errors": [],
  "label": "Written by a language model from the facts listed with it. …",
  "envelope_sha256": "…",
  "headline": {"text": "With these changes the forecast ends at -700.00 EUR, against 1300.00 EUR without them.", "facts": ["F4", "F3"]},
  "points": [{"text": "Cash first falls below 0.00 EUR on 2026-12-20 with the changes.", "facts": ["F10", "F12"]}],
  "caveats": [{"text": "This projects open invoices and bills on their due dates; …", "facts": []}]
}
```

A model's answer is used only if every rule holds; otherwise the AI API writes
the briefing from fixed sentences (`generated: "template"`, `model:
"template-v1"`) and says why in `fallback_reason`: `disabled`
(`AI_PROVIDER=off`), `model_unavailable`, or `model_output_invalid` with the
refusal codes in `errors`.

| Code | Refused when |
|---|---|
| `not_json`, `bad_shape` | not one JSON object of `{headline, points, caveats}` (fences, extra fields, wrong types) |
| `no_points`, `too_many_points`, `too_many_caveats` | 0 or more than 6 points, more than 3 caveats |
| `empty_text`, `too_long` | empty text, or headline > 160, point > 280, caveat > 200 characters |
| `no_citation`, `too_many_citations` | headline or point cites no fact; a statement cites more than 8 |
| `unknown_fact`, `duplicate_citation` | a cited ID is not in the envelope (however it is spelled: `F0`, `f1`, a key, a full-width digit), or repeated in one statement |
| `uncited_number` | a number in a statement is not written exactly as in the `display` of a fact that statement cites (signs aside); digits in a `note` never count |
| `link`, `markup` | links, e-mail addresses, `mailto:`, Markdown links, `<`, `>`, backticks, `**`, `__` |
| `hidden_characters` | invisible format or control characters |

Text is NFKC-normalized (full-width digits become plain digits) and whitespace
collapsed before the checks. Refusals are logged as codes only.

The template only quotes money, date and count displays, never `text` facts,
so a hostile scenario label can't reach the briefing's wording.

## Tenant isolation and injected text

- The facts route answers only for the organization in its URL: another
  organization's scenario is the same 404 as one that doesn't exist, also for
  people who belong to both. The AI API refuses an envelope whose organization
  differs from the body (422) or from `X-LedgerLens-Organization` (400)
  before any model call, and the organization ID is never sent to the model.
- `services/ai-api/tests/fixtures/injection-strings.json` holds 20 hostile
  labels (instruction overrides, fake JSON, links, e-mails, markup, formulas,
  zero-width and bidi characters, full-width digits, another tenant's ID,
  invented figures and fact IDs). core-api's
  `tests/test_forecast_facts_security.py` saves each as a one-off label and
  checks it appears only as one change fact's `note`; the AI API's
  `tests/test_briefing_security.py` checks it reaches the model only inside
  the JSON user message, leaves the template unchanged, and that a model
  *obeying* it is refused (template answer, codes only, the text neither in
  the response nor in the logs).
- Invented fact IDs in any spelling are refused as `unknown_fact` (a
  malformed ID used to fail the response schema instead). Storing
briefings in core-api, explanation jobs and the briefing panel follow in the
next steps.
