# Next Best Channel — upload template

One row per customer. Keep the header row exactly as it is.

## Columns

| Column | Role | Type | Description |
|---|---|---|---|
| `customer_id` | primary key | string | Unique customer identifier. Never used as a feature. |
| `snapshot_date` | time | date | Date the features describe the customer as of. |
| `preferred_channel` | feature | string | Most responsive channel historically |
| `channel_clicks_30d` | feature | integer | Clicks on channel in last 30 days |
| `email_opens_30d` | feature | integer | E-mails opened in the last 30 days |
| `sms_replies_30d` | feature | integer | Text messages replied to in the last 30 days |
| `marketing_opt_in` | consent | boolean | Customer agreed to marketing contact. Rows that are false are suppressed. |
| `last_contacted_at` | contact | date | Date of the last marketing contact (blank if never) |
| `channel_engaged` | target | integer | Target: 1 if customer engaged with channel, else 0. |

## Required

- `customer_id` — the primary key: it identifies each row and is never used as a feature.
- `channel_engaged` — the target: required for training, leave blank when scoring.

## Limits

At least 1,000 rows and 200 positive examples; maximum file size 2048 MB.
