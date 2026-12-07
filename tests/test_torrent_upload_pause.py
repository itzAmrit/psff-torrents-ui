import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


class TorrentUploadPauseTests(unittest.TestCase):
    def test_uploaded_torrents_are_paused_by_default(self):
        text = (ROOT / "index.html").read_text()
        self.assertIn('id="startUploadedTorrents" type="checkbox"', text)
        self.assertIn("form.append('paused', els.startUploadedTorrents.checked ? 'false' : 'true');", text)
        self.assertIn("Uploaded ${uploadedCount} torrent file(s) paused", text)

    def test_magnets_keep_the_normal_download_path(self):
        text = (ROOT / "index.html").read_text()
        magnet_section = text[text.index("} else {\n          setStatus(els.addMagnetStatus"):]
        self.assertIn("api('/api/v2/torrents/add'", magnet_section)
        self.assertNotIn("paused", magnet_section[:magnet_section.index("els.magnetInput.value")])


if __name__ == "__main__":
    unittest.main()
