"""Declarative demo workload (fictional). Shared by the DB seed, unit tests and the
impact simulation so every surface uses identical inputs.

Times are minutes from local midnight (Asia/Kolkata). The practice story starts at 09:40 AM (shifted to the real time of loading when loaded in the morning).
"""
from __future__ import annotations

H = lambda h, m=0: h * 60 + m  # noqa: E731

DEMO_START = H(9, 40)
DAY_START, DAY_END = H(9), H(18)

TECHNICIANS = [
    # name, email, skills, certs, shift, break
    dict(key="sara", name="Sara Iyer", skills={"brakes": 5, "oil": 4, "diagnostics": 4, "ac": 3},
         certs=["brake_cert"], shift=(H(9), H(18)), brk=(H(13), H(13, 30))),
    dict(key="mike", name="Mike D'Souza", skills={"brakes": 4, "oil": 4, "suspension": 4, "tyres": 3},
         certs=["brake_cert"], shift=(H(9), H(18)), brk=(H(13, 30), H(14))),
    dict(key="tom", name="Tom Varghese", skills={"oil": 5, "tyres": 4, "ac": 4, "electrical": 3},
         certs=[], shift=(H(9), H(17)), brk=(H(12, 30), H(13))),
    dict(key="priya", name="Priya Nair", skills={"electrical": 5, "diagnostics": 5, "ac": 4, "oil": 3},
         certs=["ev_hv"], shift=(H(10), H(18)), brk=(H(14), H(14, 30))),
]

BAYS = [
    dict(code="B1", caps=["lift", "alignment"]),
    dict(code="B2", caps=["lift"]),
    dict(code="B3", caps=["lift", "general"]),
    dict(code="B4", caps=["general", "ev"]),
]

# code, name, skill, min_prof, cert, bay_cap, minutes, labor (INR), parts [(sku, qty)]
SERVICES = [
    dict(code="BRK-REP", name="Brake pad replacement", skill="brakes", min_prof=3, cert="brake_cert", bay="lift",
         minutes=45, labor=1800, parts=[("PAD-TUC", 1)]),
    dict(code="BRK-INS", name="Brake inspection", skill="brakes", min_prof=3, cert="brake_cert", bay="lift",
         minutes=40, labor=900, parts=[]),
    dict(code="OIL-SVC", name="Oil & filter service", skill="oil", min_prof=2, cert=None, bay="lift",
         minutes=30, labor=600, parts=[("OIL-5W30", 1), ("FLT-OIL", 1)]),
    dict(code="SUSP", name="Suspension check & repair", skill="suspension", min_prof=3, cert=None, bay="lift",
         minutes=60, labor=2200, parts=[]),
    dict(code="TYRE-ROT", name="Tyre rotation & balancing", skill="tyres", min_prof=2, cert=None, bay="lift",
         minutes=45, labor=800, parts=[]),
    dict(code="AC-SVC", name="AC service & regas", skill="ac", min_prof=3, cert=None, bay="general",
         minutes=60, labor=1500, parts=[("AC-GAS", 1)]),
    dict(code="DIAG", name="Electrical diagnostics", skill="diagnostics", min_prof=3, cert=None, bay="general",
         minutes=45, labor=1200, parts=[]),
    dict(code="ELEC-REP", name="Electrical repair", skill="electrical", min_prof=4, cert=None, bay="general",
         minutes=90, labor=3000, parts=[]),
    dict(code="PMS", name="Periodic maintenance service", skill="oil", min_prof=3, cert=None, bay="lift",
         minutes=90, labor=2500, parts=[("OIL-5W30", 1), ("FLT-OIL", 1), ("FLT-AIR", 1)]),
]

# sku, name, unit price INR, unit cost INR, on_hand
PARTS = [
    dict(sku="PAD-TUC", name="Brake pad set – Hyundai Tucson", price=3200, cost=2100, on_hand=0),
    dict(sku="PAD-SWF", name="Brake pad set – compact (Swift/City/Baleno)", price=1800, cost=1150, on_hand=3),
    dict(sku="OIL-5W30", name="Engine oil 5W-30 (4L)", price=2400, cost=1600, on_hand=12),
    dict(sku="FLT-OIL", name="Oil filter", price=350, cost=180, on_hand=15),
    dict(sku="FLT-AIR", name="Air filter", price=650, cost=380, on_hand=6),
    dict(sku="AC-GAS", name="AC refrigerant R134a", price=1400, cost=800, on_hand=4),
    dict(sku="ROT-TUC", name="Brake rotor – Hyundai Tucson", price=4800, cost=3300, on_hand=1),
    dict(sku="BELT-DRV", name="Drive (serpentine) belt", price=1150, cost=700, on_hand=2),
    dict(sku="WIPER-SET", name="Wiper blade set", price=900, cost=520, on_hand=4),
]

