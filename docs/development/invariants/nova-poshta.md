# Invariants: Nova Poshta

Full text of the rules that [`CLAUDE.md`](../../../CLAUDE.md) keeps in short form, with the reasons and the history behind them. `Vault:` pointers name notes in the maintainer's private knowledge base; everything a contributor needs is here.

## Each shipper owns their key and dispatch locations

Keep the key encrypted and write-only. The connection check exposes the status and sender count. End database transactions before carrier calls. Verify saved senders, contacts and addresses across pages and recheck the saved configuration under lock before replacing the key. A missing entry or incomplete verification keeps the previous key. Never expose carrier responses or credentials in errors.

A location supplies a default amount in whole UAH for the entire waybill. An existing stored amount is read once regardless of product or package count. Guard: `test_nova_poshta.py`. Vault: `inv-np-key-belongs-to-the-shipper`.

## One declared value covers the whole waybill

Send one Cost with all places. Product count and package count never multiply the declared amount. Check the locations before quoting and decline a different AssessedCost. The delivery price is separate. A rate-limited directory read or price request gets one delayed retry. A document save must never be replayed automatically. A parcel locker is left unverified and gets no price: no documented rule was found for several places in one. Guard: `test_np_quote.py`. Vault: `inv-np-one-declared-value`.

## Retry only a confirmed refusal on the original dispatch.

A unique reservation is committed before save. Missing or contradictory replies stay reserved for reconciliation. After an explicit refusal, require a complete carrier listing from the first attempt, reject matching operations or phone numbers, recheck shipment and tariff, then compare the operation under lock before replacing it. Creation is opt-in via BAMDUDE_NP_CREATE. Never issue stock during recovery.
