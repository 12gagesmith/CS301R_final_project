"""Tests for scripts/build_walkthrough_chunks.py and the chunks it wrote.

The first group feeds small pieces of wikitext through the renderer. The
second checks data/bulbapedia/chunks.jsonl, built from the committed
Bulbapedia export, including that it matches a fresh build.
"""

import importlib.util
import json
import sys
from pathlib import Path

import mwparserfromhell
import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "build_walkthrough_chunks.py"

spec = importlib.util.spec_from_file_location("build_walkthrough_chunks", SCRIPT)
build = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = build  # dataclasses look the module up while it loads
spec.loader.exec_module(build)


def render(wikitext: str, game="red-blue") -> tuple[str, build.Renderer]:
    renderer = build.Renderer(game)
    return build.tidy(renderer.render(mwparserfromhell.parse(wikitext))), renderer


def page(text: str, title="Walkthrough:Pokémon Red and Blue/Part 5") -> build.Page:
    game, part = build.match_walkthrough(title)
    return build.Page(title=title, revision=1, text=text, game=game, part=part)


# Rendering ----------------------------------------------------------------------------

def test_inline_templates_become_words():
    text, renderer = render(
        "{{p|Starmie}}, {{rt|3|Kanto}}, the {{badge|Cascade}}, {{TM|11|BubbleBeam}}, "
        "{{type|Rock}} attacks, {{m|Teleport|its only move}}, {{2t|Rock|Water}}, "
        "{{pdollar}}500, [[Pewter City]], [[Professor's assistant|aides]]"
    )
    assert text == (
        "Starmie, Route 3, the Cascade Badge, TM11 (BubbleBeam), Rock-type attacks, "
        "its only move, Rock/Water, ₽500, Pewter City, aides"
    )
    assert not renderer.unhandled


def test_gen_2_inline_templates_become_words():
    text, renderer = render(
        "{{jo|Mom}} and {{jo|Webster|the guard}} in {{to|Azalea}}; {{cat|baby Pokémon}}; "
        "1st {{bag2|Sun Stone}}; the word {{uwr|ESCAPE}}; {{wp|Daylight saving time|Daylight Saving Time}}; "
        "the {{player}}; the {{safari|Kanto}}; a former {{pkmn|Champion}}; {{game|Gold and Silver|s}}; "
        "{{PK}}{{MN}} Trainer{{left clear}}",
        game="gold-silver",
    )
    assert text == (
        "Mom and the guard in Azalea; baby Pokémon; 1st Sun Stone; the word ESCAPE; Daylight Saving Time; "
        "the player; the Safari Zone; a former Pokémon Champion; Pokémon Gold and Silver; PKMN Trainer"
    )
    assert not renderer.unhandled


def test_superscript_notes_name_the_version_time_or_day():
    text, _ = render(
        "{{p|Growlithe}}{{sup/2|G}} / {{p|Vulpix}}{{sup/2|S}}; from the man on the roof{{sup/t|Night}}; "
        "from Tuscany{{dotw|Tu}}, Sunny{{dotw|Sun}}",
        game="gold-silver",
    )
    assert text == (
        "Growlithe (Gold) / Vulpix (Silver); from the man on the roof (Night); "
        "from Tuscany (Tuesday), Sunny (Sunday)"
    )


def test_unown_sprites_become_letters_and_other_sprites_are_dropped():
    text, _ = render(
        "{| class=\"roundy\"\n|-\n! Pokémon !! Unown Forms Unlocked\n|-\n"
        "| {{MSP/3|140|Kabuto}} {{p|Kabuto}} || {{MSP/3|201|Unown}} {{MSP/3|201B|Unown}} {{MSP/3|201C|Unown}}\n|}",
        game="gold-silver",
    )
    assert text == "Pokémon | Unown Forms Unlocked\nKabuto | A B C"


def test_images_comments_and_layout_templates_are_dropped():
    text, renderer = render(
        "[[File:Cerulean Gym RBY.png|thumb|Cerulean Gym]]<!-- note -->"
        "{{roundy}}{{water color light}}{{sign|RBY|header}}Gym text"
    )
    assert text == "Gym text"
    assert not renderer.unhandled


