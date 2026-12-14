"""Start the isolated audit Backend with one opt-in Telegram getFile failure.

Run inside the audit container after database initialization and migrations.
The fixed synthetic caption selects the case. Polling, Telegram HTTP and the
application's own error handler and checkpoint code remain in the real path.
"""

import os

import uvicorn

from app.main import app
from app.telegram_service import telegram_service

FAULT_CAPTION = "MAI_AUDIT_GETFILE_400"
INVALID_FILE_ID = "MAI_AUDIT_INVALID_FILE_ID"


def main() -> None:
    if os.environ.get("MAI_ISOLATED_TELEGRAM_AUDIT") != "1":
        raise SystemExit("An isolated project with a dedicated test bot is required")

    original = telegram_service._handle_photo

    async def handle_photo(token, chat_id, photos, caption):
        if caption == FAULT_CAPTION:
            photos = [{**photo, "file_id": INVALID_FILE_ID} for photo in photos]
        await original(token, chat_id, photos, caption)

    telegram_service._handle_photo = handle_photo
    uvicorn.run(app, host="0.0.0.0", port=8000)


if __name__ == "__main__":
    main()
