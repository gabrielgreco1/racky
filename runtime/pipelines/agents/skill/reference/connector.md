# connectors/<app>/
connector.json: {"racky": 1, "app": "<folder>", "title", "logo": "logo.svg", "kind": "app", "about", "hosts": ["api.example.com"], "auth", "settings", "asks": {"every": "15m"},
  "gives": {"orders": {"key": ["order_id"], "fields": {"order_id": {"from": "id", "type": "id", "needed": true}, "total": {"from": "amount.value", "type": "money"}}}}, "docs": ["<official pages>"]}
- `hosts`: the only addresses the code can reach.
- `docs`: where you read how it works. For a website, the page that shows the data too, with its whole address and inside `hosts`: when the site changes, a repair opens that page to see what is there now.
- `auth`, the first one that the app has: {"provider": "google", "scopes": [...]} for a sign-in Racky knows · {"oauth": {"authorize": "https://...", "token": "https://...", "scopes": [...], "where": "<page where the person creates the app>",
  "rotates": true}} for any other app with OAuth (`rotates`: the refresh token changes at each use) · {"fields": [{"name": "key", "title", "secret": true, "where": "<page of the key>"}], "send": {"headers": {"Authorization": "Bearer {key}"}}} ·
  {"session": {"start": "https://.../login"}} for a website with a login. Ask only for the scopes you use, and only to read.
- `gives`: `from` is a path with dots, [0] and | for alternatives. Types: id, text, name, email, phone, money, number, integer, percent, boolean, date, time, url, country, currency, document, json.
  The app gave a field a new name? Keep the old one too: "from": "delivered_on | delivered_at". Rows from before still arrive, and a renamed field never breaks what works.
  A date like 03/04 or a number like 1.234 needs "day_first" or "decimal" in the field.
connector.py: only what JSON cannot say. It returns what the app sent, as it came: `gives` names and cleans.
  def test(ctx): one cheap call that proves the sign-in; returns {"account": "..."}.
  def fetch(ctx): one page per yield: yield {"orders": [...]}. ctx.cursor is where it stopped last time (None the first time); set it BEFORE each yield. ctx.config, ctx.values.
  The app tells you that something was deleted (a status, a list of deleted ones)? Yield it with "_deleted": True and its key: {**order, "_deleted": order["status"] == "deleted"}. Racky takes that row out of the final table.
  ctx.http.get(url, params={...}, headers={...}) -> .json(), .text, .headers, .status. It signs, waits and tries again by itself. Never import another HTTP library.
samples/<table>.json: a list of raw items, as the app sends them, with invented people at example.com.
samples/calls.json: the calls your fetch makes, with the answers the official docs show, so that Racky can run fetch before anybody signs in:
  [{"method": "GET", "url": "https://api.example.com/v1/orders?page=1", "status": 200, "body": {...}}]. Every parameter must be the same ("*" matches any value). For a POST (GraphQL), "sent": {"variables": {"after": null}} compares what the body must have. Equal calls are answered in the order of the file. A call that is not in the file stops, so write the last page too.
Logo: a site made with --site already has its own, or none can be had: leave it. An app: racky pipeline logo <app> --from <its official page, or the picture itself>. Never draw one. No official one? Leave it out and say it in your report.
Order: racky pipeline connector check <app>, then racky pipeline connector try <app>.