def test_battle_team_lists_types_and_moves():
    text, _ = render(
        "{{Party\n| name = {{color2|000|Blue (game)|Blue}}\n| location = Cerulean City\n"
        "| prize = {{pdollar}}595\n| caption = {{PlayerChoice|0001|Bulbasaur}}\n}}\n"
        "{{Pokémon\n| pokemon = Pidgeotto\n| type1 = Normal\n| type2 = Flying\n| level = 18\n"
        "| move1 = Gust | move1type = Flying\n| move2 = Quick Attack | move2type = Normal\n}}\n"
        "{{Pokémon\n| pokemon = Abra\n| type1 = Psychic\n| level = 15\n| move1 = Teleport\n}}\n"
        "{{Party/end}}"
    )
    assert text == (
        "Battle: Blue, Cerulean City (if you chose Bulbasaur; prize ₽595)\n"
        "- Pidgeotto Lv18 (Normal/Flying): Gust, Quick Attack\n"
        "- Abra Lv15 (Psychic): Teleport"
    )


def test_gym_keeps_the_leaders_team_and_drops_its_trainers():
    text, _ = render(
        "{{WalkthroughGym\n| name = Cerulean Gym\n| trainers =\n{{Trainerheader|Water}}\n"
        "{{Trainerentry|Spr RG Swimmer.png|game=1|Swimmer||80|1|116|Horsea||16|None}}\n"
        "| party =\n{{Party\n| name = Misty\n| location = Cerulean Gym\n| prize = ₽2,079\n}}\n"
        "{{Pokémon\n| pokemon = Starmie\n| type1 = Water\n| type2 = Psychic\n| level = 21\n"
        "| move1 = BubbleBeam\n}}\n{{Party/end}}\n}}"
    )
    assert text == "Battle: Misty, Cerulean Gym (prize ₽2,079)\n- Starmie Lv21 (Water/Psychic): BubbleBeam"


def test_battle_adds_the_trainer_class_held_items_and_shininess():
    text, _ = render(
        "{{Party\n| class = Leader\n| name = {{color2|000000|Whitney}}\n| location = Goldenrod Gym\n}}\n"
        "{{Pokémon\n| pokemon = Snorlax\n| type1 = Normal\n| level = 50\n| held = Leftovers\n"
        "| gender = both\n| move1 = Rest\n}}\n"
        "{{Pokémon\n| pokemon = Gyarados\n| type1 = Water\n| type2 = Flying\n| level = 30\n| shiny = yes\n"
        "| move1 = Thrash\n}}\n{{Party/end}}",
        game="gold-silver",
    )
    assert text == (
        "Battle: Leader Whitney, Goldenrod Gym\n"
        "- Snorlax Lv50 (Normal) holding Leftovers: Rest\n"
        "- Gyarados Lv30 (Water/Flying), Shiny: Thrash"
    )


@pytest.mark.parametrize("party, line", [
    # Shown as "Executive", linked to Petrel: the GSC executives are unnamed in the game.
    ("| class = Rocket\n| name = {{color2|000|Petrel|Executive}}", "Battle: Rocket Executive (Petrel)"),
    ("| name = {{color2|000|Silver (game)|???}}", "Battle: ??? (Silver)"),
    ("| name = {{color2|000|Silver (game)|Silver}}", "Battle: Silver"),
    # The class isn't repeated when the name already starts with it.
    ("| class = Executive\n| name = {{color2|000|Proton|Executive}}", "Battle: Executive (Proton)"),
])
def test_battle_names_add_the_name_they_link_to(party, line):
    text, _ = render(f"{{{{Party\n{party}\n}}}}\n{{{{Party/end}}}}", game="gold-silver")
    assert text == line


def test_items_table_lists_items_and_labels_one_version_items():
    text, _ = render(
        '{| class="expandable"\n|-\n! Items\n|-\n|\n{{Itlisth|cave}}\n'
        "{{Itemlist|Rare Candy|Behind the house ''(hidden)''|R=yes|B=yes}}\n"
        "{{Itemlist|TM Water|From Misty|R=yes|B=yes|display={{TM|11|BubbleBeam}}}}\n"
        "{{Itemlist|Nugget|On the bridge|R=yes|B=no}}\n"
        "{{itemlist/2|Dome Fossil|Helix Fossil|Main chamber|R=yes|B=yes}}\n"
        "{{Itlistfoot|cave}}\n|}"
    )
    assert text == (
        "Items:\n"
        "- Rare Candy: Behind the house (hidden)\n"
        "- TM11 (BubbleBeam): From Misty\n"
        "- Nugget: On the bridge (Red only)\n"
        "- Dome Fossil or Helix Fossil: Main chamber"
    )


@pytest.mark.parametrize("game, flags, label", [
    ("gold-silver", "G=yes|S=yes", ""),
    ("gold-silver", "G=yes", " (Gold only)"),  # a missing flag means the version doesn't have it
    ("gold-silver", "S=yes", " (Silver only)"),
    ("crystal", "C=yes", ""),
    ("crystal", "G=yes|S=yes", ""),  # flagged for none of Crystal's versions: a mistake in the source
])
def test_item_labels_follow_the_walkthroughs_versions(game, flags, label):
    text, _ = render(f"{{{{Itemlist|Rainbow Wing|Radio Tower|{flags}}}}}", game=game)
    assert text == f"- Rainbow Wing: Radio Tower{label}"


