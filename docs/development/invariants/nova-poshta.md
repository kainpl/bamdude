# Invariants: Nova Poshta

Full text of the rules that [`CLAUDE.md`](../../../CLAUDE.md) keeps in short form, with the reasons and the history behind them. `Vault:` pointers name notes in the maintainer's private knowledge base; everything a contributor needs is here.

## Each shipper owns their key and dispatch locations

Keep the key encrypted and write-only. The connection check exposes the status and sender count. End database transactions before carrier calls. Verify saved senders, contacts and addresses across pages and recheck the saved configuration under lock before replacing the key. A missing entry or incomplete verification keeps the previous key. Never expose carrier responses or credentials in errors.

A location supplies a default amount in whole UAH for the entire waybill. An existing stored amount is read once regardless of product or package count. Guard: `test_nova_poshta.py`. Vault: `inv-np-key-belongs-to-the-shipper`.

## One declared value covers the whole waybill

Send one Cost with all places. Product count and package count never multiply the declared amount. Check the locations before quoting and decline a different AssessedCost. The delivery price is separate. A rate-limited directory read or price request gets one delayed retry. A document save must never be replayed automatically. A parcel locker is left unverified and gets no price: no documented rule was found for several places in one. Guard: `test_np_quote.py`. Vault: `inv-np-one-declared-value`.

## A waybill is asked for once, and only a refusal is asked again

Commit one reservation before save. A refused save can be retried explicitly after rechecking the carrier list, shipment and price. A matching operation blocks retry or release even with operator confirmation. Other parcels for the same recipient do not block retry after a refusal.

Keep an ambiguous save reserved for at least two minutes. If the original key is unavailable, the seven-day window elapsed, the carrier cannot verify the list or another parcel shares the phone, show the reason and require explicit confirmation after checking the carrier account. The list is read after the confirmation as well, with whatever key the person has now: a new key of the same account still finds our operation. Recheck the reservation under lock and log the override reason. Release never creates a shipment. A corrected dispatch number retires its old link. Formatting alone preserves it.

Creation is opt-in via `BAMDUDE_NP_CREATE`. Recovery never issues stock again. Guard: `test_np_booking.py`, `test_np_booking_postgres.py`. Vault: `inv-np-waybill-asked-for-once`.
