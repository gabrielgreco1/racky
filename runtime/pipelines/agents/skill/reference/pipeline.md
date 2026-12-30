# pipeline.json
{"racky": 1, "name": "late-orders", "place": "mac", "zone": "America/Sao_Paulo", "mode": "live", "about": "One sentence.",
 "nodes": [
  {"id": "shop", "kind": "source", "connector": "shopify", "connection": "shopify-acme", "start": {"every": "15m"}, "tables": ["orders"], "keep": true},
  {"id": "prices", "kind": "source", "connector": "imap", "connection": "mail-acme", "start": {"every": "5m"}, "tables": ["attachments"], "keep": true, "key": ["sku", "valid_from"],
   "add": {"attachments": {"sku": {"from": "data.sku", "type": "id"}, "price": {"from": "data.price", "type": "money"}, "valid_from": {"from": "data.valid_from", "type": "date", "day_first": true}}},
   "config": {"from": "*@supplier.example", "attachments": ["csv", "xlsx"], "start_from": "60d"}},
  {"id": "one-table", "kind": "step", "after": ["shop", "prices"], "code": "steps/one_table.py", "function": "one_table", "text": "price and shipment of each order"},
  {"id": "looks-right", "kind": "check", "after": ["one-table"], "rules": [{"rule": "above", "field": "total", "value": 0, "title": "total above zero"}]},
  {"id": "orders", "kind": "destination", "after": ["looks-right"], "connector": "postgres", "connection": "db-acme", "config": {"table": "orders"}, "key": ["order_id"]}],
 "alerts": {"late": {"from": "orders", "when": [...], "text": "..."}}}
- id: 3 to 40 lowercase letters, numbers and "-". Sources have no "after"; everything else has.
- `connection` is a name you choose, one per account: `mail-acme`. Two nodes of the same account share one name.
- `zone` was written by Racky: "today", "late" and the day of an order are counted there. A cloud needs "region": the one that `racky pipeline look` says. This Mac has no region and no webhook.
- `tables`: a ready app has several (Shopify: orders, customers, refunds). Name only the ones you need: what you name is what comes, and all of it goes to the next node.
- `add`: a column the ready app has not named yet. `from` is a path in the raw row that `racky pipeline apps <app>` prints. The columns of a file that came by e-mail are in `data`: name here each one you use, with every name seen so far, and
  `"needed": true` only on what says which row it is (a file often ends with a line of totals, and Racky notices by itself when any other column stops coming): `"sku": {"from": "data.Code | data.CODE", "type": "id", "needed": true}`. When the sender renames a column Racky holds those rows and has it fixed. Never look inside `data` in a step: there the rows would vanish and nobody would know.
- Not in the raw row either (the items of a Shopify order, for example)? `racky pipeline connector new shopify` puts a copy of the ready connector in connectors/shopify/, with its logo and samples, and this pipeline uses the copy.
  Give that folder to one racky-pipeline-connector and say what is missing. Never start a second connector from zero for an app that Racky has.
- `key` on a source says what tells one kept row from another. Without it, the key of the table.
- Row checks: present, above, below, between, one_of, matches, type. Only in "mode": "runs": unique, rows_at_least, rows_within, fresh, total_within.
