#!/usr/bin/env python3
"""Convert GIE AGSI+/ALSI+ per-site asset trees and WRI GPPD into flat CSVs
for the evidence pipeline (kind ugs / lng / tpp).

Raw inputs (fetched with the GIE API key, header `x-key`, see api_harvest_plan.md):
  research/raw/api_agsi_sites/assets.json   <- https://agsi.gie.eu/api/assets
  research/raw/api_alsi_sites/assets.json   <- https://alsi.gie.eu/api/assets
  research/raw/wri_gppd/global_power_plant_database.csv  <- datasets.wri.org GPPD v1.3.0

Outputs (next to inputs):
  api_agsi_sites/agsi_ugs_sites.csv   one row per UGS site (lat/lon, WGV, caps)
  api_alsi_sites/alsi_lng_sites.csv   one row per LNG terminal
Numeric stock values from AGSI+/ALSI+ are TWh, flow/capacity values GWh (per day);
kept as reported, unit verification is part of the per-object check.
"""
import csv
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(os.path.dirname(HERE), "sources", "research")


def _walk(node, country, operator, out):
    ch = node.get("children") or []
    code = str(node.get("code") or "")
    if not ch:
        out.append((country, operator or node.get("name"), node))
        return
    cc = country
    if len(code) == 2 and code.isalpha():
        cc = code.upper()
    for c in ch:
        _walk(c, cc, node.get("name") if len(code) > 2 else operator, out)


def _leaf_country(node, fallback):
    url = str(node.get("url") or "")
    parts = url.split("/")
    if len(parts) >= 2 and len(parts[1]) == 2 and parts[1].isalpha():
        return parts[1].upper()
    return fallback


def conv_agsi():
    d = json.load(open(os.path.join(RAW, "api_agsi_sites", "assets.json")))
    leaves = []
    _walk(d["data"][0], None, None, leaves)
    cols = ["name", "operator", "country", "ugs_type", "latitude", "longitude",
            "working_gas_volume", "gas_in_storage", "fill_pct",
            "injection_capacity", "withdrawal_capacity", "eic_code", "gas_day"]
    path = os.path.join(RAW, "api_agsi_sites", "agsi_ugs_sites.csv")
    n = 0
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for country, operator, s in leaves:
            if s.get("latitude") in (None, "", "-"):
                continue
            w.writerow([s.get("name"), operator, _leaf_country(s, country),
                        s.get("type"), s.get("latitude"), s.get("longitude"),
                        s.get("workingGasVolume"), s.get("gasInStorage"),
                        s.get("full"), s.get("injectionCapacity"),
                        s.get("withdrawalCapacity"), s.get("code"),
                        s.get("gasDayStart")])
            n += 1
    print(f"agsi_ugs_sites.csv: {n} sites")


def conv_alsi():
    d = json.load(open(os.path.join(RAW, "api_alsi_sites", "assets.json")))
    leaves = []
    _walk(d["data"][0], None, None, leaves)
    cols = ["name", "operator", "country", "terminal_type", "latitude",
            "longitude", "inventory_lng", "inventory_gwh", "send_out",
            "dtmi_lng", "dtmi_gwh", "dtrs", "contracted_capacity",
            "available_capacity", "eic_code", "gas_day"]
    path = os.path.join(RAW, "api_alsi_sites", "alsi_lng_sites.csv")
    n = 0
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for country, operator, s in leaves:
            if s.get("latitude") in (None, "", "-"):
                continue
            inv = s.get("inventory") or {}
            dtmi = s.get("dtmi") or {}
            w.writerow([s.get("name"), operator, _leaf_country(s, country),
                        s.get("type"), s.get("latitude"), s.get("longitude"),
                        inv.get("lng"), inv.get("gwh"), s.get("sendOut"),
                        dtmi.get("lng"), dtmi.get("gwh"), s.get("dtrs"),
                        s.get("contractedCapacity"), s.get("availableCapacity"),
                        s.get("code"), s.get("gasDayStart")])
            n += 1
    print(f"alsi_lng_sites.csv: {n} terminals")


if __name__ == "__main__":
    conv_agsi()
    conv_alsi()