def test_every_walkthrough_has_its_versions():
    assert set(build.GAME_VERSIONS) == set(build.WALKTHROUGHS.values())


@pytest.mark.parametrize("rows", [
    "{{catch/header|mountain|no}}\n{{catch/entry1|016|Pidgey|yes|yes|no|Grass|6-8|45%|type1=Normal}}",
    "{{Trainerheader|mountain}}\n{{Trainerentry|Spr RG Lass.png|game=1|Lass||135|1|016|Pidgey||9|||}}",
    "{{shop|Mart}}\n{{shoprow|{{shopitem|Potion|300}}}}",
])
def test_wild_pokemon_trainer_and_shop_tables_are_dropped(rows):
    text, renderer = render(f'Before.\n{{| class="expandable"\n|-\n! Heading\n|-\n|\n{rows}\n|}}\nAfter.')
    assert text == "Before.\n\nAfter."
    assert not renderer.unhandled


def test_informational_tables_become_rows_and_keep_bold():
    text, _ = render(
        "{| style=\"margin: auto;\"\n|-\n! Question\n! colspan=\"2\" | Answers\n"
        "|-\n| 1. {{p|Caterpie}} evolves into {{p|Butterfree}}?\n| '''Yes'''\n| No\n|}"
    )
    assert text == "Question | Answers\n1. Caterpie evolves into Butterfree? | **Yes** | No"


def test_unknown_template_is_dropped_and_counted():
    text, renderer = render("Before {{Mystery|x}} after {{mystery|y}}.")
    assert text == "Before after ."
    assert renderer.unhandled == {"mystery": 2}


# Chunking -----------------------------------------------------------------------------

def test_a_chunk_is_a_level_3_section_with_its_subsections():
    chunks = build.page_chunks(page(
        "{{WalkthroughNotice|RB}}\n"
        "==Cerulean City==\nCity intro.\n"
        "===Cerulean Gym===\nGym text.\n====After the Gym====\nMore gym text.\n"
        "===Empty===\n{{roundy}}\n"
        "==Route 24==\n===Nugget Bridge===\nBridge text.\n"
    ), build.Renderer())
    assert [(c["id"], c["headings"]) for c in chunks] == [
        ("red-blue-p05-01", ["Cerulean City"]),
        ("red-blue-p05-02", ["Cerulean City", "Cerulean Gym"]),
        ("red-blue-p05-03", ["Route 24", "Nugget Bridge"]),
    ]
    assert chunks[1]["text"] == (
        "Pokémon Red and Blue › Part 5 › Cerulean City › Cerulean Gym\n\n"
        "Gym text.\n\nAfter the Gym\n\nMore gym text."
    )
    assert chunks[0]["game"] == "red-blue" and chunks[0]["revision"] == 1


def test_page_from_an_unknown_walkthrough_is_an_error():
    with pytest.raises(build.BuildError, match="WALKTHROUGHS"):
        build.match_walkthrough("Walkthrough:Pokémon Ruby and Sapphire/Part 1")


def test_main_pages_are_recognized():
    assert build.match_walkthrough("Walkthrough:Pokémon Yellow") == ("yellow", None)
    assert build.match_walkthrough("Walkthrough:Pokémon Yellow/Part 12") == ("yellow", 12)


# The notice file ----------------------------------------------------------------------

def test_part_ranges():
    assert build.part_range([3, 1, 2]) == "parts 1–3"
    assert build.part_range([2, 5]) == "parts 2, 5"
    assert build.part_range([4]) == "part 4"


def test_export_date_comes_from_the_file_name():
    assert build.export_date(Path("Bulbapedia-20261204183210.xml")) == "2026-12-04"
    assert build.export_date(Path("walkthroughs.xml")) is None


def test_page_urls_are_encoded():
    assert build.page_url("Walkthrough:Pokémon Red and Blue") == (
        "https://bulbapedia.bulbagarden.net/wiki/Walkthrough:Pok%C3%A9mon_Red_and_Blue"
    )


# The committed chunks -----------------------------------------------------------------

@pytest.fixture(scope="module")
def chunks():
    with build.DEFAULT_OUT.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def find(chunks, game, heading):
    matches = [c for c in chunks if c["game"] == game and c["headings"][-1] == heading]
    assert matches, f"no {game} chunk headed {heading!r}"
    return matches


