# Which mode, and how two sources meet
live: each source runs on its own. A step receives only the NEW rows of the source that just spoke, never all of them.
runs: the whole pipeline runs at a time or by a trigger, one numbered run at a time.
In both, a source brings only what is new since last time. To look something up in another source, that source says "keep": true. Racky keeps its current rows
(one per `key`) and a step reads them with ctx.rows("<source id>"). Added "keep" to a source that already runs? Racky asks that app again from the start, once, so the old rows are there too.
A source that only has a webhook cannot be asked again: it keeps what arrives from then on.
Which source speaks first is luck, so a step works in both directions: an order that arrives looks up its price and its shipment; a price or a shipment that arrives
looks up its orders and sends them again, complete. `test` also runs everything in the opposite order and shows what changes.
An e-mail source starts from now. For a list that was already sent: "config": {"start_from": "60d"} (60 days back).
A column that changes with the clock: in live, `ctx.again(order["promised_date"])` in the step (see steps). In runs ctx.again is refused: give the source "keep": true and
write `def name(rows, ctx)` over `ctx.rows("<source id>")`, so every run looks at every row again.
The destination joins by `key`, column by column: a row that brings only {"order_id": ..., "status": ...} does not erase the other columns.
