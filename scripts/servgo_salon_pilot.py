"""One private synthetic salon; seed, advance elapsed visits, and inspect via aggregate counters only."""
from collections import Counter
import asyncio
import json
import random
import sys
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

NAME = 'Тихий час · парикмахерская (ДЕМО)'
TAG = '[SERVGO-SALON-PILOT-20261216]'
START = date(2026, 12, 17)
SWITCH = date(2027, 1, 17)
END = date(2027, 2, 17)
HISTORY = date(2026, 9, 17)
SERVICES = (
    ('Мужская стрижка', 30, 1200), ('Женская стрижка', 60, 1900),
    ('Детская стрижка', 30, 950), ('Укладка', 45, 1450),
    ('Окрашивание в один тон', 120, 4200), ('Уход за волосами', 45, 1600),
)
# name, skill, days of week (Monday=0), service indices
STAFF = (
    ('Анна (демо)', 'Стилист-колорист', (1, 2, 3, 4, 5), (1, 3, 4, 5)),
    ('Ирина (демо)', 'Парикмахер-универсал', (0, 1, 3, 5, 6), (0, 1, 2, 3, 5)),
    ('Максим (демо)', 'Мастер мужских стрижек', (0, 2, 4, 5, 6), (0, 2)),
)
FIRST = 'Анна Ольга Мария Елена Ирина Алина Дарья Вера Юлия Нина Полина София Инна Ника Лидия Ася Влада Инга Вика Яна'.split()
MEN = 'Иван Павел Илья Роман Максим Антон Никита Олег Юрий Игорь Лев Артём Дмитрий Егор Андрей'.split()
CLOSED = {date(2027, 1, 1), date(2027, 1, 7)}
LEAVE = {(0, date(2026, 12, 22)), (1, date(2027, 1, 12)), (2, date(2027, 1, 10))}
HOURS = (600, 1140)
BREAK = (840, 870)

def days(start, end):
    return [start + timedelta(days=i) for i in range((end-start).days)]

def working(i, day):
    return day.weekday() in STAFF[i][2] and day not in CLOSED and (i, day) not in LEAVE

def at(mins):
    return time(*divmod(mins,60))

def plan(start=HISTORY, end=SWITCH, seed=16391):
    rng = random.Random(seed)
    rows, last = [], {}
    for d in days(start, end):
        for i, (_, _, _, services) in enumerate(STAFF):
            if not working(i,d):
                continue
            busy = .73 if d.weekday() >= 4 else .49
            if d.weekday() in (1,2):
                busy -= .12
            if date(2026,12,23) <= d <= date(2026,12,31):
                busy += .16
            target = round((HOURS[1]-HOURS[0]-30)*busy)
            filled = 0
            for lo,hi in ((HOURS[0],BREAK[0]),(BREAK[1],HOURS[1])):
                slot = lo + rng.choice((0,15,30,45,75))
                while slot+30 <= hi and filled < target * (0.44 if lo == HOURS[0] else 1):
                    si = rng.choice(services)
                    dur = SERVICES[si][1]
                    if slot+dur > hi:
                        break
                    regular = list(range(64)) if si in (1,3,4,5) else list(range(64,112))
                    regular = [k for k in regular if k not in last or (d-last[k]).days >= (16 if k%4==0 else 28)]
                    if not regular:
                        break
                    eligible = [k for k in regular if k not in last or (d-last[k]).days >= 45]
                    k = rng.choice(eligible or regular)
                    last[k] = d
                    roll = rng.random()
                    disposition = 'cancelled' if roll < .08 else 'no_show' if roll < .12 else 'completed'
                    rows.append((d,i,si,slot,k,disposition))
                    filled += dur
                    slot += dur + rng.choice((0,0,15,15,30,45))
    return rows

def validate(rows):
    by_staff_day, by_client_day = {}, set()
    for d,i,si,start,c,_ in sorted(rows,key=lambda r:(r[0],r[1],r[3])):
        dur = SERVICES[si][1]
        assert working(i,d) and si in STAFF[i][3]
        assert HOURS[0] <= start and start+dur <= HOURS[1] and (start+dur <= BREAK[0] or start >= BREAK[1])
        assert by_staff_day.get((d,i),0) <= start and (d,c) not in by_client_day
        by_staff_day[d,i] = start+dur
        by_client_day.add((d,c))
    assert 20 < len([row for row in rows if row[0] >= START]) < 500