# part sku, supplier, kind, qty, unit price, delivery, eta minutes, reliability
SUPPLIER_OFFERS = [
    dict(sku="PAD-TUC", supplier="Hyundai Parts Depot (vendor)", kind="vendor", qty=10, price=3200, delivery=0,
         eta=65, reliability=0.80),
    dict(sku="PAD-TUC", supplier="Sister store – Andheri", kind="sister", qty=2, price=3200, delivery=450,
         eta=35, reliability=0.92),
    dict(sku="PAD-TUC", supplier="AutoKart express (aftermarket OE-equiv.)", kind="vendor", qty=5, price=2750,
         delivery=900, eta=25, reliability=0.75),
    dict(sku="PAD-SWF", supplier="Maruti Genuine Parts (vendor)", kind="vendor", qty=10, price=1800, delivery=0,
         eta=90, reliability=0.9),
    dict(sku="AC-GAS", supplier="CoolTech Supplies", kind="vendor", qty=10, price=1400, delivery=200, eta=60,
         reliability=0.9),
]

CUSTOMERS = [
    dict(key="neha", name="Neha Kapoor", email="neha@demo.tekqubit.in", phone="+91 98200 11042",
         vehicles=[dict(key="tucson", make="Hyundai", model="Tucson", reg="MH-02-FX-1042",
                        vin="MALJ381CLNM104201", mileage=38250)]),
    dict(key="arjun", name="Arjun Mehta", email="arjun@demo.tekqubit.in", phone="+91 98200 11043",
         vehicles=[dict(key="swift", make="Maruti", model="Swift", reg="MH-01-AB-1043",
                        vin="MA3EWDE1S00104302", mileage=52110)]),
    dict(key="kavya", name="Kavya Rao", email="kavya@demo.tekqubit.in", phone="+91 98200 11044",
         vehicles=[dict(key="city", make="Honda", model="City", reg="MH-04-CD-1044",
                        vin="MAKGM2F5XJN104403", mileage=61400)]),
    dict(key="rohan", name="Rohan Shah", email="rohan@demo.tekqubit.in", phone="+91 98200 11045",
         vehicles=[dict(key="creta", make="Hyundai", model="Creta", reg="MH-02-EF-1045",
                        vin="MALPC81CLKM104504", mileage=44980)]),
    dict(key="meera", name="Meera Joshi", email="meera@demo.tekqubit.in", phone="+91 98200 11047",
         vehicles=[dict(key="nexon", make="Tata", model="Nexon", reg="MH-12-GH-1047",
                        vin="MAT626219KLA10475", mileage=27300)]),
    dict(key="vikram", name="Vikram Singh", email="vikram@demo.tekqubit.in", phone="+91 98200 11048",
         vehicles=[dict(key="xuv", make="Mahindra", model="XUV700", reg="MH-14-JK-1048",
                        vin="MA1NE2ZHXP1048606", mileage=19850)]),
    dict(key="ananya", name="Ananya Bose", email="ananya@demo.tekqubit.in", phone="+91 98200 11049",
         vehicles=[dict(key="i20", make="Hyundai", model="i20", reg="MH-03-LM-1049",
                        vin="MALBM51BLLM104907", mileage=33120)]),
    dict(key="farhan", name="Farhan Ali", email="farhan@demo.tekqubit.in", phone="+91 98200 11050",
         vehicles=[dict(key="baleno", make="Maruti", model="Baleno", reg="MH-05-NP-1050",
                        vin="MA3EWB22S00105008", mileage=70250)]),
    dict(key="isha", name="Isha Kulkarni", email="isha@demo.tekqubit.in", phone="+91 98200 11051",
         vehicles=[dict(key="seltos", make="Kia", model="Seltos", reg="MH-43-QR-1051",
                        vin="MZBEN813LMN105109", mileage=40400)]),
    dict(key="dev", name="Dev Malhotra", email="dev@demo.tekqubit.in", phone="+91 98200 11052",
         vehicles=[dict(key="venue", make="Hyundai", model="Venue", reg="MH-46-ST-1052",
                        vin="MALCM41CLMM105210", mileage=29900)]),
    dict(key="sana", name="Sana Qureshi", email="sana@demo.tekqubit.in", phone="+91 98200 11053",
         vehicles=[dict(key="nexonev", make="Tata", model="Nexon EV", reg="MH-01-EV-1053",
                        vin="MAT62EV19MLA10531", mileage=15200)]),
    dict(key="kabir", name="Kabir Menon", email="kabir@demo.tekqubit.in", phone="+91 98200 11055",
         vehicles=[dict(key="verna", make="Hyundai", model="Verna", reg="MH-02-UV-1055",
                        vin="MALC381CLNM105512", mileage=36700)]),
]