def test_committed_chunks_match_a_fresh_build(chunks):
    built, unhandled = build.build_chunks(build.DEFAULT_RAW_DIR)
    assert built == chunks, "chunks.jsonl is out of date; run scripts/build_walkthrough_chunks.py"
    assert not unhandled


def test_committed_notice_matches_a_fresh_build():
    notice = build.DEFAULT_NOTICE.read_text(encoding="utf-8")
    assert notice == build.notice_text(build.DEFAULT_RAW_DIR), (
        "NOTICE is out of date; run scripts/build_walkthrough_chunks.py"
    )


def test_notice_credits_bulbapedia_and_lists_the_sources():
    notice = build.DEFAULT_NOTICE.read_text(encoding="utf-8")
    assert notice.startswith("The files in this folder are adapted from Bulbapedia")
    assert "https://creativecommons.org/licenses/by-nc-sa/2.5/" in notice
    assert "may not be used commercially" in notice
    assert "- Walkthrough:Pokémon Red and Blue, parts 1–17" in notice
    assert "- Walkthrough:Pokémon Yellow, parts 1–17" in notice
    assert "- Walkthrough:Pokémon Gold and Silver, parts 1–29" in notice
    assert "- Walkthrough:Pokémon Crystal, parts 1–29" in notice
    assert "Main page as exported: https://bulbapedia.bulbagarden.net/w/index.php?oldid=4244618" in notice
    assert "Main page as exported: https://bulbapedia.bulbagarden.net/w/index.php?oldid=4245550" in notice
    assert "Main page as exported: https://bulbapedia.bulbagarden.net/w/index.php?oldid=4317620" in notice
    assert "Main page as exported: https://bulbapedia.bulbagarden.net/w/index.php?oldid=4315928" in notice
    assert notice.rstrip().endswith("Pokémon and Pokémon character names are trademarks of Nintendo.")


def test_chunks_cover_every_game_from_part_pages_only(chunks):
    assert {c["game"] for c in chunks} == {"red-blue", "yellow", "gold-silver", "crystal"}
    assert all("/Part " in c["page"] for c in chunks)
    assert len({c["id"] for c in chunks}) == len(chunks)
    assert 750 <= len(chunks) <= 900


def test_no_wiki_markup_is_left(chunks):
    for c in chunks:
        for markup in ("{{", "}}", "[[", "]]", "{|", "|}", "<"):
            assert markup not in c["text"], f"{markup!r} left in {c['id']}"


def test_every_chunk_starts_with_its_heading_line(chunks):
    for c in chunks:
        game_name = c["page"].split(":", 1)[1].split("/")[0]
        part = c["page"].rsplit(" ", 1)[1]
        expected = " › ".join([game_name, f"Part {part}", *c["headings"]])
        assert c["text"].split("\n", 1)[0] == expected


def test_misty_chunk_has_her_team(chunks):  # question 10
    (misty,) = find(chunks, "red-blue", "Cerulean Gym")
    assert "Battle: Misty, Cerulean Gym" in misty["text"]
    assert "- Starmie Lv21 (Water/Psychic): Tackle, Water Gun, BubbleBeam" in misty["text"]
    (yellow_misty,) = find(chunks, "yellow", "Cerulean Gym")
    assert yellow_misty["text"].startswith("Pokémon Yellow › Part 5 › Cerulean City › Cerulean Gym")


def test_rock_tunnel_has_a_chunk_in_both_games(chunks):  # question 11
    for game in ("red-blue", "yellow"):
        (tunnel,) = find(chunks, game, "Rock Tunnel")
        assert "Flash" in tunnel["text"]


def test_cinnabar_quiz_marks_the_answers(chunks):
    (gym,) = find(chunks, "red-blue", "Cinnabar Gym")
    assert "1. Caterpie evolves into Butterfree? | **Yes** | No" in gym["text"]


def test_whitney_chunk_has_her_team(chunks):
    for game in ("gold-silver", "crystal"):
        (gym,) = find(chunks, game, "Goldenrod Gym")
        assert "Battle: Leader Whitney, Goldenrod Gym" in gym["text"]
        assert "- Miltank Lv20 (Normal)" in gym["text"]


def test_gold_and_silver_only_items_are_labeled(chunks):
    (tower,) = [c for c in chunks if c["id"] == "gold-silver-p12-04"]
    assert "- Rainbow Wing: 5F; from the Director, after defeating Team Rocket (Gold only)" in tower["text"]
    assert "- Silver Wing: 5F; from the Director, after defeating Team Rocket (Silver only)" in tower["text"]
    assert not any(c["game"] == "crystal" and " only)" in c["text"] for c in chunks)
