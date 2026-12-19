"""mu /dl tests: classification, ssrf guard, naming, markdown,
size fit. no network — routes are exercised live on ec2."""
import os
import tempfile
import unittest
from unittest import mock

from clown import dl


class ClassifyTest(unittest.TestCase):
    def test_platforms(self):
        cases = [
            ("https://www.facebook.com/reel/123", "facebook", "reel"),
            ("https://www.facebook.com/stories/123/456",
             "facebook", "story"),
            ("https://www.facebook.com/somepage/posts/123",
             "facebook", "post"),
            ("https://fb.watch/abc/", "facebook", "page"),
            ("https://www.instagram.com/reel/ABC/", "instagram", "reel"),
            ("https://www.instagram.com/p/ABC/", "instagram", "post"),
            ("https://www.instagram.com/stories/user/123/",
             "instagram", "story"),
            ("https://youtu.be/abc", "youtube", "video"),
            ("https://www.youtube.com/shorts/abc", "youtube", "reel"),
            ("https://www.tiktok.com/@u/video/1", "tiktok", "video"),
            ("https://x.com/u/status/1", "twitter", "post"),
            ("https://old.reddit.com/r/x/comments/1/t/",
             "reddit", "post"),
            ("https://soundcloud.com/u/track", "soundcloud", "audio"),
        ]
        for url, platform, kind in cases:
            info = dl.classify(url)
            self.assertEqual((info["platform"], info["kind"]),
                             (platform, kind), url)

    def test_direct_media(self):
        public = [(2, 1, 6, "", ("93.184.216.34", 443))]
        with mock.patch.object(dl.socket, "getaddrinfo",
                               return_value=public):
            info = dl.classify("https://example.com/pic.jpg")
        self.assertEqual((info["platform"], info["kind"]),
                         ("direct", "image"))

    def test_ssrf_refusals(self):
        bad = [
            "file:///etc/passwd",
            "ftp://example.com/x.mp4",
            "https://user:pass@www.youtube.com/watch?v=x",
            "http://127.0.0.1/x.mp4",
            "http://10.0.0.5/x.mp4",
            "http://192.168.1.1/x.jpg",
            "http://169.254.169.254/latest/meta-data/x.mp4",
            "http://[::1]/x.mp4",
            "https://localhost/x.mp4",
            "https://box.local/x.mp4",
            "https://service.internal/x.mp4",
            "not a url",
            "",
        ]
        for url in bad:
            with self.assertRaises(dl.DlError, msg=url):
                dl.classify(url)

    def test_omnibox_generic_site(self):
        public = [(2, 1, 6, "", ("93.184.216.34", 443))]
        with mock.patch.object(dl.socket, "getaddrinfo",
                               return_value=public):
            info = dl.classify("https://some-random-site.example/watch/1")
        self.assertEqual(info["kind"], "page")

    def test_generic_private_dns_refused(self):
        private = [(2, 1, 6, "", ("10.0.0.9", 443))]
        with mock.patch.object(dl.socket, "getaddrinfo",
                               return_value=private):
            with self.assertRaises(dl.DlError):
                dl.classify("https://sneaky.example/watch/1")


class NamingTest(unittest.TestCase):
    def test_slug_and_names(self):
        self.assertEqual(dl.slugify("Hello, World! 343"), "hello-world-343")
        self.assertEqual(dl.file_name("instagram", "My Reel!", "mp4"),
                         "instagram-my-reel.mp4")
        self.assertEqual(
            dl.file_name("instagram", "carousel", "jpg", index=2),
            "instagram-carousel-2.jpg")
        self.assertEqual(dl.file_name("facebook", "", "md"),
                         "facebook.md")


class MarkdownTest(unittest.TestCase):
    def test_post_markdown(self):
        info = {"title": "a post", "description": "body text here",
                "uploader": "oz", "upload_date": "20261219",
                "extractor": "facebook", "id": "123",
                "like_count": 5,
                "comments": [{"author": "sab", "text": "nice",
                              "like_count": 2}]}
        md = dl.post_markdown(info, "https://facebook.com/posts/123")
        self.assertIn("# a post", md)
        self.assertIn("body text here", md)
        self.assertIn("- author: oz", md)
        self.assertIn("## comments (1)", md)
        self.assertIn("**sab** (2 likes): nice", md)
        self.assertIn("source: https://facebook.com/posts/123", md)


class FitTest(unittest.TestCase):
    def test_small_file_passes(self):
        with tempfile.TemporaryDirectory() as workdir:
            path = os.path.join(workdir, "small.mp4")
            with open(path, "wb") as fh:
                fh.write(b"x" * 1024)
            self.assertEqual(dl._fit(path, workdir), path)

    def test_big_uncompressible_refused(self):
        with tempfile.TemporaryDirectory() as workdir:
            path = os.path.join(workdir, "big.bin")
            with open(path, "wb") as fh:
                fh.truncate(dl.MAX_ATTACH_BYTES + 1)
            with self.assertRaises(dl.DlError):
                dl._fit(path, workdir)

    def test_bad_format_refused(self):
        with self.assertRaises(dl.DlError):
            dl.download("https://youtu.be/abc", "zip")


if __name__ == "__main__":
    unittest.main()
