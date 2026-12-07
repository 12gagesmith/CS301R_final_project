#!/usr/bin/env python3
"""Build the walkthrough chunks for search_guide from the Bulbapedia export.

Reads every Special:Export XML file in data/bulbapedia/raw/ and writes
data/bulbapedia/chunks.jsonl, one chunk per line, plus data/bulbapedia/NOTICE,
which credits Bulbapedia and lists the source pages as the license requires.
"Walkthrough parsing and chunking" and "Licensing" in SPEC.md have the rules.

Usage:
    python scripts/build_walkthrough_chunks.py [--raw-dir data/bulbapedia/raw]
        [--out data/bulbapedia/chunks.jsonl] [--notice data/bulbapedia/NOTICE]

A chunk is one level-3 (===) section with its subsections, or the text under
a level-2 (==) heading before its first ===. Its text starts with a heading
line such as "Pokémon Red and Blue › Part 5 › Cerulean City › Cerulean Gym".
Battle teams, item locations and small informational tables become text.
Wild Pokémon, trainer and shop tables are left out. A template with no rule
here is left out too, and the run ends by listing those templates.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import mwparserfromhell
from mwparserfromhell.nodes import (
    Argument,
    Comment,
    ExternalLink,
    Heading,
    HTMLEntity,
    Tag,
    Template,
    Text,
    Wikilink,
)
from mwparserfromhell.wikicode import Wikicode

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RAW_DIR = ROOT / "data" / "bulbapedia" / "raw"
DEFAULT_OUT = ROOT / "data" / "bulbapedia" / "chunks.jsonl"
DEFAULT_NOTICE = ROOT / "data" / "bulbapedia" / "NOTICE"
BULBAPEDIA = "https://bulbapedia.bulbagarden.net"
LICENSE_URL = "https://creativecommons.org/licenses/by-nc-sa/2.5/"

# Each walkthrough's main page and the PokéAPI version group it covers. Its
# parts are the pages named "<main page>/Part N". To add a game, export its
# pages, add a line here, and add its versions to GAME_VERSIONS.
WALKTHROUGHS = {
    "Walkthrough:Pokémon Red and Blue": "red-blue",
    "Walkthrough:Pokémon Yellow": "yellow",
    "Walkthrough:Pokémon Gold and Silver": "gold-silver",
    "Walkthrough:Pokémon Crystal": "crystal",
}

# The versions each walkthrough covers, by the letters its item lists flag them with.
GAME_VERSIONS = {"red-blue": "RB", "yellow": "Y", "gold-silver": "GS", "crystal": "C"}
VERSION_NAMES = {"R": "Red", "B": "Blue", "Y": "Yellow", "G": "Gold", "S": "Silver", "C": "Crystal"}
DAYS = {
    "mo": "Monday", "tu": "Tuesday", "we": "Wednesday", "th": "Thursday",
    "fr": "Friday", "sa": "Saturday", "su": "Sunday",
}

HEADING_SEPARATOR = " › "

# Templates that only affect how the page looks, or that belong to tables left
# out on purpose (wild Pokémon, trainers, shops). They're dropped without being
# reported.
SKIP_TEMPLATES = {
    "-", "bag", "infobox walkthrough", "itlistfoot", "itlisth", "left clear", "msp/6", "party/end",
    "project walkthroughs notice", "sign", "walkthroughnotice", "walkthroughprevnext",
}
SKIP_PATTERN = re.compile(
    r"(roundy\w*|[\w ]+ color( light| dark)?|locationcolor/\w+|catch/\w+|trainer\w*|shop\w*)"
)
# Tables made of these templates are left out entirely.
DROPPED_TABLE_PATTERN = re.compile(r"(catch/\w+|trainer\w*|shop\w*)")
ITEM_TEMPLATES = {"itemlist", "itemlist/2"}

FILE_LINK = re.compile(r"(?i):?(file|image|media|category):")
MAGIC_WORD = re.compile(r"__[A-Z]+__")


class BuildError(Exception):
    pass


# Reading the export -------------------------------------------------------------------

@dataclass
class Page:
    title: str
    revision: int
    text: str
    game: str
    part: int | None  # None for a walkthrough's main page

    @property
    def game_name(self) -> str:
        """'Walkthrough:Pokémon Red and Blue/Part 5' -> 'Pokémon Red and Blue'"""
        return self.title.split(":", 1)[1].split("/", 1)[0]


def match_walkthrough(title: str) -> tuple[str, int | None]:
    """The game ID and part number for a page title, or BuildError if it's unknown."""
    for main_page, game in WALKTHROUGHS.items():
        if title == main_page:
            return game, None
        match = re.fullmatch(re.escape(main_page) + r"/Part (\d+)", title)
        if match:
            return game, int(match.group(1))
    raise BuildError(
        f"The export has a page that matches no entry in WALKTHROUGHS: {title!r}. "
        "Add its walkthrough to WALKTHROUGHS in this script."
    )


