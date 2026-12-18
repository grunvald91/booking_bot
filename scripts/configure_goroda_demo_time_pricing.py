"""Opt-in time-of-day tariff demonstration for existing GorodA Red room only."""
import argparse
import asyncio
from datetime import time

RULES=((time(8),time(12),500),(time(12),time(18),600),(time(18),time(23),700))

def minute(t):
    return t.hour*60+t.minute

def quote(start, duration):
    left=minute(start)
    right=left+duration
    if duration<=0 or left<480 or right>1380:
        raise ValueError("outside demo operating hours")
    return sum(max(0,min(right,minute(end))-max(left,minute(begin)))*rate//60 for begin,end,rate in RULES)

def validate():
    assert RULES[0][0]==time(8) and RULES[-1][1]==time(23)
    assert all(a[1]==b[0] for a,b in zip(RULES,RULES[1:]))
    assert all(a<b and rate>0 for a,b,rate in RULES)
    assert quote(time(8),60)==500
    assert quote(time(12),60)==600
    assert quote(time(18),60)==700
    assert quote(time(17),120)==1300
    assert quote(time(11,30),60)==550
    assert quote(time(15),480)==5300
    for start,duration in ((time(7),60),(time(22),120),(time(12),0)):
        try: quote(start,duration)
        except ValueError: pass
        else: raise AssertionError("invalid interval accepted")
    print("tariff_self_tests_passed=True")

async def run(apply):
    from sqlalchemy import text
    from database.database import async_session_maker
    validate()
    async with async_session_maker() as db:
        async with db.begin():
            lock=" FOR UPDATE" if apply else ""
            result=(await db.execute(text("SELECT id,name,business_type,working_hours_start,working_hours_end FROM businesses WHERE id=5 AND is_active IS TRUE"+lock))).mappings().one()
            if tuple(result[k] for k in ("id","name","business_type","working_hours_start","working_hours_end"))!=(5,"ГородА (ПРИМЕР)","venue_rental",time(8),time(23)):
                raise RuntimeError("company or schedule changed; no tariff update")
            room=(await db.execute(text("SELECT id,name,business_id,solo_price_per_hour FROM employees WHERE id=15 AND business_id=5 AND is_active IS TRUE"+lock))).mappings().one()
            if room["name"]!="Красный зал" or room["solo_price_per_hour"] not in (None,0):
                raise RuntimeError("room identity or solo tariff changed")
            existing=(await db.execute(text("SELECT time_from,time_to,price_per_hour,day_type FROM venue_time_pricing WHERE employee_id=15 ORDER BY time_from"+lock))).all()
            desired=[(*rule,"all") for rule in RULES]
            if [tuple(row) for row in existing]==desired:
                print("already_configured=True")
                return
            if existing:
                raise RuntimeError("existing tariffs will not be overwritten")
            print("planned_new_rules=3")
            if apply:
                for start,end,rate in RULES:
                    await db.execute(text("INSERT INTO venue_time_pricing (employee_id,time_from,time_to,price_per_hour,day_type) VALUES (15,:start,:end,:rate,'all')"),{"start":start,"end":end,"rate":rate})
        print("transaction_committed="+str(apply))

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--apply",action="store_true")
    p.add_argument("--self-test",action="store_true")
    args=p.parse_args()
    if args.self_test:
        validate()
    else:
        asyncio.run(run(args.apply))
