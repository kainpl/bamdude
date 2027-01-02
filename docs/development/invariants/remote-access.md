# Invariants: The farm opened from afar

Full text of the rules that [`CLAUDE.md`](../../../CLAUDE.md) keeps in short form, with the reasons and the history behind them. `Vault:` pointers name notes in the maintainer's private knowledge base; everything a contributor needs is here.

The farm is opened from the internet through BamDude Cloud: the portal gives the farm a key of a Cloudflare tunnel over the Cloud Link, the tunnel program (`bamdude-tunnel`, a package of its own) runs beside BamDude and brings requests to a second listener of this process. The page itself is served by the cloud, the API, the sockets and the files come through the tunnel.

## A request from afar has one entrance, and what it may do is judged twice

`services/remote_access/entrance.py` is a listener of its own on `127.0.0.1`, open only while the farm may be opened from afar; the tunnel program brings requests there and nowhere else. That a request came from afar is known from the listener it came to, never from a header or an address, so it cannot be forged and no proxy in front of the home entrance can hide it. The mark is a `ContextVar` (`core/remote_arrival.py`) set for the life of the request: half of the readers of a credential are given no request, and a check of the ASGI scope would fail open there. The entrance takes one host name, believes `CF-Connecting-IP` alone and drops every other forwarding header, refuses API keys, answers only `/api/` and the files of the page, and makes every API answer private for shared caches – Cloudflare keeps a `.jpg` or a `.zip` for hours otherwise.

- **The first fence is the route.** `core/remote_gate.remote_gate` is the application's own dependency, solved before any of a route's. Every permission gate names the rights it asks for on its own function (`remote_needs`), so a route's answer is read off the route: what its gates ask for (`services/remote_access/groups.py` says to which group a right belongs) and, besides, its row in `services/remote_access/routes.py`. A row closes further, never opens; a family (`/**`) may only be closed. A route with neither rights nor a row is refused, and the build fails before that.
- **The second fence is the person.** From afar `User.is_admin` is False for everybody, and `get_permissions` / `has_permission` answer with what the list leaves, of all rights for an administrator. What is asked of the account itself has names of its own: `is_administrator`, `granted_permissions()`, `holds()` – who is told, whose printers are not cut, whom the last-administrator rule counts. A new reader decides which of the two it means.
- **The groups, their states and the rights in them are named by the release, never by the portal.** The portal chooses a state (`full`, `view`, `hidden`) of a group that is there; an unknown group or state is passed over and logged. People and sign-in, backups and restore, the addresses and secrets of integrations, plugs, sensors and notification channels, and the pairing (`groups.NEVER`) have no state to choose: they are changed at home alone. Adding a printer is never possible from afar either – it has no place in the package yet, so it would not be seen.
- **An address goes with its route.** A route that takes the address of something on the farm's network (a printer, a camera, an integration) makes the server call it, and a printer is given its access code there, so from afar the field is refused even where the rest of the form is allowed; the same value sent back is no change. The walk test holds the list of such fields, in a body, a query and a form, and the list of bodies without a model or read by the route itself.
- **From afar a person sees the printers that have a place** in the package (`services/cloud_link/store.get_visible_set`), cut by their own scope; `printers_restricted` is true for everybody.
- **A camera gives pictures, never live video** (`routes.LIVE_VIDEO`): one viewer's stream would fill the tunnel. The page asks for one no oftener than the farm makes a new one (`REMOTE_PICTURE_MS` over the snapshot cache's life).
- **Nobody gets an account from afar.** A directory or a sign-in provider lets in only whom this farm already knows: neither a new account nor a link to an old one is made (`first_sign_in_at_home`), for a provider may be one that lets anybody in.
- **The limits of a sign-in count each side by itself** (`core/rate_limit.event_here`): a stranger who knows the address and a name would otherwise keep that person from signing in at home, where the access is turned off.
- **Work that must outlive its request has an owner outside it.** Closing the access breaks off every request from afar after three seconds, its `BackgroundTasks` with it; the update runs in `spawn_background_task`, or the farm would be left with new code beside old packages.

A new route needs nothing when its permission gate says everything. It needs a row when it has no gate, when its right is broader than what it does, or when it takes an address. A new right goes into one row of `groups.py`. Work begun from afar is finished by the list it was checked under (`FrozenAuthority.limits`); open sockets and pictures follow the list of the minute.

