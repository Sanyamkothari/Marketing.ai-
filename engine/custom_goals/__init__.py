"""Custom goals: a goal a customer writes in their own words (design: "Custom Goals — Design", v1 prototype).

The v1 prototype supports one kind of goal: will (or will not) a customer do something again within N days, read from
an order or activity log. The flow has three steps, each its own module:

* `draft`  - the words become a structured draft (pass 1), and ready-made goals that already fit are offered.
* `ground` - the draft meets the customer's file (pass 2): which columns it uses, how many customers match, how often
  the outcome happened, and what to change when there is too little to learn from.
* `build` and `store` - on the person's approval, a per-customer table is built at a snapshot date and the goal is
  saved as an ordinary goal file under `<data_dir>/custom_goals/`, so the usual campaign run trains it.

The AI never decides: in v1 the draft is built by rules, the numbers by code, and a person approves one sentence.
"""