def read_export(raw_dir: Path) -> list[Page]:
    files = sorted(raw_dir.glob("*.xml"))
    if not files:
        raise BuildError(f"No .xml files in {raw_dir}. Export the walkthrough pages first (see README.md).")
    pages: dict[str, Page] = {}
    for path in files:
        root = ET.parse(path).getroot()
        ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
        for element in root.iter(ns + "page"):
            title = element.findtext(ns + "title")
            revisions = element.findall(ns + "revision")
            if len(revisions) != 1:
                raise BuildError(
                    f"{path.name}: {title!r} has {len(revisions)} revisions. "
                    "Export with 'Include only the current revision' ticked."
                )
            if title in pages:
                raise BuildError(f"{title!r} appears in more than one export file.")
            game, part = match_walkthrough(title)
            revision = revisions[0]
            pages[title] = Page(
                title=title,
                revision=int(revision.findtext(ns + "id")),
                text=revision.findtext(ns + "text") or "",
                game=game,
                part=part,
            )
    return sorted(pages.values(), key=lambda p: (list(WALKTHROUGHS.values()).index(p.game), p.part or 0))


# Turning wikitext into plain text -----------------------------------------------------

def template_name(template: Template) -> str:
    return str(template.name).strip().lower()


def one_line(text: str) -> str:
    return " ".join(text.split())


