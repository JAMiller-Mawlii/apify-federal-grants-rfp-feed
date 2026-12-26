# Federal Grants & RFP Feed (Grants.gov)

**Run it on Apify Store:** [Federal Grants & RFP Feed](https://apify.com/unbiased_merganser/apify-federal-grants-rfp-feed). Start a run in the browser, schedule it daily, or call it from the Apify API.

Get live **US federal grant opportunities and forecasts** from Grants.gov as clean, normalized records. Filter by keyword, agency, status, and posting date, and export to JSON, CSV, Excel, or Google Sheets. No API key, no login, and no setup required.

Built by **Mawlii Digital**. Questions or custom data requests: **J.A. Miller**, [contact@mawlii.com](mailto:contact@mawlii.com).

## What this Actor does

- Searches the free, public Grants.gov search service (`https://api.grants.gov/v1/api/search2`).
- Enriches every hit with the public Grants.gov opportunity detail service so you get award amounts, categories, eligibility, and descriptions.
- Normalizes dates to `YYYY-MM-DD`, converts amounts to numbers, and removes empty placeholders such as `none` or `0`.
- Sorts results newest first, so a daily schedule always picks up the latest postings.
- Leaves out agency contact names, emails, and phone numbers, so records stay focused on the opportunity itself.

## Use cases

- Grant writers and consultants tracking new funding opportunities for clients.
- Nonprofits, universities, and small businesses watching specific agencies.
- GovCon and business development teams building opportunity pipelines.
- Researchers and analysts studying federal funding trends.
- Automated alerts: schedule a daily run with `postedWithinDays: 1` and send results to Slack, email, or a CRM through Apify integrations.

## Input

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `keyword` | string | empty | Search term, for example `workforce` or `clean energy`. |
| `agency` | string | empty | Agency code (`HHS`, `NSF`, `HHS-CDC`) or agency name (`National Science Foundation`). |
| `status` | array | `["posted", "forecasted"]` | Any of `posted`, `forecasted`, `closed`, `archived`. |
| `maxItems` | integer | `25` | Maximum records to return (1 to 5,000). |
| `postedWithinDays` | integer | empty | Only opportunities posted in the last N days. |
| `enrichDetails` | boolean | `true` | Add award amounts, category, instrument, eligibility, and description. |
| `includeDescription` | boolean | `true` | Include description text. |

Example input:

```json
{
  "keyword": "workforce",
  "status": ["posted", "forecasted"],
  "maxItems": 25,
  "postedWithinDays": 30
}
```

## Output

One dataset item per opportunity. See `sample_output.json` for real records captured from a live run.

```json
{
  "opportunity_id": "364471",
  "opportunity_number": "DE-FOA-0003666",
  "title": "Early Career Research Program (ECRP)",
  "agency": "Office of Science",
  "agency_code": "PAMS-SC",
  "top_agency": "Department of Energy - Office of Science",
  "category": "Science and Technology and other Research and Development",
  "status": "posted",
  "posted_date": "2026-12-22",
  "close_date": "2027-04-01",
  "award_ceiling": 2750000,
  "award_floor": 875000,
  "estimated_total_funding": 92500000,
  "expected_awards": 65,
  "funding_instrument": "Grant, Other",
  "assistance_listing_numbers": ["81.027", "81.031"],
  "url": "https://www.grants.gov/search-results-detail/364471",
  "source": "Grants.gov"
}
```

Field notes:

- `close_date` is the application due date for posted opportunities and the estimated application due date for forecasts.
- `estimated_synopsis_post_date` is filled only for forecasts.
- `award_ceiling` and `award_floor` are `null` when Grants.gov does not publish an amount.
- A run summary with the filters used and record count is saved to the key-value store under `SUMMARY`.

## Pricing

This Actor uses **pay-per-event** pricing: **$0.003 per grant record returned ($3.00 per 1,000 grants)**. You pay only for records you receive. Platform usage is included in the event price, and you can cap spending per run with the maximum cost setting in Apify Console.

| Event | Price |
| --- | --- |
| `grant-result` | $0.003 per record |

## Run locally

```bash
pip install -r requirements.txt
mkdir -p storage/key_value_stores/default
cp INPUT.example.json storage/key_value_stores/default/INPUT.json
python -m src
```

Results are written to `storage/datasets/default/` and `sample_output.json`. Local runs never charge events. If the Apify SDK is not installed, the Actor falls back to a plain local mode that writes the same files.

## Data source and fair use

All data comes from Grants.gov, the official US federal grants portal, through its public web services. Please keep scheduled runs reasonable. Always confirm deadlines and eligibility on the official opportunity page before applying.

## Support

Found a missing field or want a custom feed? Contact **J.A. Miller** at [contact@mawlii.com](mailto:contact@mawlii.com).

## Links

- Apify Store: [https://apify.com/unbiased_merganser/apify-federal-grants-rfp-feed](https://apify.com/unbiased_merganser/apify-federal-grants-rfp-feed)
- Support: J.A. Miller, Mawlii Digital, [contact@mawlii.com](mailto:contact@mawlii.com)
