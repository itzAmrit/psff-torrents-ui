import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from services import yt_dlp_server


class TelegramStatusTests(unittest.TestCase):
    def test_returns_only_aggregate_status(self):
        with tempfile.TemporaryDirectory() as directory:
            token = Path(directory) / "token"
            token.write_text("read-only-token")
            response = MagicMock()
            response.__enter__.return_value = io.BytesIO(json.dumps({
                "ok": True, "state": "running", "processed": 4,
                "groups": {"complete": 1, "privateId": "secret"},
                "health": "healthy", "backfillDate": "2026-12-09",
                "liveCursorsActive": 3, "partialFiles": 4,
                "groupProgress": [{"groupId": "-1001", "liveHighWaterId": 12}],
                "filename": "private.m4b",
            }).encode())
            opener = MagicMock()
            opener.open.return_value = response
            with patch.object(yt_dlp_server, "TELEGRAM_STATUS_TOKEN_FILE", str(token)), patch.object(
                yt_dlp_server, "build_opener", return_value=opener
            ):
                status = yt_dlp_server.telegram_status()
            self.assertEqual(status["processed"], 4)
            self.assertNotIn("filename", status)
            self.assertNotIn("privateId", status["groups"])
            self.assertEqual(status["backfillDate"], "2026-12-09")
            self.assertEqual(status["liveCursorsActive"], 3)
            self.assertEqual(status["partialFiles"], 4)
            request = opener.open.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer read-only-token")

    def test_missing_token_is_unavailable(self):
        with patch.object(yt_dlp_server, "TELEGRAM_STATUS_TOKEN_FILE", "/nonexistent/telegram-token"):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                yt_dlp_server.telegram_status()


if __name__ == "__main__":
    unittest.main()