Rejected: telling a request from afar by `CF-*` headers on the ordinary port (whoever reaches the farm on its network sets any header); a list of allowed routes written by hand (a new route would be forgotten silently); a second application with fewer routers (the same rights would be written twice).

Guards: `tests/unit/remote_access/test_every_route_has_an_answer.py`, `test_groups.py`, `tests/integration/test_remote_entrance.py`, `test_remote_gate.py`, `test_remote_printers.py`, `test_remote_differences.py`. Vault: `40-invariants/inv-remote-entrance-two-fences.md`.

## A session opens only the side it was made on

`auth_sessions.remote` (m345) is written when the session is made and never changed. `auth_lifetime.check_side` is asked wherever a credential is presented: a token made at home is refused from afar and the other way round, and so are keys and long-lived tokens, which are for the farm's own network. So a token taken from a browser on the farm's network opens nothing from the internet, and *Sign everybody from afar out* (`stage_end_remote_sessions`) touches nobody at home. Turning the access off, an unpair, a new pairing and somebody else's answer at the farm's address end every session from afar, in the same transaction.

It is asked where a credential is presented, never of work already begun: a check in the recheck of a writer would lose a print's result because the person's list changed half-way.

Guards: `tests/integration/test_remote_session.py`, `test_remote_switch.py`. Vault: `40-invariants/inv-session-has-a-side.md`.

## Only a person at home opens the farm, and the tunnel's key is kept in memory alone

`services/remote_access/service.py` is the one owner: what changes only says so (`look`), and one loop brings what runs to what is wanted. Wanted is: a person turned it on at home, the farm is paired and linked, there is an administrator (a farm without one would be taken by whoever comes first), the portal gave a key and the package has not ended. Then the entrance is open, the tunnel program runs under the worker guardian and the farm looks at its own address from outside; otherwise none of them does. Closing takes the list away first, so the entrance refuses from that moment, before the program has ended.

- **The portal cannot turn it on.** `tunnel_open` on a farm whose switch is off is answered `remote_off`. Off is possible from everywhere (`routes.SHUTTING`), on only at home.
- **The key** comes in `tunnel_open`, goes to the program through its stdin and is never in the database, a log, the audit, an error's text or a support pack. After a restart the portal gives it again.
- **The time is counted here.** The portal sends how many seconds are left, and the farm counts them by a clock that only goes forward: neither a silent portal nor a changed computer clock makes a package longer. No end has to be said in so many words (`null`); a word left out is a refusal.
- **Somebody else's answer, or another page, at the farm's address twice in a row turns the switch off** (`selfcheck.py`, `remote_off_reason`), with a notice nobody can unsubscribe from; only a person at home opens again. The page an update has put on the disk and that waits for the restart is the farm's own too. The farm asks for the page as a browser does (`Accept: text/html`): Cloudflare puts its Web Analytics counter only into what such a request gets, so a plain one would be shown a clean page while people get a changed one. An address that only does not answer is the tunnel's trouble: it is started again, and told of after a while.
- **A full restore closes it** (`remote_access_restore.py`): the address and the package were given to the farm the copy came from. The move from SQLite to PostgreSQL changes nothing.
- **A program that could not be proven to have ended**, stopped by us or gone by itself (`unproven`), blocks the next one (`stuck`) and closes the entrance; the proof is asked for again at every look.

Guards: `tests/integration/test_remote_service.py`, `test_remote_switch.py`, `tests/unit/remote_access/test_tunnel.py`, `test_selfcheck.py`, `test_rules.py`. Vault: `40-invariants/inv-remote-access-opened-at-home.md`.

## One release gives one page, and the page knows when it is opened from afar

The cloud keeps the pages of the releases and serves the one whose fingerprint the farm names, so the same source has to build to the same bytes on Windows and on Linux, and `services/remote_access/page.py` counts text files without carriage returns. A file the farm serves to a browser from a new folder goes into `page._FOLDERS` and `entrance._PAGE_FOLDERS` both.

- **A multipart upload goes through `sendForm` in `api/client.ts`**, the one place that makes a form: Cloudflare carries no request larger than 100 MB and says so only once all of it has been sent, so from afar the size is asked before.
- **What differs from afar asks `useFromAfar()`** (told by `/auth/status` before anybody signs in) or the person's `remote` view; what a person may do comes from their rights, which are already the narrower ones. A page never works the list of groups out for itself.

Guards: `tests/unit/remote_access/test_page.py`, `frontend/src/__tests__/api/remoteUploads.test.ts`. Vault: `40-invariants/inv-page-has-one-fingerprint.md`.