# Repair orders and jobs. "arrived": minute the vehicle physically arrived (None = expected at slot)
REPAIR_ORDERS = [
    dict(number="RO-1042", customer="neha", vehicle="tucson", slot=H(9, 15), arrived=H(9, 20), promise=H(10, 45),
         waiting=True, concerns="Grinding noise when braking",
         jobs=[dict(code="J-90", service="BRK-REP", priority=4)]),
    dict(number="RO-1043", customer="arjun", vehicle="swift", slot=H(9, 15), arrived=H(9, 15), promise=H(12, 30),
         waiting=False, concerns="Oil change due", jobs=[dict(code="J-91", service="OIL-SVC", priority=2)]),
    dict(number="RO-1044", customer="kavya", vehicle="city", slot=H(9), arrived=H(9, 10), promise=H(11),
         waiting=True, concerns="Squeal from front brakes",
         jobs=[dict(code="J-92", service="BRK-REP", priority=3, parts_override=[("PAD-SWF", 1)])]),
    dict(number="RO-1045", customer="rohan", vehicle="creta", slot=H(9, 15), arrived=H(9, 25), promise=H(13),
         waiting=False, concerns="Knocking over bumps", jobs=[dict(code="J-93", service="SUSP", priority=3)]),
    dict(number="RO-1047", customer="meera", vehicle="nexon", slot=H(11, 30), arrived=None, promise=H(13, 30),
         waiting=False, concerns="Tyre rotation", jobs=[dict(code="J-96", service="TYRE-ROT", priority=2)]),
    dict(number="RO-1048", customer="vikram", vehicle="xuv", slot=H(9, 30), arrived=H(9, 30), promise=H(14),
         waiting=False, concerns="AC not cooling", jobs=[dict(code="J-97", service="AC-SVC", priority=3)]),
    dict(number="RO-1049", customer="ananya", vehicle="i20", slot=H(9, 30), arrived=H(9, 35), promise=H(12),
         waiting=True, concerns="Service + tyre rotation",
         jobs=[dict(code="J-98", service="OIL-SVC", priority=3),
               dict(code="J-99", service="TYRE-ROT", priority=3, depends_on="J-98")]),
    dict(number="RO-1050", customer="farhan", vehicle="baleno", slot=H(13, 30), arrived=None, promise=H(16),
         waiting=False, concerns="Brake pads worn",
         jobs=[dict(code="J-100", service="BRK-REP", priority=3, parts_override=[("PAD-SWF", 1)])]),
    dict(number="RO-1051", customer="isha", vehicle="seltos", slot=H(13, 30), arrived=None, promise=H(16, 30),
         waiting=False, concerns="Suspension noise", jobs=[dict(code="J-101", service="SUSP", priority=2,
                                                                minutes=75)]),
    dict(number="RO-1052", customer="dev", vehicle="venue", slot=H(12, 30), arrived=None, promise=H(15),
         waiting=False, concerns="AC smell", jobs=[dict(code="J-102", service="AC-SVC", priority=2)]),
    dict(number="RO-1053", customer="sana", vehicle="nexonev", slot=H(10), arrived=None, promise=H(14),
         waiting=False, concerns="Intermittent warning light",
         jobs=[dict(code="J-103", service="DIAG", priority=3),
               dict(code="J-104", service="ELEC-REP", priority=3, depends_on="J-103")]),
    dict(number="RO-1055", customer="kabir", vehicle="verna", slot=H(11), arrived=None, promise=H(14, 30),
         waiting=False, concerns="Brake judder", jobs=[dict(code="J-105", service="BRK-INS", priority=3)]),
]

# Initial published schedule v1: job -> (tech key, bay, start, end)
INITIAL_SCHEDULE = {
    "J-92": ("sara", "B2", H(9, 30), H(10, 15)),     # active since 09:30 AM (started before demo)
    "J-97": ("sara", "B3", H(12), H(13)),
    "J-100": ("sara", "B2", H(14), H(14, 45)),
    "J-90": ("mike", "B1", H(10), H(10, 45)),
    "J-93": ("mike", "B1", H(10, 45), H(11, 45)),
    "J-96": ("mike", "B1", H(12), H(12, 45)),
    "J-101": ("mike", "B1", H(14), H(15, 15)),
    "J-98": ("tom", "B3", H(10), H(10, 30)),
    "J-99": ("tom", "B3", H(10, 30), H(11, 15)),
    "J-91": ("tom", "B3", H(11, 30), H(12)),
    "J-102": ("tom", "B4", H(13), H(14)),
    "J-103": ("priya", "B4", H(10, 15), H(11)),
    "J-104": ("priya", "B4", H(11), H(12, 30)),
    # J-105 intentionally unassigned (dispatch demo)
}
ACTIVE_JOBS = {"J-92": H(9, 30)}

# Part status per job at demo start: sku -> status ("reserved" | "ordered") and ETA
JOB_PART_STATE = {
    "J-90": {"PAD-TUC": ("ordered", H(9, 55), "Hyundai Parts Depot (vendor)")},
}