class Renderer:
    """Turns parsed wikitext into plain text and counts templates it has no rule for.

    game is the game ID of the page being rendered; item lists need it to tell
    which of the walkthrough's versions an item is in.
    """

    def __init__(self, game: str | None = None) -> None:
        self.game = game
        self.unhandled: Counter[str] = Counter()
        self._table_depth = 0

    def render(self, code: Wikicode | None) -> str:
        if code is None:
            return ""
        return "".join(self.render_node(node) for node in code.nodes)

    def render_node(self, node) -> str:
        if isinstance(node, Text):
            return MAGIC_WORD.sub("", str(node.value))
        if isinstance(node, Wikilink):
            title = str(node.title).strip()
            if FILE_LINK.match(title):
                return ""
            return self.render(node.text) if node.text is not None else title.lstrip(":")
        if isinstance(node, Template):
            return self.template(node)
        if isinstance(node, Tag):
            return self.tag(node)
        if isinstance(node, HTMLEntity):
            return node.normalize()
        if isinstance(node, ExternalLink):
            return self.render(node.title) if node.title is not None else ""
        if isinstance(node, Heading):
            return "\n\n" + one_line(self.render(node.title)) + "\n"
        if isinstance(node, (Comment, Argument)):
            return ""
        return str(node)

    # Tags and tables

    def tag(self, node: Tag) -> str:
        name = str(node.tag).lower()
        if name == "table":
            return self.table(node)
        if name == "br":
            return " "
        if name in ("ref", "gallery"):
            return ""
        if name == "li":
            return "\n- "
        if name in ("dt", "dd", "hr"):
            return "\n"
        inner = self.render(node.contents)
        # Bold marks the answer in tables such as the Cinnabar Gym quiz, so keep it there.
        if name == "b" and self._table_depth and inner.strip():
            return f"**{inner.strip()}**"
        return inner

    def table(self, node: Tag) -> str:
        names = {template_name(t) for t in node.contents.filter_templates(recursive=True)}
        if any(DROPPED_TABLE_PATTERN.fullmatch(n) for n in names):
            return ""
        if names & ITEM_TEMPLATES:
            rows = [
                self.template(t)
                for t in node.contents.filter_templates(recursive=True)
                if template_name(t) in ITEM_TEMPLATES
            ]
            return "\n\nItems:\n" + "".join(rows) + "\n"

        self._table_depth += 1
        try:
            lines = []
            loose_cells: list[str] = []  # cells written before the table's first |-
            for child in node.contents.nodes:
                if isinstance(child, Tag) and str(child.tag).lower() == "tr":
                    lines.append(self.table_row(child.contents.nodes))
                elif isinstance(child, Tag) and str(child.tag).lower() in ("td", "th"):
                    loose_cells.append(one_line(self.render(child.contents)))
            if loose_cells:
                lines.insert(0, " | ".join(c for c in loose_cells if c))
        finally:
            self._table_depth -= 1
        return "\n\n" + "\n".join(line for line in lines if line) + "\n\n"

    def table_row(self, nodes) -> str:
        cells = [
            one_line(self.render(cell.contents))
            for cell in nodes
            if isinstance(cell, Tag) and str(cell.tag).lower() in ("td", "th")
        ]
        return " | ".join(c for c in cells if c)

    # Templates

    def args(self, template: Template):
        """A function that returns an argument as one line of text, or "" if it's missing.

        Each argument is rendered once, so an unhandled template inside it is
        counted once.
        """
        rendered: dict[str, str] = {}

        def arg(name: str | int) -> str:
            name = str(name)
            if name not in rendered:
                rendered[name] = (
                    one_line(self.render(template.get(name).value)) if template.has(name) else ""
                )
            return rendered[name]

        return arg

    def template(self, template: Template) -> str:
        name = template_name(template)
        a = self.args(template)

        # Words inside a sentence. The display text, where a template takes one,
        # is the second argument.
        if name in ("p", "t", "m", "ka", "ga", "tc", "stat", "status", "i", "ci", "isl", "jo", "cat", "wp"):
            return a(2) or a(1)
        if name == "type":
            return f"{a(1)}-type"
        if name in ("obp", "pcolor", "rtn", "to", "bag2", "uwr"):
            return a(1)
        if name in ("color", "color2", "dl", "key"):
            return a(3) or a(2)
        if name == "rt":
            return f"Route {a(1)}"
        if name == "prof":
            return f"Professor {a(1)}"
        if name == "badge":
            return f"{a(1)} Badge"
        if name in ("tm", "hm"):
            return f"{name.upper()}{a(1)} ({a(2)})" if a(2) else f"{name.upper()}{a(1)}"
        if name == "pdollar":
            return "₽"
        if name == "2t":
            return f"{a(1)}/{a(2)}"
        if name == "tt":
            return f"{a(1)} ({a(2)})" if a(2) else a(1)
        if name in ("pkmn", "game"):
            return f"Pokémon {a(1)}"
        if name == "safari":
            return "Safari Zone"
        if name == "player":
            return "player"
        if name in ("pk", "mn"):  # the in-game PKMN glyphs: {{PK}}{{MN}} Trainer
            return name.upper()
        # Notes Bulbapedia shows as superscripts: the version, time of day or day
        # of the week something applies to.
        if name in ("sup/1", "sup/2"):
            return f" ({VERSION_NAMES.get(a(1), a(1))})"
        if name == "sup/t":
            return f" ({a(1)})"
        if name == "dotw":
            return f" ({DAYS.get(a(1)[:2].lower(), a(1))})"
        if name == "msp/3":
            # A menu sprite. An Unown sprite stands for its letter (201B is
            # Unown B); any other sits beside the Pokémon's name, so it's dropped.
            return (a(1)[3:] or "A") if a(1).startswith("201") else ""
        if name == "playerchoice":
            return f"if you chose {a(2)}"
        if name == "blueeevee":
            if a("evolved") == "no":
                return f"if Blue's Eevee will evolve into {a(1)}"
            return f"if Blue's Eevee evolved into {a(1)}"

        # Battles, kept as text
        if name == "walkthroughgym":
            # Its trainer list is left out; its party is the leader's team.
            return self.render(template.get("party").value) if template.has("party") else ""
        if name == "party":
            return self.party(template, a)
        if name == "pokémon":
            return self.team_member(a)

        # Item locations, normally inside an Items table
        if name == "itemlist":
            return self.item(a, item=a("display") or a(1), place=a(2))
        if name == "itemlist/2":
            return self.item(a, item=f"{a(1)} or {a(2)}", place=a(3))

        if name in SKIP_TEMPLATES or SKIP_PATTERN.fullmatch(name):
            return ""
        self.unhandled[name] += 1
        return ""

    @staticmethod
    def party(template: Template, a) -> str:
        """'Battle: Leader Misty, Cerulean Gym (prize ₽2,079)' as its own line.

        A name that links to someone else's page gets that name added:
        {{color2|000|Petrel|Executive}} is 'Executive (Petrel)'.
        """
        who = a("name")
        linked = linked_name(template.get("name").value) if template.has("name") else ""
        if linked and linked not in who:
            who += f" ({linked})"
        if a("class") and not who.startswith(a("class")):
            who = f"{a('class')} {who}"
        where = a("locationname") or a("location")
        notes = [note for note in (a("caption"), a("prize") and f"prize {a('prize')}") if note]
        line = f"Battle: {who}" + (f", {where}" if where else "")
        if notes:
            line += f" ({'; '.join(notes)})"
        return f"\n\n{line}\n"

    @staticmethod
    def team_member(a) -> str:
        """'- Snorlax Lv50 (Normal) holding Leftovers: Headbutt, Rest'"""
        types = "/".join(t for t in (a("type1"), a("type2")) if t)
        moves = ", ".join(m for m in (a(f"move{i}") for i in range(1, 5)) if m)
        line = f"- {a('pokemon')} Lv{a('level')}"
        if types:
            line += f" ({types})"
        if a("shiny") == "yes":
            line += ", Shiny"
        if a("held") and a("held").lower() != "none":
            line += f" holding {a('held')}"
        if moves:
            line += f": {moves}"
        return line + "\n"

    def item(self, a, item: str, place: str) -> str:
        """'- Rainbow Wing: <where> (Gold only)'.

        A version flag set to "yes" puts the item in that version, and a missing
        one leaves it out. A row flagged for none of the walkthrough's versions
        is a mistake in the source, so it gets no label.
        """
        versions = GAME_VERSIONS[self.game]
        found = [VERSION_NAMES[v] for v in versions if a(v) == "yes"]
        label = f" ({' and '.join(found)} only)" if found and len(found) < len(versions) else ""
        return f"- {item}: {place}{label}\n"


