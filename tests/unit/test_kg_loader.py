# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""The loader refuses graphs that would make closure ambiguous or a safety check silent."""

import shutil
import textwrap
from pathlib import Path

import pytest

from nutricart.domain.errors import ConfigError
from nutricart.domain.kg_schema import IngredientCatalog
from nutricart.kg.export import to_turtle
from nutricart.kg.loader import load_knowledge_graph, normalize_name, singular_forms
from nutricart.yamlio import read_mapping
from tests.conftest import PROJECT_ROOT

REAL_KG = PROJECT_ROOT / "data" / "kg"
HEADER = 'references:\n  ref: "A citation"\ningredients:\n'


def write_kg(
    tmp_path: Path, ingredients: str, diets: str | None = None, allergens: str | None = None
) -> Path:
    kg_dir = tmp_path / "kg"
    kg_dir.mkdir()
    if allergens is None:
        shutil.copy(REAL_KG / "allergens.yaml", kg_dir / "allergens.yaml")
    else:
        (kg_dir / "allergens.yaml").write_text(textwrap.dedent(allergens), encoding="utf-8")
    if diets is None:
        shutil.copy(REAL_KG / "diets.yaml", kg_dir / "diets.yaml")
    else:
        (kg_dir / "diets.yaml").write_text(textwrap.dedent(diets), encoding="utf-8")
    (kg_dir / "ingredients.yaml").write_text(
        HEADER + textwrap.indent(textwrap.dedent(ingredients), "  "), encoding="utf-8"
    )
    return kg_dir


def errors_for(kg_dir: Path) -> dict[str, list[str]]:
    with pytest.raises(ConfigError) as caught:
        load_knowledge_graph(kg_dir)
    return caught.value.errors


def test_a_minimal_graph_loads(tmp_path: Path) -> None:
    kg = load_knowledge_graph(
        write_kg(
            tmp_path,
            """
            - {id: milk, label: Milk, contains_allergen: [milk], refs: [ref]}
            - {id: whey, label: Whey, derived_from: [milk], refs: [ref]}
            """,
        )
    )
    assert kg.ingredient_ids == {"milk", "whey"}
    assert kg.allergen_roots["milk"] == ("milk",)


def test_cycles_are_rejected_with_the_cycle_named(tmp_path: Path) -> None:
    errors = errors_for(
        write_kg(
            tmp_path,
            """
            - {id: butter, label: Butter, derived_from: [ghee], refs: [ref]}
            - {id: ghee, label: Ghee, is_a: [butter], refs: [ref]}
            """,
        )
    )
    [message] = errors["ingredients.yaml: is_a/derived_from"]
    assert "cycle" in message
    assert "Butter" in message
    assert "Ghee" in message


@pytest.mark.parametrize(
    ("entry", "fragment"),
    [
        (
            "{id: whey, label: Whey, derived_from: [milk], refs: [ref]}",
            "derivedFrom unknown ingredient: milk",
        ),
        (
            "{id: whey, label: Whey, contains_allergen: [mustard], refs: [ref]}",
            "containsAllergen unknown allergen: mustard",
        ),
        (
            "{id: whey, label: Whey, violates_diet: [keto], refs: [ref]}",
            "violatesDiet unknown diet: keto",
        ),
    ],
)
def test_relations_must_point_at_existing_nodes(tmp_path: Path, entry: str, fragment: str) -> None:
    assert fragment in errors_for(write_kg(tmp_path, f"- {entry}\n"))["ingredients.yaml: whey"]


def test_a_name_must_resolve_to_one_ingredient(tmp_path: Path) -> None:
    errors = errors_for(
        write_kg(
            tmp_path,
            """
            - {id: cilantro, label: Cilantro, aliases: [coriander]}
            - {id: coriander_seed, label: Coriander seed, aliases: [coriander]}
            """,
        )
    )
    assert errors["ingredients.yaml: coriander_seed"] == [
        "the name 'coriander' is also used by cilantro"
    ]


