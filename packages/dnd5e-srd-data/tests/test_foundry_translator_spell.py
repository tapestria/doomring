"""Foundry spell yml → canonical Spell: uuid emission."""

from datetime import date
from pathlib import Path

from tools.translators.foundry import translate_spell_yaml

FIXTURE = Path(__file__).parent / "fixtures" / "foundry_pack_minimal"


def test_spell_carries_full_compendium_uuid():
    spell = translate_spell_yaml(
        yaml_path=FIXTURE / "spells" / "lightning-bolt.yml",
        ingest_date=date(2026, 5, 30),
        ingest_version="foundry-translator-v1",
    )
    assert spell.slug == "lightning-bolt"
    assert spell.foundry_uuid == "Compendium.dnd5e.spells24.Item.phbsplLightningB"


def test_sacred_flame_save_ignores_cover_by_translator_allowlist():
    from dnd5e_srd_data.schema.common import SaveActivity

    spell = translate_spell_yaml(
        yaml_path=FIXTURE / "spells" / "sacred-flame.yml",
        ingest_date=date(2026, 5, 30),
        ingest_version="foundry-translator-v1",
    )
    save = next(a for a in spell.activities if isinstance(a, SaveActivity))
    assert save.save.ignore_cover is True


def test_lightning_bolt_save_keeps_cover():
    from dnd5e_srd_data.schema.common import SaveActivity

    spell = translate_spell_yaml(
        yaml_path=FIXTURE / "spells" / "lightning-bolt.yml",
        ingest_date=date(2026, 5, 30),
        ingest_version="foundry-translator-v1",
    )
    save = next(a for a in spell.activities if isinstance(a, SaveActivity))
    assert save.save.ignore_cover is False


def test_a_range_that_grows_with_the_level_is_the_first_one(tmp_path: Path):
    """Upstream ships the 15 ft of Spare the Dying as a formula, which a range can't hold."""
    flame = (FIXTURE / "spells" / "sacred-flame.yml").read_text(encoding="utf-8")
    grows = "  range:\n    units: ft\n    value: '15 * 2 ** @tier'\n  uses:"
    file = tmp_path / "spare-the-dying.yml"
    file.write_text(
        flame.replace("sacred-flame", "spare-the-dying").replace(
            "  range:\n    units: self\n  uses:", grows
        ),
        encoding="utf-8",
    )
    spell = translate_spell_yaml(
        yaml_path=file, ingest_date=date(2026, 5, 30), ingest_version="foundry-translator-v1"
    )
    assert (spell.slug, spell.range.value, spell.range.units) == ("spare-the-dying", 15, "ft")
