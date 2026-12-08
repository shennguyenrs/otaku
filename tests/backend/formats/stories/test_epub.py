"""The export as a book: what an EPUB must be to be one, and what the
read-only view decides inside it."""

import zipfile
from datetime import UTC, datetime
from io import BytesIO
from xml.etree import ElementTree

from otaku.backend.formats.stories import (
    ExportedCharacter,
    ExportedMessage,
    ExportedStory,
)
from otaku.backend.formats.stories.epub import MEDIA_TYPE, render_epub

MOMENT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def story(*messages: ExportedMessage, title: str = "The Long Road") -> ExportedStory:
    return ExportedStory(title=title, messages=messages)


def book(export: ExportedStory) -> bytes:
    return render_epub(export, modified=MOMENT, otaku_version="0.12.0", model="omlx/test")


def page(data: bytes, name: str) -> str:
    with zipfile.ZipFile(BytesIO(data)) as archive:
        return archive.read(f"OEBPS/{name}").decode("utf-8")


def pages(data: bytes) -> dict[str, str]:
    with zipfile.ZipFile(BytesIO(data)) as archive:
        return {
            name: archive.read(name).decode("utf-8")
            for name in archive.namelist()
            if name.endswith((".xhtml", ".opf", ".ncx"))
        }


def chapter(data: bytes, number: int = 1) -> str:
    return page(data, f"chapter-{number}.xhtml")


class TestTheArchive:
    def test_the_mimetype_is_first_and_stored(self) -> None:
        # The one entry whose name and bytes identify the file: a reader
        # looks for it before anything else, so it goes first, uncompressed.
        data = book(story(ExportedMessage("user", "I set out.")))
        with zipfile.ZipFile(BytesIO(data)) as archive:
            first = archive.infolist()[0]
            assert first.filename == "mimetype"
            assert first.compress_type == zipfile.ZIP_STORED
            assert archive.read("mimetype") == MEDIA_TYPE.encode("ascii")

    def test_the_container_names_the_package(self) -> None:
        data = book(story(ExportedMessage("user", "I set out.")))
        with zipfile.ZipFile(BytesIO(data)) as archive:
            container = archive.read("META-INF/container.xml").decode()
        assert 'full-path="OEBPS/content.opf"' in container

    def test_every_page_is_well_formed(self) -> None:
        data = book(
            story(
                ExportedMessage("user", "/chapter The Road", kind="chapter"),
                ExportedMessage("user", 'I said "go".'),
                ExportedMessage("assistant", 'He said, "come in." <ok>'),
            )
        )
        for _name, text in pages(data).items():
            ElementTree.fromstring(text)

    def test_the_same_story_exports_the_same_bytes(self) -> None:
        # Nothing in the archive is the moment of writing but the stamp
        # it is given: the same story is the same file.
        export = story(ExportedMessage("user", "I set out."))
        assert book(export) == book(export)


class TestTheBook:
    def test_the_title_page_names_the_story_and_no_one_else(self) -> None:
        export = ExportedStory(
            title="The Long Road",
            cast=(ExportedCharacter("Seraphina", description="a hedge-witch"),),
            messages=(ExportedMessage("user", "I set out."),),
        )
        data = book(export)
        assert "The Long Road" in page(data, "title.xhtml")
        # The book is the story's pages: the cast is not one of them.
        assert "Seraphina" not in "".join(pages(data).values())

    def test_the_package_names_the_book_and_stamps_it(self) -> None:
        opf = page(book(story(ExportedMessage("user", "I set out."))), "content.opf")
        assert "<dc:title>The Long Road</dc:title>" in opf
        # otaku keeps no language; a package must declare one anyway.
        assert "<dc:language>und</dc:language>" in opf
        assert '<meta property="dcterms:modified">2026-01-02T03:04:05Z</meta>' in opf
        assert 'properties="nav"' in opf

    def test_the_spine_reads_the_title_then_the_contents_then_the_chapters(self) -> None:
        opf = page(book(story(ExportedMessage("assistant", "I set out."))), "content.opf")
        assert opf.index('idref="title"') < opf.index('idref="contents"')
        assert opf.index('idref="contents"') < opf.index('idref="chapter-1"')
        assert 'idref="nav"' not in opf


