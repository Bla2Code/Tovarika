"""Strict contracts shared by structured model output and local authoring checks."""

import re
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

# Keep in database sort order. A test verifies the full mapping against 010 and 088.
CATEGORIES = {
    "cat_universal": "Универсальные",
    "cat_fashion": "Одежда и обувь",
    "cat_shoes": "Обувь",
    "cat_accessories": "Сумки и аксессуары",
    "cat_jewelry": "Ювелирные изделия и бижутерия",
    "cat_underwear": "Нижнее бельё и домашняя одежда",
    "cat_beauty": "Красота и уход",
    "cat_perfume": "Парфюмерия",
    "cat_health": "Здоровье и гигиена",
    "cat_supplements": "Витамины и добавки",
    "cat_electronics": "Электроника и техника",
    "cat_appliances": "Бытовая техника",
    "cat_mobile": "Смартфоны и аксессуары",
    "cat_computers": "Компьютеры и периферия",
    "cat_home": "Дом и интерьер",
    "cat_furniture": "Мебель",
    "cat_kitchen": "Кухня и посуда",
    "cat_textile": "Домашний текстиль",
    "cat_household": "Бытовая химия",
    "cat_repair": "Строительство и ремонт",
    "cat_garden": "Сад и дача",
    "cat_food": "Еда и напитки",
    "cat_coffee_tea": "Кофе и чай",
    "cat_kids": "Детские товары",
    "cat_toys": "Игрушки",
    "cat_baby": "Товары для малышей",
    "cat_sport": "Спорт и отдых",
    "cat_outdoor": "Туризм и активный отдых",
    "cat_auto": "Автотовары",
    "cat_pets": "Зоотовары",
    "cat_stationery": "Канцелярия и творчество",
    "cat_gifts": "Подарки и праздники",
}


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    @field_validator("schemaVersion", mode="before", check_fields=False)
    @classmethod
    def integer_version(cls, value):
        # Literal[1] alone also matches JSON true and 1.0 in Pydantic.
        if type(value) is not int:
            raise ValueError("integer schema version required")
        return value

    @field_validator("*", mode="before")
    @classmethod
    def safe_text(cls, value):
        # Prevent multiline SQL/YAML literals and Liquibase property substitution.
        for item in value if isinstance(value, list) else (value,):
            if isinstance(item, str) and re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]|\$\{", item):
                raise ValueError("use single-line text without control characters or placeholders")
        return value


Palette = Annotated[
    list[Annotated[str, StringConstraints(pattern="^#[0-9a-fA-F]{6}$")]],
    Field(min_length=2, max_length=5),
]
Short = Annotated[str, StringConstraints(min_length=1, max_length=160)]
English = Annotated[Short, StringConstraints(pattern="[a-zA-Z]")]
RussianTitle = Annotated[str, StringConstraints(pattern="[а-яА-ЯёЁ]", max_length=200)]
Rule = Annotated[str, StringConstraints(min_length=1, max_length=2000)]
Layout = Annotated[str, StringConstraints(min_length=1, max_length=4000)]


class Recipe(Model):
    schemaVersion: Literal[1]
    scene: English
    composition: English
    lighting: English
    style: English
    palette: Palette
    avoid: list[English] = Field(min_length=3, max_length=8)

    @field_validator("avoid")
    @classmethod
    def allow_overlays(cls, items: list[str]) -> list[str]:
        blanket = r"(?:(?:no|any|all|avoid|remove|without|forbid) )*(?:text|text overlays?|headings?|badges?|typography|lettering)"
        if any(re.fullmatch(blanket, s.lower().strip(" .!")) for s in items):
            raise ValueError("preserve verified text overlays")
        return items


class SharedStyle(Model):
    scene: Rule
    lighting: Rule
    style: Rule
    palette: Palette
    rules: list[Rule] = Field(min_length=1)


class GenerationRecipe(Model):
    schemaVersion: Literal[1]
    framingMode: Literal["full_product", "detail"]
    composition: Layout
    conditions: list[Rule] = Field(min_length=1)
    fallbackComposition: Layout


class Variant(Model):
    title: RussianTitle
    defaultIdea: Rule = Field(pattern="[а-яА-ЯёЁ]")
    generationRecipe: GenerationRecipe


class Tags(Model):
    styles: list[
        Literal[
            "editorial",
            "minimalism",
            "luxury",
            "natural",
            "studio",
            "lifestyle",
            "retro",
            "playful",
            "sport",
            "tech",
            "classic",
            "industrial",
            "bold",
            "modern",
        ]
    ] = Field(min_length=1)
    colors: list[
        Literal[
            "warm",
            "cool",
            "light",
            "dark",
            "pastel",
            "monochrome",
            "bright",
            "neutral",
            "neon",
            "white",
            "gray",
            "black",
            "beige",
            "brown",
            "red",
            "orange",
            "yellow",
            "green",
            "blue",
            "purple",
            "pink",
            "gold",
            "silver",
            "turquoise",
        ]
    ] = Field(min_length=1)
    composition: list[
        Literal[
            "collage",
            "hero",
            "infographic",
            "detail",
            "grid",
            "flat_lay",
            "centered",
            "asymmetric",
            "diagonal",
            "in_scene",
            "typography",
        ]
    ] = Field(min_length=1)
    background: Literal[
        "solid", "gradient", "textured", "studio", "interior", "outdoor", "abstract", "mixed"
    ]
    textDensity: Literal["none", "low", "medium", "high"]
    hasPerson: bool

    @field_validator("styles", "colors", "composition")
    @classmethod
    def unique(cls, tags: list[str]) -> list[str]:
        if len(tags) != len(set(tags)):
            raise ValueError("remove duplicate tags")
        return tags


class Draft(Model):
    name: RussianTitle
    slug: str = Field(pattern="^[a-z][a-z0-9]*(_[a-z0-9]+)*$", max_length=26)
    categoryId: Literal[*CATEGORIES]
    recipe: Recipe
    sharedStyle: SharedStyle
    variants: list[Variant] = Field(min_length=10, max_length=10)
    tags: Tags
    imageIssues: list[Rule]

    @field_validator("slug")
    @classmethod
    def no_prefix(cls, slug: str) -> str:
        if slug.startswith("tpl_"):
            raise ValueError("omit tpl_ prefix")
        return slug

    @model_validator(mode="after")
    def check_series(self) -> Self:
        if self.variants[0].generationRecipe.framingMode != "full_product":
            raise ValueError("cover must show full product")
        if len({v.title.casefold() for v in self.variants}) != 10:
            raise ValueError("use ten distinct scenario titles")
        return self


class Review(Model):
    imageIssues: list[Rule]
    feedback: list[Rule]
