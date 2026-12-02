# Feature inventory: v1 + v2 (for the redesign)

Mark each row **Keep / Drop / Later**. IDs are for reference in discussion.
v1 = `ui/` (team runs the *campaigns* sidebar shell: Overview · Campaigns · Data · Configurations).
v2 = `ui/v2/` "Autonomy" (Connect → Goal → Plan → Live → Proof).

## A. Account & access (v1)
| ID | Feature | Where today | Notes |
|---|---|---|---|
| A1 | Sign in / sign out | `#/signin` | only when sign-in is on |
| A2 | Change password | `#/account` (user menu) | |
| A3 | User menu (name, role, "Show technical details" switch) | top bar | |
| A4 | Users & roles (Admin, Analyst, Approver, Viewer) | `#/admin/users` | role-gated controls shown disabled with reason |
| A5 | Audit log (filters, CSV export) | `#/admin/audit` | |
| A6 | Client picker (multi-company) | header | dead: `SINGLE_COMPANY=true` |

## B. Home
| ID | Feature | Where today | Notes |
|---|---|---|---|
| B1 | Overview: needs-your-attention (≤5 items, one action each) | `#/overview` | |
| B2 | Overview: value proven to date | `#/overview` | |
| B3 | Overview: live campaigns + "+ New campaign" | `#/overview` | |
| B4 | First-visit checklist | `#/overview` | |
| B5 | Classic home: goal/use-case cards | `#/` (classic only) | duplicate home |
| B6 | v2: sized opportunities ("1,900 customers drifting, handle them?") | v2 `#/goal` | idea to borrow |
| B7 | v2: Getting-started safe path (steps lit from real data) | v2 `#/start` | idea to borrow |

## C. Data
| ID | Feature | Where today | Notes |
|---|---|---|---|
| C1 | Data page: all sources + uploads, health, last refresh | `#/data` | |
| C2 | Connections: add / test / edit / delete (step-by-step test report, write-only secrets) | `#/connections/*` | duplicated by C1 |
| C3 | Pick a table from a connection | inside Setup & DQM | |
| C4 | Upload prepared file (CSV/Excel/Parquet) + template download | Setup step 1 | |
| C5 | Upload notes (what intake fixed) | under every upload | |
| C6 | Build from raw tables (Sources → Mapping → Features → Build) | Setup step 1 panel | no route of its own |
| C7 | Data request kit / readiness reports (PDF) | `#/pilot/kit` | |
| C8 | v2: Shopify / Klaviyo connect, Sync now, sync state in words | v2 `#/connect` | |
| C9 | v2: "How messages go out" channel readiness + sending health | v2 `#/connect` | |

## D. Data quality
| ID | Feature | Where today | Notes |
|---|---|---|---|
| D1 | Data Quality Manager chat (checks, fixes w/ Undo, questions, doubts, goal fit) | `#/data/check` | also mounted in Setup & wizard |
| D2 | DQM plan & evidence (funnel, "3 things to check") | `#/data/check` | |
| D3 | "I don't know → Who would know?" with copyable message | DQM | |
| D4 | DQM review + single Approve → choose goal / start campaign | DQM | |
| D5 | Things we checked / too-good-to-be-true alarm | run Model page | |
| D6 | Ask your data (chat over the file) | run Data page | needs AI |

## E. Campaigns (core flow)
| ID | Feature | Where today | Notes |
|---|---|---|---|
| E1 | Campaigns list | `#/campaigns` | |
| E2 | New campaign wizard: Goal → Customers (DQM) → Audience & Review → Approve & download → Send | `#/campaigns/new/*` | |
| E3 | Campaign run progress | `#/campaigns/run/<id>` | |
| E4 | Campaign page: Overview tab | `#/campaigns/<id>/overview` | |
| E5 | Campaign page: Audience tab + contact-list download (held until model approved) | `.../audience` | |
| E6 | Campaign page: Results tab (upload outcomes, measure, refresh list, Proof Pack) | `.../results` | |
| E7 | Campaign page: Technical tab | `.../technical` | |
| E8 | Plan the test (sample-size slider, register plan, early look) | `#/campaigns/<id>/plan` | |
| E9 | Arbitration conflicts card | Results | |
| E10 | v2: goal typed in plain words, read back ("we read $5,000 as budget…") | v2 `#/goal` | idea to borrow |
| E11 | v2: Plan in plain words + "Rules it can never break" + "When it pauses itself" | v2 `#/plan` | idea to borrow |
| E12 | v2: Messages with AI editor verdict | v2 `#/plan` | |
| E13 | v2: Autonomy dial Shadow → Approve each batch → Autopilot | v2 `#/plan` + top badge | idea to borrow |

## F. Goals / models (power-user path)
| ID | Feature | Where today | Notes |
|---|---|---|---|
| F1 | Goal Setup: DQM mode or Manual mode | `#/uc/<goal>` | overlaps E2 |
| F2 | Target / problem type, train vs score, cost estimate | `#/uc/<goal>` | |
| F3 | Advanced settings (8 stages, 45 fields) | behind technical switch | |
| F4 | Running page (progress, Cancel run) | `#/uc/<goal>/run/<run>` | |
| F5 | Results page (verdict, download contact list, Data/Model/Output/Measure blocks) | same | |
| F6 | Run Data page (profile, class balance, lineage) | `#/uc/<goal>/data` | technical |
| F7 | Run Model page (quality sentence, feature importance, SHAP) | `#/uc/<goal>/model` | technical |
| F8 | Run Output page (scored rows w/ reasons, treat list, drift notes) | `#/uc/<goal>/output` | technical |

