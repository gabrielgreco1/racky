# steps/<name>.py
def one_table(row, ctx):       # one row at a time. Return a row, a list of rows, or None to drop it. Name it `rows` to receive the whole batch
    ...
- One row at a time is safer: ctx.stop("why") holds only that row and the others go on. With `rows` they are all held together.
- Every row has `_source` (node id) and `_table`. Names starting with "_" are Racky's: never write a column with them.
- What the app deleted never reaches your code: its connector marks it with "_deleted" and Racky takes the row out of the table. If another kept source still has a row with the same key, that one comes to your code again: return None when the order itself is gone. A row you drop with None is only not written: one that is already in the table stays there.
- `ctx.rows("prices")` = the current rows of a source with "keep": true. One of THOSE that you cannot read: leave that column empty and ctx.log it. Never stop an order because of another row.
- A column that changes with the clock ("is it late?") needs this line, or it stays as it was when the order arrived. Write it on every run, before `return`:
  `ctx.again(order["promised_date"])   # is_late changes by itself on that day`
  Racky sends the same row to this step again when that day is over. An empty or past date does nothing. Compare with the day of the run: `order["promised_date"] < ctx.day`, or for a time `order["promised_at"].timestamp() < ctx.now`.
  With `rows`, or for a row of ctx.rows(), say which row, before you change it: `ctx.again(order["promised_date"], order)`. Its source must be in the "after" of this step. `test` goes to those dates and shows what changes.
- Values arrive typed: Decimal, date, datetime (UTC). Never use float for money. `ctx.config` = the config of this node. `ctx.zone` = the time zone of the pipeline: use it to turn a time into a day, never write one in the code. `ctx.log("...")` shows in `test`.
- `from racky import clean`: clean.money("R$ 1.249,90", decimal=","), clean.date("23/12/26", day_first=True), clean.time, clean.phone, clean.email, clean.latest(rows, ["sku"], "received_at").
  A value that can be read in two ways raises clean.Unclear: look at more rows or say it in your report. Do not guess.
- The same code on two lines of one list, with two values: which one counts is a rule of whoever sends it. `racky pipeline show <source>` brings what the e-mail with the file says. Nothing there: say it in your report, so that the person is asked.
- No network, no files, no other program. Same input twice = same output twice.
Try it: racky pipeline test --until <node>. It uses samples/story.json for sources that are not ready yet. Your own cases: tests/step-<name>.json, run with --story.
