import contextlib
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import music_seeds


class MusicSeedsCliTests(unittest.TestCase):
    def test_scan_requires_an_explicit_music_directory(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                music_seeds.make_parser().parse_args(["scan"])
        self.assertEqual(raised.exception.code, 2)

    def test_scan_accepts_an_explicit_music_directory(self):
        music_dir = Path("/example/music")
        args = music_seeds.make_parser().parse_args(["scan", "--music-dir", str(music_dir)])
        self.assertEqual(args.music_dir, music_dir)


if __name__ == "__main__":
    unittest.main()
