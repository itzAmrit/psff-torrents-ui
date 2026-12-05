import importlib.util
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "services/torrent_control_plane.py"
SPEC = importlib.util.spec_from_file_location("torrent_control_plane", MODULE_PATH)
CONTROL = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(CONTROL)


class TorrentControlPlaneTests(unittest.TestCase):
    def test_split_hashes_accepts_qbittorrent_delimiters(self):
        self.assertEqual(CONTROL.split_hashes("a|b,c"), ["a", "b", "c"])

    def test_form_body_with_hashes_preserves_other_values(self):
        body = CONTROL.form_body_with_hashes(b"hashes=a%7Cb&deleteFiles=true", ["c", "d"])
        self.assertEqual(
            CONTROL.parse_qs(body.decode(), keep_blank_values=True),
            {"hashes": ["c|d"], "deleteFiles": ["true"]},
        )

    def test_default_node_configuration_has_a_local_fallback(self):
        self.assertEqual(CONTROL.NODES[0]["id"], "europe")
        self.assertIn("qbittorrent", CONTROL.NODES[0]["url"])

    def test_parse_cookie_value_accepts_normalized_response_headers(self):
        self.assertEqual(
            CONTROL.parse_cookie_value({"set-cookie": "SID=abc123; Path=/"}, "SID"),
            "abc123",
        )

    def test_response_headers_preserves_session_cookie(self):
        class Headers:
            def items(self):
                return [("Set-Cookie", "SID=abc123; Path=/"), ("X-Ignored", "value")]

        self.assertEqual(
            CONTROL.response_headers(Headers()),
            {"Set-Cookie": "SID=abc123; Path=/"},
        )

    def test_parse_cookie_value_supports_current_qbittorrent_cookie_name(self):
        self.assertEqual(
            CONTROL.parse_cookie_value(
                {"set-cookie": "QBT_SID_8080=abc123; Path=/"}, "QBT_SID_8080"
            ),
            "abc123",
        )


if __name__ == "__main__":
    unittest.main()
