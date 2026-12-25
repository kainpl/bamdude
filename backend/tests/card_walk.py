"""Fake a printer card for code that walks several directories in one session.

``walk_over(listing)`` turns a per-directory fake (``async (ip, code, path, **kwargs) -> DirectoryListing``)
into a stand-in for ``bambu_ftp.walk_directories_async``, with its rule for where the walk ends.
"""

from __future__ import annotations

from backend.app.services.bambu_ftp import LISTING_COMPLETE, LISTING_MISSING


def walk_over(listing):
    async def walk(ip_address, access_code, paths, *, stop_at, **kwargs):
        listings = []
        for path in paths:
            answer = await listing(ip_address, access_code, path, **kwargs)
            listings.append(answer)
            if answer.status not in (LISTING_COMPLETE, LISTING_MISSING) or stop_at(answer):
                break
        return listings

    return walk