def linked_name(code: Wikicode) -> str:
    """The page a name links to, without a suffix such as ' (game)', or '' if it has no link."""
    for node in code.nodes:
        if isinstance(node, Template) and template_name(node) == "color2" and node.has(2):
            target = str(node.get(2).value)
        elif isinstance(node, Wikilink):
            target = str(node.title)
        else:
            continue
        return re.sub(r"\s*\([^)]*\)$", "", one_line(target))
    return ""


def tidy(text: str) -> str:
    """Collapse spaces, strip each line, and leave at most one blank line in a row.

    A list stays together: no blank line between "- " items, or between a
    "Battle:" or "Items:" line and the list under it.
    """
    # Some pages write {{type|Fire}}-type, and {{type}} already adds "-type".
    text = text.replace("-type-type", "-type")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    out: list[str] = []
    for line in lines:
        if not line:
            if out and out[-1]:
                out.append(line)
            continue
        if line.startswith("- ") and len(out) >= 2 and not out[-1] and (
            out[-2].startswith(("- ", "Battle: ", "Items:"))
        ):
            out.pop()
        out.append(line)
    return "\n".join(out).strip()


# Splitting a page into chunks ---------------------------------------------------------

@dataclass
class Section:
    headings: list[str]
    pieces: list[str]
    has_text: bool = False


def page_chunks(page: Page, renderer: Renderer) -> list[dict]:
    """The chunks for one Part page, in page order."""
    renderer.game = page.game
    code = mwparserfromhell.parse(page.text)
    sections = [Section(headings=[], pieces=[])]  # text before the first heading
    location = None
    for node in code.nodes:
        if isinstance(node, Heading) and node.level <= 3:
            title = one_line(renderer.render(node.title))
            if node.level <= 2:
                location = title
                headings = [title]
            else:
                headings = [location, title] if location else [title]
            sections.append(Section(headings=headings, pieces=[]))
        elif isinstance(node, Heading):
            sections[-1].pieces.append(renderer.render_node(node))
        else:
            text = renderer.render_node(node)
            sections[-1].pieces.append(text)
            if text.strip():
                sections[-1].has_text = True

    chunks = []
    for section in sections:
        body = tidy("".join(section.pieces))
        if not section.has_text or not body:
            continue
        heading_line = HEADING_SEPARATOR.join([page.game_name, f"Part {page.part}", *section.headings])
        chunks.append({
            "id": f"{page.game}-p{page.part:02d}-{len(chunks) + 1:02d}",
            "game": page.game,
            "page": page.title,
            "revision": page.revision,
            "headings": section.headings,
            "text": f"{heading_line}\n\n{body}",
        })
    return chunks


def build_chunks(raw_dir: Path) -> tuple[list[dict], Counter[str]]:
    """All chunks from the export, plus the templates that had no rule."""
    renderer = Renderer()
    chunks = []
    for page in read_export(raw_dir):
        if page.part is None:
            continue  # a main page: an infobox and a contents table
        chunks.extend(page_chunks(page, renderer))
    return chunks, renderer.unhandled


# The notice file ----------------------------------------------------------------------

def page_url(title: str) -> str:
    return f"{BULBAPEDIA}/wiki/{quote(title.replace(' ', '_'), safe=':/')}"


