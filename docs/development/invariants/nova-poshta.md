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

## Nova Poshta is asked before a dispatch writes, and its document is sent after the dispatch is committed

Read the price, branches and contact with no database transaction open. The carrier answers in seconds: asked inside the dispatch's transaction it kept every other writer of SQLite waiting. A page with 50 carrier records is full even if some rows are unusable, and a page may hold up to 100 whatever `Limit` asks for, so every row of an answer is kept. A private contact can match by surname and first name. Check the phone separately. A manual choice takes priority. A partial or repeated directory must not supply an automatic match.

Inside the dispatch transaction compare the account, key, sender location, phone, units and packing with the validated request. A change rolls back the stock movement. Commit the note, reservation and any photo report together before the single carrier save. Only an unknown outcome holds the photo report, including during a full refresh; `drukarmy_reports.waiting_for_waybill` alone decides it, for the sending and for the page, which says that the report waits for the note's waybill. A refusal leaves the goods issued and stops automatic reporting until a person retries the report, with or without a number, or chooses another delivery method. An unrelated parcel reported on the site does not block booking or retry.

A local administrator may release an unknown reservation only if the owner is gone or inactive. Require confirmation, use the administrator's own key, recheck ownership and record the decision. This grants no access to link or retry on another account.

Guard: `test_order_fulfilment_api.py`, `test_np_directory.py`, `test_np_booking.py`, `test_drukarmy_reports.py`. Vault: `inv-np-asked-before-the-dispatch-writes`.

## Saved parcel documents belong to the dispatch note and never change

Only the signed-in operator allowed to issue goods may save or read a sticker. Save only the server-rendered PDF after rechecking the report and the locked dispatch note. Keep one version per issue, kind, place and version number. Place zero covers the whole batch. A repeat reads the current version without contacting PrintArmy.

Compare the Nova Poshta number through `drukarmy_shipping.key` and store that key. Retire versions when the number changes, even if the first number later returns. A change of formatting keeps them current. Historical downloads remain available for the life of the dispatch note.

The PDFs contain the recipient's name, phone number and address and are part of every database backup.

Guard: `test_drukarmy_shipping_api.py`.