@pytest.mark.parametrize(
    ("entry", "fragment"),
    [
        (
            "{id: whey, label: Whey, derived_from: [whey], refs: [ref]}",
            "cannot be related to itself",
        ),
        ("{id: whey, label: Whey, derived_from: [milk]}", "must cite at least one ref"),
        (
            "{id: whey, label: Whey, derived_from: [milk], refs: [nowhere]}",
            "unknown references: whey cites nowhere",
        ),
        ("{id: whey, label: Whey, colour: white}", "Extra inputs are not permitted"),
        ("{id: cinnamon, label: Cinnamon, buy_as: cinnamon}", "buy_as repeats the label"),
    ],
)
def test_schema_errors_name_the_file(tmp_path: Path, entry: str, fragment: str) -> None:
    errors = errors_for(write_kg(tmp_path, f"- {entry}\n"))
    assert all(key.startswith("ingredients.yaml: ") for key in errors)
    assert any(fragment in message for messages in errors.values() for message in messages)


def test_diet_inclusion_must_be_acyclic(tmp_path: Path) -> None:
    diets = """
        diets:
          - {id: vegan, label: Vegan, description: Plants only., includes: [vegetarian]}
          - {id: vegetarian, label: Vegetarian, description: No meat., includes: [vegan]}
        """
    errors = errors_for(write_kg(tmp_path, "- {id: rice, label: Rice}\n", diets=diets))
    assert "cycle" in errors["diets.yaml: includes"][0]


def test_diets_can_only_include_known_diets(tmp_path: Path) -> None:
    diets = """
        diets:
          - {id: vegan, label: Vegan, description: Plants only., includes: [raw]}
        """
    errors = errors_for(write_kg(tmp_path, "- {id: rice, label: Rice}\n", diets=diets))
    assert errors["diets.yaml: vegan"] == ["includes an unknown or self diet: raw"]


def test_a_missing_file_is_reported_by_name(tmp_path: Path) -> None:
    kg_dir = write_kg(tmp_path, "- {id: rice, label: Rice}\n")
    (kg_dir / "diets.yaml").unlink()
    assert errors_for(kg_dir) == {"diets.yaml": ["The file does not exist."]}


@pytest.mark.parametrize(
    ("text", "expected"),
    [("  Sesame_Seed ", "sesame seed"), ("Whole   Milk", "whole milk"), ("JALAPEÑO", "jalapeño")],
)
def test_names_are_normalized(text: str, expected: str) -> None:
    assert normalize_name(text) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("anchovies", ("anchovy", "anchovi", "anchovie")),
        ("tomatoes", ("tomato", "tomato", "tomatoe")),
        ("grass", ()),
        ("peas", ("pea",)),
    ],
)
def test_singular_forms(name: str, expected: tuple[str, ...]) -> None:
    assert singular_forms(name) == expected


REAL = load_knowledge_graph(REAL_KG)


def test_real_graph_meets_the_v1_size() -> None:
    assert len(REAL.ingredient_ids) >= 150


def test_every_allergen_class_has_a_source() -> None:
    assert all(REAL.allergen_roots.values())


@pytest.mark.parametrize("diet", ["vegan", "vegetarian", "pescatarian", "gluten_free"])
def test_every_restrictive_diet_has_a_source(diet: str) -> None:
    assert REAL.diet_roots[diet]


def test_every_reference_is_cited() -> None:
    raw = read_mapping(REAL_KG / "ingredients.yaml", shown="ingredients.yaml", message="invalid")
    catalog = IngredientCatalog.model_validate(raw)
    cited = {ref for item in catalog.ingredients for ref in item.refs}
    assert cited == set(catalog.references)


