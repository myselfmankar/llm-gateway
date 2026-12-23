# Design decisions

Answer each question in your own words: what was chosen, what else was possible, and what the choice costs.

## Streaming
- Why does the gateway wait for the first event before it answers the client?
- Why are tokens counted after each event is sent, instead of in a background task?
- Why is cleanup done in the response object and not in the generator?

## Reliability
- Why can the gateway not switch providers after the first event?
- Why is a timeout not retried on the same provider?
- Why does only a finished stream reset the breaker's failure count?
- What changes if two gateway processes run, given that breaker state is in memory?

## Limits and budgets
- Why Redis, and why Lua scripts?
- What goes wrong with "check the balance, then spend" when requests run in parallel?
- Why reserve at the price of the most expensive fallback?
- Why fixed UTC windows, and what can a team do at a reset?
- When can spending still go over the budget?
- Why reject requests when Redis is down, instead of letting them through?

## Performance
- What do the load test numbers show, and what do they not show?
- One process ran out of CPU before 100 requests per second. How would you find out why, and what would you try first?