class TestTheChapters:
    def test_a_chapter_row_opens_a_page_and_the_contents_links_it(self) -> None:
        data = book(
            story(
                ExportedMessage("assistant", "Before any chapter."),
                ExportedMessage("user", "/chapter The Road", kind="chapter"),
                ExportedMessage("assistant", "On the road."),
                ExportedMessage("user", "/chapter The Inn", kind="chapter"),
                ExportedMessage("assistant", "At the inn."),
            )
        )
        # Visible contents page uses plain paragraphs (never `<ol>` or `<table>`)
        # so readers that ignore `list-style: none` (like Okular) never add
        # `1.` numbering or list indentation.
        contents = page(data, "contents.xhtml")
        assert "<ol" not in contents
        assert "<table" not in contents
        assert '<p class="otk-contents__item"><a href="chapter-1.xhtml">Opening</a></p>' in contents
        assert (
            '<p class="otk-contents__item">'
            '<a href="chapter-2.xhtml">Chapter 1: The Road</a></p>' in contents
        )
        assert (
            '<p class="otk-contents__item">'
            '<a href="chapter-3.xhtml">Chapter 2: The Inn</a></p>' in contents
        )

        # EPUB 3 quick navigation requires an `<ol>` of links directly under
        # `<nav epub:type="toc">`, kept out of the spine.
        nav = page(data, "nav.xhtml")
        assert '<ol class="otk-contents">' in nav
        assert "<table" not in nav
        assert '<li><a href="chapter-1.xhtml">Opening</a></li>' in nav
        assert '<li><a href="chapter-2.xhtml">Chapter 1: The Road</a></li>' in nav
        assert '<li><a href="chapter-3.xhtml">Chapter 2: The Inn</a></li>' in nav

        # EPUB 2 NCX mirror keeps legacy e-readers' TOC drawer populated too.
        opf = page(data, "content.opf")
        ncx = page(data, "toc.ncx")
        assert 'id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"' in opf
        assert '<spine toc="ncx">' in opf
        assert "<navLabel><text>Opening</text></navLabel>" in ncx
        assert '<content src="chapter-1.xhtml"/>' in ncx
        assert "<navLabel><text>Chapter 1: The Road</text></navLabel>" in ncx
        assert '<content src="chapter-2.xhtml"/>' in ncx
        assert "<navLabel><text>Chapter 2: The Inn</text></navLabel>" in ncx
        assert '<content src="chapter-3.xhtml"/>' in ncx

        css = page(data, "style.css")
        assert ".otk-contents__item {" in css
        assert "padding: 0;" in css
        assert "text-indent: 0;" in css

        assert "Before any chapter." in chapter(data, 1)
        assert "On the road." in chapter(data, 2)
        assert "At the inn." in chapter(data, 3)

    def test_an_untitled_chapter_is_named_by_its_heading(self) -> None:
        # Nothing else names it, so the heading is the only name it has.
        data = book(
            story(
                ExportedMessage("user", "/chapter", kind="chapter"),
                ExportedMessage("assistant", "Somewhere."),
            )
        )
        assert ">Chapter 1</a>" in page(data, "nav.xhtml")

    def test_the_chapter_heading_is_the_apps_number_and_title(self) -> None:
        data = book(
            story(
                ExportedMessage("user", "/chapter The Road", kind="chapter"),
                ExportedMessage("assistant", "On the road."),
            )
        )
        text = chapter(data)
        assert '<span class="otk-chapter__num">Chapter 1</span>' in text
        assert '<h2 class="otk-chapter__title">The Road</h2>' in text

    def test_the_chapter_row_is_its_heading_not_a_turn(self) -> None:
        data = book(
            story(
                ExportedMessage("user", "/chapter The Road", kind="chapter"),
                ExportedMessage("assistant", "On the road."),
            )
        )
        text = chapter(data)
        assert "/chapter" not in text
        assert "otk-turn__rubric" not in text


class TestTheTurns:
    def test_the_readers_lines_are_not_in_the_book(self) -> None:
        # The reading switch hides the prompts; the book does not carry them.
        data = book(
            story(
                ExportedMessage("user", "I enter the hall."),
                ExportedMessage("assistant", "The hall is dark."),
            )
        )
        text = chapter(data)
        assert "I enter the hall." not in text
        assert "The hall is dark." in text
        assert "otk-turn" not in text

    def test_an_aside_is_not_in_the_book(self) -> None:
        aside = ExportedMessage("assistant", "a note to the reader", kind="ooc")
        data = book(story(aside, ExportedMessage("assistant", "The hall is dark.")))
        text = chapter(data)
        assert aside.body not in text
        assert "otk-ooc" not in text
        assert "The hall is dark." in text

    def test_a_tool_turn_is_not_in_the_book(self) -> None:
        data = book(
            story(
                ExportedMessage("tool", "the dice came up 7", kind="tool"),
                ExportedMessage("assistant", "Seven, then."),
            )
        )
        text = chapter(data)
        assert "the dice came up 7" not in text
        assert "Seven, then." in text

    def test_a_book_of_only_the_readers_lines_has_no_chapter(self) -> None:
        data = book(story(ExportedMessage("user", "I enter the hall.")))
        with zipfile.ZipFile(BytesIO(data)) as archive:
            assert not [name for name in archive.namelist() if name.startswith("OEBPS/chapter-")]

    def test_a_notes_block_is_not_in_the_book(self) -> None:
        # The model's private aside, marked `otk-note`, is not story.
        text = chapter(
            book(
                story(
                    ExportedMessage(
                        "assistant", "```otk-note\nThe seal is hers.\n```\nThe hall glows."
                    )
                )
            )
        )
        assert "The seal is hers." not in text
        assert "otk-note" not in text
        assert "The hall glows." in text

    def test_a_body_is_prose_never_markup(self) -> None:
        text = chapter(
            book(story(ExportedMessage("assistant", "### Chapter One\n\nA <b>hall</b>.")))
        )
        assert "### Chapter One" in text
        assert "&lt;b&gt;hall&lt;/b&gt;" in text
        assert "<h1>Chapter One</h1>" not in text

    def test_spoken_lines_take_the_spoken_colour(self) -> None:
        text = chapter(book(story(ExportedMessage("assistant", 'She said "come in."'))))
        assert 'class="otk-quote"' in text

    def test_an_all_speech_paragraph_takes_the_colour_whole(self) -> None:
        text = chapter(book(story(ExportedMessage("assistant", '"Come in, then."'))))
        assert 'class="otk-prose--dialogue"' in text
        assert 'class="otk-quote"' not in text

    def test_marks_are_emphasis_and_weight(self) -> None:
        text = chapter(book(story(ExportedMessage("assistant", "*soft* and **loud** and `code`"))))
        assert "<em>soft</em>" in text
        assert "<strong>loud</strong>" in text
        assert '<code class="otk-code">code</code>' in text

    def test_a_reply_with_no_text_still_shows(self) -> None:
        text = chapter(book(story(ExportedMessage("assistant", ""))))
        assert "(no text)" in text