async def run(mode):
    from sqlalchemy import func, select, text
    from database.database import async_session_maker
    from database.models import Business, BusinessOwner, Employee, EmployeeDayOff, EmployeeService, Service, User, Booking
    now = datetime.now(ZoneInfo('Europe/Minsk'))
    if mode not in ('seed','advance','inspect'):
        raise ValueError('unsupported mode')
    rows = plan()
    validate(rows)
    async with async_session_maker() as db, db.begin():
        await db.execute(text('SELECT pg_advisory_xact_lock(202612160916)'))
        # Existing reference is read-only: the previous demo's owner is independently identified.
        reference = await db.get(Business, 11)
        owner = await db.get(User, reference.owner_id) if reference else None
        if not owner or (owner.username or '').casefold() != 'grunvald' or 'демо' not in reference.name.casefold():
            raise RuntimeError('Verified demo ownership check failed')
        business = (await db.scalars(select(Business).where(Business.name == NAME))).one_or_none()
        if business and (business.owner_id != owner.id or business.description != TAG or business.is_active or business.owner_reminders_enabled or business.master_reminders_enabled or business.prepayment_enabled):
            raise RuntimeError('Pilot workspace verification failed')
        if not business and mode != 'seed':
            raise RuntimeError('Pilot not initialized')
        if not business:
            business = Business(owner_id=owner.id, name=NAME, description=TAG, business_type='salon',
                working_hours_start=at(HOURS[0]), working_hours_end=at(HOURS[1]), break_start=at(BREAK[0]), break_end=at(BREAK[1]),
                booking_interval_minutes=15, owner_reminders_enabled=False, master_reminders_enabled=False, is_active=False,
                prepayment_enabled=False)
            db.add(business)
            await db.flush()
            db.add(BusinessOwner(business_id=business.id, user_id=owner.id, role='owner'))
            staff = [Employee(business_id=business.id, name=name,specialization=skill,booking_interval_minutes=15,role='master',
                duty_schedule=json.dumps([d.isoformat() for d in days(HISTORY,END) if working(i,d)]))
                for i,(name,skill,_,_) in enumerate(STAFF)]
            services = [Service(business_id=business.id,name=name,duration_minutes=duration,price=price,sort_order=i)
                for i,(name,duration,price) in enumerate(SERVICES)]
            clients = {}
            for c in sorted({r[4] for r in rows}):
                alias = (FIRST[c%len(FIRST)] if c<64 else MEN[(c-64)%len(MEN)])
                clients[c] = User(telegram_id=-721202612160000-c,full_name=f'{alias} {c+1:03d} (демо)')
            db.add_all([*staff,*services,*clients.values()])
            await db.flush()
            for i,person in enumerate(staff):
                db.add_all(EmployeeService(employee_id=person.id,service_id=services[j].id) for j in STAFF[i][3])
                db.add_all(EmployeeDayOff(employee_id=person.id,date=d,reason='Демо: выходной')
                    for d in days(START,END) if not working(i,d))
            for d,i,si,start,c,disposition in rows:
                _,duration,price = SERVICES[si]
                stamp = datetime.combine(d,at(start))
                done = d < now.date()
                status = (('cancelled' if disposition=='no_show' else disposition) if done else
                    ('cancelled' if disposition=='cancelled' else 'pending' if (c+start)%11==0 else 'confirmed'))
                # Preserve the forecasted outcome in a private, tagged note; no public contact, tokens or events.
                db.add(Booking(business_id=business.id,client_id=clients[c].id,employee_id=staff[i].id,service_id=services[si].id,
                    booking_date=d,booking_time=at(start),status=status,resource_duration_minutes=duration,occupies_resource=True,
                    estimated_price=price,notes=f'{TAG}:{disposition}',created_at=stamp-timedelta(days=2,hours=3),
                    finished_at=stamp+timedelta(minutes=duration-180) if status=='completed' else None,
                    reminder_sent=True,reminder_24h_sent=True,reminder_2h_sent=True,staff_reminder_24h_sent=True,staff_reminder_2h_sent=True))
            await db.flush()
        b = business.id
        query = select(Booking).where(Booking.business_id==b,Booking.notes.like(f'{TAG}:%'))
        if mode == 'advance':
            assert b == 18, 'Unexpected salon workspace'
            main_services = (await db.scalars(select(Service).where(Service.business_id == b))).all()
            assert sorted((r.name,r.duration_minutes,r.price) for r in main_services) == sorted(SERVICES)
            assert all(not r.is_additional and r.duration_minutes > 0 for r in main_services)
            primary_ids = {r.id for r in main_services}
            tagged = (await db.scalars(query)).all()
            assert len(tagged) == len(rows)
            assert await db.scalar(select(func.count()).select_from(Booking).where(Booking.business_id == b)) == len(tagged)
            assert all(record.service_id in primary_ids for record in tagged)
            # Resource occupancy is an immutable main-service marker. Status determines
            # whether a visit blocks the calendar. Do not lose historic completed/cancelled visits.
            for record in tagged:
                record.occupies_resource = True
            for record in (await db.scalars(query.where(Booking.booking_date<now.date(),Booking.status.in_(('pending','confirmed'))))).all():
                result = record.notes.split(':')[-1]
                if result not in ('completed','cancelled','no_show'):
                    raise RuntimeError('Unknown outcome')
                record.status = 'completed' if result=='completed' else 'cancelled'
                if record.status=='completed':
                    record.finished_at=datetime.combine(record.booking_date,record.booking_time)+timedelta(minutes=record.resource_duration_minutes-180)
            await db.flush()
        all_rows = (await db.scalars(query)).all()
        def counts(model):
            return select(func.count()).select_from(model).where(model.business_id==b)
        scoped_counts = {m.__tablename__: await db.scalar(counts(m)) for m in (Employee,Service,Booking)}
        if scoped_counts['bookings'] != len(all_rows) or scoped_counts['employees'] != len(STAFF) or scoped_counts['services'] != len(SERVICES):
            raise RuntimeError('Unexpected records in the demo tenant')
        month=[r for r in all_rows if START<=r.booking_date<SWITCH]
        result = dict(business_id=b, history=len(all_rows)-len(month), first_month=len(month), staff=len(STAFF), services=len(SERVICES),
                      all_fictional=True, public_catalog=False, first_month_status=dict(Counter(r.status for r in month)),
                      first_month_distinct_clients=len({r.client_id for r in month}))
        if mode == 'inspect':
            assert b == 18, 'Unexpected salon workspace'
            assert all(r.occupies_resource for r in all_rows), 'Unexpected main-service occupancy marker'
            hh = (business.working_hours_start,business.working_hours_end,business.break_start,business.break_end)
            assert hh == tuple(at(m) for m in (*HOURS,*BREAK)), 'Hours differ from opening/break configuration'
            staff_rows = (await db.scalars(select(Employee).where(Employee.business_id==b).order_by(Employee.id))).all()
            services_rows = (await db.scalars(select(Service).where(Service.business_id==b).order_by(Service.sort_order))).all()
            assert [(s.name,s.duration_minutes,s.price) for s in services_rows] == list(SERVICES)
            assert all(s.is_active and not s.is_additional for s in services_rows)
            service_ids = {s.id for s in services_rows}
            links = (await db.execute(select(EmployeeService.employee_id,EmployeeService.service_id)
                .where(EmployeeService.employee_id.in_([e.id for e in staff_rows])))).all()
            roster, workdays, permitted = [], {}, {}
            for i, e in enumerate(staff_rows):
                assert (e.name,e.specialization)==STAFF[i][:2] and e.is_active and e.role=='master'
                expected = {services_rows[j].id for j in STAFF[i][3]}
                actual = [sid for eid,sid in links if eid==e.id]
                assert len(actual)==len(set(actual)) and set(actual)==expected and set(actual)<=service_ids
                permitted[e.id] = set(actual)
                dates = set(map(date.fromisoformat,json.loads(e.duty_schedule)))
                off = (await db.scalars(select(EmployeeDayOff.date).where(EmployeeDayOff.employee_id==e.id,
                    EmployeeDayOff.date>=START,EmployeeDayOff.date<SWITCH))).all()
                expected_on={d for d in days(START,SWITCH) if working(i,d)}
                assert dates.intersection(days(START,SWITCH))==expected_on
                assert len(off)==len(set(off)) and set(off)==set(days(START,SWITCH))-expected_on
                workdays[e.id] = dates-set(off)
                roster.append(dict(name=e.name,weekdays=STAFF[i][2],shifts=len(expected_on),off=len(off),
                    exceptions=[d.isoformat() for d in sorted(off) if d.weekday() in STAFF[i][2]],
                    services=[s.name for s in services_rows if s.id in permitted[e.id]]))
            by_slot = {}
            for r in sorted(month,key=lambda x:(x.booking_date,x.booking_time)):
                assert r.employee_id in workdays and r.booking_date in workdays[r.employee_id]
                assert r.service_id in permitted[r.employee_id]
                service = next(s for s in services_rows if s.id==r.service_id)
                assert r.resource_duration_minutes==service.duration_minutes and r.estimated_price==service.price
                minutes=r.booking_time.hour*60+r.booking_time.minute
                end=minutes+service.duration_minutes
                assert HOURS[0]<=minutes and end<=HOURS[1] and (end<=BREAK[0] or minutes>=BREAK[1])
                key=(r.employee_id,r.booking_date)
                assert by_slot.get(key,0)<=minutes, 'Overlapping booking'
                by_slot[key]=end
            # Print separately from the generic seed/inspect result, which must keep its invariant shape.
            print(json.dumps(dict(roster_verified=True, hours=[t.isoformat(timespec='minutes') for t in hh],
                roster=roster,services=SERVICES,checked_bookings=len(month)),ensure_ascii=False))
    print(json.dumps(result,ensure_ascii=False))

if __name__ == '__main__':
    if len(sys.argv)>1 and sys.argv[1]=='plan':
        rows=plan(); validate(rows)
        print(json.dumps(dict(records=len(rows),history=sum(row[0]<START for row in rows),month=sum(row[0]>=START for row in rows),
            clients=len({row[4] for row in rows}), staff=len(STAFF), services=len(SERVICES),
            future_outcomes=dict(Counter(row[5] for row in rows if row[0]>=START))),ensure_ascii=False))
    else:
        asyncio.run(run(sys.argv[1] if len(sys.argv)>1 else 'inspect'))