## G. Approvals & operations
| ID | Feature | Where today | Notes |
|---|---|---|---|
| G1 | Waiting for approval (challenger vs champion, approve/reject w/ reason) | `#/approvals` | no nav home in campaigns shell |
| G2 | Model health alerts (drift, performance, failed jobs, "I'm on it") | `#/monitoring/alerts` | |
| G3 | Schedules (recurring refresh, run now, pause) | `#/monitoring/schedules` | |
| G4 | Contact lists waiting for results (upload outcomes) | `#/monitoring/runs` | overlaps E6 |
| G5 | Draft a plan (agentic planner) | Results | dead: flag off |
| G6 | v2: batch approval ("56 customers: 46 email, 10 WhatsApp", expected profit/spend) | v2 `#/live` | idea to borrow |
| G7 | v2: exceptions-only Inbox, one sentence + one button | v2 top bar | idea to borrow |
| G8 | v2: big global Pause/Resume + "Paused itself" badge | v2 top bar | idea to borrow |
| G9 | v2: Live activity feed with "Why" per decision + left-alone reasons | v2 `#/live` | |
| G10 | v2: Customer side panel (habits, timing, options weighed) | v2 `#/live` | partly mock |

## H. Measurement & reports
| ID | Feature | Where today | Notes |
|---|---|---|---|
| H1 | Measure step on a run (upload outcomes, effect, learn who to contact next) | run Results | one of ~5 measure paths |
| H2 | Uplift workbench (Qini, gain by tenth, What-if, segments, treat list) | `#/uplift/*` | |
| H3 | Campaign results (uplift verdict) | `#/campaign/<uc>/<run>` | duplicate |
| H4 | Check a past campaign (3-step audit) | `#/reports/check` (= `#/audit`) | duplicate |
| H5 | Model reports | `#/reports/models` | |
| H6 | Results report PDF | `#/pilot/view/results/<uc>` | |
| H7 | Value Proof Pack / Programme summary / Value in ₹ | `#/reports/*`, `#/pilot/*` | frozen |
| H8 | Costs (monthly spend, FX rate) | `#/cost` | |
| H9 | v2: Proof verdict first (Real / Not sure / Losing / Too early) with ranges | v2 `#/proof` | idea to borrow |
| H10 | v2: "Copy summary" for stakeholders | v2 `#/proof` | |

## I. Generative AI
| ID | Feature | Where today | Notes |
|---|---|---|---|
| I1 | Document assistant | `#/generative/assistant/<uc>` | needs AI |
| I2 | Root-cause notes | `#/generative/rca/...` | needs AI |
| I3 | Campaign copy | `#/generative/copy/...` | needs AI |
| I4 | AI service connection | 3 screens: `#/settings/ai`, `#/connections/ai/*`, `#/generative/connection` | duplicate |
| I5 | v2: brand-voice approval from 3 sample messages | v2 `#/start` | |

## J. Privacy & compliance
| ID | Feature | Where today | Notes |
|---|---|---|---|
| J1 | Consent lookup | `#/privacy/consent` | Admin |
| J2 | Erasure request | `#/privacy/erasure` | Admin |
| J3 | Access request | `#/privacy/access` | Admin |
| J4 | Retention (dry run, then apply) | `#/privacy/retention` | Admin |

## K. Help & settings
| ID | Feature | Where today | Notes |
|---|---|---|---|
| K1 | Guided tour | Help menu | |
| K2 | Feedback dialog | Help menu | |
| K3 | Glossary + "What does this mean?" popovers | Help menu | |
| K4 | What's new | Help menu | |
| K5 | Configurations page (services, admin, ~15 "More tools" links, About) | `#/settings` | dumping ground today |
| K6 | Sample-data chip / demo mode | header | |
| K7 | v2: Operator raw-JSON screen | v2 `#/operator` | internal |

## Why it feels misaligned today (summary)
1. Two shells (classic top bar / campaigns sidebar) with a redirect table between them.
2. Two homes (`#/` vs `#/overview`).
3. Three places for campaigns/results (`#/results`, `#/campaigns`, `#/monitoring/runs`) plus `#/campaign/...`.
4. ~5 ways to measure a campaign (H1, H3, E6, E8, G4).
5. Reports duplicated (H4 twice; pilot hub vs reports; frozen packs still listed).
6. Data quality has 4 doors; data sources in 2 places; AI service has 3–4 screens.
7. Two model-setup paths (wizard E2 vs Goal Setup F1).
8. Daily features (approvals, alerts, contact lists) buried in Configurations "More tools".
9. Dead code still shipped (client picker, industry chooser, agentic, old nav slots).
10. Per-module styles, breadcrumbs, tabs built differently in each module.
