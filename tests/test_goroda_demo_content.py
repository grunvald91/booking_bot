import unittest
from scripts.enrich_goroda_demo import plan, ROOMS, DURATIONS, ADDON, ALLOWED, BUSINESS_NAME, OLD_DESCRIPTION, DESCRIPTION

def fixture():
    b={"id":5,"name":BUSINESS_NAME,"business_type":"venue_rental","description":OLD_DESCRIPTION,"photos":"keep"}
    rooms={rid:{"id":rid,"business_id":5,"name":name,"photos":"keep","capacity":None,"area_sqm":None} for rid,name in ROOMS.items()}
    services={sid:{"id":sid,"business_id":5,"name":name,"duration_minutes":minutes,"is_additional":False,"price":123} for sid,(name,minutes) in DURATIONS.items()}
    services.update({sid:{"id":sid,"business_id":5,"name":name,"is_additional":True,"price":123} for sid,(name,_) in ADDON.items()})
    services[15]["description"]="Это стоимость для группы до 6 чел"
    return b,rooms,services

class ContentTests(unittest.TestCase):
    def test_scope_and_idempotence(self):
        b,r,s=fixture()
        edits=plan(b,r,s)
        self.assertTrue(edits)
        rows={"businesses":{5:b},"employees":r,"services":s}
        for table,rid,field,before,after in edits:
            self.assertIn(field,ALLOWED[table])
            self.assertEqual(rows[table][rid].get(field),before)
            rows[table][rid][field]=after
        self.assertEqual(b["description"],DESCRIPTION)
        self.assertEqual(b["photos"],"keep")
        self.assertTrue(all(x["photos"]=="keep" and x["capacity"] is None and x["area_sqm"] is None for x in r.values()))
        self.assertTrue(all(x["price"]==123 for x in s.values()))
        self.assertEqual(s[15]["description"],"Это стоимость для группы до 6 чел")
        self.assertEqual(plan(b,r,s),[])
    def test_preserve_existing(self):
        b,r,s=fixture()
        b["description"]="owner content"
        b["ai_instruction"]="owner instruction"
        r[15]["description"]="owner room"
        s[26]["description"]="owner service"
        keys={(table,rid,field) for table,rid,field,_,_ in plan(b,r,s)}
        for key in (("businesses",5,"description"),("businesses",5,"ai_instruction"),("employees",15,"description"),("services",26,"description")):
            self.assertNotIn(key,keys)
    def test_refuse_wrong_tenant(self):
        for patch in ({"id":6},{"name":"Other"},{"business_type":"salon"}):
            b,r,s=fixture()
            with self.assertRaises(ValueError):
                plan({**b,**patch},r,s)
    def test_refuse_changed_resources_or_services(self):
        for target,key,patch in (("room",15,{"business_id":6}),("room",15,{"name":"wrong"}),("service",16,{"duration_minutes":60}),("service",26,{"is_additional":False})):
            b,r,s=fixture()
            rows=r if target=="room" else s
            rows[key].update(patch)
            with self.assertRaises(ValueError):
                plan(b,r,s)
    def test_missing_room_fails_closed(self):
        b,r,s=fixture()
        del r[15]
        with self.assertRaises(ValueError):
            plan(b,r,s)

if __name__=="__main__":
    unittest.main()
