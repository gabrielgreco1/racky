# In a cloud
- `racky pipeline look aws`: the account, the region to use (write it in pipeline.json), what already exists.
- The table of the place itself: athena (AWS), bigquery (Google Cloud), azure_sql (Azure). Nothing on this Mac can be reached from there.
- A source with a webhook: "start": {"webhook": true, "every": "6h"}. The webhook brings each order at once; `every` brings the first data on the first day and whatever a webhook lost.
- Where a step runs: `racky pipeline where <node> function|job|browser --why "<reason>"`. function (up to 10 minutes) is the usual and needs no command. job = longer. browser = only when the page gives the data in no other way.
- `racky pipeline plan`: every queue, function, clock and permission, with the price. Nothing exists until the person approves.
