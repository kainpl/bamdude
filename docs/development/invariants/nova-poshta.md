# Nova Poshta

Personal settings for authenticated workshop operators.

## Each shipper owns their key and dispatch locations.

Keep the key encrypted and write-only. The connection check exposes the status and sender count. End database transactions before carrier calls. Verify saved senders, contacts and addresses across pages and recheck the saved configuration under lock before replacing the key. A missing entry or incomplete verification keeps the previous key. Never expose carrier responses or credentials in errors.

A location supplies a default amount in whole UAH for the entire waybill. An existing stored amount is read once regardless of product or package count.

## One declared value covers the whole waybill.

Send one Cost with all places. Product count and package count never multiply the declared amount. Check the locations before quoting and decline a different AssessedCost. The delivery price is separate. A rate-limited directory read or price request gets one delayed retry. A document save must never be replayed automatically.
