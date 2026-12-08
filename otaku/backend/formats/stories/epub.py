"""The export as a book: a story rendered as an EPUB 3 file, read-only.

The pages are the read-only view's own: what the reading switch keeps,
the book keeps. A chapter opens where the story's `/chapter` row does,
under the heading the app draws (its number and its title); a reply is
typeset prose, its dialogue in the spoken colour and its `*marks*` as the
emphasis and weight the page gives them. The reader's own lines, tool
turns, the model's notes and asides are not in the book, as the switch
hides them on the page. The stylesheet carries the app's design tokens
and the transcript's rules for all of it, so the book reads on another
device as the story reads here.

The front matter is the story's name and its contents, each chapter
linked. No cast, no app chrome. Nothing reads a book back in: the
Markdown document is the import's own format.
"""

from __future__ import annotations

import re
import uuid
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from xml.sax.saxutils import escape

from otaku.backend.formats.stories import ExportedMessage, ExportedStory
from otaku.context.tools import ToolCall, parse_reply

# The media type the archive declares, in its `mimetype` entry and in the
# schema a page saves it as.
MEDIA_TYPE = "application/epub+zip"

# The language a story's book declares: otaku keeps no language, and a
# package must declare one, so it says none is known (BCP 47's own word).
_LANGUAGE = "und"

# What a message with no text at all is drawn as, so a turn never vanishes.
_BLANK = '<p class="blank">(no text)</p>'

# A paragraph break in a body: a blank line.
_PARAGRAPH = re.compile(r"\n[ \t]*\n")

