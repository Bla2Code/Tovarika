"""Shared sample Codex response for offline pipeline tests."""

import json
from pathlib import Path


def draft() -> dict:
    source = Path(__file__).resolve().parents[2] / "assets/templates/tpl_fashion_collage"
    variants = json.loads((source / "card-variants.json").read_text(encoding="utf-8"))
    return {
        "name": "Кофейная сетка",
        "slug": "coffee_grid",
        "categoryId": "cat_shoes",
        "recipe": json.loads((source / "recipe.json").read_text(encoding="utf-8")),
        "sharedStyle": variants["sharedStyle"],
        "variants": [
            {key: variant[key] for key in ("title", "defaultIdea", "generationRecipe")}
            for variant in variants["variants"]
        ],
        "tags": {
            "styles": ["editorial", "minimalism"],
            "colors": ["warm", "brown"],
            "composition": ["collage", "hero"],
            "background": "gradient",
            "textDensity": "medium",
            "hasPerson": False,
        },
        "imageIssues": [],
    }
