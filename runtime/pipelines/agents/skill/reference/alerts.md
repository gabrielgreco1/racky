# "Tell me when ..."
"alerts": {"late": {"from": "orders", "when": [{"rule": "passed", "field": "expected_at"}, {"rule": "not_one_of", "field": "status", "values": ["delivered"]}],
                    "every": "1h", "to": ["notice"], "text": "Order {order_id} is late since {expected_at:date}"}}
`from` = a destination. Rules: passed (a day with no hour passes on the next day; {"rule": "passed", "field": "ordered_at", "after": "5d"} = five days after it), one_of, not_one_of, empty, present, above, below. All of them must be true. Once per key; what was already late at the first reading comes in one notice with the count.
An order that was never shipped has no promised date, so that rule never sees it: it needs a second alert.
"notice" = the person sees it in Racky and on the Mac. Another channel = the id of a destination with "how": "append" (Slack, e-mail).
