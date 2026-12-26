"""Deterministic, explainable item taxonomy; no personal purchase fixtures or LLM calls."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

VERSION = "2026-12-26.1"


@dataclass(frozen=True)
class ItemCategory:
    category: str
    subcategory: str
    basis: str


def normalize(label: str) -> str:
    text=unicodedata.normalize("NFKC",label or "").casefold().replace("ё","е")
    text=re.sub(r"\[(?:м|m)\+?\]"," ",text)
    return re.sub(r"[^\w]+"," ",text,flags=re.UNICODE).strip()


def match(text, pattern):
    return re.search(pattern,text,re.I) is not None


def classify(name: str, store: str = "") -> ItemCategory:
    n=normalize(name);s=normalize(store)
    def cat(category,subcategory,basis):
        return ItemCategory(category,subcategory,basis)

    # Utility descriptions must denote actual services, not bottled water or fuel.
    if match(s,r"межрегионгаз") or match(n,r"\bгазоснабжен|природным газом|пеня за газ"):
        return cat("Коммунальные услуги","Газ — пени" if match(n,r"\bпен[ияи]\b") else "Газоснабжение","utility_gas")
    if match(s,r"вывоз мусора|обращение с тко") or match(n,r"обращение с тко|вывоз мусора"):
        return cat("Коммунальные услуги","ТКО — пени" if match(n,r"\bпен[ияи]\b") else "Вывоз мусора","utility_waste")
    if match(s,r"электроэнер|энергосбыт|электроснабж") or match(n,r"электроэнерг|электроснабж|плата за свет"):
        return cat("Коммунальные услуги","Электроэнергия","utility_electricity")
    if match(s,r"водоканал|водоснабж|водоотвед|^вода$") or match(n,r"водоснабж|водоотвед|плата за холодную воду|плата за горячую воду|\bхвс\b|\bгвс\b"):
        return cat("Коммунальные услуги","Водоотведение" if "водоотвед" in n and "водоснабж" not in n else "Водоснабжение и водоотведение" if "водоснабж" in n and "водоотвед" in n else "Водоснабжение","utility_water")
    if match(s,r"ростелеком") or match(n,r"услуг[аи] связи|аванс за услуги связи"):
        return cat("Связь и интернет","Интернет и связь","telecom")
    if match(s,r"яндекс плюс|яндекс 360") or match(n,r"подписка яндекс|тариф яндекс 360|алиса плюс|свои плюсы"):
        return cat("Цифровые сервисы","Облачные сервисы" if match(n,r"360|\bтб\b") else "Подписки и дополнительные опции","digital")
    # These are service fees, not part of the price per food unit.
    if match(n,r"^доставка(?:\s|$)|^сборка(?:\s|$)|^сервисный сбор|^упаковка заказа"):
        sub="Доставка" if n.startswith("доставка") else "Сборка и упаковка" if n.startswith("сборка") or n.startswith("упаковка") else "Сервисный сбор"
        return cat("Услуги заказа",sub,"order_service")
    if n in {"платеж","аванс","предоплата"}:
        return cat("Расчёты без детализации","Аванс или платёж","advance")
    # Explicit non-food rules take precedence over supermarket and food names.
    if match(n,r"сигарет|табак|эл испар|вейп|электронн.*сигарет"):
        return cat("Табак и вейпы","Табачные изделия и электронные устройства","tobacco")
    if match(n,r"\bкорм\b|для кош|д кош|д кошек|д собак|kitekat|whiskas|лас?ер указк.*кош"):
        return cat("Животные","Корм" if match(n,r"корм|kitekat|whiskas") else "Аксессуары","pets")
    if match(n,r"губк.*автомоб|автошампун|для автомобил"):
        return cat("Автомобиль","Уход за автомобилем","car")
    if match(n,r"шланг|инсектицид|муравьед|уголь.*древес|перчатки рабоч|садов.*мурав"):
        return cat("Дом и сад","Хозяйственные и садовые товары","home_garden")
    if match(n,r"матри?ас|матрас|дуршлаг|венчик|тарелк|вилок стол|набор.*конт|н р конт|элемент[ы]? питания|батарей|фольг|набор шариков|набор.*посуд"):
        return cat("Дом и быт","Посуда, инвентарь и домашние товары","home_goods")
    if match(n,r"игрушк|фигурк|н р шаров|набор шаров"):
        return cat("Дом и быт","Игрушки и подарки","toys")
    if match(n,r"пакет(?:ы| майка| лента| пятерочка| магнит| фасов| с ручк)|пакет майка|пакет\b|мешки д мус|мешки.*мусор"):
        # A product sold in a packet (e.g. sauce doy-pack) is not a bag.
        if match(n,r"^(?:пятер|пятерочка|магнит|моя цена|liber|liberhaus)?\s*(?:пакет|пакеты|мешки)\b"):
            return cat("Дом и быт","Пакеты и упаковка","packaging")
    if match(n,r"ароматизатор|обезжир|средств|ср во|дом сред|сред д|для мытья|для чистки|smell block|насадка д швабр|швабр|губки для посуды|перчатки д убор|ролик д чистк|микрофибр|салф.*унив|салфетк.*рулон|салфетк.*микроф|полот д кух"):
        return cat("Бытовая химия и уборка","Моющие средства и принадлежности","cleaning")
    if match(n,r"бумаг.*туал|бум.*туал|полотенца бум|полотенца бумаж|салф вл|салфетк.*влаж|мочалк|туалетн.*мыло|т мыло|дегтярн.*мыло"):
        return cat("Гигиена и бумажные товары","Личная гигиена и бумажные товары","hygiene")
    # A beer-flavoured nonalcoholic beverage is not alcohol.
    if match(n,r"б алк|б а\b|безалкогол|без алк|балтика\s*(?:no|n|№)?\s*0\b|кор зеро|corona zero|\bzero\b") and match(n,r"пиво|нап пив|пивен|пивн|пивовар"):
        return cat("Продукты и напитки","Безалкогольное пиво","nonalcoholic_beer")
    if match(n,r"\bвино\b|\bводка\b|\bвиски\b|медовух|пивовар|\bпиво\b|нап пив|пив нап|напиток пивн"):
        sub=("Медовуха и другие напитки брожения" if "медовух" in n else "Вино" if match(n,r"\bвино\b") else "Крепкий алкоголь" if match(n,r"\bводка\b|\bвиски\b") else "Пиво и пивные напитки")
        return cat("Алкоголь",sub,"alcohol")
    # Restaurant merchant is reliable for dish/restaurant drinks after fees.
    if match(s,r"яндекс еда"):
        return cat("Кафе и доставка еды","Напитки" if match(n,r"кола|напит|сок|вода|чай|кофе") else "Готовые блюда","restaurant")
    # Grocery cafe product still has a useful separate subgroup.
    if match(n,r"\bвода\b|aqua minerale|\bквас\b|\bнапиток\b|\bнап\b|\bнект\b|\bсок\b|\bevervess\b|coca cola|\bмохито\b"):
        if match(n,r"лит ен|lit en|fl en|таур|энергет"):
            return cat("Продукты и напитки","Энергетические напитки","energy_drink")
        if match(n,r"\bвода\b") and not match(n,r"напиток|active"):
            return cat("Продукты и напитки","Питьевая вода","drinking_water")
        if match(n,r"\bсок\b|\bнект\b"):
            return cat("Продукты и напитки","Соки и нектары","juice")
        return cat("Продукты и напитки","Безалкогольные напитки","drink")
    if match(n,r"\bкофе\b|\bчай\b|напит бол кап"):
        return cat("Продукты и напитки","Кофе и чай","coffee_tea")
    if match(n,r"\bхлеб|\bбатон\b|\bбатончик аппет|\bлаваш|\bбул греб|\bслойка|\bизд х б|сухари сахарн"):
        return cat("Продукты и напитки","Хлеб и выпечка","bakery")
    if match(n,r"\bкетчуп|\bмайон|\bсоус|\bгорчиц|\bприправа|\bперец душ|\bсоль\b|\bмасло подс|\bмасло подсолне|\bолейна"):
        return cat("Продукты и напитки","Масла, соусы и специи","condiments")
    if match(n,r"\bчипс|\bчип нори|\bгренк|\bгреноч|\bсухарик|\bсухин|\bснек"):
        return cat("Продукты и напитки","Снеки, орехи и семечки","snacks")
    if match(n,r"\bйогурт|\bйог\b"):
        return cat("Продукты и напитки","Молочные продукты и сыры","dairy")
    if match(n,r"морковь по корейски|\bкотл\b"):
        return cat("Продукты и напитки","Готовые блюда и полуфабрикаты","prepared_food")
    if match(n,r"кукуруза.*мл"):
        return cat("Продукты и напитки","Консервы и соленья","preserves")
    if match(n,r"салат айсберг|салат листовой|грибы|шампиньон|\bморковь\b(?! по)|\bсвекла\b|\bчеснок\b|\bлук\b|\bкапуста\b|\bкартофель\b(?! фри)|\bтоматы\b|\bогурцы\b|\bзелень\b|\bбананы\b|\bмандарины\b|мандар отбор|\bяблок[ои]\b|\bапельсины\b|\bлайм\b|\bкиви\b|\bвиноград\b"):
        return cat("Продукты и напитки","Овощи, фрукты, зелень и грибы","produce")
    if match(n,r"смесь овощ|смесь мексикан|см ов|смесь итальян|сотэ мираторг"):
        return cat("Продукты и напитки","Замороженные овощи","frozen_veg")
    if match(n,r"\bорех|\bарахис|\bсемеч|\bсемена сол|\bчипс|\bчип нори|\bгренк|сухарик|сухари|сухин|снек"):
        return cat("Продукты и напитки","Снеки, орехи и семечки","snacks")
    if match(n,r"\bконф|\bшок мол|\bшоколад|\bшок особ|\bмаршмел|\bмаршмеллоу|\bирис\b|\bпирож|\bпеч\b|\bпеченье\b|\bвафл|\bморож|\bмор пломб|\bмор лаком|\bмор пл|\bмор таеж|\bкр дес|\bорион|ch pie|\bизд конд|\bиздчоко|\bиздчоко|\bбатончик big|\bбатончик шок|snick|picnic|\boreo\b|\bиздчоко\b|\bп кон муч"):
        return cat("Продукты и напитки","Сладости, десерты и мороженое","sweets")
    if match(n,r"\bпельмен|\bвареник|\bблинч|\bкотлет|\bмитбол|\bнаггетс|\bпицц|\bсэндвич|\bсосиска в тесте|\bпонч|\bулит гр|\bплов|\bсолянка|\bсуп\b(?! овой)|\bсуп солянка|\bборщ\b|\bшаурма|\bшашлык из|\bшурпа|\bсалат\b|\bсвекольный с чесноком|\bпаста с ветчиной|\bгамбургер|биг хит|\bсет микадо|\bснек с картоф|\bбереги"):
        return cat("Продукты и напитки","Готовые блюда и полуфабрикаты","prepared_food")
    if match(n,r"колб|сосис|сардел|ветчин|шпикач|сервелат|салч|сальч|балык|прошу|студень|холод из св|мяс фер холод|мясная история|окорок ремит|неапол дуэт"):
        return cat("Продукты и напитки","Колбасы и мясные деликатесы","processed_meat")
    if match(n,r"\bсыр(?:\b|\s)|сырок|\bтворог|\bтвор\b|\bмолоко|\bмол паст|\bмол отбор|\bмол пит|\bкефир|\bсметан|\bйогурт|\bйог\b|\bснежок|\bмасло традиц|\bмасло трад|\bпрод чизб|\bсливочн.*масло"):
        return cat("Продукты и напитки","Молочные продукты и сыры","dairy")
    if match(n,r"\bяйца?\b|\bяйцо\b"):
        return cat("Продукты и напитки","Яйца","eggs")
    if match(n,r"\bфарш|\bсвинин|\bсвин\b|\bкорейк|\bвырезк|\bтушк|\bцыплен|\bбедро\b|\bголень|\bкурин|\bиндeй|\bиндей|\bкарбонад|\bстейк|\bсуповой набор|\bнабор суповой|\bокорочка|\bокороч|\bшея свин"):
        # Processed meat names should still remain processed meat below.
        if not match(n,r"колб|сосис|сардел|ветчин|шпикач|сервелат|салч|балык|прошу|мясная история|окорок ремит"):
            return cat("Продукты и напитки","Мясо и птица","meat")
    if match(n,r"колб|сосис|сардел|ветчин|шпикач|сервелат|салч|балык|прошу|студень|холод из св|мяс фер холод|мясная история|окорок ремит|неапол дуэт"):
        return cat("Продукты и напитки","Колбасы и мясные деликатесы","processed_meat")
    if match(n,r"\bрыб|\bскумбр|\bсельд|\bкильк|\bлосось|\bкрабов|\bмореп"):
        return cat("Продукты и напитки","Рыба и морепродукты","fish")
    if match(n,r"\bмакар|\bспагет|spaghettini|\bкруп|\bгречневая|\bгречнев|\bгреч\b|\bрис\b|\bпшено|\bхлопья|\bгеркулес|\bизд мак|\bизд сер мак|\bизд м сп|\bбаисад|baisad|баветте|\bсахар"):
        return cat("Продукты и напитки","Крупы, макароны и бакалея","pantry")
    if match(n,r"\bфасол|\bкукуруза|\bогур по берл|\bикра из свеклы"):
        return cat("Продукты и напитки","Консервы и соленья","preserves")
    if match(n,r"\bкетчуп|\bмайон|\bсоус|\bгорчиц|\bприправа|\bперец душ|\bсоль\b|\bмасло подс|\bмасло подсолне|\bолейна"):
        return cat("Продукты и напитки","Масла, соусы и специи","condiments")
    if match(n,r"\bхлеб|\bбатон\b|\bбатончик аппет|\bлаваш|\bбул греб|\bслойка|\bизд х б"):
        return cat("Продукты и напитки","Хлеб и выпечка","bakery")
    return cat("Не классифицировано","Требуется проверка","unknown")
