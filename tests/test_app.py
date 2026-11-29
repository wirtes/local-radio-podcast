from __future__ import annotations

import os
import tempfile
import unittest
import re
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

import app as app_module
from mutagen.id3 import ID3, TALB, TDRC, TIT2, TPE1

from app import (
    Podcast,
    TagTarget,
    build_tag_targets,
    create_app,
    diagnose_podcast,
    diff_id3_tags,
    load_config,
    repair_mp3_tags,
    write_id3_tags,
)
from scripts.create_info_yaml import create_missing_info_files


class FakeInfo:
    length = 3723.4


class FakeAudio:
    info = FakeInfo()
    tags = {
        "title": ["The First Track"],
        "artist": ["Station Host"],
        "album": ["Morning Show"],
        "date": ["2026-06-01"],
        "comment": ["A locally hosted episode."],
    }


class FakeAudioWithoutTitle:
    info = FakeInfo()
    tags = {
        "artist": ["Station Host"],
        "date": ["2001-01-01"],
    }


class FakeAudioWithFilenameTitle:
    info = FakeInfo()
    tags = {
        "title": ["2026-03-11 Modern Jetset"],
        "artist": ["Station Host"],
        "date": ["2001-01-01"],
        "comment": ["2026-03-11 Modern Jetset"],
    }


class FakeAudioWithStaleTitle:
    info = FakeInfo()
    tags = {
        "title": ["2026-06-06 Singing to the Same Sky"],
        "artist": ["Station Host"],
        "date": ["2026-06-06"],
        "comment": ["2026-06-06 Singing to the Same Sky"],
    }


