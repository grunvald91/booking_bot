"""One-time, narrowly scoped enrichment of existing GorodA demo (id=5).
Default: dry-run. No photo, price, booking, capacity or schedule writes.
"""
import argparse
import asyncio

BUSINESS_NAME = "ГородА (ПРИМЕР)"
OLD_DESCRIPTION = "Аренда студий, танцевальных залов"
DESCRIPTION = (
    "ГородА — демонстрационный пример репетиционной базы и аренды студий и танцевальных залов в ServGo. "
    "Выберите Красный, Бежевый или Чёрный зал, подходящую длительность и свободное время. "
    "При оформлении записи можно выбрать доступные дополнительные услуги, в том числе аренду синтезатора KORG, "
    "акустической гитары и тарелки для ударной установки. "
    "Актуальные цены и условия показываются в форме записи. "
    "Вместимость, площадь и состав оборудования конкретного зала уточняйте у администратора. "
    "Это демонстрационная карточка: не оформляйте пробную бронь или оплату."
)
AI = (
    "Ты консультант демонстрационной базы ГородА. Помогай выбирать зал, длительность и доступные дополнительные услуги. "
    "Уточняй число участников, дату, время и необходимое оборудование. "
    "Используй только актуальные данные карточки компании, услуг, тарифов и расписания; не придумывай площадь, "
    "вместимость, акустику, марки оборудования или доступность. Тариф для группы до 6 человек относится "
    "к услуге «1 час», а не к подтверждённой вместимости каждого зала. Если данных нет, предложи уточнить у администратора. "
    "Не обещай наличие свободного времени без проверки календаря. Не создавай запись и не инициируй оплату "
    "ради демонстрации; объясни, что карточка является примером."
)
ROOMS = {15:"Красный зал",16:"Чёрный зал",17:"Бежевый зал"}
DURATIONS = {15:("1 час",60),16:("2 часа",120),17:("4 часа",240),18:("8 часов",480),19:("3 часа",180)}
ADDON = {
    24:("Аренда клавиш","Дополнительная аренда синтезатора KORG. Комплектацию и доступность уточняйте при записи."),
    25:("Аренда гитары акустической","Дополнительная аренда акустической гитары: металлические струны, узкий гриф, аудиовыход. Доступность уточняйте при записи."),
    26:("Аренда тарелки для установки","Дополнительная аренда тарелки для ударной установки. Тип, размер и совместимость уточняйте при записи."),
}
def missing(value):
    return value is None or str(value).strip() in ("", "-", "—")
def plan(business, rooms, services):
    if (business.get("id"),business.get("name"),business.get("business_type")) != (5,BUSINESS_NAME,"venue_rental"):
        raise ValueError("unexpected company identity")
    if set(rooms) != set(ROOMS):
        raise ValueError("unexpected active room set")
    for rid,name in ROOMS.items():
        row=rooms[rid]
        if row.get("name") != name or row.get("business_id") != 5:
            raise ValueError("room mismatch")
    for sid,(name,minutes) in DURATIONS.items():
        row=services.get(sid,{})
        if (row.get("name"),row.get("duration_minutes"),row.get("business_id"),row.get("is_additional")) != (name,minutes,5,False):
            raise ValueError("rental service mismatch")
    for sid,(name,_) in ADDON.items():
        row=services.get(sid,{})
        if (row.get("name"),row.get("business_id"),row.get("is_additional")) != (name,5,True):
            raise ValueError("addon mismatch")
    edits=[]
    def add(table,row,field,value,replace=()):
        before=row.get(field)
        if before!=value and (missing(before) or before in replace):
            edits.append((table,row["id"],field,before,value))
    add("businesses",business,"description",DESCRIPTION,(OLD_DESCRIPTION,))
    add("businesses",business,"ai_instruction",AI)
    for rid,name in ROOMS.items():
        row=rooms[rid]
        add("employees",row,"description",f"{name} — один из трёх залов демонстрационной базы ГородА. Посмотрите фотографии, выберите длительность и свободное время. Площадь, вместимость и оснащение уточняйте у администратора.")
        add("employees",row,"specialization","Аренда зала")
        add("employees",row,"ai_instruction",f"Консультируй по залу «{name}». Не называй неподтверждённые характеристики и оборудование; используй только актуальные данные и доступность.")
    for sid,(name,minutes) in DURATIONS.items():
        add("services",services[sid],"description",f"Аренда зала на {minutes//60} ч. Выберите свободное время; актуальная стоимость указана в карточке услуги.")
    for sid,(_,description) in ADDON.items():
        add("services",services[sid],"description",description)
    return edits

ALLOWED={"businesses":{"description","ai_instruction"},"employees":{"description","specialization","ai_instruction"},"services":{"description"}}

async def run(apply):
    from sqlalchemy import text
    from database.database import async_session_maker
    async with async_session_maker() as db:
        async with db.begin():
            lock=" FOR UPDATE" if apply else ""
            async def rows(sql):
                return [dict(r) for r in (await db.execute(text(sql+lock),{"bid":5})).mappings()]
            companies=await rows("SELECT id,name,business_type,description,ai_instruction FROM businesses WHERE id=:bid AND is_active IS TRUE")
            if len(companies)!=1:
                raise RuntimeError("expected exactly one active demo")
            rooms={r["id"]:r for r in await rows("SELECT id,business_id,name,description,specialization,ai_instruction FROM employees WHERE business_id=:bid AND is_active IS TRUE AND role<>'admin' ORDER BY id")}
            services={r["id"]:r for r in await rows("SELECT id,business_id,name,description,duration_minutes,is_additional FROM services WHERE business_id=:bid AND is_active IS TRUE ORDER BY id")}
            edits=plan(companies[0],rooms,services)
            for table,rid,field,before,after in edits:
                if field not in ALLOWED.get(table,set()):
                    raise RuntimeError("non-content field blocked")
                print(f"{'apply' if apply else 'dry_run'} {table}:{rid}:{field}",flush=True)
                if apply:
                    scope=" AND business_id=:bid" if table!="businesses" else " AND id=:bid"
                    result=await db.execute(text(f"UPDATE {table} SET {field}=:after WHERE id=:rid"+scope+f" AND {field} IS NOT DISTINCT FROM :before"),{"rid":rid,"bid":5,"before":before,"after":after})
                    if result.rowcount!=1:
                        raise RuntimeError("concurrent change; transaction rolled back")
            print(f"planned_content_updates={len(edits)}",flush=True)
        print("transaction_committed="+str(apply),flush=True)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--apply",action="store_true")
    asyncio.run(run(parser.parse_args().apply))
