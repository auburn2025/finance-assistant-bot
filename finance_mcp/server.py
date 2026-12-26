"""Private, read-only finance analytics MCP. No arbitrary SQL or writes."""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

try:
    from . import analytics
except ImportError:
    import analytics

MCP=FastMCP("Личные финансы — только чтение")
READ_ONLY=ToolAnnotations(readOnlyHint=True,destructiveHint=False,idempotentHint=True,openWorldHint=False)
SNAPSHOT=Path(os.environ.get("FINANCE_MCP_DB","/var/lib/finance-readonly-mcp/snapshot/finance.db"))


@contextmanager
def database():
    # Path supplied solely by a local administrator: no path or SQL input to MCP.
    if not SNAPSHOT.is_file():
        raise RuntimeError("Finance analytics snapshot is not available")
    try:
        c=analytics.connect(SNAPSHOT)
    except (OSError,sqlite3.Error):
        raise RuntimeError("Finance analytics snapshot is unavailable") from None
    try:
        yield c
    except sqlite3.Error:
        raise RuntimeError("Finance analytics snapshot read failed; check its version and integrity") from None
    finally:
        c.close()


@MCP.tool(annotations=READ_ONLY)
def finance_overview(start_date:str,end_date:str)->dict:
    """Сводка учтённых доходов и расходов по категориям, месяцам и источникам. Даты YYYY-MM-DD включительно. Показывает покрытие чеками/выписками. Это не остатки банковских счетов."""
    with database() as c:return analytics.expense_summary(c,start_date,end_date)


@MCP.tool(annotations=READ_ONLY)
def purchase_items(start_date:str,end_date:str,category:str|None=None,subcategory:str|None=None,store:str|None=None,query:str|None=None,limit:int=30,offset:int=0)->dict:
    """Детальные строки подтверждённых чеков: исходное название, количество, единица, цена, сумма и классификация. Пагинация. Зачёт аванса не дублирует покупку."""
    with database() as c:return analytics.item_details(c,start_date,end_date,category,subcategory,store,query,limit,offset)


@MCP.tool(annotations=READ_ONLY)
def purchase_summary(start_date:str,end_date:str,group_by:Literal["category","subcategory","product","store"]="category",category:str|None=None,subcategory:str|None=None,store:str|None=None,query:str|None=None,limit:int=50,offset:int=0)->dict:
    """Анализ позиций по категориям, товарам или магазинам. Включает точное количество/единицу для product, частоту чеков и цены; суммы строк не равны дополнительным расходам."""
    with database() as c:return analytics.item_summary(c,start_date,end_date,group_by,category,subcategory,store,query,limit,offset)


@MCP.tool(annotations=READ_ONLY)
def utility_history(start_date:str,end_date:str)->dict:
    """Детальная коммуналка: фактические расходы газа, электричества, воды, ТКО, пени и отдельно старые неразделённые ЖКУ. Счета поставщиков, начисления, тарифы, сальдо на дату квитанции и фактические показания; не дублирует платежи."""
    with database() as c:return analytics.utility_history(c,start_date,end_date)


@MCP.tool(annotations=READ_ONLY)
def meter_readings(start_date:str,end_date:str,utility:str|None=None,limit:int=50,offset:int=0)->dict:
    """Фактически сохранённые показания счётчиков с датой, единицей, источником, способом передачи и потреблением между показаниями; если в БД нет таблицы, явно возвращает not_recorded. Ничего не рассчитывает по сумме оплаты."""
    with database() as c:return analytics.meter_readings(c,start_date,end_date,utility,limit,offset)


@MCP.tool(annotations=READ_ONLY)
def budget_plan(month:str)->dict:
    """Учтённые доходы и расходы, действующие лимиты и шаблоны регулярных платежей для YYYY-MM. Не предполагает будущие доходы, текущий банковский остаток или цели накопления."""
    with database() as c:return analytics.budget_overview(c,month)


if __name__=="__main__":MCP.run(transport="stdio")