class PodcastServerTest(unittest.TestCase):
    def test_feed_and_audio_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            audio_dir = library_dir / "Kitchen Radio"
            other_dir = library_dir / "Evening News"
            audio_dir.mkdir(parents=True)
            other_dir.mkdir()
            (library_dir / ".git").mkdir()
            (library_dir / ".venv").mkdir()
            (library_dir / "__pycache__").mkdir()
            (library_dir / "tests").mkdir()
            mp3 = audio_dir / "episode.mp3"
            mp3.write_bytes(b"not a real mp3, but enough for send_file")
            episode_info = "Tonight's playlist includes local premieres.\nFull show notes live here."
            mp3.with_suffix(".txt").write_text(episode_info, encoding="utf-8")
            cover = audio_dir / "01-cover.jpg"
            cover.write_bytes(b"first cover")
            (audio_dir / "z-cover.jpg").write_bytes(b"second cover")
            nested_dir = audio_dir / "nested"
            nested_dir.mkdir()
            (nested_dir / "00-nested.jpg").write_bytes(b"not the show cover")
            (other_dir / "briefing.mp3").write_bytes(b"another fake mp3")
            (other_dir / "briefing.txt").write_text("too small", encoding="utf-8")
            show_info = "Kitchen Radio is a weekly local music show.\nHosted by Station Host."
            (audio_dir / "Kitchen Radio.txt").write_text(show_info, encoding="utf-8")
            (other_dir / "Evening News.txt").write_text("too small", encoding="utf-8")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            with patch("app.MutagenFile", return_value=FakeAudio()):
                flask_app = create_app(config)
                client = flask_app.test_client()

                index_response = client.get("/")
                self.assertEqual(index_response.status_code, 200)
                self._assert_uncached(index_response)
                self.assertIn(b"Kitchen Radio", index_response.data)
                self.assertIn(b"Evening News", index_response.data)
                self.assertIn(b'<h1 class="display-6 mb-2"><a class="home-title-link"', index_response.data)
                self.assertIn(b"podcast-card", index_response.data)
                self.assertIn(b"card-img-top podcast-cover", index_response.data)
                self.assertIn(b"feed-url-", index_response.data)
                self.assertIn(b"copy-status-", index_response.data)
                self.assertIn(b"data-status-target", index_response.data)
                self.assertIn(b"copyFeedUrl", index_response.data)
                self.assertIn(b"Copy feed URL", index_response.data)
                self.assertIn(b'rel="icon"', index_response.data)
                self.assertIn(b"favicon-32.png", index_response.data)
                self.assertIn(b"apple-touch-icon.png", index_response.data)
                self.assertNotIn(b".git", index_response.data)
                self.assertNotIn(b".venv", index_response.data)
                self.assertNotIn(b"__pycache__", index_response.data)
                self.assertNotIn(b"tests", index_response.data)

                favicon_response = client.get("/favicon.ico")
                self.assertEqual(favicon_response.status_code, 200)
                self.assertEqual(favicon_response.mimetype, "image/x-icon")
                favicon_response.close()

                index_html = index_response.data.decode()
                detail_path = self._first_link_for(index_html, "Kitchen Radio")
                detail_response = client.get(detail_path)
                self.assertEqual(detail_response.status_code, 200)
                self._assert_uncached(detail_response)
                self.assertIn(b"All podcasts", detail_response.data)
                self.assertIn(b"Episodes", detail_response.data)
                self.assertIn(b"<audio controls", detail_response.data)
                self.assertIn(b"GUID", detail_response.data)
                self.assertIn(b"Enclosure", detail_response.data)
                self.assertIn(b"<summary class=\"link-secondary\">Show information</summary>", detail_response.data)
                self.assertIn(b"Kitchen Radio is a weekly local music show.", detail_response.data)
                self.assertNotIn(b"Episode information", detail_response.data)
                self.assertNotIn(b"<summary class=\"link-secondary\">Playlist</summary>", detail_response.data)
                self.assertIn(b"Tonight's playlist includes local premieres.", detail_response.data)
                self.assertLess(
                    detail_response.data.index(b"Album"),
                    detail_response.data.index(b"Tonight's playlist includes local premieres."),
                )

                feed_path = self._feed_input_path_for(index_html, "Kitchen Radio")
                feed_response = client.get(feed_path)
                self.assertEqual(feed_response.status_code, 200)
                self._assert_uncached(feed_response)

                rss = ET.fromstring(feed_response.data)
                channel = rss.find("./channel")
                self.assertIsNotNone(channel)
                self.assertEqual(channel.findtext("description"), show_info)
                self.assertEqual(
                    channel.findtext("{http://www.itunes.com/dtds/podcast-1.0.dtd}summary"),
                    show_info,
                )
                image = channel.find("image")
                self.assertIsNotNone(image)
                self.assertIn("/cover.jpg?v=", image.findtext("url"))
                itunes_image = channel.find("{http://www.itunes.com/dtds/podcast-1.0.dtd}image")
                self.assertIsNotNone(itunes_image)
                self.assertIn("/cover.jpg?v=", itunes_image.attrib["href"])

                item = rss.find("./channel/item")
                self.assertIsNotNone(item)
                self.assertEqual(item.findtext("title"), "The First Track")
                self.assertEqual(item.findtext("description"), episode_info)
                self.assertEqual(
                    item.findtext("{http://www.itunes.com/dtds/podcast-1.0.dtd}summary"),
                    episode_info,
                )

                enclosure = item.find("enclosure")
                self.assertIsNotNone(enclosure)
                self.assertEqual(enclosure.attrib["type"], "audio/mpeg")
                self.assertIn("?v=", enclosure.attrib["url"])
                self.assertIn("/The-First-Track.mp3?v=", enclosure.attrib["url"])
                self.assertEqual(item.findtext("link"), enclosure.attrib["url"])
                guid = item.find("guid")
                self.assertIsNotNone(guid)
                self.assertEqual(guid.attrib["isPermaLink"], "false")
                self.assertTrue(guid.text.startswith("local-radio-podcast:"))

                audio_response = client.get(enclosure.attrib["url"].replace("http://127.0.0.1:8000", ""))
                self.assertEqual(audio_response.status_code, 200)
                self._assert_uncached(audio_response)
                self.assertEqual(audio_response.data, mp3.read_bytes())
                audio_response.close()

                cover_path = image.findtext("url").replace("http://127.0.0.1:8000", "")
                cover_response = client.get(cover_path)
                self.assertEqual(cover_response.status_code, 200)
                self._assert_cached_artwork(cover_response)
                self.assertEqual(cover_response.data, cover.read_bytes())
                cover_response.close()

    def test_episode_sidecar_playlist_display_rules(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            podcast_dir = library_dir / "Super Sonido"
            podcast_dir.mkdir(parents=True)
            short_mp3 = podcast_dir / "2026-01-04 Super Sonido.mp3"
            long_mp3 = podcast_dir / "2026-01-11 Super Sonido.mp3"
            tiny_mp3 = podcast_dir / "2026-01-18 Super Sonido.mp3"
            short_mp3.write_bytes(b"short")
            long_mp3.write_bytes(b"long")
            tiny_mp3.write_bytes(b"tiny")
            short_info = "Guest host: DJ Luz\nTheme: Cumbia rarities"
            long_info = "\n".join(
                [
                    "Track 1 - Artist A",
                    "Track 2 - Artist B",
                    "Track 3 - Artist C",
                    "Track 4 - Artist D",
                    "Track 5 - Artist E",
                    "Track 6 - Artist F",
                ]
            )
            short_mp3.with_suffix(".txt").write_text(short_info, encoding="utf-8")
            long_mp3.with_suffix(".txt").write_text(long_info, encoding="utf-8")
            tiny_mp3.with_suffix(".txt").write_text("tiny", encoding="utf-8")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            with patch("app.MutagenFile", return_value=FakeAudioWithoutTitle()):
                flask_app = create_app(config)
                client = flask_app.test_client()
                index_response = client.get("/")
                detail_path = self._first_link_for(index_response.data.decode(), "Super Sonido")
                detail_response = client.get(detail_path)
                self.assertEqual(detail_response.status_code, 200)

                self.assertIn(b"Guest host: DJ Luz", detail_response.data)
                self.assertIn(b"<summary class=\"link-secondary\">Playlist</summary>", detail_response.data)
                self.assertIn(b"Track 6 - Artist F", detail_response.data)
                self.assertNotIn(b"tiny", detail_response.data)

                detail_html = detail_response.data.decode()
                short_title_index = detail_html.index("2026-01-04 Super Sonido")
                short_info_index = detail_html.index("Guest host: DJ Luz")
                self.assertLess(detail_html.index("Album", short_title_index), short_info_index)

    def test_main_page_password_protects_only_index(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            podcast_dir = library_dir / "Kitchen Radio"
            podcast_dir.mkdir(parents=True)
            mp3 = podcast_dir / "2026-06-01 Kitchen Radio.mp3"
            mp3.write_bytes(b"audio")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000
main_page_password = "secret"

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            with patch("app.MutagenFile", return_value=FakeAudioWithoutTitle()):
                flask_app = create_app(config)
                client = flask_app.test_client()
                podcast_path = f"/podcasts/{app_module.podcast_id(podcast_dir)}/"

                locked_response = client.get("/")
                self.assertEqual(locked_response.status_code, 401)
                self.assertIn(b"Password", locked_response.data)
                self.assertNotIn(b"podcast-card", locked_response.data)

                detail_response = client.get(podcast_path)
                self.assertEqual(detail_response.status_code, 200)
                self.assertIn(b"Kitchen Radio", detail_response.data)

                feed_response = client.get(f"{podcast_path}feed.xml")
                self.assertEqual(feed_response.status_code, 200)
                rss = ET.fromstring(feed_response.data)
                enclosure = rss.find("./channel/item/enclosure")
                self.assertIsNotNone(enclosure)

                audio_response = client.get(enclosure.attrib["url"].replace("http://127.0.0.1:8000", ""))
                self.assertEqual(audio_response.status_code, 200)
                self.assertEqual(audio_response.data, mp3.read_bytes())
                audio_response.close()

                bad_response = client.post("/", data={"password": "wrong"})
                self.assertEqual(bad_response.status_code, 401)
                self.assertIn(b"Incorrect password.", bad_response.data)

                unlock_response = client.post("/", data={"password": "secret"})
                self.assertEqual(unlock_response.status_code, 302)

                unlocked_response = client.get("/")
                self.assertEqual(unlocked_response.status_code, 200)
                self.assertIn(b"podcast-card", unlocked_response.data)

    def test_robots_txt_disallows_all(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            podcast_dir = library_dir / "Kitchen Radio"
            podcast_dir.mkdir(parents=True)
            (podcast_dir / "2026-06-01 Kitchen Radio.mp3").write_bytes(b"audio")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000
main_page_password = "secret"

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            flask_app = create_app(config)
            client = flask_app.test_client()

            response = client.get("/robots.txt")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "text/plain")
            self.assertEqual(response.data, b"User-agent: *\nDisallow: /\n")

    def test_podcast_page_paginates_episodes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            podcast_dir = library_dir / "Modern Jetset"
            podcast_dir.mkdir(parents=True)
            for day in range(1, 13):
                (podcast_dir / f"2026-06-{day:02d} Modern Jetset.mp3").write_bytes(b"audio")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            with patch("app.MutagenFile", return_value=FakeAudioWithoutTitle()) as mutagen_file:
                flask_app = create_app(config)
                client = flask_app.test_client()
                index_response = client.get("/")
                detail_path = self._first_link_for(index_response.data.decode(), "Modern Jetset")

                first_page = client.get(detail_path)
                self.assertEqual(first_page.status_code, 200)
                first_html = first_page.data.decode()
                self.assertIn("Showing 1-10 of 12 episodes", first_html)
                self.assertIn("Page 1 of 2", first_html)
                self.assertIn("First</a>", first_html)
                self.assertIn("Last</a>", first_html)
                self.assertIn('name="per_page"', first_html)
                self.assertIn('<option value="10" selected>10</option>', first_html)
                self.assertIn('<option value="25">25</option>', first_html)
                self.assertIn("2026-06-12 Modern Jetset", first_html)
                self.assertIn("2026-06-03 Modern Jetset", first_html)
                self.assertNotIn("2026-06-02 Modern Jetset", first_html)
                self.assertEqual(first_html.count('<article class="card episode-card'), 10)
                self.assertEqual(mutagen_file.call_count, 10)

                second_page = client.get(f"{detail_path}?page=2&per_page=10")
                second_html = second_page.data.decode()
                self.assertIn("Showing 11-12 of 12 episodes", second_html)
                self.assertIn("Page 2 of 2", second_html)
                self.assertIn("2026-06-02 Modern Jetset", second_html)
                self.assertIn("2026-06-01 Modern Jetset", second_html)
                self.assertNotIn("2026-06-03 Modern Jetset", second_html)
                self.assertEqual(mutagen_file.call_count, 12)

                large_page = client.get(f"{detail_path}?per_page=25")
                large_html = large_page.data.decode()
                self.assertIn("Showing 1-12 of 12 episodes", large_html)
                self.assertIn("Page 1 of 1", large_html)
                self.assertIn('<option value="25" selected>25</option>', large_html)
                self.assertIn("2026-06-01 Modern Jetset", large_html)

                invalid_page = client.get(f"{detail_path}?page=-5&per_page=13")
                invalid_html = invalid_page.data.decode()
                self.assertIn("Showing 1-10 of 12 episodes", invalid_html)
                self.assertIn('<option value="10" selected>10</option>', invalid_html)

    def test_index_defaults_to_all_shows_and_can_paginate_without_building_later_pages(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            library_dir.mkdir()
            (library_dir / "Show 05 Empty").mkdir()
            for number in range(1, 13):
                podcast_dir = library_dir / f"Show {number:02d}"
                podcast_dir.mkdir()
                (podcast_dir / f"2026-06-{number:02d} Show {number:02d}.mp3").write_bytes(b"audio")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            flask_app = create_app(config)
            client = flask_app.test_client()

            with patch("app.find_podcast_image", wraps=app_module.find_podcast_image) as find_podcast_image:
                first_page = client.get("/")

            first_html = first_page.data.decode()
            self.assertEqual(first_page.status_code, 200)
            self.assertIn("Showing 1-12 of 12 podcasts", first_html)
            self.assertIn("Page 1 of 1", first_html)
            self.assertIn("First</a>", first_html)
            self.assertIn("Last</a>", first_html)
            self.assertIn('name="per_page"', first_html)
            self.assertIn('<option value="all" selected>All Shows</option>', first_html)
            self.assertIn('<option value="10">10</option>', first_html)
            self.assertIn('<option value="25">25</option>', first_html)
            self.assertIn("Show 01", first_html)
            self.assertNotIn("Show 05 Empty", first_html)
            self.assertIn("Show 10", first_html)
            self.assertIn("Show 11", first_html)
            self.assertIn("Show 12", first_html)
            self.assertEqual(first_html.count('<div class="card podcast-card'), 12)
            built_paths = {call.args[0].name for call in find_podcast_image.call_args_list}
            self.assertEqual(built_paths, {f"Show {number:02d}" for number in range(1, 13)})

            with patch("app.find_podcast_image", wraps=app_module.find_podcast_image) as find_podcast_image:
                second_page = client.get("/?page=2&per_page=10")
            second_html = second_page.data.decode()
            self.assertIn("Showing 11-12 of 12 podcasts", second_html)
            self.assertIn("Page 2 of 2", second_html)
            self.assertIn('<option value="all">All Shows</option>', second_html)
            self.assertIn('<option value="10" selected>10</option>', second_html)
            self.assertIn("Show 11", second_html)
            self.assertIn("Show 12", second_html)
            self.assertNotIn("Show 10", second_html)
            built_paths = {call.args[0].name for call in find_podcast_image.call_args_list}
            self.assertEqual(built_paths, {"Show 11", "Show 12"})

            large_page = client.get("/?per_page=25")
            large_html = large_page.data.decode()
            self.assertIn("Showing 1-12 of 12 podcasts", large_html)
            self.assertIn("Page 1 of 1", large_html)
            self.assertIn('<option value="25" selected>25</option>', large_html)
            self.assertIn("Show 12", large_html)

    def test_index_displays_filters_and_caches_info_yaml_tags(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            blue_dir = library_dir / "Blue Show"
            red_dir = library_dir / "Red Show"
            plain_dir = library_dir / "Plain Show"
            blue_dir.mkdir(parents=True)
            red_dir.mkdir()
            plain_dir.mkdir()
            (blue_dir / "2026-06-01 Blue Show.mp3").write_bytes(b"audio")
            (red_dir / "2026-06-01 Red Show.mp3").write_bytes(b"audio")
            (plain_dir / "2026-06-01 Plain Show.mp3").write_bytes(b"audio")
            (blue_dir / "_info.yaml").write_text('tags: ["Music", "Local"]\n', encoding="utf-8")
            red_info = red_dir / "_info.yaml"
            red_info.write_text("tags:\n  - News\n  - Local\n", encoding="utf-8")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            app_module.PODCAST_INFO_CACHE.clear()
            flask_app = create_app(config)
            client = flask_app.test_client()

            with patch("app.parse_info_yaml_tags", wraps=app_module.parse_info_yaml_tags) as parse_tags:
                index_response = client.get("/")
                self.assertEqual(parse_tags.call_count, 2)
                index_html = index_response.data.decode()
                self.assertIn("All tags", index_html)
                self.assertIn("Music", index_html)
                self.assertIn("News", index_html)
                self.assertIn("Local", index_html)
                self.assertIn("Blue Show", index_html)
                self.assertIn("Red Show", index_html)
                self.assertIn("Plain Show", index_html)

                sized_response = client.get("/?per_page=25")
                sized_html = sized_response.data.decode()
                self.assertIn("/?page=1&amp;per_page=25&amp;tag=Music", sized_html)
                self.assertIn("/?page=1&amp;per_page=25&amp;tag=News", sized_html)
                self.assertNotIn("/?page=1&amp;per_page=10&amp;tag=Music", sized_html)

                music_response = client.get("/?tag=Music")
                self.assertEqual(parse_tags.call_count, 2)
                music_html = music_response.data.decode()
                self.assertIn("Showing 1-1 of 1 podcast", music_html)
                self.assertIn("Blue Show", music_html)
                self.assertNotIn("Red Show", music_html)
                self.assertNotIn("Plain Show", music_html)

                red_info.write_text("tags:\n  - Talk\n", encoding="utf-8")
                next_mtime = red_info.stat().st_mtime_ns + 1_000_000_000
                os.utime(red_info, ns=(next_mtime, next_mtime))

                talk_response = client.get("/?tag=Talk")
                self.assertEqual(parse_tags.call_count, 3)
                talk_html = talk_response.data.decode()
                self.assertIn("Talk", talk_html)
                self.assertIn("Red Show", talk_html)
                self.assertNotIn("Blue Show", talk_html)

    def test_create_info_yaml_script_creates_missing_stubs_only_for_podcasts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            missing_dir = library_dir / "Missing Info Show"
            existing_dir = library_dir / "Existing Info Show"
            empty_dir = library_dir / "Empty Show"
            missing_dir.mkdir(parents=True)
            existing_dir.mkdir()
            empty_dir.mkdir()
            (missing_dir / "2026-06-01 Missing Info Show.mp3").write_bytes(b"audio")
            (existing_dir / "2026-06-01 Existing Info Show.mp3").write_bytes(b"audio")
            existing_info = existing_dir / "_info.yaml"
            existing_info.write_text("show: Existing Info Show\nstation: KVCU\n", encoding="utf-8")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            resolved_missing_info = (missing_dir / "_info.yaml").resolve()
            resolved_existing_info = existing_info.resolve()
            dry_run = create_missing_info_files(config, dry_run=True)
            self.assertIn(f"DRY {resolved_missing_info}", dry_run)
            self.assertFalse((missing_dir / "_info.yaml").exists())

            results = create_missing_info_files(config)
            self.assertIn(f"CREATE {resolved_missing_info}", results)
            self.assertIn(f"SKIP exists: {resolved_existing_info}", results)
            self.assertFalse((empty_dir / "_info.yaml").exists())
            self.assertEqual(
                (missing_dir / "_info.yaml").read_text(encoding="utf-8"),
                """show: Missing Info Show
station: TBD

tags:
  - To Be Cataloged

# Local publish time for date-only episode filenames, in 24-hour HH:MM format.
publish_time: "00:00"

notes: |
  Free text.
""",
            )
            self.assertEqual(
                existing_info.read_text(encoding="utf-8"),
                "show: Existing Info Show\nstation: KVCU\n",
            )

    def test_filename_date_sets_pubdate_and_sort_order(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            audio_dir = library_dir / "Radio Rips"
            year_dir = audio_dir / "Radio Rips 2026"
            year_dir.mkdir(parents=True)
            older = year_dir / "2026-03-04 Modern Jetset.MP3"
            newer = year_dir / "2026-03-11 Modern Jetset.mp3"
            older.write_bytes(b"older")
            newer.write_bytes(b"newer")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            with patch("app.MutagenFile", return_value=FakeAudioWithoutTitle()):
                flask_app = create_app(config)
                client = flask_app.test_client()
                index_response = client.get("/")
                feed_path = self._feed_input_path_for(index_response.data.decode(), "Radio Rips")

                feed_response = client.get(feed_path)
                self.assertEqual(feed_response.status_code, 200)

                rss = ET.fromstring(feed_response.data)
                items = rss.findall("./channel/item")
                self.assertEqual(len(items), 2)
                self.assertEqual(items[0].findtext("title"), "2026-03-11 Modern Jetset")
                self.assertEqual(
                    items[0].findtext("{http://www.itunes.com/dtds/podcast-1.0.dtd}title"),
                    "2026-03-11 Modern Jetset",
                )
                self.assertIn("11 Mar 2026", items[0].findtext("pubDate"))
                self.assertIn("04 Mar 2026", items[1].findtext("pubDate"))

    def test_feed_timezone_sets_pubdate_offset(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            audio_dir = library_dir / "Radio Rips"
            audio_dir.mkdir(parents=True)
            before_dst = audio_dir / "2026-03-04 Modern Jetset.mp3"
            after_dst = audio_dir / "2026-03-11 Modern Jetset.mp3"
            before_dst.write_bytes(b"before")
            after_dst.write_bytes(b"after")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
timezone = "America/Denver"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            with patch("app.MutagenFile", return_value=FakeAudioWithoutTitle()):
                flask_app = create_app(config)
                client = flask_app.test_client()
                index_response = client.get("/")
                feed_path = self._feed_input_path_for(index_response.data.decode(), "Radio Rips")

                feed_response = client.get(feed_path)
                self.assertEqual(feed_response.status_code, 200)

                rss = ET.fromstring(feed_response.data)
                items = rss.findall("./channel/item")
                self.assertEqual(
                    items[0].findtext("pubDate"),
                    "Wed, 11 Mar 2026 00:00:00 -0600",
                )
                self.assertEqual(
                    items[1].findtext("pubDate"),
                    "Wed, 04 Mar 2026 00:00:00 -0700",
                )

    def test_podcast_info_publish_time_sets_date_only_episode_time(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            morning_dir = library_dir / "Morning Show"
            evening_dir = library_dir / "Evening Show"
            morning_dir.mkdir(parents=True)
            evening_dir.mkdir()
            (morning_dir / "2026-07-01 Morning Show.mp3").write_bytes(b"morning")
            (evening_dir / "2026-07-01 Evening Show.mp3").write_bytes(b"evening")
            (morning_dir / "_info.yaml").write_text(
                'tags: ["Music"]\npublish_time: "07:00"\n',
                encoding="utf-8",
            )
            (evening_dir / "_info.yaml").write_text(
                'tags: ["News"]\npublish_time: "21:30"\n',
                encoding="utf-8",
            )

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
timezone = "America/Denver"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            with patch("app.MutagenFile", return_value=FakeAudioWithoutTitle()):
                flask_app = create_app(config)
                client = flask_app.test_client()
                index_response = client.get("/")
                index_html = index_response.data.decode()
                morning_feed_path = self._feed_input_path_for(index_html, "Morning Show")
                evening_feed_path = self._feed_input_path_for(index_html, "Evening Show")

                morning_response = client.get(morning_feed_path)
                evening_response = client.get(evening_feed_path)
                self.assertEqual(morning_response.status_code, 200)
                self.assertEqual(evening_response.status_code, 200)

                morning_rss = ET.fromstring(morning_response.data)
                evening_rss = ET.fromstring(evening_response.data)
                self.assertEqual(
                    morning_rss.findtext("./channel/item/pubDate"),
                    "Wed, 01 Jul 2026 07:00:00 -0600",
                )
                self.assertEqual(
                    evening_rss.findtext("./channel/item/pubDate"),
                    "Wed, 01 Jul 2026 21:30:00 -0600",
                )

    def test_m4a_files_are_published_as_podcast_episodes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            podcast_dir = library_dir / "The Starlight Motel"
            podcast_dir.mkdir(parents=True)
            m4a = podcast_dir / "2026-06-01 The Starlight Motel.m4a"
            m4a.write_bytes(b"m4a audio")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            with patch("app.MutagenFile", return_value=FakeAudioWithoutTitle()):
                flask_app = create_app(config)
                client = flask_app.test_client()

                index_response = client.get("/")
                self.assertEqual(index_response.status_code, 200)
                index_html = index_response.data.decode()
                self.assertIn("The Starlight Motel", index_html)

                feed_path = self._feed_input_path_for(index_html, "The Starlight Motel")
                feed_response = client.get(feed_path)
                self.assertEqual(feed_response.status_code, 200)
                rss = ET.fromstring(feed_response.data)
                enclosure = rss.find("./channel/item/enclosure")
                self.assertIsNotNone(enclosure)
                self.assertEqual(enclosure.attrib["type"], "audio/mp4")
                self.assertIn("/2026-06-01-The-Starlight-Motel.m4a?v=", enclosure.attrib["url"])

                audio_response = client.get(enclosure.attrib["url"].replace("http://127.0.0.1:8000", ""))
                self.assertEqual(audio_response.status_code, 200)
                self.assertEqual(audio_response.mimetype, "audio/mp4")
                self.assertEqual(audio_response.data, m4a.read_bytes())
                audio_response.close()

    def test_scan_episodes_follows_symlinked_year_directories(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            audio_dir = library_dir / "Birdsong"
            actual_year_dir = root / "actual" / "Birdsong 2026"
            symlink_year_dir = audio_dir / "Birdsong 2026"
            audio_dir.mkdir(parents=True)
            actual_year_dir.mkdir(parents=True)
            symlink_year_dir.symlink_to(actual_year_dir, target_is_directory=True)
            mp3 = actual_year_dir / "2026-06-12 Birdsong.mp3"
            mp3.write_bytes(b"audio")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            with patch("app.MutagenFile", return_value=FakeAudioWithoutTitle()):
                flask_app = create_app(config)
                client = flask_app.test_client()
                index_response = client.get("/")
                feed_path = self._feed_input_path_for(index_response.data.decode(), "Birdsong")

                feed_response = client.get(feed_path)
                self.assertEqual(feed_response.status_code, 200)
                rss = ET.fromstring(feed_response.data)
                self.assertEqual(rss.findtext("./channel/item/title"), "2026-06-12 Birdsong")

    def test_filename_title_wins_when_mp3_title_is_filename_stem(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            audio_dir = library_dir / "Radio Rips"
            audio_dir.mkdir(parents=True)
            mp3 = audio_dir / "2026-03-11 Modern Jetset.mp3"
            mp3.write_bytes(b"audio")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            with patch("app.MutagenFile", return_value=FakeAudioWithFilenameTitle()):
                flask_app = create_app(config)
                client = flask_app.test_client()
                index_response = client.get("/")
                feed_path = self._feed_input_path_for(index_response.data.decode(), "Radio Rips")

                feed_response = client.get(feed_path)
                rss = ET.fromstring(feed_response.data)
                item = rss.find("./channel/item")
                self.assertIsNotNone(item)
                self.assertEqual(item.findtext("title"), "2026-03-11 Modern Jetset")
                self.assertEqual(item.findtext("description"), "2026-03-11 Modern Jetset")

    def test_filename_title_wins_over_stale_mp3_title(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            audio_dir = library_dir / "Radio Rips"
            audio_dir.mkdir(parents=True)
            mp3 = audio_dir / "2026-03-11 Modern Jetset.mp3"
            mp3.write_bytes(b"audio")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            with patch("app.MutagenFile", return_value=FakeAudioWithStaleTitle()):
                flask_app = create_app(config)
                client = flask_app.test_client()
                index_response = client.get("/")
                feed_path = self._feed_input_path_for(index_response.data.decode(), "Radio Rips")

                feed_response = client.get(feed_path)
                rss = ET.fromstring(feed_response.data)
                item = rss.find("./channel/item")
                self.assertIsNotNone(item)
                self.assertEqual(item.findtext("title"), "2026-03-11 Modern Jetset")
                self.assertEqual(item.findtext("description"), "2026-03-11 Modern Jetset")

    def test_write_id3_tags(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            mp3 = Path(temp_dir) / "2026-03-11 Modern Jetset.mp3"
            mp3.write_bytes(b"audio")
            targets = [
                TagTarget("TIT2", "Title", "2026-03-11 Modern Jetset"),
                TagTarget("TPE1", "Artist", "Modern Jetset"),
                TagTarget("TALB", "Album", "Modern Jetset 2026"),
                TagTarget("TDRC", "Date", "2026-03-11"),
                TagTarget("TYER", "Year", "2026"),
                TagTarget("TDAT", "DayMonth", "1103"),
                TagTarget("TRCK", "Track", "20260311"),
                TagTarget("COMM", "Comment", "2026-03-11 Modern Jetset"),
            ]

            write_id3_tags(mp3, targets)

            tags = ID3(mp3)
            self.assertEqual(tags["TIT2"].text[0], "2026-03-11 Modern Jetset")
            self.assertEqual(tags["TPE1"].text[0], "Modern Jetset")
            self.assertEqual(tags["TALB"].text[0], "Modern Jetset 2026")
            self.assertEqual(str(tags["TDRC"].text[0]), "2026-03-11")
            self.assertEqual(str(tags["TRCK"].text[0]), "20260311")

    def test_diff_id3_tags_reports_added_and_changed_tags(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            podcast_dir = root / "Modern Jetset"
            year_dir = podcast_dir / "Modern Jetset 2026"
            year_dir.mkdir(parents=True)
            mp3 = year_dir / "2026-03-11 Modern Jetset.mp3"
            mp3.write_bytes(b"audio")
            podcast = Podcast(
                id="modern-jetset",
                path=podcast_dir,
                title="Modern Jetset",
                description="desc",
                image_path=None,
            )
            targets = build_tag_targets(
                podcast,
                mp3,
                {"title": "2026-03-11 Modern Jetset", "date": "2026-03-11"},
            )

            add_diffs = diff_id3_tags(mp3, targets)
            self.assertEqual([diff.status for diff in add_diffs], ["ADD"] * 8)

            tags = ID3()
            tags.add(TIT2(encoding=3, text="2026-06-06 Singing to the Same Sky"))
            tags.add(TPE1(encoding=3, text="Modern Jetset"))
            tags.add(TALB(encoding=3, text="Modern Jetset 2025"))
            tags.add(TDRC(encoding=3, text="2026-06-06"))
            tags.save(mp3)

            change_diffs = diff_id3_tags(mp3, targets)
            by_frame = {diff.frame_id: diff for diff in change_diffs}
            self.assertEqual(by_frame["TIT2"].status, "CHANGE")
            self.assertEqual(by_frame["TIT2"].current, "2026-06-06 Singing to the Same Sky")
            self.assertEqual(by_frame["TIT2"].target, "2026-03-11 Modern Jetset")
            self.assertEqual(by_frame["TPE1"].status, "OK")
            self.assertEqual(by_frame["TALB"].status, "CHANGE")
            self.assertEqual(by_frame["TDRC"].status, "CHANGE")
            self.assertEqual(by_frame["TYER"].status, "ADD")
            self.assertEqual(by_frame["TDAT"].status, "ADD")
            self.assertEqual(by_frame["TRCK"].status, "ADD")
            self.assertEqual(by_frame["COMM"].status, "ADD")

    def test_repair_mp3_tags_output_shows_add_change_and_ok(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            podcast_dir = library_dir / "Modern Jetset"
            year_dir = podcast_dir / "Modern Jetset 2026"
            year_dir.mkdir(parents=True)
            mp3 = year_dir / "2026-03-11 Modern Jetset.mp3"
            mp3.write_bytes(b"audio")
            tags = ID3()
            tags.add(TIT2(encoding=3, text="2026-06-06 Singing to the Same Sky"))
            tags.add(TPE1(encoding=3, text="Modern Jetset"))
            tags.save(mp3)

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            output = "\n".join(repair_mp3_tags(load_config(config), write=False))
            self.assertIn("DRY", output)
            self.assertIn("CHANGE Title (TIT2): 2026-06-06 Singing to the Same Sky -> 2026-03-11 Modern Jetset", output)
            self.assertIn("OK     Artist (TPE1): Modern Jetset", output)
            self.assertIn("ADD    Album (TALB): Modern Jetset 2026", output)
            self.assertIn("ADD    Date (TDRC): 2026-03-11", output)
            self.assertIn("ADD    Year (TYER): 2026", output)
            self.assertIn("ADD    DayMonth (TDAT): 1103", output)
            self.assertIn("ADD    Track (TRCK): 20260311", output)
            self.assertIn("ADD    Comment (COMM): 2026-03-11 Modern Jetset", output)

    def test_repair_mp3_tags_can_target_single_podcast(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            modern_dir = library_dir / "Modern Jetset"
            sky_dir = library_dir / "Singing to the Same Sky"
            modern_dir.mkdir(parents=True)
            sky_dir.mkdir()
            (modern_dir / "2026-03-11 Modern Jetset.mp3").write_bytes(b"audio")
            (sky_dir / "2026-06-06 Singing to the Same Sky.mp3").write_bytes(b"audio")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            output = "\n".join(
                repair_mp3_tags(load_config(config), write=False, podcast_filter="modern-jetset")
            )
            self.assertIn("Modern Jetset.mp3", output)
            self.assertNotIn("Singing to the Same Sky.mp3", output)

    def test_repair_mp3_tags_skips_non_matching_filename_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            podcast_dir = library_dir / "Modern Jetset"
            podcast_dir.mkdir(parents=True)
            mp3 = podcast_dir / "Modern Jetset without a date.mp3"
            mp3.write_bytes(b"audio")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            output = "\n".join(repair_mp3_tags(load_config(config), write=True))
            self.assertIn("SKIP no filename date", output)
            with self.assertRaises(Exception):
                ID3(mp3)

    def test_repair_mp3_tags_reports_no_matching_podcast(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            podcast_dir = library_dir / "Modern Jetset"
            podcast_dir.mkdir(parents=True)
            (podcast_dir / "2026-03-11 Modern Jetset.mp3").write_bytes(b"audio")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            self.assertEqual(
                repair_mp3_tags(load_config(config), write=False, podcast_filter="missing"),
                ["No podcast matched: missing"],
            )

    def test_diagnose_podcast_reports_feed_identity_and_tag_status(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library_dir = root / "library"
            podcast_dir = library_dir / "Gracyn Your Eardrums"
            podcast_dir.mkdir(parents=True)
            mp3 = podcast_dir / "2026-06-01 Gracyn Your Eardrums.mp3"
            mp3.write_bytes(b"audio")

            config = root / "config.toml"
            config.write_text(
                f"""
[server]
base_url = "http://127.0.0.1:8000"
host = "127.0.0.1"
port = 8000

[feed]
title = "Kitchen Radio"
description = "Local shows"
author = "KVCU"
root_directory = "{library_dir}"
""",
                encoding="utf-8",
            )

            with patch("app.MutagenFile", return_value=FakeAudioWithoutTitle()):
                flask_app = create_app(config)
                with flask_app.test_request_context():
                    output = "\n".join(
                        diagnose_podcast(
                            flask_app.config["PODCAST_CONFIG"],
                            podcast_filter="gracyn-your-eardrums",
                            limit=1,
                        )
                    )
            self.assertIn("Podcast: Gracyn Your Eardrums", output)
            self.assertIn("feed titles: no duplicates", output)
            self.assertIn("feed GUIDs: no duplicates", output)
            self.assertIn("enclosure URLs: no duplicates", output)
            self.assertIn("Episode: 2026-06-01 Gracyn Your Eardrums", output)
            self.assertIn("TAG ADD    Title (TIT2): 2026-06-01 Gracyn Your Eardrums", output)

    def _first_link_for(self, html: str, title: str) -> str:
        match = re.search(
            rf'<a class="link-dark text-decoration-none" href="http://127\.0\.0\.1:8000(?P<path>[^"]+)">{re.escape(title)}</a>',
            html,
        )
        self.assertIsNotNone(match)
        return match.group("path")

    def _feed_input_path_for(self, html: str, title: str) -> str:
        title_match = re.search(
            rf'<a class="link-dark text-decoration-none" href="http://127\.0\.0\.1:8000[^"]+">{re.escape(title)}</a>',
            html,
        )
        self.assertIsNotNone(title_match)
        title_at = title_match.start()
        match = re.search(r'<input[^>]+value="http://127\.0\.0\.1:8000(?P<path>[^"]+)"', html[title_at:])
        self.assertIsNotNone(match)
        return match.group("path")

    def _assert_uncached(self, response) -> None:
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(response.headers["Pragma"], "no-cache")
        self.assertEqual(response.headers["Expires"], "0")
        self.assertEqual(response.headers["Surrogate-Control"], "no-store")
        self.assertEqual(response.headers["CDN-Cache-Control"], "no-store")
        self.assertEqual(response.headers["Cloudflare-CDN-Cache-Control"], "no-store")
        self.assertNotIn("ETag", response.headers)
        self.assertNotIn("Last-Modified", response.headers)

    def _assert_cached_artwork(self, response) -> None:
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=604800, immutable")
        self.assertEqual(response.headers["Surrogate-Control"], "max-age=604800")
        self.assertEqual(response.headers["CDN-Cache-Control"], "public, max-age=604800")
        self.assertEqual(response.headers["Cloudflare-CDN-Cache-Control"], "public, max-age=604800")
        self.assertNotIn("Pragma", response.headers)


if __name__ == "__main__":
    unittest.main()
