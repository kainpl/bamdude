"""A connected farm's ZIP backup through the real restore route (``test_drukarmy_restore.py``).

Run in a fresh process whose DATA_DIR holds only test files. Prints how many settings held the farm
before the restore, and the path of the restored database.
"""

import asyncio
import sys
from pathlib import Path

from sqlalchemy import func, select


async def main(out: Path) -> None:
    from fastapi import UploadFile

    from backend.app.api.routes.settings import create_backup_zip, restore_backup
    from backend.app.core import database
    from backend.app.models.settings import Settings
    from backend.app.models.user import User

    try:
        await database.init_db()
        async with database.async_session() as db:
            db.add(User(username="maker", password_hash="x", role="admin", drukarmy_refresh_token="sealed"))
            await db.commit()
        backup, _ = await create_backup_zip(out)
        async with database.async_session() as db:
            before = await db.scalar(select(func.count()).where(Settings.key.contains("drukarmy_sync_held")))
            with backup.open("rb") as stream:
                response = await restore_backup(file=UploadFile(file=stream, filename="backup.zip"), db=db, _=None)
        assert isinstance(response, dict) and response.get("success") is True, response
        print(before)
        print(database.engine.url.database)
    finally:
        await database.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