def test_turtle_export_carries_nodes_aliases_and_edges() -> None:
    turtle = to_turtle(REAL)
    assert "nc:ingredient_whey a nc:Ingredient ;" in turtle
    assert "nc:derivedFrom nc:ingredient_milk" in turtle
    assert 'skos:altLabel "parmesan"' in turtle
    assert "nc:diet_vegan a nc:Diet ;" in turtle
    assert "nc:includes nc:diet_vegetarian" in turtle
    assert "nc:containsAllergen nc:allergen_sesame" in turtle


ALLERGENS = """
allergens:
  - {id: tree_nut, label: Tree nuts, reference: law}
  - {id: peanut, label: Peanut, reference: law}
"""


def test_an_ambiguous_term_cannot_also_be_an_ingredient(tmp_path: Path) -> None:
    errors = errors_for(
        write_kg(
            tmp_path,
            "- {id: nuts, label: Nuts}\n",
            allergens=ALLERGENS + "ambiguous_terms:\n  - {term: nuts, means: [tree_nut, peanut]}\n",
        )
    )
    assert any("also an ingredient name" in m for m in errors["allergens.yaml: nuts"])


def test_an_ambiguous_term_must_name_known_allergens(tmp_path: Path) -> None:
    errors = errors_for(
        write_kg(
            tmp_path,
            "- {id: salt, label: Salt}\n",
            allergens=ALLERGENS + "ambiguous_terms:\n  - {term: nuts, means: [tree_nut, acorn]}\n",
        )
    )
    assert any("acorn" in m for messages in errors.values() for m in messages)


def test_a_diet_word_must_name_one_diet(tmp_path: Path) -> None:
    diets = """
    diets:
      - {id: omnivore, label: Omnivore, description: Anything., aliases: [regular]}
      - {id: vegan, label: Vegan, description: No animal foods., aliases: [regular]}
    """
    errors = errors_for(write_kg(tmp_path, "- {id: salt, label: Salt}\n", diets=diets))
    assert any("regular" in m for messages in errors.values() for m in messages)


def test_diet_and_ambiguous_words_are_indexed() -> None:
    kg = load_knowledge_graph(REAL_KG)
    assert kg.diet_terms["plant based"] == "vegan"
    assert kg.diet_terms["gluten free"] == "gluten_free"
    assert kg.ambiguous_terms["nuts"] == ("tree_nut", "peanut")
    assert kg.diets_in_force("vegan") == ("vegan", "vegetarian", "pescatarian")


def test_turtle_export_carries_diet_aliases() -> None:
    turtle = to_turtle(load_knowledge_graph(REAL_KG))
    assert 'skos:altLabel "plant based"' in turtle


def test_a_buy_as_name_is_what_a_shopper_looks_for(tmp_path: Path) -> None:
    kg = load_knowledge_graph(
        write_kg(
            tmp_path,
            """
            - {id: cinnamon, label: Cinnamon, buy_as: Ground cinnamon}
            - {id: salt, label: Salt}
            """,
        )
    )
    assert kg.buy_name("cinnamon") == "Ground cinnamon"
    assert kg.buy_name("salt") == "Salt"
    assert kg.resolve("ground cinnamon") == "cinnamon"


def test_historical_synonyms_must_name_a_known_ingredient_and_a_new_name(
    tmp_path: Path,
) -> None:
    kg_dir = write_kg(
        tmp_path,
        """
        - {id: milk, label: Milk, aliases: [whole milk]}
        """,
    )
    (kg_dir / "synonyms.yaml").write_text(
        textwrap.dedent(
            """
            references: {old_books: "A citation"}
            synonyms:
              - {term: sweet milk, means: milk, ref: old_books}
              - {term: whole milk, means: milk, ref: old_books}
              - {term: saleratus, means: baking_soda, ref: old_books}
            """
        ),
        encoding="utf-8",
    )
    errors = errors_for(kg_dir)
    assert errors == {
        "synonyms.yaml: whole milk": ["is already a name of milk"],
        "synonyms.yaml: saleratus": ["means unknown ingredient: baking_soda"],
    }
