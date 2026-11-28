// The seeded shop (mfgr.shopconf.store.seed_shop) and the page meta, for VITE_MOCK=1.
// Regenerate from the Python seed when the demo shop changes.

import type { ShopConfig, ShopMeta } from "../shopTypes";

export const SHOP_SEED: ShopConfig = {
 "name": "Demo Precision Machining",
 "work_centers": [
  {
   "id": "SAW-01",
   "name": "Horizontal bandsaw",
   "process_id": "PRC-SAW",
   "process_name": "Saw cut stock",
   "kind": "saw",
   "max_envelope_mm": [
    330.0,
    450.0,
    6000.0
   ],
   "labor_rate_per_hr": 30.73,
   "machine_rate_per_hr": 3.59,
   "default_setup_min": 10.0,
   "physics": {
    "spindle_kw": 0.0,
    "rapid_mm_min": 25000.0,
    "tool_change_min": 0.08,
    "load_unload_min": 0.8,
    "fixture_min": 0.0,
    "tool_load_min": 0.0,
    "prove_out_min": 0.0,
    "mrr_factor": 1.0,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": null,
   "carbon_id": null
  },
  {
   "id": "VMC-01",
   "name": "3-axis VMC, 762 x 406 x 508",
   "process_id": "PRC-MILL",
   "process_name": "CNC milling",
   "kind": "mill_3ax",
   "max_envelope_mm": [
    762.0,
    406.0,
    508.0
   ],
   "labor_rate_per_hr": 38.97,
   "machine_rate_per_hr": 18.02,
   "default_setup_min": 30.0,
   "physics": {
    "spindle_kw": 15.0,
    "rapid_mm_min": 25400.0,
    "tool_change_min": 0.12,
    "load_unload_min": 1.0,
    "fixture_min": 15.0,
    "tool_load_min": 1.5,
    "prove_out_min": 10.0,
    "mrr_factor": 1.0,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": 3,
   "carbon_id": null
  },
  {
   "id": "VMC-02",
   "name": "3-axis VMC, 1270 x 508 x 635",
   "process_id": "PRC-MILL",
   "process_name": "CNC milling",
   "kind": "mill_3ax",
   "max_envelope_mm": [
    1270.0,
    508.0,
    635.0
   ],
   "labor_rate_per_hr": 38.97,
   "machine_rate_per_hr": 25.56,
   "default_setup_min": 35.0,
   "physics": {
    "spindle_kw": 22.0,
    "rapid_mm_min": 25400.0,
    "tool_change_min": 0.12,
    "load_unload_min": 1.5,
    "fixture_min": 20.0,
    "tool_load_min": 1.5,
    "prove_out_min": 10.0,
    "mrr_factor": 1.1,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": 3,
   "carbon_id": null
  },
  {
   "id": "5AX-01",
   "name": "5-axis trunnion VMC",
   "process_id": "PRC-MILL5",
   "process_name": "5-axis CNC milling",
   "kind": "mill_5ax",
   "max_envelope_mm": [
    500.0,
    500.0,
    400.0
   ],
   "labor_rate_per_hr": 38.97,
   "machine_rate_per_hr": 47.09,
   "default_setup_min": 45.0,
   "physics": {
    "spindle_kw": 22.0,
    "rapid_mm_min": 30000.0,
    "tool_change_min": 0.1,
    "load_unload_min": 1.5,
    "fixture_min": 25.0,
    "tool_load_min": 1.5,
    "prove_out_min": 10.0,
    "mrr_factor": 0.9,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": 5,
   "carbon_id": null
  },
  {
   "id": "LATHE-01",
   "name": "CNC turning center, 300 dia x 530",
   "process_id": "PRC-TURN",
   "process_name": "CNC turning",
   "kind": "lathe",
   "max_envelope_mm": [
    300.0,
    300.0,
    530.0
   ],
   "labor_rate_per_hr": 38.97,
   "machine_rate_per_hr": 17.97,
   "default_setup_min": 30.0,
   "physics": {
    "spindle_kw": 15.0,
    "rapid_mm_min": 24000.0,
    "tool_change_min": 0.04,
    "load_unload_min": 0.6,
    "fixture_min": 10.0,
    "tool_load_min": 1.5,
    "prove_out_min": 10.0,
    "mrr_factor": 1.4,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": 2,
   "carbon_id": null
  },
  {
   "id": "LASER-01",
   "name": "Fiber laser 4 kW, 3048 x 1524",
   "process_id": "PRC-LASER",
   "process_name": "Laser cutting",
   "kind": "laser",
   "max_envelope_mm": [
    3048.0,
    1524.0,
    25.0
   ],
   "labor_rate_per_hr": 30.73,
   "machine_rate_per_hr": 53.65,
   "default_setup_min": 10.0,
   "physics": {
    "spindle_kw": 0.0,
    "rapid_mm_min": 100000.0,
    "tool_change_min": 0.08,
    "load_unload_min": 0.5,
    "fixture_min": 0.0,
    "tool_load_min": 0.0,
    "prove_out_min": 2.0,
    "mrr_factor": 1.0,
    "max_sheet_mm": {
     "steel": 20.0,
     "stainless": 12.0,
     "aluminum": 10.0
    },
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": null,
   "carbon_id": null
  },
  {
   "id": "BRAKE-01",
   "name": "Press brake 135 t x 3100",
   "process_id": "PRC-BEND",
   "process_name": "Press brake forming",
   "kind": "brake",
   "max_envelope_mm": [
    3100.0,
    1000.0,
    400.0
   ],
   "labor_rate_per_hr": 30.73,
   "machine_rate_per_hr": 15.21,
   "default_setup_min": 10.0,
   "physics": {
    "spindle_kw": 0.0,
    "rapid_mm_min": 25000.0,
    "tool_change_min": 0.08,
    "load_unload_min": 0.3,
    "fixture_min": 0.0,
    "tool_load_min": 8.0,
    "prove_out_min": 0.0,
    "mrr_factor": 1.0,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": null,
   "carbon_id": null
  },
  {
   "id": "WELD-01",
   "name": "MIG weld cell",
   "process_id": "PRC-WELD",
   "process_name": "MIG welding",
   "kind": "weld",
   "max_envelope_mm": [
    2000.0,
    1000.0,
    1000.0
   ],
   "labor_rate_per_hr": 35.66,
   "machine_rate_per_hr": 5.48,
   "default_setup_min": 15.0,
   "physics": {
    "spindle_kw": 0.0,
    "rapid_mm_min": 25000.0,
    "tool_change_min": 0.08,
    "load_unload_min": 1.0,
    "fixture_min": 15.0,
    "tool_load_min": 0.0,
    "prove_out_min": 5.0,
    "mrr_factor": 1.0,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": null,
   "carbon_id": null
  },
  {
   "id": "DEBURR-01",
   "name": "Deburr bench",
   "process_id": "PRC-DEBURR",
   "process_name": "Deburr",
   "kind": "deburr",
   "max_envelope_mm": [
    1200.0,
    1000.0,
    1000.0
   ],
   "labor_rate_per_hr": 30.73,
   "machine_rate_per_hr": 1.68,
   "default_setup_min": 3.0,
   "physics": {
    "spindle_kw": 0.0,
    "rapid_mm_min": 25000.0,
    "tool_change_min": 0.08,
    "load_unload_min": 0.3,
    "fixture_min": 0.0,
    "tool_load_min": 0.0,
    "prove_out_min": 0.0,
    "mrr_factor": 1.0,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": null,
   "carbon_id": null
  },
  {
   "id": "FINISH-01",
   "name": "Wash and bead blast",
   "process_id": "PRC-WASH",
   "process_name": "Wash / finish",
   "kind": "finish",
   "max_envelope_mm": [
    1200.0,
    800.0,
    800.0
   ],
   "labor_rate_per_hr": 30.73,
   "machine_rate_per_hr": 6.52,
   "default_setup_min": 10.0,
   "physics": {
    "spindle_kw": 0.0,
    "rapid_mm_min": 25000.0,
    "tool_change_min": 0.08,
    "load_unload_min": 0.3,
    "fixture_min": 0.0,
    "tool_load_min": 0.0,
    "prove_out_min": 0.0,
    "mrr_factor": 1.0,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": null,
   "carbon_id": null
  },
  {
   "id": "INSP-01",
   "name": "Inspection bench, granite 1200 x 900",
   "process_id": "PRC-INSP",
   "process_name": "Inspection",
   "kind": "inspect",
   "max_envelope_mm": [
    1200.0,
    900.0,
    900.0
   ],
   "labor_rate_per_hr": 32.22,
   "machine_rate_per_hr": 3.76,
   "default_setup_min": 10.0,
   "physics": {
    "spindle_kw": 0.0,
    "rapid_mm_min": 25000.0,
    "tool_change_min": 0.08,
    "load_unload_min": 0.2,
    "fixture_min": 0.0,
    "tool_load_min": 0.0,
    "prove_out_min": 0.0,
    "mrr_factor": 1.0,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": null,
   "carbon_id": null
  },
  {
   "id": "CMM-01",
   "name": "Bridge CMM 700 x 1000 x 600",
   "process_id": "PRC-CMM",
   "process_name": "CMM inspection",
   "kind": "cmm",
   "max_envelope_mm": [
    700.0,
    1000.0,
    600.0
   ],
   "labor_rate_per_hr": 32.22,
   "machine_rate_per_hr": 15.61,
   "default_setup_min": 30.0,
   "physics": {
    "spindle_kw": 0.0,
    "rapid_mm_min": 25000.0,
    "tool_change_min": 0.08,
    "load_unload_min": 1.0,
    "fixture_min": 10.0,
    "tool_load_min": 0.0,
    "prove_out_min": 0.0,
    "mrr_factor": 1.0,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": null,
   "carbon_id": null
  },
  {
   "id": "PACK-01",
   "name": "Pack and ship",
   "process_id": "PRC-PACK",
   "process_name": "Pack",
   "kind": "pack",
   "max_envelope_mm": [
    2400.0,
    1500.0,
    1500.0
   ],
   "labor_rate_per_hr": 30.73,
   "machine_rate_per_hr": 0.75,
   "default_setup_min": 5.0,
   "physics": {
    "spindle_kw": 0.0,
    "rapid_mm_min": 25000.0,
    "tool_change_min": 0.08,
    "load_unload_min": 0.0,
    "fixture_min": 0.0,
    "tool_load_min": 0.0,
    "prove_out_min": 0.0,
    "mrr_factor": 1.0,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": null,
   "carbon_id": null
  },
  {
   "id": "OSP-ANOD",
   "name": "Outside: anodize",
   "process_id": "PRC-OSP-ANOD",
   "process_name": "Anodize (outside)",
   "kind": "outside",
   "max_envelope_mm": [
    2400.0,
    1200.0,
    1200.0
   ],
   "labor_rate_per_hr": 0.0,
   "machine_rate_per_hr": 0.0,
   "default_setup_min": 0.0,
   "physics": {
    "spindle_kw": 0.0,
    "rapid_mm_min": 25000.0,
    "tool_change_min": 0.08,
    "load_unload_min": 0.0,
    "fixture_min": 0.0,
    "tool_load_min": 0.0,
    "prove_out_min": 0.0,
    "mrr_factor": 1.0,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": null,
   "carbon_id": null
  },
  {
   "id": "OSP-HT",
   "name": "Outside: heat treat",
   "process_id": "PRC-OSP-HT",
   "process_name": "Heat treat (outside)",
   "kind": "outside",
   "max_envelope_mm": [
    1500.0,
    1000.0,
    1000.0
   ],
   "labor_rate_per_hr": 0.0,
   "machine_rate_per_hr": 0.0,
   "default_setup_min": 0.0,
   "physics": {
    "spindle_kw": 0.0,
    "rapid_mm_min": 25000.0,
    "tool_change_min": 0.08,
    "load_unload_min": 0.0,
    "fixture_min": 0.0,
    "tool_load_min": 0.0,
    "prove_out_min": 0.0,
    "mrr_factor": 1.0,
    "max_sheet_mm": {},
    "overhead_rate_per_hr": 25.0
   },
   "rates_include_overhead": false,
   "axes": null,
   "carbon_id": null
  }
 ],
 "materials": [
  {
   "code": "AL6061-T6",
   "name": "Aluminum 6061-T6",
   "density_g_cm3": 2.7,
   "machinability": 1.0,
   "mrr_cm3_per_min_baseline": 60.0,
   "aliases": [
    "6061",
    "6061-T6",
    "6061-T651",
    "AL6061",
    "AL 6061",
    "ALUMINUM 6061"
   ],
   "cutting_class": "AL6061-T6",
   "forms": [],
   "carbon_item": null
  },
  {
   "code": "AL7075-T6",
   "name": "Aluminum 7075-T6",
   "density_g_cm3": 2.81,
   "machinability": 0.9,
   "mrr_cm3_per_min_baseline": 55.0,
   "aliases": [
    "7075",
    "7075-T6",
    "7075-T651",
    "AL7075",
    "AL 7075",
    "ALUMINUM 7075"
   ],
   "cutting_class": "AL7075-T6",
   "forms": [],
   "carbon_item": null
  },
  {
   "code": "SS304",
   "name": "Stainless steel 304",
   "density_g_cm3": 8.0,
   "machinability": 0.3,
   "mrr_cm3_per_min_baseline": 10.0,
   "aliases": [
    "304",
    "304L",
    "SS 304",
    "AISI 304",
    "STAINLESS 304"
   ],
   "cutting_class": "SS304",
   "forms": [],
   "carbon_item": null
  },
  {
   "code": "CS1018",
   "name": "Carbon steel 1018 cold rolled",
   "density_g_cm3": 7.87,
   "machinability": 0.45,
   "mrr_cm3_per_min_baseline": 20.0,
   "aliases": [
    "1018",
    "C1018",
    "AISI 1018",
    "MILD STEEL 1018"
   ],
   "cutting_class": "CS1018",
   "forms": [],
   "carbon_item": null
  },
  {
   "code": "AS4140",
   "name": "Alloy steel 4140 annealed",
   "density_g_cm3": 7.85,
   "machinability": 0.35,
   "mrr_cm3_per_min_baseline": 15.0,
   "aliases": [
    "4140",
    "AISI 4140",
    "4140 ANNEALED",
    "4140 HT",
    "4140PH"
   ],
   "cutting_class": "AS4140",
   "forms": [],
   "carbon_item": null
  },
  {
   "code": "A36",
   "name": "Structural steel A36",
   "density_g_cm3": 7.85,
   "machinability": 0.4,
   "mrr_cm3_per_min_baseline": 18.0,
   "aliases": [
    "ASTM A36",
    "A-36",
    "MILD STEEL",
    "HRS"
   ],
   "cutting_class": "A36",
   "forms": [],
   "carbon_item": null
  },
  {
   "code": "POM",
   "name": "Acetal homopolymer (Delrin)",
   "density_g_cm3": 1.41,
   "machinability": 1.3,
   "mrr_cm3_per_min_baseline": 80.0,
   "aliases": [
    "DELRIN",
    "ACETAL",
    "POM-H",
    "POM-C",
    "DELRIN 150"
   ],
   "cutting_class": "POM",
   "forms": [],
   "carbon_item": null
  }
 ],
 "rules": [
  "stock_prep",
  "turn_rotational",
  "mill_setup_per_axis",
  "five_axis_compound",
  "five_axis_consolidate",
  "price_setup_plans",
  "sheet_laser_brake",
  "deburr_after_cut",
  "wash",
  "outside_finish",
  "inspect_after_critical",
  "cmm_tight_tolerance",
  "final_inspect",
  "pack"
 ],
 "processes": [
  {
   "id": "PRC-SAW",
   "name": "Saw cut stock",
   "carbon_id": null
  },
  {
   "id": "PRC-MILL",
   "name": "CNC milling",
   "carbon_id": null
  },
  {
   "id": "PRC-MILL5",
   "name": "5-axis CNC milling",
   "carbon_id": null
  },
  {
   "id": "PRC-TURN",
   "name": "CNC turning",
   "carbon_id": null
  },
  {
   "id": "PRC-LASER",
   "name": "Laser cutting",
   "carbon_id": null
  },
  {
   "id": "PRC-BEND",
   "name": "Press brake forming",
   "carbon_id": null
  },
  {
   "id": "PRC-WELD",
   "name": "MIG welding",
   "carbon_id": null
  },
  {
   "id": "PRC-DEBURR",
   "name": "Deburr",
   "carbon_id": null
  },
  {
   "id": "PRC-WASH",
   "name": "Wash / finish",
   "carbon_id": null
  },
  {
   "id": "PRC-INSP",
   "name": "Inspection",
   "carbon_id": null
  },
  {
   "id": "PRC-CMM",
   "name": "CMM inspection",
   "carbon_id": null
  },
  {
   "id": "PRC-PACK",
   "name": "Pack",
   "carbon_id": null
  },
  {
   "id": "PRC-OSP-ANOD",
   "name": "Anodize (outside)",
   "carbon_id": null
  },
  {
   "id": "PRC-OSP-HT",
   "name": "Heat treat (outside)",
   "carbon_id": null
  }
 ],
 "finishes": [
  {
   "id": "bead_blast",
   "name": "Bead blast",
   "keywords": [
    "bead blast"
   ],
   "work_center_id": "FINISH-01",
   "supplier": null,
   "lead_days": null,
   "cost_basis": "per_part",
   "unit_cost": null,
   "minimum_cost": null,
   "carbon_supplier_process_id": null
  },
  {
   "id": "anodize",
   "name": "Anodize",
   "keywords": [
    "anodize"
   ],
   "work_center_id": "OSP-ANOD",
   "supplier": null,
   "lead_days": null,
   "cost_basis": "per_part",
   "unit_cost": null,
   "minimum_cost": null,
   "carbon_supplier_process_id": null
  },
  {
   "id": "heat_treat",
   "name": "Heat treat",
   "keywords": [
    "heat treat"
   ],
   "work_center_id": "OSP-HT",
   "supplier": null,
   "lead_days": null,
   "cost_basis": "per_part",
   "unit_cost": null,
   "minimum_cost": null,
   "carbon_supplier_process_id": null
  }
 ],
 "drafting": {
  "standard": "ASME Y14.5-2018",
  "units": "mm",
  "projection": "third",
  "linear": [
   {
    "up_to_mm": 6.0,
    "plus_minus": 0.1
   },
   {
    "up_to_mm": 30.0,
    "plus_minus": 0.15
   },
   {
    "up_to_mm": 120.0,
    "plus_minus": 0.25
   },
   {
    "up_to_mm": 400.0,
    "plus_minus": 0.4
   },
   {
    "up_to_mm": 1000.0,
    "plus_minus": 0.7
   },
   {
    "up_to_mm": 2000.0,
    "plus_minus": 1.1
   },
   {
    "up_to_mm": null,
    "plus_minus": 1.8
   }
  ],
  "edges": [
   {
    "up_to_mm": 3.0,
    "plus_minus": 0.2
   },
   {
    "up_to_mm": 6.0,
    "plus_minus": 0.5
   },
   {
    "up_to_mm": null,
    "plus_minus": 1.0
   }
  ],
  "angles": [
   {
    "up_to_mm": 10.0,
    "plus_minus": 1.0
   },
   {
    "up_to_mm": 50.0,
    "plus_minus": 0.5
   },
   {
    "up_to_mm": 120.0,
    "plus_minus": 0.3
   },
   {
    "up_to_mm": 400.0,
    "plus_minus": 0.2
   },
   {
    "up_to_mm": null,
    "plus_minus": 0.1
   }
  ],
  "bend_deg": 1.0,
  "edge_break": "0.1-0.3",
  "notes": [
   "DIMENSIONS ARE IN MILLIMETERS. INTERPRET PER ASME Y14.5-2018.",
   "REMOVE ALL BURRS. BREAK SHARP EDGES 0.1-0.3 UNLESS OTHERWISE SPECIFIED."
  ]
 }
};

export const SHOP_META: ShopMeta = {
 "kinds": [
  "saw",
  "mill_3ax",
  "mill_5ax",
  "lathe",
  "laser",
  "brake",
  "weld",
  "deburr",
  "finish",
  "inspect",
  "cmm",
  "pack",
  "outside"
 ],
 "stock_forms": [
  "plate",
  "bar_round",
  "bar_rect",
  "sheet"
 ],
 "cutting_classes": [
  {
   "code": "AL6061-T6",
   "group": "aluminum"
  },
  {
   "code": "AL7075-T6",
   "group": "aluminum"
  },
  {
   "code": "SS304",
   "group": "stainless"
  },
  {
   "code": "CS1018",
   "group": "steel"
  },
  {
   "code": "AS4140",
   "group": "steel"
  },
  {
   "code": "A36",
   "group": "steel"
  },
  {
   "code": "POM",
   "group": "plastic"
  }
 ],
 "cost_bases": [
  "per_part",
  "per_lot",
  "per_kg",
  "per_m2"
 ],
 "physics": [
  {
   "key": "spindle_kw",
   "default": 0.0,
   "type": "number"
  },
  {
   "key": "rapid_mm_min",
   "default": 25000.0,
   "type": "number"
  },
  {
   "key": "tool_change_min",
   "default": 0.08,
   "type": "number"
  },
  {
   "key": "load_unload_min",
   "default": 1.0,
   "type": "number"
  },
  {
   "key": "fixture_min",
   "default": 15.0,
   "type": "number"
  },
  {
   "key": "tool_load_min",
   "default": 1.5,
   "type": "number"
  },
  {
   "key": "prove_out_min",
   "default": 10.0,
   "type": "number"
  },
  {
   "key": "mrr_factor",
   "default": 1.0,
   "type": "number"
  },
  {
   "key": "max_sheet_mm",
   "default": null,
   "type": "map"
  },
  {
   "key": "overhead_rate_per_hr",
   "default": 25.0,
   "type": "number"
  }
 ],
 "min_rows_wc": 8,
 "min_rows_model": 40,
 "sections": [
  "work_centers",
  "materials",
  "processes",
  "finishes",
  "drafting",
  "general"
 ]
};