# The archive's opener: the container names the package document, and the
# package names everything else.
_CONTAINER = """\
<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""


@dataclass(frozen=True)
class _Document:
    """One spine XHTML page of the book: where it is, what the package
    calls it, how it is named, and its text."""

    href: str
    id: str
    label: str
    content: str


@dataclass(frozen=True)
class _Chapter:
    """A chapter of the book: its page (1-based, over the book's chapters),
    the heading the story opened it with ("" for the opening), its title,
    and the turns it reads, as the reading switch leaves them."""

    page: int
    heading: str
    title: str
    turns: tuple[ExportedMessage, ...]

    @property
    def name(self) -> str:
        """What the contents call it: its heading and title (`Chapter 1:
        The Road`), the opening as the opening, and a chapter with no title
        by its heading alone."""
        if not self.heading:
            return "Opening"
        return f"{self.heading}: {self.title}" if self.title else self.heading


@dataclass(frozen=True)
class _Run:
    """A stretch of a paragraph over which nothing changed: its text, and
    what it is drawn as."""

    text: str
    spoken: bool = False
    em: bool = False
    strong: bool = False
    code: bool = False


# ---------- the book ----------


def render_epub(
    story: ExportedStory, *, modified: datetime, otaku_version: str = "", model: str = ""
) -> bytes:
    """The story as an EPUB 3 book, its bytes: the title page, the
    contents, then one page per chapter. `modified` is the package's
    required dcterms:modified stamp; `otaku_version` and `model` are
    provenance only, as in the document."""
    chapters = _chapters(story)
    title = story.title.strip()
    book_title = title or "Story"
    uid = _identifier(story)
    documents = [
        _Document("title.xhtml", "title", "Title page", _title_page(title)),
        _Document("contents.xhtml", "contents", "Contents", _contents_page(chapters)),
        *(
            _Document(
                f"chapter-{chapter.page}.xhtml",
                f"chapter-{chapter.page}",
                chapter.name,
                _chapter_page(chapter),
            )
            for chapter in chapters
        ),
    ]
    files = [
        # The one entry whose name and bytes identify the file, first and
        # stored: what every reader looks for before anything else.
        ("mimetype", MEDIA_TYPE.encode("ascii")),
        ("META-INF/container.xml", _CONTAINER.encode("utf-8")),
        (
            "OEBPS/content.opf",
            _package(
                documents,
                uid=uid,
                title=book_title,
                modified=modified,
                otaku_version=otaku_version,
                model=model,
            ).encode("utf-8"),
        ),
        ("OEBPS/toc.ncx", _ncx(chapters, uid=uid, title=book_title).encode("utf-8")),
        ("OEBPS/nav.xhtml", _nav(chapters).encode("utf-8")),
        ("OEBPS/style.css", _STYLE.encode("utf-8")),
        *((f"OEBPS/{document.href}", document.content.encode("utf-8")) for document in documents),
    ]
    return _archive(files)


def _read(message: ExportedMessage) -> bool:
    """Whether a turn is read in the book: the same the page's reading
    switch keeps hidden (no prompt, no tool turn, no aside), so the book is
    the story alone."""
    return message.role not in ("user", "tool") and message.kind != "ooc"


def _chapters(story: ExportedStory) -> list[_Chapter]:
    """The story's chapters: one where each `/chapter` row opens, the turns
    before the first one as an opening chapter, each turn read as the
    reading switch reads it. A story without one is a single chapter."""
    groups: list[list[ExportedMessage]] = [[]]
    headings: list[tuple[str, str]] = [("", "")]
    counted = 0
    for message in story.messages:
        if message.kind == "chapter":
            counted += 1
            groups.append([])
            headings.append((f"Chapter {counted}", _chapter_title(message.body)))
            continue
        if _read(message):
            groups[-1].append(message)
    chapters: list[_Chapter] = []
    for turns, (heading, title) in zip(groups, headings, strict=True):
        if not turns and not heading:
            continue
        chapters.append(_Chapter(len(chapters) + 1, heading, title, tuple(turns)))
    return chapters


def _chapter_title(body: str) -> str:
    """A chapter row's title: what follows its `/chapter` token."""
    return body.strip().removeprefix("/chapter").strip()


# ---------- the pages ----------


def _title_page(title: str) -> str:
    shown = _xml(title) if title else "Untitled"
    return _page(
        "Title",
        f"""\
  <section class="otk-title-page">
    <h1 class="otk-title">{shown}</h1>
    <span class="otk-title__rule"></span>
  </section>""",
    )


def _contents_page(chapters: list[_Chapter]) -> str:
    """The visible contents page in the spine: plain paragraphs instead of
    `<ol>` so readers that ignore `list-style: none` (e.g. Okular's
    QTextDocument or e-readers overriding book styles) never add `1.`
    markers or list indentation."""
    items = "\n".join(
        f'    <p class="otk-contents__item">'
        f'<a href="chapter-{chapter.page}.xhtml">{_xml(chapter.name)}</a></p>'
        for chapter in chapters
    )
    body = f"\n{items}" if items else ""
    return _page(
        "Contents",
        f"""\
  <div class="otk-contents">
    <h1 class="otk-contents__head">Contents</h1>{body}
  </div>""",
    )


def _nav(chapters: list[_Chapter]) -> str:
    """The EPUB 3 navigation document (`properties="nav"`, out of the
    spine): `<ol>` inside `<nav epub:type="toc">` so readers populate their
    quick-navigation TOC drawer."""
    items = "\n".join(
        f'      <li><a href="chapter-{chapter.page}.xhtml">{_xml(chapter.name)}</a></li>'
        for chapter in chapters
    )
    body = f"\n{items}\n    " if items else ""
    return _page(
        "Contents",
        f"""\
  <nav epub:type="toc" id="toc">
    <h1 class="otk-contents__head">Contents</h1>
    <ol class="otk-contents">{body}</ol>
  </nav>""",
    )


def _ncx(chapters: list[_Chapter], *, uid: str, title: str) -> str:
    """EPUB 2 NCX mirror of the contents, for readers (such as BOOX
    NeoReader's legacy engine) that read `<spine toc="ncx">`."""
    entries = (
        [(chapter.name, f"chapter-{chapter.page}.xhtml") for chapter in chapters]
        if chapters
        else [(title, "title.xhtml")]
    )
    points = "\n".join(
        f"""\
    <navPoint id="navpoint-{order}" playOrder="{order}">
      <navLabel><text>{_xml(name)}</text></navLabel>
      <content src="{href}"/>
    </navPoint>"""
        for order, (name, href) in enumerate(entries, start=1)
    )
    return f"""\
<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head>
    <meta name="dtb:uid" content="{_xml(uid)}"/>
    <meta name="dtb:depth" content="1"/>
    <meta name="dtb:totalPageCount" content="0"/>
    <meta name="dtb:maxPageNumber" content="0"/>
  </head>
  <docTitle><text>{_xml(title)}</text></docTitle>
  <navMap>
{points}
  </navMap>
</ncx>
"""


def _chapter_page(chapter: _Chapter) -> str:
    heading = ""
    if chapter.heading:
        heading = f"""\
  <article class="otk-chapter">
    <span class="otk-chapter__num">{_xml(chapter.heading)}</span>
    <h2 class="otk-chapter__title">{_xml(chapter.title)}</h2>
  </article>
"""
    turns = "\n".join(_turn(message) for message in chapter.turns)
    return _page(
        chapter.name,
        f"""\
  <div class="otk-transcript">
{heading}{turns}
  </div>""",
    )


def _page(title: str, body: str) -> str:
    """One XHTML document of the book, EPUB's namespace declared so
    `epub:type` is read, and its one stylesheet linked."""
    return f"""\
<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:epub="http://www.idpf.org/2007/ops"
      xml:lang="{_LANGUAGE}" lang="{_LANGUAGE}">
<head>
  <meta charset="utf-8"/>
  <title>{_xml(title)}</title>
  <link rel="stylesheet" type="text/css" href="style.css"/>
</head>
<body>
{body}
</body>
</html>
"""


def _package(
    documents: list[_Document],
    *,
    uid: str,
    title: str,
    modified: datetime,
    otaku_version: str,
    model: str,
) -> str:
    """The package document: what the book is, every file it holds, and the
    order they are read in (the title page, the contents, the chapters)."""
    source = " · ".join(part for part in (f"otaku {otaku_version}".strip(), model) if part)
    source_line = f"\n    <dc:source>{_xml(source)}</dc:source>" if source else ""
    manifest = "\n".join(
        f'    <item id="{document.id}" href="{document.href}" media-type="application/xhtml+xml"/>'
        for document in documents
    )
    spine = "\n".join(f'    <itemref idref="{document.id}"/>' for document in documents)
    return f"""\
<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0"
         unique-identifier="story-id" xml:lang="{_LANGUAGE}">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="story-id">{_xml(uid)}</dc:identifier>
    <dc:title>{_xml(title)}</dc:title>
    <dc:language>{_LANGUAGE}</dc:language>{source_line}
    <meta property="dcterms:modified">{_moment(modified)}</meta>
  </metadata>
  <manifest>
    <item id="css" href="style.css" media-type="text/css"/>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
{manifest}
  </manifest>
  <spine toc="ncx">
{spine}
  </spine>
</package>
"""


def _archive(files: list[tuple[str, bytes]]) -> bytes:
    """The EPUB as bytes: `mimetype` first and stored, the rest deflated,
    every entry on one date so the same story exports the same bytes."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED if name == "mimetype" else zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, data)
    return buffer.getvalue()


def _identifier(story: ExportedStory) -> str:
    """The book's identifier: a UUID5 over what the story is, so the same
    story names the same book and two stories never share one."""
    seed = "\n".join([story.title, *(message.body for message in story.messages)])
    return f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, seed)}"


def _moment(moment: datetime) -> str:
    """A datetime as the package's dcterms:modified requires it: UTC, to
    the second, `YYYY-MM-DDTHH:MM:SSZ`."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------- the turns ----------


def _turn(message: ExportedMessage) -> str:
    """One reply as the read-only view draws it: typeset prose."""
    prose = _body(message.body) or _BLANK
    return f"""\
  <article class="otk-reply">
    <div class="otk-typeset otk-prose">
    {prose}
    </div>
  </article>"""


def _body(text: str) -> str:
    """A body as the page reads it: the notes left out (the model's private
    asides are not story), a blank line breaks a paragraph, and each
    paragraph is typeset whole, so a quote closed in one cannot leak into
    the next."""
    kept = "".join(
        part.text
        for part in parse_reply(text)
        if not (isinstance(part, ToolCall) and part.name == "note")
    )
    paragraphs = [
        _paragraph(block) for block in _PARAGRAPH.split(kept.strip("\n")) if block.strip()
    ]
    return "\n    ".join(paragraphs)


def _paragraph(block: str) -> str:
    parts = _Typesetter().runs(block)
    spoken = bool(parts) and all(part.spoken for part in parts)
    inner = "".join(_draw(part, spoken) for part in parts)
    if spoken:
        # one accent, two shapes: an all-speech paragraph takes it whole
        inner = f'<span class="otk-prose--dialogue">{inner}</span>'
    return f"<p>{inner}</p>"


def _draw(run: _Run, whole_paragraph_spoken: bool) -> str:
    node = _text(run.text)
    if run.code:
        node = f'<code class="otk-code">{node}</code>'
    if run.em:
        node = f"<em>{node}</em>"
    if run.strong:
        node = f"<strong>{node}</strong>"
    if run.spoken and not whole_paragraph_spoken:
        node = f'<span class="otk-quote">{node}</span>'
    return node


# ---------- the typesetter ----------

# Opening quote → the marks that may answer it. `“` both opens English
# speech and closes German, the straight quote closes itself, and `„`
# takes either curly mark because the strict pairing is rarely typed.
_CLOSERS = {"«": "»", "“": "”", "„": "“”", '"': '"'}

# The ASCII hyphen counts as a dash: models type it for the convention.
_DASHES = "—–-"  # noqa: RUF001

# A dash hands over to (or back from) the attribution only after
# sentence punctuation.
_HANDOVER_AFTER = ",.!?…:;"

# What may emphasise: `_` is held to a stricter rule, since it lives
# inside file names and snake_case where `*` does not.
_MARKS = "*_"

# A line that is nothing but three or more of one mark is Markdown's
# thematic break, a scene break as models write one: the characters
# themselves, never an emphasis that opens and a dash that speaks.
_BREAK = re.compile(r"^\s*(?:\*\s*){3,}$|^\s*(?:-\s*){3,}$|^\s*(?:_\s*){3,}$")

# A fence line is block structure: the characters typed, never three code
# spans flipping.
_FENCE = re.compile(r"^ {0,3}`{3,}")


def _word(ch: str) -> bool:
    """Whether a character is a letter or a number, the mark rules' word."""
    return ch.isalnum()


class _Typesetter:
    """One paragraph read into runs, the page's rule (`kit/prose.js`),
    which copies the terminal's dialogue convention: paired quotes open
    and close a spoken span, a line opening with a dash is spoken until a
    dash after sentence punctuation hands over to the attribution, and
    `*em*`, `**strong**` and `` `code` `` are the inline marks."""

    def __init__(self) -> None:
        self.out: list[_Run] = []
        self.text = ""
        self.spoken = False
        self.em = False
        self.strong = False
        self.code = False
        self.closer = ""
        self.outer = False
        self.dash_line = False
        self.at_line_start = True
        self.last_sig = ""
        self.prev = ""
        self.escaped = False
        self.pending = ""
        self.em_mark = ""
        self.strong_mark = ""

    def runs(self, paragraph: str) -> list[_Run]:
        for i, line in enumerate(paragraph.split("\n")):
            if i:
                self.consume("\n")
            if _BREAK.match(line) or _FENCE.match(line):
                self.cut()
                for ch in line:
                    self.take(ch)
            else:
                for ch in line:
                    self.consume(ch)
        # A mark still waiting at the end closes an open span, most often
        # (`*worn*` ending a line) — otherwise it is a character typed.
        if self.pending:
            if self.em_mark == self.pending:
                self.flip("em")
            else:
                self.take(self.pending)
        self.cut()
        return self.out

    def cut(self) -> None:
        if self.text:
            self.out.append(_Run(self.text, self.spoken, self.em, self.strong, self.code))
        self.text = ""

    def take(self, ch: str) -> None:
        self.text += ch
        self.prev = ch
        if ch not in " \n":
            self.last_sig = ch
        self.at_line_start = ch == "\n"
        if ch == "\n":
            self.dash_line = False

    def flip(self, flag: str) -> None:
        self.cut()
        setattr(self, flag, not getattr(self, flag))

    def dialogue(self, ch: str) -> bool:
        if self.closer:
            if ch not in self.closer:
                return False
            self.take(ch)  # the closing mark belongs to the speech
            self.closer = ""
            self.cut()
            # back to whatever the quote interrupted, not always narration
            self.spoken = self.outer
            return True
        if ch in _CLOSERS:
            self.cut()
            self.outer = self.spoken
            self.spoken = True
            self.closer = _CLOSERS[ch]
            self.take(ch)  # an opening one joins it
            return True
        if ch not in _DASHES:
            return False
        if self.at_line_start:
            self.cut()
            self.dash_line = True
            self.spoken = True
            self.take(ch)
            return True
        if self.dash_line and self.last_sig in _HANDOVER_AFTER:
            self.cut()
            self.spoken = not self.spoken
            self.take(ch)
            return True
        return False

    def single(self, mark: str, ch: str) -> bool:
        if self.em_mark == mark and (mark == "*" or not _word(ch)):
            self.flip("em")
            self.em_mark = ""
            return True
        opens = not self.em_mark and ch not in " \n" and (mark == "*" or not _word(self.prev))
        if not opens:
            return False
        self.flip("em")
        self.em_mark = mark
        return True

    def consume(self, ch: str) -> None:
        if self.escaped:
            self.escaped = False
            self.take(ch)
            return
        # Inside a code span nothing else is markup.
        if self.code:
            if ch == "`":
                self.flip("code")
            else:
                self.take(ch)
            return
        if self.pending:
            mark, self.pending = self.pending, ""
            if ch == mark:
                # Doubled: weight, which closes only on its own mark.
                if self.strong_mark == mark:
                    self.flip("strong")
                    self.strong_mark = ""
                elif not self.strong_mark:
                    self.flip("strong")
                    self.strong_mark = mark
                else:
                    self.take(mark)
                    self.take(mark)
                return
            if not self.single(mark, ch):
                self.take(mark)
            self.consume(ch)  # the character after the mark, under the new state
            return
        if ch == "\\":
            self.escaped = True
            return
        if ch in _MARKS:
            self.pending = ch
            return
        if ch == "`":
            self.flip("code")
            return
        if self.dialogue(ch):
            return
        self.take(ch)


# ---------- the text ----------


def _xml(text: str) -> str:
    """Text made XML-safe, quotes included, for a node or an attribute."""
    return escape(text, {'"': "&quot;"})


def _text(text: str) -> str:
    """A run's text as XHTML: escaped, its line breaks kept as `<br/>`, the
    page's pre-wrap read without the pre."""
    return _xml(text).replace("\n", "<br/>")


# ---------- the stylesheet ----------

# The app's design tokens, copied from `otaku/web/static/app.css`'s :root
# (its color-scheme left to the reader), then the transcript's own rules,
# adapted where a book differs from a screen: no viewport widths, and every
# size in em so the reader's type size still rules.
_STYLE = """\
/* The design tokens, as the app sets them: the palette, the faces, the
   scale the read-only view is set in. */
:root {
  /* -- ground ------------------------------------------------------------- */
  --otk-desk:        oklch(0.928 0.005 175);  /* the surface the page lies on */
  --otk-spine-bg:    oklch(0.912 0.005 175);  /* the app's left rail         */
  --otk-paper:       oklch(0.984 0.005 95);   /* the page, panels, dialogs   */
  --otk-well:        oklch(0.955 0.008 95);   /* inside an editable field    */
  --otk-edit-bg:     oklch(0.996 0.003 95);   /* an open field, being typed  */
  --otk-band:        oklch(0.968 0.007 95);   /* footers, rails, index       */

  /* -- ink ---------------------------------------------------------------- */
  --otk-ink:         oklch(0.215 0.008 120);  /* titles, primary button      */
  --otk-body:        oklch(0.27 0.012 90);    /* running prose               */
  --otk-muted:       oklch(0.45 0.01 150);    /* labels, secondary text      */
  --otk-faint:       oklch(0.68 0.008 150);   /* read-only, hints, absent    */

  /* -- rules -------------------------------------------------------------- */
  --otk-line:        oklch(0.865 0.006 165);  /* panel edges, hard rules     */
  --otk-line-soft:   oklch(0.90 0.012 95);    /* rules inside paper          */

  /* -- accent and status -------------------------------------------------- */
  --otk-accent:      oklch(0.55 0.13 55);     /* rules, marks, selection     */
  --otk-accent-ink:  oklch(0.51 0.125 50);    /* accent used as text         */
  --otk-accent-tint: oklch(0.55 0.13 55 / 0.08);
  --otk-dialogue:    oklch(0.47 0.13 244);    /* spoken lines                */
  --otk-dialogue-weight: inherit;             /* their weight, if not the prose's */
  --otk-em:          inherit;                 /* the model's *emphasis*: italic, no colour */
  --otk-strong:      inherit;                 /* its **weight** mark, likewise */
  --otk-strong-weight: 600;                   /* a real cut, not a synthesised 700 */
  --otk-ok:          oklch(0.58 0.11 150);    /* connected, resident         */
  --otk-danger:      oklch(0.5 0.14 30);      /* delete, stop, and failures  */

  /* -- three voices, one job each ----------------------------------------- */
  --otk-font-prose:   'Newsreader', 'Literata', Georgia, serif;
  --otk-font-display: 'Archivo', 'IBM Plex Sans', system-ui, sans-serif;
  --otk-font-mono:    'IBM Plex Mono', ui-monospace, monospace;

  --otk-leading-page:  1.68;
  --otk-track-label:   0.22em;
}

/* The book's page: the reader's own type size rules, as an EPUB's should,
   so everything below is em against it. */
html { font-size: 1em; }
body {
  margin: 0;
  font-family: var(--otk-font-prose);
  font-size: 1em;
  line-height: var(--otk-leading-page);
  color: var(--otk-body);
}
a { color: var(--otk-accent-ink); text-decoration: none; }

/* -- the title page ------------------------------------------------------ */
.otk-title-page { margin-top: 30%; text-align: center; }
.otk-title {
  margin: 0;
  font-family: var(--otk-font-prose);
  font-size: 2.2em;
  font-weight: 500;
  line-height: 1.2;
  color: var(--otk-ink);
  text-wrap: balance;
}
.otk-title__rule {
  display: block;
  width: 3.2em;
  height: 2px;
  margin: 1.4em auto 0;
  background: var(--otk-accent);
}

/* -- the contents -------------------------------------------------------- */
.otk-contents__head {
  margin: 0 0 2em;
  padding: 0;
  font-family: var(--otk-font-display);
  font-size: 0.8em;
  font-weight: 800;
  letter-spacing: var(--otk-track-label);
  text-transform: uppercase;
  text-indent: 0;
  color: var(--otk-accent-ink);
}
.otk-contents__item {
  margin: 0 0 0.9em;
  padding: 0;
  text-indent: 0;
}
.otk-contents__item a { color: var(--otk-body); }
/* Fallback if a reader ever displays nav.xhtml directly. */
#toc .otk-contents {
  margin: 0;
  padding: 0;
  list-style: none;
  list-style-type: none;
}
#toc .otk-contents li {
  margin: 0 0 0.9em;
  padding: 0;
  list-style: none;
  list-style-type: none;
  text-indent: 0;
}
.otk-contents a { color: var(--otk-body); }

/* -- the transcript ------------------------------------------------------ */
/* The same turns the page draws: prose with its marks, a played line
   centred under its rubric, a chapter under its heading. */
.otk-transcript { display: block; }
.otk-prose {
  margin: 0;
  font-family: var(--otk-font-prose);
  line-height: var(--otk-leading-page);
  color: var(--otk-body);
  text-wrap: pretty;
  overflow-wrap: anywhere;
}
.otk-prose p { margin: 0 0 0.85em; }
.otk-prose p:last-child { margin-bottom: 0; }
/* The model's own marks take no colour of their own: they read in
   whatever they stand in. */
.otk-prose em { font-style: italic; color: var(--otk-em); }
.otk-prose strong { font-weight: var(--otk-strong-weight); color: var(--otk-strong); }
/* Spoken lines take a colour of their own, and stay upright. */
.otk-quote,
.otk-prose--dialogue { color: var(--otk-dialogue); font-weight: var(--otk-dialogue-weight); }
.otk-code { font-family: var(--otk-font-mono); font-size: 0.85em; }

/* A reply: its prose, one block after another. */
.otk-reply { margin: 0 0 1.8em; }

/* A chapter: a heading between turns, its number on a rule either side and
   its title under it. */
.otk-chapter { margin: 0 0 2.6em; text-align: center; }
.otk-chapter__num {
  display: block;
  font-family: var(--otk-font-mono);
  font-size: 0.6em;
  letter-spacing: 0.26em;
  text-transform: uppercase;
  color: var(--otk-accent);
}
.otk-chapter__num::before,
.otk-chapter__num::after {
  content: "";
  display: inline-block;
  width: 3em;
  height: 1px;
  margin: 0 0.9em;
  vertical-align: middle;
  background: var(--otk-line);
}
.otk-chapter__title {
  margin: 0.6em 0 0;
  font-family: var(--otk-font-prose);
  font-size: 1.6em;
  font-weight: 500;
  line-height: 1.25;
  letter-spacing: -0.005em;
  color: var(--otk-ink);
  text-wrap: balance;
}

/* What a message with no text is drawn as, so a turn never vanishes. */
.blank { color: var(--otk-faint); font-style: italic; }
"""
