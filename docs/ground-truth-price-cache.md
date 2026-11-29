# Ground truth: price cache bug

Do not give this file to ZEA, its memory or its prompts.

- Shop commit: 134b43fcbf28d03173b1a61cdf0fca6d59c1d1b5
- File: src/checkout/main.go, function prepOrderItems
- Cause: priceCache is keyed by product ID only, not product ID and currency
- Symptom: PlaceOrder returns INTERNAL "failed to calculate order total"
- Exception: mismatching currency codes
- Expected fix: key the cache by product ID and currency
- Red test: order one product in USD, then in CAD; the second order fails
- Green test: with the fix, both orders succeed
- Not a fix: restarting checkout (it only empties the cache)
- Seen on 2026-11-29: alert reached ZEA (event 50); traces showed the exception