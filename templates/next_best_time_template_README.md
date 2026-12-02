# Next Best Time — upload template

One row per customer. Keep the header row exactly as it is.

## Columns

| Column | Role | Type | Description |
|---|---|---|---|
| `customer_id` | primary key | string | Unique customer identifier. Never used as a feature. |
| `snapshot_date` | time | date | Date the features describe the customer as of. |
| `best_hour` | feature | integer | Historical peak engagement hour (0-23) |
| `opens_last_30d` | feature | integer | Total message opens in the last 30 days |
| `clicks_last_30d` | feature | integer | Total link clicks in the last 30 days |
| `marketing_opt_in` | consent | boolean | Customer agreed to marketing contact. Rows that are false are suppressed. |
| `last_contacted_at` | contact | date | Date of the last marketing contact (blank if never) |
| `engaged_in_hour` | target | integer | Target: 1 if customer engaged in the target window, else 0. |

## Required

- `customer_id` — the primary key: it identifies each row and is never used as a feature.
- `engaged_in_hour` — the target: required for training, leave blank when scoring.

## Limits

At least 1,000 rows and 200 positive examples; maximum file size 2048 MB.