def part_range(parts: list[int]) -> str:
    """[1, 2, 3] -> 'parts 1–3'; [2, 5] -> 'parts 2, 5'; [4] -> 'part 4'."""
    parts = sorted(parts)
    if len(parts) == 1:
        return f"part {parts[0]}"
    if parts == list(range(parts[0], parts[-1] + 1)):
        return f"parts {parts[0]}–{parts[-1]}"
    return "parts " + ", ".join(map(str, parts))


def export_date(path: Path) -> str | None:
    """Special:Export names its file after the time of the export: Bulbapedia-20261204183210.xml."""
    match = re.match(r"Bulbapedia-(\d{4})(\d{2})(\d{2})\d*\.xml$", path.name)
    return "-".join(match.groups()) if match else None


def notice_text(raw_dir: Path) -> str:
    """The NOTICE file for data/bulbapedia/: credit, license, changes and source pages."""
    pages = read_export(raw_dir)
    files = []
    for path in sorted(raw_dir.glob("*.xml")):
        date = export_date(path)
        files.append(
            f"- raw/{path.name}: the source pages, exported\n"
            f"  unchanged through Bulbapedia's Special:Export page{f' on {date}' if date else ''}."
        )
    sources = []
    for main_page in WALKTHROUGHS:
        walkthrough = [p for p in pages if p.title == main_page or p.title.startswith(main_page + "/")]
        if not walkthrough:
            continue
        parts = [p.part for p in walkthrough if p.part is not None]
        lines = [f"- {main_page}" + (f", {part_range(parts)}" if parts else ""), f"  {page_url(main_page)}"]
        main = [p for p in walkthrough if p.part is None]
        if main:
            lines.append(f"  Main page as exported: {BULBAPEDIA}/w/index.php?oldid={main[0].revision}")
        sources.append("\n".join(lines))

    return f"""\
The files in this folder are adapted from Bulbapedia
({BULBAPEDIA}) and are licensed under the
Creative Commons Attribution-NonCommercial-ShareAlike 2.5 license
(CC BY-NC-SA 2.5): {LICENSE_URL}

They may not be used commercially. They are not covered by any license
that applies to the code in this repository.

Files:
{chr(10).join(files)}
- chunks.jsonl: the same text converted from wiki markup to plain text,
  with the wild Pokémon, trainer and shop tables removed, battle teams,
  item lists and other tables rewritten as lines of text, and split into
  one piece per walkthrough section for search. The main pages are in the
  raw export only; the chunks come from the parts.
- walkthroughs.sqlite (built locally by scripts/build_walkthrough_embeddings.py,
  not in the repository): the chunks from chunks.jsonl with an embedding of
  each and a keyword index.

Source pages (the revision of each part is recorded in the raw export):
{chr(10).join(sources)}

This file is written by scripts/build_walkthrough_chunks.py.

Pokémon and Pokémon character names are trademarks of Nintendo.
"""


# Writing the files --------------------------------------------------------------------

def write_file(path: Path, text: str) -> None:
    """Write to a temporary file first, so a failed run leaves the old file alone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def chunks_jsonl(chunks: list[dict]) -> str:
    return "".join(json.dumps(chunk, ensure_ascii=False) + "\n" for chunk in chunks)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR,
                        help=f"Special:Export XML files (default: {DEFAULT_RAW_DIR})")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help=f"chunk file to write (default: {DEFAULT_OUT})")
    parser.add_argument("--notice", type=Path, default=DEFAULT_NOTICE,
                        help=f"notice file to write (default: {DEFAULT_NOTICE})")
    args = parser.parse_args()
    try:
        chunks, unhandled = build_chunks(args.raw_dir)
        notice = notice_text(args.raw_dir)
    except BuildError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    write_file(args.out, chunks_jsonl(chunks))
    write_file(args.notice, notice)

    print(f"Wrote {len(chunks)} chunks to {args.out} ({args.out.stat().st_size / 1e3:.0f} KB)")
    print(f"Wrote {args.notice}")
    for game in WALKTHROUGHS.values():
        sizes = [len(c["text"]) for c in chunks if c["game"] == game]
        if sizes:
            print(f"  {game:10} {len(sizes):4} chunks, median {statistics.median(sizes):.0f} "
                  f"characters, largest {max(sizes):,}")
    if unhandled:
        print("\nTemplates with no rule (left out):")
        for name, count in unhandled.most_common():
            print(f"  {count:5}  {{{{{name}}}}}")
    else:
        print("\nEvery template had a rule.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
