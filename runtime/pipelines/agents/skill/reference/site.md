# A website without an API
Read guide connector first: the folder is the same, with "kind": "site".
1. site <node> <address>: Racky opens the page with the person's sign-in and tells you what the page asked for: every request with its JSON. Nobody signed in yet? It says so: finish what does not depend on it and report. Most sites have an API behind the page. Use it: no browser, faster, cheaper.
2. Behind a sign-in: "auth": {"session": {"start": "<sign-in page>"}}. The person signs in once, in a window of Racky. You never see the password. ctx.http already sends the session, only to `hosts`.
3. Only when there is no request with the data: "runs": "browser" on the node, and `with ctx.browser() as page:` (Playwright).
4. Put the page that shows the data in `docs` of connector.json, also when the code only calls the request behind it.
Slow down for the site, never pass a captcha, never create an account.
