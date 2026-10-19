# ADR-015: Knowledge-graph v1 structure and modelling rules

- Status: Proposed (the data rules below need the author's review)
- Date: 2026-10-18
- Refines: ADR-002, ADR-003, system design §8 (KG schema)

## Context and problem statement

Build step 3 needs a knowledge graph of about 150 ingredients, 9 allergen classes and 6 diets,
and a reasoner that compiles a profile into forbidden ingredients with an explainable path. The
plan fixes the relation types and requires the checker to fail closed. Several modelling choices
were left open: how diets relate to each other, how ambiguous ingredients are classified, and
how names resolve.

## Decision outcome

**Structure**

- The graph is a NetworkX `MultiDiGraph`, as the plan's stack specifies. Node keys are
  namespaced (`ingredient:milk`, `allergen:milk`, `diet:vegan`), because an ingredient and an
  allergen class can share an id.
- The relations are `isA`, `derivedFrom`, `containsAllergen` and `violatesDiet`. One relation is
  new: diet `includes` diet. Vegan includes vegetarian, and vegetarian includes pescatarian, so
  each rule is declared once and stricter diets inherit it. Aliases are lookup names rather than
  nodes, and are exported as `skos:altLabel`.
- `containsAllergen` and `violatesDiet` are declared only at the root of a family, such as milk.
  They flow to everything that `isA` the root or is `derivedFrom` it.

**Validation at load.** Any failure stops startup with an error naming the file and node:

- Every relation points at an existing node.
- Every entry with a relation cites a named reference.
- Every name resolves to exactly one ingredient.
- `isA`/`derivedFrom` and diet inclusion are acyclic.

**Reasoning**

- The path shown for a forbidden ingredient is the shortest one. When several causes apply, the
  most safety-critical reason wins: allergen, then diet, then exclusion.
- Names resolve by exact name or alias, then singular forms, then plural forms. The embedding
  nearest-neighbour fallback in plan §5.2 is deferred to linker v2 (plan step 10).
- The checker fails closed:
  - An unresolved ingredient is an `unknown_ingredient` violation.
  - A line's `kg_id` and its name are both checked, so a wrong id cannot hide an allergen.
  - An unknown `kg_id` is itself a violation.
  - An exclusion the graph cannot name is enforced by whole-word match, singular or plural.

**Data rules to review.** These are the conservative choices where the source is ambiguous:

| Rule | Why |
|---|---|
| "Shellfish" means crustacean shellfish. Molluscs break vegetarian diets but are not an allergen class. | This is the U.S. statutory definition. |
| Highly refined oils (peanut, soybean) keep their source allergen. | U.S. law exempts them, but a recipe line cannot say how refined its oil is. |
| Coconut is not a tree nut. | The FDA removed it from its tree nut list in 2025. |
| Plain oats break gluten-free. Certified gluten-free oats are a separate node. | Plain oats carry a cross-contact risk. |
| Bare "lecithin" resolves to soy lecithin. | Soy is the common source, so this fails closed. |
| Prepared foods (hummus, pesto, mayonnaise, Caesar dressing) carry their typical ingredients. | A recipe whose version differs lists its ingredients instead. |
| Low-carb has no ingredient rules. | It is a macro target, which the nutrition verifier enforces. |

**Export.** Codegen writes `data/kg/kg.ttl` (namespace `urn:nutricart:kg:`) for inspection in
RDF tools, and a drift test keeps it equal to the YAML.

**Dependencies.**

- `networkx` 3.7, a runtime dependency (BSD-3-Clause). It provides DAG checks, cycle reporting
  and shortest paths.
- `types-networkx`, a development dependency (Apache-2.0, typeshed). It lets `mypy --strict`
  check graph code.

### Consequences

- Good: a new ingredient needs only `is_a` or `derived_from` to inherit every allergen and diet
  rule of its family.
- Good: every rejection carries a readable path, such as
  `Hummus -> Tahini -> Sesame seed -> Allergen: Sesame`.
- Good: a property test checks the reasoner against independent graph reachability.
- Bad: conservative rules reject some safe recipes, such as those using highly refined peanut
  oil. The benchmark's hidden-allergen precision will show the cost.
- Bad: a prepared food modelled with its typical ingredients can over-reject a recipe that uses
  a different version.

### Revisit when

KG v2 grows to about 400 ingredients (plan step 10), or hidden-allergen precision on the dev
split shows these rules rejecting too much.
