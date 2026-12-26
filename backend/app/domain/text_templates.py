"""Explicit Russian question templates for canonical material properties."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from backend.app.domain.enums import Difficulty
from backend.app.domain.models.material_properties import ValueKind

type AnswerMode = Literal["single", "one_of", "qualified"]


@dataclass(frozen=True, slots=True)
class QuantityPolicy:
    unit: str
    minimum: Decimal
    maximum: Decimal
    integral: bool = False


@dataclass(frozen=True, slots=True)
class TextTemplate:
    id: str
    property_id: str
    subject_types: tuple[str, ...]
    value_kind: ValueKind
    question: str
    answer_label: str
    difficulty: Difficulty = Difficulty.EASY
    mode: AnswerMode = "single"
    target_types: tuple[str, ...] = ()
    qualifier_id: str | None = None
    qualifier_label: str = ""
    quantity_policies: tuple[QuantityPolicy, ...] = ()
    incoming_context_property: str | None = None


def _date(
    prop: str, subjects: tuple[str, ...], question: str, label: str
) -> TextTemplate:
    return TextTemplate(prop + ".date", prop, subjects, "date", question, label)


def _entity(
    template_id: str,
    prop: str,
    subjects: tuple[str, ...],
    target: str,
    question: str,
    label: str,
    *,
    mode: AnswerMode = "single",
    qualifier_id: str | None = None,
    qualifier_label: str = "",
) -> TextTemplate:
    return TextTemplate(
        template_id,
        prop,
        subjects,
        "entity",
        question,
        label,
        mode=mode,
        target_types=(target,),
        qualifier_id=qualifier_id,
        qualifier_label=qualifier_label,
    )


def _text(
    template_id: str,
    prop: str,
    subjects: tuple[str, ...],
    question: str,
    label: str,
    *,
    mode: AnswerMode = "single",
) -> TextTemplate:
    return TextTemplate(template_id, prop, subjects, "text", question, label, mode=mode)


def _quantity(
    prop: str,
    subjects: tuple[str, ...],
    question: str,
    label: str,
    policies: tuple[QuantityPolicy, ...],
    difficulty: Difficulty = Difficulty.MEDIUM,
    *,
    incoming_context_property: str | None = None,
) -> TextTemplate:
    return TextTemplate(
        prop + ".quantity",
        prop,
        subjects,
        "quantity",
        question,
        label,
        difficulty=difficulty,
        quantity_policies=policies,
        incoming_context_property=incoming_context_property,
    )


_PERSON = ("person",)
_ART = ("artwork",)
_FILM = ("film",)
_INSTRUMENT = ("instrument",)
_PROP = ("prop",)
_OBJECT = ("artwork", "instrument", "prop")
_ORGANIZATION = ("organization", "museum")
_COUNT = (QuantityPolicy("1", Decimal(0), Decimal(10000), True),)
_SCENES = (QuantityPolicy("1", Decimal(1), Decimal(10000), True),)
_SIZE = (
    QuantityPolicy("cm", Decimal("0.01"), Decimal(100000)),
    QuantityPolicy("mm", Decimal("0.1"), Decimal(1000000)),
    QuantityPolicy("m", Decimal("0.0001"), Decimal(1000)),
)
_MASS = (
    QuantityPolicy("g", Decimal("0.001"), Decimal(1000000)),
    QuantityPolicy("kg", Decimal("0.000001"), Decimal(1000)),
)
_DURATION = (QuantityPolicy("min", Decimal("0.01"), Decimal(1440)),)
_MAGNIFICATION = (QuantityPolicy("1", Decimal("0.1"), Decimal(10000)),)
_BUDGET = (QuantityPolicy("fictional-credit", Decimal(0), Decimal("1000000000")),)


FAMILY_TEMPLATES = (
    _entity(
        "father.person",
        "father",
        _PERSON,
        "person",
        "Кто из перечисленных людей — отец человека по имени {subject}?",
        "отец",
    ),
    _entity(
        "mother.person",
        "mother",
        _PERSON,
        "person",
        "Кто из перечисленных людей — мать человека по имени {subject}?",
        "мать",
    ),
)

TEXT_TEMPLATES: tuple[TextTemplate, ...] = (
    _date(
        "birth_date",
        _PERSON,
        "Когда родился человек по имени {subject}?",
        "дата рождения",
    ),
    _date(
        "death_date", _PERSON, "Когда умер человек по имени {subject}?", "дата смерти"
    ),
    _entity(
        "birthplace.city",
        "birthplace",
        _PERSON,
        "city",
        "В каком городе родился человек по имени {subject}?",
        "место рождения",
    ),
    _entity(
        "deathplace.city",
        "deathplace",
        _PERSON,
        "city",
        "В каком городе умер человек по имени {subject}?",
        "место смерти",
    ),
    _entity(
        "mentor.person",
        "mentor",
        _PERSON,
        "person",
        "Кто был наставником человека по имени {subject}?",
        "наставник",
    ),
    _entity(
        "education.organization",
        "education",
        _PERSON,
        "organization",
        "В какой организации обучался человек по имени {subject}?",
        "место обучения",
    ),
    _text(
        "occupation.one_of",
        "occupation",
        _PERSON,
        "Какой из перечисленных видов деятельности "
        "указан для человека по имени {subject}?",
        "один из видов деятельности",
        mode="one_of",
    ),
    _entity(
        "membership.start_date",
        "membership",
        _PERSON,
        "organization",
        "Членство в какой организации у человека "
        "по имени {subject} началось {context}?",
        "организация",
        mode="qualified",
        qualifier_id="start_date",
        qualifier_label="начало членства",
    ),
    _date(
        "first_expedition",
        _PERSON,
        "Когда началась первая экспедиция человека по имени {subject}?",
        "начало первой экспедиции",
    ),
    _quantity(
        "expedition_count",
        _PERSON,
        "Сколько экспедиций совершил человек по имени {subject}?",
        "число экспедиций",
        _COUNT,
    ),
    _entity(
        "workshop_city.city",
        "workshop_city",
        _PERSON,
        "city",
        "В каком городе находилась мастерская человека по имени {subject}?",
        "город мастерской",
    ),
    _text(
        "journal_title.text",
        "journal_title",
        _PERSON,
        "Как назывался дневник человека по имени {subject}?",
        "название дневника",
    ),
    _entity(
        "created_instrument.one_of",
        "created_instrument",
        _PERSON,
        "instrument",
        "Какой из перечисленных приборов создал человек по имени {subject}?",
        "один из созданных приборов",
        mode="one_of",
    ),
    _date(
        "creation_date",
        _INSTRUMENT,
        "Когда был создан объект {subject}?",
        "дата создания",
    ),
    _date(
        "foundation_date",
        ("organization",),
        "Когда была основана организация {subject}?",
        "дата основания",
    ),
    _date(
        "opening_date",
        ("museum",),
        "Когда открылось учреждение {subject}?",
        "дата открытия",
    ),
    _entity(
        "location.city",
        "location",
        _ORGANIZATION,
        "city",
        "В каком городе находится учреждение {subject}?",
        "местонахождение",
    ),
    _entity(
        "storage_location.organization",
        "storage_location",
        ("instrument", "prop"),
        "organization",
        "В какой организации хранится объект {subject}?",
        "место хранения",
    ),
    _entity(
        "creation_city.city",
        "creation_city",
        ("instrument", "artwork"),
        "city",
        "В каком городе был создан объект {subject}?",
        "город создания",
    ),
    _text(
        "body_material.text",
        "body_material",
        _INSTRUMENT,
        "Из какого материала изготовлен корпус объекта {subject}?",
        "материал корпуса",
    ),
    _text(
        "base_material.text",
        "base_material",
        _INSTRUMENT,
        "Из какого материала сделана основа объекта {subject}?",
        "материал основы",
    ),
    _text(
        "tube_material.text",
        "tube_material",
        _INSTRUMENT,
        "Из какого материала изготовлена труба объекта {subject}?",
        "материал трубы",
    ),
    _text(
        "purpose.text",
        "purpose",
        _INSTRUMENT,
        "Для чего предназначен объект {subject}?",
        "назначение",
    ),
    _quantity(
        "diameter",
        _INSTRUMENT,
        "Каков диаметр объекта {subject}?",
        "диаметр",
        _SIZE,
        Difficulty.HARD,
    ),
    _quantity("height", _OBJECT, "Какова высота объекта {subject}?", "высота", _SIZE),
    _quantity("width", _OBJECT, "Какова ширина объекта {subject}?", "ширина", _SIZE),
    _quantity(
        "length",
        ("instrument", "prop"),
        "Какова длина объекта {subject}?",
        "длина",
        _SIZE,
    ),
    _quantity(
        "mass",
        ("instrument", "prop"),
        "Какова масса объекта {subject}?",
        "масса",
        _MASS,
        Difficulty.HARD,
    ),
    _quantity(
        "magnification",
        _INSTRUMENT,
        "Во сколько раз увеличивает объект {subject}?",
        "кратность увеличения",
        _MAGNIFICATION,
        Difficulty.HARD,
    ),
    _quantity(
        "marker_count",
        _INSTRUMENT,
        "Сколько мысов отмечено на объекте {subject}?",
        "число отмеченных мысов",
        _COUNT,
    ),
    _entity(
        "creator.artwork",
        "creator",
        _ART,
        "person",
        "Кто является автором картины {subject}?",
        "автор",
    ),
    _entity(
        "creator.prop",
        "creator",
        _PROP,
        "organization",
        "В какой организации был создан предмет реквизита {subject}?",
        "создатель реквизита",
    ),
    _date(
        "completion_date",
        _ART,
        "Когда была завершена картина {subject}?",
        "дата завершения",
    ),
    _text(
        "genre.artwork",
        "genre",
        _ART,
        "К какому жанру относится картина {subject}?",
        "жанр",
    ),
    _text(
        "genre.film",
        "genre",
        _FILM,
        "К какому жанру относится фильм {subject}?",
        "жанр",
    ),
    _text(
        "material.artwork",
        "material",
        _ART,
        "В какой технике и на каком материале выполнена картина {subject}?",
        "материал и техника",
    ),
    _text(
        "material.prop",
        "material",
        _PROP,
        "Из какого материала сделан предмет реквизита {subject}?",
        "материал",
    ),
    _entity(
        "collection.museum",
        "collection",
        _ART,
        "museum",
        "В собрании какого музея находится картина {subject}?",
        "коллекция",
    ),
    _text(
        "series_title.text",
        "series_title",
        _ART,
        "Как называется серия, в которую входит картина {subject}?",
        "название серии",
    ),
    _text(
        "palette.one_of",
        "palette",
        _ART,
        "Какой из перечисленных цветов входит в основную палитру картины {subject}?",
        "один из основных цветов",
        mode="one_of",
    ),
    _date(
        "acquisition_date",
        _ART,
        "Когда картина {subject} была приобретена?",
        "дата приобретения",
    ),
    _entity(
        "companion_work.one_of",
        "companion_work",
        _ART,
        "artwork",
        "Какая из перечисленных работ связана с картиной {subject}?",
        "одна из связанных работ",
        mode="one_of",
    ),
    _quantity(
        "motif_count",
        _ART,
        "Сколько круговых мотивов на картине {subject}?",
        "число круговых мотивов",
        _COUNT,
    ),
    _quantity(
        "exhibition_count",
        _PERSON,
        "Сколько персональных выставок было у человека по имени {subject}?",
        "число персональных выставок",
        _COUNT,
    ),
    _entity(
        "director.person",
        "director",
        _FILM,
        "person",
        "Кто был режиссёром фильма {subject}?",
        "режиссёр",
    ),
    _entity(
        "screenwriter.person",
        "screenwriter",
        _FILM,
        "person",
        "Кто написал сценарий фильма {subject}?",
        "автор сценария",
    ),
    _entity(
        "composer.person",
        "composer",
        _FILM,
        "person",
        "Кто написал музыку к фильму {subject}?",
        "композитор",
    ),
    _entity(
        "producer.person",
        "producer",
        _FILM,
        "person",
        "Кто был продюсером фильма {subject}?",
        "продюсер",
    ),
    _entity(
        "cast.character_role",
        "cast",
        _FILM,
        "person",
        "Кто исполнил роль {context} в фильме {subject}?",
        "исполнитель роли",
        mode="qualified",
        qualifier_id="character_role",
        qualifier_label="роль",
    ),
    _date(
        "release_date",
        _FILM,
        "Когда состоялась премьера фильма {subject}?",
        "дата премьеры",
    ),
    _quantity(
        "duration",
        _FILM,
        "Какова продолжительность фильма {subject}?",
        "продолжительность",
        _DURATION,
    ),
    _entity(
        "filming_city.city",
        "filming_city",
        _FILM,
        "city",
        "В каком городе проходили съёмки фильма {subject}?",
        "город съёмок",
    ),
    _entity(
        "studio.organization",
        "studio",
        _FILM,
        "organization",
        "Какая организация указана как студия фильма {subject}?",
        "студия",
    ),
    _entity(
        "previous_work.film",
        "previous_work",
        _FILM,
        "film",
        "Какой фильм предшествует фильму {subject}?",
        "предыдущая часть",
    ),
    _entity(
        "next_work.film",
        "next_work",
        _FILM,
        "film",
        "Какой фильм следует за фильмом {subject}?",
        "следующая часть",
    ),
    _quantity(
        "budget",
        _FILM,
        "Каков бюджет фильма {subject}?",
        "бюджет",
        _BUDGET,
        Difficulty.HARD,
    ),
    _quantity(
        "scene_count", _FILM, "Сколько сцен в фильме {subject}?", "число сцен", _SCENES
    ),
    _entity(
        "film_prop.one_of",
        "film_prop",
        _FILM,
        "prop",
        "Какой из перечисленных предметов входит в реквизит фильма {subject}?",
        "один из предметов реквизита",
        mode="one_of",
    ),
    _quantity(
        "first_scene",
        _PROP,
        "В какой сцене фильма {related} впервые появляется предмет {subject}?",
        "номер сцены первого появления",
        _SCENES,
        Difficulty.HARD,
        incoming_context_property="film_prop",
    ),
)
